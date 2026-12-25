"""SRS §4.1. The planner and selector are untrusted, including on partial answers."""

from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from minhan.calculation import compose
from minhan.chat import ChatReply
from minhan.domain import NEUTRAL_REFUSAL, AuthorizedScope, Evidence, ServiceError
from minhan.evidence import EvidencePack
from minhan.grounding import verified_claims
from minhan.live import Passage, Runtime, condition_question, options
from minhan.semantic import QueryPart, QueryPlan, SemanticQuery
from tests.helpers import AS_OF, USER
from tests.semantic_fixtures import policy_plan, proposal
from tests.test_blockers import LINES, table
from tests.test_calculation import DURATION, RULE, TIME, TRIP, setup_runtime

pytestmark = [pytest.mark.security, pytest.mark.regression]


async def test_planner_dimension_without_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    rt, repo, _, scope = setup_runtime(monkeypatch, "Đổi mật khẩu mỗi tháng.")
    q = "Định mức lưu trú là bao nhiêu?"
    plan = policy_plan(q)
    plan.parts[0] = plan.parts[0].model_copy(update={"missing": "region"})
    monkeypatch.setattr("minhan.live.propose_plan", AsyncMock(return_value=plan))
    unrelated = Evidence(scope.mappings[1], "other", "Điều 1. Nội dung Đổi mật khẩu mỗi tháng.")
    monkeypatch.setattr("minhan.live.RAGFlowGateway.retrieve", AsyncMock(return_value=(unrelated,)))
    reply = await rt.answer(repo, "test", USER, q, uuid4())
    assert reply.status == "refused" and reply.answer == NEUTRAL_REFUSAL
    assert not reply.citations and not reply.ranked_chunks


async def grouped(
    monkeypatch: pytest.MonkeyPatch,
    duration: str = TRIP,
    first: str = DURATION,
    *,
    reverse: bool = False,
    limit: int = 12000,
    fee: str = "",
    deadline: str = RULE,
    last: str = TIME,
    join: str = " ",
    noise: bool = False,
) -> ChatReply:
    rt, repo, selector, scope = setup_runtime(monkeypatch, duration)
    third = replace(scope.mappings[1], logical_id="SYN-03", document_id="third", version_id=uuid4())
    scope = replace(scope, mappings=(*scope.mappings, third))
    doc = replace(rt.corpus.documents[1], doc_id=third.logical_id)
    rt = replace(
        rt,
        corpus=replace(rt.corpus, documents=(*rt.corpus.documents, doc)),
        settings=rt.settings.model_copy(update={"max_context_chars": limit}),
    )
    monkeypatch.setattr(Runtime, "scope", AsyncMock(return_value=scope))
    lines = {scope.mappings[0].logical_id: LINES}
    hits = [replace(table(), mapping=scope.mappings[0])]
    if fee:
        hits.clear()
    bodies = (fee, duration, deadline) if fee else (duration, deadline)
    for m, body in zip(scope.mappings if fee else scope.mappings[1:], bodies, strict=True):
        if body:
            lines[m.logical_id] = ["Điều 1. Nội dung", body, "Điều 2. Khác"]
            hits.append(Evidence(m, m.document_id, "Điều 1. Nội dung " + body))
    if noise:
        body = "Đổi mật khẩu mỗi tháng."
        lines[third.logical_id] += [body, "Điều 3. Cuối"]
        hits.append(Evidence(third, "other-rule", "Điều 2. Khác " + body))
    monkeypatch.setattr("minhan.live.read_passages", lambda s, d: lines[d.doc_id])
    monkeypatch.setattr(
        "minhan.live.RAGFlowGateway.retrieve",
        AsyncMock(return_value=tuple(hits[::-1] if reverse else hits)),
    )

    monkeypatch.setattr("minhan.live.RAGFlowGateway.neighbors", AsyncMock(return_value=()))

    async def choose(_s: object, _q: str, choices: list[Passage]) -> SemanticQuery:
        claims = []
        for i, p in enumerate(choices):
            if p.rates:
                claims.append(proposal("210 / 180", ref=i))
            elif p.text == deadline:
                claims.append(proposal("4 ngày", "submission", "4", "ngay", ref=i))
            elif noise and "mật khẩu" in p.text:
                claims.append(proposal("mật khẩu", ref=i))
            elif not noise and p.text == TRIP:
                claims.append(proposal(TRIP, ref=i))
        return SemanticQuery(speech_act="ask", ambiguous=False, parts=[first, last], claims=claims)

    selector.side_effect = choose
    result = await rt.answer(repo, "test", USER, first + join + last, uuid4())
    assert selector.await_count <= 1
    return result


