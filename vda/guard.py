"""SQL safety guard: the hard layer that does NOT trust the LLM.

A query may run only if ALL of these hold:
  1. it parses (in the source's dialect) into exactly ONE statement;
  2. that statement is a read query (SELECT / UNION / INTERSECT / EXCEPT, optionally WITH ...);
  3. no node anywhere in the tree writes, changes schema, or runs a command
     (INSERT/UPDATE/DELETE/MERGE/DROP/CREATE/ALTER/GRANT/COPY/PRAGMA/ATTACH/SET/SELECT INTO ...);
  4. no dangerous function is called (sleep, file access, external connections ...);
  5. every table referenced is a real table from the profile (no system catalogs);
  6. a LIMIT is added if missing, so a huge result cannot exhaust memory.
The database connection is read-only as well (sources.py), so this is defence in depth.
"""
import difflib
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

READ_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)
FORBIDDEN_NODES = tuple(
    getattr(exp, n) for n in (
        "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "AlterTable", "TruncateTable",
        "Command", "Pragma", "Attach", "Detach", "Copy", "Grant", "Revoke", "Set", "Use", "Into",
        "Transaction", "Commit", "Rollback", "LoadData", "Install", "Analyze", "Kill", "Export",
    ) if hasattr(exp, n)
)
DANGEROUS_FUNCS = {
    # time / resource abuse
    "sleep", "pg_sleep", "pg_sleep_for", "pg_sleep_until", "benchmark", "randomblob", "zeroblob",
    "generate_series", "range",
    # file system / network / code execution
    "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file", "lo_import", "lo_export",
    "lo_get", "lo_put", "dblink", "dblink_exec", "copy", "load_file", "load_extension", "readfile",
    "writefile", "edit", "fts3_tokenizer", "read_csv", "read_csv_auto", "read_parquet", "read_json",
    "read_json_auto", "read_text", "read_blob", "glob", "parquet_scan", "sqlite_scan", "postgres_scan",
    "httpfs", "query_table", "query",
    # admin / session
    "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf", "set_config", "current_setting",
    "pg_catalog", "txid_current", "version", "sqlite_version", "user", "current_user", "session_user",
}
# sqlglot normalises some system functions into typed nodes (sqlite_version() -> CurrentVersion)
SYSTEM_INFO_NODES = tuple(getattr(exp, n) for n in (
    "CurrentVersion", "CurrentUser", "CurrentUserId", "CurrentRole", "CurrentDatabase", "CurrentCatalog",
    "CurrentSession", "CurrentIpAddress", "CurrentAccount", "CurrentClient") if hasattr(exp, n))
FUNC_PREFIXES = ("pg_", "sqlite_", "duckdb_", "lo_", "dblink", "read_", "inet_")
SYSTEM_PREFIXES = ("pg_", "sqlite_", "information_schema", "duckdb_", "sys", "mysql")


class UnsafeQuery(ValueError):
    pass


def _check_personal_data(tree, pii: dict[str, set[str]], used_tables: list[str]):
    """Personal-data columns may be used in filters and aggregates (COUNT(DISTINCT email)) but
    never listed row by row, and SELECT * over a table that has them is not allowed."""
    pii = {t.lower(): {c.lower() for c in cols} for t, cols in pii.items() if cols}
    hit_tables = [t for t in used_tables if t.lower() in pii]
    if not hit_tables:
        return
    cols = set().union(*(pii[t.lower()] for t in hit_tables))
    for sel in tree.find_all(exp.Select):
        for proj in sel.expressions:
            if isinstance(proj, exp.Star) or (isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star)):
                raise UnsafeQuery(f"personal data: SELECT * would list personal columns of {', '.join(hit_tables)}; "
                                  f"select only the columns needed")
            for col in proj.find_all(exp.Column):
                if col.name.lower() in cols and not col.find_ancestor(exp.AggFunc):
                    raise UnsafeQuery(f"personal data: column '{col.name}' may not be listed "
                                      f"(it can be used in filters or counted)")


def _orig(names, lowered: str) -> str:
    return next(n for n in names if n.lower() == lowered)


@dataclass
class GuardResult:
    sql: str          # the safe SQL that will actually run (LIMIT added)
    tables: list[str]


def check(sql: str, dialect: str, allowed_tables: set[str], max_rows: int = 1000,
          pii_columns: dict[str, set[str]] | None = None) -> GuardResult:
    """Return a safe version of `sql` or raise UnsafeQuery with a plain-English reason.
    pii_columns: {table: {column, ...}} flagged as personal data by the profiler."""
    if not sql or not sql.strip():
        raise UnsafeQuery("empty query")
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.ParseError as e:
        raise UnsafeQuery(f"query could not be parsed: {str(e).splitlines()[0]}") from e
    if len(statements) != 1:
        raise UnsafeQuery("only one statement is allowed")
    tree = statements[0]

    root = tree.this if isinstance(tree, exp.With) else tree
    if not isinstance(root, READ_ROOTS):
        raise UnsafeQuery(f"only SELECT queries are allowed (got {type(root).__name__.upper()})")

    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise UnsafeQuery(f"forbidden operation: {type(node).__name__.upper()}")
        if isinstance(node, exp.Func):
            fname = (node.sql_name() if not isinstance(node, exp.Anonymous) else node.name).lower()
            if fname in DANGEROUS_FUNCS or fname.startswith(FUNC_PREFIXES) or isinstance(node, SYSTEM_INFO_NODES):
                raise UnsafeQuery(f"function '{fname}' is not allowed")
        if isinstance(node, exp.Lock):
            raise UnsafeQuery("row locking is not allowed")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise UnsafeQuery("recursive queries are not allowed (they can run without end)")

    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    allowed = {t.lower() for t in allowed_tables}
    used = []
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if not name:  # table functions, e.g. FROM read_csv(...)
            raise UnsafeQuery("table functions are not allowed")
        if name in cte_names:
            continue
        schema = (t.db or "").lower()
        if schema.startswith(SYSTEM_PREFIXES) or (name.startswith(SYSTEM_PREFIXES) and name not in allowed):
            raise UnsafeQuery(f"system table '{t.sql()}' is not allowed")
        if name not in allowed:
            close = difflib.get_close_matches(name, allowed, n=1, cutoff=0.6)
            hint = f" (did you mean '{_orig(allowed_tables, close[0])}'?)" if close else ""
            raise UnsafeQuery(f"unknown table '{t.name}'{hint}. Available tables: {', '.join(sorted(allowed_tables))}")
        used.append(t.name)

    if pii_columns:
        _check_personal_data(tree, pii_columns, used)

    if isinstance(root, exp.Select) and root.args.get("limit") is None:
        root.limit(max_rows, copy=False)
    elif not isinstance(root, exp.Select) and tree.args.get("limit") is None:
        tree = exp.select("*").from_(tree.subquery("u")).limit(max_rows)
    return GuardResult(sql=tree.sql(dialect=dialect), tables=sorted(set(used)))
