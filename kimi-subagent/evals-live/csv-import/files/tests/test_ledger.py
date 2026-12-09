import io
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path

from ledger.cli import main
from ledger.models import Expense, ValidationError
from ledger.report import render_report, totals_by_category
from ledger.storage import Store


class LedgerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "ledger.json"
        self.store = Store(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(list(argv), store=self.store)
        return code, buf.getvalue()


class ModelTests(unittest.TestCase):
    def test_rejects_non_positive(self):
        with self.assertRaises(ValidationError):
            Expense(Decimal("0"), "food")

    def test_rejects_unknown_category(self):
        with self.assertRaises(ValidationError):
            Expense(Decimal("1"), "yachts")

    def test_roundtrip(self):
        e = Expense(Decimal("3.20"), "food", "coffee", day="2026-11-02")
        self.assertEqual(Expense.from_dict(e.to_dict()), e)


class StoreTests(LedgerTestCase):
    def test_persists(self):
        self.store.add(Expense(Decimal("5"), "fun", day="2026-11-01"))
        self.assertEqual(len(Store(self.path).expenses), 1)

    def test_query_month(self):
        self.store.add(Expense(Decimal("5"), "fun", day="2026-10-31"))
        self.store.add(Expense(Decimal("7"), "fun", day="2026-11-01"))
        self.assertEqual([e.amount for e in self.store.query(month="2026-11")], [Decimal("7")])


class ReportTests(unittest.TestCase):
    def test_totals_sorted_desc(self):
        ex = [Expense(Decimal("1"), "food"), Expense(Decimal("9"), "housing"), Expense(Decimal("2"), "food")]
        self.assertEqual(list(totals_by_category(ex)), ["housing", "food"])

    def test_render_contains_total(self):
        out = render_report([Expense(Decimal("1.5"), "food")], "R")
        self.assertIn("total", out)
        self.assertIn("1.50", out)


class CliTests(LedgerTestCase):
    def test_add_and_report(self):
        self.assertEqual(self.run_cli("add", "12.5", "food", "lunch", "--date", "2026-11-03")[0], 0)
        code, out = self.run_cli("report", "--month", "2026-11")
        self.assertEqual(code, 0)
        self.assertIn("12.50", out)


if __name__ == "__main__":
    unittest.main()
