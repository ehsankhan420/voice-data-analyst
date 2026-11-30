"""Self repair: detect failed or suspicious results and ask the LLM to fix the query."""
import re

import pandas as pd
import sqlglot
from sqlglot import exp

from .prompts import REPAIR_SCHEMA, REPAIR_SYSTEM

MONEY_OR_COUNT = re.compile(r"(count|total|revenue|sales|orders|qty|quantity|amount|price|sum|num)", re.I)
PLURAL_QUESTION = re.compile(r"\b(top \d*|each|per|by (month|year|week|day|category|state|city|country|region))\b", re.I)


def suspicious(df: pd.DataFrame, question: str) -> str | None:
    """Return a description of what looks wrong, or None if the result looks plausible."""
    if df.empty:
        return "The query returned no rows."
    if df.isna().all().any():
        cols = [c for c in df.columns if df[c].isna().all()]
        return f"Column(s) {cols} are entirely NULL."
    for c in df.select_dtypes("number").columns:
        if MONEY_OR_COUNT.search(str(c)) and (df[c] < 0).any():
            return f"Column '{c}' has negative values, which is unlikely for a count or amount."
    if len(df) == 1 and df.shape[1] > 1 and PLURAL_QUESTION.search(question):
        return "The question asks for a breakdown, but only one row came back."
    return None


def bad_join(sql: str, dialect: str, relationships: list[dict]) -> str | None:
    """A JOIN between two tables whose key is known, but on other columns
    (country.country_id = city.city_id instead of city.country_id) gives silently wrong numbers."""
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return None
    alias = {t.alias_or_name.lower(): t.name.lower() for t in tree.find_all(exp.Table)}
    known = set()
    for r in relationships:
        a, b = r["from"].lower(), r["to"].lower()
        known |= {(a, b), (b, a)}
    related = {frozenset((a.split(".")[0], b.split(".")[0])) for a, b in known}
    for join in tree.find_all(exp.Join):
        on = join.args.get("on")
        for eq in (on.find_all(exp.EQ) if on is not None else []):
            left, right = eq.left, eq.right
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column) and left.table and right.table):
                continue
            lt, rt = alias.get(left.table.lower(), left.table.lower()), alias.get(right.table.lower(), right.table.lower())
            pair = (f"{lt}.{left.name.lower()}", f"{rt}.{right.name.lower()}")
            if lt != rt and frozenset((lt, rt)) in related and pair not in known:
                keys = "; ".join(f"{a} = {b}" for a, b in sorted(known) if a.split(".")[0] == lt and b.split(".")[0] == rt)
                return f"The join {pair[0]} = {pair[1]} does not use the key that links these tables ({keys})."
    return None


def ask_repair(llm, question: str, schema: str, dialect: str, sql: str, problem: str) -> dict:
    user = (f"Dialect: {dialect}\n\nSchema:\n{schema}\n\nQuestion: {question}\n\n"
            f"Query that was run:\n{sql}\n\nWhat went wrong: {problem}")
    return llm.json(REPAIR_SYSTEM, user, REPAIR_SCHEMA)
