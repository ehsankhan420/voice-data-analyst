"""Pick a suitable chart for a result (rule based, works for any table shape)."""
import re

import pandas as pd
import plotly.express as px

TIME_NAME = re.compile(r"^(date|day|week|month|quarter|year|period|time|year_month|month_year|ym)$|_(date|month|day|year|at)$", re.I)
TIME_VALUE = re.compile(r"^\d{4}(-\d{2}){0,2}( .*)?$|^\d{4}-Q\d$")
ID_NAME = re.compile(r"(^id$|_id$|[a-z]Id$|_key$|_code$|_prefix$)")
MAX_SERIES = 8


def _is_time(df: pd.DataFrame, col) -> bool:
    s = df[col]
    if pd.api.types.is_datetime64_any_dtype(s):
        return True
    if TIME_NAME.search(str(col)) and pd.api.types.is_numeric_dtype(s):
        return True  # year = 2018, month = 3
    # a column NAMED 'day' that holds 'Sat', 'Sun' is a category, not a time axis
    return bool(len(s)) and s.astype(str).str.match(TIME_VALUE).mean() > 0.8


def describe(df: pd.DataFrame) -> dict:
    """Split columns into: label (x axis), optional series (colour), numeric values (measures).
    Numeric columns that look like identifiers (CustomerId, zip_code_prefix) are never measures."""
    numeric = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])]
    ids = [c for c in numeric if ID_NAME.search(str(c))]
    values = [c for c in numeric if c not in ids]
    # an integer year/month column is a time label, not a measure
    time_nums = [c for c in values if TIME_NAME.search(str(c))]
    if time_nums and len(values) > 1:
        values = [c for c in values if c not in time_nums]
    labels = [c for c in df.columns if c not in numeric] + time_nums
    times = [c for c in labels if _is_time(df, c)]
    label = times[0] if times else (labels[0] if labels else (ids[0] if ids and values else None))
    if label is None and len(values) >= 2 and len(df) <= 30:
        first = df[values[0]]  # store 1, store 2 ... a small unique whole-number column is a label
        if first.is_unique and (first.dropna() % 1 == 0).all():
            label, values = values[0], values[1:]
    others = [c for c in labels if c != label]
    series = others[0] if others and df[others[0]].nunique() > 1 else None
    return {"label": label, "series": series, "values": values, "is_time": bool(times)}


def choose(df: pd.DataFrame, hint: str = "auto") -> tuple[str, object]:
    """Return (chart_kind, plotly_figure_or_None). 'metric' and 'table' have no figure."""
    if df is None or df.empty:
        return "table", None
    d = describe(df)
    label, series, values = d["label"], d["series"], d["values"]
    if df.shape == (1, 1) or (len(df) == 1 and values):  # one row: a single number to show
        return "metric", None
    if not values:
        return "table", None
    y = values[0]
    if label is None:
        if len(values) >= 2:
            return "scatter", px.scatter(df, x=values[0], y=values[1])
        return "table", None
    plot_df = df.copy()
    plot_df[label] = plot_df[label].astype(str)
    if series is not None:  # keep the biggest series only, so the chart stays readable
        top = plot_df.groupby(series)[y].sum().nlargest(MAX_SERIES).index
        plot_df = plot_df[plot_df[series].isin(top)]
        plot_df[series] = plot_df[series].astype(str)
    if d["is_time"] or hint == "line":
        plot_df = plot_df.sort_values(label)
        if series is not None:
            return "line", px.line(plot_df, x=label, y=y, color=series, markers=True)
        return "line", px.line(plot_df, x=label, y=values[:3], markers=True)
    if len(plot_df) > 60:
        return "table", None
    if hint == "pie" and series is None and len(df) <= 6 and (df[y] >= 0).all():
        return "pie", px.pie(plot_df, names=label, values=y)
    if hint == "scatter" and len(values) >= 2:
        return "scatter", px.scatter(plot_df, x=values[0], y=values[1], hover_name=label)
    if series is not None:
        return "bar", px.bar(plot_df, x=label, y=y, color=series, barmode="group")
    if len(plot_df) <= 30:
        horizontal = plot_df[label].str.len().max() > 12
        fig = (px.bar(plot_df, y=label, x=y, orientation="h") if horizontal else px.bar(plot_df, x=label, y=y))
        if horizontal:
            fig.update_yaxes(autorange="reversed")
        return "bar", fig
    return "table", None
