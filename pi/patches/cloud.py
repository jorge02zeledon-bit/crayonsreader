"""Sync the local library to CrayonsTutor on myccspro.com.

Pairing (once):  bookscanner cloud-connect 12345678   (the code from the Library screen)
Then every capture is pushed within a minute by the web UI's background thread, or on demand
with `bookscanner sync`. The connection lives in ~/.config/bookscanner/cloud.json; the local
database remembers which pages have been sent (tables cloud_books / cloud_pages).
"""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Optional

from .db import Database

log = logging.getLogger(__name__)

DEFAULT_URL = "https://www.myccspro.com"
CONFIG_PATH = Path(os.environ.get("BOOKSCANNER_CLOUD_FILE", "~/.config/bookscanner/cloud.json")).expanduser()
MAX_UPLOAD = 3_500_000  # the site refuses pages over 4 MB; re-encode above this
TIMEOUT = 60


# ------------------------------------------------------------------ connection file
def load_connection() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text())
    except (OSError, ValueError):
        return {}


def save_connection(data: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_PATH)


def is_connected() -> bool:
    c = load_connection()
    return bool(c.get("token") and c.get("url"))


# ------------------------------------------------------------------ HTTP
class CloudError(Exception):
    pass


def _request(method: str, path: str, token: Optional[str], body: Optional[bytes] = None, content_type: Optional[str] = None, url: Optional[str] = None) -> dict:
    base = (url or load_connection().get("url") or DEFAULT_URL).rstrip("/")
    req = urllib.request.Request(base + path, data=body, method=method)
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", "bookscanner-sync/1.0")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if content_type:
        req.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error") or f"HTTP {e.code}"
        except Exception:  # noqa: BLE001
            msg = f"HTTP {e.code}"
        raise CloudError(f"{msg} ({e.code})") from None
    except (urllib.error.URLError, socket.timeout, OSError) as e:
        raise CloudError(f"cannot reach {base}: {e}") from None


def _multipart(fields: dict, file: Optional[tuple] = None) -> tuple[bytes, str]:
    boundary = "----bookscanner" + uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        if v is None:
            continue
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n".encode()
        out += str(v).encode()
        out += b"\r\n"
    if file:
        name, data, mime = file
        out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\nContent-Type: {mime}\r\n\r\n".encode()
        out += data
        out += b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


# ------------------------------------------------------------------ pairing / status
def connect(code: str, name: Optional[str] = None, url: Optional[str] = None) -> dict:
    """Turn a pairing code from the Library screen into a stored token."""
    name = name or f"Pi scanner ({socket.gethostname()})"
    data = _request("POST", "/api/tutor/scanner/pair", None, json.dumps({"code": code.strip(), "name": name}).encode(), "application/json", url=url)
    save_connection({"url": (url or DEFAULT_URL).rstrip("/"), "token": data["token"], "scanner_id": data.get("scannerId"), "name": data.get("name", name), "connected_at": time.time()})
    return data


def disconnect() -> None:
    try:
        CONFIG_PATH.unlink()
    except FileNotFoundError:
        pass


def status() -> dict:
    c = load_connection()
    if not c.get("token"):
        raise CloudError("not connected: run  bookscanner cloud-connect <code>")
    return _request("GET", "/api/tutor/scanner/status", c["token"])


# ------------------------------------------------------------------ local bookkeeping
SYNC_SCHEMA = """
CREATE TABLE IF NOT EXISTS cloud_books (
    book_id        INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
    cloud_book_id  INTEGER NOT NULL,
    synced_at      TEXT NOT NULL,
    book_updated_at TEXT
);
CREATE TABLE IF NOT EXISTS cloud_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cloud_pages (
    page_id        INTEGER PRIMARY KEY REFERENCES pages(id) ON DELETE CASCADE,
    cloud_page_id  INTEGER,
    synced_at      TEXT NOT NULL
);
"""


def ensure_tables(db: Database) -> None:
    with db.conn:
        db.conn.executescript(SYNC_SCHEMA)


def library_id(db: Database) -> str:
    """A random id for this local library, minted once. Book ids restart at 1 after a wipe,
    so the cloud keys books by library id + book id and a wiped library never merges into old books."""
    ensure_tables(db)
    row = db.conn.execute("SELECT value FROM cloud_meta WHERE key='library_id'").fetchone()
    if row:
        return row[0]
    lid = uuid.uuid4().hex[:12]
    with db.conn:
        db.conn.execute("INSERT INTO cloud_meta (key, value) VALUES ('library_id', ?)", (lid,))
    return lid


def pending_counts(db: Database) -> dict:
    ensure_tables(db)
    pages = db.conn.execute("SELECT COUNT(*) FROM pages p WHERE p.book_id IS NOT NULL AND p.id NOT IN (SELECT page_id FROM cloud_pages)").fetchone()[0]
    books = db.conn.execute("SELECT COUNT(*) FROM books b WHERE b.id NOT IN (SELECT book_id FROM cloud_books)").fetchone()[0]
    return {"pages": int(pages), "books": int(books)}


def _image_payload(path: str) -> tuple[bytes, str]:
    data = Path(path).read_bytes()
    mime = mimetypes.guess_type(path)[0] or "image/jpeg"
    if len(data) <= MAX_UPLOAD:
        return data, mime
    import cv2  # noqa: WPS433

    img = cv2.imread(path)
    if img is None:
        raise CloudError(f"cannot read {path}")
    for scale, q in ((1.0, 85), (0.8, 85), (0.66, 82), (0.5, 80)):
        small = img if scale == 1.0 else cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, q])
        if ok and len(buf) <= MAX_UPLOAD:
            return buf.tobytes(), "image/jpeg"
    raise CloudError(f"{path} is still over 3.5 MB after resizing")


