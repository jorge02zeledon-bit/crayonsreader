#!/usr/bin/env bash
# Updates the bookscanner web UI on the Pi from crayonsreader.com, then restarts it.
# Run on the Pi:  curl -fsSL https://crayonsreader.com/pi/patches/update-bookscanner.sh | bash
set -euo pipefail
APP="${BOOKSCANNER_DIR:-$HOME/raspberry-pi-beta-camera-scanner}"
[ -d "$APP/bookscanner" ] || { echo "bookscanner not found at $APP"; exit 1; }
BASE=https://crayonsreader.com/pi/patches
for f in web.py db.py cloud.py cli.py ocr.py scanner.py; do curl -fsSL "$BASE/$f" -o "$APP/bookscanner/$f"; done
curl -fsSL "$BASE/picamera2_backend.py" -o "$APP/bookscanner/camera/picamera2_backend.py"
sudo systemctl restart bookscanner
sleep 3
if systemctl is-active --quiet bookscanner; then
  echo "bookscanner updated and running: open https://scanner.crayonsreader.com"
else
  echo "bookscanner did not start:"; journalctl -u bookscanner -n 20 --no-pager; exit 1
fi
