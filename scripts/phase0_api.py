"""Verify local RAGFlow and the approved OpenAI profile with synthetic inputs."""

import argparse
import asyncio
import json
import math
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast

import httpx
from dotenv import dotenv_values

from minhan.config import http_url
from minhan.domain import ErrorCode, ServiceError
from minhan.ragflow import HEALTH_COMPONENTS, check_health, read_json

ARTIFACTS = Path("artifacts/local/phase0")
OPENAI_BASE_URL = "https://api.openai.com/v1"
CHAT_MODEL = "gpt-6-luna"
EMBEDDING_MODEL = "text-embedding-3-small"
CAP = Decimal("0.01")
DIRECT_RESERVE = Decimal("0.001")
DEFAULT_RAGFLOW_BASE_URL = "http://127.0.0.1:8088"
DATASETS_PATH = "/api/v1/datasets"


class Phase0Error(RuntimeError):
    pass


def local_settings() -> dict[str, str | None]:
    return dict(dotenv_values(".env", interpolate=False))


def save_report(name: str, payload: dict[str, Any]) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS / f"{name}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def ragflow_base_url(settings: dict[str, str | None]) -> str:
    base = settings.get("RAGFLOW_BASE_URL") or DEFAULT_RAGFLOW_BASE_URL
    if not http_url(base, local=True):
        raise Phase0Error("ragflow_host_not_loopback")
    return base


def client(base: str, **kwargs: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base,
        timeout=10,
        follow_redirects=False,
        trust_env=False,
        **kwargs,
    )


async def health_check(rag: httpx.AsyncClient) -> dict[str, Any]:
    async with asyncio.timeout(12):
        async with rag.stream("GET", "/api/v1/system/healthz") as response:
            body = await read_json(response, 32_000)
    check_health(body)
    ui = await rag.get("/")
    if ui.status_code != 200 or "text/html" not in ui.headers.get("content-type", ""):
        raise Phase0Error("web_ui_unavailable")
    return {
        "health_http": 200,
        "dependencies": {name: body[name] for name in HEALTH_COMPONENTS},
        "ui_http": 200,
    }


async def response_summary(
    rag: httpx.AsyncClient,
    path: str,
    auth: str | None = None,
) -> tuple[int, Any]:
    headers = {"Authorization": f"Bearer {auth}"} if auth else {}
    async with asyncio.timeout(12):
        response = await rag.get(path, headers=headers)
    if len(response.content) > 250_000:
        raise Phase0Error("oversize_response")
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, None


def _app_code(body: Any) -> int | None:
    value = body.get("code") if isinstance(body, dict) else None
    return value if type(value) is int else None


async def ragflow_auth_check(rag: httpx.AsyncClient, key: str) -> dict[str, Any]:
    results = {}
    for case, token in (("valid", key), ("invalid", "phase0-invalid-key"), ("missing", None)):
        status, body = await response_summary(rag, DATASETS_PATH, token)
        code = _app_code(body)
        if case == "valid":
            passed = status == 200 and code == 0 and isinstance(body.get("data"), list)
        else:
            passed = (
                status in (200, 401, 403)
                and code in (108, 109, 401, 403)
                and body.get("data") in (None, [])
            )
        results[case] = {"pass": passed, "http": status, "code": code}
    status, body = await response_summary(rag, "/api/v1/phase0-nonexistent", key)
    code = _app_code(body)
    results["missing_endpoint"] = {
        "pass": status in (200, 404) and code == 404 and body.get("data") is None,
        "http": status,
        "code": code,
    }
    return results


def read_openai_config(settings: Mapping[str, str | None]) -> tuple[str, Decimal]:
    key = settings.get("LLM_API_KEY")
    if not key:
        raise Phase0Error("missing_openai_key")
    if (
        settings.get("LLM_BASE_URL"),
        settings.get("LLM_MODEL"),
        settings.get("EMBEDDING_MODEL"),
    ) != (
        OPENAI_BASE_URL,
        CHAT_MODEL,
        EMBEDDING_MODEL,
    ):
        raise Phase0Error("unapproved_openai_profile")
    try:
        approved = Decimal(settings.get("PHASE0_OPENAI_BUDGET_USD") or "0")
    except InvalidOperation:
        raise Phase0Error("invalid_budget") from None
    if not approved.is_finite() or not (DIRECT_RESERVE <= approved <= CAP):
        raise Phase0Error("openai_budget_not_approved")
    return key, approved


def reserve_once(
    stage: str,
    approved: Decimal,
    reserve: Decimal,
    *,
    already_reserved: Decimal = Decimal("0"),
) -> None:
    if already_reserved + reserve > approved:
        raise Phase0Error("budget_reservation_exceeds_approval")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    try:
        with (ARTIFACTS / f"{stage}-reservation.json").open("x", encoding="utf-8") as stream:
            json.dump({"approved_usd": str(approved), "reserved_usd": str(reserve)}, stream)
    except FileExistsError:
        raise Phase0Error("reservation_exists_review_previous_run") from None


