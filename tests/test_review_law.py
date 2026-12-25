"""Regressions from the review of PR #1. All inputs are synthetic."""

import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from minhan.config import IsolatedSettings
from minhan.db import PostgresRepository
from minhan.domain import NEUTRAL_REFUSAL, AuthorizedScope, Evidence
from minhan.kb import digest
from minhan.live import Passage, Runtime
from minhan.release import Provision
from minhan.semantic import SemanticQuery
from scripts.audit_law import check_part, verified_bytes
from scripts.stage_law import validate_pages
from tests.helpers import AS_OF
from tests.semantic_fixtures import proposal, replay_policy, selection
from tests.test_gazette import file_for_internal
from tests.test_law_dev import corpus, extract, internal, mapping, principal, receipt

pytestmark = [pytest.mark.security, pytest.mark.regression]
heading = "Điều 3. Hiệu lực thi hành"
first = "1. Quy định có hiệu lực từ ngày A"
exception = ", trừ trường hợp tại khoản 2."
second = "2. Trường hợp khác áp dụng từ ngày B."


def provision(text: str, locator: str = "Điều 3, khoản 1") -> Provision:
    r = extract().law
    assert r
    return r.model_copy(
        update=dict(
            article=locator,
            excerpt=text,
            last_page=None,
            derivative=hashlib.sha256(text.encode()).hexdigest(),
        )
    )


def test_p1_reject_truncated_exception() -> None:
    with pytest.raises(ValueError):
        validate_pages(provision(first), [heading + " " + first + exception])


def test_p1_reject_missing_article_heading() -> None:
    with pytest.raises(ValueError):
        validate_pages(provision(first + ".", "Điều 999, khoản 1"), [first + "."])


@pytest.mark.parametrize(
    "tail",
    [
        " Nếu đủ điều kiện.",
        " a) Trừ đối tượng khác.",
        " Xem thêm Điều 15.",
        " Không áp dụng cho A.",
    ],
)
def test_clause_boundary(tail: str) -> None:
    with pytest.raises(ValueError):
        validate_pages(provision(first + "."), [heading + " " + first + "." + tail + " " + second])


def test_mapped_continuation_and_following_page() -> None:
    r = provision(second, "Điều 3, khoản 2")
    prior = heading + "\n" + first + "."
    validate_pages(r, [second], previous=prior)
    with pytest.raises(ValueError):
        validate_pages(r, [second], previous=prior.replace("Điều 3", "Điều 4"))
    with pytest.raises(ValueError):
        validate_pages(r, [second], previous=prior, following="Không áp dụng cho A.")
    with pytest.raises(ValueError):
        validate_pages(r, [second], previous="Theo Điều 3. Quy định khác.")


def test_point_cannot_omit_conditions_or_include_next_point() -> None:
    prefix = heading + "\n1. Phạm vi:\n"
    item = "a) Có hiệu lực từ ngày A."
    rest = " Trừ trường hợp khác."
    other = " b) Có hiệu lực từ ngày B."
    page = prefix + item + rest + other
    locator = "Điều 3, khoản 1, điểm a"
    validate_pages(provision(item + rest, locator), [page])
    for bad in (item, item + rest + other):
        with pytest.raises(ValueError):
            validate_pages(provision(bad, locator), [page])


def test_no_disguised_heading_or_extra_paragraph() -> None:
    for text in ("Theo Điều 3. Quy định. " + first + ".", "Điều 3. " + first + "."):
        with pytest.raises(ValueError):
            validate_pages(provision(first + "."), [text])
    with pytest.raises(ValueError):
        validate_pages(provision(first + ". " + second), [heading + " " + first + ". " + second])


def test_full_article_and_in_article_exception() -> None:
    page = heading + " " + first + exception + " " + second
    validate_pages(provision(page, "Điều 3"), [page])
    with pytest.raises(ValueError):
        validate_pages(provision(heading + " " + first + exception, "Điều 3"), [page])
    with pytest.raises(ValueError):
        validate_pages(provision(first + exception), [page])


def test_offline_audit_requires_actual_file(tmp_path: Path) -> None:
    name = "0.pdf"
    data = b"synthetic source"
    sha = hashlib.sha256(data).hexdigest()
    with pytest.raises(FileNotFoundError):
        verified_bytes(tmp_path, name, sha)
    (tmp_path / name).write_bytes(data)
    assert verified_bytes(tmp_path, name, sha) == data
    (tmp_path / name).write_bytes(data + b"!")
    with pytest.raises(ValueError, match="archive_integrity"):
        verified_bytes(tmp_path, name, sha)


