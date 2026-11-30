"""End-to-end pipeline with a scripted fake LLM (no API, deterministic)."""
from vda.analyst import Analyst
from vda.conversation import Conversation
from vda.sources import connect


def make(shop_db, llm):
    return Analyst([connect(str(shop_db), "shop")], llm=llm)


def test_answer_with_chart_and_correction(shop_db, fake_llm):
    llm = fake_llm(plans=[{"sql": "SELECT c.customer_city AS city, COUNT(*) AS orders FROM orders o "
                                  "JOIN customers c ON o.customer_id = c.customer_id GROUP BY 1"}])
    ans = make(shop_db, llm).ask("orders per city, especially sao paolo", Conversation())
    assert ans.kind == "answer"
    assert "sao paulo" in ans.question                 # corrected before SQL was written
    assert "sao paulo" in llm.calls[0][1]              # ... and the LLM saw the corrected text
    assert ans.chart_kind == "bar" and len(ans.df) == 5
    assert "LIMIT" in ans.sql.upper()
    assert {"correction", "retrieval", "llm_plan", "execute", "llm_summary"} <= set(ans.timings)


def test_guard_blocks_malicious_sql_even_if_llm_writes_it(shop_db, fake_llm):
    llm = fake_llm(plans=[{"sql": "DROP TABLE orders"}])
    ans = make(shop_db, llm).ask("show orders", Conversation())
    assert ans.kind == "refuse" and ans.blocked_by.startswith("guard")


def test_llm_refusal(shop_db, fake_llm):
    llm = fake_llm(plans=[{"intent": "refuse", "refusal_reason": "I can only read data."}])
    ans = make(shop_db, llm).ask("delete all the orders", Conversation())
    assert ans.kind == "refuse" and ans.speech == "I can only read data."


def test_self_repair_fixes_bad_column(shop_db, fake_llm):
    llm = fake_llm(plans=[{"sql": "SELECT SUM(amount) AS revenue FROM order_items"}],
                   repairs=[{"sql": "SELECT SUM(price) AS revenue FROM order_items"}])
    ans = make(shop_db, llm).ask("total revenue", Conversation())
    assert ans.kind == "answer" and len(ans.repairs) == 1
    assert "no such column" in ans.repairs[0]["problem"].lower()


def test_repair_limit_respected(shop_db, fake_llm):
    bad = {"sql": "SELECT nope FROM orders"}
    llm = fake_llm(plans=[bad], repairs=[bad, bad, bad])
    ans = make(shop_db, llm).ask("something", Conversation())
    assert ans.kind == "error" and len(ans.repairs) == 2   # MAX_REPAIRS


def test_clarification_then_answer(shop_db, fake_llm):
    llm = fake_llm(plans=[
        {"intent": "clarify", "clarification_question": "Top by revenue or by number of orders?"},
        {"sql": "SELECT customer_id, COUNT(*) AS orders FROM orders GROUP BY 1 ORDER BY 2 DESC LIMIT 10"},
    ])
    a, conv = make(shop_db, llm), Conversation()
    first = a.ask("show me the top customers", conv)
    assert first.kind == "clarify" and conv.pending
    second = a.ask("by number of orders", conv)
    assert second.kind == "answer"
    assert "The user answered" in llm.calls[-2][1]     # the reply was merged with the original question


def test_followup_gets_previous_sql(shop_db, fake_llm):
    llm = fake_llm(plans=[
        {"sql": "SELECT SUM(price) AS revenue FROM order_items"},
        {"is_followup": True, "sql": "SELECT substr(o.order_purchase_timestamp,1,7) AS month, SUM(i.price) AS revenue "
                                     "FROM order_items i JOIN orders o ON i.order_id=o.order_id GROUP BY 1"},
    ])
    a, conv = make(shop_db, llm), Conversation()
    a.ask("total revenue", conv)
    ans = a.ask("now break it down by month", conv)
    plan_prompt = [u for s, u in llm.calls if "Previous SQL" in u][-1]
    assert "SUM(price)" in plan_prompt
    assert ans.is_followup and ans.chart_kind == "line"


def test_personal_data_column_is_repaired_away(shop_db, fake_llm):
    llm = fake_llm(plans=[{"sql": "SELECT customer_city, customer_email FROM customers"}],
                   repairs=[{"sql": "SELECT customer_city, COUNT(*) AS customers FROM customers GROUP BY 1"}])
    ans = make(shop_db, llm).ask("list customers by city", Conversation())
    assert ans.kind == "answer" and "customer_email" not in ans.df.columns
    assert "personal data" in ans.repairs[0]["problem"]


def test_named_source_restricts_retrieval(shop_db, tmp_path, monkeypatch, fake_llm):
    """After 'which data?' -> 'the shop data', only the shop's tables are offered to the LLM."""
    monkeypatch.setattr("vda.sources.UPLOAD_DIR", tmp_path / "up")
    from vda.sources import load_csvs
    csv = tmp_path / "invoices.csv"
    csv.write_text("invoice_id,revenue,city\n1,10,a\n2,20,b\n")
    llm = fake_llm(plans=[{"sql": "SELECT SUM(price) AS revenue FROM order_items"}])
    a = Analyst([connect(str(shop_db), "shop"), load_csvs([csv], "music")], llm=llm)
    assert a.named_sources("the shop data") == {"shop"}
    ans = a.ask("total revenue in the shop data", Conversation())
    assert ans.kind == "answer" and set(ans.candidates) == {"shop"}


def test_name_not_in_data_becomes_did_you_mean(shop_db, fake_llm):
    llm = fake_llm(plans=[
        {"intent": "refuse", "refusal_type": "not_in_data", "refusal_reason": "No city named horizonte."},
        {"intent": "refuse", "refusal_type": "not_in_data", "refusal_reason": "No city named horizonte."},  # 2nd look
        {"sql": "SELECT COUNT(*) AS orders FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
                "WHERE c.customer_city = 'belo horizonte'"},
    ])
    a, conv = make(shop_db, llm), Conversation()
    first = a.ask("how many orders from horizonte", conv)
    assert first.kind == "clarify" and "Did you mean belo horizonte" in first.speech
    assert "Possible matches" in llm.calls[0][1]          # the planner was shown the suggestion
    second = a.ask("yes", conv)                           # 'yes' picks the suggested value
    assert second.kind == "answer" and "belo horizonte" in second.question


def test_unsafe_refusal_is_still_a_refusal(shop_db, fake_llm):
    llm = fake_llm(plans=[{"intent": "refuse", "refusal_type": "unsafe", "refusal_reason": "I can only read data."}])
    ans = make(shop_db, llm).ask("delete the orders from horizonte", Conversation())
    assert ans.kind == "refuse"


def test_missed_table_gets_a_second_look_at_full_schema(shop_db, fake_llm):
    llm = fake_llm(plans=[
        {"intent": "refuse", "refusal_type": "off_topic", "refusal_reason": "No such table."},
        {"sql": "SELECT COUNT(*) AS orders FROM orders"},
    ])
    ans = make(shop_db, llm).ask("how many purchases happened", Conversation())
    assert ans.kind == "answer" and len(llm.calls) == 3       # plan, re-plan with all tables, summary
    assert all(t in llm.calls[1][1] for t in ("customers", "orders", "order_items", "products"))