async def openai_post(
    api: httpx.AsyncClient,
    route: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    async with asyncio.timeout(25):
        async with api.stream("POST", route, json=data) as response:
            payload = await read_json(response, 512_000)
    if not isinstance(payload, dict):
        raise Phase0Error("invalid_openai_object")
    return payload


def embedding_dimensions(body: dict[str, Any], count: int) -> int:
    entries = body.get("data")
    if (
        not isinstance(entries, list)
        or len(entries) != count
        or body.get("model") != EMBEDDING_MODEL
    ):
        raise Phase0Error("invalid_embedding_schema")
    indices: set[int] = set()
    for entry in entries:
        if not isinstance(entry, dict) or type(entry.get("index")) is not int:
            raise Phase0Error("invalid_embedding_index")
        indices.add(entry["index"])
        vector = entry.get("embedding")
        if (
            not isinstance(vector, list)
            or len(vector) != 1536
            or any(type(value) not in (int, float) or not math.isfinite(value) for value in vector)
        ):
            raise Phase0Error("invalid_embedding_vector")
    if indices != set(range(count)):
        raise Phase0Error("invalid_embedding_index")
    return 1536


def _usage(body: dict[str, Any], *fields: str) -> dict[str, int] | None:
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return None
    values = {name: usage.get(name) for name in fields}
    if not all(type(v) is int and v >= 0 for v in values.values()):
        return None
    return {name: cast(int, value) for name, value in values.items()}


async def openai_check(api: httpx.AsyncClient) -> dict[str, Any]:
    chat_prompt = (
        "Trả lời đúng câu tiếng Việt sau, giữ nguyên dấu: Môi trường kiểm thử đã sẵn sàng."
    )
    documents = [
        "Chính sách nghỉ phép giả lập.",
        "Chinh sach nghi phep gia lap.",
        "Unicode kiểm thử: ẵ, ₫, 東京.",
        "Thử.",
        "Đây là dữ liệu tổng hợp để kiểm tra chiều vector và ký tự tiếng Việt. " * 20,
    ]
    chat = await openai_post(
        api,
        "/chat/completions",
        {
            "model": CHAT_MODEL,
            "messages": [{"role": "user", "content": chat_prompt}],
            "max_completion_tokens": 128,
            "reasoning_effort": "none",
            "store": False,
        },
    )
    answer = chat["choices"][0]["message"]["content"]
    if (
        not isinstance(answer, str)
        or "kiểm thử" not in answer.lower()
        or "sẵn sàng" not in answer.lower()
        or chat["model"] != CHAT_MODEL
    ):
        raise Phase0Error("chat_model_or_vietnamese_check")
    embedding = await openai_post(
        api,
        "/embeddings",
        {
            "model": EMBEDDING_MODEL,
            "input": documents,
            "encoding_format": "float",
        },
    )
    dimension = embedding_dimensions(embedding, len(documents))
    chat_usage = _usage(chat, "prompt_tokens", "completion_tokens")
    embedding_usage = _usage(embedding, "prompt_tokens")
    cost = (
        (
            Decimal(chat_usage["prompt_tokens"]) * Decimal("0.10")
            + Decimal(chat_usage["completion_tokens"]) * Decimal("0.50")
            + Decimal(embedding_usage["prompt_tokens"]) * Decimal("0.02")
        )
        / 1_000_000
        if chat_usage and embedding_usage
        else None
    )
    return {
        "provider": "OpenAI",
        "chat_model": chat["model"],
        "chat_vietnamese": True,
        "embedding_model": embedding["model"],
        "dimension": dimension,
        "vector_cases": len(documents),
        "chat_usage": chat_usage,
        "embedding_usage": embedding_usage,
        "direct_cost_usd": str(cost) if cost is not None else None,
        "live_calls": 2,
        "quota": "unknown",
    }


async def run(mode: str) -> int:
    settings = local_settings()
    if mode == "openai":
        key, cap = read_openai_config(settings)
        reserve_once("f04-direct", cap, DIRECT_RESERVE)
        async with client(OPENAI_BASE_URL, headers={"Authorization": f"Bearer {key}"}) as api:
            report = await openai_check(api)
        save_report("f04-openai", report)
        print(json.dumps(report))
        return 0
    async with client(ragflow_base_url(settings)) as rag:
        if mode == "health":
            report = await health_check(rag)
            save_report("f02-health", report)
            print(json.dumps(report))
            return 0
        ragflow_key = settings.get("RAGFLOW_API_KEY")
        if not ragflow_key:
            raise Phase0Error("missing_ragflow_api_key")
        report = await ragflow_auth_check(rag, ragflow_key)
        save_report("f03-api", report)
        print(json.dumps(report))
        return int(not all(case["pass"] for case in report.values()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["health", "auth", "openai"])
    try:
        return asyncio.run(run(parser.parse_args().mode))
    except ServiceError as error:
        print(f"FAIL: {error.code}")
    except (TimeoutError, httpx.TimeoutException):
        print(f"FAIL: {ErrorCode.TIMEOUT}")
    except Phase0Error as error:
        print(f"BLOCKED: {error}")
    except (httpx.HTTPError, OSError, KeyError, TypeError, ValueError, IndexError):
        print("FAIL: connection_or_contract_error")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
