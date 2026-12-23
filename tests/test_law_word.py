import hashlib
import io
import json
from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

import pytest

from minhan.config import Settings
from minhan.law_word import NS, read_pages, review_pages
from minhan.manifest import MANAGEMENT, WORD_PINS, ManifestError
from scripts.stage_law import validate_pages, validate_review
from tests.helpers import AS_OF
from tests.test_law_dev import extract, law

clause = "Điều 3. Thi hành 1. Từ ngày 01 tháng 7 năm 2026. 2. Trừ hồ sơ cũ."
table = "120 triệu đồng"
start = '<w:bookmarkStart w:id="1" w:name="PDF_1"/>'
end = '<w:bookmarkEnd w:id="1"/>'
body = (
    start
    + f"<w:tbl><w:tr><w:tc><w:p><w:r><w:t>{table}</w:t></w:r></w:p></w:tc></w:tr></w:tbl><w:p><w:r><w:t>{clause}</w:t></w:r></w:p>"
    + end
)


def blob(xml: str) -> bytes:
    out = io.BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{NS[1:-1]}"><w:body>{xml}</w:body></w:document>',
        )
    return out.getvalue()


@pytest.mark.parametrize(
    "xml",
    [
        body + body,
        body.replace(start, ""),
        body.replace(end, ""),
        body.replace("PDF_1", "PDF_2"),
        body + "<w:p/>",
    ],
)
def test_reject_unmapped_text(xml: str) -> None:
    with pytest.raises(ManifestError):
        read_pages(blob(xml))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    "fault",
    [
        "valid",
        "image",
        "table",
        "suffix",
        "source",
        "pdf",
        "index",
        "text",
        "archive",
        "title",
        "amount",
    ],
)
def test_serve_only_verified_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    data = blob(body)
    doc = replace(
        law, source=law.source.with_suffix(".docx"), sha256=sha(data), archived_sha256=law.sha256
    )
    path = tmp_path / doc.source
    path.parent.mkdir(parents=True)
    path.write_bytes(data if fault != "source" else data + b"x")
    text = table + " " + clause
    assert read_pages(data) == [text]
    page = dict(
        page=1,
        layout="image" if fault == "image" else "table_review",
        part="0.pdf",
        verified_suffix={"table": "", "suffix": "not a suffix"}.get(fault, clause),
        pdf_sha="wrong" if fault == "pdf" else law.sha256,
        text_sha=sha((text + "x" if fault == "text" else text).encode()),
    )
    index = json.dumps(
        {
            doc.doc_id: dict(
                original="bad" if fault == "archive" else law.sha256,
                docx=doc.sha256,
                number="123",
                pages=[page],
                inputs=[dict(file="0.pdf", sha=law.sha256)],
            )
        }
    ).encode()
    dest = tmp_path / MANAGEMENT / "law_pages.json"
    dest.parent.mkdir()
    dest.write_bytes(index)
    monkeypatch.setitem(WORD_PINS, dest.name, sha(index) if fault != "index" else sha(data))
    review = extract().law
    assert review
    excerpt = f"{doc.title} (123) — " + clause
    if fault == "title":
        excerpt = excerpt.replace("(123)", "(124)")
    if fault == "amount":
        excerpt = excerpt.replace("2026", "2025")
    proof = tmp_path / "proof"
    proof.mkdir()
    pin = sha(b"evidence")
    (proof / pin).write_bytes(b"evidence")
    r = review.model_copy(
        update=dict(
            original=doc.sha256,
            page=1,
            last_page=None,
            article="Điều 3, khoản 1 và 2",
            excerpt=excerpt,
            derivative=sha(excerpt.encode()),
            page_review=pin,
            amendment_review=pin,
            transition_review=pin,
        )
    )
    decision = json.dumps(dict(decision="approved", scope=r.review_scope)).encode()
    (proof / sha(decision)).write_bytes(decision)
    r = r.model_copy(update={"approval": sha(decision)})
    settings = Settings(dataset_root=tmp_path, policy_as_of=AS_OF)
    if fault != "valid":
        with pytest.raises(ValueError):
            validate_review(proof, doc, r, settings)
        return
    assert review_pages(tmp_path, doc, 1, 1) == ("123", [clause])
    validate_review(proof, doc, r, settings)
    for same_text in (True, False):
        prior = blob(
            body.replace("<w:tbl>", "<w:tbl> ") if same_text else body.replace("120", "130")
        )
        (proof / sha(prior)).write_bytes(prior)
        updated = r.model_copy(update={"embedding_origin": sha(prior)})
        original = r.model_copy(update={"original": sha(prior)})
        assert updated.content_key == original.content_key and updated.key != original.key
        assert not original.covers(doc, AS_OF)
        decision = json.dumps(dict(decision="approved", scope=updated.review_scope)).encode()
        (proof / sha(decision)).write_bytes(decision)
        updated = updated.model_copy(update={"approval": sha(decision)})
        if same_text:
            validate_review(proof, doc, updated, settings)
        else:
            with pytest.raises(ValueError, match="embedding_origin_mismatch"):
                validate_review(proof, doc, updated, settings)
    assert r.locator == "Điều 3, khoản 1 và 2, trang PDF 1"
    assert r.conflicts(review) and review.conflicts(r)
    other = extract(other=True).law
    assert other and r.conflicts(other)
    for part in (clause.split(" 2.")[0], clause + " 3. Thêm."):
        with pytest.raises(ValueError, match="paragraph_mismatch"):
            validate_pages(r.model_copy(update={"excerpt": part}), [part])