async def test_dependent_operands_beside_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = await grouped(monkeypatch)
    assert reply.status == "answered" and RULE in reply.answer
    assert "80 × 3 = 240 VND/người" in reply.answer and "trong tài liệu" in reply.answer
    assert (
        TRIP in reply.answer and "đã duyệt" in reply.answer and NEUTRAL_REFUSAL not in reply.answer
    )
    assert len(reply.citations) == 3 and all(c._origin for c in reply.citations)


@pytest.mark.parametrize(
    "slot", ["region", "grade", "seniority", "quantity", "condition", "reference"]
)
@pytest.mark.parametrize(
    "question",
    [
        "Thời hạn nộp hồ sơ lưu trú là bao lâu?",
        "Ai duyệt phụ cấp ăn?",
        "Quy định mật khẩu thế nào?",
    ],
)
def test_unrelated_slot_or_wrong_attribute(slot: str, question: str) -> None:
    part = replace(QueryPart.parse(question), missing=slot)
    assert not condition_question(part, options(table(), LINES))
    assert not condition_question(part, [])


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("Phu cap an T3 moi ngay?", "vùng"),
        ("Trần lưu trú vùng B mỗi đêm?", "cấp bậc"),
        ("Tổng phụ cấp ăn T3 vùng B?", "số ngày"),
        ("Định mức lưu trú là bao nhiêu?", "cấp bậc"),
        ("Phụ cấp ăn T3 vùng B mỗi ngày?", ""),
        ("Phụ cấp ăn T8 mỗi ngày?", ""),
        ("Phụ cấp ăn vùng Z mỗi ngày?", ""),
    ],
)
def test_dimensions_come_from_rows(q: str, expected: str) -> None:
    part = replace(QueryPart.parse(q), missing="seniority")
    prompt = condition_question(part, options(table(), LINES)) or ""
    assert (
        (expected in prompt and prompt.count("?") == 1 and "năm" not in prompt)
        if expected
        else not prompt
    )


def test_equal_cells_and_truncated_condition() -> None:
    part = replace(QueryPart.parse("Phụ cấp ăn T3 mỗi ngày?"), missing="region")
    row = options(table(), LINES)[0]
    equal = tuple(replace(r, amount="80") for r in row.rates)
    assert not condition_question(part, [replace(row, rates=equal)])
    year = replace(QueryPart.parse("Nghỉ phép năm bao nhiêu ngày?"), missing="seniority")
    leave = Passage(
        table(), "Bảng", "Nghỉ phép năm. Thâm niên Số ngày/năm Điều kiện — Dưới 5 năm 12"
    )
    assert not condition_question(year, [leave])
    complete = replace(leave, text=leave.text + " Làm đủ năm")
    assert condition_question(year, [complete])
    for amount in ("3", "ba"):
        asked = QueryPart.parse(f"Làm {amount} năm, nghỉ phép năm bao nhiêu ngày?")
        assert not condition_question(asked, [complete])


async def test_unauthorized_dimension_aborts_before_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt, repo, selector, scope = setup_runtime(monkeypatch, RULE)
    monkeypatch.setattr(
        Runtime, "scope", AsyncMock(return_value=replace(scope, mappings=scope.mappings[1:]))
    )
    with pytest.raises(ServiceError, match="stale_scope"):
        await rt.answer(repo, "test", USER, "Phụ cấp ăn T3 mỗi ngày?", uuid4())
    selector.assert_not_awaited()


