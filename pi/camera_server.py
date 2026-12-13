#!/usr/bin/env python3
"""Crayons Reader · School Camera

Runs on the Raspberry Pi. Serves a live MJPEG view, takes full-resolution photos,
records video, and keeps a small gallery. Only the Python standard library plus
picamera2 (Pi camera module) or OpenCV (USB webcam) are needed.

The server listens on localhost only; cloudflared publishes it at
https://camera.crayonsreader.com. Every request needs HTTP Basic auth with the
password stored in PASSWORD_FILE.
"""
import base64
import datetime as dt
import hmac
import io
import json
import mimetypes
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("CAMERA_HOST", "127.0.0.1")
PORT = int(os.environ.get("CAMERA_PORT", "8080"))
MEDIA_DIR = pathlib.Path(os.environ.get("CAMERA_MEDIA", "/var/lib/crayons-camera/media"))
PASSWORD_FILE = pathlib.Path(os.environ.get("CAMERA_PASSWORD_FILE", "/etc/crayons-camera/password"))
USERNAME = os.environ.get("CAMERA_USER", "crayons")
SITE_NAME = "Crayons Reader · School Camera"
STARTED = time.time()

MEDIA_DIR.mkdir(parents=True, exist_ok=True)


def read_password():
    try:
        return PASSWORD_FILE.read_text().strip()
    except FileNotFoundError:
        return ""


PASSWORD = read_password()
if not PASSWORD:
    print(f"No password in {PASSWORD_FILE}; refusing to start.", file=sys.stderr)
    sys.exit(1)


def stamp():
    return dt.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


# --------------------------------------------------------------------------- camera backends
class FrameBuffer(io.BufferedIOBase):
    """Receives JPEG frames from the encoder and hands the latest one to viewers."""

    def __init__(self):
        self.frame = None
        self.cond = threading.Condition()

    def write(self, buf):
        with self.cond:
            self.frame = bytes(buf)
            self.cond.notify_all()
        return len(buf)

    def wait(self, timeout=5):
        with self.cond:
            self.cond.wait(timeout)
            return self.frame


class PiCamera:
    """Raspberry Pi camera module via picamera2: MJPEG preview + H264 recording at the same time."""

    name = "Raspberry Pi camera module"

    def __init__(self):
        from picamera2 import Picamera2  # noqa
        from picamera2.encoders import H264Encoder, MJPEGEncoder, Quality
        from picamera2.outputs import FfmpegOutput, FileOutput

        self._H264Encoder, self._FfmpegOutput, self._Quality = H264Encoder, FfmpegOutput, Quality
        self.cam = Picamera2()
        still = self.cam.sensor_resolution
        main_size = (min(still[0], 2304), min(still[1], 1296))
        cfg = self.cam.create_video_configuration(
            main={"size": main_size, "format": "YUV420"},
            lores={"size": (960, 540), "format": "YUV420"},
            controls={"FrameRate": 25},
        )
        self.cam.configure(cfg)
        self.frames = FrameBuffer()
        self.preview_encoder = MJPEGEncoder(bitrate=6_000_000)
        self.cam.start()
        self.cam.start_encoder(self.preview_encoder, FileOutput(self.frames), name="lores")
        self.recorder = None
        self.record_path = None
        self.lock = threading.Lock()

    def latest_jpeg(self):
        return self.frames.wait()

    def take_photo(self):
        path = MEDIA_DIR / f"photo_{stamp()}.jpg"
        with self.lock:
            self.cam.capture_file(str(path), name="main", format="jpeg")
        return path.name

    def start_recording(self):
        with self.lock:
            if self.recorder:
                return self.record_path.name
            path = MEDIA_DIR / f"video_{stamp()}.mp4"
            self.recorder = self._H264Encoder(bitrate=5_000_000)
            self.cam.start_encoder(self.recorder, self._FfmpegOutput(str(path)), name="main", quality=self._Quality.HIGH)
            self.record_path = path
            return path.name

    def stop_recording(self):
        with self.lock:
            if not self.recorder:
                return None
            self.cam.stop_encoder(self.recorder)
            name = self.record_path.name
            self.recorder, self.record_path = None, None
            return name

    @property
    def recording(self):
        return self.record_path.name if self.recorder else None


