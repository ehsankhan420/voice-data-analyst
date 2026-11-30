"""Schema understanding: automatically profile ANY database.

For each table/column we record type, row count, distinct count, null %, min/max,
top sample values, and flags (id-like, PII, categorical). Relationships come from
declared foreign keys plus foreign keys INFERRED from column names and value overlap
(CSV files and many real databases declare none). Nothing here knows about Olist.
"""
import hashlib
import json
import re

import sqlalchemy as sa

from .config import CACHE_DIR
from .sources import Source

SAMPLE_ROWS = 200_000        # stats are computed on at most this many rows per table
CATEGORICAL_MAX = 5_000      # text columns with <= this many distinct values are "categorical"
VOCAB_MAX_PER_COLUMN = 5_000
PII_NAME = re.compile(
    r"(e_?mail|phone|mobile|cpf|ssn|social_sec|passw|password|secret|token|credit|card_?num|iban|birth|"
    r"zip|postal|address|street|ip_addr)",
    re.I,
)
EMAIL_VALUE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)
DATE_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?")
SYSTEM_TABLE_PREFIXES = ("sqlite_", "pg_", "duckdb_", "information_schema")
CODE_VALUE = re.compile(r"^(?=.*\d)[A-Za-z0-9_\-:.]{6,}$")   # e.g. 'a3f9c2...', 'ORD-00123'
ID_NAME = re.compile(r"(^id$|_id$|id$|_key$|_code$|uuid|guid)", re.I)


def _kind(sa_type) -> str:
    if isinstance(sa_type, sa.Boolean):
        return "bool"
    if isinstance(sa_type, (sa.Integer, sa.Numeric, sa.Float)):
        return "number"
    if isinstance(sa_type, (sa.Date, sa.DateTime)):
        return "date"
    if isinstance(sa_type, (sa.String, sa.Text, sa.Enum)):
        return "text"
    name = str(sa_type).upper()
    if any(k in name for k in ("INT", "DEC", "NUM", "REAL", "DOUBLE", "FLOAT")):
        return "number"
    if "DATE" in name or "TIME" in name:
        return "date"
    if any(k in name for k in ("CHAR", "TEXT", "VARCHAR", "STRING")):
        return "text"
    return "other"


def _jsonable(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return str(v)


def get_columns(source: Source, insp, table: str) -> list[dict]:
    """Columns of a table. Falls back to the standard information_schema when the SQLAlchemy
    dialect cannot inspect this engine (e.g. duckdb_engine with DuckDB 2.x)."""
    try:
        return insp.get_columns(table)
    except Exception:
        with source.engine.connect() as c:
            rows = c.execute(sa.text("SELECT column_name, data_type FROM information_schema.columns "
                                     "WHERE table_name = :t ORDER BY ordinal_position"), {"t": table}).all()
        return [{"name": n, "type": t} for n, t in rows]


def _keys(insp, table: str) -> tuple[list[str], list[dict]]:
    """Declared primary/foreign keys, or none if the engine cannot report them."""
    try:
        pk = (insp.get_pk_constraint(table) or {}).get("constrained_columns") or []
    except Exception:
        pk = []
    try:
        fks = insp.get_foreign_keys(table)
    except Exception:
        fks = []
    return pk, fks


def fingerprint(source: Source) -> str:
    insp = sa.inspect(source.engine)
    parts = [source.url]
    for t in sorted(insp.get_table_names()):
        parts.append(t + ":" + ",".join(c["name"] for c in get_columns(source, insp, t)))
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def profile(source: Source, use_cache: bool = True, progress=None) -> dict:
    """Return the profile dict for a source (cached as JSON by schema fingerprint)."""
    fp = fingerprint(source)
    cache = CACHE_DIR / "profiles" / f"{source.name}-{fp}.json"
    if use_cache and cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))

    insp = sa.inspect(source.engine)
    q = source.engine.dialect.identifier_preparer.quote
    tables, values, declared = {}, {}, []
    # internal/system tables are never part of the business schema (and stay blocked by the guard)
    names = sorted(t for t in insp.get_table_names() if not t.lower().startswith(SYSTEM_TABLE_PREFIXES))
    with source.engine.connect() as conn:
        for i, t in enumerate(names):
            if progress:
                progress(i / max(len(names), 1), f"profiling {t}")
            rows = conn.execute(sa.text(f"SELECT COUNT(*) FROM {q(t)}")).scalar() or 0
            sub = f"(SELECT * FROM {q(t)} LIMIT {SAMPLE_ROWS}) s"
            cols = []
            for c in get_columns(source, insp, t):
                try:
                    cols.append(_profile_column(conn, q, sub, t, c, rows, values))
                except Exception:  # odd types (json, blobs, arrays): keep the column, skip stats
                    conn.rollback()
                    cols.append({"name": c["name"], "type": str(c["type"]), "kind": "other", "distinct": 0,
                                 "null_pct": 0.0, "min": None, "max": None, "samples": [], "id_like": False,
                                 "pii": bool(PII_NAME.search(c["name"])), "unique": False, "categorical": False})
            pk, fks = _keys(insp, t)
            for fk in fks:
                for a, b in zip(fk["constrained_columns"], fk["referred_columns"]):
                    declared.append({"from": f"{t}.{a}", "to": f"{fk['referred_table']}.{b}", "how": "declared"})
            tables[t] = {"rows": rows, "pk": pk, "columns": cols}
        inferred = _infer_relationships(conn, q, tables, declared)

    prof = {
        "source": source.name,
        "dialect": source.dialect,
        "url": source.url,
        "fingerprint": fp,
        "tables": tables,
        "relationships": declared + inferred,
        "date_range": _date_range(tables),
        "values": values,
    }
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(prof), encoding="utf-8")
    return prof


