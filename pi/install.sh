#!/usr/bin/env bash
# Crayons Reader · School Camera installer for Raspberry Pi OS (Bookworm or newer).
#
# What it does:
#   1. installs picamera2 / OpenCV / ffmpeg and the camera server as a systemd service on localhost:8081
#   2. generates the camera password and prints it once
#   3. if the bookscanner web UI (port 8080) is on this Pi, puts a password door in front of it
#   4. installs cloudflared, logs in to your Cloudflare account, creates a tunnel and publishes
#      the camera at https://camera.crayonsreader.com and the scanner at https://scanner.crayonsreader.com
#
# Run on the Pi:   curl -fsSL https://crayonsreader.com/pi/install.sh | sudo bash
# or from a clone: sudo bash pi/install.sh
set -euo pipefail

main() {

HOSTNAME_PUBLIC="${CAMERA_HOSTNAME:-camera.crayonsreader.com}"
SCANNER_HOSTNAME="${SCANNER_HOSTNAME:-scanner.crayonsreader.com}"
SCANNER_PORT=8082  # the password door; the bookscanner itself stays on 8080
TUNNEL_NAME="${TUNNEL_NAME:-crayons-school-camera}"
CAMERA_PORT=8081   # 8080 is often taken by other scanner software on the Pi
REPO_RAW="https://crayonsreader.com/pi"
APP_DIR=/opt/crayons-camera
CONF_DIR=/etc/crayons-camera
DATA_DIR=/var/lib/crayons-camera

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo."; exit 1; }
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"

say() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }

say "Installing packages"
rm -f /etc/apt/sources.list.d/cloudflared.list   # left by an older version of this installer; it breaks apt on newer OS releases
apt-get update -qq </dev/null
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 python3-picamera2 python3-opencv ffmpeg curl ca-certificates gnupg >/dev/null </dev/null || \
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 python3-opencv ffmpeg curl ca-certificates gnupg >/dev/null </dev/null

say "Installing the camera server"
id -u crayons-camera >/dev/null 2>&1 || useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin --groups video crayons-camera
mkdir -p "$APP_DIR" "$CONF_DIR" "$DATA_DIR/media"
for f in camera_server.py crayons-camera.service authproxy.py crayons-scanner.service; do
  if [ -n "$SRC_DIR" ] && [ -f "$SRC_DIR/$f" ]; then cp "$SRC_DIR/$f" "$APP_DIR/$f"; else curl -fsSL "$REPO_RAW/$f" -o "$APP_DIR/$f"; fi
done
chown -R crayons-camera:video "$DATA_DIR"
chmod 755 "$APP_DIR/camera_server.py" "$APP_DIR/authproxy.py"

if [ ! -s "$CONF_DIR/password" ]; then
  tr -dc 'a-z0-9' </dev/urandom | head -c 4 >"$CONF_DIR/password"; echo -n '-' >>"$CONF_DIR/password"
  tr -dc 'a-z0-9' </dev/urandom | head -c 4 >>"$CONF_DIR/password"; echo -n '-' >>"$CONF_DIR/password"
  tr -dc 'a-z0-9' </dev/urandom | head -c 4 >>"$CONF_DIR/password"
  NEW_PASSWORD=1
fi
chown root:video "$CONF_DIR/password"; chmod 640 "$CONF_DIR/password"

cp "$APP_DIR/crayons-camera.service" /etc/systemd/system/crayons-camera.service
systemctl daemon-reload
systemctl stop crayons-camera.service 2>/dev/null || true
pkill -f "camera_server.py" 2>/dev/null || true      # stray copies from earlier runs
sleep 1
if ss -ltn 2>/dev/null | grep -q ":${CAMERA_PORT} "; then
  echo "Something else is using port ${CAMERA_PORT} on this Pi:"; ss -ltnp | grep ":${CAMERA_PORT} " || true
  echo "Stop that program (or set CAMERA_PORT in the service file) and run this installer again."; exit 1
fi
systemctl enable crayons-camera.service >/dev/null 2>&1
systemctl restart crayons-camera.service
sleep 3
if ! systemctl is-active --quiet crayons-camera.service; then
  echo "The camera server did not start. Last log lines:"; journalctl -u crayons-camera -n 25 --no-pager; exit 1
