"""Text recognition via Tesseract (optional dependency).

On the Pi:  sudo apt install -y tesseract-ocr tesseract-ocr-eng   and   pip install pytesseract
"""
from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np

log = logging.getLogger(__name__)


@dataclass
class OCRResult:
    text: str = ""
    confidence: float = 0.0
    words: int = 0
    engine: str = "none"
    lines: List[str] = field(default_factory=list)
    # Word boxes for a text layer: [text, x, y, w, h, line] with x/y/w/h as fractions of the OCR image
    # (0..1, 4 decimals) and `line` a running line number, in reading order.
    boxes: List[list] = field(default_factory=list)
    width: int = 0
    height: int = 0

    @property
    def available(self) -> bool:
        return self.engine != "none"


def tesseract_available() -> bool:
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return shutil.which("tesseract") is not None


def run_ocr(image: np.ndarray, language: str = "eng", psm: int = 6) -> OCRResult:
    """OCR a grayscale/binarised page. Returns an empty result if Tesseract is missing."""
    if not tesseract_available():
        log.warning("OCR skipped: Tesseract or pytesseract not installed")
        return OCRResult()
    import pytesseract
    from PIL import Image

    pil = Image.fromarray(image)
    config = f"--psm {int(psm)}"
    data = pytesseract.image_to_data(pil, lang=language, config=config, output_type=pytesseract.Output.DICT)
    words = [w for w, c in zip(data["text"], data["conf"]) if w.strip() and float(c) >= 0]
    confs = [float(c) for w, c in zip(data["text"], data["conf"]) if w.strip() and float(c) >= 0]
    text = pytesseract.image_to_string(pil, lang=language, config=config)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    conf = float(np.mean(confs)) if confs else 0.0
    h, w = image.shape[:2]
    boxes: List[list] = []
    line_no, last_key = -1, None
    for i, word in enumerate(data["text"]):
        if not word.strip() or float(data["conf"][i]) < 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        if key != last_key:
            line_no += 1
            last_key = key
        boxes.append([word, round(data["left"][i] / w, 4), round(data["top"][i] / h, 4), round(data["width"][i] / w, 4), round(data["height"][i] / h, 4), line_no])
    return OCRResult(text=text.strip(), confidence=conf, words=len(words), engine="tesseract", lines=lines, boxes=boxes, width=int(w), height=int(h))


def guess_title(lines: List[str]) -> Optional[str]:
    """Heuristic: the first reasonably long line that is mostly letters."""
    for ln in lines[:6]:
        letters = sum(ch.isalpha() for ch in ln)
        if len(ln) >= 4 and letters / max(len(ln), 1) > 0.6:
            return ln
    return None
