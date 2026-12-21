from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SmokeCase(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    case_id: str
    observed_http_status: int
    expected_http_status: int


class SmokeReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    split: Literal["synthetic_smoke"] = "synthetic_smoke"
    planned: int
    executed: int
    passed: int
    failed: int
    missing: int
    case_results: list[SmokeCase] = Field(default_factory=list)
    hit_at_5: None = None
    mrr: None = None
    correctness: None = None
    hallucination: None = None
    latency_ms: None = None
    cost_usd: None = None
    judge_agreement: None = None
