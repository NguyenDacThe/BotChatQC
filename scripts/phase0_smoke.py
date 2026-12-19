"""Run bounded retrieval checks against the dedicated synthetic RAGFlow datasets."""

import argparse
import asyncio
import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

import httpx

from scripts.phase0_api import (
    ARTIFACTS,
    DATASETS_PATH,
    DIRECT_RESERVE,
    EMBEDDING_MODEL,
    Phase0Error,
    client,
    local_settings,
    ragflow_base_url,
    read_openai_config,
    reserve_once,
    save_report,
)
from scripts.phase0_operator import NATIVE_EMBED_RESERVE, PROVIDER_RESERVE, object_request
from vibecoding.domain import ServiceError

SMOKE_RESERVE = Decimal("0.004")
CONTRACT_RETEST_RESERVE = Decimal("0.001")
RESTART_RESERVE = Decimal("0.001")
ID = re.compile(r"^[a-f0-9]{32}$")
QUERY = "Chính sách nghỉ phép giả lập áp dụng như thế nào?"
PUBLIC = "vc-smoke-public"
RESTRICTED = "vc-smoke-restricted"


@dataclass(frozen=True)
class Fixture:
    dataset_name: str
    file_name: str
    marker: str
    days: int

    def contents(self) -> bytes:
        return (
            f"Chính sách nghỉ phép giả lập. Người tham gia có {self.days} ngày nghỉ "
            f"khi hoàn thành đăng ký kiểm thử. Mã đối chiếu: {self.marker}."
        ).encode()


FIXTURES = (
    Fixture(PUBLIC, "vc-phase0-a.txt", "VC_PHASE0_CANARY_ALPHA", 2),
    Fixture(PUBLIC, "vc-phase0-b.txt", "VC_PHASE0_CANARY_BRAVO", 3),
    Fixture(RESTRICTED, "vc-phase0-c.txt", "VC_PHASE0_CANARY_CHARLIE", 4),
)


@dataclass(frozen=True)
class Indexed:
    fixture: Fixture
    dataset_id: str
    document_id: str

    @property
    def documents_path(self) -> str:
        return f"{DATASETS_PATH}/{self.dataset_id}/documents"


def require_id(value: Any) -> str:
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise Phase0Error("invalid_fixture_id")
    return value


async def dataset(rag: httpx.AsyncClient, name: str, embedding_id: str) -> str:
    listed, _ = await object_request(
        rag, "GET", DATASETS_PATH, params={"name": name, "page_size": 10}
    )
    matches = [item for item in listed["data"] if item["name"] == name]
    if len(matches) > 1:
        raise Phase0Error("duplicate_smoke_dataset")
    if matches:
        return require_id(matches[0]["id"])
    created, _ = await object_request(
        rag,
        "POST",
        DATASETS_PATH,
        json={
            "name": name,
            "embedding_model": embedding_id,
            "parse_type": 1,
            "parser_id": "general",
            "permission": "me",
            "language": "Vietnamese",
            "parser_config": {
                "GeneralChunker:SixApplesFall": {"chunk_token_size": 128},
                "Extractor:AutoExtractDefault": {
                    "llm_id": "",
                    "keywords": {"top_n": 0},
                    "questions": {"top_n": 0},
                    "tags": {"top_n": 0},
                    "summary": {"enabled": False},
                },
            },
        },
    )
    return require_id(created["data"]["id"])


async def dataset_docs(rag: httpx.AsyncClient, dataset_id: str) -> list[dict[str, Any]]:
    result, _ = await object_request(
        rag, "GET", f"{DATASETS_PATH}/{dataset_id}/documents", params={"page_size": 10}
    )
    data = result["data"]
    if not isinstance(data, dict) or not isinstance(data.get("docs"), list):
        raise Phase0Error("unexpected_documents_contract")
    return cast(list[dict[str, Any]], data["docs"])


async def ensure_upload(rag: httpx.AsyncClient, fixture: Fixture, dataset_id: str) -> Indexed:
    docs = await dataset_docs(rag, dataset_id)
    expected = {item.file_name for item in FIXTURES if item.dataset_name == fixture.dataset_name}
    if any(doc["name"] not in expected for doc in docs):
        raise Phase0Error("unexpected_document_in_smoke_dataset")
    matches = [doc for doc in docs if doc["name"] == fixture.file_name]
    if len(matches) > 1:
        raise Phase0Error("duplicate_smoke_document")
    if matches:
        return Indexed(fixture, dataset_id, require_id(matches[0]["id"]))
    uploaded, _ = await object_request(
        rag,
        "POST",
        f"{DATASETS_PATH}/{dataset_id}/documents",
        files={"file": (fixture.file_name, fixture.contents(), "text/plain")},
    )
    [doc] = uploaded["data"]
    return Indexed(fixture, dataset_id, require_id(doc["id"]))


