"""Local-only setup and synthetic OTLP/readback probe. Never uses a model."""

import argparse
import asyncio
import secrets
from uuid import UUID, uuid4

from minhan.observability import ENV, URL, Turn, local_client, send


def init() -> None:
    if ENV.is_symlink():
        raise ValueError("invalid configuration")
    if ENV.exists():
        return
    with ENV.open("x", encoding="ascii") as out:
        for key in (
            "DB",
            "CH",
            "REDIS",
            "S3",
            "SALT",
            "AUTH",
            "OPERATOR",
            "ENCRYPTION",
            "PUBLIC",
            "SECRET",
        ):
            prefix = {"PUBLIC": "pk-lf-", "SECRET": "sk-lf-"}.get(key, "")
            out.write(f"LF_{key}={prefix}{secrets.token_hex(32)}\n")


async def smoke(previous: UUID | None) -> None:
    trace = previous or uuid4()
    async with asyncio.timeout(60), local_client() as client:
        health = await client.get("/api/public/health", auth=None)
        if health.status_code != 200 or health.json().get("status") != "OK":
            raise ValueError
        if (await client.get("/", auth=None)).status_code not in {200, 302, 307, 308}:
            raise ValueError
        path = "/api/public/v2/observations"
        params = {"traceId": trace.hex, "fields": "core,basic"}
        if (await client.get(path, params=params, auth=None)).status_code not in (401, 403):
            raise ValueError
        if not previous:
            turn = Turn(trace, "synthetic", "smoke")
            turn.stage = "synthetic"
            turn.metadata["response_type"] = "synthetic"
            turn.finish(200)
            await send(client, turn)
        for _ in range(20):
            response = await client.get(path, params=params)
            response.raise_for_status()
            names = {row["name"] for row in response.json()["data"] if row["traceId"] == trace.hex}
            if {"minhan.chat", "synthetic"} <= names:
                print(f"PASS {URL} synthetic trace_id={trace}")
                return
            await asyncio.sleep(2)
        raise ValueError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--init", action="store_true")
    group.add_argument("--smoke", action="store_true")
    group.add_argument("--read", type=UUID)
    args = parser.parse_args()
    try:
        if args.init:
            init()
            print("Local settings retained. Never share .env.langfuse.")
        else:
            asyncio.run(smoke(args.read))
    except Exception as error:
        print(f"BLOCKED Langfuse {type(error).__name__}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
