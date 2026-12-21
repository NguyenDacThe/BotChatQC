import csv
import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from minhan.config import Settings
from minhan.domain import BUCKETS, PERSONAS, AclRule, Principal, build_scope
from minhan.manifest import MANAGEMENT, MANIFEST, ManifestError, validate
from scripts import seed_personas, validate_manifest
from tests.helpers import AS_OF, record

pytestmark = [pytest.mark.unit, pytest.mark.security]

# Independent transcription of SRS 0.1 §2.2, deliberately not derived from config.
ORACLE = {
    "G-ALL": "12345678",
    "G-NS": "127",
    "G-NS-QL": "27",
    "G-TC": "347",
    "G-TC-QL": "47",
    "G-IT": "567",
    "G-BGD": "7",
    "G-LOCK": "",
}


def test_srs_groups() -> None:
    assert set(PERSONAS) == {f"P-0{i}" for i in range(1, 9)}
    assert BUCKETS == {g: {f"P-0{i}" for i in audience} for g, audience in ORACLE.items()}


@pytest.fixture(scope="module")
def root() -> Path:
    path = Settings().dataset_root
    if not path.exists():
        pytest.skip("BLOCKED: local dataset v2 not supplied")
    return path


def test_real_v2_matrix_at_scope_builder(root: Path) -> None:
    corpus = validate(root)
    with (root / MANAGEMENT / "document_persona_matrix.csv").open(
        encoding="utf-8-sig", newline=""
    ) as stream:
        matrix = {row["record_id"]: row for row in csv.DictReader(stream)}
    observations = {True: 0, False: 0}
    for persona in PERSONAS:
        principal = Principal(uuid4(), persona)
        for doc in corpus.documents:
            # Exercise each explicit grant independently from publication state.
            entry = replace(
                record(doc.doc_id, principal=principal, bucket=doc.bucket),
                rule=AclRule(doc.doc_id, persona, persona in doc.allowed, 1),
            )
            expected = persona[-1] in ORACLE[doc.bucket]
            assert expected == (matrix[doc.record_id][persona] == "1") == (persona in doc.allowed)
            assert (build_scope(principal, 1, AS_OF, (entry,)) is not None) == expected
            assert build_scope(principal, 1, AS_OF, (replace(entry, rule=None),)) is None
            if not expected:
                assert entry.rule
                assert (
                    build_scope(
                        principal,
                        1,
                        AS_OF,
                        (replace(entry, rule=replace(entry.rule, allowed=True)),),
                    )
                    is None
                )
            observations[expected] += 1
    assert observations == {True: 251, False: 133}
    assert len({d.doc_id for d in corpus.documents}) == 46


@pytest.mark.parametrize(
    ("filename", "old", "new"),
    [
        (MANIFEST, "G-ALL", "G-INVALID"),
        (MANIFEST, "TL-001@1.0", "TL-001@9.0"),
        (MANIFEST, "TL-001@1.0", "TL-002@1.0"),
        (MANIFEST, "01_Kho_tri_thuc", "../escape"),
        (MANIFEST, "3e6b3c4f", "deadbeef"),
        ("personas.csv", "P-08", "UNKNOWN"),
        ("document_persona_matrix.csv", "G-LOCK,0", "G-LOCK,1"),
        ("legal_sources.csv", "https://", "http://invalid/"),
        ("acl_policy_draft.json", "deny", "allow"),
        ("multi_source_design.csv", "P-03", "P-08"),
        (MANIFEST, "DENY_ALL_PENDING_REVIEW", "ACTIVE"),
    ],
)
def test_tampered_catalog(root: Path, tmp_path: Path, filename: str, old: str, new: str) -> None:
    shutil.copytree(root / MANAGEMENT, tmp_path / MANAGEMENT)
    path = tmp_path / MANAGEMENT / filename
    original = path.read_bytes()
    assert old.encode() in original
    path.write_bytes(original.replace(old.encode(), new.encode(), 1))
    # Copy exactly the manifest corpus, outside any database or service.
    shutil.copytree(root / "01_Kho_tri_thuc", tmp_path / "01_Kho_tri_thuc")
    with pytest.raises(ManifestError) as failure:
        validate(tmp_path)
    assert str(failure.value) != "missing_input"


def test_dry_run_no_write(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("dry-run attempted DB access or write")

    monkeypatch.setattr(seed_personas, "engine_for", forbidden)
    monkeypatch.setattr(Path, "write_text", forbidden)
    monkeypatch.setattr(Path, "write_bytes", forbidden)
    monkeypatch.setattr(sys, "argv", ["seed_personas", "--dry-run", "--root", str(root)])
    assert seed_personas.main() == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["logical_acl"], summary["versions"], summary["mode"]) == (368, 48, "dry-run")
    monkeypatch.setattr(sys, "argv", ["validate_manifest", "--emit-acl", "--root", str(root)])
    assert validate_manifest.main() == 0
    config = json.loads(capsys.readouterr().out)
    assert config["activation_default"] == "deny" and len(config["records"]) == 48
    for item in config["records"].values():
        assert item["allow"] == [f"P-0{i}" for i in ORACLE[item["group"]]]
