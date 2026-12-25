"""Validate the author's local DEV set. Only --retrieve uses model-backed RAGFlow."""

import argparse
import asyncio
import getpass
import json
from datetime import date
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import Any

from minhan.config import Settings
from minhan.db import PostgresRepository, engine_for
from minhan.domain import PERSONAS, AuthorizedScope, Evidence, Principal
from minhan.kb import clean, covered, passages, plain, source
from minhan.live import Runtime, historical
from minhan.manifest import ValidatedCorpus, validate
from minhan.ragflow import RAGFlowGateway
from minhan.release import select_versions
from minhan.reserve import reserve
from minhan.security import AuthService, hash_token

DEV = Path(".bootstrap/context/week1/dev.json")
TIMEZONE = "Asia/Ho_Chi_Minh"


class DevPolicyError(ValueError):
    """Static reasons safe for CLI diagnostics."""


def reference_date(value: object) -> date:
    # A DEV benchmark must be reproducible even if run on a different day.
    if value is None:
        raise DevPolicyError("missing_as_of_date")
    if isinstance(value, str):
        try:
            day = date.fromisoformat(value)
            if day.isoformat() == value:
                return day
        except ValueError:
            pass
    raise DevPolicyError("invalid_as_of_date_expected_YYYY-MM-DD")


def load_cases(path: Path, metadata: Path | None) -> tuple[list[dict[str, Any]], str | None]:
    raw = path.read_bytes()
    cases: list[dict[str, Any]] = json.loads(raw)
    if metadata is None:
        return cases, None
    data = metadata.read_bytes()
    info = json.loads(data)
    if (
        not isinstance(info, dict)
        or info.get("timezone") != TIMEZONE
        or info.get("gold_sha256") != sha256(raw).hexdigest()
        or info.get("case_ids") != [c["case_id"] for c in cases]
    ):
        raise DevPolicyError("round_metadata_mismatch")
    day = reference_date(info.get("as_of_date"))
    for case in cases:
        case.setdefault("as_of_date", day.isoformat())
    return cases, sha256(data).hexdigest()


def case_policy(case: dict[str, Any], corpus: ValidatedCorpus) -> tuple[date, bool]:
    day = reference_date(case.get("as_of_date"))
    old = historical(case["question"])
    selected = select_versions(corpus, day, old)
    records = {d.record_id: d for d in selected.values()}
    if case["gold"] and (case["expected"] == "answer_expired_with_date") != old:
        raise DevPolicyError("historical_request_mismatch")
    for group in ("gold", "denied"):
        for anchor in case[group]:
            doc = records.get(anchor["record"])
            if not doc or (case["persona"] in doc.allowed) != (group == "gold"):
                raise DevPolicyError("version_or_access_mismatch")
    return day, old


def validate_cases(cases: list[dict[str, Any]], corpus: ValidatedCorpus, root: Path) -> None:
    docs = {d.record_id: d for d in corpus.documents}
    if (
        not 20 <= len(cases) <= 30
        or {c["persona"] for c in cases} != set(PERSONAS)
        or len({c["case_id"] for c in cases}) != len(cases)
    ):
        raise ValueError("coverage")
    for c in cases:
        if (
            c["split"] != "dev"
            or not c["case_id"].startswith("DEV-")
            or not c["question"].strip()
            or not c["uc"]
            or not c["pol"]
            or bool(c["gold"]) != (c["expected"] != "neutral_refusal")
        ):
            raise ValueError("case_contract")
        case_policy(c, corpus)
        for group in ("gold", "denied"):
            for a in c[group]:
                d = docs[a["record"]]
                if a["source_sha256"] != d.sha256 or a["line"] < 1 or not a["locator"]:
                    raise ValueError("source_contract")
                lines = passages(source(root, d), d.source.suffix)
                if lines[a["line"] - 1] != a["anchor"]:
                    raise ValueError("gold_mismatch")


def score(gold: list[dict[str, Any]], ranked: list[tuple[str, str]]) -> dict[str, Any]:
    if not gold:
        return {"hit": None, "rr": None, "all_sources": None}
    # A malformed positive is neither a match nor an anchorless refusal.
    if any(
        not isinstance(item.get(key), str) or not item[key].strip()
        for item in gold
        for key in ("record", "anchor")
    ):
        raise ValueError("invalid_expected_anchor")
    matches = [
        next(
            (
                i
                for i, (k, t) in enumerate(ranked[:5], 1)
                if k == a["record"] and clean(a["anchor"]) in plain(t)
            ),
            0,
        )
        for a in gold
    ]
    for j, a in enumerate(gold):
        if a.get("split_anchor") and not matches[j]:
            matches[j] = next(
                (
                    rank
                    for rank in range(1, min(len(ranked), 5) + 1)
                    if covered(
                        clean(a["anchor"]), [plain(t) for k, t in ranked[:rank] if k == a["record"]]
                    )
                ),
                0,
            )
    first = min(filter(bool, matches), default=0)
    return {"hit": int(bool(first)), "rr": 1 / first if first else 0, "all_sources": all(matches)}


