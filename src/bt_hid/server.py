#!/usr/bin/env python3
"""
Bluetooth HID Keyboard Server

Registers as a Bluetooth HID keyboard device ("Logitech Voice Keyboard")
using the BlueZ D-Bus API. Accepts connections from host computers and
provides a D-Bus interface for sending keystrokes.

Based on ukBaz's BT HID keyboard experiment, adapted for Pi 5 Bookworm.
Must run as root.
"""

import os
import sys
import time
import socket
import logging

import dbus
import dbus.service
from gi.repository import GLib
from dbus.mainloop.glib import DBusGMainLoop

from bt_hid.keymap import char_to_hid_report, release_report

logger = logging.getLogger('bt_hid')

# D-Bus service identity
DBUS_NAME = 'org.voicekeyboard.btkbservice'
DBUS_PATH = '/org/voicekeyboard/btkbservice'
PROFILE_DBUS_PATH = '/bluez/voicekeyboard/btkb_profile'

# Bluetooth HID ports (must match SDP record)
PSM_CTRL = 17   # Control channel
PSM_INTR = 19   # Interrupt channel

# HID profile UUID
HID_UUID = '00001124-0000-1000-8000-00805f9b34fb'

DEVICE_NAME = 'Logitech Voice Keyboard'


class HIDProfile(dbus.service.Object):
    """BlueZ D-Bus Profile for HID."""
    fd = -1

    @dbus.service.method('org.bluez.Profile1',
                         in_signature='', out_signature='')
    def Release(self):
        logger.info('Profile released')

    @dbus.service.method('org.bluez.Profile1',
                         in_signature='oha{sv}', out_signature='')
    def NewConnection(self, path, fd, properties):
        self.fd = fd.take()
        logger.info('NewConnection(%s, %d)', path, self.fd)

    @dbus.service.method('org.bluez.Profile1',
                         in_signature='o', out_signature='')
    def RequestDisconnection(self, path):
        logger.info('RequestDisconnection(%s)', path)
        if self.fd > 0:
            os.close(self.fd)
            self.fd = -1

    def __init__(self, bus, path):
        dbus.service.Object.__init__(self, bus, path)


