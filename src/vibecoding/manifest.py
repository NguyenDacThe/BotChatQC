import csv
import hashlib
import json
import re
import stat
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from vibecoding.config import http_url
from vibecoding.domain import BUCKETS, PERSONAS

CORPUS = "01_Kho_tri_thuc"
MANAGEMENT = "02_Quan_ly_du_lieu_KHONG_UPLOAD_RAG"
MANIFEST = "VibeCoding_dataset_manifest_v1.csv"
DEPARTMENTS = {
    "HR": ("HR", "01_Nhan_su", 14),
    "FIN": ("FIN", "02_Tai_chinh", 14),
    "IT": ("IT", "03_Cong_nghe_thong_tin", 14),
    "COMMON": ("COM", "04_Tai_lieu_chung", 6),
}
EXPECTED_IDS = {
    f"{prefix}-{index:02d}": department
    for department, (prefix, _, count) in DEPARTMENTS.items()
    for index in range(1, count + 1)
}
RULES = {
    ("ALL" if bucket == "vc-all" else bucket.removeprefix("vc-").replace("-", "_").upper()): bucket
    for bucket in BUCKETS
}
BUCKET_COUNTS = {
    "vc-all": 35,
    "vc-hr-team": 1,
    "vc-hr-manager": 2,
    "vc-fin-team": 2,
    "vc-fin-manager": 3,
    "vc-it-team": 3,
    "vc-it-manager": 1,
    "vc-director": 1,
}
ALLOW_COUNTS = dict(zip(PERSONAS, (36, 38, 37, 40, 38, 39, 48), strict=True))


class ManifestError(ValueError):
    """Only static, sanitized identifiers are included in error messages."""


@dataclass(frozen=True, repr=False)
class ValidatedDocument:
    doc_id: str
    department: str
    kind: str
    title: str
    bucket: str
    sha256: str
    source: PurePosixPath
    source_url: str | None
    effective_from: date | None
    allowed: frozenset[str]


@dataclass(frozen=True)
class ValidatedCorpus:
    documents: tuple[ValidatedDocument, ...] = field(repr=False)
    input_sha256: str

    @property
    def allow(self) -> int:
        return sum(len(doc.allowed) for doc in self.documents)

    @property
    def deny(self) -> int:
        return len(self.documents) * len(PERSONAS) - self.allow


