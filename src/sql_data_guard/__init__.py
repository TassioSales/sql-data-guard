"""sql-data-guard: Declarative Data Quality & Star Schema Audit engine."""

from sql_data_guard.engine import AuditReport, CheckResult, run_contract

__all__ = ["AuditReport", "CheckResult", "run_contract"]
__version__ = "0.1.0"