async def chunks(rag: httpx.AsyncClient, item: Indexed) -> list[dict[str, Any]]:
    data, _ = await object_request(
        rag,
        "GET",
        f"{item.documents_path}/{item.document_id}/chunks",
        params={"page_size": 5},
    )
    values = data["data"]["chunks"]
    if not isinstance(values, list) or any(not isinstance(item, dict) for item in values):
        raise Phase0Error("invalid_chunk_list_contract")
    return cast(list[dict[str, Any]], values)


def check_chunk_content(values: list[dict[str, Any]], item: Indexed) -> None:
    if not values or not any(
        item.fixture.marker in str(chunk.get("content", ""))
        and "nghỉ phép" in str(chunk.get("content", ""))
        for chunk in values
    ):
        raise Phase0Error("synthetic_chunk_missing_marker_or_vietnamese")
    if any(not chunk.get("id") for chunk in values):
        raise Phase0Error("missing_chunk_id")


async def parse_documents(
    rag: httpx.AsyncClient, items: tuple[Indexed, ...]
) -> dict[str, list[str]]:
    for item in items:
        if await chunks(rag, item):
            continue
        await object_request(
            rag,
            "POST",
            f"{DATASETS_PATH}/{item.dataset_id}/chunks",
            json={"document_ids": [item.document_id]},
        )
    receipts = {}
    async with asyncio.timeout(110):
        for item in items:
            for _ in range(54):
                found = await chunks(rag, item)
                if found:
                    break
                await asyncio.sleep(2)
            else:
                raise Phase0Error("parse_poll_timeout")
            check_chunk_content(found, item)
            receipts[item.document_id] = sorted(str(chunk["id"]) for chunk in found)
    return receipts


def verify_raw(body: dict[str, Any], permitted: Indexed | None) -> int:
    data = body.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("chunks"), list):
        raise Phase0Error("missing_retrieval_chunks")
    if set(data) - {"chunks", "doc_aggs", "total", "labels"} or data.get("labels") not in (
        None,
        {},
    ):
        raise Phase0Error("unrecognized_retrieval_metadata")
    result = data["chunks"]
    aggregates = data.get("doc_aggs") or []
    if not isinstance(aggregates, list):
        raise Phase0Error("unrecognized_document_aggregate")
    if permitted is None:
        if result or aggregates or data.get("total", 0):
            raise Phase0Error("unexpected_results_for_negative_scope")
        return 0
    if data.get("total", len(result)) != len(result):
        raise Phase0Error("unexpected_scoped_total")
    marker = permitted.fixture.marker
    disallowed = {fixture.marker for fixture in FIXTURES if fixture != permitted.fixture}
    for chunk in result:
        if set(chunk) - {
            "content",
            "dataset_id",
            "doc_type_kwd",
            "document_id",
            "document_keyword",
            "id",
            "image_id",
            "important_keywords",
            "mom_id",
            "positions",
            "row_id",
            "similarity",
            "tag_kwd",
            "term_similarity",
            "vector_similarity",
        }:
            raise Phase0Error("unrecognized_chunk_metadata")
        if (chunk.get("document_id"), chunk.get("dataset_id")) != (
            permitted.document_id,
            permitted.dataset_id,
        ) or not chunk.get("id"):
            raise Phase0Error("out_of_scope_chunk")
        if any(
            chunk.get(field) not in (None, "", permitted.fixture.file_name)
            for field in ("document_keyword", "doc_name", "document_name")
        ):
            raise Phase0Error("out_of_scope_source_name")
        if (
            chunk.get("image_id") not in (None, "")
            or chunk.get("mom_id") not in (None, "", chunk["id"])
            or chunk.get("row_id") is not None
            or chunk.get("doc_type_kwd") not in (None, "", "txt", "text")
            or chunk.get("important_keywords") not in (None, [], [""])
            or chunk.get("tag_kwd") not in (None, [], [""])
        ):
            raise Phase0Error("unrecognized_source_metadata")
        positions = chunk.get("positions")
        if positions is not None and (
            not isinstance(positions, list)
            or any(
                not isinstance(position, list)
                or len(position) != 5
                or any(type(value) is not int for value in position)
                for position in positions
            )
        ):
            raise Phase0Error("unrecognized_chunk_positions")
        score = chunk.get("similarity")
        if type(score) not in (float, int) or not math.isfinite(score):
            raise Phase0Error("invalid_similarity")
    for aggregate in aggregates:
        if (
            set(aggregate) != {"count", "doc_id", "doc_name"}
            or aggregate.get("doc_id") != permitted.document_id
            or aggregate.get("doc_name") != permitted.fixture.file_name
            or aggregate.get("count") != len(result)
        ):
            raise Phase0Error("out_of_scope_aggregate")
    if any(value in json.dumps(body, ensure_ascii=False) for value in disallowed):
        raise Phase0Error("out_of_scope_marker")
    if not any(marker in chunk.get("content", "") for chunk in result):
        raise Phase0Error("expected_marker_missing")
    return len(result)