def _is_link(path: Path) -> bool:
    details = path.lstat()
    return path.is_symlink() or bool(
        getattr(details, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def safe_path(root: Path, relative: PurePosixPath) -> Path:
    if (
        relative.is_absolute()
        or not relative.parts
        or ".." in relative.parts
        or any(re.search(r'[\\:*?"<>|\x00-\x1f]|[ .]$', part) for part in relative.parts)
    ):
        raise ManifestError("unsafe_path")
    current = root
    for part in (".", *relative.parts):
        current /= part
        if _is_link(current):
            raise ManifestError("unsafe_path")
    if not current.resolve().is_relative_to(root.resolve()):
        raise ManifestError("unsafe_path")
    return current


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_source(root: Path, relative: PurePosixPath, sha: str, size: int) -> None:
    path = safe_path(root, relative)
    if (
        not path.is_file()
        or not re.fullmatch("[a-f0-9]{64}", sha)
        or path.stat().st_size != size
        or checksum(path) != sha
    ):
        raise ManifestError("source_integrity")
    if relative.suffix == ".pdf":
        with path.open("rb") as stream:
            if stream.read(5) == b"%PDF-":
                return
    elif relative.suffix == ".docx":
        with ZipFile(path) as docx:
            if {"[Content_Types].xml", "word/document.xml"}.issubset(docx.namelist()):
                return
    raise ManifestError("source_format")


def _indexed_csv(
    path: Path, key: str, required: set[str], *, exact: bool = False
) -> dict[str, dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        headers = reader.fieldnames or []
        if (
            len(set(headers)) != len(headers)
            or not required.issubset(headers)
            or (exact and set(headers) != required)
        ):
            raise ManifestError("csv_columns")
        result = {}
        for row in reader:
            if None in row or None in row.values() or not row[key] or row[key] in result:
                raise ManifestError("csv_row")
            result[row[key]] = row
        return result


def _verify_pair(
    doc_id: str,
    row: dict[str, str],
    matrix: dict[str, str],
    law: dict[str, str] | None,
    root: Path,
) -> ValidatedDocument:
    dept, kind, rule = row["department"], row["kind"], row["access_rule"]
    bucket = RULES.get(rule)
    if (
        dept != EXPECTED_IDS[doc_id]
        or not bucket
        or not row["title"].strip()
        or not row["parse_hint"].strip()
        or matrix["department"] != dept
        or matrix["access_rule"] != rule
        or any(matrix[p] not in {"0", "1"} for p in PERSONAS)
    ):
        raise ManifestError("manifest_metadata")
    if rule not in {"ALL", "DIRECTOR"} and not rule.startswith(dept + "_"):
        raise ManifestError("owner_rule")
    allowed = frozenset(p for p in PERSONAS if matrix[p] == "1")
    declared = row["allowed_personas"].split(";")
    if allowed != BUCKETS[bucket] or sorted(declared) != sorted(allowed):
        raise ManifestError("matrix_rule")
    filename = PurePosixPath(row["filename"].replace(chr(92), "/"))
    if kind not in {"PUBLIC_LAW", "SYNTHETIC_INTERNAL"}:
        raise ManifestError("source_kind")
    is_law = kind == "PUBLIC_LAW"
    subfolder = "01_Van_ban_phap_luat" if is_law else "02_Chinh_sach_noi_bo"
    if (
        len(filename.parts) != 4
        or filename.parts[:3] != (CORPUS, DEPARTMENTS[dept][1], subfolder)
        or filename.suffix not in {".pdf", ".docx"}
        or row["format"] != filename.suffix[1:].upper()
    ):
        raise ManifestError("corpus_path")
    source_url = None
    if is_law:
        if (
            law is None
            or rule != "ALL"
            or filename.suffix != ".pdf"
            or not row["document_number"].strip()
            or not row["issued_date"].strip()
            or not all(http_url(row[key], reference=True) for key in ("source_page", "pdf_url"))
            or any(
                law.get(key) != row[key]
                for key in (
                    "document_number",
                    "department",
                    "issued_date",
                    "sha256",
                    "source_page",
                    "pdf_url",
                )
            )
            or law.get("effective_date")
            != (
                None
                if row["effective_date"] == "SEE_CONSOLIDATED_PROVISIONS"
                else row["effective_date"]
            )
            or law.get("corpus_path") != filename.as_posix()
            or not law.get("legal_status_review")
        ):
            raise ManifestError("law_metadata")
        source_url = row["source_page"]
    elif law is not None or row["source_page"] or row["pdf_url"]:
        raise ManifestError("internal_metadata")
    for key in ("issued_date", "effective_date"):
        if row[key] and row[key] != "SEE_CONSOLIDATED_PROVISIONS":
            date.fromisoformat(row[key])
    if not is_law and not row["effective_date"]:
        raise ManifestError("internal_date")
    effective = date.fromisoformat(row["effective_date"]) if not is_law else None
    check_source(root, filename, row["sha256"], int(row["bytes"]))
    return ValidatedDocument(
        doc_id,
        dept,
        kind,
        row["title"],
        bucket,
        row["sha256"],
        filename,
        source_url,
        effective,
        allowed,
    )


def _actual_files(root: Path, directory: PurePosixPath) -> set[PurePosixPath]:
    files: set[PurePosixPath] = set()
    for entry in safe_path(root, directory).iterdir():
        if _is_link(entry):
            raise ManifestError("unsafe_path")
        relative = directory / entry.name
        if entry.is_dir():
            if len(relative.parts) >= 4:
                raise ManifestError("corpus_path")
            files.update(_actual_files(root, relative))
        elif entry.is_file():
            files.add(relative)
        else:
            raise ManifestError("corpus_path")
    return files


def validate(root: Path) -> ValidatedCorpus:
    try:
        # Validate every component before opening an input.
        absolute = root.absolute()
        if any(_is_link(component) for component in (*reversed(absolute.parents), absolute)):
            raise ManifestError("unsafe_path")
        manifest, matrix, personas, laws = (
            safe_path(absolute, PurePosixPath(MANAGEMENT, name))
            for name in (
                MANIFEST,
                "document_persona_matrix.csv",
                "personas_test_proposed.csv",
                "legal_sources.json",
            )
        )
        documents = _indexed_csv(
            manifest,
            "doc_id",
            {
                "doc_id",
                "department",
                "title",
                "kind",
                "format",
                "access_rule",
                "document_number",
                "issued_date",
                "effective_date",
                "source_page",
                "pdf_url",
                "filename",
                "status",
                "parse_hint",
                "sha256",
                "bytes",
                "allowed_personas",
            },
        )
        acl = _indexed_csv(
            matrix, "doc_id", {"doc_id", "department", "access_rule", *PERSONAS}, exact=True
        )
        persona_rows = _indexed_csv(personas, "persona_id", {"persona_id", "department", "level"})
        if set(documents) != set(EXPECTED_IDS) or set(acl) != set(EXPECTED_IDS):
            raise ManifestError("document_ids")
        if {
            key: (row["department"], row["level"]) for key, row in persona_rows.items()
        } != PERSONAS:
            raise ManifestError("personas")
        raw_laws = json.loads(laws.read_text(encoding="utf-8-sig"))
        if not isinstance(raw_laws, list) or any(not isinstance(item, dict) for item in raw_laws):
            raise ManifestError("law_metadata")
        law_rows = {item["doc_id"]: item for item in raw_laws}
        if (
            len(law_rows) != len(raw_laws)
            or set(law_rows).difference(EXPECTED_IDS) not in (set(), {"HR-06-APP"})
            or (law_rows.get("HR-06-APP") or {}).get("corpus_path") is not None
            or set(law_rows).intersection(EXPECTED_IDS)
            != {key for key, row in documents.items() if row["kind"] == "PUBLIC_LAW"}
        ):
            raise ManifestError("law_metadata")
        validated = tuple(
            _verify_pair(doc_id, row, acl[doc_id], law_rows.get(doc_id), absolute)
            for doc_id, row in documents.items()
        )
        listed = {doc.source for doc in validated}
        if (
            len({path.as_posix().casefold() for path in listed}) != 48
            or len({doc.sha256 for doc in validated}) != 48
            or listed != _actual_files(absolute, PurePosixPath(CORPUS))
            or Counter(doc.source.suffix for doc in validated) != {".pdf": 27, ".docx": 21}
            or Counter(doc.kind for doc in validated)
            != {"PUBLIC_LAW": 15, "SYNTHETIC_INTERNAL": 33}
            or Counter(doc.bucket for doc in validated) != BUCKET_COUNTS
            or Counter(p for doc in validated for p in doc.allowed) != ALLOW_COUNTS
        ):
            raise ManifestError("corpus_distribution")
        digest = hashlib.sha256(
            "".join(checksum(p) for p in (manifest, matrix, personas, laws)).encode()
        )
        return ValidatedCorpus(validated, digest.hexdigest())
    except ManifestError:
        raise
    except FileNotFoundError:
        raise ManifestError("missing_input") from None
    except (OSError, ValueError, TypeError, KeyError, BadZipFile, csv.Error):
        raise ManifestError("invalid_dataset_input") from None
