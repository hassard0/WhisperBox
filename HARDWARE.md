# VoxPi Hardware Bill of Materials

This is the exact hardware the VoxPi dashboard and voice-keyboard firmware is
developed against. You can substitute some parts, but anything marked **required**
is what the firmware expects out of the box.

## Core

| Item | Qty | Notes |
|---|---|---|
| **Raspberry Pi 5 (8 GB)** | 1 | Required. The 8 GB RAM is necessary to keep Whisper, Gemma 3 1B, and Gemma 4 E2B all resident in RAM simultaneously. A 4 GB Pi 5 will work but must unload models between uses. |
| **Raspberry Pi 5 active cooler** | 1 | Required. Whisper + Gemma inference pins all four cores; without a cooler you will thermally throttle within a minute. |
| **SanDisk / Samsung 64 GB A2 microSD** | 1 | 32 GB works but leaves little headroom after models + logs. Use an A2-rated card for faster model load. |
| **Raspberry Pi 5 official 27 W USB-C PSU** | 1 | Required. The Pi 5 requires the official 5 V / 5 A supply at sustained load, especially when the HAT battery is charging. |

## Audio + I/O HAT

| Item | Qty | Notes |
|---|---|---|
| **[SunFounder Fusion HAT+](https://www.sunfounder.com/products/sunfounder-fusion-hat-expansion-board)** | 1 | Required. Provides the on-board I²S microphone, class-D speaker amp, USR button (used as backup input), Li-ion charger, and GPIO breakouts. The firmware calls `fusion_hat.device.enable_speaker()` to drive the amp — other HATs will not work without code changes. |
| **8 Ω 2 W speaker** | 1 | Any small full-range speaker the Fusion HAT can drive. The kit usually ships with one. |
| **18650 Li-ion cell (or 2S pack) with protection** | 0–1 | Optional. Plugs into the Fusion HAT's charger for untethered operation. |

## Display (dashboard)

| Item | Qty | Notes |
|---|---|---|
| **GeeekPi 3.5" SPI TFT (tft35a, ILI9486, 480×320)** | 1 | Required for the dashboard. The firmware writes RGB565 directly to `/dev/fb0` so any `fb_ili9486` framebuffer at 480×320 will work. |
| SPI ribbon / GPIO adapter | 1 | Only if you are stacking the LCD on top of the Fusion HAT instead of routing to test points. |

> If you want to use a different display, the only requirement is that it show
> up as a Linux framebuffer at `/dev/fb0` with 16 bpp. HDMI monitors will also
> work — set `VOXPI_FBDEV=/dev/fb0` in the service drop-in.

## Input

| Item | Qty | Notes |
|---|---|---|
| **SayoDevice 2×6V RGB macropad** (or any USB HID keyboard) | 1 | Used as the primary toggle input. The firmware watches all input devices that report `KEY_1` / `KEY_2`, so any keyboard can drive it — you just need keys that emit those scan codes. If you don't have a macropad, a regular USB keyboard works fine. |

> Even without any USB keyboard, the Fusion HAT's on-board USR button works
> as a fallback: **short press** = toggle dictation, **long press (≥0.6 s)** = ask mode.

## Host side (computer being typed to)

| Item | Qty | Notes |
|---|---|---|
| Any computer with Bluetooth | 1 | macOS, Windows, Linux, iPad, Android — whatever pairs with a Bluetooth HID keyboard. VoxPi advertises as "Logitech Voice Keyboard" (a class-compatible name so drivers on old OSes install without prompting). |

## Cables + misc

| Item | Qty | Notes |
|---|---|---|
| Short USB-A to USB-A cable | 1 | For connecting the macropad to the Pi. Use a high-quality cable — cheap cables were the cause of several USB-disconnect-loop issues during development. |
| Case | 1 | Any Pi 5 case with a HAT cutout and an opening for the LCD will do. |

## Notes on substitutions

- **Fusion HAT alternatives**: the ReSpeaker 2-Mic HAT and Google AIY voice kit
  use similar ALSA drivers but do *not* expose a `fusion_hat.device.enable_speaker()`
  call. If you use one of those, delete that call from `src/main.py::_init_tts`
  and make sure the speaker amp is enabled through whatever means the board
  uses (some drive it via the codec's `SDMODE` GPIO automatically).
- **Microphone**: the on-board I²S mic on the Fusion HAT is adequate for
  desk-distance speech. A USB condenser mic plugged into the Pi will also work
  (the firmware auto-discovers any ALSA input that advertises capture), and
  will give you materially better transcription accuracy at a distance.
