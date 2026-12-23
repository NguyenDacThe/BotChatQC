"""Read-only legal release audit. Use the same isolated PyMuPDF as the Word conversion."""

import argparse
import csv
import hashlib
import importlib
import json
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from minhan.config import Settings
from minhan.kb import clean, legal_page
from minhan.manifest import MANAGEMENT, MANIFEST, WORD_PINS, safe_path, validate
from minhan.release import Release
from scripts.stage_law import validate_review


def verified_bytes(root: Path, name: str, sha: str, size: int | None = None) -> bytes:
    data = safe_path(root, PurePosixPath(name)).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha or (size is not None and len(data) != size):
        raise ValueError("archive_integrity")
    return data


def check_part(rows: list[dict[str, Any]], offset: int, part: dict[str, Any], pdf: Any) -> None:
    """The approved pages form a contiguous prefix across the ordered PDF parts."""
    for local in range(1, min(len(pdf), len(rows) - offset) + 1):
        n = offset + local
        row = rows[n - 1]
        if (row["page"], row["part"], row["pdf_page"], row["pdf_sha"]) != (
            n,
            part["file"],
            local,
            part["sha"],
        ):
            raise ValueError("pdf_page_mapping")
        raw = legal_page(pdf[local - 1].get_text())
        # Some landscape forms print the same folio three times above the header.
        raw = re.sub(
            r"^(\d+)\s+\1\s+\1\s+CÔNG BÁO/Số \d+ \+ \d+/Ngày \d{2}-\d{2}-\d{4}\s+", "", raw
        )
        if hashlib.sha256(clean(raw).encode()).hexdigest() != row["text_sha"]:
            raise ValueError("pdf_page_text")


def audit(settings: Settings, archive: Path, proofs: Path) -> dict[str, Any]:
    pin = settings.approved_kb_sha256
    if not pin:
        raise ValueError("missing_pin")
    corpus = validate(settings.dataset_root)
    release = Release.model_validate_json(Path("artifacts/local/kb", pin + ".json").read_bytes())
    release.check(corpus, pin, settings.policy_as_of)
    folder = settings.dataset_root / MANAGEMENT
    index = json.loads(verified_bytes(folder, "law_pages.json", WORD_PINS["law_pages.json"]))

    def catalog(name: str) -> dict[str, dict[str, str]]:
        with (folder / name).open(encoding="utf-8-sig", newline="") as stream:
            return {r["record_id"]: r for r in csv.DictReader(stream)}

    original = catalog("original_catalog.csv")
    current = catalog(MANIFEST)
    docs = {d.record_id: d for d in corpus.documents}
    if set(release.laws) != {d.record_id for d in docs.values() if d.kind == "PUBLIC_LAW"}:
        raise ValueError("missing_active_law")
    pdf = importlib.import_module("pymupdf")
    results = []
    for f in release.files:
        if not (r := f.law):
            continue
        d = docs[r.record]
        info = index[d.doc_id]
        old = original[r.record]
        row = current[r.record]
        pages = info["pages"]
        inputs = info["inputs"]
        if (
            not inputs
            or not d.archived_sha256
            or old["sha256"] != d.archived_sha256
            or old["relative_path"] != d.registry_source.as_posix()
            or row["document_number"] != info["number"]
            or row["source_url"] != old["source_url"]
            or row["pdf_url"] != (inputs[0]["url"] if len(inputs) == 1 else info["official"])
            or int(row["pages"]) != len(pages)
        ):
            raise ValueError("source_linkage")
        data = verified_bytes(
            archive, d.doc_id + "/original.pdf", d.archived_sha256, int(old["bytes"])
        )
        with pdf.open(stream=data, filetype="pdf") as source:
            if len(source) != int(old["pages"]):
                raise ValueError("original_pages")
        offset = 0
        parts = []
        for part in inputs:
            data = verified_bytes(archive, d.doc_id + "/" + part["file"], part["sha"], part["size"])
            with pdf.open(stream=data, filetype="pdf") as source:
                if offset >= len(pages) or not len(source):
                    raise ValueError("extra_part")
                check_part(pages, offset, part, source)
                offset += len(source)
                parts.append(dict(file=part["file"], sha256=part["sha"], pages=len(source)))
        # Only TL-105 has an explicitly approved shorter source scope.
        if (len(pages), offset) != ((45, 97) if d.doc_id == "TL-105" else (offset, offset)):
            raise ValueError("archive_extent")
        validate_review(proofs, d, r, settings)
        proof = json.loads(verified_bytes(proofs, r.page_review, r.page_review))
        cited = pages[r.page - 1 : r.last_page or r.page]
        if (
            proof["pdf"] != cited
            or proof["source"] != info["official"]
            or proof["docx"] != d.sha256
            or r.excerpt != f"{d.title} ({info['number']}) — " + proof["native_text"]
        ):
            raise ValueError("unlinked_evidence")
        results.append(
            dict(
                record=r.record,
                locator=r.locator,
                original_sha256=d.archived_sha256,
                docx_sha256=d.sha256,
                parts=parts,
                checked_pages=len(pages),
                source=info["official"],
                citations=[
                    {k: p[k] for k in ("part", "pdf_page", "page", "text_sha")} for p in cited
                ],
                review=r.key,
                page_review=r.page_review,
                derivative=r.derivative,
                chunk_pin=f.chunk_pin,
                status="PASS",
            )
        )
    return dict(
        status="PASS",
        kb=pin,
        manifest=release.manifest,
        acl=release.acl,
        as_of=str(settings.policy_as_of),
        excerpts=results,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--proofs", type=Path, default=Path(".bootstrap/context/legal-review"))
    args = parser.parse_args()
    try:
        report = audit(Settings(live_enabled=False), args.archive, args.proofs)
    except Exception as exc:
        print(json.dumps(dict(status="FAIL", error=type(exc).__name__)))
        return 1
    sys.stdout.buffer.write(json.dumps(report, ensure_ascii=False, indent=2).encode("utf8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