class BTKeyboardDevice:
    """
    Sets up the Bluetooth adapter as an HID keyboard and listens
    for incoming connections on L2CAP control + interrupt channels.
    """
    ADAPTER_IFACE = 'org.bluez.Adapter1'
    DEVICE_IFACE = 'org.bluez.Device1'
    PROPS_IFACE = 'org.freedesktop.DBus.Properties'
    OM_IFACE = 'org.freedesktop.DBus.ObjectManager'

    def __init__(self, hci=0):
        self.scontrol = None
        self.sinterrupt = None
        self.ccontrol = None
        self.cinterrupt = None
        self.dev_path = '/org/bluez/hci{}'.format(hci)

        self.bus = dbus.SystemBus()
        self.adapter_methods = dbus.Interface(
            self.bus.get_object('org.bluez', self.dev_path),
            self.ADAPTER_IFACE)
        self.adapter_props = dbus.Interface(
            self.bus.get_object('org.bluez', self.dev_path),
            self.PROPS_IFACE)

        # Listen for new device connections
        self.bus.add_signal_receiver(
            self._interfaces_added,
            dbus_interface=self.OM_IFACE,
            signal_name='InterfacesAdded')

        self.bus.add_signal_receiver(
            self._properties_changed,
            dbus_interface=self.PROPS_IFACE,
            signal_name='PropertiesChanged',
            arg0=self.DEVICE_IFACE,
            path_keyword='path')

        logger.info('Configuring BT adapter as "%s"', DEVICE_NAME)
        self._register_hid_profile()

        # Set adapter properties
        self.adapter_props.Set(self.ADAPTER_IFACE, 'Alias',
                               dbus.String(DEVICE_NAME))
        self.adapter_props.Set(self.ADAPTER_IFACE, 'Discoverable',
                               dbus.Boolean(True))
        self.adapter_props.Set(self.ADAPTER_IFACE, 'DiscoverableTimeout',
                               dbus.UInt32(0))
        self.adapter_props.Set(self.ADAPTER_IFACE, 'Pairable',
                               dbus.Boolean(True))

    def _interfaces_added(self, *args, **kwargs):
        """Handle new interfaces (required signature for Pi 5 Bookworm)."""
        pass

    def _properties_changed(self, interface, changed, invalidated, path):
        if 'Connected' in changed:
            if not changed['Connected']:
                logger.info('Client disconnected, will re-listen...')
                import threading
                threading.Thread(target=self._reconnect, daemon=True).start()

    def _reconnect(self):
        """Reconnect in a background thread with retries."""
        import time
        for attempt in range(5):
            try:
                time.sleep(2)
                self.listen()
                return
            except OSError as e:
                logger.warning('Reconnect attempt %d failed: %s', attempt + 1, e)
        logger.error('Failed to re-listen after 5 attempts')

    def _register_hid_profile(self):
        """Register the HID SDP profile with BlueZ."""
        install_dir = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
        sdp_path = os.path.join(install_dir, '..', 'config', 'sdp_record.xml')

        with open(sdp_path, 'r') as f:
            sdp_record = f.read()

        opts = {
            'ServiceRecord': sdp_record,
            'Role': 'server',
            'RequireAuthentication': False,
            'RequireAuthorization': False,
        }

        manager = dbus.Interface(
            self.bus.get_object('org.bluez', '/org/bluez'),
            'org.bluez.ProfileManager1')

        HIDProfile(self.bus, PROFILE_DBUS_PATH)
        manager.RegisterProfile(PROFILE_DBUS_PATH, HID_UUID, opts)
        logger.info('HID profile registered')

    @property
    def address(self):
        return self.adapter_props.Get(self.ADAPTER_IFACE, 'Address')

    def listen(self):
        """Listen for incoming L2CAP connections."""
        # Close any existing sockets first
        for s in (self.ccontrol, self.cinterrupt, self.scontrol, self.sinterrupt):
            if s:
                try:
                    s.close()
                except Exception:
                    pass
        self.ccontrol = None
        self.cinterrupt = None
        self.scontrol = None
        self.sinterrupt = None

        import time
        time.sleep(1)  # Let OS release sockets

        logger.info('Waiting for BT connections on %s ...', self.address)

        self.scontrol = socket.socket(
            socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
        self.scontrol.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sinterrupt = socket.socket(
            socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
        self.sinterrupt.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        self.scontrol.bind((self.address, PSM_CTRL))
        self.sinterrupt.bind((self.address, PSM_INTR))

        self.scontrol.listen(1)
        self.sinterrupt.listen(1)

        self.ccontrol, ctrl_info = self.scontrol.accept()
        logger.info('Control channel connected from %s', ctrl_info[0])

        self.cinterrupt, intr_info = self.sinterrupt.accept()
        logger.info('Interrupt channel connected from %s', intr_info[0])

    def send_report(self, report):
        """Send an HID input report to the connected host."""
        if self.cinterrupt:
            self.cinterrupt.send(report)

    def close(self):
        if self.scontrol:
            self.scontrol.close()
        if self.sinterrupt:
            self.sinterrupt.close()


class BTKeyboardService(dbus.service.Object):
    """
    D-Bus service that exposes keyboard typing methods.
    Other processes send text here to be typed over Bluetooth.
    """
    def __init__(self, device):
        bus = dbus.SystemBus()
        bus.request_name(DBUS_NAME)
        dbus.service.Object.__init__(self, bus, DBUS_PATH)
        self.device = device

    @dbus.service.method(DBUS_NAME,
                         in_signature='s', out_signature='')
    def type_string(self, text):
        """Type a string on the connected host, character by character."""
        logger.info('Typing %d characters', len(text))
        for char in text:
            report = char_to_hid_report(char)
            if report:
                self.device.send_report(report)
                time.sleep(0.03)  # 30ms key down
                self.device.send_report(release_report())
                time.sleep(0.02)  # 20ms between keys
        # Ensure all keys fully released at end
        time.sleep(0.05)
        self.device.send_report(release_report())
        time.sleep(0.05)
        self.device.send_report(release_report())

    @dbus.service.method(DBUS_NAME,
                         in_signature='ai', out_signature='')
    def send_keys(self, keys):
        """Send a raw HID report (list of ints)."""
        self.device.send_report(bytes(keys))

    @dbus.service.method(DBUS_NAME,
                         in_signature='', out_signature='b')
    def is_connected(self):
        """Check if a host is connected."""
        return self.device.cinterrupt is not None


def main():
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(name)s] %(levelname)s: %(message)s')

    logger.info('Starting Bluetooth HID Keyboard Server')

    DBusGMainLoop(set_as_default=True)
    device = BTKeyboardDevice()
    service = BTKeyboardService(device)

    # Listen for the first connection in a background thread
    import threading
    listen_thread = threading.Thread(target=device.listen, daemon=True)
    listen_thread.start()

    logger.info('Service running. Pair and connect from your computer.')
    mainloop = GLib.MainLoop()
    try:
        mainloop.run()
    except KeyboardInterrupt:
        logger.info('Shutting down')
        device.close()


if __name__ == '__main__':
    main()
