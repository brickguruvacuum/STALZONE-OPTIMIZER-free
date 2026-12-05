#!/bin/bash
set -e

# Check Python
if ! command -v python3 &> /dev/null; then
    echo "[ERROR] Python3 not found. Install Python 3.10+"
    exit 1
fi

# Install dependencies
echo "[1/4] Installing dependencies..."
pip3 install -r requirements.txt
pip3 install pyinstaller
echo

# Clean previous builds
echo "[2/4] Cleaning previous builds..."
rm -rf build dist "stalzone optimizer.spec"
echo

echo "[3/4] Building executable (this may take 2-5 minutes)..."
pyinstaller --noconfirm --windowed --icon=icon.ico --onefile \
    --name "stalzone optimizer" \
    --add-data "icon.ico:." \
    --add-data "servers.json:." \
    --add-data "servers.txt:." \
    --add-data "1_4.png:." \
    --add-data "Arimo-SemiBold.ttf:." \
    --add-data "icons_flaticon:icons_flaticon" \
    --collect-all customtkinter \
    --hidden-import psutil \
    --hidden-import PIL \
    main.py
echo

# Done
echo "[4/4] Build complete!"
echo "Result: dist/stalzone optimizer"
