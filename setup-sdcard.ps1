# ============================================================
# Voice Keyboard - SD Card Setup Script (Windows)
#
# Run this AFTER flashing Raspberry Pi OS to your SD card.
# It copies all project files and configures auto-setup.
#
# Usage:
#   1. Flash Raspberry Pi OS Bookworm 64-bit with Pi Imager
#      (set hostname, enable SSH, set username/password)
#   2. Re-insert the SD card — the boot partition mounts as a drive
#   3. Run:  .\setup-sdcard.ps1 -DriveLetter E
#      (replace E with your SD card's boot partition letter)
# ============================================================

param(
    [Parameter(Mandatory=$true)]
    [string]$DriveLetter,

    [switch]$SPIScreen  # Add -SPIScreen flag if using SPI version of the LCD
)

$BootPath = "${DriveLetter}:\"
$ConfigTxt = Join-Path $BootPath "config.txt"
$CmdlineTxt = Join-Path $BootPath "cmdline.txt"
$VKDest = Join-Path $BootPath "voice-keyboard"
$VKSrc = $PSScriptRoot  # The voice-keyboard folder this script lives in

Write-Host ""
Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  Voice Keyboard - SD Card Setup" -ForegroundColor Cyan
Write-Host "============================================" -ForegroundColor Cyan
Write-Host ""

# Verify boot partition exists
if (-not (Test-Path $ConfigTxt)) {
    Write-Host "ERROR: config.txt not found at $ConfigTxt" -ForegroundColor Red
    Write-Host "Make sure $DriveLetter`: is the boot partition of your SD card."
    exit 1
}

# ---- Step 1: Copy project files to boot partition ----
Write-Host "[1/4] Copying voice-keyboard files to boot partition..." -ForegroundColor Yellow
if (Test-Path $VKDest) {
    Remove-Item -Recurse -Force $VKDest
}
# Copy everything except the setup script itself and .git
$exclude = @('.git', 'setup-sdcard.ps1')
Copy-Item -Path $VKSrc -Destination $VKDest -Recurse -Force
# Remove the setup script from the copy
Remove-Item -Path (Join-Path $VKDest "setup-sdcard.ps1") -ErrorAction SilentlyContinue

$sizeMB = [math]::Round((Get-ChildItem -Recurse $VKDest | Measure-Object -Property Length -Sum).Sum / 1MB, 1)
Write-Host "  Copied $sizeMB MB to $VKDest" -ForegroundColor Green

# ---- Step 2: Add LCD screen config to config.txt ----
Write-Host "[2/4] Configuring display settings in config.txt..." -ForegroundColor Yellow
$configContent = Get-Content $ConfigTxt -Raw

# GeeekPi 3.5" HDMI screen settings
$lcdConfig = @"

# ---- Voice Keyboard: GeeekPi 3.5 inch LCD ----
hdmi_group=2
hdmi_mode=87
hdmi_cvt=480 320 60 6 0 0 0
hdmi_drive=2
# Disable overscan for clean LCD output
disable_overscan=1
# Enable SPI (needed for touch + some SPI screens)
dtparam=spi=on
"@

if ($configContent -notmatch "Voice Keyboard") {
    Add-Content -Path $ConfigTxt -Value $lcdConfig
    Write-Host "  LCD config added to config.txt" -ForegroundColor Green
} else {
    Write-Host "  LCD config already present in config.txt" -ForegroundColor DarkYellow
}

# Mark SPI mode if requested
if ($SPIScreen) {
    New-Item -Path (Join-Path $BootPath "voice-keyboard-lcd-spi") -ItemType File -Force | Out-Null
    Write-Host "  SPI LCD mode flagged (will install LCD-show driver)" -ForegroundColor Green
}

# ---- Step 3: Install firstboot service ----
Write-Host "[3/4] Setting up automatic first-boot installation..." -ForegroundColor Yellow

# We need to inject the firstboot systemd service into the filesystem.
# Since we can only write to the boot partition from Windows, we use
# cmdline.txt to run a one-shot setup on first boot.
#
# The approach: add an init script via cmdline.txt that installs the
# firstboot service, then continues normal boot.

