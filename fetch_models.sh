#!/bin/bash
set -euo pipefail

# ============================================================
# Pre-fetch all models for offline SD card deployment
# Run this ON THE PI (or any Linux box) before going offline.
#
# Downloads:
#   1. faster-whisper tiny.en + base.en (int8) — ~75MB
#   2. Gemma 4 E2B + Gemma 3 1B via Ollama      — ~4GB
#   3. Piper natural TTS voice (lessac medium) — ~60MB
#
# After running, the Pi works fully offline from first boot.
# ============================================================

MODELS_DIR="/opt/voice-keyboard/models"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "============================================"
echo "  Fetching models for offline use"
echo "============================================"
echo ""

# Must run as root (Ollama service runs as root)
if [ "$EUID" -ne 0 ]; then
    echo "ERROR: Please run as root:  sudo bash fetch_models.sh"
    exit 1
fi

mkdir -p "$MODELS_DIR"

# ---- 1. Whisper model ----
echo "[1/2] Downloading faster-whisper base.en model..."

# faster-whisper auto-downloads to ~/.cache/huggingface on first use.
# We trigger that now so it's cached before going offline.
python3 -c "
from faster_whisper import WhisperModel
import os

# Download to a shared cache location
os.environ['HF_HOME'] = '$MODELS_DIR/huggingface'
os.makedirs(os.environ['HF_HOME'], exist_ok=True)

print('Downloading base.en (int8)...')
model = WhisperModel('base.en', device='cpu', compute_type='int8',
                     download_root='$MODELS_DIR/huggingface')
print('Whisper model cached.')

# Quick sanity check
import tempfile, wave, struct
wav_path = '/tmp/_whisper_test.wav'
with wave.open(wav_path, 'wb') as wf:
    wf.setnchannels(1)
    wf.setsampwidth(2)
    wf.setframerate(16000)
    # 1 second of silence
    wf.writeframes(struct.pack('<' + 'h' * 16000, *([0] * 16000)))
segments, info = model.transcribe(wav_path, language='en')
list(segments)  # consume generator
os.unlink(wav_path)
print('Whisper model verified OK.')
"

WHISPER_SIZE=$(du -sh "$MODELS_DIR/huggingface" 2>/dev/null | cut -f1)
echo "  Whisper cached: $WHISPER_SIZE"
echo ""

# ---- 2. Gemma 4 E2B via Ollama ----
echo "[2/2] Downloading Gemma 4 E2B via Ollama..."

# Make sure Ollama service is running
if ! systemctl is-active --quiet ollama 2>/dev/null; then
    echo "  Starting Ollama service..."
    systemctl start ollama
    sleep 3
fi

# Pull models: gemma4:e2b (for [2] query mode) + gemma3:1b (for dictation cleanup)
ollama pull gemma4:e2b
ollama pull gemma3:1b

# Verify it loaded
echo "  Verifying Gemma 4 E2B..."
RESPONSE=$(ollama run gemma4:e2b "Reply with exactly: OK" 2>/dev/null | head -1)
echo "  Gemma response: $RESPONSE"

GEMMA_SIZE=$(ollama list 2>/dev/null | grep "gemma4:e2b" | awk '{print $3, $4}')
echo "  Gemma 4 E2B size: $GEMMA_SIZE"
GEMMA3_SIZE=$(ollama list 2>/dev/null | grep "gemma3:1b" | awk '{print $3, $4}')
echo "  Gemma 3 1B size:  $GEMMA3_SIZE"
echo ""

# ---- 3. Piper TTS voice ----
echo "[3/3] Downloading Piper TTS voice (en_US-lessac-medium)..."
PIPER_DIR="$MODELS_DIR/piper"
mkdir -p "$PIPER_DIR"
PIPER_BASE="https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium"
if [ ! -f "$PIPER_DIR/en_US-lessac-medium.onnx" ]; then
    wget -q "$PIPER_BASE/en_US-lessac-medium.onnx" -O "$PIPER_DIR/en_US-lessac-medium.onnx"
    wget -q "$PIPER_BASE/en_US-lessac-medium.onnx.json" -O "$PIPER_DIR/en_US-lessac-medium.onnx.json"
fi
PIPER_SIZE=$(du -sh "$PIPER_DIR" 2>/dev/null | cut -f1)
echo "  Piper voice size: $PIPER_SIZE"
echo ""

# ---- 3. Set env so whisper uses the pre-cached path ----
echo "Configuring voice-keyboard to use pre-cached models..."

# Create an environment override for the systemd service
mkdir -p /etc/systemd/system/voice-keyboard.service.d
cat > /etc/systemd/system/voice-keyboard.service.d/models.conf << 'EOF'
[Service]
# Point faster-whisper to pre-fetched model cache
Environment=HF_HOME=/opt/voice-keyboard/models/huggingface
EOF

systemctl daemon-reload

# ---- Summary ----
echo ""
echo "============================================"
echo "  All models downloaded!"
echo "============================================"
echo ""
echo "  Whisper base.en (int8):  $WHISPER_SIZE"
echo "  Gemma 4 E2B:             $GEMMA_SIZE"
echo ""
TOTAL=$(du -sh "$MODELS_DIR" 2>/dev/null | cut -f1)
echo "  Total model storage:     $TOTAL"
echo "  Location:                $MODELS_DIR"
echo ""
echo "  The Pi is now fully offline-ready."
echo "  Disconnect from the internet and reboot — everything will work."
echo ""
