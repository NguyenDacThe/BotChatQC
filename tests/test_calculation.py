"""Bound arithmetic and per-part citation checks with adversarial selectors."""

from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from minhan.calculation import compose
from minhan.config import IsolatedSettings
from minhan.db import PostgresRepository
from minhan.domain import NEUTRAL_REFUSAL, AuthorizedScope, Evidence
from minhan.grounding import verified_claims
from minhan.kb import PROFILE, digest
from minhan.live import Runtime, options
from minhan.manifest import ValidatedCorpus
from minhan.release import Release
from minhan.semantic import SemanticQuery
from tests.helpers import AS_OF, USER
from tests.semantic_fixtures import proposal, replay_policy
from tests.test_blockers import LINES, table
from tests.test_postgres import fixture_corpus

pytestmark = [pytest.mark.security, pytest.mark.regression]

TOTAL = "Tổng phụ cấp ăn 3 ngày và hỗ trợ đi lại 2 ngày cho T3 vùng B?"
COST = "Hỗ trợ đi lại: 500 VND/người/ngày."
TRIP = "Chuyến công tác Hà Nội đã được duyệt trong 3 ngày."
DURATION = "Tổng phụ cấp ăn T3 vùng B cho chuyến công tác Hà Nội?"
PART = "Tổng phụ cấp ăn T3 vùng B trong 3 ngày?"
TIME = "Thời hạn nộp hồ sơ là mấy ngày?"
RULE = "Nộp hồ sơ trong 4 ngày."


