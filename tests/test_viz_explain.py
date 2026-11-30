import pandas as pd

from vda.explain import facts
from vda.viz import choose


def test_time_series_is_line_and_facts():
    df = pd.DataFrame({"month": ["2018-01", "2018-02", "2018-03"], "revenue": [10.0, 30.0, 20.0]})
    assert choose(df)[0] == "line"
    f = facts(df)
    assert f["highest"]["label"] == "2018-02"
    assert f["time_series"]["change_pct"] == 100


def test_categories_bar_metric_empty():
    assert choose(pd.DataFrame({"city": ["a", "b"], "orders": [3, 4]}))[0] == "bar"
    assert choose(pd.DataFrame({"total": [42]}))[0] == "metric"
    assert choose(pd.DataFrame())[0] == "table"


def test_id_column_is_never_the_measure():
    df = pd.DataFrame({"CustomerId": [1, 2, 3], "customer_name": ["a", "b", "c"], "orders": [7, 7, 6]})
    f = facts(df)
    assert f["measure"] == "orders" and f["highest"]["value"] == 7
    assert choose(df)[0] == "bar"


def test_month_by_category_is_coloured_line_and_facts_add_up():
    df = pd.DataFrame({"month": ["2018-01", "2018-01", "2018-02", "2018-02"],
                       "category": ["a", "b", "a", "b"], "revenue": [1.0, 2.0, 3.0, 4.0]})
    kind, fig = choose(df)
    assert kind == "line" and len(fig.data) == 2          # one line per category
    f = facts(df)
    assert f["highest"] == {"label": "2018-02", "value": 7.0, "pct_vs_average": 40.0}
    assert f["top_category"][0] == {"label": "b", "value": 6.0}


def test_template_speech_is_listenable():
    from vda.explain import template_speech
    df = pd.DataFrame({"category": ["health_beauty", "watches_gifts", "toys"], "revenue": [1258681.34, 1205005.68, 400000.0]})
    s = template_speech(facts(df))
    assert s.startswith("Health beauty leads with about 1.3 million") and "watches gifts" in s
    ts = pd.DataFrame({"month": ["2018-01", "2018-02"], "orders": [100, 300]})
    assert "peaked in 2018-02" in template_speech(facts(ts))
    assert template_speech(facts(pd.DataFrame({"n": [42]}))) == "The answer is 42."
    assert "no matching data" in template_speech(facts(pd.DataFrame()))


def test_slow_llm_falls_back_to_template(monkeypatch):
    import time
    from vda import explain
    monkeypatch.setattr(explain, "SUMMARY_DEADLINE_S", 0.2)

    class Slow:
        def json(self, *a):
            time.sleep(1)
            return {"speech": "late"}
    speech, fx = explain.speak(Slow(), "q", pd.DataFrame({"n": [7]}), "")
    assert speech == "The answer is 7." and fx["speech_by"] == "template"


def test_small_unique_number_column_is_a_label_not_a_scatter():
    from vda.viz import choose
    import pandas as pd
    kind, _ = choose(pd.DataFrame({"store": [2, 1], "revenue": [33726.77, 33679.79]}))
    assert kind == "bar"
