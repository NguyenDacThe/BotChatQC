"""Content-addressed staging profiles. Never infer approval from successful parsing."""

import hashlib
import io
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from pypdf import PdfReader

from minhan.domain import POLICY_ROWS
from minhan.manifest import ValidatedCorpus, ValidatedDocument, safe_path


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


PARSER: dict[str, Any] = {
    "parse_type": 1,
    "parser_id": "general",
    "language": "Vietnamese",
    "parser_config": {
        "GeneralChunker:SixApplesFall": {"chunk_token_size": 384},
        "Extractor:AutoExtractDefault": {
            "llm_id": "",
            "keywords": {"top_n": 0},
            "questions": {"top_n": 0},
            "tags": {"top_n": 0},
            "summary": {"enabled": False},
        },
    },
}
EMBEDDING = "text-embedding-3-small@vc-phase0@OpenAI"
PROFILE = digest([PARSER, EMBEDDING, 1536, "v1.1.0"])
PILOT = frozenset(("TL-001@1.0", "TL-003@2.0", "TL-052@1.0"))


def acl_hash(corpus: ValidatedCorpus) -> str:
    by_doc: dict[str, tuple[str, tuple[str, ...]]] = {}
    for d in corpus.documents:
        grant = (d.bucket, tuple(sorted(d.allowed)))
        if by_doc.setdefault(d.doc_id, grant) != grant:
            raise ValueError("version_acl_conflict")
    return digest([POLICY_ROWS, sorted({(d.doc_id, d.bucket) for d in corpus.documents})])


def job_key(d: ValidatedDocument) -> str:
    return digest([d.record_id, d.sha256, d.bucket, PROFILE])


def source(root: Path, d: ValidatedDocument) -> bytes:
    blob = safe_path(root, d.source).read_bytes()
    if hashlib.sha256(blob).hexdigest() != d.sha256:
        raise ValueError("source_changed")
    return blob


def clean(text: str) -> str:
    return " ".join(text.split())


def legal_page(text: str) -> str:
    """Keep row breaks and legal numbering. Only strip a complete gazette running head."""
    normalized = unicodedata.normalize("NFC", text).replace("\r\n", "\n")
    header = r"CÔNG BÁO/Số [0-9]+(?:-VBHN| \+ [0-9]+)?/Ngày \d{1,2}-\d{1,2}-\d{4}"
    return re.sub(
        rf"^\s*(?:\d+\s+{header}|{header}\s+\d+)[ \t]*\n",
        "",
        normalized,
        count=1,
    ).strip()


class PDFLines(list[str]):
    """Original non-blank lines with one-based physical page provenance."""

    def __init__(self, blob: bytes):
        super().__init__()
        self.pages: list[int] = []
        for number, page in enumerate(PdfReader(io.BytesIO(blob)).pages, 1):
            for line in page.extract_text().splitlines():
                if content := clean(line):
                    self.append(content)
                    self.pages.append(number)


def passages(blob: bytes, suffix: str) -> list[str]:
    """Read original paragraphs/rows for QC, never use as a retrieval index."""
    if suffix == ".pdf":
        return PDFLines(blob)
    else:
        with ZipFile(io.BytesIO(blob)) as z:
            body = ET.fromstring(z.read("word/document.xml")).find("{*}body")  # noqa: S314
        if body is None:
            raise ValueError("missing_body")
        raw = []
        for element in body:
            if element.tag.endswith("}tbl"):
                for row in element.findall("{*}tr"):
                    raw.append(
                        " ".join(
                            "".join(t.text or "" for t in cell.iterfind(".//{*}t"))
                            for cell in row.findall("{*}tc")
                        )
                    )
            else:
                raw.append("".join(t.text or "" for t in element.iterfind(".//{*}t")))
    return [clean(line) for line in raw if clean(line)]


def anchors(lines: list[str]) -> tuple[str, ...]:
    end = next(
        (i for i, line in enumerate(lines) if line.startswith(("Quản lý văn bản", "Phụ lục A"))),
        len(lines),
    )
    body = [
        line
        for line in lines[:end]
        if len(line) >= 20
        and not line.startswith(("MINH AN ", "Trang ", "TL-"))
        and not re.match(r"^Điều \d+\.", line)
    ]
    if len(body) < 3:
        raise ValueError("insufficient_source")
    return body[0], body[len(body) // 2], body[-1]


def check_legal_anchors(lines: list[str], chunks: Iterable[str]) -> None:
    """Compare fixed article headings instead of gazette headers and signatures."""
    headings = [line for line in lines if re.match(r"^Điều [0-9]+\.", line)]
    normalized = [plain(s) for s in chunks]
    if not lines:
        if not any(re.search(r"Điều [0-9]+", s) for s in normalized):
            raise ValueError("ocr_missing_articles")
        raise ValueError("scan_reference_required")
    if len(headings) < 3 or not all(
        covered(headings[i], normalized) for i in (0, len(headings) // 2, -1)
    ):
        raise ValueError("article_anchor_failure")


def check_anchors(lines: list[str], chunks: Iterable[str]) -> bool:
    normalized = [plain(s) for s in chunks]
    return all(covered(a, normalized) for a in anchors(lines))


def plain(text: str) -> str:
    import html

    return clean(html.unescape(re.sub(r"<[^>]{1,150}>", " ", text)))


def covered(anchor: str, chunks: list[str]) -> bool:
    # RAGFlow returns tables separately. Require the exact sentence including
    # both sides of a split, in the same document. Never use fuzzy OCR matches.
    if any(anchor in chunk for chunk in chunks):
        return True
    return any(
        any(chunk.endswith(anchor[:i]) for chunk in chunks)
        and any(chunk.startswith(anchor[i + 1 :]) for chunk in chunks)
        for i, ch in enumerate(anchor)
        if ch == " " and 8 <= i <= len(anchor) - 9
    )