@pytest.mark.parametrize(
    "duration",
    [
        "",
        TRIP.replace("Hà Nội", "Huế"),
        TRIP.replace("đã", "chưa"),
        TRIP.replace("ngày", "đêm"),
        "Nộp hồ sơ trong 3 đêm.",
    ],
)
async def test_missing_operand_only_loses_its_group(
    monkeypatch: pytest.MonkeyPatch, duration: str
) -> None:
    reply = await grouped(monkeypatch, duration)
    assert (
        reply.status == "answered"
        and RULE in reply.answer
        and reply.answer.count(NEUTRAL_REFUSAL) == 1
    )
    assert "×" not in reply.answer and [c.doc_id for c in reply.citations] == ["SYN-03"]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("noise", [False, True])
async def test_group_order_and_unrelated_selector(
    monkeypatch: pytest.MonkeyPatch, reverse: bool, noise: bool
) -> None:
    reply = await grouped(monkeypatch, reverse=reverse, noise=noise)
    assert "80 × 3 = 240" in reply.answer and RULE in reply.answer
    assert len(reply.citations) == 3 and "mật khẩu" not in reply.answer


async def test_evicted_group_preserves_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = await grouped(monkeypatch, limit=100)
    assert reply.status == "answered" and RULE in reply.answer and NEUTRAL_REFUSAL in reply.answer
    assert "×" not in reply.answer and len(reply.citations) == 1