# ------------------------------------------------------------------ the sync itself
_lock = threading.Lock()


def sync_once(db: Database, limit: int = 200, progress=None) -> dict:
    """Push every book and page not sent yet. Safe to call repeatedly; returns counts."""
    c = load_connection()
    if not c.get("token"):
        raise CloudError("not connected")
    if not _lock.acquire(blocking=False):
        return {"skipped": True, "reason": "a sync is already running"}
    try:
        ensure_tables(db)
        token = c["token"]
        lid = library_id(db)
        sent_books = sent_pages = failed = 0
        errors: list[str] = []

        # 1. books the cloud does not know yet, or whose details changed here
        # book_updated_at holds a fingerprint of the details last sent, so any change (even within
        # the same second as the scan) is sent again; the cloud only fills in blanks.
        rows = db.conn.execute(
            """SELECT b.*, cb.cloud_book_id, cb.book_updated_at AS sent_fingerprint FROM books b
               LEFT JOIN cloud_books cb ON cb.book_id = b.id"""
        ).fetchall()
        for b in rows:
            authors = ", ".join(json.loads(b["authors"] or "[]")) if (b["authors"] or "").startswith("[") else (b["authors"] or "")
            payload = {"externalId": f"{lid}:{b['id']}", "title": b["title"] or "", "isbn": b["isbn13"], "authors": authors or None, "gradeBand": b["grade"], "subject": b["subject"]}
            fingerprint = json.dumps(payload, sort_keys=True)
            if b["cloud_book_id"] is not None and b["sent_fingerprint"] == fingerprint:
                continue
            try:
                data = _request("POST", "/api/tutor/scanner/book", token, json.dumps(payload).encode(), "application/json")
                with db.conn:
                    db.conn.execute(
                        "INSERT INTO cloud_books (book_id, cloud_book_id, synced_at, book_updated_at) VALUES (?,?,?,?) ON CONFLICT(book_id) DO UPDATE SET cloud_book_id=excluded.cloud_book_id, synced_at=excluded.synced_at, book_updated_at=excluded.book_updated_at",
                        (b["id"], int(data["bookId"]), _now(), fingerprint),
                    )
                sent_books += 1
            except CloudError as e:
                failed += 1
                errors.append(f"book #{b['id']}: {e}")
                if "cannot reach" in str(e) or "(401)" in str(e):
                    return _summary(sent_books, sent_pages, failed, errors)

        # 2. pages not sent yet, oldest first
        pages = db.conn.execute(
            """SELECT p.*, cb.cloud_book_id FROM pages p JOIN cloud_books cb ON cb.book_id = p.book_id
               WHERE p.id NOT IN (SELECT page_id FROM cloud_pages) ORDER BY p.id LIMIT ?""",
            (limit,),
        ).fetchall()
        for i, p in enumerate(pages, start=1):
            try:
                if not os.path.exists(p["image_path"]):
                    with db.conn:
                        db.conn.execute("INSERT OR REPLACE INTO cloud_pages (page_id, cloud_page_id, synced_at) VALUES (?,?,?)", (p["id"], None, _now()))
                    continue
                data, mime = _image_payload(p["image_path"])
                fields = {"bookId": p["cloud_book_id"], "pageNumber": p["page_number"], "ocrText": (p["ocr_text"] or "").strip() or None, "sharpness": p["sharpness"], "ocrWords": p["ocr_words"] if "ocr_words" in p.keys() else None}
                body, ctype = _multipart(fields, (f"page-{p['page_number']:04d}.jpg", data, mime))
                res = _request("POST", "/api/tutor/scanner/page", token, body, ctype)
                with db.conn:
                    db.conn.execute("INSERT OR REPLACE INTO cloud_pages (page_id, cloud_page_id, synced_at) VALUES (?,?,?)", (p["id"], res.get("pageId"), _now()))
                sent_pages += 1
                if progress:
                    progress(i, len(pages), p)
            except CloudError as e:
                failed += 1
                errors.append(f"page #{p['id']}: {e}")
                if "cannot reach" in str(e) or "(401)" in str(e):
                    break
        return _summary(sent_books, sent_pages, failed, errors)
    finally:
        _lock.release()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _summary(books: int, pages: int, failed: int, errors: list[str]) -> dict:
    return {"books": books, "pages": pages, "failed": failed, "errors": errors[:5], "at": _now()}


# ------------------------------------------------------------------ background thread for the web UI
class SyncWorker:
    """Runs sync_once every `interval` seconds while connected; the web UI shows its last result."""

    def __init__(self, db: Database, interval: int = 60):
        self.db = db
        self.interval = interval
        self.last: Optional[dict] = None
        self.last_error: Optional[str] = None
        self.running = False
        self._wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    def kick(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while True:
            self._wake.wait(self.interval)
            self._wake.clear()
            if not is_connected():
                continue
            self.running = True
            try:
                self.last = sync_once(self.db)
                self.last_error = self.last["errors"][0] if self.last.get("errors") else None
            except CloudError as e:
                self.last_error = str(e)
            except sqlite3.Error as e:
                self.last_error = f"database: {e}"
            finally:
                self.running = False

    def state(self) -> dict:
        c = load_connection()
        return {"connected": bool(c.get("token")), "url": c.get("url"), "name": c.get("name"), "running": self.running, "last": self.last, "last_error": self.last_error, "pending": pending_counts(self.db)}
