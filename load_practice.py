"""Load the supplied practice workbook into an empty PostgreSQL database."""

import argparse
import csv
from datetime import datetime
import io
from pathlib import Path
import subprocess

import openpyxl


TABLES = ("stores", "products", "variants", "stock", "customers", "orders", "order_items", "policies")


def identifier(value):
    return '"' + value.replace('"', '""') + '"'


def build_import(pack):
    schema = (pack / "practice_schema.sql").read_text(encoding="utf-8-sig")
    script = io.StringIO()
    script.write(schema + "\n")
    counts = {}
    workbook = openpyxl.load_workbook(pack / "grihasta_practice_data.xlsx", read_only=True)
    try:
        for table in TABLES:
            rows = workbook[table].iter_rows(values_only=True)
            columns = ", ".join(map(identifier, next(rows)))
            script.write(f"COPY {identifier(table)} ({columns}) FROM STDIN WITH (FORMAT csv);\n")
            writer = csv.writer(script, lineterminator="\r\n")
            count = 0
            for row in rows:
                if all(value is None for value in row):
                    continue
                writer.writerow(
                    value.date().isoformat() if isinstance(value, datetime) else value
                    for value in row
                )
                count += 1
            script.write("\\.\n")
            counts[table] = count
    finally:
        workbook.close()
    return script.getvalue(), counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", required=True, type=Path)
    parser.add_argument("--db-url", required=True)
    parser.add_argument("--psql", default="psql", help="Path to the PostgreSQL psql executable")
    args = parser.parse_args()
    script, counts = build_import(args.pack)
    result = subprocess.run(
        [args.psql, "-X", "-v", "ON_ERROR_STOP=1", "--single-transaction",
         "--dbname", args.db_url, "--file", "-"],
        input=script.encode("utf-8"),
        check=False,
    )
    result.check_returncode()
    for table, count in counts.items():
        print(f"{table}: {count:,}")
    print(f"Loaded {sum(counts.values()):,} rows into PostgreSQL.")


if __name__ == "__main__":
    main()
