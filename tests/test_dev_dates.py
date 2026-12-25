import getpass
import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from minhan.config import IsolatedSettings
from minhan.db import PostgresRepository
from minhan.domain import AuthorizedScope, Evidence, Mapping, Principal
from minhan.kb import PROFILE, acl_hash, digest
from minhan.live import Runtime
from minhan.ragflow import RAGFlowGateway
from minhan.release import CheckedFile, Release
from minhan.security import AuthService
from scripts import retrieval_dev as dev
from tests.helpers import AS_OF, USER
from tests.test_postgres import fixture_corpus


def sample(day: int, version: int) -> dict[str, Any]:
    return dict(
        case_id=f"DEV-{day}",
        persona=USER.persona_id,
        review="HUMAN_REVIEWED",
        question="Quy định hiện hành?",
        uc="UC09",
        as_of_date=f"2026-12-{day}",
        expected="answer_with_citations",
        denied=[],
        gold=[dict(record=f"SYN-02@{version}.0", anchor="anchor")],
    )


class OfflineDev:
    """Replace login, registry I/O and the paid boundary. Keep Runtime.scope and for_day real."""

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.days: list[date] = []
        self.ranked: list[str] = []
        self.revoked = False
        self.settings = IsolatedSettings(app_env="test", policy_as_of=AS_OF)
        corpus = fixture_corpus()
        doc = corpus.documents[1]
        old = replace(
            doc, effective_from=date(2025, 1, 1), effective_to=date(2026, 12, 18), status="EXPIRED"
        )
        current = replace(doc, version="2.0")
        corpus = replace(corpus, documents=(old, current))
        files = [
            CheckedFile(
                record=d.record_id,
                version_id=uuid4(),
                dataset_id="ds",
                document_id=f"doc{i}",
                name=f"name{i}",
                anchors=True,
                chunks={"chunk": digest("anchor")},
            )
            for i, d in enumerate(corpus.documents)
        ]
        receipt = Release(
            files=files, manifest=corpus.input_sha256, profile=PROFILE, acl=acl_hash(corpus)
        )
        self.runtime = Runtime(self.settings, corpus, receipt)
        self.records = {f.version_id: f.record for f in files}
        f = files[1]
        mapping = Mapping(doc.doc_id, f.version_id, f.dataset_id, f.document_id, doc.bucket, f.name)

        async def registry(
            repo: PostgresRepository, token: str, principal: Principal
        ) -> AuthorizedScope | None:
            assert repo.as_of == AS_OF and principal == USER
            self.days.append(repo.reference_date)
            if self.revoked and self.ranked:
                return None
            return AuthorizedScope(USER, 1, AS_OF, (mapping,))

        async def search(question: str, scope: AuthorizedScope) -> tuple[Evidence, ...]:
            (m,) = scope.mappings
            self.ranked.append(self.records[m.version_id])
            return (Evidence(m, "chunk", "anchor"),)

        patch.setattr(Runtime, "load", lambda s: self.runtime)
        patch.setattr(Runtime, "verified", AsyncMock(return_value=True))
        patch.setattr(dev, "engine_for", lambda s: AsyncMock())
        patch.setattr(getpass, "getpass", lambda _: "")
        patch.setattr(
            AuthService, "login", AsyncMock(return_value=SimpleNamespace(token=str(uuid4())))
        )
        patch.setattr(PostgresRepository, "principal", AsyncMock(return_value=USER))
        patch.setattr(PostgresRepository, "scope", registry)
        patch.setattr(PostgresRepository, "revoke", AsyncMock())
        patch.setattr(dev, "reserve", lambda _: None)
        patch.setattr(RAGFlowGateway, "retrieve", staticmethod(search))


async def test_dev_scope_dates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    io = OfflineDev(monkeypatch)
    await dev.retrieve([sample(18, 1), sample(20, 2)], io.settings)
    report = json.loads(capsys.readouterr().out)
    assert report["hit_at_5"] == report["mrr_at_5"] == 1
    assert io.days == [date(2026, 12, d) for d in (18, 18, 20, 20)]
    assert io.ranked == ["SYN-02@1.0", "SYN-02@2.0"]
    for row, day, record in zip(report["results"], (18, 20), io.ranked, strict=True):
        assert row["as_of_date"] == f"2026-12-{day}"
        assert row["timezone"] == "Asia/Ho_Chi_Minh"
        assert row["kb_version"] == io.runtime.release.fingerprint
        assert row["acl_version"] == io.runtime.release.acl
        assert row["expected_versions"] == row["retrieved_versions"] == [record]


