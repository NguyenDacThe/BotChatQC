from datetime import date
from decimal import Decimal
from ipaddress import ip_address
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

RAGFLOW_TAG = "v1.1.0"
DEFAULT_DATASET = Path("data/local/MinhAn_Dataset_v2")
TEST_DATABASE_NAME = "vibecoding_test"
MODEL_ID = r"^[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,127}$"


def loopback(host: str | None) -> bool:
    try:
        return bool(host and ip_address(host).is_loopback)
    except ValueError:
        return False


def local_database(value: str) -> bool:
    try:
        url = make_url(value)
        return (
            url.drivername == "postgresql+asyncpg"
            and loopback(url.host)
            and bool(url.database)
            and (url.port is None or 1 <= url.port <= 65535)
            and not url.query
        )
    except (ArgumentError, ValueError):
        return False


def isolated_test_database(value: str, app: str | None = None) -> bool:
    if not local_database(value) or (app is not None and not local_database(app)):
        return False
    url = make_url(value)
    return (
        url.database == TEST_DATABASE_NAME
        and url.port is not None
        and (app is None or url.port != (make_url(app).port or 5432))
    )


def http_url(value: str, *, local: bool = False, reference: bool = False) -> bool:
    if any(char.isspace() or ord(char) < 32 for char in value):
        return False
    try:
        url = urlsplit(value)
        return (
            url.scheme in {"http", "https"}
            and bool(url.hostname)
            and (not local or (loopback(url.hostname) and url.path in {"", "/"}))
            and (url.port is None or url.port > 0)
            and not any((url.username, url.password))
            and (reference or not (url.query or url.fragment))
        )
    except ValueError:
        return False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8-sig",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    app_env: Literal["dev", "test"] = "dev"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: SecretStr | None = Field(default=None, repr=False, exclude=True)
    test_database_url: SecretStr | None = Field(
        default=None,
        repr=False,
        exclude=True,
        validation_alias=AliasChoices("TEST_DATABASE_URL", "VC_TEST_DATABASE_URL"),
    )
    ragflow_base_url: str = Field(default="http://127.0.0.1:8088", repr=False)
    ragflow_health_path: str = Field(
        default="/api/v1/system/healthz", pattern=r"^/api/v1/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*$"
    )
    ragflow_api_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    expected_ragflow_tag: str = Field(default=RAGFLOW_TAG, pattern=r"^v[0-9]+\.[0-9]+\.[0-9]+$")
    dataset_root: Path = Field(default=DEFAULT_DATASET, repr=False)
    llm_base_url: str | None = Field(default=None, repr=False)
    llm_api_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    llm_model: str | None = Field(default=None, pattern=MODEL_ID)
    embedding_model: str | None = Field(default=None, pattern=MODEL_ID)
    embedding_dimension: int = Field(default=1536, ge=1, le=4096)
    judge_base_url: str | None = Field(default=None, repr=False)
    judge_api_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    judge_model: str | None = Field(default=None, pattern=MODEL_ID)
    approved_kb_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    approved_pilot_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    call_reserve_usd: Decimal = Field(default=Decimal("0"), ge=0, allow_inf_nan=False)
    budget_run_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,40}$")
    live_enabled: bool = False
    langfuse_enabled: bool = False
    request_timeout_seconds: float = Field(default=30, gt=0, le=60)
    dependency_timeout_seconds: float = Field(default=5, gt=0, le=15)
    max_concurrency: int = Field(default=2, ge=1, le=8)
    max_attempts: int = Field(default=1, ge=1, le=4)
    max_context_chars: int = Field(default=12000, ge=1, le=48000)
    max_input_tokens: int = Field(default=6000, ge=1, le=32000)
    max_completion_tokens: int = Field(default=800, ge=1, le=4096)
    hard_budget_usd: Decimal = Field(default=Decimal("0"), ge=0, allow_inf_nan=False)
    session_ttl_seconds: int = Field(default=1800, ge=60, le=3600)
    profile_id: str = Field(default="minhan-v2-offline", pattern=r"^[a-zA-Z0-9_-]{1,40}$")
    policy_as_of: date = date(2026, 12, 19)

    @model_validator(mode="after")
    def validate_boundary(self) -> Self:
        if not loopback(self.app_host) or not http_url(self.ragflow_base_url, local=True):
            raise ValueError("APP_HOST and RAGFLOW_BASE_URL must use loopback addresses")
        if self.database_url and not local_database(self.database_url.get_secret_value()):
            raise ValueError("DATABASE_URL must use a local PostgreSQL asyncpg connection")
        if self.test_database_url and not isolated_test_database(
            self.test_database_url.get_secret_value(),
            self.database_url.get_secret_value() if self.database_url else None,
        ):
            raise ValueError(
                "TEST_DATABASE_URL requires the dedicated loopback test database and port"
            )
        if self.llm_base_url and not http_url(self.llm_base_url):
            raise ValueError("LLM_BASE_URL must be a valid HTTP(S) URL")
        if self.embedding_model == "text-embedding-3-small" and self.embedding_dimension != 1536:
            raise ValueError("the approved embedding profile has dimension 1536")
        if self.dependency_timeout_seconds > self.request_timeout_seconds:
            raise ValueError("dependency timeout exceeds request deadline")
        if any((self.judge_base_url, self.judge_api_key, self.judge_model)) and not (
            self.judge_base_url
            and http_url(self.judge_base_url)
            and self.judge_api_key
            and self.judge_model
        ):
            raise ValueError("judge configuration must be provided together")
        if self.live_enabled and (
            self.app_env == "test"
            or self.expected_ragflow_tag != RAGFLOW_TAG
            or self.database_url is None
            or not self.ragflow_api_key
            or not self.dataset_root.is_dir()
            or self.hard_budget_usd <= 0
            or not self.embedding_model
            or not (
                self.llm_base_url
                and http_url(self.llm_base_url)
                and self.llm_api_key
                and self.llm_model
            )
        ):
            raise ValueError(
                "live configuration requires local dependencies, model and positive budget"
            )
        return self


class IsolatedSettings(Settings):
    """Explicit inputs only for fixture tests and synthetic smoke."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)
