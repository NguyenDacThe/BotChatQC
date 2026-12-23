from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from minhan.config import IsolatedSettings
from minhan.domain import AuthorizedScope, ServiceError, build_scope
from minhan.llm import Candidate
from minhan.main import ChatRequest, create_app
from minhan.manifest import ManifestError, check_source, validate
from tests.helpers import AS_OF, USER, record

pytestmark = pytest.mark.unit


def test_settings_default_redaction_and_live_gates(tmp_path: Path) -> None:
    settings = IsolatedSettings(ragflow_api_key=SecretStr("redaction-canary"))
    assert not settings.live_enabled
    assert "redaction-canary" not in repr(settings)
    assert "ragflow_api_key" not in settings.model_dump()
    with pytest.raises(ValidationError):
        IsolatedSettings(live_enabled=True, dataset_root=tmp_path)
    with pytest.raises(ValidationError):
        IsolatedSettings(app_host="0.0.0.0")  # noqa: S104
    with pytest.raises(ValidationError):
        IsolatedSettings(ragflow_base_url="http://192.0.2.1")
    with pytest.raises(ValueError):
        from tests.helpers import FixtureRepo

        create_app(settings, repository=FixtureRepo())


@pytest.mark.parametrize("extra", ["role", "document_ids", "dataset_ids", "as_of"])
def test_chat_rejects_authority_fields(extra: str) -> None:
    with pytest.raises(ValidationError):
        ChatRequest.model_validate(
            {"question": "Giao nhận?", "persona": "P-01", "session_id": "0" * 36, extra: "test"}
        )


def test_question_preserves_diacritics_dates_units_negation() -> None:
    value = "Điều 2 không áp dụng 5 ngày vào 19/12/2026?"
    assert ChatRequest(persona="P-01", session_id="0" * 36, question=value).question == value
    with pytest.raises(ValidationError):
        ChatRequest(persona="P-01", session_id="0" * 36, question="   ")


@pytest.mark.parametrize(
    "reason",
    [
        "inactive_doc",
        "inactive_version",
        "wrong_version",
        "future",
        "expired",
        "missing_rule",
        "deny",
        "old_epoch",
        "other_persona",
        "wrong_rule_doc",
        "missing_map",
        "inactive_map",
        "wrong_mapping_version",
        "wrong_mapping_doc",
        "blank_dataset",
        "blank_doc",
        "wrong_bucket",
    ],
)
def test_acl_default_deny(reason: str) -> None:
    entry = record()
    doc, version, rule, mapping = entry.document, entry.version, entry.rule, entry.mapping
    assert rule is not None and mapping is not None
    replacements = {
        "inactive_doc": replace(entry, document=replace(doc, active=False)),
        "inactive_version": replace(entry, version=replace(version, active=False)),
        "wrong_version": replace(entry, document=replace(doc, current_version_id=None)),
        "future": replace(
            entry, version=replace(version, effective_from=AS_OF + timedelta(days=1))
        ),
        "expired": replace(entry, version=replace(version, effective_to=AS_OF)),
        "missing_rule": replace(entry, rule=None),
        "deny": replace(entry, rule=replace(rule, allowed=False)),
        "old_epoch": replace(entry, rule=replace(rule, epoch=0)),
        "other_persona": replace(entry, rule=replace(rule, persona_id="P-07")),
        "wrong_rule_doc": replace(entry, rule=replace(rule, logical_id="SYN-02")),
        "missing_map": replace(entry, mapping=None),
        "inactive_map": replace(entry, mapping=replace(mapping, active=False)),
        "wrong_mapping_version": replace(entry, mapping=replace(mapping, version_id=USER.user_id)),
        "wrong_mapping_doc": replace(entry, mapping=replace(mapping, logical_id="SYN-02")),
        "blank_dataset": replace(entry, mapping=replace(mapping, dataset_id=" ")),
        "blank_doc": replace(entry, mapping=replace(mapping, document_id=" ")),
        "wrong_bucket": replace(entry, mapping=replace(mapping, bucket="G-BGD")),
    }
    assert build_scope(USER, 1, AS_OF, (replacements[reason],)) is None


def test_scope_requires_principal_ids_and_explicit_mapping() -> None:
    entry = record()
    assert build_scope(USER, 1, AS_OF, (entry,)) is not None
    assert build_scope(replace(USER, active=False), 1, AS_OF, (entry,)) is None
    assert build_scope(replace(USER, persona_id="unknown"), 1, AS_OF, (entry,)) is None
    assert build_scope(USER, 0, AS_OF, (entry,)) is None
    assert build_scope(USER, 1, AS_OF, ()) is None
    assert build_scope(USER, 1, AS_OF, (record(bucket="G-BGD"),)) is None
    with pytest.raises(ServiceError):
        AuthorizedScope(USER, 1, AS_OF, ())
    with pytest.raises(ServiceError):
        build_scope(USER, 1, AS_OF, (entry, entry))


@pytest.mark.parametrize(
    "value",
    [
        {"status": "answered", "claims": []},
        {"status": "answered", "claims": [{"text": "x", "evidence_ids": ["a", "a"]}]},
        {"status": "not_found", "claims": [{"text": "x", "evidence_ids": ["a"]}]},
        {"status": "not_found", "claims": [], "citations": ["x"]},
    ],
)
def test_strict_claim_contract(value: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Candidate.model_validate(value)


def test_manifest_synthetic_checksum_format_and_missing(tmp_path: Path) -> None:
    import hashlib
    from pathlib import PurePosixPath

    relative = PurePosixPath("01_Kho_tri_thuc/synthetic.pdf")
    path = tmp_path / relative
    path.parent.mkdir()
    content = b"%PDF-1.7\nsynthetic\n"
    path.write_bytes(content)
    check_source(tmp_path, relative, hashlib.sha256(content).hexdigest(), len(content))
    with pytest.raises(ManifestError, match="source_integrity"):
        check_source(tmp_path, relative, "0" * 64, len(content))
    with pytest.raises(ManifestError, match="unsafe_path"):
        check_source(tmp_path, PurePosixPath("../synthetic.pdf"), "0" * 64, len(content))
    with pytest.raises(ManifestError, match="missing_input"):
        validate(tmp_path)


def test_local_sensitive_paths_are_ignored() -> None:
    import shutil
    import subprocess

    git = shutil.which("git")
    assert git is not None
    paths = [
        ".env",
        ".env.dev",
        "data/local/corpus.pdf",
        "vendor/ragflow/private",
        "artifacts/local/test_accounts.csv",
        "evaluation/holdout/cases.jsonl",
        "evaluation/holdout/README.md",
        "AGENTS.md",
        "docs/PLAN_DEV.md",
        "docs/source/mentor.docx",
        ".bootstrap/context/AGENTS.md",
        "future/notes.MD",
        "future/rules.markdown",
        "evaluation/dev/draft_gold.csv",
    ]
    result = subprocess.run(  # noqa: S603
        [git, "check-ignore", "--", *paths], capture_output=True, text=True, check=True
    )
    assert set(result.stdout.splitlines()) == set(paths)
    example = subprocess.run(  # noqa: S603
        [git, "check-ignore", "--", ".env.example", "src/minhan/personas.csv"], check=False
    )
    assert example.returncode == 1