def retrieval_summary(results: list[dict[str, Any]]) -> dict[str, int | float | None]:
    """Aggregate one final ranking per case, before any context expansion."""
    eligible = [r for r in results if r["hit"] is not None]
    multi = [r for r in eligible if r["uc"] == "UC03"]
    n = len(eligible)
    mrr = sum(r["rr"] for r in eligible) / n if n else None
    return {
        "n": n,
        "hit_at_5": sum(r["hit"] for r in eligible) / n if n else None,
        "mrr": mrr,  # Preserve the original DEV report key.
        "mrr_at_5": mrr,
        "uc03_n": len(multi),
        "uc03_all_sources_at_5": sum(r["all_sources"] for r in multi) / len(multi)
        if multi
        else None,
    }


async def retrieve(
    cases: list[dict[str, Any]], s: Settings, *, round_sha256: str | None = None
) -> None:
    if not cases or len({c["case_id"] for c in cases}) != len(cases):
        raise ValueError("empty_or_duplicate_cases")
    for case in cases:
        reference_date(case.get("as_of_date"))
        if case["persona"] not in PERSONAS:
            raise DevPolicyError("invalid_persona")
    runtime = Runtime.load(s)
    if not runtime or any(c["review"] != "HUMAN_REVIEWED" for c in cases):
        raise ValueError("requires_review_and_live_budget")
    # Check the whole batch against the loaded release before any login or reservation.
    policies = {c["case_id"]: case_policy(c, runtime.corpus) for c in cases}
    kb_version = runtime.release.fingerprint
    engine = engine_for(s)
    repo = PostgresRepository(engine, s.policy_as_of)
    auth = AuthService(repo, s.session_ttl_seconds)
    files = {f.version_id: f.record for f in runtime.release.files}

    def scoped_gateway(
        view: PostgresRepository,
        token: str,
        principal: Principal,
        old: bool,
        scope: AuthorizedScope,
    ) -> RAGFlowGateway:
        async def recheck() -> None:
            if not runtime or await runtime.scope(view, token, principal, old) != scope:
                raise ValueError("stale")

        return RAGFlowGateway(s, release=runtime.release if runtime else None, recheck=recheck)

    results = []
    try:
        for persona in PERSONAS:
            batch = [c for c in cases if c["persona"] == persona]
            if not batch:
                continue
            account = "ma_test_" + persona.lower()
            session = await auth.login(account, getpass.getpass(account + " "))
            token = hash_token(session.token)
            try:
                for case in batch:
                    start = monotonic()
                    principal = await repo.principal(token)
                    if not principal or principal.persona_id != persona:
                        raise ValueError("wrong_principal")
                    q = case["question"]
                    day, old = policies[case["case_id"]]
                    view = repo.for_day(day)
                    scope = await runtime.scope(view, token, principal, old)
                    expected = [a["record"] for a in case["gold"]]
                    if scope is None and expected:
                        raise ValueError("stale")
                    evidence: tuple[Evidence, ...] = ()
                    if scope:
                        if scope.as_of != day or not set(expected).issubset(
                            files[m.version_id] for m in scope.mappings
                        ):
                            raise ValueError("stale")
                        reserve(s)
                        gateway = scoped_gateway(view, token, principal, old, scope)
                        evidence = await gateway.retrieve(q, scope)
                    if scope != await runtime.scope(view, token, principal, old):
                        raise ValueError("stale")
                    if scope and any(e.mapping not in scope.mappings for e in evidence):
                        raise ValueError("stale")
                    metrics = score(
                        case["gold"], [(files[e.mapping.version_id], e.excerpt) for e in evidence]
                    )
                    results.append(
                        dict(
                            case_id=case["case_id"],
                            uc=case["uc"],
                            as_of_date=day.isoformat(),
                            timezone=TIMEZONE,
                            historical=old,
                            kb_version=kb_version,
                            acl_version=runtime.release.acl,
                            expected_versions=expected,
                            retrieved_versions=[files[e.mapping.version_id] for e in evidence],
                            ms=int(1000 * (monotonic() - start)),
                            **metrics,
                        )
                    )
            finally:
                await repo.revoke(token)
    finally:
        await engine.dispose()
    print(
        json.dumps({"results": results, "round_sha256": round_sha256, **retrieval_summary(results)})
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--retrieve", action="store_true")
    p.add_argument("--dev", type=Path, default=DEV)
    p.add_argument("--round-metadata", type=Path, help="Pinned ICT date for legacy DEV cases")
    args = p.parse_args()
    try:
        s = Settings()
        cases, pin = load_cases(args.dev, args.round_metadata)
        validate_cases(cases, validate(s.dataset_root), s.dataset_root)
        print("DEV", len(cases), "gold", sum(bool(c["gold"]) for c in cases), "source checks PASS")
        if args.retrieve:
            asyncio.run(retrieve(cases, s, round_sha256=pin))
    except DevPolicyError as e:
        print("BLOCKED", str(e))
        return 2
    except Exception as e:
        print("BLOCKED", type(e).__name__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
