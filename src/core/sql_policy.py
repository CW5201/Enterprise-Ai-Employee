"""SQL AST policy and query budgets (Phase 6.1).

The regex guard in :mod:`src.core.sql_executor` is deliberately conservative but
it only sees SQL *text*.  This module adds a real parser on top:

- exactly one statement, and it must be a read-only ``SELECT`` / set operation;
- no DML, DDL, ``SET``, ``PRAGMA``, ``COPY``, ``ATTACH`` and friends;
- no file / metadata table functions (``read_csv_auto``, ``glob``, …);
- no cross-database references (``information_schema.tables``, attached DBs);
- optional table / column whitelists;
- query budgets: statement length, join count, projection count and number of
  set operations.

The policy is enabled by default but, with empty whitelists, it preserves the
previous "any table in the read-only database" behaviour.  Operators can opt
into a stricter whitelist through ``sql_policy`` in ``config/settings.yaml``.

The regex guard remains active as the first line of defence; this policy is
defence in depth, not a replacement.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from src.core.config_loader import get_settings
from src.core.exceptions import SQLGuardError

__all__ = [
    "DEFAULT_DENIED_FUNCTIONS",
    "SQLPolicy",
    "enforce_sql_policy",
    "get_sql_policy",
    "policy_from_settings",
    "reset_sql_policy",
]

logger = logging.getLogger("eae.sql_policy")

# Table functions that read local files / process state.  ``read_*`` is handled
# by prefix as well, but the explicit list keeps the intent obvious and covers
# spellings that do not start with ``read_``.
DEFAULT_DENIED_FUNCTIONS: frozenset[str] = frozenset({
    "glob",
    "sqlite_scan",
    "postgres_scan",
    "postgres_scan_pushdown",
    "mysql_scan",
    "iceberg_scan",
    "delta_scan",
    "read_text",
    "read_blob",
    "read_xlsx",
    "read_arrow",
    "read_openssl",
    "shape",
    "st_read",
    "sniff_csv",
    "getenv",
    "current_setting",
    "duckdb_settings",
    "duckdb_functions",
    "duckdb_databases",
    "load_extension",
    "install_extension",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_stat_file",
})

# DML / DDL / session statements.  A parsed SELECT should never contain one of
# these; checking the whole tree also catches a nested ``WITH ... DELETE``.
_FORBIDDEN_NODE_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Merge",
    "Create",
    "Drop",
    "Alter",
    "TruncateTable",
    "Command",
    "Set",
    "Use",
    "Copy",
    "Attach",
    "Detach",
    "Export",
    "Transaction",
    "Commit",
    "Rollback",
    "Pragma",
    "Grant",
    "Revoke",
    "Comment",
    "Describe",
    "Analyze",
)
_FORBIDDEN_NODES: tuple[type, ...] = tuple(
    node
    for node in (getattr(exp, name, None) for name in _FORBIDDEN_NODE_NAMES)
    if isinstance(node, type)
)
_ALLOWED_ROOTS: tuple[type, ...] = tuple(
    node
    for node in (
        getattr(exp, "Select", None),
        getattr(exp, "Union", None),
        getattr(exp, "Intersect", None),
        getattr(exp, "Except", None),
    )
    if isinstance(node, type)
)


@dataclass(frozen=True)
class SQLPolicy:
    """Parsed, immutable policy.  Empty whitelists mean "no whitelist"."""

    enabled: bool = True
    allowed_tables: frozenset[str] = frozenset()
    allowed_columns: frozenset[str] = frozenset()
    denied_tables: frozenset[str] = frozenset({"sqlite_master"})
    denied_functions: frozenset[str] = DEFAULT_DENIED_FUNCTIONS
    max_joins: int = 12
    max_projections: int = 100
    max_length: int = 20000
    max_set_operations: int = 10
    allow_set_operations: bool = True


def policy_from_settings(settings: Any) -> SQLPolicy:
    """Build a :class:`SQLPolicy` from the typed ``sql_policy`` settings."""
    section = getattr(settings, "sql_policy", None)
    if section is None:
        return SQLPolicy()
    return SQLPolicy(
        enabled=bool(getattr(section, "enabled", True)),
        allowed_tables=frozenset(
            str(item).lower() for item in getattr(section, "allowed_tables", ())
        ),
        allowed_columns=frozenset(
            str(item).lower() for item in getattr(section, "allowed_columns", ())
        ),
        denied_tables=frozenset(
            str(item).lower() for item in getattr(section, "denied_tables", ())
        ),
        denied_functions=DEFAULT_DENIED_FUNCTIONS,
        max_joins=int(getattr(section, "max_joins", 12) or 0),
        max_projections=int(getattr(section, "max_projections", 100) or 0),
        max_length=int(getattr(section, "max_length", 20000) or 0),
        max_set_operations=int(
            getattr(section, "max_set_operations", 10) or 0
        ),
        allow_set_operations=bool(
            getattr(section, "allow_set_operations", True)
        ),
    )


_policy: SQLPolicy | None = None
_policy_lock = threading.RLock()


def get_sql_policy() -> SQLPolicy:
    """Return the process-wide policy, loading config on first use."""
    global _policy
    with _policy_lock:
        if _policy is None:
            try:
                _policy = policy_from_settings(get_settings())
            except Exception:  # noqa: BLE001 - policy must not depend on config
                logger.warning(
                    "could not load sql_policy settings; using defaults",
                    exc_info=True,
                )
                _policy = SQLPolicy()
        return _policy


def reset_sql_policy() -> None:
    """Forget the cached policy (tests / settings changes)."""
    global _policy
    with _policy_lock:
        _policy = None


def _fail(message: str, **details: Any) -> None:
    raise SQLGuardError(message, details=details)


def _check_length(sql: str, policy: SQLPolicy) -> None:
    if policy.max_length > 0 and len(sql) > policy.max_length:
        _fail(
            "SQL exceeds the configured length budget",
            length=len(sql),
            max_length=policy.max_length,
        )


def _parse(sql: str) -> exp.Expression:
    try:
        statements = [
            statement
            for statement in sqlglot.parse(sql, read="duckdb")
            if statement is not None
        ]
    except ParseError as exc:
        raise SQLGuardError(
            "SQL could not be parsed by the policy",
            details={"error": str(exc)},
        ) from exc
    if len(statements) != 1:
        _fail(
            "Exactly one statement is allowed",
            statement_count=len(statements),
        )
    root = statements[0]
    if not isinstance(root, _ALLOWED_ROOTS):
        _fail(
            "Only read-only SELECT statements are allowed",
            statement_type=type(root).__name__,
        )
    return root


def _check_forbidden_nodes(root: exp.Expression) -> None:
    for node in root.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            _fail(
                "SQL contains a forbidden statement or clause",
                node=type(node).__name__,
            )


def _check_set_operations(root: exp.Expression, policy: SQLPolicy) -> None:
    operations = sum(1 for _ in root.find_all(exp.SetOperation))
    if operations and not policy.allow_set_operations:
        _fail(
            "Set operations (UNION / INTERSECT / EXCEPT) are disabled",
            set_operations=operations,
        )
    if (
        policy.max_set_operations > 0
        and operations > policy.max_set_operations
    ):
        _fail(
            "SQL exceeds the set-operation budget",
            set_operations=operations,
            max_set_operations=policy.max_set_operations,
        )


def _check_tables(root: exp.Expression, policy: SQLPolicy) -> None:
    cte_names = {
        str(cte.alias).lower()
        for cte in root.find_all(exp.CTE)
        if cte.alias
    }
    for table in root.find_all(exp.Table):
        name = str(table.name or "").lower()
        if not name:
            # A table function such as read_csv_auto(...) parses as a Table
            # with an empty name and an Anonymous call inside ``this``.
            _fail("Table functions are not allowed in FROM")
        if name in cte_names:
            continue
        db = str(table.db or "").lower()
        catalog = str(table.catalog or "").lower()
        if db not in ("", "main") or catalog not in ("", "main"):
            _fail(
                "Cross-database references are not allowed",
                table=name,
                database=db or catalog,
            )
        if name in policy.denied_tables:
            _fail("Table is denied by policy", table=name)
        if policy.allowed_tables and name not in policy.allowed_tables:
            _fail("Table is not in the allow-list", table=name)


def _check_budgets(root: exp.Expression, policy: SQLPolicy) -> None:
    joins = sum(1 for _ in root.find_all(exp.Join))
    if policy.max_joins > 0 and joins > policy.max_joins:
        _fail(
            "SQL exceeds the join budget",
            joins=joins,
            max_joins=policy.max_joins,
        )
    if policy.max_projections > 0:
        for select in root.find_all(exp.Select):
            projections = len(select.expressions)
            if projections > policy.max_projections:
                _fail(
                    "SQL exceeds the projection budget",
                    projections=projections,
                    max_projections=policy.max_projections,
                )


def _function_name(func: exp.Func) -> str:
    if isinstance(func, exp.Anonymous):
        return str(func.name or "").lower()
    try:
        return str(func.sql_name() or "").lower()
    except Exception:  # noqa: BLE001 - unknown function node
        return ""


def _check_functions(root: exp.Expression, policy: SQLPolicy) -> None:
    for func in root.find_all(exp.Func):
        name = _function_name(func)
        if not name:
            continue
        if name in policy.denied_functions or name.startswith("read_"):
            _fail("Function is denied by policy", function=name)
        if name.startswith("pg_"):
            _fail("PostgreSQL system function is denied", function=name)


def _check_columns(root: exp.Expression, policy: SQLPolicy) -> None:
    if not policy.allowed_columns:
        return
    aliases = {
        str(alias.alias).lower()
        for alias in root.find_all(exp.Alias)
        if alias.alias
    }
    for column in root.find_all(exp.Column):
        name = str(column.name or "").lower()
        if not name or name == "*" or name in aliases:
            continue
        if name not in policy.allowed_columns:
            _fail("Column is not in the allow-list", column=name)


def enforce_sql_policy(
    sql: str,
    policy: SQLPolicy | None = None,
) -> str:
    """Validate ``sql`` against the policy and return it unchanged.

    Raises :class:`SQLGuardError` with machine-readable details on rejection.
    """
    policy = policy or get_sql_policy()
    if not policy.enabled:
        return sql
    _check_length(sql, policy)
    root = _parse(sql)
    _check_forbidden_nodes(root)
    _check_set_operations(root, policy)
    _check_tables(root, policy)
    _check_budgets(root, policy)
    _check_functions(root, policy)
    _check_columns(root, policy)
    return sql
