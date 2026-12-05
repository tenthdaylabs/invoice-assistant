"""Turn an uploaded file (PDF, PNG, JPG) into pages: a picture plus positioned words.

Words come from the PDF text layer when there is one. Pages without text are read
with Tesseract OCR when it is installed. Coordinates are scaled so a page is
1000 units wide, whatever its source resolution.
"""
from __future__ import annotations

import csv
import io
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps

PAGE_W = 1000.0
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}


@dataclass
class Word:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    conf: float = 1.0  # 0..1

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> float:
        return self.y1 - self.y0


@dataclass
class Page:
    image: Image.Image
    words: list[Word] = field(default_factory=list)
    source: str = "none"  # text, ocr or none
    height: float = 1414.0  # in the 1000-wide scale


@dataclass
class Document:
    pages: list[Page]
    path: Path

    @property
    def source(self) -> str:
        kinds = {p.source for p in self.pages}
        return kinds.pop() if len(kinds) == 1 else "mixed"


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def render_pdf(path: Path, dpi: int = 150) -> list[Image.Image]:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    try:
        return [doc[i].render(scale=dpi / 72).to_pil().convert("RGB") for i in range(len(doc))]
    finally:
        doc.close()


def _upright(ch: dict) -> bool:
    m = ch.get("matrix") or (1, 0, 0, 1, 0, 0)
    return abs(m[1]) < 1e-3 and abs(m[2]) < 1e-3


def _pdf_words(path: Path) -> list[tuple[list[Word], float]]:
    import pdfplumber

    out = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            k = PAGE_W / float(page.width)
            words = []
            page = page.filter(lambda o: o.get("object_type") != "char" or _upright(o))
            for w in page.extract_words(x_tolerance=1.5, y_tolerance=2, keep_blank_chars=False, use_text_flow=False):
                if not w.get("upright", True):
                    continue  # skip rotated stamps such as "DUPLICATE COPY"
                words.append(Word(w["text"], w["x0"] * k, w["top"] * k, w["x1"] * k, w["bottom"] * k, 1.0))
            out.append((words, float(page.height) * k))
    return out


# ---------------------------------------------------------------- OCR

def estimate_skew(img: Image.Image) -> float:
    """Angle in degrees that makes text lines horizontal (projection profile search)."""
    import numpy as np

    g = ImageOps.grayscale(img)
    g.thumbnail((900, 1300))
    best, best_score = 0.0, -1.0
    for a in [x / 4 for x in range(-12, 13)]:
        r = g.rotate(a, resample=Image.BILINEAR, fillcolor=255)
        arr = np.asarray(r, dtype=np.float32)
        dark = (arr < 150).sum(axis=1).astype(np.float64)
        score = float(((dark[1:] - dark[:-1]) ** 2).sum())
        if score > best_score:
            best, best_score = a, score
    return best


def prepare_for_ocr(img: Image.Image) -> Image.Image:
    g = ImageOps.grayscale(img)
    if g.width < 1400:  # small photos read much better when scaled up first
        k = 2200 / g.width
        g = g.resize((int(g.width * k), int(g.height * k)), Image.LANCZOS)
    angle = estimate_skew(g)
    if angle:
        g = g.rotate(angle, resample=Image.BICUBIC, fillcolor=255, expand=False)
    return ImageOps.autocontrast(g, cutoff=1)


def ocr_words(img: Image.Image) -> tuple[list[Word], float, Image.Image]:
    prepared = prepare_for_ocr(img)
    buf = io.BytesIO()
    prepared.save(buf, format="PNG")
    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "--psm", "11", "-c", "preserve_interword_spaces=1", "tsv"],
        input=buf.getvalue(), capture_output=True, timeout=120,
    )
    k = PAGE_W / prepared.width
    words = []
    rows = csv.DictReader(io.StringIO(proc.stdout.decode("utf-8", "replace")), delimiter="\t", quoting=csv.QUOTE_NONE)
    for r in rows:
        t = (r.get("text") or "").strip()
        try:
            conf = float(r.get("conf", -1))
        except ValueError:
            conf = -1
        if not t or conf < 0:
            continue
        x, y, w, h = (float(r[c]) for c in ("left", "top", "width", "height"))
        words.append(Word(t, x * k, y * k, (x + w) * k, (y + h) * k, max(0.0, min(1.0, conf / 100))))
    return words, prepared.height * k, prepared


def load(path: str | Path, ocr: bool = True) -> Document:
    path = Path(path)
    suffix = path.suffix.lower()
    pages: list[Page] = []
    if suffix == ".pdf":
        images = render_pdf(path)
        layers = _pdf_words(path)
        for img, (words, height) in zip(images, layers):
            if len(words) >= 5:
                pages.append(Page(img, words, "text", height))
            elif ocr and tesseract_available():
                w, h, _ = ocr_words(img)
                pages.append(Page(img, w, "ocr", h))
            else:
                pages.append(Page(img, [], "none", PAGE_W * img.height / img.width))
    elif suffix in IMAGE_SUFFIXES:
        img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        if ocr and tesseract_available():
            w, h, _ = ocr_words(img)
            pages.append(Page(img, w, "ocr", h))
        else:
            pages.append(Page(img, [], "none", PAGE_W * img.height / img.width))
    else:
        raise ValueError(f"Unsupported file type: {suffix}")
    return Document(pages, path)


# ---------------------------------------------------------------- lines

@dataclass
class Line:
    words: list[Word]
    page: int

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def y(self) -> float:
        return sum(w.yc for w in self.words) / len(self.words)

    @property
    def height(self) -> float:
        return max(w.h for w in self.words)

    @property
    def conf(self) -> float:
        return min(w.conf for w in self.words)


def group_lines(words: list[Word], page: int = 0) -> list[Line]:
    if not words:
        return []
    hs = sorted(w.h for w in words)
    tol = max(2.0, hs[len(hs) // 2] * 0.55)
    lines: list[list[Word]] = []
    for w in sorted(words, key=lambda w: w.yc):
        if lines and abs(w.yc - sum(x.yc for x in lines[-1]) / len(lines[-1])) <= tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [Line(sorted(ws, key=lambda w: w.x0), page) for ws in lines]
