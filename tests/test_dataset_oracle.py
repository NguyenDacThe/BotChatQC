import csv
from dataclasses import replace
from uuid import uuid4

import pytest

from tests.helpers import AS_OF, record
from vibecoding.config import Settings
from vibecoding.domain import PERSONAS, AclRule, Principal, build_scope
from vibecoding.manifest import MANAGEMENT, validate

pytestmark = [pytest.mark.unit, pytest.mark.security]


def test_real_v1_matrix_at_scope_builder() -> None:
    root = Settings().dataset_root
    if not root.exists():
        pytest.skip("BLOCKED: local dataset v1 not supplied")
    corpus = validate(root)
    with (root / MANAGEMENT / "document_persona_matrix.csv").open(
        encoding="utf-8-sig", newline=""
    ) as stream:
        matrix = {row["doc_id"]: row for row in csv.DictReader(stream)}
    observations = {True: 0, False: 0}
    for persona in PERSONAS:
        principal = Principal(uuid4(), persona)
        entries = tuple(
            replace(
                record(doc.doc_id, principal=principal, bucket=doc.bucket),
                rule=AclRule(doc.doc_id, persona, persona in doc.allowed, 1),
            )
            for doc in corpus.documents
        )
        scope = build_scope(principal, 1, AS_OF, entries)
        observed = {item.logical_id for item in scope.mappings} if scope else set()
        assert observed == {doc_id for doc_id, row in matrix.items() if row[persona] == "1"}
        observations[True] += len(observed)
        observations[False] += len(entries) - len(observed)
    assert observations == {True: 276, False: 60}
