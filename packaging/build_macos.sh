#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
echo "=== Building Trofeo Glance for macOS ==="

LIBUSB_DYLIB=""
for p in /opt/homebrew/lib/libusb-1.0.dylib /usr/local/lib/libusb-1.0.dylib; do
  if [ -f "$p" ]; then
    LIBUSB_DYLIB="$p"
    break
  fi
done

EXTRA_BIN=()
if [ -n "$LIBUSB_DYLIB" ]; then
  echo "Bundling libusb: $LIBUSB_DYLIB"
  EXTRA_BIN=(--add-binary "$LIBUSB_DYLIB:.")
fi

python3 -m PyInstaller --noconfirm --clean --onefile --windowed \
  --name TrofeoGlanceDaemon \
  --add-data "trofeo_glance/assets:trofeo_glance/assets" \
  "${EXTRA_BIN[@]}" \
  --hidden-import usb.backend.libusb1 \
  --hidden-import numpy \
  --hidden-import zstandard \
  --hidden-import certifi \
  --collect-data certifi \
  run_daemon.py

python3 -m PyInstaller --noconfirm --clean --windowed \
  --name TrofeoGlanceStudio \
  --osx-bundle-identifier com.trofeoglance.studio \
  --add-data "trofeo_glance/assets:trofeo_glance/assets" \
  "${EXTRA_BIN[@]}" \
  run_studio.py

OUT_DIR="dist/TrofeoGlance-macOS"
rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR"
cp "dist/TrofeoGlanceDaemon" "$OUT_DIR/"
cp -R "dist/TrofeoGlanceStudio.app" "$OUT_DIR/"
cp "packaging/install_macos.command" "$OUT_DIR/"
chmod +x "$OUT_DIR/TrofeoGlanceDaemon" "$OUT_DIR/install_macos.command"
cp README.md "$OUT_DIR/"
echo "macOS bundle ready at $OUT_DIR"
