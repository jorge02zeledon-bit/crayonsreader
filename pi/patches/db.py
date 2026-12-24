"""SQLite storage. One file, three tables:

books     - one row per ISBN (metadata from Open Library or typed by hand)
sessions  - a scanning session (a sitting at the scanner)
pages     - every captured image, linked to a book and a session, with OCR text

Full-text search over OCR text is provided by an FTS5 virtual table when the
SQLite build supports it (Raspberry Pi OS does).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional

from .isbn import BookMetadata

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id            INTEGER PRIMARY KEY,
    isbn13        TEXT UNIQUE,
    title         TEXT,
    authors       TEXT,          -- JSON list
    publisher     TEXT,
    publish_date  TEXT,
    pages         INTEGER,
    cover_url     TEXT,
    source        TEXT,
    notes         TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY,
    started_at  TEXT NOT NULL,
    ended_at    TEXT,
    device      TEXT,
    camera      TEXT,
    mode        TEXT,            -- normal | pinhole | mock
    notes       TEXT
);
CREATE TABLE IF NOT EXISTS pages (
    id            INTEGER PRIMARY KEY,
    book_id       INTEGER REFERENCES books(id) ON DELETE SET NULL,
    session_id    INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    page_number   INTEGER,
    image_path    TEXT NOT NULL,
    ocr_text      TEXT,
    ocr_conf      REAL,
    skew_degrees  REAL,
    sharpness     REAL,
    width         INTEGER,
    height        INTEGER,
    captured_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pages_book ON pages(book_id, page_number);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(ocr_text, content='pages', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN
  INSERT INTO pages_fts(rowid, ocr_text) VALUES (new.id, new.ocr_text);
END;
CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN
  INSERT INTO pages_fts(pages_fts, rowid, ocr_text) VALUES('delete', old.id, old.ocr_text);
END;
CREATE TRIGGER IF NOT EXISTS pages_au AFTER UPDATE ON pages BEGIN
  INSERT INTO pages_fts(pages_fts, rowid, ocr_text) VALUES('delete', old.id, old.ocr_text);
  INSERT INTO pages_fts(rowid, ocr_text) VALUES (new.id, new.ocr_text);
END;
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class PageRecord:
    image_path: str
    width: int
    height: int
    book_id: Optional[int] = None
    session_id: Optional[int] = None
    page_number: Optional[int] = None
    ocr_text: Optional[str] = None
    ocr_conf: Optional[float] = None
    skew_degrees: Optional[float] = None
    sharpness: Optional[float] = None
    ocr_words: Optional[str] = None   # JSON word boxes from ocr.py, for the text layer in the online reader


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # The web UI serves requests from worker threads, so the connection must be shareable.
        # Python's sqlite3 serialises access when threadsafety allows it; we add our own lock for writes.
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.fts = False
        self._init_schema()

    def _init_schema(self) -> None:
        with self.conn:
            self.conn.executescript(SCHEMA)
            try:
                self.conn.executescript(FTS_SCHEMA)
                self.fts = True
            except sqlite3.OperationalError:
                self.fts = False
        self._migrate()

    # Columns added after the first release. ALTER TABLE is idempotent here because we check first.
    BOOK_EXTRA_COLUMNS = {
        "status": "TEXT NOT NULL DEFAULT 'scanning'",   # scanning | done
        "grade": "TEXT",
        "subject": "TEXT",
    }

    def _migrate(self) -> None:
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(books)")}
        with self.conn:
            for col, decl in self.BOOK_EXTRA_COLUMNS.items():
                if col not in have:
                    self.conn.execute(f"ALTER TABLE books ADD COLUMN {col} {decl}")
            page_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(pages)")}
            if "ocr_words" not in page_cols:
                self.conn.execute("ALTER TABLE pages ADD COLUMN ocr_words TEXT")

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            with self.conn:
                yield self.conn

    # ------------------------------------------------------------- books
    def upsert_book(self, meta: BookMetadata, notes: Optional[str] = None) -> int:
        ts = now_iso()
        with self.tx() as c:
            row = c.execute("SELECT id FROM books WHERE isbn13 = ?", (meta.isbn13,)).fetchone()
            if row:
                c.execute(
                    """UPDATE books SET title=COALESCE(?, title), authors=COALESCE(?, authors),
                       publisher=COALESCE(?, publisher), publish_date=COALESCE(?, publish_date),
                       pages=COALESCE(?, pages), cover_url=COALESCE(?, cover_url),
                       source=CASE WHEN ? IN ('openlibrary','manual') THEN ? ELSE source END,
                       notes=COALESCE(?, notes), updated_at=? WHERE id=?""",
                    (meta.title, json.dumps(meta.authors) if meta.authors else None, meta.publisher,
                     meta.publish_date, meta.pages, meta.cover_url, meta.source, meta.source, notes, ts, row["id"]),
                )
                return int(row["id"])
            cur = c.execute(
                """INSERT INTO books (isbn13,title,authors,publisher,publish_date,pages,cover_url,source,notes,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (meta.isbn13, meta.title, json.dumps(meta.authors), meta.publisher, meta.publish_date,
                 meta.pages, meta.cover_url, meta.source, notes, ts, ts),
            )
            return int(cur.lastrowid)

    def add_untitled_book(self, title: Optional[str] = None) -> int:
        """A book with no ISBN (old books, pamphlets). isbn13 stays NULL."""
        ts = now_iso()
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO books (isbn13,title,authors,source,created_at,updated_at) VALUES (NULL,?,?,?,?,?)",
                (title, "[]", "manual", ts, ts),
            )
            return int(cur.lastrowid)

    def get_book(self, book_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()

    def find_book_by_isbn(self, isbn13: str) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM books WHERE isbn13=?", (isbn13,)).fetchone()

    def list_books(self, query: Optional[str] = None, status: Optional[str] = None) -> List[sqlite3.Row]:
        """Books with page counts, cover page id and last capture time; newest activity first."""
        sql = """SELECT b.*, COUNT(p.id) AS page_count, MIN(p.id) AS cover_page_id, MAX(p.captured_at) AS last_captured_at
                 FROM books b LEFT JOIN pages p ON p.book_id = b.id"""
        where, args = [], []
        if query:
            like = f"%{query.strip()}%"
            where.append("(b.title LIKE ? OR b.authors LIKE ? OR b.isbn13 LIKE ? OR b.subject LIKE ? OR b.grade LIKE ?)")
            args += [like, like, like, like, like]
        if status:
            where.append("b.status = ?")
            args.append(status)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " GROUP BY b.id ORDER BY COALESCE(MAX(p.captured_at), b.created_at) DESC"
        return self.conn.execute(sql, args).fetchall()

    def get_book_with_counts(self, book_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            """SELECT b.*, COUNT(p.id) AS page_count, MIN(p.id) AS cover_page_id, MAX(p.captured_at) AS last_captured_at
               FROM books b LEFT JOIN pages p ON p.book_id = b.id WHERE b.id=? GROUP BY b.id""",
            (book_id,),
        ).fetchone()

    BOOK_EDITABLE = ("title", "authors", "isbn13", "publisher", "publish_date", "pages", "grade", "subject", "notes", "status")

    def update_book(self, book_id: int, **fields) -> None:
        """Set any of BOOK_EDITABLE. authors may be a list (stored as JSON) or a 'a; b' string."""
        cols, vals = [], []
        for k, v in fields.items():
            if k not in self.BOOK_EDITABLE:
                raise ValueError(f"not editable: {k}")
            if k == "authors" and not isinstance(v, str):
                v = json.dumps(list(v or []))
            elif k == "authors" and isinstance(v, str) and not v.strip().startswith("["):
                v = json.dumps([a.strip() for a in v.split(";") if a.strip()])
            if k == "isbn13" and not v:
                v = None
            if k == "pages":
                v = int(v) if str(v or "").strip().isdigit() else None
            cols.append(f"{k}=?"); vals.append(v)
        if not cols:
            return
        vals += [now_iso(), book_id]
        with self.tx() as c:
            c.execute(f"UPDATE books SET {', '.join(cols)}, updated_at=? WHERE id=?", vals)

    def delete_book(self, book_id: int) -> List[str]:
        """Delete a book and its pages; returns the image paths so the caller can remove the files."""
        paths = [r["image_path"] for r in self.pages_for_book(book_id)]
        with self.tx() as c:
            c.execute("DELETE FROM pages WHERE book_id=?", (book_id,))
            c.execute("DELETE FROM books WHERE id=?", (book_id,))
        return paths

    def delete_all(self) -> List[str]:
        """Wipe every book, page and session; returns all image paths."""
        paths = [r["image_path"] for r in self.conn.execute("SELECT image_path FROM pages")]
        with self.tx() as c:
            c.execute("DELETE FROM pages")
            c.execute("DELETE FROM books")
            c.execute("DELETE FROM sessions")
        return paths

    # ------------------------------------------------------------- sessions
    def start_session(self, camera: str, mode: str, device: Optional[str] = None, notes: Optional[str] = None) -> int:
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO sessions (started_at,device,camera,mode,notes) VALUES (?,?,?,?,?)",
                (now_iso(), device, camera, mode, notes),
            )
            return int(cur.lastrowid)

    def end_session(self, session_id: int) -> None:
        with self.tx() as c:
            c.execute("UPDATE sessions SET ended_at=? WHERE id=?", (now_iso(), session_id))

    # ------------------------------------------------------------- pages
    def add_page(self, rec: PageRecord) -> int:
        if rec.page_number is None and rec.book_id is not None:
            row = self.conn.execute("SELECT COALESCE(MAX(page_number),0)+1 AS n FROM pages WHERE book_id=?", (rec.book_id,)).fetchone()
            rec.page_number = int(row["n"])
        with self.tx() as c:
            cur = c.execute(
                """INSERT INTO pages (book_id,session_id,page_number,image_path,ocr_text,ocr_conf,skew_degrees,sharpness,width,height,captured_at,ocr_words)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rec.book_id, rec.session_id, rec.page_number, rec.image_path, rec.ocr_text, rec.ocr_conf,
                 rec.skew_degrees, rec.sharpness, rec.width, rec.height, now_iso(), rec.ocr_words),
            )
            return int(cur.lastrowid)

    def pages_for_book(self, book_id: int) -> List[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM pages WHERE book_id=? ORDER BY page_number", (book_id,)).fetchall()

    def get_page(self, page_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()

    def recent_pages(self, book_id: Optional[int] = None, limit: int = 8) -> List[sqlite3.Row]:
        if book_id is None:
            return self.conn.execute("SELECT * FROM pages ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return self.conn.execute("SELECT * FROM pages WHERE book_id=? ORDER BY id DESC LIMIT ?", (book_id, limit)).fetchall()

    def delete_page(self, page_id: int) -> Optional[str]:
        """Delete one page and renumber the rest of its book; returns the image path."""
        row = self.get_page(page_id)
        if not row:
            return None
        with self.tx() as c:
            c.execute("DELETE FROM pages WHERE id=?", (page_id,))
            if row["book_id"] is not None:
                rows = c.execute("SELECT id FROM pages WHERE book_id=? ORDER BY page_number, id", (row["book_id"],)).fetchall()
                for n, r in enumerate(rows, start=1):
                    c.execute("UPDATE pages SET page_number=? WHERE id=?", (n, r["id"]))
        return row["image_path"]

    def pages_today(self) -> int:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return int(self.conn.execute("SELECT COUNT(*) FROM pages WHERE captured_at LIKE ?", (day + "%",)).fetchone()[0])

    def search_text(self, query: str, limit: int = 20) -> List[sqlite3.Row]:
        if self.fts:
            return self.conn.execute(
                """SELECT p.*, b.title FROM pages_fts f JOIN pages p ON p.id = f.rowid
                   LEFT JOIN books b ON b.id = p.book_id WHERE pages_fts MATCH ? LIMIT ?""",
                (query, limit),
            ).fetchall()
        return self.conn.execute(
            """SELECT p.*, b.title FROM pages p LEFT JOIN books b ON b.id = p.book_id
               WHERE p.ocr_text LIKE ? LIMIT ?""",
            (f"%{query}%", limit),
        ).fetchall()

    def stats(self) -> dict:
        q = lambda sql: self.conn.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "books": q("SELECT COUNT(*) FROM books"),
            "pages": q("SELECT COUNT(*) FROM pages"),
            "sessions": q("SELECT COUNT(*) FROM sessions"),
            "ocr_words": q("SELECT COALESCE(SUM(LENGTH(ocr_text) - LENGTH(REPLACE(ocr_text,' ',''))+1),0) FROM pages WHERE ocr_text IS NOT NULL AND ocr_text != ''"),
            "fts": self.fts,
            "path": str(self.path),
        }
