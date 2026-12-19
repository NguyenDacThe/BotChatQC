import asyncio

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from vibecoding.config import Settings
from vibecoding.db import revision_matches
from vibecoding.domain import ServiceError
from vibecoding.ragflow import check_health, read_json


async def probe_database(settings: Settings, engine: AsyncEngine | None) -> str:
    if engine is None:
        return "BLOCKED_MISSING_DB_URL"
    try:
        async with asyncio.timeout(settings.dependency_timeout_seconds):
            return "PASS" if await revision_matches(engine) else "FAIL_SCHEMA_REVISION"
    except Exception:
        # Driver exceptions can carry connection or SQL diagnostics.
        return "FAIL_DB_PROBE"


async def probe_ragflow(settings: Settings) -> str:
    try:
        async with asyncio.timeout(settings.dependency_timeout_seconds):
            async with (
                httpx.AsyncClient(
                    base_url=settings.ragflow_base_url,
                    timeout=settings.dependency_timeout_seconds,
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                client.stream("GET", settings.ragflow_health_path) as response,
            ):
                check_health(await read_json(response, 32_000))
        return "PASS"
    except ServiceError as error:
        return f"FAIL_{error.code.value.upper()}"
    except (TimeoutError, httpx.HTTPError):
        return "FAIL_HEALTH_PROBE"
