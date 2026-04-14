#!/usr/bin/env python3
import evdev
for path in evdev.list_devices():
    d = evdev.InputDevice(path)
    caps = d.capabilities()
    has_alpha = False
    if evdev.ecodes.EV_KEY in caps:
        keycodes = caps[evdev.ecodes.EV_KEY]
        has_alpha = evdev.ecodes.KEY_A in keycodes
    has_1 = evdev.ecodes.KEY_1 in caps.get(evdev.ecodes.EV_KEY, [])
    print(f"{path}: {d.name}  has_letters={has_alpha}  has_1={has_1}")
