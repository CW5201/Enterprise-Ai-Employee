"""Phase 6.1 SQL AST policy tests.

The regex guard tests live in ``test_sql_executor_security.py``; these cover the
parser-level rules and the query budgets added on top.
"""

from __future__ import annotations

import pytest

from src.core.config_loader import SQLPolicySettings
from src.core.exceptions import SQLGuardError
from src.core.sql_executor import guard_sql
from src.core.sql_policy import (
    DEFAULT_DENIED_FUNCTIONS,
    SQLPolicy,
    enforce_sql_policy,
    get_sql_policy,
    policy_from_settings,
    reset_sql_policy,
)


def _policy(**overrides: object) -> SQLPolicy:
    values: dict[str, object] = {"denied_functions": DEFAULT_DENIED_FUNCTIONS}
    values.update(overrides)
    return SQLPolicy(**values)  # type: ignore[arg-type]


@pytest.mark.unit
class TestAstRejects:
    @pytest.mark.parametrize("sql", [
        "SELECT 1; SELECT 2",
        "SELECT 1; DROP TABLE t",
    ])
    def test_multi_statement(self, sql: str) -> None:
        with pytest.raises(SQLGuardError) as exc:
            enforce_sql_policy(sql, _policy())
        assert exc.value.details.get("statement_count") == 2

    @pytest.mark.parametrize("sql", [
        "DELETE FROM t",
        "INSERT INTO t VALUES (1)",
        "UPDATE t SET a = 1",
        "CREATE TABLE t (a INT)",
        "DROP TABLE t",
        "ALTER TABLE t ADD COLUMN b INT",
        "SET threads=1",
        "PRAGMA database_list",
        "COPY t TO '/tmp/t.csv'",
        "ATTACH 'x.db' AS x",
        "VALUES (1)",
    ])
    def test_non_select_roots(self, sql: str) -> None:
        with pytest.raises(SQLGuardError):
            enforce_sql_policy(sql, _policy())

    def test_unparseable_sql(self) -> None:
        with pytest.raises(SQLGuardError) as exc:
            enforce_sql_policy("SELECT FROM WHERE", _policy())
        assert "parsed" in str(exc.value.message)

    def test_cross_database_reference(self) -> None:
        with pytest.raises(SQLGuardError) as exc:
            enforce_sql_policy("SELECT * FROM information_schema.tables", _policy())
        assert "Cross-database" in str(exc.value.message)

    def test_table_function(self) -> None:
        with pytest.raises(SQLGuardError):
            enforce_sql_policy(
                "SELECT * FROM read_csv_auto('C:/Windows/win.ini')",
                _policy(),
            )

    def test_denied_function(self) -> None:
        with pytest.raises(SQLGuardError) as exc:
            enforce_sql_policy("SELECT getenv('HOME')", _policy())
        assert "denied" in str(exc.value.message)

    def test_pg_system_function(self) -> None:
        with pytest.raises(SQLGuardError):
            enforce_sql_policy("SELECT pg_read_file('x')", _policy())

    def test_table_whitelist(self) -> None:
        policy = _policy(allowed_tables=frozenset({"sales_orders"}))
        with pytest.raises(SQLGuardError) as exc:
            enforce_sql_policy("SELECT * FROM Sales_Customers", policy)
        assert "allow-list" in str(exc.value.message)

    def test_column_whitelist(self) -> None:
        policy = _policy(
            allowed_tables=frozenset({"sales_orders"}),
            allowed_columns=frozenset({"orderid"}),
        )
        with pytest.raises(SQLGuardError) as exc:
            enforce_sql_policy(
                "SELECT OrderID, CustomerName FROM Sales_Orders", policy,
            )
        assert "Column" in str(exc.value.message)

    def test_join_budget(self) -> None:
        policy = _policy(max_joins=1)
        sql = (
            "SELECT * FROM a "
            "JOIN b ON a.id = b.id "
            "JOIN c ON b.id = c.id"
        )
        with pytest.raises(SQLGuardError) as exc:
            enforce_sql_policy(sql, policy)
        assert "join budget" in str(exc.value.message)

    def test_projection_budget(self) -> None:
        with pytest.raises(SQLGuardError):
            enforce_sql_policy(
                "SELECT a, b FROM t", _policy(max_projections=1),
            )

    def test_length_budget(self) -> None:
        with pytest.raises(SQLGuardError) as exc:
            enforce_sql_policy("SELECT 1 AS a", _policy(max_length=5))
        assert "length budget" in str(exc.value.message)

    def test_set_operations_can_be_disabled(self) -> None:
        with pytest.raises(SQLGuardError):
            enforce_sql_policy(
                "SELECT 1 UNION SELECT 2",
                _policy(allow_set_operations=False),
            )

    def test_set_operation_budget(self) -> None:
        sql = "SELECT 1 UNION SELECT 2 UNION SELECT 3"
        with pytest.raises(SQLGuardError):
            enforce_sql_policy(sql, _policy(max_set_operations=1))


