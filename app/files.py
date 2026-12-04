"""Document uploads: text extraction, storage, and the tools the agent uses to read long documents.

Metadata and extracted text live in the PostgreSQL `files` table; image binaries stay on disk
under data/files/ with the row holding the filename.
"""

import asyncio
import base64
import functools
import io
import re
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup
from psycopg.types.json import Jsonb

from . import db

FILES_DIR = Path(__file__).resolve().parent.parent / "data" / "files"
_ID = re.compile(r"^[a-f0-9]{32}$")

MAX_BYTES = 20 * 1024 * 1024     # upload size limit
MAX_CHARS = 2_000_000            # extracted text kept per document
INLINE_LIMIT = 24_000            # documents up to this size are sent to the model in full
TOTAL_INLINE = 60_000            # ...as long as all attached documents together stay under this
EXCERPT = 4_000                  # long documents: how much of the beginning is sent up front

TEXT_EXT = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".xml", ".yaml", ".yml", ".log",
    ".ini", ".toml", ".html", ".htm", ".css", ".sql", ".sh", ".ps1", ".py", ".js", ".ts", ".tsx",
    ".jsx", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".rb", ".php",
}
DOC_EXT = {".pdf", ".docx", ".xlsx", ".pptx"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_EXT = sorted(DOC_EXT | TEXT_EXT | IMAGE_EXT)
MAX_IMAGE_SIDE = 2048            # images are downscaled to fit this before being sent to the model


# ---------------------------------------------------------------- extraction
def _pdf(data: bytes):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            raise ValueError("This PDF is password-protected.")
    pages = []
    for i, page in enumerate(reader.pages, 1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(f"[Page {i}]\n{text}")
    return "\n\n".join(pages), {"pages": len(reader.pages)}


def _docx(data: bytes):
    import docx
    document = docx.Document(io.BytesIO(data))
    parts = [p.text for p in document.paragraphs if p.text.strip()]
    for n, table in enumerate(document.tables, 1):
        rows = [" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows]
        parts.append(f"[Table {n}]\n" + "\n".join(rows))
    return "\n".join(parts), {}


def _xlsx(data: bytes):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        parts = []
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows(values_only=True):
                if any(v is not None for v in row):
                    rows.append(",".join("" if v is None else str(v) for v in row))
                if len(rows) >= 5000:
                    rows.append("...[more rows not shown]")
                    break
            parts.append(f"[Sheet: {ws.title}]\n" + "\n".join(rows))
        return "\n\n".join(parts), {"sheets": len(wb.worksheets)}
    finally:
        wb.close()


def _pptx(data: bytes):
    from pptx import Presentation
    prs = Presentation(io.BytesIO(data))
    parts = []
    for i, slide in enumerate(prs.slides, 1):
        texts = [s.text_frame.text.strip() for s in slide.shapes if s.has_text_frame and s.text_frame.text.strip()]
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                texts.append(f"Speaker notes: {notes}")
        parts.append(f"[Slide {i}]\n" + "\n".join(texts))
    return "\n\n".join(parts), {"slides": len(prs.slides)}


def _text(data: bytes, ext: str):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    if ext in (".html", ".htm"):
        soup = BeautifulSoup(text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = soup.get_text("\n")
    return text, {}


def _extract(ext: str, data: bytes):
    if ext == ".pdf":
        return _pdf(data)
    if ext == ".docx":
        return _docx(data)
    if ext == ".xlsx":
        return _xlsx(data)
    if ext == ".pptx":
        return _pptx(data)
    return _text(data, ext)


def _process_image(data: bytes):
    """Validate, auto-rotate, downscale and re-encode an image. Re-encoding also strips EXIF/GPS metadata."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        img.load()
    except (UnidentifiedImageError, OSError):
        raise ValueError("This file is not a valid image.")
    original = img.size
    img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
    transparent = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
    out = io.BytesIO()
    if transparent:
        img.convert("RGBA").save(out, "PNG", optimize=True)
        mime, suffix = "image/png", ".png"
    else:
        img.convert("RGB").save(out, "JPEG", quality=88)
        mime, suffix = "image/jpeg", ".jpg"
    return out.getvalue(), mime, suffix, original, img.size


# ---------------------------------------------------------------- storage
COLUMNS = "id, kind, name, ext, size, chars, meta, created_at, text, mime, stored"


def _row(row: dict) -> dict:
    doc = dict(row)
    doc["created_at"] = doc["created_at"].timestamp()
    return doc


def public(doc: dict) -> dict:
    info = {k: doc[k] for k in ("id", "name", "ext", "size", "meta")}
    info["kind"] = doc.get("kind", "document")
    info["chars"] = doc.get("chars", 0)
    return info


def image_file(file_id: str) -> tuple[Path, str] | None:
    """Path and MIME type of a stored image, or None."""
    doc = load(file_id)
    if not doc or doc.get("kind") != "image":
        return None
    path = FILES_DIR / doc["stored"]
    return (path, doc["mime"]) if path.exists() else None


@functools.lru_cache(maxsize=32)
def image_data_url(file_id: str) -> str | None:
    found = image_file(file_id)
    if not found:
        return None
    path, mime = found
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def load(file_id: str) -> dict | None:
    if not (file_id and _ID.match(file_id)):
        return None
    with db.cursor() as cur:
        cur.execute(f"SELECT {COLUMNS} FROM files WHERE id = %s", (file_id,))
        row = cur.fetchone()
    return _row(row) if row else None


def delete(file_id: str) -> bool:
    if not (file_id and _ID.match(file_id)):
        return False
    with db.cursor() as cur:
        cur.execute("DELETE FROM files WHERE id = %s RETURNING stored", (file_id,))
        row = cur.fetchone()
    if row is None:
        return False
    if row["stored"]:
        (FILES_DIR / row["stored"]).unlink(missing_ok=True)
        image_data_url.cache_clear()
    return True


def _insert(doc: dict) -> dict:
    with db.cursor() as cur:
        cur.execute(
            """INSERT INTO files (id, kind, name, ext, size, chars, meta, created_at, text, mime, stored)
                    VALUES (%(id)s, %(kind)s, %(name)s, %(ext)s, %(size)s, %(chars)s, %(meta)s,
                            %(created_at)s, %(text)s, %(mime)s, %(stored)s)""",
            {**doc, "meta": Jsonb(doc["meta"]),
             "created_at": datetime.fromtimestamp(doc["created_at"], timezone.utc)},
        )
    return public(doc)


async def _save_image(name: str, ext: str, data: bytes) -> dict:
    encoded, mime, suffix, original, size = await asyncio.to_thread(_process_image, data)
    file_id = uuid.uuid4().hex
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    (FILES_DIR / f"{file_id}{suffix}").write_bytes(encoded)
    return _insert({
        "id": file_id, "kind": "image", "name": name, "ext": ext, "size": len(data), "chars": 0,
        "mime": mime, "stored": f"{file_id}{suffix}", "created_at": time.time(), "text": None,
        "meta": {"width": original[0], "height": original[1],
                 "sent_width": size[0], "sent_height": size[1]},
    })


async def save_upload(filename: str, data: bytes) -> dict:
    name = Path(filename).name[:200] or "document"
    ext = Path(name).suffix.lower()
    if ext not in DOC_EXT and ext not in TEXT_EXT and ext not in IMAGE_EXT:
        raise ValueError(f"Unsupported file type '{ext or name}'. "
                         "Try an image, PDF, Word, Excel, PowerPoint or a text file.")
    if len(data) > MAX_BYTES:
        raise ValueError(f"File is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    if ext in IMAGE_EXT:
        return await _save_image(name, ext, data)

    text, meta = await asyncio.to_thread(_extract, ext, data)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise ValueError("No readable text found in this file (it may be a scanned PDF or image-only document).")
    if len(text) > MAX_CHARS:
        text, meta["truncated"] = text[:MAX_CHARS], True

    return _insert({"id": uuid.uuid4().hex, "kind": "document", "name": name, "ext": ext,
                    "size": len(data), "chars": len(text), "meta": meta,
                    "created_at": time.time(), "text": text, "mime": None, "stored": None})


# ---------------------------------------------------------------- prompt building
def _describe(doc: dict) -> str:
    details = [f"{doc['chars']:,} characters"]
    for key in ("pages", "slides", "sheets"):
        if key in doc["meta"]:
            details.append(f"{doc['meta'][key]} {key}")
    return f'Attached document "{doc["name"]}" (file_id: {doc["id"]}; {", ".join(details)})'


def default_prompt(attached: list[dict]) -> str:
    kinds = {a.get("kind", "document") for a in attached}
    if kinds == {"image"}:
        return "Please describe the attached image(s)."
    if kinds == {"document"}:
        return "Please summarize the attached document(s)."
    return "Please review the attached files."


def build_message(user_text: str, file_ids: list[str]) -> tuple[str, list[dict], list[str]]:
    """Return the model-facing user text (with document contents), attachment metadata for the UI,
    and the ids of images to send to the model as image inputs."""
    found = [d for d in (load(i) for i in dict.fromkeys(file_ids)) if d]
    if not found:
        return user_text, [], []
    docs = [d for d in found if d.get("kind") != "image"]
    images = [d for d in found if d.get("kind") == "image"]
    budget, blocks = TOTAL_INLINE, []
    for n, img in enumerate(images, 1):
        blocks.append(f'Attached image {n}: "{img["name"]}" ({img["meta"]["width"]}x{img["meta"]["height"]}), shown below.')
    for doc in docs:
        if doc["chars"] <= min(INLINE_LIMIT, budget):
            budget -= doc["chars"]
            blocks.append(f"{_describe(doc)}:\n<document>\n{doc['text']}\n</document>")
        else:
            blocks.append(
                f"{_describe(doc)}. It is too long to include in full; here is the beginning:\n"
                f"<document_excerpt>\n{doc['text'][:EXCERPT]}\n</document_excerpt>\n"
                "Use search_document and read_document with this file_id to find and read "
                "the parts you need before answering."
            )
    content = user_text + "\n\n" + "\n\n".join(blocks)
    return content, [public(d) for d in found], [img["id"] for img in images]


# ---------------------------------------------------------------- agent tools
_STOP = set("the and for are was were with that this from what which who whom when where why how does did "
            "about into than then them they there their have has had not but you your can will would "
            "should could all any its also".split())


def _require(file_id: str) -> dict:
    doc = load(file_id)
    if doc is None:
        raise ValueError(f"no document with file_id '{file_id}'")
    if doc.get("kind") == "image":
        raise ValueError(f"'{doc['name']}' is an image; look at it directly instead of reading it as text")
    return doc


async def read_document(file_id: str, offset: int = 0, length: int = 8000):
    doc = _require(file_id)
    offset = max(0, int(offset))
    length = max(500, min(int(length), 12000))
    chunk = doc["text"][offset:offset + length]
    end = offset + len(chunk)
    return {"name": doc["name"], "offset": offset, "end": end, "total_chars": doc["chars"],
            "has_more": end < doc["chars"], "text": chunk}


async def search_document(file_id: str, query: str, max_results: int = 5):
    doc = _require(file_id)
    text, low = doc["text"], doc["text"].lower()
    terms = [t for t in re.findall(r"\w{3,}", query.lower()) if t not in _STOP]
    phrase = query.lower().strip()
    if not terms and not phrase:
        raise ValueError("query is empty")

    size, step, scored = 1500, 1000, []
    for start in range(0, max(len(text), 1), step):
        window = low[start:start + size]
        counts = Counter(re.findall(r"\w{3,}", window))
        score = sum(min(counts[t], 5) for t in terms) + len({t for t in terms if counts[t]}) * 3
        if phrase and phrase in window:
            score += 10
        if score:
            scored.append((score, start))
        if start + size >= len(text):
            break

    results, taken = [], []
    for score, start in sorted(scored, reverse=True):
        if any(abs(start - s) < size for s in taken):  # skip overlapping windows
            continue
        taken.append(start)
        results.append({"offset": start, "score": score, "text": text[start:start + size]})
        if len(results) >= max(1, min(int(max_results), 10)):
            break
    if not results:
        return f"No matches for '{query}' in {doc['name']}. Try different keywords, or read_document from offset 0."
    return {"name": doc["name"], "total_chars": doc["chars"], "matches": results}


TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "search_document",
        "description": "Keyword search inside an attached document. Returns the best-matching passages "
                       "with their character offsets. Use for long documents.",
        "parameters": {"type": "object", "properties": {
            "file_id": {"type": "string"},
            "query": {"type": "string", "description": "Keywords or a phrase to look for"},
            "max_results": {"type": "integer", "description": "1-10, default 5"},
        }, "required": ["file_id", "query"]},
    }},
    {"type": "function", "function": {
        "name": "read_document",
        "description": "Read part of an attached document, starting at a character offset.",
        "parameters": {"type": "object", "properties": {
            "file_id": {"type": "string"},
            "offset": {"type": "integer", "description": "Character offset to start from (default 0)"},
            "length": {"type": "integer", "description": "Characters to read, up to 12000 (default 8000)"},
        }, "required": ["file_id"]},
    }},
]
TOOLS = {"search_document": search_document, "read_document": read_document}
