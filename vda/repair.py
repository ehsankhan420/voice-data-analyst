"""Self repair: detect failed or suspicious results and ask the LLM to fix the query."""
import re

import pandas as pd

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


def ask_repair(llm, question: str, schema: str, dialect: str, sql: str, problem: str) -> dict:
    user = (f"Dialect: {dialect}\n\nSchema:\n{schema}\n\nQuestion: {question}\n\n"
            f"Query that was run:\n{sql}\n\nWhat went wrong: {problem}")
    return llm.json(REPAIR_SYSTEM, user, REPAIR_SCHEMA)
