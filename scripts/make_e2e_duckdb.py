"""Create a tiny deterministic DuckDB fixture for the Playwright E2E stack.

The real ``data/runtime/wwi.duckdb`` (32 MB) is produced by
``scripts/import_wwi.py`` from the WWI source data and is **not** committed
(see ``.gitignore``).  CI therefore cannot assume it exists, yet the
``weekly_report`` skill - the workflow the E2E demo pauses for approval -
needs three WWI tables.

This script builds just those tables with 12 weeks of synthetic invoices so
the approval/resume chain runs deterministically in CI and on a fresh clone.
It is *not* a replacement for the real dataset: the numbers are fabricated and
the file is only meant for the E2E stack.

Usage:

    python scripts/make_e2e_duckdb.py            # write if missing
    python scripts/make_e2e_duckdb.py --force    # overwrite
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import duckdb

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "runtime" / "wwi.duckdb"

CUSTOMERS = [
    (1, "Tailspin Toys"),
    (2, "Wingtip Toys"),
    (3, "Contoso Ltd"),
    (4, "Fabrikam Inc"),
    (5, "Northwind Traders"),
    (6, "Adventure Works"),
    (7, "Proseware"),
    (8, "Lucerne Publishing"),
    (9, "Trey Research"),
    (10, "Blue Yonder Airlines"),
]

WEEKS = 12


def build(output: Path, force: bool) -> int:
    if output.exists() and not force:
        print(f"[e2e-fixture] keeping existing database: {output}")
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    start = datetime.combine(date(2024, 1, 1), time(9, 0))
    invoices: list[tuple[int, datetime, int]] = []
    lines: list[tuple[int, int, float]] = []

    line_id = 1
    for week in range(WEEKS):
        week_start = start + timedelta(weeks=week)
        # Two invoices per week with a gently growing amount so the
        # "growth_rate" analysis has a non-zero result.
        for slot, customer_id in enumerate(((week % 10) + 1, ((week + 3) % 10) + 1)):
            invoice_id = week * 2 + slot + 1
            invoices.append(
                (invoice_id, week_start + timedelta(days=slot), customer_id),
            )
            amount = round(1000.0 + week * 125.0 + slot * 400.0, 2)
            lines.append((line_id, invoice_id, amount))
            line_id += 1

    connection = duckdb.connect(str(output))
    try:
        connection.execute(
            "CREATE TABLE Sales_Customers ("
            "CustomerID INTEGER PRIMARY KEY, CustomerName VARCHAR NOT NULL)",
        )
        connection.execute(
            "CREATE TABLE Sales_Invoices ("
            "InvoiceID INTEGER PRIMARY KEY, InvoiceDate TIMESTAMP NOT NULL, "
            "CustomerID INTEGER NOT NULL)",
        )
        connection.execute(
            "CREATE TABLE Sales_InvoiceLines ("
            "InvoiceLineID INTEGER PRIMARY KEY, InvoiceID INTEGER NOT NULL, "
            "ExtendedPrice DOUBLE NOT NULL)",
        )
        connection.executemany("INSERT INTO Sales_Customers VALUES (?, ?)", CUSTOMERS)
        connection.executemany("INSERT INTO Sales_Invoices VALUES (?, ?, ?)", invoices)
        connection.executemany("INSERT INTO Sales_InvoiceLines VALUES (?, ?, ?)", lines)
        rows = connection.execute(
            "SELECT COUNT(*) FROM Sales_InvoiceLines",
        ).fetchone()
    finally:
        connection.close()

    print(
        f"[e2e-fixture] wrote {output} "
        f"({len(CUSTOMERS)} customers, {len(invoices)} invoices, "
        f"{rows[0] if rows else 0} lines)",
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing database (destroys the real WWI data)",
    )
    args = parser.parse_args(argv)
    return build(args.output, args.force)


if __name__ == "__main__":
    sys.exit(main())
