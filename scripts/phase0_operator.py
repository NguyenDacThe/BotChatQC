"""Bootstrap one local RAGFlow operator and its approved OpenAI instance."""

import argparse
import asyncio
import base64
import json
import re
import secrets
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from dotenv import dotenv_values

from scripts.phase0_api import (
    ARTIFACTS,
    CHAT_MODEL,
    DIRECT_RESERVE,
    EMBEDDING_MODEL,
    OPENAI_BASE_URL,
    Phase0Error,
    client,
    embedding_dimensions,
    local_settings,
    ragflow_base_url,
    read_openai_config,
    reserve_once,
    save_report,
)
from vibecoding.domain import ServiceError
from vibecoding.ragflow import check_envelope, read_json

OPERATOR = "botchatqc-operator@vibecoding.test"
INSTANCE = "vc-phase0"
PROVIDER = "/api/v1/providers"
PROVIDER_RESERVE = Decimal("0.001")
NATIVE_EMBED_RESERVE = Decimal("0.0002")


def encrypt_password(vendor: Path, password: str) -> str:
    git = shutil.which("git")
    openssl = shutil.which("openssl")
    if not openssl and git:
        candidate = Path(git).resolve().parent.parent / "usr/bin/openssl.exe"
        openssl = str(candidate) if candidate.is_file() else None
    if openssl is None:
        raise Phase0Error("openssl_required_for_operator")
    result = subprocess.run(  # noqa: S603
        [
            openssl,
            "pkeyutl",
            "-encrypt",
            "-pubin",
            "-inkey",
            str(vendor / "conf/public.pem"),
            "-pkeyopt",
            "rsa_padding_mode:pkcs1",
        ],
        input=password.encode(),
        capture_output=True,
        timeout=8,
        check=False,
    )
    if result.returncode:
        raise Phase0Error("operator_password_encryption_failed")
    return base64.b64encode(result.stdout).decode("ascii")


async def object_request(
    rag: httpx.AsyncClient,
    method: str,
    route: str,
    **kwargs: Any,
) -> tuple[dict[str, Any], httpx.Headers]:
    async with asyncio.timeout(22):
        async with rag.stream(method, route, **kwargs) as response:
            body = await read_json(response, 256_000)
            headers = response.headers
    if not isinstance(body, dict):
        raise Phase0Error("invalid_ragflow_object")
    if type(body.get("code")) is int and body["code"] != 0:
        raise Phase0Error(f"ragflow_{method.lower()}_code_{body['code']}")
    check_envelope(body)
    return body, headers


async def operator_login(rag: httpx.AsyncClient, vendor: Path) -> str:
    credentials = vendor.parent / "phase0-local/.operator.env"
    password = (
        dotenv_values(credentials, interpolate=False).get("PASSWORD")
        if credentials.exists()
        else None
    )
    if not password:
        password = secrets.token_urlsafe(32)
        with credentials.open("x", encoding="utf-8") as stream:
            stream.write(f"PASSWORD={password}\n")
        await object_request(
            rag,
            "POST",
            "/api/v1/users",
            json={
                "email": OPERATOR,
                "nickname": "BotChatQC Local Operator",
                "password": encrypt_password(vendor, password),
            },
        )
    _, headers = await object_request(
        rag,
        "POST",
        "/api/v1/auth/login",
        json={
            "email": OPERATOR,
            "password": encrypt_password(vendor, password),
        },
    )
    token = headers.get("Authorization")
    if not token:
        raise Phase0Error("missing_operator_session")
    return token if token.startswith("Bearer ") else f"Bearer {token}"


def store_ragflow_key(key: str) -> None:
    if re.fullmatch(r"ragflow-[A-Za-z0-9_-]+", key) is None:
        raise Phase0Error("invalid_ragflow_key_shape")
    path = Path(".env")
    data = path.read_bytes()
    result, count = re.subn(
        rb"(?m)^RAGFLOW_API_KEY=[ \t]*(?=\r?$)", f"RAGFLOW_API_KEY={key}".encode(), data
    )
    if count != 1:
        raise Phase0Error("ragflow_key_slot_unavailable")
    with path.open("r+b") as stream:
        if stream.read() != data:
            raise Phase0Error("env_changed_during_key_creation")
        stream.seek(0)
        stream.write(result)
        stream.truncate()


async def create_key(rag: httpx.AsyncClient, auth: dict[str, str]) -> None:
    if not local_settings().get("RAGFLOW_API_KEY"):
        result, _ = await object_request(rag, "GET", "/api/v1/system/tokens", headers=auth)
        keys = result["data"]
        if not keys:
            result, _ = await object_request(
                rag, "POST", "/api/v1/system/tokens", headers=auth, json={}
            )
            key = result.get("data", {}).get("token")
            listed, _ = await object_request(rag, "GET", "/api/v1/system/tokens", headers=auth)
            if not any(item.get("token") == key for item in listed["data"]):
                raise Phase0Error("ragflow_key_not_persisted")
        elif len(keys) == 1:
            key = keys[0].get("token")
        else:
            raise Phase0Error("multiple_operator_keys")
        if not isinstance(key, str):
            raise Phase0Error("missing_created_ragflow_key")
        store_ragflow_key(key)
    save_report("f03-operator", {"operator_login": "PASS", "server_key_stored": True})


