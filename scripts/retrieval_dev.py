"""Validate the author's local DEV set. Only --retrieve uses model-backed RAGFlow."""

import argparse
import asyncio
import getpass
import json
from pathlib import Path
from time import monotonic
from typing import Any

from minhan.config import Settings
from minhan.db import PostgresRepository, engine_for
from minhan.domain import PERSONAS, Evidence
from minhan.kb import clean, covered, passages, plain, source
from minhan.live import OLD, Runtime
from minhan.manifest import ValidatedCorpus, validate
from minhan.ragflow import RAGFlowGateway
from minhan.reserve import reserve
from minhan.security import AuthService, hash_token

DEV = Path(".bootstrap/context/week1/dev.json")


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
        for group in ("gold", "denied"):
            for a in c[group]:
                d = docs[a["record"]]
                if (
                    d.kind != "SYNTHETIC_INTERNAL"
                    or d.bucket == "G-LOCK"
                    or a["source_sha256"] != d.sha256
                    or (c["persona"] in d.allowed) != (group == "gold")
                    or (d.status == "EXPIRED") != bool(OLD.search(c["question"]))
                    or a["line"] < 1
                    or not a["locator"]
                ):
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


async def retrieve(cases: list[dict[str, Any]], s: Settings) -> None:
    runtime = Runtime.load(s)
    if not runtime or any(c["review"] != "HUMAN_REVIEWED" for c in cases):
        raise ValueError("requires_review_and_live_budget")
    engine = engine_for(s)
    repo = PostgresRepository(engine, s.policy_as_of)
    auth = AuthService(repo, s.session_ttl_seconds)
    files = {f.version_id: f.record for f in runtime.release.files}
    gateway = RAGFlowGateway(s, release=runtime.release)
    results = []
    try:
        for persona in PERSONAS:
            account = "ma_test_" + persona.lower()
            session = await auth.login(account, getpass.getpass(account + " "))
            token = hash_token(session.token)
            try:
                for case in cases:
                    if case["persona"] != persona:
                        continue
                    start = monotonic()
                    principal = await repo.principal(token)
                    if not principal or principal.persona_id != persona:
                        raise ValueError("wrong_principal")
                    q = case["question"]
                    old = bool(OLD.search(q))
                    scope = await runtime.scope(repo, token, principal, old)
                    evidence: tuple[Evidence, ...] = ()
                    if scope:
                        reserve(s)
                        evidence = await gateway.retrieve(q, scope)
                    if scope != await runtime.scope(repo, token, principal, old):
                        raise ValueError("stale")
                    metrics = score(
                        case["gold"], [(files[e.mapping.version_id], e.excerpt) for e in evidence]
                    )
                    results.append(
                        dict(
                            case_id=case["case_id"],
                            uc=case["uc"],
                            ms=int(1000 * (monotonic() - start)),
                            **metrics,
                        )
                    )
            finally:
                await repo.revoke(token)
    finally:
        await engine.dispose()
    print(json.dumps({"results": results, **retrieval_summary(results)}))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--retrieve", action="store_true")
    p.add_argument("--dev", type=Path, default=DEV)
    args = p.parse_args()
    try:
        s = Settings()
        cases = json.loads(args.dev.read_bytes())
        validate_cases(cases, validate(s.dataset_root), s.dataset_root)
        print("DEV", len(cases), "gold", sum(bool(c["gold"]) for c in cases), "source checks PASS")
        if args.retrieve:
            asyncio.run(retrieve(cases, s))
    except Exception as e:
        print("BLOCKED", type(e).__name__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
