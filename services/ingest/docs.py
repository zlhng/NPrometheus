"""Doc parser: PDF / DOCX / MD / TXT -> chunks. Drawings go through the vision model."""
import logging
import os
import re

import fitz  # PyMuPDF
import httpx
from docx import Document

from common import llm
from progress import Bar

log = logging.getLogger("ingest.docs")

DOC_EXTS = {".pdf", ".docx", ".md", ".txt"}
CHUNK_CHARS = 1800
OVERLAP = 200

DRAWING_HINTS = [h.strip().lower() for h in os.getenv("DRAWING_HINTS", "DrawingMaster").split(",") if h.strip()]
VISION_MIN_CHARS = int(os.getenv("VISION_MIN_CHARS", "200"))
VISION_MAX_PAGES = int(os.getenv("VISION_MAX_PAGES", "30"))

DRAWING_PROMPT = (
    "This is a page from an engineering drawing or scanned technical document. "
    "Transcribe and describe it for a search index. Include: title block (title, "
    "drawing number, revision, date, author), part numbers and item lists, labelled "
    "components and how they connect, dimensions and tolerances, and every note or "
    "annotation. Quote text exactly as written. Do not guess at unreadable text."
)


def split_text(text: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP) -> list[str]:
    """Split on paragraph boundaries into pieces of roughly `size` characters."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        while len(p) > size:  # a single oversized paragraph
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(p[:size])
            p = p[size - overlap :]
        if cur and len(cur) + len(p) + 2 > size:
            chunks.append(cur)
            cur = cur[-overlap:] + "\n\n" + p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def _is_drawing_path(rel: str) -> bool:
    low = rel.lower()
    return any(h in low for h in DRAWING_HINTS)


def _page_problem(e: Exception) -> bool:
    """True when the model server rejected this page itself (bad or oversized image);
    the page is then indexed with its text layer only."""
    return isinstance(e, httpx.HTTPStatusError) and e.response.status_code in (400, 413, 422)


def _pdf_sections(path: str, rel: str) -> list[tuple[str, dict]]:
    sections = []
    drawing = _is_drawing_path(rel)
    vision_used = 0
    with fitz.open(path) as pdf:
        # Pages sent to the vision model take seconds each; quiet keeps
        # text-only PDFs, which parse instantly, out of the log.
        bar = Bar(f"  {os.path.basename(path)}", len(pdf), unit="pages", quiet=True)
        for i, page in enumerate(pdf, start=1):
            text = page.get_text().strip()
            if (drawing or len(text) < VISION_MIN_CHARS) and vision_used < VISION_MAX_PAGES:
                vision_used += 1
                try:
                    png = page.get_pixmap(dpi=150).tobytes("png")
                    described = llm.describe_image(png, DRAWING_PROMPT).strip()
                    text = f"{text}\n\n[Drawing description]\n{described}".strip()
                except Exception as e:
                    if not _page_problem(e):
                        # Server down or misconfigured (e.g. GPU pod stopped): fail the
                        # file so it is retried, rather than indexing it without the drawing.
                        raise
                    log.warning("vision failed for %s p%d: %s", rel, i, e)  # keep the text layer
            if text:
                sections.append((text, {"page": i}))
            bar.advance()
    return sections


def _docx_sections(path: str) -> list[tuple[str, dict]]:
    doc = Document(path)
    sections, heading, buf = [], "", []

    def flush():
        if buf:
            sections.append(("\n\n".join(buf), {"section": heading}))
            buf.clear()

    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        if para.style is not None and para.style.name.lower().startswith(("heading", "title")):
            flush()
            heading = text
            buf.append(text)
        else:
            buf.append(text)
    for table in doc.tables:
        rows = [" | ".join(c.text.strip() for c in row.cells) for row in table.rows]
        buf.append("\n".join(rows))
    flush()
    return sections


def _md_sections(path: str) -> list[tuple[str, dict]]:
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    sections = []
    for part in re.split(r"(?m)^(?=#{1,3} )", text):
        if part.strip():
            first = part.strip().splitlines()[0]
            heading = first.lstrip("# ").strip() if first.startswith("#") else ""
            sections.append((part.strip(), {"section": heading}))
    return sections


def parse(path: str, rel: str) -> list[dict]:
    """Return chunk payloads for one document. `rel` is the path stored in the index."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        sections = _pdf_sections(path, rel)
    elif ext == ".docx":
        sections = _docx_sections(path)
    else:
        sections = _md_sections(path)

    title = os.path.basename(path)
    chunks, part = [], 0
    for text, meta in sections:
        for piece in split_text(text):
            where = f"page {meta['page']}" if "page" in meta else meta.get("section", "")
            chunks.append(
                {
                    "source": "doc",
                    "path": rel,
                    "title": title,
                    "part": part,
                    "text": piece,
                    # File name and location go into the embedding so "the X spec" finds it.
                    "embed_text": f"Document: {rel}" + (f" ({where})" if where else "") + f"\n\n{piece}",
                    **meta,
                }
            )
            part += 1
    return chunks
