import argparse
import asyncio

import httpx

from vibecoding.config import IsolatedSettings
from vibecoding.evaluation import SmokeCase, SmokeReport
from vibecoding.main import create_app


async def smoke() -> SmokeReport:
    app = create_app(IsolatedSettings(app_env="test", database_url=None, live_enabled=False))
    cases = (
        ("liveness", "GET", "/health", 200),
        ("readiness", "GET", "/ready", 503),
        ("chat_requires_auth", "POST", "/api/v1/chat", 401),
        ("source_requires_auth", "GET", "/api/v1/documents/SYNTHETIC/source", 401),
    )
    results = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for case_id, method, path, expected in cases:
            response = await client.request(
                method, path, json={"question": "Câu hỏi thử."} if method == "POST" else None
            )
            results.append(
                SmokeCase(
                    case_id=case_id,
                    observed_http_status=response.status_code,
                    expected_http_status=expected,
                )
            )
    passed = sum(case.observed_http_status == case.expected_http_status for case in results)
    return SmokeReport(
        planned=len(cases),
        executed=len(results),
        passed=passed,
        failed=len(results) - passed,
        missing=len(cases) - len(results),
        case_results=results,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the P1 synthetic smoke suite inside the process."
    )
    parser.add_argument("--mode", choices=["smoke"], default="smoke")
    parser.parse_args()
    report = asyncio.run(smoke())
    print(report.model_dump_json(indent=2))
    return int(report.failed > 0 or report.missing > 0)


if __name__ == "__main__":
    raise SystemExit(main())
