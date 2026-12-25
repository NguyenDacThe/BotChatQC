"""Local-only setup and synthetic OTLP/readback probe. Never uses a model."""

import argparse
import asyncio
import os
import secrets
import stat
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

from minhan.observability import ENV, URL, Turn, local_client, send


def _private_windows(path: Path) -> None:
    # Apply and read back a protected DACL before writing any secret bytes.
    script = r"""
    $ErrorActionPreference = 'Stop'
    $path = $env:MINHAN_LF_FILE
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $item = Get-Item -LiteralPath $path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { exit 1 }
    $acl = Get-Acl -LiteralPath $path
    if ($acl.GetOwner($sid.GetType()) -ne $sid) { exit 1 }
    $acl = [Security.AccessControl.FileSecurity]::new()
    $acl.SetAccessRuleProtection($true,$false)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','Allow'))
    [IO.File]::SetAccessControl($path,$acl)
    $check = Get-Acl -LiteralPath $path
    $rules = @($check.GetAccessRules($true,$true,$sid.GetType()))
    if (!$check.AreAccessRulesProtected -or $rules.Count -ne 1 -or
        $rules[0].IdentityReference -ne $sid -or $rules[0].AccessControlType -ne 'Allow' -or
        $rules[0].FileSystemRights -ne 'FullControl') { exit 1 }
    """
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run(  # noqa: S603
        [str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "MINHAN_LF_FILE": str(path.absolute())},
        check=True,
        timeout=10,
        capture_output=True,
    )


def init() -> None:
    flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(ENV, flags | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
    except FileExistsError:
        if not stat.S_ISREG(ENV.lstat().st_mode) or ENV.is_symlink():
            raise ValueError("invalid configuration") from None
        fd = os.open(ENV, flags)
        created = False
    with os.fdopen(fd, "w", encoding="ascii") as out:
        info = os.fstat(fd)
        if info.st_nlink != 1 or not os.path.samestat(info, ENV.lstat()):
            raise ValueError("invalid configuration") from None
        if sys.platform == "win32":
            _private_windows(ENV)
        else:
            if info.st_uid != os.geteuid():
                raise ValueError("invalid owner")
            os.fchmod(fd, 0o600)
            if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
                raise ValueError("invalid permissions")
        if not os.path.samestat(info, ENV.lstat()):
            raise ValueError("configuration changed")
        if not created:
            return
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
