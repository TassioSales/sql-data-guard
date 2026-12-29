"""Command-line interface for sql-data-guard."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from sql_data_guard.engine import run_contract


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sql-data-guard",
        description="Run declarative SQL data quality and Star Schema contract checks in DuckDB.",
    )
    parser.add_argument("contract", type=Path, help="Path to YAML contract file")
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional file path to write the rendered report",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_contract(args.contract)
    if args.format == "json":
        rendered = json.dumps(
            {
                "contract": report.contract_name,
                "passed": report.passed,
                "score": report.score,
                "errors": report.error_count,
                "warnings": report.warning_count,
                "results": [asdict(r) for r in report.results],
            },
            indent=2,
        ) + "\n"
    else:
        rendered = report.to_markdown()

    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)

    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
