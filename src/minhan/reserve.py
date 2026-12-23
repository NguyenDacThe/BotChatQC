"""Reserve the worst-case cost before dispatch, even across processes and restarts."""

import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from minhan.config import Settings
from minhan.domain import ErrorCode, ServiceError

LEDGER = Path(__file__).resolve().parents[2] / "artifacts/local/budgets"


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
        cap = settings.hard_budget_usd
        spent = sum(Decimal(p.read_text()) for p in root.glob("*/*.slot"))
        for amount, ceiling in db.execute("SELECT amount, cap FROM reservations"):
            spent += Decimal(amount)
            cap = min(cap, Decimal(ceiling))
        if spent + cost > cap:
            raise ServiceError(ErrorCode.UNAVAILABLE)
        if not check_only:
            db.execute(
                "INSERT INTO reservations VALUES (?, ?, ?)",
                (settings.budget_run_id, str(cost), str(cap)),
            )
