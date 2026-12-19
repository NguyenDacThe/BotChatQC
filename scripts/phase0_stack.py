"""Run the pinned RAGFlow release in an isolated Docker Desktop project."""

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path
from typing import Any

TAG = "v1.1.0"
COMMIT = "43ee1ef65c11b15f6979c7a487fed7cc47a3da98"
IMAGE = (
    f"infiniflow/ragflow:{TAG}"
    "@sha256:e469f9b718d006ca22c92cb8dc6e030a60ca59896411c697797c8d09ffd80b47"
)
PROJECT = "vc-ragflow"
SERVICES = frozenset({"ragflow-cpu", "es01", "mysql", "minio", "kvrocks", "nats"})
PRIVATE_VALUES = (
    "ELASTIC_PASSWORD",
    "MYSQL_PASSWORD",
    "MINIO_PASSWORD",
    "REDIS_PASSWORD",
    "ADMIN_DEFAULT_PASSWORD",
)


class StackError(RuntimeError):
    """A fixed diagnostic safe to show in the terminal."""


def command(args: list[str], *, timeout: int = 30, quiet: bool = True) -> str:
    executable = shutil.which(args[0])
    if executable is None:
        raise StackError("missing_executable")
    result = subprocess.run(  # noqa: S603
        [executable, *args[1:]],
        capture_output=quiet,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise StackError(f"{args[0]}_exit_{result.returncode}")
    return result.stdout or ""


def docker(*args: str, timeout: int = 30, quiet: bool = True) -> str:
    return command(["docker", "--context", "desktop-linux", *args], timeout=timeout, quiet=quiet)


def create_runtime_env(path: Path, defaults: Path, port: int) -> None:
    settings = defaults.read_text(encoding="utf-8")
    overrides = {key: secrets.token_hex(24) for key in PRIVATE_VALUES}
    overrides.update(
        {
            "DOC_ENGINE": "elasticsearch",
            "DEVICE": "cpu",
            "RAGFLOW_IMAGE": IMAGE,
            "MEM_LIMIT": str(2 * 1024**3),
            "SVR_WEB_HTTP_PORT": str(port),
        }
    )
    for name, value in overrides.items():
        settings, count = re.subn(rf"(?m)^{name}=.*$", f"{name}={value}", settings)
        if count != 1:
            raise StackError(f"missing_upstream_var_{name.lower()}")
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(settings)


class Stack:
    def __init__(self, vendor: Path) -> None:
        self.vendor = vendor.resolve()
        self.upstream = self.vendor / "docker"
        self.state = self.vendor.parent / "phase0-local"
        self.env = self.state / ".env"
        self.config = self.state / "compose.json"

    def compose(self, *args: str, timeout: int = 30, quiet: bool = True) -> str:
        return docker(
            "compose",
            "-p",
            PROJECT,
            "--env-file",
            str(self.env),
            "-f",
            str(self.config),
            *args,
            timeout=timeout,
            quiet=quiet,
        )

    def prepare(self, port: int) -> None:
        revision = command(["git", "-C", str(self.vendor), "rev-parse", "HEAD"]).strip()
        if revision != COMMIT:
            raise StackError("unexpected_upstream_commit")
        command(["git", "-C", str(self.vendor), "diff", "--quiet", "HEAD", "--", "docker"])
        self.state.mkdir(exist_ok=True)
        if not self.env.exists():
            create_runtime_env(self.env, self.upstream / ".env", port)
        source = docker(
            "compose",
            "-p",
            PROJECT,
            "--project-directory",
            str(self.upstream),
            "--env-file",
            str(self.env),
            "-f",
            str(self.upstream / "docker-compose.yml"),
            "config",
            "--format",
            "json",
            "--no-env-resolution",
        )
        config: dict[str, Any] = json.loads(source)
        if set(config["services"]) != SERVICES:
            raise StackError("unexpected_upstream_service_set")
        for name, service in config["services"].items():
            service.pop("ports", None)
            service.pop("container_name", None)
            if "depends_on" in service:
                service["depends_on"] = {
                    key: value for key, value in service["depends_on"].items() if key in SERVICES
                }
            for entry in service.get("env_file", []):
                if Path(entry["path"]).resolve() == (self.upstream / ".env").resolve():
                    entry["path"] = self.env.as_posix()
            for volume in service.get("volumes", []):
                if volume["target"] == "/ragflow/logs":
                    volume["source"] = (self.state / "ragflow-logs").as_posix()
                if volume["source"] == "/var/run/docker.sock":
                    raise StackError("unexpected_docker_socket")
            if name == "ragflow-cpu":
                dependencies = SERVICES - {"ragflow-cpu"}
                if any(not config["services"][dep].get("healthcheck") for dep in dependencies):
                    raise StackError("missing_dependency_healthcheck")
                service["depends_on"] = {
                    dep: {"condition": "service_healthy", "required": True}
                    for dep in sorted(dependencies)
                }
                service["ports"] = [
                    {
                        "target": 80,
                        "published": str(port),
                        "host_ip": "127.0.0.1",
                        "protocol": "tcp",
                    }
                ]
                if service["image"] != IMAGE:
                    raise StackError("unexpected_ragflow_image")
        if any(
            v.get("external") or not v["name"].startswith(f"{PROJECT}_")
            for v in config.get("volumes", {}).values()
        ):
            raise StackError("unexpected_volume_scope")
        temp = self.config.with_suffix(".tmp")
        temp.write_text(json.dumps(config, indent=2), encoding="utf-8")
        os.replace(temp, self.config)
        self.compose("config", "--quiet")
        print(f"PASS: Compose {PROJECT}, {len(SERVICES)} pinned services, 127.0.0.1:{port} only.")

    def verify_project(self) -> None:
        model = json.loads(self.compose("config", "--format", "json", "--no-env-resolution"))
        if model["name"] != PROJECT or set(model["services"]) != SERVICES:
            raise StackError("unexpected_compose_project")
        for name, service in model["services"].items():
            ports = service.get("ports", [])
            if name == "ragflow-cpu":
                if (
                    len(ports) != 1
                    or ports[0]["host_ip"] != "127.0.0.1"
                    or ports[0]["target"] != 80
                    or service["image"] != IMAGE
                ):
                    raise StackError("unexpected_ragflow_binding")
            elif ports:
                raise StackError("published_dependency_port")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "pull", "start", "stop", "status"])
    parser.add_argument("--vendor", type=Path, required=True)
    parser.add_argument(
        "--port", type=int, default=8088, choices=range(1024, 65536), metavar="PORT"
    )
    args = parser.parse_args()
    stack = Stack(args.vendor)
    try:
        if args.action == "prepare":
            stack.prepare(args.port)
        else:
            stack.verify_project()
            if args.action == "pull":
                stack.compose("pull", "--quiet", timeout=420)
            elif args.action == "start":
                stack.compose("up", "-d", "--wait", "--wait-timeout", "150", timeout=180)
            elif args.action == "stop":
                stack.compose("stop", "--timeout", "30", timeout=65)
            else:
                print(stack.compose("ps", "--all"), end="")
            print(f"PASS: {args.action} for {PROJECT}")
    except (StackError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"BLOCKED: {error if isinstance(error, StackError) else type(error).__name__}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
