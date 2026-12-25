"""Offline B0 contract: upstream order is authoritative except for exact score ties."""

from uuid import uuid4

import pytest

from minhan.domain import ServiceError
from minhan.observability import Turn
from minhan.ragflow import validate_response
from scripts.retrieval_dev import score
from tests.helpers import chunk, permitted

pytestmark = [pytest.mark.contract, pytest.mark.regression]


@pytest.mark.parametrize("ids", ["ab", "ba"])
def test_tie_is_stable(ids: str) -> None:
    scope = permitted()
    hits = validate_response(
        {"code": 0, "data": {"chunks": [chunk(scope, chunk_id=i) | {"content": i} for i in ids]}},
        scope,
    )
    turn = Turn(uuid4(), "test", "fixture")
    turn.ranked(hits)
    assert [e.chunk_id for e in hits] == ["a", "b"]
    assert score([{"record": "x", "anchor": "b"}], [("x", e.excerpt) for e in hits])["rr"] == 0.5
    ranked = turn.metadata["ranked"]
    assert isinstance(ranked, list)
    assert ranked[1]["chunk_ref"] == turn.evidence(hits[1])["chunk_ref"]


def test_unscored_slot_and_unequal_scores_keep_upstream_order() -> None:
    scope = permitted()
    rows = [
        chunk(scope, chunk_id=i) | {"similarity": v}
        for i, v in zip("zyxba", [0.12, None, 0.89, 0.0, 0.0], strict=True)
    ]
    hits = validate_response({"code": 0, "data": {"chunks": rows}}, scope)
    assert [e.chunk_id for e in hits] == list("zyxab")
    with pytest.raises(ServiceError):
        validate_response({"code": 0, "data": {"chunks": [rows[0], rows[0]]}}, scope)
    with pytest.raises(ServiceError):
        validate_response(
            {"code": 0, "data": {"chunks": [*rows, chunk(scope, chunk_id="c")]}}, scope
        )


async def test_expanded_source_does_not_change_public_or_trace_ranks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from minhan.domain import Evidence
    from minhan.observability import CURRENT
    from minhan.semantic import SemanticQuery
    from tests.helpers import USER
    from tests.semantic_fixtures import proposal
    from tests.test_blockers import table
    from tests.test_calculation import PART, RULE, TIME, setup_runtime

    rt, repo, selector, scope = setup_runtime(monkeypatch, RULE)
    first = Evidence(scope.mappings[1], "prose", "Điều 1. Nội dung " + RULE)
    extra = replace(table(), mapping=scope.mappings[0])
    gateway = AsyncMock(side_effect=[(first,), (extra,), ()])
    monkeypatch.setattr("minhan.live.RAGFlowGateway.retrieve", gateway)
    neighbor = AsyncMock(return_value=())
    monkeypatch.setattr("minhan.live.RAGFlowGateway.neighbors", neighbor)
    selector.return_value = SemanticQuery(
        speech_act="ask",
        ambiguous=False,
        parts=[PART, TIME],
        claims=[
            proposal("80 VND/người.", ref=0),
            proposal("4 ngày", "submission", "4", "ngay", ref=1),
        ],
    )
    turn = Turn(uuid4(), "mock", "test")
    ctx = CURRENT.set(turn)
    try:
        reply = await rt.answer(repo, "fixture", USER, PART + " " + TIME, turn.request_id)
    finally:
        CURRENT.reset(ctx)
    assert 2 <= gateway.await_count <= 3 and all(
        call.args[1] == scope for call in gateway.await_args_list
    )
    neighbor.assert_awaited_once_with(scope, extra, tables=False)
    assert len(reply.citations) == 2 and len(reply.ranked_chunks) == 1
    assert reply.ranked_chunks[0].chunk_ref.hex == turn.evidence(first)["chunk_ref"]
    assert turn.metadata["ranked"] == [dict(rank=1, **turn.evidence(first))]
    assert turn.metadata["expansion"] == [turn.evidence(extra)]