fi
echo "Camera server running ($(journalctl -u crayons-camera -n 30 --no-pager 2>/dev/null | grep -o 'Using .*' | tail -1))"

say "Book scanner door"
if systemctl list-unit-files 2>/dev/null | grep -q '^bookscanner.service' || ss -ltn 2>/dev/null | grep -q ':8080 '; then
  cp "$APP_DIR/crayons-scanner.service" /etc/systemd/system/crayons-scanner.service
  systemctl daemon-reload
  systemctl enable crayons-scanner.service >/dev/null 2>&1
  systemctl restart crayons-scanner.service
  sleep 1
  if systemctl is-active --quiet crayons-scanner.service; then
    echo "bookscanner found on port 8080; it will be reachable with the same password at https://${SCANNER_HOSTNAME}"
    HAVE_SCANNER=1
  else
    echo "The scanner door did not start:"; journalctl -u crayons-scanner -n 10 --no-pager
  fi
else
  echo "No bookscanner web UI on this Pi (nothing on port 8080); skipping."
fi

say "Installing cloudflared"
if ! command -v cloudflared >/dev/null; then
  ARCH="$(dpkg --print-architecture)"   # arm64 on Pi 3/4/5 64-bit, armhf on 32-bit
  DEB="$(mktemp /tmp/cloudflared.XXXXXX.deb)"
  curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${ARCH}.deb" -o "$DEB"
  dpkg -i "$DEB" >/dev/null </dev/null || apt-get install -f -y -qq >/dev/null </dev/null
  rm -f "$DEB"
fi
command -v cloudflared >/dev/null || { echo "cloudflared did not install. Check the Pi's internet connection and run this again."; exit 1; }
echo "cloudflared $(cloudflared --version 2>/dev/null | head -1)"

if [ ! -f /root/.cloudflared/cert.pem ]; then
  say "Log in to Cloudflare"
  echo "cloudflared will print a link. Open it on your phone or laptop, sign in to Cloudflare,"
  echo "and pick the zone  ${HOSTNAME_PUBLIC#*.}  when asked. Then come back here."
  cloudflared tunnel login
fi

say "Creating the tunnel"
if ! cloudflared tunnel list --name "$TUNNEL_NAME" --output json 2>/dev/null | grep -q '"id"'; then
  cloudflared tunnel create "$TUNNEL_NAME"
fi
TUNNEL_ID="$(cloudflared tunnel list --name "$TUNNEL_NAME" --output json | python3 -c 'import sys,json;print(json.load(sys.stdin)[0]["id"])')"
CRED="/root/.cloudflared/${TUNNEL_ID}.json"
mkdir -p /etc/cloudflared
cat >/etc/cloudflared/config.yml <<YML
tunnel: ${TUNNEL_ID}
credentials-file: ${CRED}
ingress:
  - hostname: ${HOSTNAME_PUBLIC}
    service: http://localhost:${CAMERA_PORT}
  - hostname: ${SCANNER_HOSTNAME}
    service: http://localhost:${SCANNER_PORT}
  - service: http_status:404
YML
cloudflared tunnel route dns --overwrite-dns "$TUNNEL_NAME" "$HOSTNAME_PUBLIC" || true
cloudflared tunnel route dns --overwrite-dns "$TUNNEL_NAME" "$SCANNER_HOSTNAME" || true
if ! systemctl list-unit-files | grep -q '^cloudflared.service'; then
  cloudflared service install
fi
systemctl enable --now cloudflared
systemctl restart cloudflared

say "Done"
echo "Camera page:   https://${HOSTNAME_PUBLIC}"
[ -n "${HAVE_SCANNER:-}" ] && echo "Book scanner:  https://${SCANNER_HOSTNAME}"
echo "Username:      crayons"
if [ -n "${NEW_PASSWORD:-}" ]; then
  echo "Password:      $(cat "$CONF_DIR/password")"
  echo "Write the password down now. It is stored only in $CONF_DIR/password on this Pi."
else
  echo "Password:      unchanged (see $CONF_DIR/password)"
fi
echo
echo "Useful commands:"
echo "  sudo systemctl status crayons-camera crayons-scanner cloudflared"
echo "  sudo journalctl -u crayons-camera -f"
echo "  curl -fsSL https://crayonsreader.com/pi/install.sh | sudo bash   # re-run any time to update"
}

main "$@"
