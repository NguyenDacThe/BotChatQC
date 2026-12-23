"""Operate only the BotChatQC app or integration-test PostgreSQL Compose project."""

import argparse
import os
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from minhan.config import TEST_DATABASE_NAME


@dataclass(frozen=True)
class Target:
    project: str
    database: str
    port: int

    @property
    def env_file(self) -> Path:
        return Path("artifacts/local/db") / f".env.{self.project}"


APP = Target("vc-policy-app", "vibecoding", 55432)
TEST = Target("vc-policy-test", TEST_DATABASE_NAME, 55433)


def password_for(target: Target) -> str:
    path = target.env_file
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(f"APP_DB_PASSWORD={secrets.token_hex(24)}\n")
    except FileExistsError:
        pass
    match = re.fullmatch(r"APP_DB_PASSWORD=([0-9a-f]{48})\n?", path.read_text(encoding="utf-8"))
    if match is None:
        raise ValueError("invalid local database credential file")
    return match[1]


def local_dsn(target: Target) -> str:
    return f"postgresql+asyncpg://vibecoding:{password_for(target)}@127.0.0.1:{target.port}/{target.database}"


def run(action: str, target: Target) -> int:
    dsn = local_dsn(target)
    env = os.environ.copy()
    if action in {"start", "stop", "status", "config"}:
        executable = shutil.which("docker")
        if executable is None:
            raise ValueError("docker not installed")
        env.update(APP_DB_NAME=target.database, APP_DB_PORT=str(target.port))
        for name in ("APP_DB_PASSWORD", "COMPOSE_FILE", "DOCKER_HOST", "DOCKER_CONTEXT"):
            env.pop(name, None)
        args = [
            executable,
            "--context",
            "desktop-linux",
            "compose",
            "-p",
            target.project,
            "--env-file",
            str(target.env_file),
            "-f",
            "compose.app.yml",
        ]
        operation = {
            "start": ["up", "-d", "--wait", "--wait-timeout", "60"],
            "stop": ["stop", "--timeout", "20", "postgres"],
            "status": ["ps", "--all"],
            "config": ["config", "--quiet"],
        }[action]
        return subprocess.run([*args, *operation], env=env, check=False, timeout=100).returncode  # noqa: S603

    if action != "serve":
        env["LIVE_ENABLED"] = "false"
    if action == "test":
        env["TEST_DATABASE_URL"] = dsn
        env["VC_REQUIRE_TEST_DB"] = "1"
        command = ["pytest", "-m", "not live", "--junitxml=artifacts/local/minhan-v2/offline.xml"]
        Path("artifacts/local/minhan-v2").mkdir(parents=True, exist_ok=True)
    else:
        env["DATABASE_URL"] = dsn
        command = ["alembic", "upgrade", "head"] if action == "migrate" else ["minhan"]
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", *command],
        env=env,
        check=False,
        timeout=None if action == "serve" else 180,
    ).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["start", "stop", "status", "config", "migrate", "serve", "test"]
    )
    parser.add_argument("--test", action="store_true", help="Use the isolated test database.")
    args = parser.parse_args()
    if args.test and args.action in {"migrate", "serve"}:
        parser.error("Use the integration tests to migrate the test database.")
    if args.action == "test" and not args.test:
        parser.error("The test command requires --test.")
    try:
        return run(args.action, TEST if args.test else APP)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"BLOCKED: database {args.action} ({type(error).__name__})")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