def _profile_column(conn, q, sub, table, c, rows, values) -> dict:
    name = c["name"]
    kind = _kind(c["type"])
    qc = q(name)
    distinct, non_null, lo, hi = conn.execute(
        sa.text(f"SELECT COUNT(DISTINCT {qc}), COUNT({qc}), MIN({qc}), MAX({qc}) FROM {sub}")
    ).one()
    top = conn.execute(
        sa.text(f"SELECT {qc} AS v, COUNT(*) AS n FROM {sub} WHERE {qc} IS NOT NULL GROUP BY {qc} ORDER BY n DESC LIMIT 5")
    ).all()
    samples = [_jsonable(r[0]) for r in top]
    if kind == "text" and samples and all(DATE_TEXT.match(str(s)) for s in samples):
        kind = "date_text"  # dates stored as strings: the LLM must cast them
    sampled = min(rows, SAMPLE_ROWS)
    col = {
        "name": name,
        "type": str(c["type"]),
        "kind": kind,
        "distinct": int(distinct or 0),
        "null_pct": round(100 * (1 - (non_null or 0) / sampled), 1) if sampled else 0.0,
        "min": _jsonable(lo) if kind in ("number", "date", "date_text") else None,
        "max": _jsonable(hi) if kind in ("number", "date", "date_text") else None,
        "samples": samples,
        # id-like: named like a key, or unique text values that look like codes (no spaces, has digits)
        "id_like": bool(ID_NAME.search(name)) or (
            kind == "text" and bool(distinct) and distinct >= 0.9 * (non_null or 1)
            and all(CODE_VALUE.match(str(s)) for s in samples)),
        "pii": bool(PII_NAME.search(name)) or any(EMAIL_VALUE.match(str(s)) for s in samples),
        "unique": bool(non_null) and distinct == non_null,
    }
    col["categorical"] = kind == "text" and not col["id_like"] and 0 < col["distinct"] <= CATEGORICAL_MAX
    # Domain vocabulary for word correction (kept LOCAL, never sent to the LLM as a list).
    if col["categorical"] and not re.search(r"e_?mail|passw|phone", name, re.I):
        vals = conn.execute(
            sa.text(f"SELECT DISTINCT {qc} FROM {q(table)} WHERE {qc} IS NOT NULL LIMIT {VOCAB_MAX_PER_COLUMN}")
        ).scalars().all()
        values[f"{table}.{name}"] = [str(v) for v in vals if 1 < len(str(v)) <= 60]
    return col


def _infer_relationships(conn, q, tables: dict, declared: list) -> list:
    """Infer FKs: same column name (or <table>_id -> table.id) whose target is unique,
    confirmed by checking that sampled values of the child column exist in the parent."""
    have = {(r["from"], r["to"]) for r in declared}
    out = []
    unique_cols = {(t, c["name"]) for t, info in tables.items() for c in info["columns"] if c["unique"]}
    for t, info in tables.items():
        for c in info["columns"]:
            if not c["id_like"] and not c["name"].lower().endswith(("_id", "id", "_name", "_key", "_code")):
                continue
            for t2, c2 in unique_cols:
                if t2 == t:
                    continue
                same_name = c2.lower() == c["name"].lower()
                table_id = c2.lower() == "id" and c["name"].lower() in (
                    f"{t2.lower()}_id", f"{t2.lower().rstrip('s')}_id")
                if not (same_name or table_id):
                    continue
                if (f"{t}.{c['name']}", f"{t2}.{c2}") in have:
                    continue
                if _overlap(conn, q, t, c["name"], t2, c2) >= 0.8:
                    out.append({"from": f"{t}.{c['name']}", "to": f"{t2}.{c2}", "how": "inferred"})
    return out


