"""Tests for sql-data-guard engine and CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sql_data_guard.cli import main
from sql_data_guard.engine import run_contract

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_example_star_schema_contract_passes():
    report = run_contract(EXAMPLES / "contract.yaml")
    assert report.passed is True
    assert report.error_count == 0
    assert report.score == 100.0
    md = report.to_markdown()
    assert "vendas_star_schema" in md
    assert "`PASS`" in md


def test_detects_orphan_fk_duplicates_and_bad_regex(tmp_path: Path):
    (tmp_path / "dim.csv").write_text(
        "id,cpf\n1,123.456.789-00\n2,INVALID\n",
        encoding="utf-8",
    )
    (tmp_path / "fact.csv").write_text(
        "sale_id,dim_id,amount\n10,1,100.0\n10,99,-5.0\n",
        encoding="utf-8",
    )
    contract = tmp_path / "contract.yaml"
    contract.write_text(
        """
name: broken_dw
tables:
  - name: dim
    source: dim.csv
    required_columns: [id, cpf, missing_col]
    checks:
      - type: regex
        column: cpf
        pattern: '^\\d{3}\\.\\d{3}\\.\\d{3}-\\d{2}$'
  - name: fact
    source: fact.csv
    checks:
      - type: unique
        column: sale_id
      - type: range
        column: amount
        min: 0
relationships:
  - fact_table: fact
    fact_column: dim_id
    dim_table: dim
    dim_column: id
""",
        encoding="utf-8",
    )

    report = run_contract(contract)
    assert report.passed is False
    failed = {r.rule for r in report.results if not r.passed}
    assert "schema_contract" in failed
    assert "regex(cpf)" in failed
    assert "unique(sale_id)" in failed
    assert "range(amount)" in failed
    assert "fk(dim_id->dim.id)" in failed


def test_warning_severity_does_not_fail_gate(tmp_path: Path):
    (tmp_path / "vals.csv").write_text(
        "id,v\n1,10\n2,11\n3,12\n4,11\n5,10\n6,99999\n",
        encoding="utf-8",
    )
    contract = tmp_path / "c.yaml"
    contract.write_text(
        """
name: warn_only
tables:
  - name: vals
    source: vals.csv
    checks:
      - type: iqr_outliers
        column: v
        max_ratio: 0.05
        severity: warning
""",
        encoding="utf-8",
    )
    report = run_contract(contract)
    assert report.passed is True
    assert report.warning_count == 1
    assert report.error_count == 0


def test_invalid_identifier_is_rejected(tmp_path: Path):
    (tmp_path / "a.csv").write_text("id\n1\n", encoding="utf-8")
    contract = tmp_path / "bad.yaml"
    contract.write_text(
        "name: bad\ntables:\n  - name: 'bad; DROP TABLE x'\n    source: a.csv\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Invalid SQL identifier"):
        run_contract(contract)


def test_cli_json_output(capsys: pytest.CaptureFixture[str]):
    exit_code = main([str(EXAMPLES / "contract.yaml"), "--format", "json"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is True
    assert payload["contract"] == "vendas_star_schema"
