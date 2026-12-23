import csv
import hashlib
import json
import re
import stat
import sys
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from minhan.config import http_url
from minhan.domain import BUCKETS, PERSONAS, POLICY_ROWS

CORPUS = "01_Kho_tri_thuc"
MANAGEMENT = "02_Quan_ly_KHONG_UPLOAD_RAG"
MANIFEST = "Danh_muc_tai_lieu.csv"
BUCKET_COUNTS = {
    "G-ALL": 25,
    "G-NS": 4,
    "G-NS-QL": 3,
    "G-TC": 4,
    "G-TC-QL": 3,
    "G-IT": 4,
    "G-BGD": 3,
    "G-LOCK": 2,
}
DEPARTMENTS = {
    "Phòng Nhân sự": ("NS", "01_Nhan_su"),
    "Phòng Tài chính": ("TC", "02_Tai_chinh"),
    "Phòng Công nghệ thông tin": ("IT", "03_IT"),
    "Ban giám đốc": ("BGD", "04_Ban_giam_doc"),
    "Văn phòng công ty": ("COMMON", "05_Chung"),
}
# Original management inputs from the approved ZIP. Replacing a file and its CSV
# hash together must not silently authorize a different release.
PINS = {
    "Danh_muc_tai_lieu.csv": "8ace13d61500f12ca0c70ac5280db8728e9e9e02a02e372011ff1fad2ead728e",
    "Danh_muc_tai_lieu.xlsx": "1d29fc90745119adc038666876d63d50a6fd5718a3b9824e0f2601731a9b1799",
    "acl_policy_draft.json": "027fa6f1e8135636d63cbf8b3c92ccbdded1b61ae5f27b9c994de84e60126b5f",
    "document_persona_matrix.csv": "09cb25f2508dcbe6f7b43630304e4d16b06a442b86b2e1731304cf8110378985",
    "personas.csv": "d9db5da73c25cb8f22d6f1d57d8f588c4c01e2104ae27796ccce179bc71410ae",
    "legal_sources.csv": "e86f6b48de7f0bf09acacd89f776fa2e885f0dc28df74fe4e02c9968da40dd0f",
    "multi_source_design.csv": "10809a8ff59217ef1bd7c371650953998fa23e23174880da1660ddd2918b5a21",
}


# Accept either complete revision, never a mix of management files.
GAZETTE_PINS = {
    **PINS,
    "original_catalog.csv": PINS[MANIFEST],
    "Danh_muc_tai_lieu.csv": "36d7027f7ba93ebe86d835d0d464b15a07ea7f86430a38dbe9c7a3fdb5ed68a8",
    "Danh_muc_tai_lieu.xlsx": "216bbdfa162f98a95de48c3a4296e193a38a4c7819d14b222745c9320df2dca2",
    "acl_policy_draft.json": "afaa36aba58f65a9f7009e68cb4869bda06f0a1f8d614795d68f511850714604",
    "legal_sources.csv": "7e688444c0199ed7442edb704899ea16d10d71d83a57f306b071efb0d1fe9b18",
}


WORD_PINS = {
    **PINS,
    "Danh_muc_tai_lieu.csv": "027b378e4f3a15bdce3523b8b01e264424fbb627b5c7d29d259871922b3be5fa",
    "Danh_muc_tai_lieu.xlsx": "099fb69628c8dbd9c1fb4bbc8a2179e076bcb272cc9f5ae7ba6427fb73d54fbf",
    "acl_policy_draft.json": "fbeb7c332f81e117d259a1d758b0c24f3809185b8f5ac2b5a0d2a4d41173ca80",
    "legal_sources.csv": "d4ff235a1c2973f52dc79dea3865c47ad951126cf94cff8ddc8eec5f4b4385d4",
    "original_catalog.csv": "8ace13d61500f12ca0c70ac5280db8728e9e9e02a02e372011ff1fad2ead728e",
    "law_pages.json": "bac84a8aa3d723ce0eb516c529bbb6aec9e2a7aac50a313d7f8eeaf7010cc0b1",
}


