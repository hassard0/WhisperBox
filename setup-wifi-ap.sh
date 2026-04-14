#!/bin/bash
# ============================================================
# Configure Raspberry Pi 5 as a WiFi Access Point (optional)
#
# Credentials are read from /boot/firmware/voxpi-wifi.conf which you
# must create yourself. The file is two lines:
#
#     SSID=your_ssid_here
#     PSK=your_passphrase_here
#
# If the file does not exist this script is a no-op and the Pi keeps
# its existing network configuration (WPA client, DHCP, etc.).
#
# Uses NetworkManager (default on Bookworm) — no hostapd needed.
# When active, the Pi runs the AP on wlan0 at 10.42.0.1 and SSH is
# reachable at that address.
# ============================================================

set -euo pipefail

CONFIG_FILE="${VOXPI_WIFI_CONF:-/boot/firmware/voxpi-wifi.conf}"

if [ ! -f "$CONFIG_FILE" ]; then
    echo "No WiFi AP config at $CONFIG_FILE — skipping AP setup."
    echo "Create that file with SSID=... and PSK=... to enable the AP."
    exit 0
fi

# shellcheck disable=SC1090
source "$CONFIG_FILE"

if [ -z "${SSID:-}" ] || [ -z "${PSK:-}" ]; then
    echo "ERROR: $CONFIG_FILE must set both SSID and PSK." >&2
    exit 1
fi

if [ "${#PSK}" -lt 8 ]; then
    echo "ERROR: PSK must be at least 8 characters (WPA2 requirement)." >&2
    exit 1
fi

echo "=== Setting up WiFi Access Point ==="
echo "  SSID:     $SSID"
echo "  IP:       10.42.0.1"
echo ""

nmcli connection delete "$SSID" 2>/dev/null || true

nmcli connection add \
    type wifi \
    ifname wlan0 \
    con-name "$SSID" \
    autoconnect yes \
    ssid "$SSID" \
    wifi.mode ap \
    wifi.band bg \
    wifi.channel 6 \
    wifi-sec.key-mgmt wpa-psk \
    wifi-sec.psk "$PSK" \
    ipv4.method shared \
    ipv4.addresses "10.42.0.1/24" \
    ipv6.method disabled

nmcli connection up "$SSID"

systemctl enable ssh
systemctl start ssh

echo ""
echo "=== WiFi AP active ==="
echo "  Connect to '$SSID' with your configured password."
echo "  Then:  ssh $(whoami)@10.42.0.1"
echo ""
