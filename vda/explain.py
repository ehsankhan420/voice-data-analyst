"""Spoken explanation. The numbers are computed HERE in pandas (not by the LLM, which can
miscalculate); the LLM only turns these facts into 1-3 sentences that suit listening."""
import json
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from .prompts import SUMMARY_SCHEMA, SUMMARY_SYSTEM
from .viz import describe


def _r(x):
    if isinstance(x, float):
        return round(x, 2) if abs(x) < 100 else round(x)
    return x


def facts(df: pd.DataFrame) -> dict:
    f = {"rows": len(df), "columns": list(map(str, df.columns))}
    if df.empty:
        return f
    if df.shape == (1, 1):
        f["single_value"] = _r(df.iloc[0, 0].item() if hasattr(df.iloc[0, 0], "item") else df.iloc[0, 0])
        return f
    d = describe(df)
    label, series, values = d["label"], d["series"], d["values"]
    if not values:
        f["first_rows"] = df.head(3).astype(str).to_dict("records")
        return f
    y = values[0]
    f["measure"] = str(y)
    if label is None:
        f["total"] = _r(float(df[y].sum()))
        f["first_row"] = {k: _r(v) for k, v in df.iloc[0].to_dict().items()}
        return f
    # one number per label (if there is a second dimension, e.g. month x category, add it up)
    s = df.groupby(df[label].astype(str))[y].sum().astype(float)
    if not d["is_time"]:
        s = s.sort_values(ascending=False)
    f["label"] = str(label)
    f["total"], f["average_per_" + str(label)] = _r(s.sum()), _r(s.mean())
    hi, lo = s.idxmax(), s.idxmin()
    f["highest"] = {"label": hi, "value": _r(s[hi]),
                    "pct_vs_average": _r(100 * (s[hi] / s.mean() - 1)) if s.mean() else None}
    f["lowest"] = {"label": lo, "value": _r(s[lo])}
    if s.sum() > 0 and (s >= 0).all():
        f["highest_share_of_total_pct"] = _r(100 * s[hi] / s.sum())
    if d["is_time"] and len(s) >= 2:
        s = s.sort_index()
        first, last = s.iloc[0], s.iloc[-1]
        f["time_series"] = {"from": s.index[0], "to": s.index[-1], "first_value": _r(first), "last_value": _r(last),
                            "change_pct": _r(100 * (last / first - 1)) if first else None}
    else:
        f["top_3"] = [{"label": k, "value": _r(v)} for k, v in s.head(3).items()]
    if series is not None:
        by = df.groupby(df[series].astype(str))[y].sum().sort_values(ascending=False)
        f["breakdown_by"] = str(series)
        f["top_" + str(series)] = [{"label": k, "value": _r(float(v))} for k, v in by.head(3).items()]
    if len(values) > 1:
        f["other_measures"] = [str(v) for v in values[1:]]
    return f


def _say(x) -> str:
    """A number as it should be heard: 1258681.34 -> 'about 1.3 million'."""
    if not isinstance(x, (int, float)):
        return str(x).replace("_", " ")
    a = abs(x)
    if a >= 1e9:
        return f"about {x / 1e9:.1f} billion"
    if a >= 1e6:
        return f"about {x / 1e6:.1f} million"
    if a >= 1e4:
        return f"about {round(x / 1e3):,} thousand"
    return f"{x:,.0f}" if a >= 100 or float(x).is_integer() else f"{x:.2f}"


def template_speech(fx: dict) -> str:
    """Instant, deterministic sentence from the facts. Used when the LLM is slow or unavailable."""
    if not fx.get("rows"):
        return "I found no matching data. You could try a broader question."
    if "single_value" in fx:
        return f"The answer is {_say(fx['single_value'])}."
    hi = fx.get("highest")
    measure = str(fx.get("measure", "the value")).replace("_", " ")
    if not hi:
        return f"I found {fx['rows']} rows; they are shown in the table."
    if "time_series" in fx:
        ts = fx["time_series"]
        out = f"{measure.capitalize()} peaked in {hi['label']} at {_say(hi['value'])}"
        if hi.get("pct_vs_average") is not None:
            out += f", {abs(round(hi['pct_vs_average']))} percent above the average"
        return out + f". It went from {_say(ts['first_value'])} in {ts['from']} to {_say(ts['last_value'])} in {ts['to']}."
    out = f"{_say(hi['label']).capitalize()} leads with {_say(hi['value'])}"
    if fx.get("highest_share_of_total_pct") is not None and fx["rows"] > 1:
        out += f", {round(fx['highest_share_of_total_pct'])} percent of the total"
    others = [t["label"] for t in fx.get("top_3", [])[1:]]
    if others:
        out += ", followed by " + " and ".join(_say(o) for o in others)
    return out + "."


SUMMARY_DEADLINE_S = 4.0  # if the LLM has not phrased the answer by then, speak the template
_POOL = ThreadPoolExecutor(max_workers=2)


def speak(llm, question: str, df: pd.DataFrame, assumptions: str) -> tuple[str, dict]:
    fx = facts(df)
    user = (f"Question: {question}\nAssumptions: {assumptions or 'none'}\n"
            f"Facts (computed from the result):\n{json.dumps(fx, default=str)}")
    job = _POOL.submit(llm.json, SUMMARY_SYSTEM, user, SUMMARY_SCHEMA)
    try:
        speech = job.result(timeout=SUMMARY_DEADLINE_S)["speech"].strip()
        fx["speech_by"] = "llm"
    except Exception:  # too slow, busy or offline: the facts are already computed, so say them plainly
        speech = template_speech(fx)
        fx["speech_by"] = "template"
    return speech, fx