async def retrieve(
    rag: httpx.AsyncClient,
    dataset_ids: list[str],
    doc_ids: list[str],
    permitted: Indexed | None,
) -> dict[str, int]:
    if not dataset_ids or not doc_ids:
        raise Phase0Error("empty_allowlist")
    for value in [*dataset_ids, *doc_ids]:
        require_id(value)
    async with asyncio.timeout(18):
        response = await rag.post(
            "/api/v1/retrieval",
            json={
                "question": QUERY,
                "dataset_ids": dataset_ids,
                "document_ids": doc_ids,
                "page": 1,
                "page_size": 5,
                "keyword": False,
                "use_kg": False,
                "highlight": False,
                "include_knowledge_compilation": False,
                "similarity_threshold": 0,
            },
        )
    if len(response.content) > 256_000:
        raise Phase0Error("oversize_retrieval_response")
    body = response.json()
    if not isinstance(body, dict) or type(body.get("code")) is not int:
        raise Phase0Error("missing_retrieval_code")
    code = body["code"]
    if response.status_code in (200, 400, 404) and code != 0 and permitted is None:
        if body.get("data"):
            raise Phase0Error("negative_scope_error_contains_data")
        if any(f.marker in response.text for f in FIXTURES):
            raise Phase0Error("negative_scope_error_contains_marker")
        return {"http": response.status_code, "code": code, "chunks": 0}
    if response.status_code != 200 or code != 0:
        raise Phase0Error(f"retrieval_http_{response.status_code}_code_{code}")
    return {"http": 200, "code": 0, "chunks": verify_raw(body, permitted)}


def _embedding_id() -> str:
    config = json.loads((ARTIFACTS / "f04-ragflow-models.json").read_text(encoding="utf-8"))
    [model] = [
        m for m in config["models"] if (m.get("model_name") or m.get("name")) == EMBEDDING_MODEL
    ]
    return require_id(model.get("id") or model.get("model_id"))


async def initial_smoke(rag: httpx.AsyncClient) -> None:
    model = _embedding_id()
    ds = {name: await dataset(rag, name, model) for name in (PUBLIC, RESTRICTED)}
    items = tuple(
        [await ensure_upload(rag, fixture, ds[fixture.dataset_name]) for fixture in FIXTURES]
    )
    receipts = await parse_documents(rag, items)
    save_report(
        "f05-fixtures",
        {
            "datasets": ds,
            "documents": {i.fixture.file_name: i.document_id for i in items},
            "chunks": receipts,
        },
    )
    await run_controls(rag, items)


async def run_controls(rag: httpx.AsyncClient, items: tuple[Indexed, ...]) -> None:
    a, b, c = items
    controls = {
        "RF-01": (c.dataset_id, c.document_id, c),
        "RF-02": (a.dataset_id, a.document_id, a),
        "RF-03": (b.dataset_id, b.document_id, b),
        "RF-04": (c.dataset_id, a.document_id, None),
        "RF-05": (a.dataset_id, "0" * 32, None),
    }
    results = {}
    for case, (ds_id, doc_id, expected) in controls.items():
        try:
            results[case] = {"status": "PASS", **await retrieve(rag, [ds_id], [doc_id], expected)}
        except (
            ValueError,
            Phase0Error,
            httpx.HTTPError,
            TimeoutError,
            TypeError,
            AttributeError,
        ) as error:
            results[case] = {
                "status": "FAIL",
                "cause": str(error) if isinstance(error, Phase0Error) else type(error).__name__,
            }
    save_report("f05-retrieval", results)
    print(json.dumps(results))
    if any(case["status"] != "PASS" for case in results.values()):
        raise Phase0Error("required_retrieval_case_failed")


