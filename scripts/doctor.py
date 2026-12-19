import argparse
import asyncio
import json

from pydantic import ValidationError

from vibecoding.config import Settings
from vibecoding.db import engine_for
from vibecoding.readiness import probe_database, probe_ragflow


async def live_probes(settings: Settings) -> tuple[str, str]:
    engine = engine_for(settings) if settings.database_url else None
    try:
        db, ragflow = await asyncio.gather(
            probe_database(settings, engine), probe_ragflow(settings)
        )
        return db, ragflow
    finally:
        if engine is not None:
            await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Report local readiness without model calls.")
    parser.add_argument(
        "--live", action="store_true", help="Probe local DB and configured RAGFlow health."
    )
    args = parser.parse_args()
    try:
        settings = Settings()
    except ValidationError:
        print('{"status":"BLOCKED","code":"invalid_settings"}')
        return 2
    db = ragflow = "NOT_RUN"
    if args.live:
        db, ragflow = asyncio.run(live_probes(settings))
    print(
        json.dumps(
            {
                "mode": "local_probes" if args.live else "offline",
                "dataset_path_exists": settings.dataset_root.is_dir(),
                "database_configured": settings.database_url is not None,
                "database_probe": db,
                "ragflow_health_probe": ragflow,
                "ragflow_contract": "NOT_RUN",
                "llm": "DISABLED_P1",
                "live_requested": settings.live_enabled,
            }
        )
    )
    return 1 if args.live and (db, ragflow) != ("PASS", "PASS") else 0


if __name__ == "__main__":
    raise SystemExit(main())