async def configure_models(rag: httpx.AsyncClient, auth: dict[str, str]) -> None:
    if not (ARTIFACTS / "f04-openai.json").is_file():
        raise Phase0Error("direct_openai_verification_required")
    key, cap = read_openai_config(local_settings())
    reserve_once("f04-ragflow-provider", cap, PROVIDER_RESERVE, already_reserved=DIRECT_RESERVE)
    providers, _ = await object_request(rag, "GET", PROVIDER, headers=auth)
    if not any(item.get("provider_name") == "OpenAI" for item in providers["data"]):
        await object_request(rag, "PUT", PROVIDER, headers=auth, json={"provider_name": "OpenAI"})
    endpoint = f"{PROVIDER}/OpenAI/instances"
    instances, _ = await object_request(rag, "GET", endpoint, headers=auth)
    if any(item.get("instance_name") == INSTANCE for item in instances["data"]):
        raise Phase0Error("provider_instance_already_present_review")
    await object_request(
        rag,
        "POST",
        endpoint,
        headers=auth,
        json={
            "instance_name": INSTANCE,
            "api_key": key,
            "base_url": OPENAI_BASE_URL,
            "model_info": [
                {"model_name": CHAT_MODEL, "model_type": ["chat"], "max_tokens": 4096, "extra": {}},
                {
                    "model_name": EMBEDDING_MODEL,
                    "model_type": ["embedding"],
                    "max_tokens": 8192,
                    "extra": {"max_dimension": 1536},
                },
            ],
        },
    )
    records, _ = await object_request(rag, "GET", f"{endpoint}/{INSTANCE}/models", headers=auth)
    models = [
        {
            k: item[k]
            for k in ("model_name", "model_type", "id", "model_id", "name", "llm_name")
            if k in item
        }
        for item in records["data"]
    ]
    if {item.get("model_name") or item.get("name") for item in models} != {
        CHAT_MODEL,
        EMBEDDING_MODEL,
    }:
        raise Phase0Error("ragflow_model_catalog_mismatch")
    save_report(
        "f04-ragflow-models", {"provider": "OpenAI", "instance": INSTANCE, "models": models}
    )


async def check_native_embedding(rag: httpx.AsyncClient, auth: dict[str, str]) -> None:
    _, cap = read_openai_config(local_settings())
    records = json.loads((ARTIFACTS / "f04-ragflow-models.json").read_text(encoding="utf-8"))
    if records["provider"] != "OpenAI" or records["instance"] != INSTANCE:
        raise Phase0Error("native_embedding_profile_mismatch")
    [model_id] = [m["id"] for m in records["models"] if m.get("name") == EMBEDDING_MODEL]
    if not re.fullmatch(r"[0-9a-f]{32}", model_id):
        raise Phase0Error("invalid_native_embedding_model_id")
    reserve_once(
        "f04-native-embedding",
        cap,
        NATIVE_EMBED_RESERVE,
        already_reserved=DIRECT_RESERVE + PROVIDER_RESERVE,
    )
    response, _ = await object_request(
        rag,
        "POST",
        "/api/v1/embeddings",
        headers=auth,
        json={
            "model_id": model_id,
            "texts": ["Kiểm tra kết nối embedding bằng câu tiếng Việt giả lập."],
            "dimension": 1536,
        },
    )
    entries = [
        {"index": index, "embedding": item["embedding"]}
        for index, item in enumerate(response["data"])
    ]
    dimension = embedding_dimensions({"model": EMBEDDING_MODEL, "data": entries}, 1)
    save_report(
        "f04-native-embedding",
        {
            "dimension": dimension,
            "model": EMBEDDING_MODEL,
            "live_calls": 1,
            "usage": None,
            "cost_usd": None,
        },
    )


async def run(mode: str, vendor: Path) -> None:
    async with client(ragflow_base_url(local_settings())) as rag:
        session = await operator_login(rag, vendor)
        auth = {"Authorization": session}
        if mode == "account":
            await create_key(rag, auth)
        elif mode == "models":
            await configure_models(rag, auth)
        else:
            await check_native_embedding(rag, auth)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["account", "models", "embedding"])
    parser.add_argument("--vendor", type=Path, required=True)
    args = parser.parse_args()
    try:
        asyncio.run(run(args.mode, args.vendor.resolve()))
        print(f"PASS: local RAGFlow {args.mode}")
        return 0
    except (
        httpx.HTTPError,
        ServiceError,
        Phase0Error,
        OSError,
        TimeoutError,
        KeyError,
        ValueError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        detail = (
            str(error) if isinstance(error, (Phase0Error, ServiceError)) else type(error).__name__
        )
        print(f"BLOCKED: {detail}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
