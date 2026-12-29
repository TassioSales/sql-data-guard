"""Core validation engine powered by DuckDB SQL."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb
import yaml

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BENFORD_EXPECTED = {d: math.log10(1.0 + 1.0 / d) for d in range(1, 10)}


def _quote_ident(name: str) -> str:
    if not _IDENT_RE.match(name):
        raise ValueError(f"Invalid SQL identifier: {name!r}")
    return f'"{name}"'


@dataclass
class CheckResult:
    """Outcome of a single data quality or contract rule."""

    table: str
    rule: str
    passed: bool
    severity: str = "error"
    details: str = ""
    failing_rows: int = 0
    total_rows: int = 0


@dataclass
class AuditReport:
    """Aggregated audit report across all tables and Star Schema relationships."""

    contract_name: str
    results: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(r.passed or r.severity != "error" for r in self.results)

    @property
    def error_count(self) -> int:
        return sum(1 for r in self.results if not r.passed and r.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for r in self.results if not r.passed and r.severity != "error")

    @property
    def score(self) -> float:
        if not self.results:
            return 100.0
        passed = sum(1 for r in self.results if r.passed)
        return round((passed / len(self.results)) * 100.0, 1)

    def to_markdown(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        lines = [
            f"# Data Quality Audit — {self.contract_name}",
            "",
            f"- **Status:** `{status}`",
            f"- **Score:** `{self.score}%` ({len(self.results)} checks)",
            f"- **Errors:** `{self.error_count}` | **Warnings:** `{self.warning_count}`",
            "",
            "| Table | Rule | Severity | Status | Failing / Total | Details |",
            "| :--- | :--- | :--- | :---: | :---: | :--- |",
        ]
        for r in self.results:
            icon = "PASS" if r.passed else "FAIL"
            ratio = f"{r.failing_rows}/{r.total_rows}" if r.total_rows else "-"
            lines.append(
                f"| `{r.table}` | `{r.rule}` | `{r.severity}` | **{icon}** | {ratio} | {r.details} |"
            )
        return "\n".join(lines) + "\n"


def _load_table(con: duckdb.DuckDBPyConnection, name: str, source: Path) -> int:
    q_name = _quote_ident(name)
    suffix = source.suffix.lower()
    src_str = str(source).replace("'", "''")
    if suffix == ".csv":
        con.execute(
            f"CREATE OR REPLACE VIEW {q_name} AS "
            f"SELECT * FROM read_csv_auto('{src_str}', header=true)"
        )
    elif suffix in {".parquet", ".pq"}:
        con.execute(
            f"CREATE OR REPLACE VIEW {q_name} AS SELECT * FROM read_parquet('{src_str}')"
        )
    elif suffix == ".json":
        con.execute(
            f"CREATE OR REPLACE VIEW {q_name} AS SELECT * FROM read_json_auto('{src_str}')"
        )
    else:
        raise ValueError(f"Unsupported source format for {name!r}: {source.suffix}")
    row = con.execute(f"SELECT COUNT(*) FROM {q_name}").fetchone()
    return int(row[0]) if row else 0


def _check_schema(
    con: duckdb.DuckDBPyConnection, table: str, expected_cols: list[str]
) -> CheckResult:
    q_table = _quote_ident(table)
    actual = [row[0] for row in con.execute(f"DESCRIBE {q_table}").fetchall()]
    missing = [c for c in expected_cols if c not in actual]
    extra = [c for c in actual if c not in expected_cols]
    passed = not missing
    parts = []
    if missing:
        parts.append(f"missing={missing}")
    if extra:
        parts.append(f"extra={extra}")
    details = ", ".join(parts) if parts else f"{len(expected_cols)} required columns present"
    return CheckResult(
        table=table,
        rule="schema_contract",
        passed=passed,
        severity="error",
        details=details,
        failing_rows=len(missing),
        total_rows=len(expected_cols),
    )


def _check_benford(
    con: duckdb.DuckDBPyConnection,
    table: str,
    col: str,
    max_mad: float,
    severity: str,
) -> CheckResult:
    q_table = _quote_ident(table)
    q_col = _quote_ident(col)
    rows = con.execute(
        f"SELECT CAST(SUBSTR(CAST(ABS({q_col}) AS VARCHAR), 1, 1) AS INTEGER) AS d, COUNT(*) "
        f"FROM {q_table} "
        f"WHERE {q_col} IS NOT NULL AND ABS({q_col}) >= 1 "
        f"GROUP BY 1"
    ).fetchall()
    counts = {int(d): int(cnt) for d, cnt in rows if 1 <= int(d) <= 9}
    total = sum(counts.values())
    if total == 0:
        return CheckResult(
            table=table,
            rule=f"benford({col})",
            passed=True,
            severity=severity,
            details="no positive values >= 1 to evaluate",
        )
    mad = sum(abs((counts.get(d, 0) / total) - _BENFORD_EXPECTED[d]) for d in range(1, 10)) / 9.0
    passed = mad <= max_mad
    return CheckResult(
        table=table,
        rule=f"benford({col})",
        passed=passed,
        severity=severity,
        details=f"MAD={mad:.4f} (threshold <= {max_mad:.4f})",
        total_rows=total,
    )


def _check_iqr_outliers(
    con: duckdb.DuckDBPyConnection,
    table: str,
    col: str,
    max_outlier_ratio: float,
    severity: str,
    total_rows: int,
) -> CheckResult:
    q_table = _quote_ident(table)
    q_col = _quote_ident(col)
    bounds = con.execute(
        f"SELECT quantile_cont({q_col}, 0.25), quantile_cont({q_col}, 0.75) "
        f"FROM {q_table} WHERE {q_col} IS NOT NULL"
    ).fetchone()
    if not bounds or bounds[0] is None or bounds[1] is None:
        return CheckResult(
            table=table,
            rule=f"iqr_outliers({col})",
            passed=True,
            severity=severity,
            details="no numeric values to evaluate",
        )
    q1, q3 = float(bounds[0]), float(bounds[1])
    iqr = q3 - q1
    low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    row = con.execute(
        f"SELECT COUNT(*) FROM {q_table} "
        f"WHERE {q_col} IS NOT NULL AND ({q_col} < ? OR {q_col} > ?)",
        [low, high],
    ).fetchone()
    outliers = int(row[0]) if row else 0
    ratio = (outliers / total_rows) if total_rows else 0.0
    passed = ratio <= max_outlier_ratio
    return CheckResult(
        table=table,
        rule=f"iqr_outliers({col})",
        passed=passed,
        severity=severity,
        details=f"bounds=[{low:.2f}, {high:.2f}], ratio={ratio:.2%} (max {max_outlier_ratio:.2%})",
        failing_rows=outliers,
        total_rows=total_rows,
    )


def run_contract(contract_path: Path | str, base_dir: Path | str | None = None) -> AuditReport:
    """Load a YAML data contract, execute all SQL checks in DuckDB, and return an AuditReport."""
    path = Path(contract_path)
    root = Path(base_dir) if base_dir is not None else path.parent
    spec: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    report = AuditReport(contract_name=str(spec.get("name") or path.stem))

    con = duckdb.connect(database=":memory:")
    table_totals: dict[str, int] = {}

    try:
        for table_spec in spec.get("tables") or []:
            tname = str(table_spec["name"])
            src = root / str(table_spec["source"])
            total = _load_table(con, tname, src)
            table_totals[tname] = total

            if "min_rows" in table_spec:
                min_rows = int(table_spec["min_rows"])
                report.results.append(
                    CheckResult(
                        table=tname,
                        rule=f"min_rows(>={min_rows})",
                        passed=total >= min_rows,
                        details=f"found {total} rows",
                        failing_rows=0 if total >= min_rows else (min_rows - total),
                        total_rows=total,
                    )
                )

            if "required_columns" in table_spec:
                report.results.append(
                    _check_schema(con, tname, [str(c) for c in table_spec["required_columns"]])
                )

            q_table = _quote_ident(tname)
            for check in table_spec.get("checks") or []:
                ctype = str(check["type"])
                severity = str(check.get("severity") or "error")
                col = str(check["column"])
                q_col = _quote_ident(col)

                if ctype == "not_null":
                    row = con.execute(
                        f"SELECT COUNT(*) FROM {q_table} WHERE {q_col} IS NULL "
                        f"OR TRIM(CAST({q_col} AS VARCHAR)) = ''"
                    ).fetchone()
                    bad = int(row[0]) if row else 0
                    report.results.append(
                        CheckResult(
                            table=tname,
                            rule=f"not_null({col})",
                            passed=bad == 0,
                            severity=severity,
                            details=f"{bad} null/empty values",
                            failing_rows=bad,
                            total_rows=total,
                        )
                    )
                elif ctype == "unique":
                    row = con.execute(
                        f"SELECT COUNT(*) - COUNT(DISTINCT {q_col}) FROM {q_table} "
                        f"WHERE {q_col} IS NOT NULL"
                    ).fetchone()
                    dups = int(row[0]) if row else 0
                    report.results.append(
                        CheckResult(
                            table=tname,
                            rule=f"unique({col})",
                            passed=dups == 0,
                            severity=severity,
                            details=f"{dups} duplicate keys",
                            failing_rows=dups,
                            total_rows=total,
                        )
                    )
                elif ctype == "range":
                    clauses: list[str] = []
                    params: list[float] = []
                    if "min" in check:
                        clauses.append(f"{q_col} < ?")
                        params.append(float(check["min"]))
                    if "max" in check:
                        clauses.append(f"{q_col} > ?")
                        params.append(float(check["max"]))
                    where = " OR ".join(clauses)
                    row = con.execute(
                        f"SELECT COUNT(*) FROM {q_table} WHERE {q_col} IS NOT NULL AND ({where})",
                        params,
                    ).fetchone()
                    bad = int(row[0]) if row else 0
                    report.results.append(
                        CheckResult(
                            table=tname,
                            rule=f"range({col})",
                            passed=bad == 0,
                            severity=severity,
                            details=f"min={check.get('min')}, max={check.get('max')}",
                            failing_rows=bad,
                            total_rows=total,
                        )
                    )
                elif ctype == "regex":
                    pattern = str(check["pattern"])
                    row = con.execute(
                        f"SELECT COUNT(*) FROM {q_table} "
                        f"WHERE {q_col} IS NOT NULL "
                        f"AND NOT regexp_full_match(CAST({q_col} AS VARCHAR), ?)",
                        [pattern],
                    ).fetchone()
                    bad = int(row[0]) if row else 0
                    report.results.append(
                        CheckResult(
                            table=tname,
                            rule=f"regex({col})",
                            passed=bad == 0,
                            severity=severity,
                            details=f"pattern={pattern!r}",
                            failing_rows=bad,
                            total_rows=total,
                        )
                    )
                elif ctype == "benford":
                    max_mad = float(check.get("max_mad", 0.05))
                    report.results.append(_check_benford(con, tname, col, max_mad, severity))
                elif ctype == "iqr_outliers":
                    max_ratio = float(check.get("max_ratio", 0.10))
                    report.results.append(
                        _check_iqr_outliers(con, tname, col, max_ratio, severity, total)
                    )
                else:
                    raise ValueError(f"Unknown check type: {ctype!r}")

        # Star Schema referential integrity checks (fact -> dimension)
        for rel in spec.get("relationships") or []:
            fact = str(rel["fact_table"])
            fk = str(rel["fact_column"])
            dim = str(rel["dim_table"])
            pk = str(rel["dim_column"])
            severity = str(rel.get("severity") or "error")
            q_fact, q_fk = _quote_ident(fact), _quote_ident(fk)
            q_dim, q_pk = _quote_ident(dim), _quote_ident(pk)
            row = con.execute(
                f"SELECT COUNT(*) FROM {q_fact} f "
                f"LEFT JOIN {q_dim} d ON f.{q_fk} = d.{q_pk} "
                f"WHERE f.{q_fk} IS NOT NULL AND d.{q_pk} IS NULL"
            ).fetchone()
            orphans = int(row[0]) if row else 0
            report.results.append(
                CheckResult(
                    table=fact,
                    rule=f"fk({fk}->{dim}.{pk})",
                    passed=orphans == 0,
                    severity=severity,
                    details=f"{orphans} orphan foreign keys",
                    failing_rows=orphans,
                    total_rows=table_totals.get(fact, 0),
                )
            )
    finally:
        con.close()

    return report
