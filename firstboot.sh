#!/bin/bash
# ============================================================
# Voice Keyboard - First Boot Auto-Setup
#
# This script runs ONCE on first boot via systemd.
# It copies files from /boot/firmware/voice-keyboard/ to /opt/,
# runs the full install, then disables itself.
#
# The Pi will reboot when done. Second boot is fully operational.
# ============================================================

LOGFILE="/var/log/voice-keyboard-firstboot.log"
MARKER="/opt/voice-keyboard/.installed"
BOOT_SRC="/boot/firmware/voice-keyboard"

exec > >(tee -a "$LOGFILE") 2>&1
echo "=== Voice Keyboard First Boot: $(date) ==="

# Skip if already installed
if [ -f "$MARKER" ]; then
    echo "Already installed. Disabling firstboot service."
    systemctl disable voice-keyboard-firstboot.service
    exit 0
fi

# Wait for system to stabilize
sleep 10

echo "[1/5] Copying project files from boot partition..."
if [ -d "$BOOT_SRC" ]; then
    cp -r "$BOOT_SRC" /home/
    # Also keep a copy accessible to install.sh
    ln -sf /home/voice-keyboard "$BOOT_SRC/link" 2>/dev/null
else
    echo "ERROR: $BOOT_SRC not found!"
    exit 1
fi

echo "[2/5] Running main installer..."
cd /home/voice-keyboard
bash install.sh

echo "[3/5] Setting up GeeekPi 3.5 inch LCD..."
# Enable SPI for SPI-based screens
raspi-config nonint do_spi 0

# For HDMI version of GeeekPi 3.5": config.txt is already set by setup-sdcard.ps1
# For SPI version: install LCD-show driver
if [ -f "/boot/firmware/voice-keyboard-lcd-spi" ]; then
    echo "  SPI LCD mode detected. Installing LCD-show driver..."
    cd /home
    git clone https://github.com/goodtft/LCD-show.git 2>/dev/null || true
    cd LCD-show
    chmod -R 755 .
    # Don't auto-reboot - we'll do it at the end
    sudo cp -rf ./boot/overlays/* /boot/overlays/ 2>/dev/null
    echo "  SPI LCD driver files copied."
fi

echo "[4/6] Configuring boot to console mode (no desktop)..."
# Boot to console with autologin - so boot text shows on LCD
raspi-config nonint do_boot_behaviour B2

# Disable screen blanking / screensaver
cat >> /etc/profile.d/voice-keyboard.sh << 'EOF'
# Disable screen blanking for voice-keyboard LCD
setterm -blank 0 -powersave off 2>/dev/null
EOF

echo "[5/6] Optional WiFi AP setup..."
# Only runs if /boot/firmware/voxpi-wifi.conf exists with SSID= and PSK=.
# If not, the Pi keeps its regular wifi client config from imager.
bash "${BOOT_SRC}/setup-wifi-ap.sh" || echo "  WARNING: WiFi AP setup failed (non-fatal)"

echo "[6/6] Marking installation complete..."
touch "$MARKER"
date >> "$MARKER"

# Disable this firstboot service
systemctl disable voice-keyboard-firstboot.service

echo ""
echo "=== First boot setup complete! ==="
echo "=== Rebooting in 5 seconds... ==="
sleep 5
reboot
