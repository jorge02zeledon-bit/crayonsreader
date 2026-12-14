#!/usr/bin/env python3
"""Crayons Reader · password door for the bookscanner web UI.

The bookscanner app (https://github.com/jorge02zeledon-bit/raspberry-pi-beta-camera-scanner)
listens on port 8080 with no login. This small reverse proxy listens on localhost only,
requires the same username/password as the camera server, and forwards everything else
unchanged, including the live MJPEG preview. cloudflared publishes it at
https://scanner.crayonsreader.com.
"""
import base64
import hmac
import http.client
import os
import pathlib
import sys
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("PROXY_HOST", "127.0.0.1")
PORT = int(os.environ.get("PROXY_PORT", "8082"))
TARGET = urllib.parse.urlparse(os.environ.get("PROXY_TARGET", "http://127.0.0.1:8080"))
PASSWORD_FILE = pathlib.Path(os.environ.get("CAMERA_PASSWORD_FILE", "/etc/crayons-camera/password"))
USERNAME = os.environ.get("CAMERA_USER", "crayons")

try:
    PASSWORD = PASSWORD_FILE.read_text().strip()
except FileNotFoundError:
    PASSWORD = ""
if not PASSWORD:
    print(f"No password in {PASSWORD_FILE}; refusing to start.", file=sys.stderr)
    sys.exit(1)

HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
              "transfer-encoding", "upgrade", "host", "authorization"}


class Proxy(BaseHTTPRequestHandler):
    server_version = "CrayonsDoor/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if "/stream" not in (args[0] if args else ""):
            super().log_message(fmt, *args)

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
        self.send_header("WWW-Authenticate", 'Basic realm="Crayons book scanner", charset="UTF-8"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def forward(self):
        if not self.authed():
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        headers["Host"] = TARGET.netloc
        headers["Connection"] = "close"
        headers["X-Forwarded-Proto"] = "https"
        headers["X-Forwarded-Host"] = self.headers.get("Host", "")
        conn = http.client.HTTPConnection(TARGET.hostname, TARGET.port or 80, timeout=30)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
        except OSError as e:
            msg = f"The book scanner on the Pi is not answering ({e}). Is bookscanner.service running?".encode()
            self.send_response(HTTPStatus.BAD_GATEWAY)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)
            conn.close()
            return
        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() in HOP_BY_HOP or k.lower() == "content-length":
                continue
            self.send_header(k, v)
        # We stream and then close, so the client never needs a length.
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        if self.command == "HEAD":
            conn.close()
            return
        try:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            conn.close()

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = forward


if __name__ == "__main__":
    print(f"Crayons door listening on http://{HOST}:{PORT} -> {TARGET.geturl()}")
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer((HOST, PORT), Proxy).serve_forever()
