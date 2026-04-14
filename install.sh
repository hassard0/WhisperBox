#!/bin/bash
set -euo pipefail

# ============================================================
# VoxPi voice-keyboard installer
# For Raspberry Pi 5 (8 GB) + SunFounder Fusion HAT+ + GeeekPi 3.5" LCD
#
# What this sets up:
#   - System deps (portaudio, bluez, alsa, SDL2, piper, etc.)
#   - Python deps (faster-whisper, PyAudio, scipy, numpy)
#   - Fusion HAT library + on-boot speaker enable
#   - Bluetooth HID keyboard service (advertises as "Logitech Voice Keyboard")
#   - voice-keyboard systemd service with all env + keep-alive overrides
#   - Ollama + Gemma 4 E2B (ask mode) + Gemma 3 1B (dictation cleanup)
#   - faster-whisper model cache
#   - Piper natural TTS voice (en_US-lessac-medium)
#   - Console-only boot so the dashboard owns /dev/fb0
#
# Run from the cloned repo as root:
#   sudo bash install.sh
# ============================================================

INSTALL_DIR="/opt/voice-keyboard"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
FW_CMDLINE="/boot/firmware/cmdline.txt"

if [ "$EUID" -ne 0 ]; then
    echo "ERROR: Please run as root:  sudo bash install.sh" >&2
    exit 1
fi

step() { echo; echo "==== $* ===="; }

# ---- 1. System packages ----
step "1/10 Installing system packages"
apt-get update
apt-get install -y \
    python3-pip python3-venv python3-dev \
    python3-dbus python3-gi python3-libgpiod python3-pygame \
    python3-numpy python3-scipy \
    portaudio19-dev libopenblas-dev \
    libsdl2-dev libsdl2-image-dev libsdl2-ttf-dev fonts-dejavu-core \
    bluez bluetooth libbluetooth-dev \
    ffmpeg alsa-utils \
    piper espeak-ng \
    git curl wget zstd

# ---- 2. Fusion HAT library ----
step "2/10 Installing Fusion HAT library"
if ! python3 -c "import fusion_hat" 2>/dev/null; then
    curl -sSL https://raw.githubusercontent.com/sunfounder/sunfounder-installer-scripts/main/install-fusion-hat.sh | bash
fi

# ---- 3. Python packages not in apt ----
step "3/10 Installing Python packages"
pip install --break-system-packages --ignore-installed \
    'faster-whisper>=1.0.0' \
    'PyAudio>=0.2.13'

# ---- 4. Copy project files to /opt ----
step "4/10 Copying project to ${INSTALL_DIR}"
mkdir -p "${INSTALL_DIR}"
cp -r "${SCRIPT_DIR}/src" "${INSTALL_DIR}/"
cp -r "${SCRIPT_DIR}/config" "${INSTALL_DIR}/"
cp -r "${SCRIPT_DIR}/services" "${INSTALL_DIR}/"
cp "${SCRIPT_DIR}/requirements.txt" "${INSTALL_DIR}/"

# ---- 5. Bluetooth HID keyboard setup ----
step "5/10 Configuring Bluetooth HID keyboard"
cp "${INSTALL_DIR}/config/dbus-policy.conf" \
   /etc/dbus-1/system.d/org.voicekeyboard.btkbservice.conf

# bluetoothd needs the input plugin disabled so we can own the HID profile.
BT_SERVICE="/lib/systemd/system/bluetooth.service"
if ! grep -q 'bluetoothd -P input' "$BT_SERVICE"; then
    sed -i 's|ExecStart=.*/bluetoothd.*|ExecStart=/usr/libexec/bluetooth/bluetoothd -P input|' "$BT_SERVICE"
fi

# Advertise as a class-compatible Bluetooth keyboard.
grep -q '^Class = 0x002540' /etc/bluetooth/main.conf || echo 'Class = 0x002540' >> /etc/bluetooth/main.conf
grep -q '^Name = Logitech Voice Keyboard' /etc/bluetooth/main.conf || echo 'Name = Logitech Voice Keyboard' >> /etc/bluetooth/main.conf

# ---- 6. Install systemd services ----
step "6/10 Installing systemd services"
cp "${INSTALL_DIR}/services/bt-hid-keyboard.service" /etc/systemd/system/
cp "${INSTALL_DIR}/services/voice-keyboard.service"  /etc/systemd/system/

# Pin model cache and keep-alive for faster-whisper.
mkdir -p /etc/systemd/system/voice-keyboard.service.d
cat > /etc/systemd/system/voice-keyboard.service.d/models.conf <<'EOF'
[Service]
Environment=HF_HOME=/opt/voice-keyboard/models/huggingface
EOF

# ---- 7. Ollama + models ----
step "7/10 Installing Ollama and models"
OLLAMA_TGZ="${SCRIPT_DIR}/bin/ollama-linux-arm64.tar.zst"
if [ -f "$OLLAMA_TGZ" ] && ! command -v ollama >/dev/null 2>&1; then
    tar --use-compress-program=unzstd -xf "$OLLAMA_TGZ" -C /usr
    chmod +x /usr/bin/ollama