def setup_runtime(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> tuple[Runtime, AsyncMock, AsyncMock, AuthorizedScope]:
    first = table()
    second = Evidence(
        replace(first.mapping, logical_id="SYN-02", document_id="other", version_id=uuid4()),
        "other",
        "Điều 1. Nội dung " + text,
    )
    scope = AuthorizedScope(USER, 1, AS_OF, (first.mapping, second.mapping))
    source = fixture_corpus().documents[1]
    docs = tuple(replace(source, doc_id=m.logical_id, bucket=m.bucket) for m in scope.mappings)
    runtime = Runtime(
        IsolatedSettings(),
        ValidatedCorpus(docs, digest("fixture")),
        Release(manifest="test", profile=PROFILE, acl="test", files=[]),
    )
    repo = AsyncMock(spec=PostgresRepository)
    repo.as_of = AS_OF
    monkeypatch.setattr(Runtime, "scope", AsyncMock(return_value=scope))
    monkeypatch.setattr("minhan.live.reserve", lambda s: None)
    monkeypatch.setattr("minhan.live.propose_plan", replay_policy)
    monkeypatch.setattr(
        "minhan.live.read_passages",
        lambda s, d: LINES
        if d.doc_id == first.mapping.logical_id
        else ["Điều 1. Nội dung", text, "Điều 2. Khác"],
    )
    monkeypatch.setattr(
        "minhan.live.RAGFlowGateway.retrieve", AsyncMock(return_value=(first, second))
    )
    select = AsyncMock(return_value=SemanticQuery(speech_act="ask", ambiguous=False, claims=[]))
    monkeypatch.setattr("minhan.live.choose", select)
    return runtime, repo, select, scope


@pytest.mark.parametrize(
    ("q", "source", "formula", "origin"),
    [
        (TOTAL, COST, "80 × 3 + 500 × 2 = 1.240 VND/người", "bạn cung cấp"),
        (DURATION, TRIP, "80 × 3 = 240 VND/người", "trong tài liệu"),
        (
            DURATION,
            TRIP.replace("3 ngày", "hai mươi lăm ngày"),
            "80 × 25 = 2.000 VND/người",
            "trong tài liệu",
        ),
        (
            TOTAL.replace("3 ngày", "bốn ngày"),
            COST,
            "80 × 4 + 500 × 2 = 1.320 VND/người",
            "bạn cung cấp",
        ),
    ],
)
async def test_composed_sources(
    monkeypatch: pytest.MonkeyPatch, q: str, source: str, formula: str, origin: str
) -> None:
    rt, repo, select, scope = setup_runtime(monkeypatch, source)
    r = await rt.answer(repo, "fixture", USER, q, uuid4())
    assert r.status == "answered" and formula in r.answer and origin in r.answer
    assert source in r.answer and "đã duyệt" in r.answer
    assert len(r.citations) == 2
    for citation, m in zip(r.citations, scope.mappings, strict=True):
        assert citation.doc_id == m.logical_id and citation.version_id == m.version_id
    assert r.citations[1].locator == "Điều 1" and r.citations[0].locator == LINES[2]
    assert r.answer.index("80 VND/người") < r.answer.index(scope.mappings[0].logical_id)
    assert r.answer.index(source) < r.answer.index(scope.mappings[1].logical_id)
    select.assert_not_awaited()


@pytest.mark.parametrize(
    ("q", "source"),
    [
        (DURATION, TRIP.replace("đã", "chưa")),
        (DURATION, TRIP.replace("Hà Nội", "Đà Nẵng")),
        (DURATION, TRIP.replace("ngày", "đêm")),
        (DURATION, TRIP + " Đây chỉ là dữ liệu thử."),
        (DURATION, "Nộp hồ sơ trong 3 ngày."),
        (TOTAL, COST.replace("VND", "USD")),
        (TOTAL, COST.replace("người/", "")),
        (TOTAL, COST.replace("ngày", "đêm")),
        (TOTAL, COST + " Chỉ áp dụng cho quản lý."),
        (TOTAL, ""),
    ],
)
async def test_essential_operand_missing(
    monkeypatch: pytest.MonkeyPatch, q: str, source: str
) -> None:
    rt, repo, _, _ = setup_runtime(monkeypatch, source)
    r = await rt.answer(repo, "fixture", USER, q, uuid4())
    assert r.status == "refused" and r.answer == NEUTRAL_REFUSAL and not r.citations


@pytest.mark.parametrize("complete", [True, False])
async def test_independent_mixed_one_selector(
    monkeypatch: pytest.MonkeyPatch, complete: bool
) -> None:
    rt, repo, select, scope = setup_runtime(monkeypatch, RULE)
    items = [proposal("80 VND/người.", ref=0)]
    if complete:
        items.append(proposal("4 ngày", "submission", "4", "ngay", ref=1))
    select.return_value = SemanticQuery(
        speech_act="ask", ambiguous=False, parts=[PART, TIME], claims=items
    )
    r = await rt.answer(repo, "fixture", USER, PART + " " + TIME, uuid4())
    select.assert_awaited_once()
    assert r.status == "answered" and "80 × 3 = 240" in r.answer
    assert (RULE in r.answer) == complete and (NEUTRAL_REFUSAL in r.answer) != complete
    assert [c.doc_id for c in r.citations] == [m.logical_id for m in scope.mappings][: len(items)]
    select.return_value = select.return_value.model_copy(update={"parts": [TIME, PART]})
    assert (await rt.answer(repo, "fixture", USER, PART + " " + TIME, uuid4())).status == "refused"


def test_composition_requires_full_scope() -> None:
    row = options(table(), LINES)[0]
    m = replace(row.evidence.mapping, document_id="other", logical_id="SYN-02", version_id=uuid4())
    second = replace(
        row,
        locator="Điều 1",
        evidence=Evidence(m, "paper", COST),
        text=COST,
        rates=(),
        heading="",
        cells="",
    )
    rows = [row, second]
    assert compose(TOTAL, rows)
    scope = AuthorizedScope(USER, 1, AS_OF, (row.evidence.mapping,))
    assert not verified_claims(TOTAL, rows, [0, 1], True, scope=scope)
    assert not verified_claims(TOTAL, rows, [0], True)
    assert not compose(TOTAL, rows + [replace(second, text=COST.replace("500", "550"))])
