"""Command-line interface."""
from __future__ import annotations

import argparse
import sys
from decimal import Decimal, InvalidOperation

from ledger.models import CATEGORIES, Expense, ValidationError
from ledger.report import render_list, render_report
from ledger.storage import Store


def _amount(s: str) -> Decimal:
    try:
        return Decimal(s)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {s}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ledger")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="record an expense")
    a.add_argument("amount", type=_amount)
    a.add_argument("category", choices=CATEGORIES)
    a.add_argument("note", nargs="?", default="")
    a.add_argument("--date", dest="day")

    ls = sub.add_parser("list", help="list expenses")
    ls.add_argument("--category", choices=CATEGORIES)
    ls.add_argument("--month", help="YYYY-MM")

    rm = sub.add_parser("rm", help="remove an expense by id")
    rm.add_argument("id")

    r = sub.add_parser("report", help="totals by category")
    r.add_argument("--month", help="YYYY-MM")
    return p


def main(argv: list[str] | None = None, store: Store | None = None) -> int:
    args = build_parser().parse_args(argv)
    store = store or Store()
    try:
        if args.cmd == "add":
            kwargs = {"day": args.day} if args.day else {}
            e = store.add(Expense(args.amount, args.category, args.note, **kwargs))
            print(f"added {e.id}")
        elif args.cmd == "list":
            print(render_list(store.query(args.category, args.month)))
        elif args.cmd == "rm":
            if not store.remove(args.id):
                print(f"no expense with id {args.id}", file=sys.stderr)
                return 1
            print(f"removed {args.id}")
        elif args.cmd == "report":
            title = f"Report {args.month}" if args.month else "Report (all time)"
            print(render_report(store.query(month=args.month), title))
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0