async def test_day_history_and_repeat(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    io = OfflineDev(monkeypatch)
    old = sample(20, 1) | dict(question="Theo bản   cũ?", expected="answer_expired_with_date")
    cases = [sample(19, 2), old]
    for batch in (cases, cases[::-1]):
        await dev.retrieve(batch, io.settings)
        report = json.loads(capsys.readouterr().out)
        assert report["hit_at_5"] == report["mrr_at_5"] == 1
        assert {r["case_id"]: r["historical"] for r in report["results"]} == {
            "DEV-19": False,
            "DEV-20": True,
        }
    assert io.ranked == ["SYN-02@2.0", "SYN-02@1.0", "SYN-02@1.0", "SYN-02@2.0"]


@pytest.mark.parametrize(
    "value", [None, "", "20261218", "2026-02-29", "2026-12-18T00:00:00Z", 20261218]
)
async def test_invalid_date_stops_batch(monkeypatch: pytest.MonkeyPatch, value: object) -> None:
    io = OfflineDev(monkeypatch)
    case = sample(20, 2)
    if value is None:
        del case["as_of_date"]
    else:
        case["as_of_date"] = value
    with pytest.raises(ValueError, match="as_of_date"):
        await dev.retrieve([sample(18, 1), case], io.settings)
    assert not io.days and not io.ranked


async def test_wrong_version_or_intent(monkeypatch: pytest.MonkeyPatch) -> None:
    io = OfflineDev(monkeypatch)
    old = dict(question="Theo bản cũ?", expected="answer_expired_with_date")
    for bad in (
        sample(18, 2),
        sample(19, 1),
        sample(18, 1) | old,
        sample(20, 2) | old,
        sample(20, 2) | dict(question="Theo bản cũ?"),
        sample(19, 2) | dict(expected="answer_expired_with_date"),
    ):
        with pytest.raises(ValueError, match="mismatch"):
            await dev.retrieve([bad], io.settings)
    duplicate = sample(19, 2)
    with pytest.raises(ValueError, match="duplicate"):
        await dev.retrieve([duplicate, duplicate], io.settings)
    assert not io.days and not io.ranked


async def test_revoked_after_search(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    io = OfflineDev(monkeypatch)
    io.revoked = True
    with pytest.raises(ValueError, match="stale"):
        await dev.retrieve([sample(18, 1)], io.settings)
    assert io.days == [date(2026, 12, 18)] * 2 and not capsys.readouterr().out


def test_round_binding(tmp_path: Path) -> None:
    from hashlib import sha256

    path = tmp_path / "dev.json"
    sidecar = tmp_path / "round.json"
    cases = [sample(18, 1), sample(19, 2)]
    del cases[1]["as_of_date"]
    path.write_text(json.dumps(cases))
    meta = dict(
        as_of_date="2026-12-19",
        timezone="Asia/Ho_Chi_Minh",
        case_ids=["DEV-18", "DEV-19"],
        gold_sha256=sha256(path.read_bytes()).hexdigest(),
    )
    sidecar.write_text(json.dumps(meta))
    batch, pin = dev.load_cases(path, sidecar)
    assert (
        batch == [sample(18, 1), sample(19, 2)] and pin == sha256(sidecar.read_bytes()).hexdigest()
    )
    assert json.loads(path.read_bytes()) == cases
    for change in (
        dict(case_ids=["DEV-18"]),
        dict(timezone="UTC"),
        dict(gold_sha256="0" * 64),
        dict(as_of_date="2026-02-30"),
    ):
        sidecar.write_text(json.dumps(meta | change))
        with pytest.raises(ValueError, match="round_metadata|as_of_date"):
            dev.load_cases(path, sidecar)


def test_historical_acl_and_locked() -> None:
    corpus = fixture_corpus()
    doc = replace(
        corpus.documents[0],
        effective_from=date(2025, 1, 1),
        effective_to=date(2026, 12, 18),
        status="EXPIRED",
    )
    case = sample(20, 1) | dict(
        question="Theo bản cũ?",
        expected="answer_expired_with_date",
        gold=[dict(record=doc.record_id)],
    )
    corpus = replace(corpus, documents=(doc,))
    assert dev.case_policy(case, corpus) == (date(2026, 12, 20), True)
    with pytest.raises(ValueError, match="access"):
        dev.case_policy(case | dict(persona="P-08"), corpus)
    locked = replace(doc, bucket="G-LOCK", allowed=frozenset())
    for day in (18, 19, 20):
        with pytest.raises(ValueError, match="access"):
            dev.case_policy(
                case | dict(persona="P-07", as_of_date=f"2026-12-{day}"),
                replace(corpus, documents=(locked,)),
            )


async def test_historical_requires_current_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    io = OfflineDev(monkeypatch)
    old = sample(20, 1) | dict(question="Theo bản cũ?", expected="answer_expired_with_date")
    monkeypatch.setattr(PostgresRepository, "scope", AsyncMock(return_value=None))
    monkeypatch.setattr(dev, "reserve", lambda _: pytest.fail("unexpected reservation"))
    with pytest.raises(ValueError, match="stale"):
        await dev.retrieve([old], io.settings)
    with pytest.raises(ValueError, match="invalid_persona"):
        await dev.retrieve([old | dict(persona="unknown")], io.settings)
    assert not io.ranked


async def test_wrong_version_in_result(monkeypatch: pytest.MonkeyPatch) -> None:
    io = OfflineDev(monkeypatch)

    async def wrong_version(question: str, scope: AuthorizedScope) -> tuple[Evidence, ...]:
        current = io.runtime.release.files[1]
        mapping = replace(
            scope.mappings[0], version_id=current.version_id, document_id=current.document_id
        )
        return (Evidence(mapping, "chunk", "anchor"),)

    monkeypatch.setattr(RAGFlowGateway, "retrieve", staticmethod(wrong_version))
    case = sample(18, 1)
    with pytest.raises(ValueError, match="stale"):
        await dev.retrieve([case], io.settings)
    assert dev.score(case["gold"], [("SYN-02@2.0", "anchor")]) == {
        "hit": 0,
        "rr": 0,
        "all_sources": False,
    }
