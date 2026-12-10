"""Domain objects."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
import uuid

CATEGORIES = ("food", "transport", "housing", "fun", "health", "other")


class ValidationError(ValueError):
    pass


@dataclass
class Expense:
    amount: Decimal
    category: str
    note: str = ""
    day: date = field(default_factory=date.today)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def __post_init__(self) -> None:
        if not isinstance(self.amount, Decimal):
            self.amount = Decimal(str(self.amount))
        if self.amount <= 0:
            raise ValidationError(f"amount must be positive, got {self.amount}")
        if self.category not in CATEGORIES:
            raise ValidationError(f"unknown category {self.category!r}; expected one of {', '.join(CATEGORIES)}")
        if isinstance(self.day, str):
            self.day = date.fromisoformat(self.day)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["amount"] = str(self.amount)
        d["day"] = self.day.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Expense":
        return cls(amount=Decimal(d["amount"]), category=d["category"], note=d.get("note", ""),
                   day=date.fromisoformat(d["day"]), id=d["id"])
