# ledger

Tiny personal expense tracker.

    python3 -m ledger add 12.50 food "lunch" --date 2026-11-03
    python3 -m ledger list --category food
    python3 -m ledger report --month 2026-11

Data is stored in `ledger.json` in the current directory (override with `LEDGER_FILE`).
Run tests with `python3 -m unittest discover -s tests`.