def _overlap(conn, q, t, c, t2, c2, n: int = 50) -> float:
    vals = conn.execute(
        sa.text(f"SELECT DISTINCT {q(c)} FROM {q(t)} WHERE {q(c)} IS NOT NULL LIMIT {n}")
    ).scalars().all()
    if not vals:
        return 0.0
    hit = conn.execute(
        sa.text(f"SELECT COUNT(DISTINCT {q(c2)}) FROM {q(t2)} WHERE {q(c2)} IN :vals").bindparams(
            sa.bindparam("vals", expanding=True)),
        {"vals": list(vals)},
    ).scalar()
    return (hit or 0) / len(vals)


def _date_range(tables: dict) -> dict:
    """Typical date span of the data, used to anchor relative phrases ('last quarter').
    A row-weighted MEDIAN of the per-column min/max is used, so one odd column (a far-future
    deadline) or a small reference table (employee birth dates) does not move the anchor."""
    los, his = [], []
    for info in tables.values():
        for c in info["columns"]:
            if c["kind"] in ("date", "date_text") and c["min"] and c["max"]:
                los.append((str(c["min"])[:10], info["rows"]))
                his.append((str(c["max"])[:10], info["rows"]))

    def wmedian(pairs):
        pairs.sort()
        half, acc = sum(w for _, w in pairs) / 2, 0
        for v, w in pairs:
            acc += w
            if acc >= half:
                return v
    return {"min": wmedian(los), "max": wmedian(his)} if his else {"min": None, "max": None}


def pii_columns(prof: dict) -> dict[str, set[str]]:
    """{table: {columns flagged as personal data}} - enforced by the SQL guard."""
    return {t: {c["name"] for c in info["columns"] if c["pii"]} for t, info in prof["tables"].items()}


def reference_periods(latest: str | None) -> str:
    """Exact date ranges for relative phrases, computed in code (LLMs get date maths wrong).
    `latest` is the anchor date of the data, e.g. '2018-10-17'."""
    if not latest:
        return ""
    import datetime as dt

    d = dt.date.fromisoformat(latest[:10])
    month_start = d.replace(day=1)
    last_month_end = month_start - dt.timedelta(days=1)
    q_start = dt.date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)
    lq_end = q_start - dt.timedelta(days=1)
    lq_start = dt.date(lq_end.year, 3 * ((lq_end.month - 1) // 3) + 1, 1)
    lq = (lq_end.month - 1) // 3 + 1
    year_ago = d - dt.timedelta(days=365)  # (safe on 29 February)
    week_start = d - dt.timedelta(days=d.weekday())  # Monday of the latest week
    return (f"latest date {d} (treat as 'today'); "
            f"last month = {last_month_end.replace(day=1)} to {last_month_end}; "
            f"last quarter = Q{lq} {lq_end.year}: {lq_start} to {lq_end}; "
            f"this year so far = {d.year}-01-01 to {d}; last year = {d.year - 1}-01-01 to {d.year - 1}-12-31; "
            f"last 12 months = {year_ago + dt.timedelta(days=1)} to {d}; "
            f"last 30 days = {d - dt.timedelta(days=29)} to {d}; "
            f"last week = {week_start - dt.timedelta(days=7)} to {week_start - dt.timedelta(days=1)} (Mon-Sun); "
            f"this week = {week_start} to {d}; last 7 days = {d - dt.timedelta(days=6)} to {d}")


# ---------------------------------------------------------------- text views
def table_card(prof: dict, table: str) -> str:
    """Short text used by the retriever to find relevant tables."""
    info = prof["tables"][table]
    words = [table.replace("_", " ")]
    for c in info["columns"]:
        words.append(c["name"].replace("_", " "))
        if c["categorical"] and not c["pii"]:
            words.extend(str(s) for s in c["samples"][:3])
    return " ".join(words)


def schema_text(prof: dict, tables: list[str]) -> str:
    """Compact schema description given to the LLM (only the selected tables)."""
    lines = []
    for t in tables:
        info = prof["tables"][t]
        lines.append(f"TABLE {t}  ({info['rows']} rows){'  PK: ' + ','.join(info['pk']) if info['pk'] else ''}")
        for c in info["columns"]:
            desc = f"  - {c['name']} {c['kind']}"
            if c["kind"] == "date_text":
                desc += " (date stored as text, cast before date maths)"
            if c["min"] is not None and c["kind"] != "text":
                desc += f" range {c['min']} .. {c['max']}"
            if c["pii"]:
                desc += " [personal data - do not list in bulk]"
            elif c["samples"] and c["kind"] in ("text", "bool"):
                desc += f" e.g. {', '.join(repr(str(s))[:40] for s in c['samples'][:4])}"
            if c["categorical"]:
                desc += f" ({c['distinct']} distinct)"
            lines.append(desc)
    rels = [r for r in prof["relationships"]
            if r["from"].split(".")[0] in tables and r["to"].split(".")[0] in tables]
    if rels:
        lines.append("JOINS: " + "; ".join(f"{r['from']} = {r['to']}" for r in rels))
    return "\n".join(lines)