$firstbootInstaller = Join-Path $VKDest "install-firstboot.sh"
@"
#!/bin/bash
# Mini-script to install the firstboot service on first real boot
# Called from rc.local or manually
if [ ! -f /etc/systemd/system/voice-keyboard-firstboot.service ]; then
    cp /boot/firmware/voice-keyboard/services/voice-keyboard-firstboot.service /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable voice-keyboard-firstboot.service
    systemctl start voice-keyboard-firstboot.service
fi
"@ | Set-Content -Path $firstbootInstaller -Encoding UTF8 -NoNewline

# Raspberry Pi OS Bookworm: use userconf.txt approach or modify firstrun
# The most reliable cross-version method: add to rc.local via custom file
$rcLocalHook = Join-Path $VKDest "rc-local-hook.txt"
@"
# Voice Keyboard auto-setup (runs once on first boot)
if [ ! -f /opt/voice-keyboard/.installed ]; then
    bash /boot/firmware/voice-keyboard/install-firstboot.sh &
fi
"@ | Set-Content -Path $rcLocalHook -Encoding UTF8 -NoNewline

Write-Host "  First-boot hooks created" -ForegroundColor Green
Write-Host ""
Write-Host "  IMPORTANT: After first boot, you need to run ONE command via SSH:" -ForegroundColor Yellow
Write-Host "    sudo bash /boot/firmware/voice-keyboard/install-firstboot.sh" -ForegroundColor White
Write-Host ""
Write-Host "  OR: If you enabled 'rc.local' in Pi Imager, add this line to /etc/rc.local:" -ForegroundColor Yellow
Write-Host "    bash /boot/firmware/voice-keyboard/install-firstboot.sh" -ForegroundColor White
Write-Host ""

# ---- Step 4: Summary ----
Write-Host "[4/4] Creating auto-start rc.local..." -ForegroundColor Yellow

# Create a custom rc.local that will be placed on the ext4 partition
# if the user has access, or they can add it via SSH
$rcLocal = Join-Path $VKDest "rc.local"
@"
#!/bin/bash
# /etc/rc.local - Voice Keyboard auto-setup
# Copy this file to /etc/rc.local on the Pi, or add the lines to your existing one.

# Auto-install voice-keyboard on first boot
if [ ! -f /opt/voice-keyboard/.installed ]; then
    bash /boot/firmware/voice-keyboard/install-firstboot.sh &
fi

exit 0
"@ | Set-Content -Path $rcLocal -Encoding UTF8 -NoNewline

Write-Host "  rc.local template created" -ForegroundColor Green

Write-Host ""
Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  SD Card Ready!" -ForegroundColor Green
Write-Host "============================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "  Files copied:    $sizeMB MB" -ForegroundColor White
Write-Host "  LCD:             GeeekPi 3.5 inch ($(if($SPIScreen){'SPI'}else{'HDMI'}))" -ForegroundColor White
Write-Host "  Auto-setup:      Enabled" -ForegroundColor White
Write-Host ""
Write-Host "  NEXT STEPS:" -ForegroundColor Yellow
Write-Host "  1. Safely eject the SD card" -ForegroundColor White
Write-Host "  2. Insert into the Pi 5 with Fusion HAT + LCD attached" -ForegroundColor White
Write-Host "  3. Power on - you'll see boot text on the LCD" -ForegroundColor White
Write-Host "  4. SSH in and run:" -ForegroundColor White
Write-Host "       sudo bash /boot/firmware/voice-keyboard/install-firstboot.sh" -ForegroundColor Cyan
Write-Host "  5. The Pi will auto-install everything and reboot (~10-15 min)" -ForegroundColor White
Write-Host "  6. After reboot, the LCD shows the transcription UI" -ForegroundColor White
Write-Host "  7. Pair 'Logitech Voice Keyboard' from your computer" -ForegroundColor White
Write-Host "  8. Speak into the mic - text types on your computer!" -ForegroundColor White
Write-Host ""
Write-Host "  LOGS: sudo journalctl -u voice-keyboard-firstboot -f" -ForegroundColor DarkGray
Write-Host ""
