import ast
import importlib
import shutil
import subprocess
from pathlib import Path
from pkgutil import walk_packages

import pytest

import minhan
from minhan import domain

pytestmark = pytest.mark.unit


def test_import_installed_backend_foundation() -> None:
    modules = {item.name for item in walk_packages(minhan.__path__, "minhan.")}
    assert {"minhan.main", "minhan.db", "minhan.ragflow", "minhan.llm"} <= modules
    for name in sorted(modules):
        importlib.import_module(name)


def test_domain_imports_only_standard_library() -> None:
    import sys

    source = Path(domain.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name.split(".")[0] in sys.stdlib_module_names for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and (node.module or "").split(".")[0] in sys.stdlib_module_names


def test_git_hygiene_foundation() -> None:
    git = shutil.which("git")
    assert git is not None
    private = [
        ".env",
        ".env.local",
        ".envrc",
        "key.pem",
        "data/local/corpus.pdf",
        "artifacts/local/qc.json",
        ".venv/tool.exe",
        "vendor/ragflow/docker/.env",
        "volumes/database",
        "backups/local.sql",
        "postgres.pgdump",
        "evaluation/holdout/private.jsonl",
        "test_accounts.csv",
        "server.log",
    ]
    ignored = subprocess.check_output(  # noqa: S603
        [git, "check-ignore", "--", *private], text=True
    ).splitlines()
    assert set(ignored) == set(private)
    candidates = subprocess.check_output(  # noqa: S603
        [git, "ls-files", "--cached", "--others", "--exclude-standard", "-z"], text=True
    ).split("\0")
    assert ".env.example" in candidates
    assert not any(name.lower().endswith((".md", ".markdown")) for name in candidates)
    assert not any(name.startswith((".bootstrap/", "docs/source/")) for name in candidates)
    assert not set(private).intersection(candidates)
