"""High-level scanning workflow that ties camera, processing, OCR, ISBN and DB together."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import cv2
import numpy as np

from .camera import Camera
from .camera.lensless import PinholeEnhancer, assess_frame
from .config import Config
from .db import Database, PageRecord
from .isbn import BookMetadata, find_isbns, lookup_open_library
from .ocr import guess_title, run_ocr
from .processing import process_page

log = logging.getLogger(__name__)


@dataclass
class ScanResult:
    page_id: int
    image_path: Path
    book_id: Optional[int]
    isbns: List[str] = field(default_factory=list)
    ocr_text: str = ""
    ocr_conf: float = 0.0
    sharpness: float = 0.0
    verdict: str = "image"
    warnings: List[str] = field(default_factory=list)
    metadata: Optional[BookMetadata] = None


class Scanner:
    def __init__(self, camera: Camera, db: Database, config: Config, pinhole: bool = False):
        self.camera = camera
        self.db = db
        self.config = config
        self.pinhole = pinhole
        self.enhancer: Optional[PinholeEnhancer] = None
        if pinhole:
            lc = config.section("lensless")
            self.enhancer = PinholeEnhancer(
                camera,
                exposure_us=lc["exposure_us"],
                analogue_gain=lc["analogue_gain"],
                stack_frames=lc["stack_frames"],
                clahe_clip=lc["clahe_clip"],
                unsharp_amount=lc["unsharp_amount"],
            )
            self.enhancer.configure()
        mode = "pinhole" if pinhole else ("mock" if camera.name == "mock" else "normal")
        self.session_id = db.start_session(camera=camera.name, mode=mode, device=_device_model())
        self.current_book_id: Optional[int] = None

    def close(self) -> None:
        self.db.end_session(self.session_id)
        if self.enhancer:
            self.enhancer.restore_auto()

    # ----------------------------------------------------------- capture
    def grab(self) -> np.ndarray:
        if self.enhancer:
            return self.enhancer.capture_enhanced()
        return self.camera.capture()

    def save_image(self, rgb: np.ndarray, stem: str) -> Path:
        st = self.config.section("storage")
        folder = self.config.images_dir / f"session_{self.session_id:04d}"
        folder.mkdir(parents=True, exist_ok=True)
        ext = "png" if st.get("image_format", "jpg").lower() == "png" else "jpg"
        path = folder / f"{stem}.{ext}"
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        if ext == "jpg":
            cv2.imwrite(str(path), bgr, [cv2.IMWRITE_JPEG_QUALITY, int(st.get("jpeg_quality", 92))])
        else:
            cv2.imwrite(str(path), bgr)
        return path

    # ----------------------------------------------------------- workflow
    def identify_book(self, frame: Optional[np.ndarray] = None, manual_isbn: Optional[str] = None) -> Optional[int]:
        """Photograph the barcode / title page (or take a manual ISBN) and create/select the book."""
        isbns: List[str] = []
        ocr_text = ""
        if manual_isbn:
            from .isbn import normalise

            n = normalise(manual_isbn)
            if not n:
                raise ValueError(f"'{manual_isbn}' is not a valid ISBN")
            isbns = [n]
        else:
            frame = frame if frame is not None else self.grab()
            proc = process_page(frame, crop=False)
            if self.config.get("ocr", "enabled"):
                ocr = run_ocr(proc.ocr_ready, self.config.get("ocr", "language"), self.config.get("ocr", "psm"))
                ocr_text = ocr.text
            isbns = find_isbns(frame, ocr_text)

        if not isbns:
            title = guess_title(ocr_text.splitlines()) if ocr_text else None
            self.current_book_id = self.db.add_untitled_book(title)
            log.info("no ISBN found; created untitled book #%d (title guess: %r)", self.current_book_id, title)
            return self.current_book_id

        isbn = isbns[0]
        meta = BookMetadata(isbn13=isbn)
        if self.config.get("isbn", "online_lookup"):
            meta = lookup_open_library(isbn, timeout_s=float(self.config.get("isbn", "timeout_s", 8)))
        self.current_book_id = self.db.upsert_book(meta)
        log.info("book #%d  ISBN %s  %s", self.current_book_id, isbn, meta.title or "(no title)")
        return self.current_book_id

    def scan_page(self, frame: Optional[np.ndarray] = None, book_id: Optional[int] = None, do_ocr: Optional[bool] = None) -> ScanResult:
        frame = frame if frame is not None else self.grab()
        book_id = book_id if book_id is not None else self.current_book_id
        warnings: List[str] = []

        assessment = assess_frame(frame)
        if assessment.verdict == "flat":
            warnings.append(
                "Frame has no spatial detail (uniform brightness). This is what a sensor with NO LENS "
                "produces. Fit a lens or a pinhole; see docs/LENS.md."
            )
        elif assessment.verdict == "saturated":
            warnings.append("Frame is almost entirely white: reduce exposure/gain or light.")
        elif assessment.verdict == "dark":
            warnings.append("Frame is almost entirely black: lens cap on, or exposure far too short.")

        proc = process_page(frame, crop=not self.pinhole, deskew=True)
        ocr_text, ocr_conf, ocr_words = "", 0.0, None
        do_ocr = self.config.get("ocr", "enabled") if do_ocr is None else do_ocr
        if do_ocr and assessment.verdict == "image":
            ocr = run_ocr(proc.ocr_ready, self.config.get("ocr", "language"), self.config.get("ocr", "psm"))
            ocr_text, ocr_conf = ocr.text, ocr.confidence
            # Word boxes only make sense when the OCR image and the saved image share a frame.
            if ocr.boxes and proc.ocr_ready.shape[:2] == proc.cropped.shape[:2]:
                import json as _json

                ocr_words = _json.dumps(ocr.boxes, separators=(",", ":"))
            if not ocr.available:
                warnings.append("OCR unavailable: install tesseract-ocr and pytesseract.")

        isbns = find_isbns(frame, ocr_text) if book_id is None else []
        if book_id is None and isbns:
            book_id = self.db.upsert_book(BookMetadata(isbn13=isbns[0]))
            self.current_book_id = book_id

        n_existing = len(self.db.pages_for_book(book_id)) if book_id is not None else 0
        stem = f"book{book_id or 0:04d}_p{n_existing + 1:04d}"
        path = self.save_image(proc.cropped, stem)
        h, w = proc.cropped.shape[:2]
        page_id = self.db.add_page(
            PageRecord(
                image_path=str(path), width=w, height=h, book_id=book_id, session_id=self.session_id,
                ocr_text=ocr_text or None, ocr_conf=ocr_conf or None, skew_degrees=proc.skew_degrees,
                sharpness=assessment.laplacian_var, ocr_words=ocr_words,
            )
        )
        return ScanResult(
            page_id=page_id, image_path=path, book_id=book_id, isbns=isbns, ocr_text=ocr_text, ocr_conf=ocr_conf,
            sharpness=assessment.laplacian_var, verdict=assessment.verdict, warnings=warnings,
        )


def _device_model() -> Optional[str]:
    try:
        return Path("/proc/device-tree/model").read_text(errors="ignore").strip("\x00\n")
    except OSError:
        return None