elif ! command -v ollama >/dev/null 2>&1; then
    curl -fsSL https://ollama.com/install.sh | sh
fi

if [ ! -f /etc/systemd/system/ollama.service ]; then
    useradd -r -s /bin/false -U -m -d /usr/share/ollama ollama 2>/dev/null || true
    cat > /etc/systemd/system/ollama.service <<'EOF'
[Unit]
Description=Ollama Service
After=network-online.target

[Service]
ExecStart=/usr/bin/ollama serve
User=ollama
Group=ollama
Restart=always
RestartSec=3
Environment="PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
Environment="OLLAMA_HOST=127.0.0.1:11434"

[Install]
WantedBy=multi-user.target
EOF
fi

# Keep both cleanup + ask models resident in RAM.
mkdir -p /etc/systemd/system/ollama.service.d
cat > /etc/systemd/system/ollama.service.d/voxpi.conf <<'EOF'
[Service]
Environment=OLLAMA_MAX_LOADED_MODELS=3
Environment=OLLAMA_KEEP_ALIVE=-1m
EOF

systemctl daemon-reload
systemctl enable ollama
systemctl restart ollama
sleep 3

# Pull the models (requires internet on first install).
ollama pull gemma4:e2b || echo "WARNING: could not pull gemma4:e2b — ask mode will be unavailable until you pull it manually."
ollama pull gemma3:1b  || echo "WARNING: could not pull gemma3:1b — dictation cleanup will be unavailable until you pull it manually."

# ---- 8. Whisper + Piper voice download ----
step "8/10 Downloading speech models"
mkdir -p "${INSTALL_DIR}/models/huggingface"
HF_HOME="${INSTALL_DIR}/models/huggingface" python3 - <<'PY'
import os
from faster_whisper import WhisperModel
for model in ('tiny.en', 'base.en'):
    print(f'  prefetching whisper {model}...')
    WhisperModel(model, device='cpu', compute_type='int8',
                 download_root=os.environ['HF_HOME'])
print('  whisper cache populated.')
PY

PIPER_DIR="${INSTALL_DIR}/models/piper"
mkdir -p "$PIPER_DIR"
PIPER_BASE="https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium"
if [ ! -f "$PIPER_DIR/en_US-lessac-medium.onnx" ]; then
    wget -q "$PIPER_BASE/en_US-lessac-medium.onnx"      -O "$PIPER_DIR/en_US-lessac-medium.onnx"
    wget -q "$PIPER_BASE/en_US-lessac-medium.onnx.json" -O "$PIPER_DIR/en_US-lessac-medium.onnx.json"
fi

# ---- 9. Boot + display prep ----
step "9/10 Configuring console boot and dashboard framebuffer"

# Console autologin — no desktop. The dashboard owns /dev/fb0.
raspi-config nonint do_boot_behaviour B2

# Disable fbcon on /dev/fb0 so the kernel console doesn't paint over
# the dashboard, and kill the flashing cursor.
if ! grep -q 'fbcon=map:1' "$FW_CMDLINE"; then
    sed -i 's|rootwait|rootwait fbcon=map:1 vt.global_cursor_default=0|' "$FW_CMDLINE"
fi

# Some Pi OS images auto-startx from the default user's ~/.bash_profile;
# kill that so X can't come back and fight with the dashboard.
for profile in /home/*/.bash_profile /root/.bash_profile; do
    [ -f "$profile" ] || continue
    if grep -q '^startx' "$profile"; then
        sed -i 's|^startx|# startx  # disabled by voxpi installer|' "$profile"
    fi
done

# Disable screen blanking on the console (for when you do drop to a shell).
cat > /etc/profile.d/voxpi-no-blank.sh <<'EOF'
# VoxPi: keep the LCD console awake
setterm -blank 0 -powersave off 2>/dev/null || true
EOF

# ---- 10. Finalize ----
step "10/10 Finalizing"
systemctl daemon-reload
systemctl enable bt-hid-keyboard.service
systemctl enable voice-keyboard.service

cat <<EOF

============================================
  Installation Complete!
============================================

NEXT STEPS

  1. Reboot:         sudo reboot

  2. After reboot, verify audio is routed:
         arecord -l
         aplay -l

  3. Pair your computer with "Logitech Voice Keyboard" over Bluetooth.

  4. Press [1] on the macropad (or short-press the Fusion HAT USR button)
     to toggle dictation. Press [2] (or long-press USR) to ask Gemma 4.

  Logs:
         journalctl -u voice-keyboard -f
         journalctl -u bt-hid-keyboard -f

  Optional WiFi AP:
         Create /boot/firmware/voxpi-wifi.conf with SSID=... and PSK=...
         then run:  sudo bash $SCRIPT_DIR/setup-wifi-ap.sh

EOF