@pytest.mark.unit
class TestAstAccepts:
    @pytest.mark.parametrize("sql", [
        "SELECT 1 AS a",
        "SELECT 1 AS a;",
        "WITH x AS (SELECT 1 AS a) SELECT * FROM x",
        "SELECT 1 UNION SELECT 2",
        "SELECT * FROM Sales_Orders o "
        "JOIN Sales_OrderLines ol ON ol.OrderID = o.OrderID",
        "SELECT strftime(o.OrderDate, '%Y-%m') AS month, "
        "SUM(ol.Quantity * ol.UnitPrice) AS revenue "
        "FROM Sales_Orders o JOIN Sales_OrderLines ol ON ol.OrderID = o.OrderID "
        "GROUP BY 1 ORDER BY 1",
    ])
    def test_legitimate_queries(self, sql: str) -> None:
        assert enforce_sql_policy(sql, _policy()) == sql

    def test_cte_name_is_not_treated_as_a_table(self) -> None:
        policy = _policy(allowed_tables=frozenset({"sales_orders"}))
        sql = (
            "WITH mx AS (SELECT MAX(OrderDate) AS d FROM Sales_Orders) "
            "SELECT * FROM mx"
        )
        assert enforce_sql_policy(sql, policy) == sql

    def test_whitelisted_table_is_case_insensitive(self) -> None:
        policy = _policy(allowed_tables=frozenset({"sales_orders"}))
        assert enforce_sql_policy("SELECT * FROM SALES_ORDERS", policy)

    def test_output_alias_is_allowed_in_order_by(self) -> None:
        policy = _policy(
            allowed_tables=frozenset({"sales_orders"}),
            allowed_columns=frozenset({"orderdate", "orderid"}),
        )
        sql = (
            "SELECT OrderDate AS d FROM Sales_Orders "
            "ORDER BY d LIMIT 5"
        )
        assert enforce_sql_policy(sql, policy) == sql

    def test_disabled_policy_passes_everything(self) -> None:
        sql = "SET threads=1"
        assert enforce_sql_policy(sql, _policy(enabled=False)) == sql

    def test_guard_integration_rejects_metadata_table(self) -> None:
        with pytest.raises(SQLGuardError) as exc:
            guard_sql("SELECT * FROM information_schema.tables")
        assert "Cross-database" in str(exc.value.message)

    def test_guard_integration_keeps_existing_behaviour(self) -> None:
        assert guard_sql("SELECT 1") == "SELECT 1"
        assert guard_sql("WITH x AS (SELECT 1) SELECT * FROM x;") == (
            "WITH x AS (SELECT 1) SELECT * FROM x"
        )


@pytest.mark.unit
class TestPolicySettings:
    def test_defaults_are_enabled_without_whitelists(self) -> None:
        policy = policy_from_settings(SQLPolicySettings())
        assert policy.enabled is True
        assert policy.allowed_tables == frozenset()
        assert policy.allowed_columns == frozenset()

    def test_comma_separated_env_values_are_parsed(self) -> None:
        settings = SQLPolicySettings.from_dict({
            "enabled": "false",
            "allowed_tables": "Sales_Orders, Sales_OrderLines",
            "allowed_columns": "OrderID,OrderDate",
            "max_joins": "3",
            "max_length": "0",
        })
        assert settings.enabled is False
        assert settings.allowed_tables == ("sales_orders", "sales_orderlines")
        assert settings.allowed_columns == ("orderid", "orderdate")
        assert settings.max_joins == 3
        assert settings.max_length == 0

    def test_native_yaml_lists_are_parsed(self) -> None:
        settings = SQLPolicySettings.from_dict({
            "denied_tables": ["a", "b"],
        })
        assert settings.denied_tables == ("a", "b")

    def test_runtime_policy_is_cached_and_resettable(self) -> None:
        reset_sql_policy()
        first = get_sql_policy()
        assert isinstance(first, SQLPolicy)
        assert get_sql_policy() is first
        reset_sql_policy()
        assert get_sql_policy() is not first
