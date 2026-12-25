"""Reserve the worst-case cost before dispatch, even across processes and restarts."""

import hashlib
import re
import sqlite3
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

from minhan.config import Settings
from minhan.domain import ErrorCode, ServiceError

LEDGER = Path(__file__).resolve().parents[2] / "artifacts/local/budgets"


def _amount(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except (InvalidOperation, TypeError):
        raise ServiceError(ErrorCode.UNAVAILABLE) from None
    if not amount.is_finite() or amount <= 0:
        raise ServiceError(ErrorCode.UNAVAILABLE)
    return amount


def _ceiling(db: sqlite3.Connection) -> Decimal | None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS amendments (previous TEXT, revised TEXT, receipt TEXT UNIQUE, approved_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    cap = min((_amount(row[0]) for row in db.execute("SELECT cap FROM reservations")), default=None)
    for old, new in db.execute("SELECT previous,revised FROM amendments ORDER BY rowid"):
        if cap != _amount(old) or _amount(new) <= _amount(old):
            raise ServiceError(ErrorCode.UNAVAILABLE)
        cap = Decimal(new)
    return cap


def amend(previous: Decimal, revised: Decimal, receipt: str, root: Path = LEDGER) -> None:
    """Operator only, after explicit owner approval. Record its SHA-256, never a new run."""
    if (
        not re.fullmatch("[a-f0-9]{64}", receipt)
        or not revised.is_finite()
        or not previous.is_finite()
        or not 0 < previous < revised
    ):
        raise ValueError("invalid_amendment")
    if root == LEDGER:
        path = Path(".bootstrap/context/budget") / receipt
        if (
            path.is_symlink()
            or not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != receipt
        ):
            raise ValueError("missing_owner_receipt")
    with (
        closing(
            sqlite3.connect(
                (root.resolve() / "reservations.sqlite3").as_uri() + "?mode=rw", uri=True
            )
        ) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        if (
            _ceiling(db) != previous
            or db.execute("SELECT 1 FROM amendments WHERE receipt=?", (receipt,)).fetchone()
        ):
            raise ValueError("stale_amendment")
        db.execute(
            "INSERT INTO amendments(previous,revised,receipt) VALUES (?,?,?)",
            (str(previous), str(revised), receipt),
        )


def reserve(settings: Settings, root: Path = LEDGER, *, check_only: bool = False) -> None:
    cost = settings.call_reserve_usd
    if not settings.live_enabled or not settings.budget_run_id or cost <= 0:
        raise ServiceError(ErrorCode.UNAVAILABLE)
    if root == LEDGER and cost < Decimal("0.004"):
        raise ServiceError(ErrorCode.UNAVAILABLE)
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "reservations.sqlite3")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS reservations (run TEXT, amount TEXT, cap TEXT)")
        ceiling = _ceiling(db)
        cap = (
            min(settings.hard_budget_usd, ceiling)
            if ceiling is not None
            else settings.hard_budget_usd
        )
        spent = sum(_amount(p.read_text()) for p in root.glob("*/*.slot"))
        for (amount,) in db.execute("SELECT amount FROM reservations"):
            spent += _amount(amount)

        if spent + cost > cap:
            raise ServiceError(ErrorCode.UNAVAILABLE)
        if not check_only:
            db.execute(
                "INSERT INTO reservations VALUES (?, ?, ?)",
                (settings.budget_run_id, str(cost), str(ceiling if ceiling is not None else cap)),
            )
