import asyncio
import logging
import socket
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from tests.conftest import OfflineNetworkError
from tests.helpers import FixtureRepo
from vibecoding.config import IsolatedSettings, Settings, isolated_test_database
from vibecoding.main import create_app
from vibecoding.security import Account

pytestmark = pytest.mark.security


@pytest.mark.parametrize(
    "values",
    [
        {"app_host": "invalid"},
        {"llm_base_url": "https://invalid host/v1"},
        {"ragflow_base_url": "http://example.invalid"},
        {"request_timeout_seconds": 0},
        {"max_attempts": -1},
        {"max_concurrency": 9},
        {"log_level": "TRACE"},
        {"embedding_model": "text-embedding-3-small", "embedding_dimension": 3072},
        {"llm_model": "bad model"},
        {"live_enabled": True},
    ],
)
def test_settings_reject_bad_or_incomplete_profiles(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        IsolatedSettings.model_validate(values)


def test_settings_precedence_and_phase0_budget_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("APP_PORT", "LIVE_ENABLED", "PHASE0_OPENAI_BUDGET_USD", "HARD_BUDGET_USD"):
        monkeypatch.delenv(name, raising=False)
    assert Settings().app_port == 8000
    (tmp_path / ".env").write_text(
        "APP_PORT=8011\nPHASE0_OPENAI_BUDGET_USD=0.01\n", encoding="utf-8"
    )
    assert Settings().app_port == 8011
    monkeypatch.setenv("APP_PORT", "8012")
    settings = Settings()
    assert settings.app_port == 8012
    assert settings.hard_budget_usd == 0
    assert not settings.live_enabled
    assert IsolatedSettings().app_port == 8000


def test_test_dsn_isolated_from_app() -> None:
    app = "postgresql+asyncpg://app@127.0.0.1:55432/vibecoding"
    assert isolated_test_database("postgresql+asyncpg://test@127.0.0.1:55433/vibecoding_test", app)
    assert not isolated_test_database(app)
    assert not isolated_test_database(
        "postgresql+asyncpg://test@127.0.0.1:55432/vibecoding_test", app
    )
    assert not isolated_test_database("postgresql+asyncpg://test@127.0.0.1/vibecoding_test")
    assert not isolated_test_database("postgresql+asyncpg://test@203.0.113.1:55433/vibecoding_test")


def test_settings_secret_is_redacted() -> None:
    value = "credential-redaction-canary"
    settings = IsolatedSettings(llm_api_key=SecretStr(value))
    assert value not in repr(settings)
    assert value not in settings.model_dump_json()
    with pytest.raises(ValidationError) as caught:
        IsolatedSettings(database_url=SecretStr(f"invalid://user:{value}@invalid/db"))
    assert value not in str(caught.value)
    assert value not in repr(caught.value)


async def test_offline_network_guard_blocks_dns_and_localhost() -> None:
    with pytest.raises(AssertionError, match="offline test profile"):
        await asyncio.get_running_loop().getaddrinfo("api.openai.com", 443)
    with socket.socket() as sock, pytest.raises(AssertionError, match="offline test profile"):
        sock.connect(("127.0.0.1", 8088))
    async with httpx.AsyncClient(trust_env=False) as client:
        with pytest.raises(AssertionError, match="offline test profile"):
            await client.get("https://api.xkiro.com/v1/models")
        with pytest.RaisesGroup(
            pytest.RaisesExc(OfflineNetworkError, match="offline test profile"),
            allow_unwrapped=True,
        ):
            await client.get("http://127.0.0.1:8088/api/v1/system/healthz")


async def test_configured_keys_do_not_trigger_network_or_fake_readiness() -> None:
    settings = IsolatedSettings(
        llm_api_key=SecretStr("fixture-local-key"),
        ragflow_api_key=SecretStr("fixture-ragflow-key"),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(settings)), base_url="http://test"
    ) as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/ready")).status_code == 503


async def test_live_readiness_probes_local_dependencies_without_generation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: set[str] = set()

    async def database(*_args: object) -> str:
        seen.add("database")
        return "PASS"

    async def ragflow(*_args: object) -> str:
        seen.add("ragflow")
        return "PASS"

    monkeypatch.setattr("vibecoding.main.probe_database", database)
    monkeypatch.setattr("vibecoding.main.probe_ragflow", ragflow)
    settings = IsolatedSettings(
        live_enabled=True,
        database_url=SecretStr("postgresql+asyncpg://fixture@127.0.0.1:55432/vibecoding"),
        dataset_root=tmp_path,
        ragflow_api_key=SecretStr("fixture-ragflow-key"),
        llm_base_url="https://api.openai.com/v1",
        llm_api_key=SecretStr("fixture-provider-key"),
        llm_model="gpt-6-luna",
        embedding_model="text-embedding-3-small",
        hard_budget_usd=Decimal("0.01"),
    )
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/health")).status_code == 200
        assert not seen
        assert (await client.get("/ready")).status_code == 503
    assert seen == {"database", "ragflow"}


async def test_runtime_failure_response_and_logs_are_sanitized(
    caplog: pytest.LogCaptureFixture,
) -> None:
    canary = "private-upstream-error-value"

    class FailingRepo(FixtureRepo):
        async def account(self, username: str) -> Account | None:
            raise RuntimeError(canary)

    app = create_app(IsolatedSettings(app_env="test"), repository=FailingRepo())
    with caplog.at_level(logging.INFO, logger="vibecoding.request"):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            answer = await client.post(
                "/api/v1/auth/login", json={"username": "tester", "password": canary}
            )
    assert answer.status_code == 503 and answer.json()["code"] == "unavailable"
    assert answer.headers["X-Request-ID"] in caplog.text
    assert canary not in caplog.text and canary not in answer.text
