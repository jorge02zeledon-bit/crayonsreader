"""Command-line interface.

  bookscanner list-cameras            show connected Pi cameras (CAM0 / CAM1)
  bookscanner check-sensor [--camera N]  verify a sensor works (also with no lens)
  bookscanner meter [--flicker]       use the bare sensor as a light meter
  bookscanner scan [--pinhole]        interactive scanning loop (button / Enter)
  bookscanner capture [--pinhole]     capture one page and store it
  bookscanner identify [--isbn X]     identify the current book
  bookscanner lookup ISBN             query Open Library
  bookscanner list | search | stats   browse the database
  bookscanner export --format csv|json
  bookscanner web                     browser UI with live preview
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Optional

from . import __version__
from .camera import CameraError, CameraSettings, open_camera
from .config import Config, load_config
from .db import Database

log = logging.getLogger("bookscanner")


def _camera(cfg: Config, backend: Optional[str] = None, pinhole: bool = False, mock_lensless: bool = False, camera_num: Optional[int] = None):
    cam = cfg.section("camera")
    num = camera_num if camera_num is not None else int(cam.get("camera_num", 0))
    settings = CameraSettings(width=cam["width"], height=cam["height"], rotation=cam["rotation"], device=cam["device"], camera_num=num,
                              autofocus=str(cam.get("autofocus", "continuous")), lens_position=float(cam.get("lens_position", 2.9)))
    kwargs = {}
    b = backend or cam["backend"]
    if b == "mock" or (b == "auto" and mock_lensless):
        kwargs["lensless"] = mock_lensless
        b = "mock"
    try:
        cam_obj = open_camera(b, settings=settings, **kwargs)
    except CameraError as exc:
        print(f"camera error: {exc}", file=sys.stderr)
        print(_camera_help(), file=sys.stderr)
        raise SystemExit(2)
    if cam_obj.name == "mock" and b == "auto":
        print("NOTE: no real camera found; using the MOCK camera (synthetic pages).", file=sys.stderr)
        print(_camera_help(), file=sys.stderr)
    return cam_obj


def _camera_help() -> str:
    return (
        "Troubleshooting on a Raspberry Pi:\n"
        "  1. rpicam-hello --list-cameras          (does libcamera see the sensor?)\n"
        "  2. python3 -c 'import picamera2'         (is picamera2 importable from this environment?)\n"
        "  3. bookscanner check-sensor --backend picamera2 --camera 0   (forces the Pi backend and shows its real error)\n"
        "  Use --backend mock to try the pipeline without a camera."
    )


def _db(cfg: Config) -> Database:
    return Database(cfg.database_path)


def _print_result(res) -> None:
    print(f"saved page #{res.page_id} -> {res.image_path}")
    print(f"  book: {res.book_id}  isbns: {res.isbns or '-'}  sharpness: {res.sharpness:.0f}  frame: {res.verdict}")
    if res.ocr_text:
        snippet = " ".join(res.ocr_text.split())[:160]
        print(f"  ocr ({res.ocr_conf:.0f}%): {snippet}")
    for w in res.warnings:
        print(f"  WARNING: {w}")


# ----------------------------------------------------------------- commands

def cmd_check_sensor(args, cfg: Config) -> int:
    from .camera.lensless import assess_frame

    with _camera(cfg, args.backend, mock_lensless=args.mock_lensless, camera_num=args.camera) as cam:
        info = cam.sensor_info() if hasattr(cam, "sensor_info") else {}
        frame = cam.capture()
        a = assess_frame(frame)
        print(f"backend: {cam.name}  frame: {frame.shape[1]}x{frame.shape[0]}  sensor: {info or 'n/a'}")
        print(json.dumps(a.as_dict(), indent=2))
        if a.verdict == "flat":
            print(
                "\nThe sensor responds to light but the frame has no detail.\n"
                "That is the expected output of a sensor WITHOUT a lens: it cannot form an image.\n"
                "Options: fit a lens, or build a pinhole (docs/LENS.md) and use --pinhole.\n"
                "Meanwhile `bookscanner meter` turns it into a light meter."
            )
        elif a.verdict == "image":
            print("\nSensor OK and the frame contains detail. You are ready to scan.")
        else:
            print(f"\nFrame is {a.verdict}; adjust exposure or lighting.")
    return 0


def cmd_meter(args, cfg: Config) -> int:
    from .camera.lensless import LightMeter

    with _camera(cfg, args.backend, mock_lensless=args.mock_lensless, camera_num=args.camera) as cam:
        m = LightMeter(cam)
        print(json.dumps(m.read(), indent=2))
        if args.flicker:
            print(json.dumps(m.flicker(args.seconds), indent=2))
    return 0


def _make_scanner(args, cfg: Config):
    from .scanner import Scanner

    cam = _camera(cfg, args.backend, pinhole=args.pinhole, mock_lensless=getattr(args, "mock_lensless", False), camera_num=args.camera)
    db = _db(cfg)
    return Scanner(cam, db, cfg, pinhole=args.pinhole), cam, db


def cmd_capture(args, cfg: Config) -> int:
    scanner, cam, db = _make_scanner(args, cfg)
    try:
        if args.isbn:
            scanner.identify_book(manual_isbn=args.isbn)
        elif args.book:
            scanner.current_book_id = args.book
        res = scanner.scan_page()
        _print_result(res)
    finally:
        scanner.close(); cam.close(); db.close()
    return 0


def cmd_identify(args, cfg: Config) -> int:
    scanner, cam, db = _make_scanner(args, cfg)
    try:
        book_id = scanner.identify_book(manual_isbn=args.isbn)
        book = db.get_book(book_id)
        print(json.dumps(dict(book), indent=2, default=str))
    finally:
        scanner.close(); cam.close(); db.close()
    return 0


def cmd_scan(args, cfg: Config) -> int:
    from .button import Shutter

    scanner, cam, db = _make_scanner(args, cfg)
    shutter = Shutter(cfg.get("gpio", "shutter_pin", -1))
    try:
        if args.isbn:
            scanner.identify_book(manual_isbn=args.isbn)
        elif not args.no_identify:
            print("Show the barcode (back cover) or title page to the camera.")
            if shutter.wait("Press the button or Enter to identify the book (q to quit): ") == "quit":
                return 0
            book_id = scanner.identify_book()
            book = db.get_book(book_id)
            print(f"book #{book_id}: {book['title'] or '(untitled)'}  ISBN {book['isbn13'] or '-'}")
        n = 0
        while True:
            cmd = shutter.wait(f"[{n} pages] Press the button or Enter to capture, n+Enter for next book, q to quit: ")
            if cmd == "quit":
                break
            res = scanner.scan_page()
            n += 1
            _print_result(res)
    except KeyboardInterrupt:
        pass
    finally:
        shutter.close(); scanner.close(); cam.close(); db.close()
    print(f"session {scanner.session_id} finished.")
    return 0


def cmd_lookup(args, cfg: Config) -> int:
    from .isbn import lookup_open_library, normalise

    n = normalise(args.isbn)
    if not n:
        print(f"'{args.isbn}' is not a valid ISBN", file=sys.stderr)
        return 1
    meta = lookup_open_library(n, timeout_s=float(cfg.get("isbn", "timeout_s", 8)))
    print(json.dumps(meta.as_dict(), indent=2, ensure_ascii=False))
    if args.save:
        db = _db(cfg)
        bid = db.upsert_book(meta)
        db.close()
        print(f"saved as book #{bid}")
    return 0


def cmd_list(args, cfg: Config) -> int:
    db = _db(cfg)
    rows = db.list_books()
    if not rows:
        print("no books yet")
    for r in rows:
        authors = ", ".join(json.loads(r["authors"] or "[]"))
        print(f"#{r['id']:<4} {r['isbn13'] or '-':<14} {r['page_count']:>4} pages  {r['title'] or '(untitled)'}  {('- ' + authors) if authors else ''}")
    db.close()
    return 0


def cmd_search(args, cfg: Config) -> int:
    db = _db(cfg)
    for r in db.search_text(args.query, args.limit):
        txt = " ".join((r["ocr_text"] or "").split())
        i = txt.lower().find(args.query.lower().split()[0])
        snippet = txt[max(0, i - 60): i + 100] if i >= 0 else txt[:160]
        print(f"page {r['id']} (book {r['book_id']} {r['title'] or ''} p.{r['page_number']}): ...{snippet}...")
    db.close()
    return 0


def cmd_stats(args, cfg: Config) -> int:
    db = _db(cfg)
    print(json.dumps(db.stats(), indent=2))
    db.close()
    return 0


def cmd_export(args, cfg: Config) -> int:
    from .export import export_books_csv, export_json, export_pages_csv

    db = _db(cfg)
    out = Path(args.output)
    if args.format == "json":
        n = export_json(db, out if out.suffix else out / "library.json")
        print(f"exported {n} books (json)")
    else:
        out.mkdir(parents=True, exist_ok=True) if not out.suffix else out.parent.mkdir(parents=True, exist_ok=True)
        base = out if not out.suffix else out.parent
        nb = export_books_csv(db, base / "books.csv")
        npg = export_pages_csv(db, base / "pages.csv")
        print(f"exported {nb} books -> {base/'books.csv'}, {npg} pages -> {base/'pages.csv'}")
    db.close()
    return 0


def cmd_web(args, cfg: Config) -> int:
    from .web import create_app

    scanner, cam, db = _make_scanner(args, cfg)
    app = create_app(scanner)
    host, port = cfg.get("web", "host"), int(args.port or cfg.get("web", "port"))
    print(f"open http://{host if host != '0.0.0.0' else '<pi-ip>'}:{port}")
    try:
        app.run(host=host, port=port, threaded=True, debug=False)
    finally:
        scanner.close(); cam.close(); db.close()
    return 0


def cmd_list_cameras(args, cfg: Config) -> int:
    from .camera.picamera2_backend import list_cameras

    cams = list_cameras()
    if not cams:
        print("no Pi cameras detected (is picamera2 installed and the ribbon cable seated?)")
        print("Try:  rpicam-hello --list-cameras")
        return 1
    for c in cams:
        print(f"camera {c['num']}: {c['model']}  id={c['id']}  location={c['location']}")
    print("\nUse --camera N on any command, or set camera_num in config.toml.")
    return 0


def cmd_cloud_connect(args, cfg: Config) -> int:
    from . import cloud

    try:
        data = cloud.connect(args.code, name=args.name, url=args.url)
    except cloud.CloudError as e:
        print(f"could not connect: {e}", file=sys.stderr)
        return 1
    print(f"connected as \"{data.get('name')}\" (scanner #{data.get('scannerId')}). Pages now sync to {cloud.load_connection().get('url')}.")
    return 0


def cmd_cloud_status(args, cfg: Config) -> int:
    from . import cloud

    db = _db(cfg)
    try:
        print(json.dumps({"pending": cloud.pending_counts(db), "cloud": cloud.status()}, indent=2))
    except cloud.CloudError as e:
        print(f"not connected: {e}", file=sys.stderr)
        return 1
    finally:
        db.close()
    return 0


def cmd_cloud_disconnect(args, cfg: Config) -> int:
    from . import cloud

    cloud.disconnect()
    print("disconnected; this Pi no longer syncs. Pair again with  bookscanner cloud-connect <code>")
    return 0


def cmd_sync(args, cfg: Config) -> int:
    from . import cloud

    db = _db(cfg)
    try:
        res = cloud.sync_once(db, limit=args.limit, progress=lambda i, n, p: print(f"  page {i}/{n}: book {p['book_id']} page {p['page_number']}"))
    except cloud.CloudError as e:
        print(f"sync failed: {e}", file=sys.stderr)
        return 1
    finally:
        db.close()
    print(f"books sent: {res.get('books', 0)}  pages sent: {res.get('pages', 0)}  failed: {res.get('failed', 0)}")
    for e in res.get("errors", []):
        print("  " + e)
    return 0 if not res.get("failed") else 1


def cmd_init_db(args, cfg: Config) -> int:
    db = _db(cfg)
    print(json.dumps(db.stats(), indent=2))
    db.close()
    cfg.images_dir.mkdir(parents=True, exist_ok=True)
    return 0


# ----------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bookscanner", description="Raspberry Pi beta camera scanner for books")
    p.add_argument("--version", action="version", version=f"bookscanner {__version__}")
    p.add_argument("-c", "--config", help="path to config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def cam_args(sp, pinhole=True):
        sp.add_argument("--backend", choices=["auto", "picamera2", "opencv", "mock"], help="camera backend")
        sp.add_argument("--mock-lensless", action="store_true", help="simulate a bare sensor (mock backend)")
        sp.add_argument("--camera", type=int, help="which Pi camera to use: 0 = CAM0, 1 = CAM1 (default from config)")
        if pinhole:
            sp.add_argument("--pinhole", action="store_true", help="long-exposure + enhancement for a pinhole-only camera")

    sp = sub.add_parser("check-sensor", help="verify the sensor and tell you whether it can form an image"); cam_args(sp, False); sp.set_defaults(fn=cmd_check_sensor)
    sp = sub.add_parser("meter", help="use the (lensless) sensor as a light meter"); cam_args(sp, False)
    sp.add_argument("--flicker", action="store_true"); sp.add_argument("--seconds", type=float, default=2.0); sp.set_defaults(fn=cmd_meter)
    sp = sub.add_parser("scan", help="interactive scanning loop"); cam_args(sp)
    sp.add_argument("--isbn", help="skip barcode detection and use this ISBN"); sp.add_argument("--no-identify", action="store_true"); sp.set_defaults(fn=cmd_scan)
    sp = sub.add_parser("capture", help="capture a single page"); cam_args(sp)
    sp.add_argument("--isbn"); sp.add_argument("--book", type=int, help="existing book id"); sp.set_defaults(fn=cmd_capture)
    sp = sub.add_parser("identify", help="identify the book in front of the camera"); cam_args(sp)
    sp.add_argument("--isbn"); sp.set_defaults(fn=cmd_identify)
    sp = sub.add_parser("lookup", help="look up an ISBN online"); sp.add_argument("isbn"); sp.add_argument("--save", action="store_true"); sp.set_defaults(fn=cmd_lookup)
    sp = sub.add_parser("list", help="list books"); sp.set_defaults(fn=cmd_list)
    sp = sub.add_parser("search", help="full-text search OCR'd pages"); sp.add_argument("query"); sp.add_argument("--limit", type=int, default=20); sp.set_defaults(fn=cmd_search)
    sp = sub.add_parser("stats", help="database statistics"); sp.set_defaults(fn=cmd_stats)
    sp = sub.add_parser("export", help="export to CSV or JSON"); sp.add_argument("--format", choices=["csv", "json"], default="csv"); sp.add_argument("-o", "--output", default="data/export"); sp.set_defaults(fn=cmd_export)
    sp = sub.add_parser("web", help="browser UI with live preview"); cam_args(sp); sp.add_argument("--port", type=int); sp.set_defaults(fn=cmd_web)
    sp = sub.add_parser("list-cameras", help="show the Pi cameras libcamera detects"); sp.set_defaults(fn=cmd_list_cameras)
    sp = sub.add_parser("init-db", help="create the database and folders"); sp.set_defaults(fn=cmd_init_db)
    sp = sub.add_parser("cloud-connect", help="pair this Pi with the library on myccspro.com using a code from its Library screen"); sp.add_argument("code"); sp.add_argument("--name"); sp.add_argument("--url", help="site address (default https://www.myccspro.com)"); sp.set_defaults(fn=cmd_cloud_connect)
    sp = sub.add_parser("cloud-status", help="is this Pi connected, and how many pages wait to upload"); sp.set_defaults(fn=cmd_cloud_status)
    sp = sub.add_parser("cloud-disconnect", help="forget the connection to myccspro.com"); sp.set_defaults(fn=cmd_cloud_disconnect)
    sp = sub.add_parser("sync", help="upload every book and page not sent to myccspro.com yet"); sp.add_argument("--limit", type=int, default=500); sp.set_defaults(fn=cmd_sync)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    if cfg.source:
        log.debug("config: %s", cfg.source)
    return int(args.fn(args, cfg) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
