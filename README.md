# VoxPi — Voice-to-Bluetooth Keyboard + Local Voice Assistant

Turn a Raspberry Pi 5 into a wireless "Logitech Voice Keyboard" that:

- **Dictates what you say** to any computer it's paired with over Bluetooth, in
  near real time, using local Whisper STT and local Gemma 3 1B cleanup.
- **Answers questions out loud** using local Gemma 4 E2B as an offline voice
  assistant, with natural Piper TTS.
- **Shows a live dashboard** on the built-in 3.5" LCD: listening state, last
  transcription, CPU/RAM/temp, Whisper + Gemma tokens-per-second, and uptime.

Everything runs **100% on-device**. No cloud, no API keys.

## How it works

```
   Fusion HAT mic ─▶ capture thread (PortAudio)
                    │
                    ▼
              VAD (energy-based)
                    │
                    ▼
        ┌───────────┴───────────┐
        │                       │
  [1] dictate                [2] ask
        │                       │
        ▼                       ▼
  Whisper tiny/base.en    Whisper → Gemma 4 E2B (ollama, think:false)
        │                       │
        ▼                       ▼
  Gemma 3 1B cleanup      Piper TTS → Fusion HAT speaker
        │
        ▼
  BlueZ HID profile → your paired computer (types as a keyboard)
```

- The capture thread always reads the mic, so speech that arrives *during*
  Whisper/Gemma inference isn't dropped.
- Transcription runs on a background worker so the main loop can re-enter
  recording immediately after each phrase.
- Both Gemma models are pinned in Ollama with `keep_alive: -1m` and Whisper
  is warmed up with a dummy transcribe at service start, so the first real
  key press is as fast as the hardware allows.

## Hardware

See **[HARDWARE.md](HARDWARE.md)** for the full bill of materials with links.
Minimum viable setup:

- Raspberry Pi 5 (8 GB)
- SunFounder Fusion HAT+ (required — used for mic, speaker, amp enable)
- GeeekPi 3.5" SPI LCD (ILI9486, 480×320)
- Any USB macropad or keyboard with `[1]` / `[2]` keys *(optional — the HAT's
  USR button works as a fallback)*

## Software

| Component | Model | Why |
|---|---|---|
| STT | faster-whisper `base.en` (int8) | Accurate enough for short dictation on Pi 5 CPU (~2 t/s). `tiny.en` is available and ~2× faster but drops words. |
| Dictation cleanup | `gemma3:1b` via Ollama | Fixes punctuation/capitalization in ~1–2 s. |
| Ask mode (`[2]`) | `gemma4:e2b` via Ollama | 4.6 B "Effective 2B" Gemma 4, Q4_K_M, think disabled so num_predict isn't burned on hidden reasoning. |
| TTS | Piper `en_US-lessac-medium` (Python API) | Natural neural voice, ~0.3–0.8 s per phrase. Voice model loaded once at startup. |
| Dashboard | custom pygame → RGB565 → `/dev/fb0` | No KMS/DRM on the tft35a — we render to an offscreen surface and blit directly. |

## Install (fresh SD card)

1. Flash Raspberry Pi OS Bookworm 64-bit with **Raspberry Pi Imager**. In the
   OS customization dialog, set the user, enable SSH, and configure WiFi.
2. Boot the Pi once, `ssh` in, clone this repo, and run:

   ```bash
   cd voice-keyboard
   sudo bash install.sh
   sudo reboot
   ```

3. On first boot after reboot: pair any computer with Bluetooth device
   **"Logitech Voice Keyboard"**. Open a text editor, press `[1]` on the
   macropad (or short-press the Fusion HAT USR button), and start talking.

The installer downloads everything it needs from the internet on first run.
If you want to build an offline-ready SD card image, run
`sudo bash fetch_models.sh` after install — it pre-pulls all models so the
device never needs a network again.

## Controls

| Input | Action |
|---|---|
| `[1]` on macropad / short-press HAT USR button | Toggle dictation (mute/unmute the mic). |
| `[2]` on macropad / long-press HAT USR button (≥0.6 s) | One-shot ask mode. TTS prompts "listening", you speak, Gemma 4 answers out loud. |

Dashboard status bar shows what state you're in:
`PAUSED` / `LISTENING` / `REC` / `ASK: LISTEN` / `THINKING` / `SPEAKING`.

## Environment variables (systemd drop-in)

All defaults live in `services/voice-keyboard.service`. To change, run
`sudo systemctl edit voice-keyboard` and add overrides:

| Var | Default | Notes |
|---|---|---|
| `WHISPER_MODEL` | `base.en` | `tiny.en` / `base.en` / `small.en`. `base.en` is the accuracy/speed sweet spot. |
| `USE_GEMMA` | `1` | Set `0` to skip Gemma 3 dictation cleanup. |
| `GEMMA_MODEL` | `gemma3:1b` | Dictation cleanup model. |
| `QUERY_MODEL` | `gemma4:e2b` | Ask mode model (`[2]`). |
| `OLLAMA_KEEP_ALIVE` | `-1m` | Negative = stay resident forever. |
| `PIPER_VOICE` | `/opt/voice-keyboard/models/piper/en_US-lessac-medium.onnx` | Swap to any other Piper voice by dropping the `.onnx` + `.onnx.json` into the folder and pointing this at it. |

## Repository layout

```
voice-keyboard/
├── src/
│   ├── main.py         # capture thread, VAD, key handlers, query flow, TTS
│   ├── transcribe.py   # Whisper wrapper, Gemma cleanup, Gemma ask
│   ├── display.py      # 480x320 dashboard, direct fb0 blit
│   ├── bt_hid/         # BlueZ HID profile + keymap
│   ├── bt_agent.py     # Auto-accept pairing agent
│   └── list_inputs.py  # Debug helper for evdev discovery
├── services/           # systemd unit files
├── config/             # BT SDP record, D-Bus policy, ALSA config
├── install.sh          # One-shot installer (see HARDWARE.md for the hardware)
├── firstboot.sh        # Runs install.sh on first boot from /boot/firmware
├── fetch_models.sh     # Pre-fetch all models for offline SD images
├── setup-wifi-ap.sh    # Optional WiFi AP mode (reads /boot/firmware/voxpi-wifi.conf)
├── requirements.txt
├── HARDWARE.md         # Bill of materials
└── README.md
```

## Troubleshooting

**No audio out of the speaker.** The Fusion HAT speaker amp is gated by a GPIO
that must be enabled via `fusion_hat.device.enable_speaker()`. `main.py` does
this when TTS first initializes. If you've replaced the HAT library or are
using a different board, the speaker will stay silent until you wire up its
equivalent enable call.

**Dashboard is blank / has flashing artifacts.** The Pi is almost certainly
still launching X on login. Check `ps -ef | grep Xorg` — if anything is
running, comment out the `startx` line in `~/.bash_profile` and reboot. The
dashboard expects to own `/dev/fb0` exclusively.

**Macropad keys don't register.** Many macropads expose multiple HID endpoints;
only one actually fires key events. The listener now watches every device
that advertises `KEY_1` and handles USB reconnect loops, so a flaky cable
won't permanently kill the input. If nothing works, use the Fusion HAT USR
button as a fallback.

**Gemma 4 returns empty answers.** Gemma 4 is a thinking model; without
`"think": false` in the Ollama payload it burns `num_predict` on hidden
reasoning tokens and returns an empty `response`. `transcribe.py::ask` sets
this correctly — if you've forked it, make sure that stays.

## License

MIT
