"""Aggregations and text rendering."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from ledger.models import Expense


def totals_by_category(expenses: list[Expense]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for e in expenses:
        totals[e.category] += e.amount
    return dict(sorted(totals.items(), key=lambda kv: kv[1], reverse=True))


def grand_total(expenses: list[Expense]) -> Decimal:
    return sum((e.amount for e in expenses), Decimal("0"))


def render_report(expenses: list[Expense], title: str = "Report") -> str:
    lines = [title, "=" * len(title)]
    totals = totals_by_category(expenses)
    if not totals:
        lines.append("(no expenses)")
        return "\n".join(lines)
    width = max(len(c) for c in totals)
    for cat, amount in totals.items():
        lines.append(f"{cat.ljust(width)}  {amount:>10.2f}")
    lines.append("-" * (width + 12))
    lines.append(f"{'total'.ljust(width)}  {grand_total(expenses):>10.2f}")
    return "\n".join(lines)


def render_list(expenses: list[Expense]) -> str:
    if not expenses:
        return "(no expenses)"
    return "\n".join(f"{e.id}  {e.day.isoformat()}  {e.category:<10} {e.amount:>9.2f}  {e.note}" for e in expenses)
