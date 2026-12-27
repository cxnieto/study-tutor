"""Text of PDF, Word, PowerPoint and Markdown files, page by page and without what repeats on every page."""

from __future__ import annotations

import re
import zipfile
from collections import Counter
from dataclasses import dataclass
from functools import cache
from importlib.util import find_spec
from pathlib import Path
from xml.etree import ElementTree

IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}
# Photos of the board or of a photocopy need the reader of scans, which is optional.
SEES = find_spec("legible") is not None
KINDS = {".pdf", ".docx", ".pptx", ".md", ".txt"} | (IMAGES if SEES else set())
MAX_UNZIPPED = 200_000_000
BULLET = re.compile(r"^[\s•●○▪■◦‣⁃∙·\uf0b7\uf0a7\uf0d8➢➔→*-]+(?=\S)")
SPACED = re.compile(r"(?:\b\w ){4,}\w\b")
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class Unreadable(Exception):
    pass


@dataclass(frozen=True)
class Page:
    number: int
    lines: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def read(path: Path) -> list[Page]:
    kind = path.suffix.lower()
    try:
        raw = _seen(path) if kind in IMAGES else {".pdf": _pdf, ".docx": _docx, ".pptx": _pptx}.get(kind, _plain)(path)
    except Unreadable:
        raise
    except Exception as e:
        raise Unreadable(f"{path.name} está dañado o protegido ({type(e).__name__})") from e
    pages = _without_repeated([[line for part in page if (line := _tidy(part))] for page in raw])
    found = [Page(i, tuple(_joined(lines))) for i, lines in enumerate(pages, 1) if lines]
    if not found or (kind == ".pdf" and sum(len(p.text) for p in found) < 20 * len(raw)):
        raise Unreadable(
            f"{path.name} no tiene texto que se pueda leer" + ("" if SEES else ", seguramente es un escaneo")
        )
    return found


def _pdf(path: Path) -> list[list[str]]:
    from pypdf import PdfReader

    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise Unreadable(f"{path.name} tiene contraseña")
    pages = [(page.extract_text() or "").splitlines() for page in reader.pages]
    # In the same file some pages can be text and others photocopies.
    empty = [i for i, lines in enumerate(pages, 1) if len("".join(lines).strip()) < 15]
    if empty and SEES:
        for i, lines in zip(empty, _seen(path, empty), strict=True):
            pages[i - 1] = lines or pages[i - 1]
    return pages


def _seen(path: Path, only: list[int] | None = None) -> list[list[str]]:
    """The text of scanned pages. A page that is read badly gives nothing: a card with a wrong word teaches it wrong."""
    from legible import read as look

    return [p.text.splitlines() if p.sure > 0.85 else [] for p in look(path, _reader(), only=only).pages]


@cache
def _reader():
    from legible import Reader

    return Reader()


def _zip(path: Path, want: str) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as z:
        entries = [i for i in z.infolist() if re.fullmatch(want, i.filename)]
        if sum(i.file_size for i in entries) > MAX_UNZIPPED:
            raise Unreadable(f"{path.name} es demasiado grande")
        return {i.filename: z.read(i) for i in entries}


def _pptx(path: Path) -> list[list[str]]:
    slides = _zip(path, r"ppt/slides/slide\d+\.xml")
    pages = []
    for name in sorted(slides, key=lambda n: int(re.findall(r"\d+", n)[-1])):
        root = _xml(slides[name])
        pages.append(["".join(t.text or "" for t in p.iter(f"{A}t")) for p in root.iter(f"{A}p")])
    return pages


def _docx(path: Path) -> list[list[str]]:
    root = _xml(_zip(path, r"word/document\.xml")["word/document.xml"])
    pages: list[list[str]] = [[]]
    for p in root.iter(f"{W}p"):
        breaks = any(b.get(f"{W}type") == "page" for b in p.iter(f"{W}br"))
        if breaks or any(True for _ in p.iter(f"{W}lastRenderedPageBreak")):
            pages.append([])
        pages[-1].append("".join(t.text or "" for t in p.iter(f"{W}t")))
        pages[-1].append("")
    return pages


def _xml(data: bytes) -> ElementTree.Element:
    if b"<!DOCTYPE" in data[:2000]:
        raise Unreadable("el archivo no parece de Office")
    return ElementTree.fromstring(data)


def _plain(path: Path) -> list[list[str]]:
    text = path.read_text("utf-8", errors="replace")
    pages = re.split(r"\f|(?m:^(?=# ))", text)
    return [re.sub(r"[*_`]{1,3}|(?m:^#+ )", "", p).splitlines() for p in pages if p.strip()]


def _tidy(line: str) -> str:
    line = line.replace("\u00ad", "").replace("\xa0", " ").replace("\x00", "")
    line = SPACED.sub(lambda m: m[0].replace(" ", ""), line)
    return re.sub(r"\s+", " ", line).strip()


def _without_repeated(pages: list[list[str]]) -> list[list[str]]:
    """Headers, footers and page numbers: short lines that are on most of the pages."""

    def shape(line: str) -> str:
        return re.sub(r"\d+", "#", line.lower())

    seen = Counter(s for page in pages for s in {shape(line) for line in page})
    limit = max(3, len(pages) * 0.5)
    return [[x for x in p if seen[shape(x)] < limit and not re.fullmatch(r"[\d\W]+", x)] for p in pages]


def _joined(lines: list[str]) -> list[str]:
    """Slides cut sentences to fit the width. A line that starts in lower case continues the one before."""
    out: list[str] = []
    for line in lines:
        bullet = BULLET.match(line)
        text = BULLET.sub("", line) if bullet else line
        if not text:
            continue
        open_end = bool(out) and out[-1][-1] not in ".:;?!)" and len(out[-1]) > 25
        if out and not bullet and (text[0].islower() or (open_end and len(out[-1]) > 60)):
            cut = out[-1].endswith("-") and text[0].islower()
            out[-1] = out[-1][:-1] + text if cut else f"{out[-1]} {text}"
        else:
            out.append(text)
    return out
