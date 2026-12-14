# School camera (Raspberry Pi)

Lets you watch the classroom camera live from home at **https://camera.crayonsreader.com**, take photos and record videos, and download them. The Pi needs internet access at the school; nothing has to be opened on the school's router because the Pi makes an outbound Cloudflare Tunnel.

## What you need

- Raspberry Pi (3, 4, 5 or Zero 2 W) running Raspberry Pi OS Bookworm or newer
- A Raspberry Pi Camera Module (any version) **or** a USB webcam
- The Pi connected to the school Wi-Fi or Ethernet
- Your Cloudflare login (the account that owns crayonsreader.com)

## Install (about 10 minutes)

On the Pi, open a terminal and run:

```bash
curl -fsSL https://crayonsreader.com/pi/install.sh | sudo bash
```

Part way through, the installer prints a Cloudflare login link. Open it on your phone or laptop, sign in, choose **crayonsreader.com**, and the installer continues on its own.

At the end it prints the camera page address, the username `crayons`, and a generated password. **Write the password down**, it is only stored on the Pi in `/etc/crayons-camera/password`.

## Your existing bookscanner

If the Pi already runs the bookscanner web UI from the raspberry-pi-beta-camera-scanner project on port 8080, the installer notices and publishes it too, behind the same username and password, at **https://scanner.crayonsreader.com**. The bookscanner itself is not changed.

## Using it

Open https://camera.crayonsreader.com from anywhere, enter the username and password, and you get:

- the live view
- **Take photo**, saved at full camera resolution
- **Start / Stop recording**, saved as MP4
- a gallery of everything saved on the Pi, with download and delete

Files live on the Pi's SD card in `/var/lib/crayons-camera/media`. Download the ones you want to keep and delete the rest so the card does not fill up.

## Day to day

- The Pi can be turned off and on freely. Both services start on boot.
- If the page says the camera is offline, the Pi is off or the school network is down.
- To change the password: `sudo nano /etc/crayons-camera/password` then `sudo systemctl restart crayons-camera`.
- To update to the latest version: run the install command again.
- Logs: `sudo journalctl -u crayons-camera -f` and `sudo journalctl -u cloudflared -f`.

## Extra protection (recommended)

Right now the only lock is the password. For a second layer, enable **Cloudflare Zero Trust** in your Cloudflare dashboard (free for up to 50 users), add an **Access application** for `camera.crayonsreader.com`, and allow only your email. Visitors then have to pass a Cloudflare email code before they even reach the password prompt.

## Testing without a camera

```bash
CAMERA_BACKEND=fake CAMERA_MEDIA=/tmp/cam CAMERA_PASSWORD_FILE=/tmp/pw python3 camera_server.py
```

with any password written to `/tmp/pw`. It serves a moving test pattern on http://127.0.0.1:8080.