async def test_prose_rate_and_approved_duration(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = await grouped(
        monkeypatch,
        first="Tính tổng phụ cấp ăn cho chuyến công tác Hà Nội đã được duyệt",
        last="cho biết thời hạn nộp hồ sơ thanh toán.",
        join=" và ",
        fee="Phụ cấp ăn: 500 VND/người/ngày.",
        deadline="Nộp hồ sơ thanh toán trong 4 ngày.",
    )
    assert reply.status == "answered" and len(reply.citations) == 3
    assert "500 × 3 = 1.500 VND/người" in reply.answer and "thanh toán trong 4 ngày" in reply.answer
    assert reply.answer.index("1.500") < reply.answer.index("thanh toán")


async def test_calculation_survives_absent_sibling(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = await grouped(monkeypatch, deadline="")
    assert reply.status == "answered" and len(reply.citations) == 2
    assert "80 × 3 = 240" in reply.answer and NEUTRAL_REFUSAL in reply.answer


def test_three_sources_sum_products_and_scope() -> None:
    question = "Tổng phụ cấp ăn 3 ngày và hỗ trợ đi lại 2 ngày và trợ cấp xe 1 ngày cho T3 vùng B?"
    row = options(table(), LINES)[0]
    rows = [row]
    for idx, body in enumerate(
        ["Hỗ trợ đi lại: 500 VND/người/ngày.", "Trợ cấp xe: 300 VND/người/ngày."]
    ):
        m = replace(
            row.evidence.mapping,
            version_id=uuid4(),
            logical_id=f"SYN-{idx + 2}",
            document_id=str(idx),
        )
        rows.append(Passage(Evidence(m, str(idx), body), "Điều 1", body))
    scope = AuthorizedScope(USER, 1, AS_OF, tuple(p.evidence.mapping for p in rows))
    calc = compose(question, rows)
    assert calc and "80 × 3 + 500 × 2 + 300 × 1 = 1.540 VND/người" in calc.formula
    assert "bạn cung cấp" in calc.formula
    pack = EvidencePack.bind(QueryPlan.parse(question), scope, rows, calc, False)
    assert len(pack.required) == 3 and pack.covered(rows[::-1])
    assert not pack.covered(rows[:2] + [rows[0]])
    proof = verified_claims(question, rows, [2, 0, 1], True, scope=scope)
    assert len(pack.bind_claims(rows, proof, {})) == 3
    assert not verified_claims(question, rows, [0, 1], True, scope=scope)
    stale = replace(
        scope, mappings=(*scope.mappings[:-1], replace(scope.mappings[-1], version_id=uuid4()))
    )
    assert not verified_claims(question, rows, [0, 1, 2], True, scope=stale)


async def test_shared_passage_and_missing_planner_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    rt, repo, selector, _ = setup_runtime(monkeypatch, RULE)
    other = "Thời hạn nộp hồ sơ là bao lâu?"
    question = TIME + " " + other
    plan = policy_plan(question)
    plan.parts[1] = plan.parts[1].model_copy(update={"missing": "region"})
    monkeypatch.setattr("minhan.live.propose_plan", AsyncMock(return_value=plan))
    selector.return_value = SemanticQuery(
        speech_act="ask",
        ambiguous=False,
        parts=[TIME, other],
        claims=[proposal("4 ngày", "submission", "4", "ngay")],
    )
    reply = await rt.answer(repo, "test", USER, question, uuid4())
    assert reply.status == "answered" and reply.answer.count(RULE) == 1
    assert NEUTRAL_REFUSAL not in reply.answer and len(reply.citations) == 1


async def test_bad_planner_slot_preserves_supported_sibling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt, repo, selector, _ = setup_runtime(monkeypatch, RULE)
    other = "Hồ sơ xin nghỉ phép gồm gì?"
    question = TIME + " " + other
    plan = policy_plan(question)
    plan.parts[1] = plan.parts[1].model_copy(update={"missing": "grade"})
    monkeypatch.setattr("minhan.live.propose_plan", AsyncMock(return_value=plan))
    selector.return_value = SemanticQuery(
        speech_act="ask",
        ambiguous=False,
        parts=[TIME, other],
        claims=[proposal("4 ngày", "submission", "4", "ngay")],
    )
    reply = await rt.answer(repo, "test", USER, question, uuid4())
    assert reply.status == "answered" and RULE in reply.answer and NEUTRAL_REFUSAL in reply.answer
    assert "cấp bậc" not in reply.answer and len(reply.citations) == 1


async def test_sibling_lookup_shares_underlying_row(monkeypatch: pytest.MonkeyPatch) -> None:
    rt, repo, selector, _ = setup_runtime(monkeypatch, TRIP)
    lookup = "Trần lưu trú T3 vùng B mỗi đêm?"

    async def select(_s: object, _q: str, choices: list[Passage]) -> SemanticQuery:
        (ref,) = [i for i, p in enumerate(choices) if p.text.startswith("Lưu trú vùng B")]
        return SemanticQuery(
            speech_act="ask",
            ambiguous=False,
            parts=[DURATION, lookup],
            claims=[proposal("180 VND/người.", ref=ref)],
        )

    selector.side_effect = select
    reply = await rt.answer(repo, "test", USER, DURATION + " " + lookup, uuid4())
    assert "80 × 3 = 240" in reply.answer and "180 VND/người" in reply.answer
    assert (
        len({c.citation_id for c in reply.citations}) == 3 and NEUTRAL_REFUSAL not in reply.answer
    )


def test_submission_is_not_entitlement() -> None:
    part = replace(
        QueryPart.parse("Thời hạn nộp đơn nghỉ phép là bao nhiêu ngày?"), missing="seniority"
    )
    row = Passage(
        table(), "Bảng", "Nghỉ phép năm. Thâm niên Số ngày/năm Điều kiện — Dưới 5 năm 12 Làm đủ năm"
    )
    assert not condition_question(part, [row])


async def test_prose_join_does_not_displace_complete_sibling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply = await grouped(
        monkeypatch,
        first="Tổng phụ cấp ăn cho chuyến công tác Hà Nội?",
        fee="Phụ cấp ăn: 500 VND/người/ngày.",
        limit=60,
    )
    assert reply.status == "answered" and RULE in reply.answer and NEUTRAL_REFUSAL in reply.answer
    assert "×" not in reply.answer and len(reply.citations) == 1