class UsbCamera:
    """Any V4L2 webcam via OpenCV. Preview and recording share one capture loop."""

    name = "USB webcam"

    def __init__(self):
        import cv2  # noqa

        self.cv2 = cv2
        self.cap = cv2.VideoCapture(int(os.environ.get("CAMERA_INDEX", "0")))
        if not self.cap.isOpened():
            raise RuntimeError("no webcam")
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
        self.frames = FrameBuffer()
        self.last_bgr = None
        self.writer = None
        self.record_path = None
        self.lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        fps = self.cap.get(self.cv2.CAP_PROP_FPS) or 20
        while True:
            ok, frame = self.cap.read()
            if not ok:
                time.sleep(0.05)
                continue
            self.last_bgr = frame
            with self.lock:
                if self.writer:
                    self.writer.write(frame)
            small = self.cv2.resize(frame, (960, int(960 * frame.shape[0] / frame.shape[1])))
            ok, jpg = self.cv2.imencode(".jpg", small, [int(self.cv2.IMWRITE_JPEG_QUALITY), 80])
            if ok:
                self.frames.write(jpg.tobytes())
            time.sleep(max(0, 1 / fps - 0.01))

    def latest_jpeg(self):
        return self.frames.wait()

    def take_photo(self):
        if self.last_bgr is None:
            raise RuntimeError("no frame yet")
        path = MEDIA_DIR / f"photo_{stamp()}.jpg"
        self.cv2.imwrite(str(path), self.last_bgr, [int(self.cv2.IMWRITE_JPEG_QUALITY), 92])
        return path.name

    def start_recording(self):
        with self.lock:
            if self.writer:
                return self.record_path.name
            if self.last_bgr is None:
                raise RuntimeError("no frame yet")
            h, w = self.last_bgr.shape[:2]
            fps = self.cap.get(self.cv2.CAP_PROP_FPS) or 20
            path = MEDIA_DIR / f"video_{stamp()}.mp4"
            self.writer = self.cv2.VideoWriter(str(path), self.cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
            self.record_path = path
            return path.name

    def stop_recording(self):
        with self.lock:
            if not self.writer:
                return None
            self.writer.release()
            name = self.record_path.name
            self.writer, self.record_path = None, None
            return name

    @property
    def recording(self):
        return self.record_path.name if self.writer else None


class FakeCamera:
    """Test backend (CAMERA_BACKEND=fake): draws a moving clock so the server can be exercised with no camera."""

    name = "Test pattern (no camera)"

    def __init__(self):
        from PIL import Image, ImageDraw  # noqa

        self.Image, self.ImageDraw = Image, ImageDraw
        self.frames = FrameBuffer()
        self.record_path = None
        self.lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True).start()

    def _render(self, size):
        im = self.Image.new("RGB", size, (246, 243, 238))
        d = self.ImageDraw.Draw(im)
        t = time.time()
        x = int((t * 60) % size[0])
        d.rectangle([x, size[1] // 3, x + size[0] // 8, size[1] * 2 // 3], fill=(226, 87, 76))
        d.text((20, 20), dt.datetime.now().strftime("%H:%M:%S"), fill=(31, 41, 55))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        return buf.getvalue()

    def _loop(self):
        while True:
            self.frames.write(self._render((960, 540)))
            time.sleep(0.1)

    def latest_jpeg(self):
        return self.frames.wait()

    def take_photo(self):
        path = MEDIA_DIR / f"photo_{stamp()}.jpg"
        path.write_bytes(self._render((1920, 1080)))
        return path.name

    def start_recording(self):
        with self.lock:
            if self.record_path:
                return self.record_path.name
            self.record_path = MEDIA_DIR / f"video_{stamp()}.mp4"
            self.record_path.write_bytes(b"")
            return self.record_path.name

    def stop_recording(self):
        with self.lock:
            if not self.record_path:
                return None
            name = self.record_path.name
            self.record_path = None
            return name

    @property
    def recording(self):
        return self.record_path.name if self.record_path else None


def open_camera():
    errors = []
    backends = {"pi": (PiCamera,), "usb": (UsbCamera,), "fake": (FakeCamera,)}.get(
        os.environ.get("CAMERA_BACKEND", "auto"), (PiCamera, UsbCamera)
    )
    for backend in backends:
        try:
            cam = backend()
            print(f"Using {cam.name}")
            return cam
        except Exception as e:  # noqa
            errors.append(f"{backend.__name__}: {e}")
    print("Could not open any camera:\n  " + "\n  ".join(errors), file=sys.stderr)
    sys.exit(1)


camera = open_camera()


# --------------------------------------------------------------------------- web UI
PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(title)s</title>
<style>
:root{--ink:#1f2937;--muted:#6b7280;--line:#e5e1da;--accent:#e2574c;--bg:#f6f3ee;--card:#fff}
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;background:var(--bg);color:var(--ink)}
header{display:flex;align-items:center;justify-content:space-between;padding:12px 16px;background:var(--card);border-bottom:1px solid var(--line)}
header strong{font-size:17px}header small{display:block;color:var(--muted);font-size:12px}
.status{font-size:13px;color:var(--muted)}.status .dot{display:inline-block;width:9px;height:9px;border-radius:50%%;background:#9ca3af;margin-right:6px;vertical-align:middle}
.status.live .dot{background:#16a34a}.status.rec .dot{background:var(--accent);animation:blink 1s infinite}@keyframes blink{50%%{opacity:.3}}
main{max-width:1000px;margin:0 auto;padding:16px;display:grid;gap:16px}
.card{background:var(--card);border-radius:16px;box-shadow:0 1px 2px rgba(0,0,0,.05),0 8px 24px rgba(31,41,55,.08);overflow:hidden}
.view{background:#111;aspect-ratio:16/9;position:relative}.view img{width:100%%;height:100%%;object-fit:contain;display:block}
.view .off{position:absolute;inset:0;display:none;align-items:center;justify-content:center;color:#fff;text-align:center;padding:24px}
.view.offline .off{display:flex}.view.offline img{opacity:.2}
.bar{display:flex;flex-wrap:wrap;gap:8px;padding:12px 16px;align-items:center}
.btn{border:1px solid var(--line);background:var(--card);color:var(--ink);padding:10px 16px;border-radius:12px;cursor:pointer;font:inherit;font-weight:600;font-size:15px}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}.btn.rec{background:#111;border-color:#111;color:#fff}.btn:disabled{opacity:.45;cursor:not-allowed}
.spacer{flex:1}.muted{color:var(--muted);font-size:13px}
.gallery{padding:16px}.gallery h2{margin:0 0 12px;font-size:17px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px}
.item{background:var(--bg);border-radius:12px;padding:8px;display:grid;gap:6px;font-size:12px}.item img,.item video{width:100%%;aspect-ratio:4/3;object-fit:cover;border-radius:8px;background:#000;display:block}
.item .row{display:flex;gap:4px}.item a,.item button{flex:1;text-align:center;border:0;background:var(--card);border-radius:8px;padding:6px 0;font:inherit;font-size:12px;color:var(--ink);text-decoration:none;cursor:pointer}
.toast{position:fixed;left:50%%;bottom:24px;transform:translateX(-50%%);background:var(--ink);color:#fff;padding:10px 16px;border-radius:999px;font-size:14px;opacity:0;transition:opacity .2s;pointer-events:none}.toast.show{opacity:1}
</style></head><body>
<header><div><strong>Crayons Reader</strong><small>School camera · %(camera)s</small></div><div id="status" class="status"><span class="dot"></span><span id="status-text">connecting…</span></div></header>
<main>
<section class="card">
  <div class="view" id="view"><img id="stream" alt="Live camera"><div class="off">The camera is not reachable right now. The Pi may be off or the school network may be down.</div></div>
  <div class="bar">
    <button class="btn primary" id="photo">📷 Take photo</button>
    <button class="btn" id="record">⏺ Start recording</button>
    <span id="rectime" class="muted"></span>
    <span class="spacer"></span>
    <span id="disk" class="muted"></span>
  </div>
</section>
<section class="card gallery"><h2>Saved on the Pi</h2><div id="grid" class="grid"></div><p id="empty" class="muted">Photos and videos you take show up here. Download them to keep a copy at home.</p></section>
</main>
<div class="toast" id="toast"></div>
<script>
const $=(i)=>document.getElementById(i);
const stream=$('stream'),view=$('view'),status=$('status'),statusText=$('status-text');
let recording=null,recStart=0,timer=null;
function connect(){stream.src='/stream.mjpg?t='+Date.now();}
stream.onerror=()=>{view.classList.add('offline');setTimeout(connect,3000);};
stream.onload=()=>view.classList.remove('offline');
connect();
function toast(m){const t=$('toast');t.textContent=m;t.classList.add('show');clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove('show'),2200);}
async function api(path,method='GET'){const r=await fetch(path,{method,cache:'no-store'});if(!r.ok)throw new Error(await r.text());return r.json();}
function fmt(b){return b>1e9?(b/1e9).toFixed(1)+' GB':(b/1e6).toFixed(0)+' MB';}
function setStatus(s){status.className='status '+(s.recording?'rec':'live');statusText.textContent=s.recording?'recording':'live';$('disk').textContent='Free space: '+fmt(s.disk_free);recording=s.recording;$('record').textContent=recording?'⏹ Stop recording':'⏺ Start recording';$('record').className='btn '+(recording?'rec':'');if(recording&&!timer){recStart=Date.now()-(s.recording_seconds||0)*1000;timer=setInterval(()=>{const sec=Math.floor((Date.now()-recStart)/1000);$('rectime').textContent=String(Math.floor(sec/60)).padStart(2,'0')+':'+String(sec%%60).padStart(2,'0');},500);}if(!recording&&timer){clearInterval(timer);timer=null;$('rectime').textContent='';}}
async function refresh(){try{setStatus(await api('/api/status'));view.classList.remove('offline');}catch(e){status.className='status';statusText.textContent='offline';view.classList.add('offline');}}
async function gallery(){try{const items=await api('/api/media');const g=$('grid');g.textContent='';$('empty').hidden=items.length>0;for(const it of items){const d=document.createElement('div');d.className='item';const url='/media/'+encodeURIComponent(it.name);d.innerHTML=(it.name.endsWith('.mp4')?`<video src="${url}" preload="metadata" controls></video>`:`<a href="${url}" target="_blank"><img src="${url}" loading="lazy" alt=""></a>`)+`<div>${it.name.replace(/\\.(jpg|mp4)$/,'').replace('photo_','📷 ').replace('video_','🎬 ').replace('_',' ')}<br><span class="muted">${fmt(it.size)}</span></div><div class="row"><a href="${url}" download>Download</a><button data-n="${it.name}">Delete</button></div>`;d.querySelector('button').onclick=async(e)=>{if(!confirm('Delete '+it.name+' from the Pi?'))return;await api('/api/media/'+encodeURIComponent(it.name),'DELETE');gallery();};g.appendChild(d);}}catch(e){}}
$('photo').onclick=async()=>{$('photo').disabled=true;try{const r=await api('/api/photo','POST');toast('Saved '+r.name);gallery();}catch(e){toast('Photo failed: '+e.message);}finally{$('photo').disabled=false;}};
$('record').onclick=async()=>{$('record').disabled=true;try{const r=await api(recording?'/api/record/stop':'/api/record/start','POST');toast(recording?'Saved '+r.name:'Recording…');await refresh();if(!recording)gallery();}catch(e){toast('Recording failed: '+e.message);}finally{$('record').disabled=false;}};
refresh();gallery();setInterval(refresh,5000);
</script></body></html>"""


# --------------------------------------------------------------------------- HTTP server
class Handler(BaseHTTPRequestHandler):
    server_version = "CrayonsCamera/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quieter logs: skip the stream chunks
        if "stream.mjpg" not in (args[0] if args else ""):
            super().log_message(fmt, *args)

    # ---- auth
    def authed(self):
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(hdr[6:]).decode().partition(":")
            except Exception:  # noqa
                user, pw = "", ""
            if hmac.compare_digest(user, USERNAME) and hmac.compare_digest(pw, PASSWORD):
                return True
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("WWW-Authenticate", 'Basic realm="Crayons school camera", charset="UTF-8"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    # ---- helpers
    def send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def media_path(self, raw):
        name = urllib.parse.unquote(raw)
        if "/" in name or name.startswith(".") or not name:
            return None
        p = MEDIA_DIR / name
        return p if p.is_file() else None

    # ---- routes
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self.authed():
            return
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            return self.send(200, PAGE % {"title": SITE_NAME, "camera": camera.name}, "text/html; charset=utf-8")
        if path == "/stream.mjpg":
            return self.stream()
        if path == "/snapshot.jpg":
            frame = camera.latest_jpeg()
            return self.send(200, frame or b"", "image/jpeg") if frame else self.send(503, {"error": "no frame"})
        if path == "/api/status":
            rec = camera.recording
            return self.send(200, {
                "camera": camera.name,
                "recording": rec,
                "recording_seconds": time.time() - RECORD_STARTED[0] if rec else 0,
                "uptime": time.time() - STARTED,
                "disk_free": shutil.disk_usage(MEDIA_DIR).free,
            })
        if path == "/api/media":
            items = []
            for p in sorted(MEDIA_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if p.is_file() and p.suffix in (".jpg", ".mp4"):
                    items.append({"name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime})
            return self.send(200, items)
        if path.startswith("/media/"):
            p = self.media_path(path[len("/media/"):])
            if not p:
                return self.send(404, {"error": "not found"})
            return self.serve_file(p)
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        if not self.authed():
            return
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/photo":
                return self.send(200, {"name": camera.take_photo()})
            if path == "/api/record/start":
                name = camera.start_recording()
                RECORD_STARTED[0] = time.time()
                return self.send(200, {"name": name})
            if path == "/api/record/stop":
                return self.send(200, {"name": camera.stop_recording()})
        except Exception as e:  # noqa
            return self.send(500, {"error": str(e)})
        return self.send(404, {"error": "not found"})

    def do_DELETE(self):
        if not self.authed():
            return
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/media/"):
            p = self.media_path(path[len("/api/media/"):])
            if not p:
                return self.send(404, {"error": "not found"})
            if camera.recording == p.name:
                return self.send(409, {"error": "still recording"})
            p.unlink()
            return self.send(200, {"deleted": p.name})
        return self.send(404, {"error": "not found"})

    def serve_file(self, p):
        size = p.stat().st_size
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else max(0, size - int(b))
            end = int(b) if (b and a) else end
            code = 206
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with p.open("rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(1 << 16, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def stream(self):
        self.send_response(200)
        self.send_header("Age", "0")
        self.send_header("Cache-Control", "no-cache, private")
        self.send_header("Pragma", "no-cache")
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=FRAME")
        self.end_headers()
        try:
            while True:
                frame = camera.latest_jpeg()
                if frame is None:
                    continue
                self.wfile.write(b"--FRAME\r\n")
                self.wfile.write(b"Content-Type: image/jpeg\r\nContent-Length: " + str(len(frame)).encode() + b"\r\n\r\n")
                self.wfile.write(frame)
                self.wfile.write(b"\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass


RECORD_STARTED = [0.0]

if __name__ == "__main__":
    print(f"{SITE_NAME} listening on http://{HOST}:{PORT}  media={MEDIA_DIR}")
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