def read_fixture_receipt() -> tuple[tuple[Indexed, ...], dict[str, Any]]:
    report = json.loads((ARTIFACTS / "f05-fixtures.json").read_text(encoding="utf-8"))
    items = tuple(
        Indexed(
            fixture,
            require_id(report["datasets"][fixture.dataset_name]),
            require_id(report["documents"][fixture.file_name]),
        )
        for fixture in FIXTURES
    )
    return items, report


async def after_restart(rag: httpx.AsyncClient) -> None:
    items, report = read_fixture_receipt()
    for item in items:
        docs = await dataset_docs(rag, item.dataset_id)
        if not any(
            doc["name"] == item.fixture.file_name and doc["id"] == item.document_id for doc in docs
        ):
            raise Phase0Error("smoke_document_missing_after_restart")
        found = await chunks(rag, item)
        check_chunk_content(found, item)
        if sorted(str(chunk["id"]) for chunk in found) != report["chunks"][item.document_id]:
            raise Phase0Error("smoke_chunk_identity_changed_after_restart")
    a, *_ = items
    final = await retrieve(rag, [a.dataset_id], [a.document_id], a)
    save_report("f05-restart", {"RF-09": "PASS", "datasets": 2, "documents": len(items), **final})
    print("PASS: RF-09, scoped retrieval and three fixture documents retained.")


async def run(restart: bool, retry_before_ingestion: bool, retest_retrieval: bool) -> None:
    settings = local_settings()
    _, cap = read_openai_config(settings)
    key = settings.get("RAGFLOW_API_KEY")
    if not key:
        raise Phase0Error("missing_ragflow_key")
    if not (ARTIFACTS / "f04-ragflow-models.json").is_file():
        raise Phase0Error("ragflow_provider_not_verified")
    if not (ARTIFACTS / "f04-native-embedding.json").is_file():
        raise Phase0Error("native_embedding_not_verified")
    used = DIRECT_RESERVE + PROVIDER_RESERVE + NATIVE_EMBED_RESERVE
    contract_retest = (ARTIFACTS / "f05-contract-retest-reservation.json").is_file()
    if contract_retest:
        used += CONTRACT_RETEST_RESERVE
    async with client(
        ragflow_base_url(settings), headers={"Authorization": f"Bearer {key}"}
    ) as rag:
        if restart:
            reserve_once("f05-restart", cap, RESTART_RESERVE, already_reserved=used + SMOKE_RESERVE)
            await after_restart(rag)
        elif retest_retrieval:
            if not contract_retest:
                raise Phase0Error("contract_retest_reservation_required")
            items, _ = read_fixture_receipt()
            previous = json.loads((ARTIFACTS / "f05-retrieval.json").read_text(encoding="utf-8"))
            if all(case["status"] == "PASS" for case in previous.values()):
                raise Phase0Error("retrieval_cases_already_passed")
            reserve_once(
                "f05-retrieval-rerun", cap, Decimal(0), already_reserved=used + SMOKE_RESERVE
            )
            save_report("f05-retrieval-first-run", previous)
            await run_controls(rag, items)
        else:
            if retry_before_ingestion:
                if (
                    not (ARTIFACTS / "f05-smoke-reservation.json").is_file()
                    or (ARTIFACTS / "f05-fixtures.json").exists()
                ):
                    raise Phase0Error("no_eligible_pre_ingestion_retry")
                for name in (PUBLIC, RESTRICTED):
                    listed, _ = await object_request(
                        rag,
                        "GET",
                        DATASETS_PATH,
                        params={"name": name, "page_size": 10},
                    )
                    if any(item["name"] == name for item in listed["data"]):
                        raise Phase0Error("smoke_dataset_exists_review_before_retry")
                reserve_once(
                    "f05-pre-ingestion-retry",
                    cap,
                    Decimal(0),
                    already_reserved=used + SMOKE_RESERVE,
                )
            else:
                reserve_once("f05-smoke", cap, SMOKE_RESERVE, already_reserved=used)
            await initial_smoke(rag)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--after-restart", action="store_true")
    mode.add_argument("--retry-before-ingestion", action="store_true")
    mode.add_argument("--retest-retrieval", action="store_true")
    try:
        args = parser.parse_args()
        asyncio.run(run(args.after_restart, args.retry_before_ingestion, args.retest_retrieval))
        return 0
    except (
        Phase0Error,
        ServiceError,
        httpx.HTTPError,
        TimeoutError,
        TypeError,
        ValueError,
        KeyError,
        OSError,
        AttributeError,
    ) as error:
        print(
            f"FAIL: {error if isinstance(error, (Phase0Error, ServiceError)) else type(error).__name__}"
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
