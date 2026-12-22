#!/usr/bin/env bash
# Moves every scanned book, page and image out of the way and starts an empty library.
# The old data is kept in a dated backup folder next to the app until you delete it.
# Run on the Pi:  curl -fsSL https://crayonsreader.com/pi/patches/wipe-library.sh | bash
set -euo pipefail
APP="${BOOKSCANNER_DIR:-$HOME/raspberry-pi-beta-camera-scanner}"
cd "$APP"
sudo systemctl stop bookscanner
if [ -d data ]; then
  BK="data_backup_$(date +%Y-%m-%d_%H%M)"
  mv data "$BK"
  echo "old library moved to $APP/$BK  (delete it later with: rm -rf $APP/$BK)"
fi
sudo systemctl start bookscanner
sleep 3
systemctl is-active --quiet bookscanner && echo "library is empty and the scanner is running" || { journalctl -u bookscanner -n 20 --no-pager; exit 1; }
