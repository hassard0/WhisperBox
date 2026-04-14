#!/usr/bin/env python3
"""Test reading key events from the USB keyboard."""
import evdev
import sys

devices = [evdev.InputDevice(path) for path in evdev.list_devices()]
keyboards = []
for d in devices:
    caps = d.capabilities()
    if evdev.ecodes.EV_KEY in caps:
        keycodes = caps[evdev.ecodes.EV_KEY]
        if evdev.ecodes.KEY_A in keycodes:
            keyboards.append(d)
            print(f"Found keyboard: {d.name} at {d.path}")

if not keyboards:
    print("No keyboard found!")
    sys.exit(1)

kb = keyboards[0]
print(f"Listening on {kb.name} ({kb.path}) - press any key (Ctrl+C to quit)...")
try:
    for event in kb.read_loop():
        if event.type == evdev.ecodes.EV_KEY:
            key = evdev.categorize(event)
            print(f"  scancode={key.scancode} keystate={key.keystate} keycode={key.keycode}")
except KeyboardInterrupt:
    print("Done")
