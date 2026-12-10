"""JSON file persistence."""
from __future__ import annotations

import json
import os
from pathlib import Path

from ledger.models import Expense

SCHEMA_VERSION = 1


def default_path() -> Path:
    return Path(os.environ.get("LEDGER_FILE", "ledger.json"))


class Store:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else default_path()
        self.expenses: list[Expense] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        raw = json.loads(self.path.read_text())
        if raw.get("version") != SCHEMA_VERSION:
            raise RuntimeError(f"unsupported ledger file version {raw.get('version')}")
        self.expenses = [Expense.from_dict(e) for e in raw.get("expenses", [])]

    def save(self) -> None:
        data = {"version": SCHEMA_VERSION, "expenses": [e.to_dict() for e in self.expenses]}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(self.path)

    def add(self, expense: Expense) -> Expense:
        self.expenses.append(expense)
        self.save()
        return expense

    def remove(self, expense_id: str) -> bool:
        before = len(self.expenses)
        self.expenses = [e for e in self.expenses if e.id != expense_id]
        if len(self.expenses) != before:
            self.save()
            return True
        return False

    def query(self, category: str | None = None, month: str | None = None) -> list[Expense]:
        out = self.expenses
        if category:
            out = [e for e in out if e.category == category]
        if month:
            out = [e for e in out if e.day.strftime("%Y-%m") == month]
        return sorted(out, key=lambda e: (e.day, e.id))
