"""Read native DOCX paragraphs and table cells in the pinned PDF bookmark order."""

import hashlib
import io
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import ZipFile

from minhan.kb import clean, source
from minhan.manifest import MANAGEMENT, WORD_PINS, ManifestError, ValidatedDocument, safe_path

NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def read_pages(blob: bytes, *, lines: bool = False) -> list[str]:
    with ZipFile(io.BytesIO(blob)) as z:
        body = ET.fromstring(z.read("word/document.xml")).find(NS + "body")  # noqa: S314
    if body is None:
        raise ManifestError("word_body")
    result: list[str] = []
    active = False
    parts: list[str] = []
    for el in body:
        n = str(len(result) + 1)
        if el.tag == NS + "bookmarkStart":
            if active or el.get(NS + "name") != "PDF_" + n or el.get(NS + "id") != n:
                raise ManifestError("word_locator")
            active = True
        elif el.tag == NS + "bookmarkEnd":
            if not active or el.get(NS + "id") != n:
                raise ManifestError("word_boundary")
            result.append(("\n" if lines else " ").join(parts))
            parts.clear()
            active = False
        elif el.tag in (NS + "tbl", NS + "p") and active:
            part = clean(" ".join(t.text or "" for t in el.iter(NS + "t")))
            if part:
                parts.append(part)
        elif el.tag != NS + "sectPr" or active:
            raise ManifestError("word_structure")
    if active or not result:
        raise ManifestError("word_incomplete")
    return result


def check_pages(
    root: Path, d: ValidatedDocument, meta: dict[str, Any], *, lines: bool = False
) -> list[str]:
    if (
        d.source.suffix != ".docx"
        or meta["docx"] != d.sha256
        or meta["original"] != d.archived_sha256
    ):
        raise ManifestError("word_provenance")
    pages = read_pages(source(root, d), lines=lines)
    hashes = {item["file"]: item["sha"] for item in meta["inputs"]}
    for i, (value, row) in enumerate(zip(pages, meta["pages"], strict=True), 1):
        if (
            row["page"] != i
            or row["pdf_sha"] != hashes[row["part"]]
            or row["text_sha"] != hashlib.sha256(clean(value).encode()).hexdigest()
        ):
            raise ManifestError("word_page_hash")
    return pages


def review_pages(root: Path, d: ValidatedDocument, first: int, last: int) -> tuple[str, list[str]]:
    number, pages, _, _ = review_window(root, d, first, last)
    return number, [clean(p) for p in pages]


def review_window(
    root: Path, d: ValidatedDocument, first: int, last: int
) -> tuple[str, list[str], str, str | None]:
    """Keep paragraph starts and fetch adjacent context from the same pinned DOCX."""
    import json

    name = "law_pages.json"
    data = safe_path(root, PurePosixPath(MANAGEMENT, name)).read_bytes()
    if hashlib.sha256(data).hexdigest() != WORD_PINS[name]:
        raise ManifestError("word_index_hash")
    meta = json.loads(data)[d.doc_id]
    values = check_pages(root, d, meta, lines=True)
    if not 1 <= first <= last <= len(values):
        raise ValueError("unverified_layout")
    result = []
    for row in meta["pages"][first - 1 : last]:
        value = values[row["page"] - 1]
        if row["layout"] != "text":
            # A verified article can start below an unverified table. Never
            # include table text, even when it shares the physical page.
            if row["layout"] != "table_review" or not row.get("verified_suffix"):
                raise ValueError("unverified_layout")
            suffix = row["verified_suffix"]
            if not clean(value).endswith(suffix):
                raise ValueError("invalid_suffix")
            value = value[-len(suffix) :]
        result.append(value)

    def adjacent(n: int) -> str:
        return values[n - 1] if meta["pages"][n - 1]["layout"] == "text" else ""

    previous = adjacent(first - 1) if first > 1 else ""
    following = adjacent(last + 1) if last < len(values) else None
    return meta["number"], result, previous, following