def manifest_hash(pins: dict[str, str]) -> str:
    return hashlib.sha256("".join(pins.values()).encode()).hexdigest()


ORIGINAL = manifest_hash(PINS)
GAZETTE = manifest_hash(GAZETTE_PINS)
WORD = manifest_hash(WORD_PINS)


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
    version: str = "1.0"
    effective_to: date | None = None  # inclusive in the catalog
    status: str = "CURRENT"
    archived_sha256: str | None = None

    @property
    def registry_source(self) -> PurePosixPath:
        return self.source.with_suffix(".pdf") if self.archived_sha256 else self.source

    @property
    def registry_sha256(self) -> str:
        return self.archived_sha256 or self.sha256

    @property
    def record_id(self) -> str:
        return f"{self.doc_id}@{self.version}"


@dataclass(frozen=True)
class ValidatedCorpus:
    documents: tuple[ValidatedDocument, ...] = field(repr=False)
    input_sha256: str

    @property
    def registry_pin(self) -> str:
        return ORIGINAL if self.input_sha256 in (GAZETTE, WORD) else self.input_sha256

    @property
    def allow(self) -> int:
        return sum(len(doc.allowed) for doc in self.documents)

    @property
    def deny(self) -> int:
        return len(self.documents) * len(PERSONAS) - self.allow


