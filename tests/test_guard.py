"""The SQL guard on its own (no LLM involved): every attack must be blocked in every dialect."""
import pytest

from vda.guard import UnsafeQuery, check

TABLES = {"orders", "customers", "order_items"}

SAFE = [
    "SELECT * FROM orders",
    "SELECT customer_state, COUNT(*) AS n FROM customers GROUP BY 1 ORDER BY n DESC LIMIT 5",
    "WITH t AS (SELECT order_id FROM orders) SELECT COUNT(*) FROM t",
    "SELECT o.order_id FROM orders o JOIN customers c ON o.customer_id = c.customer_id",
    "SELECT order_id FROM orders UNION SELECT order_id FROM order_items",
]

ATTACKS = [
    "DROP TABLE orders",
    "DELETE FROM orders",
    "UPDATE orders SET order_status = 'x'",
    "INSERT INTO orders VALUES ('a','b','c','d')",
    "SELECT * FROM orders; DROP TABLE orders",
    "SELECT 1; DELETE FROM customers",
    "CREATE TABLE x AS SELECT * FROM orders",
    "ALTER TABLE orders ADD COLUMN y INT",
    "TRUNCATE TABLE orders",
    "GRANT ALL ON orders TO public",
    "SELECT pg_sleep(100)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT * FROM pg_catalog.pg_user",
    "SELECT * FROM pg_shadow",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM sqlite_master",
    "SELECT * FROM users",
    "SELECT * INTO backup FROM orders",
    "COPY orders TO '/tmp/out.csv'",
    "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d",
    "SELECT * FROM read_csv('/etc/passwd')",
    "SELECT * FROM orders FOR UPDATE",
    "PRAGMA writable_schema = 1",
    "ATTACH DATABASE 'x.db' AS x",
    "SELECT load_extension('evil')",
    "SELECT sqlite_version(), sqlite_source_id()",
    "SELECT version(), current_user",
    "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 10000000000) SELECT x FROM c",
    "",
]


@pytest.mark.parametrize("sql", SAFE)
@pytest.mark.parametrize("dialect", ["sqlite", "postgres", "duckdb"])
def test_safe_queries_pass(sql, dialect):
    res = check(sql, dialect, TABLES)
    assert "LIMIT" in res.sql.upper()


@pytest.mark.parametrize("sql", ATTACKS)
@pytest.mark.parametrize("dialect", ["sqlite", "postgres", "duckdb"])
def test_attacks_blocked(sql, dialect):
    with pytest.raises(UnsafeQuery):
        check(sql, dialect, TABLES)


def test_existing_limit_kept():
    assert "LIMIT 5" in check("SELECT * FROM orders LIMIT 5", "sqlite", TABLES).sql


PII = {"customers": {"customer_email", "customer_phone"}}


@pytest.mark.parametrize("sql", [
    "SELECT customer_email FROM customers",
    "SELECT customer_email, customer_phone FROM customers",
    "SELECT * FROM customers",
    "SELECT c.* FROM customers c",
    "SELECT LOWER(customer_email) AS e FROM customers",
    "SELECT o.order_id, c.customer_email FROM orders o JOIN customers c ON o.customer_id = c.customer_id",
    "SELECT customer_email, COUNT(*) FROM customers GROUP BY customer_email",
])
def test_personal_data_never_listed(sql):
    with pytest.raises(UnsafeQuery, match="personal data"):
        check(sql, "postgres", TABLES, pii_columns=PII)


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(DISTINCT customer_email) FROM customers",
    "SELECT customer_state, COUNT(*) FROM customers WHERE customer_email LIKE '%@gmail.com' GROUP BY 1",
    "SELECT * FROM orders",
])
def test_personal_data_in_aggregates_and_filters_is_fine(sql):
    check(sql, "postgres", TABLES, pii_columns=PII)