@pytest.mark.parametrize("field", ["page", "part", "pdf_page", "pdf_sha", "text_sha"])
def test_offline_audit_rejects_wrong_part_page_or_text(field: str) -> None:
    part = {"file": "1.pdf", "sha": digest(1)}
    row = dict(
        page=2,
        part=part["file"],
        pdf_page=1,
        pdf_sha=part["sha"],
        text_sha=hashlib.sha256(first.encode()).hexdigest(),
    )
    pdf = [SimpleNamespace(get_text=lambda: first)]
    check_part([{}, row], 1, part, pdf)
    with pytest.raises(ValueError):
        check_part([{}, {**row, field: "wrong"}], 1, part, pdf)


title = "Luật Việc làm (74/2025/QH15)"
date_text = (
    title + " — " + heading + " 1. Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2026."
)


@pytest.mark.parametrize(
    ("question", "allow"),
    [
        ("Luật Việc làm bắt đầu có hiệu lực từ ngày nào?", True),
        ("Điều 3 Luật Việc làm số 74/2025/QH15 ghi ngày có hiệu lực là ngày nào?", True),
        ("Luật Việc làm hiện nay còn hiệu lực không?", False),
        ("Luật Việc làm có hiệu lực từ ngày nào và còn áp dụng không?", False),
        ("Luật Việc làm có hiệu lực từ ngày nào, tôi có được hưởng trợ cấp không?", False),
        ("Theo Luật Việc làm tôi được hưởng quyền lợi gì?", False),
        ("Thuế suất thuế thu nhập cá nhân là bao nhiêu?", False),
        ("Luật Việc làm có hiệu lực từ khi nào và mức thuế là bao nhiêu?", False),
        ("Luật An ninh mạng có hiệu lực từ ngày nào?", False),
        ("Điều 999 Luật Việc làm có hiệu lực từ ngày nào?", False),
        ("Luật Việc làm số 75/2025/QH15 có hiệu lực từ ngày nào?", False),
    ],
)
async def test_selector_cannot_extend_date_scope(
    monkeypatch: pytest.MonkeyPatch, question: str, allow: bool
) -> None:
    await check_answer(monkeypatch, question, allow, mixed=False)


@pytest.mark.parametrize(
    ("act", "policy", "allow"),
    [
        ("Luật Việc làm có hiệu lực từ ngày nào", "nộp phiếu ở đâu", True),
        ("Luật Việc làm có hiệu lực từ ngày nào", "nộp phiếu nghỉ phép ở đâu", False),
        ("Luật An ninh mạng có hiệu lực từ ngày nào", "nộp phiếu ở đâu", False),
        ("Luật Việc làm hiện còn hiệu lực không", "nộp phiếu ở đâu", False),
    ],
)
async def test_mixed_selector_checks_both_subjects(
    monkeypatch: pytest.MonkeyPatch, act: str, policy: str, allow: bool
) -> None:
    await check_answer(monkeypatch, f"{act} và tại Minh An {policy}?", allow, mixed=True)


async def check_answer(
    monkeypatch: pytest.MonkeyPatch, question: str, allow: bool, *, mixed: bool
) -> None:
    r = provision(date_text)
    f = extract().model_copy(
        update=dict(law=r, name=r.name, chunks={"x": digest(date_text)}, spans=None)
    )
    files = [f]
    hits = [Evidence(mapping(f), "x", date_text)]
    if mixed:
        policy = file_for_internal().model_copy(update={"chunks": {"n": digest(internal)}})
        files.append(policy)
        hits.append(Evidence(mapping(policy), "n", internal))
        monkeypatch.setattr(
            "minhan.live.read_passages", lambda s, d: ["Điều 1. Phiếu", internal, "Điều 2. Khác"]
        )
    rt = Runtime(IsolatedSettings(policy_as_of=AS_OF), corpus, receipt(*files))
    scope = AuthorizedScope(principal, 1, AS_OF, tuple(map(mapping, files)))
    monkeypatch.setattr(Runtime, "scope", AsyncMock(return_value=scope))
    monkeypatch.setattr("minhan.live.reserve", lambda s: None)
    monkeypatch.setattr("minhan.live.propose_plan", replay_policy)
    monkeypatch.setattr(
        "minhan.live.RAGFlowGateway.retrieve",
        AsyncMock(return_value=tuple(hits)),
    )

    async def propose(_s: object, _q: str, choices: list[Passage]) -> SemanticQuery:
        return selection(
            *(
                proposal(internal, "location", ref=i)
                if c.text == internal
                else proposal(date_text, ref=i)
                for i, c in enumerate(choices)
            )
        )

    selector = AsyncMock(side_effect=propose)
    monkeypatch.setattr("minhan.live.choose", selector)
    repo = AsyncMock(spec=PostgresRepository)
    repo.as_of = AS_OF
    reply = await rt.answer(repo, "token", principal, question, uuid4())
    selector.assert_awaited_once()
    if allow:
        assert date_text in reply.answer and len(reply.citations) == len(hits)
    else:
        assert reply.answer == NEUTRAL_REFUSAL and not reply.citations and not reply.ranked_chunks