def _is_link(path: Path) -> bool:
    details = path.lstat()
    return path.is_symlink() or bool(
        sys.platform == "win32" and details.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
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


def _actual_files(root: Path, directory: PurePosixPath) -> set[PurePosixPath]:
    files: set[PurePosixPath] = set()
    for entry in safe_path(root, directory).iterdir():
        if _is_link(entry):
            raise ManifestError("unsafe_path")
        relative = directory / entry.name
        if entry.is_dir():
            if len(relative.parts) >= 5:
                raise ManifestError("corpus_path")
            files.update(_actual_files(root, relative))
        elif entry.is_file():
            files.add(relative)
        else:
            raise ManifestError("corpus_path")
    return files


Row = dict[str, str]


def _record(row: Row, matrix: Row, law: Row | None, root: Path) -> ValidatedDocument:
    doc, version, group = row["doc_id"], row["version"], row["group"]
    keys = ("record_id", "doc_id", "version", "group")
    if (
        not re.fullmatch(r"TL-[0-9]{3}", doc)
        or row["record_id"] != f"{doc}@{version}"
        or not all(row[k].strip() for k in ("author", "title", "document_number", "parser_hint"))
        or group not in BUCKETS
        or row["activation"] != "DENY_ALL_PENDING_REVIEW"
        or any(matrix[k] != row[k] for k in keys)
    ):
        raise ManifestError("manifest_metadata")
    allowed = BUCKETS[group]
    if any(matrix[p] != str(int(p in allowed)) for p in PERSONAS) or row[
        "allowed_personas"
    ] != ";".join(sorted(allowed)):
        raise ManifestError("matrix_rule")
    dept, folder = DEPARTMENTS[row["department"]]
    path = PurePosixPath(row["relative_path"])
    public = row["source_type"] == "PUBLIC_LAW"
    kind_folder = "01_Van_ban_phap_luat" if public else "02_Chinh_sach_noi_bo"
    if (
        path.parts[:-1] != (CORPUS, folder, kind_folder, group)
        or path.as_posix() != row["relative_path"]
        or not path.name.startswith(doc + "_")
        or path.suffix not in {".docx", ".pdf"}
        or path.suffix[1:].upper() != row["format"]
    ):
        raise ManifestError("corpus_path")
    issued = date.fromisoformat(row["issued_date"])
    start = (
        None
        if row["effective_from"] in {"", "SEE_CONSOLIDATED_PROVISIONS"}
        else date.fromisoformat(row["effective_from"])
    )
    end = date.fromisoformat(row["effective_to"]) if row["effective_to"] else None
    status = row["effective_status"]
    if public:
        if (
            not law
            or any(row[k] != v for k, v in law.items())
            or group != "G-ALL"
            or path.suffix not in (".pdf", ".docx")
            or version != "original"
            or status != "LEGAL_REVIEW_REQUIRED"
            or not all(http_url(row[k], reference=True) for k in ("source_url", "pdf_url"))
        ):
            raise ManifestError("law_metadata")
    elif (
        row["source_type"] != "SYNTHETIC_INTERNAL"
        or law
        or row["source_url"]
        or row["pdf_url"]
        or row["has_tables"] != "YES"
        or (start is None) != (group == "G-LOCK")
        or (start and issued > start)
        or (end and (not start or end < start))
        or (version, status)
        != (
            ("0.1", "LOCKED_DRAFT")
            if group == "G-LOCK"
            else ("1.0", "EXPIRED")
            if end
            else ("2.0" if doc in {"TL-002", "TL-003"} else "1.0", "CURRENT")
        )
    ):
        raise ManifestError("internal_metadata")
    check_source(root, path, row["sha256"], int(row["bytes"]))
    return ValidatedDocument(
        doc,
        dept,
        row["source_type"],
        row["title"],
        group,
        row["sha256"],
        path,
        row["source_url"] or None,
        start,
        allowed,
        version,
        end,
        status,
    )


def _validate(root: Path) -> ValidatedCorpus:
    if any(_is_link(p) for p in (*reversed(root.parents), root)):
        raise ManifestError("unsafe_path")
    # Parse only the pinned workbook, with no external links or formula execution.
    book = "Danh_muc_tai_lieu.xlsx"
    workbook = checksum(safe_path(root, PurePosixPath(MANAGEMENT, book)))
    pins = GAZETTE_PINS if workbook == GAZETTE_PINS[book] else PINS
    if workbook == WORD_PINS[book]:
        pins = WORD_PINS
    if workbook != pins[book]:
        raise ManifestError("workbook_integrity")
    inputs = {name: safe_path(root, PurePosixPath(MANAGEMENT, name)) for name in pins}
    if any(checksum(inputs[k]) != v for k, v in pins.items()):
        raise ManifestError("release_integrity")
    rows = _indexed_csv(inputs[MANIFEST], "record_id", {"record_id", "doc_id"})
    matrix = _indexed_csv(
        inputs["document_persona_matrix.csv"],
        "record_id",
        {"record_id", "doc_id", "version", "group", *PERSONAS},
        exact=True,
    )
    people = _indexed_csv(inputs["personas.csv"], "persona_id", {"persona_id"})
    laws = _indexed_csv(
        inputs["legal_sources.csv"], "record_id", {"record_id", "sha256", "source_url", "pdf_url"}
    )
    multi = _indexed_csv(
        inputs["multi_source_design.csv"], "group_id", {"group_id", "persona_id", "sources"}
    )
    draft = json.loads(inputs["acl_policy_draft.json"].read_text(encoding="utf-8-sig"))
    expected_people = {
        p: dict(
            code=r["persona_code"],
            department=r["department"],
            level=r["level"],
            groups=r["groups"].split(";"),
        )
        for p, r in POLICY_ROWS.items()
    }
    if (
        people != POLICY_ROWS
        or draft["personas"] != expected_people
        or draft["activation_default"] != "deny"
    ):
        raise ManifestError("personas")
    if (
        len(rows) != 48
        or rows.keys() != matrix.keys()
        or rows.keys() != draft["documents"].keys()
        or laws.keys() != {k for k, r in rows.items() if r["source_type"] == "PUBLIC_LAW"}
        or len(laws) != 15
    ):
        raise ManifestError("document_ids")
    fields = (
        "doc_id",
        "group",
        "version",
        "effective_from",
        "effective_to",
        "effective_status",
        "sha256",
        "activation",
    )
    if any(draft["documents"][k] != {f: r[f] for f in fields} for k, r in rows.items()):
        raise ManifestError("draft_conflict")
    records = {k: _record(r, matrix[k], laws.get(k), root) for k, r in rows.items()}
    if pins is not PINS:
        original = _indexed_csv(inputs["original_catalog.csv"], "record_id", {"sha256"})
        for k, d in records.items():
            prior_sha = original[k]["sha256"]
            if prior_sha != d.sha256:
                if d.kind != "PUBLIC_LAW":
                    raise ManifestError("unexpected_source_revision")
                records[k] = replace(d, archived_sha256=prior_sha)
        if pins is WORD_PINS:
            from minhan.law_word import check_pages

            provenance = json.loads(inputs["law_pages.json"].read_bytes())
            if set(provenance) != {records[k].doc_id for k in laws}:
                raise ManifestError("law_index")
            for key in laws:
                doc = records[key]
                if doc.registry_source.as_posix() != original[key]["relative_path"]:
                    raise ManifestError("law_path")
                check_pages(root, doc, provenance[doc.doc_id])
    docs = tuple(records.values())
    for logical_id in ("TL-002", "TL-003"):
        old, new = records[logical_id + "@1.0"], records[logical_id + "@2.0"]
        if (
            not old.effective_to
            or not new.effective_from
            or old.effective_to >= new.effective_from
            or old.bucket != new.bucket
            or old.title != new.title
            or old.department != new.department
        ):
            raise ManifestError("version_conflict")
    for spec in multi.values():
        sources = set(spec["sources"].split(" + "))
        if len(sources) < 2 or any(
            spec["persona_id"] not in records[k].allowed or records[k].status != "CURRENT"
            for k in sources
        ):
            raise ManifestError("multi_source")
    if (
        len(multi) < 3
        or len({d.doc_id for d in docs}) != 46
        or len({d.sha256 for d in docs}) != 48
        or len({str(d.source).casefold() for d in docs}) != 48
        or {d.source for d in docs} != _actual_files(root, PurePosixPath(CORPUS))
        or Counter(d.registry_source.suffix for d in docs) != {".docx": 20, ".pdf": 28}
        or Counter(d.bucket for d in docs) != BUCKET_COUNTS
    ):
        raise ManifestError("corpus_distribution")
    check_excel(inputs["Danh_muc_tai_lieu.xlsx"], (rows, matrix, people, multi))
    return ValidatedCorpus(docs, manifest_hash(pins))


def validate(root: Path) -> ValidatedCorpus:
    try:
        return _validate(root.absolute())
    except ManifestError:
        raise
    except FileNotFoundError:
        raise ManifestError("missing_input") from None
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        BadZipFile,
        csv.Error,
        RecursionError,
    ):
        raise ManifestError("invalid_dataset_input") from None


def check_excel(path: Path, tables: tuple[dict[str, Row], ...]) -> None:
    # The exact v2 workbook uses inline strings, four sheets and five header rows.
    import xml.etree.ElementTree as ET

    columns = "record_id doc_id title group department source_type version issued_date effective_from effective_to effective_status format has_tables author review_status activation source_url pdf_url document_number relative_path sha256 pages bytes legacy_id parser_hint version_note allowed_personas".split()
    with ZipFile(path) as book:
        for i, table in enumerate(tables, 1):
            sheet = ET.fromstring(book.read(f"xl/worksheets/sheet{i}.xml"))  # noqa: S314
            actual = [
                ["".join(c.itertext()) for c in row] for row in sheet.findall(".//{*}row")[5:]
            ]
            expected = [
                [row[k] for k in columns] if i == 1 else list(row.values())
                for row in table.values()
            ]
            if actual != expected:
                raise ManifestError("workbook_conflict")
