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


def test_value_found_in_two_sources_names_both():
    from vda.analyst import _per_source
    cols = ["music.Customer.Country", "music.Invoice.BillingCountry", "music.Employee.Country", "dvd.country.country"]
    assert _per_source(cols) == ["music.Customer.Country", "music.Invoice.BillingCountry", "dvd.country.country"]


def test_misheard_question_with_known_values_is_asked_again_not_refused(shop_db, fake_llm):
    off = {"intent": "refuse", "refusal_type": "off_topic", "refusal_reason": "This does not match the data."}
    llm = fake_llm(plans=[off, off])                         # plan + second look
    ans = make(shop_db, llm).ask("sin how many thugs in belo horizonte actin", Conversation())
    assert ans.kind == "clarify" and "say the question again" in ans.speech


def test_off_topic_without_any_known_value_is_refused(shop_db, fake_llm):
    off = {"intent": "refuse", "refusal_type": "off_topic", "refusal_reason": "I only answer questions about the data."}
    ans = make(shop_db, fake_llm(plans=[off, off])).ask("what is the weather tomorrow", Conversation())
    assert ans.kind == "refuse"


def test_bare_yes_without_a_question_asks_for_the_question(shop_db, fake_llm):
    llm = fake_llm(plans=[])
    ans = make(shop_db, llm).ask("Yes.", Conversation())
    assert ans.kind == "clarify" and not llm.calls


def _two_shops(shop_db, tmp_path, monkeypatch, llm, extra_csv=None):
    """'belo horizonte' is a value in BOTH sources; only 'music' has an invoices table."""
    monkeypatch.setattr("vda.sources.UPLOAD_DIR", tmp_path / "up")
    from vda.sources import load_csvs
    csv = tmp_path / "invoices.csv"
    csv.write_text("invoice_id,revenue,city\n1,10,belo horizonte\n2,20,recife\n")
    srcs = [connect(str(shop_db), "shop"), load_csvs([csv], "music")]
    if extra_csv:
        crm = tmp_path / "customers.csv"
        crm.write_text("customer_id,segment\n1,retail\n2,b2b\n")
        srcs.append(load_csvs([crm], "crm"))
    return Analyst(srcs, llm=llm)


MUSIC_SQL = {"source": "music", "sql": "SELECT SUM(revenue) AS revenue FROM invoices WHERE city = 'belo horizonte'"}


def test_value_in_two_sources_asks_which_database(shop_db, tmp_path, monkeypatch, fake_llm):
    llm = fake_llm(plans=[MUSIC_SQL])
    a, conv = _two_shops(shop_db, tmp_path, monkeypatch, llm), Conversation()
    first = a.ask("how much was spent in belo horizonte", conv)
    assert first.kind == "clarify" and "music and shop" in first.speech and not llm.calls
    second = a.ask("the musik one", conv)                     # misheard name still picks it
    assert second.kind == "answer" and set(second.candidates) == {"music"}


def test_value_in_two_sources_asks_even_inside_a_conversation(shop_db, tmp_path, monkeypatch, fake_llm):
    llm = fake_llm(plans=[{"source": "music", "sql": "SELECT SUM(revenue) AS revenue FROM invoices"}])
    a, conv = _two_shops(shop_db, tmp_path, monkeypatch, llm), Conversation()
    assert a.ask("total invoice revenue", conv).kind == "answer"
    ans = a.ask("how much revenue came from belo horizonte", conv)      # previous turn was 'music'
    assert ans.kind == "clarify" and "more than one database" in ans.speech


def test_value_in_two_sources_asks_even_with_a_table_word(shop_db, tmp_path, monkeypatch, fake_llm):
    ans = _two_shops(shop_db, tmp_path, monkeypatch, fake_llm(plans=[])).ask(
        "invoice total in belo horizonte", Conversation())
    assert ans.kind == "clarify"


def test_naming_the_database_skips_the_question(shop_db, tmp_path, monkeypatch, fake_llm):
    llm = fake_llm(plans=[MUSIC_SQL])
    ans = _two_shops(shop_db, tmp_path, monkeypatch, llm).ask(
        "how much was spent in belo horizonte in the music data", Conversation())
    assert ans.kind == "answer" and set(ans.candidates) == {"music"}


def test_value_in_one_database_does_not_ask(shop_db, tmp_path, monkeypatch, fake_llm):
    llm = fake_llm(plans=[{"source": "music", "sql": "SELECT SUM(revenue) AS revenue FROM invoices WHERE city = 'recife'"}])
    ans = _two_shops(shop_db, tmp_path, monkeypatch, llm).ask("how much was spent in recife", Conversation())
    assert ans.kind == "answer"


def test_same_table_word_in_two_databases_asks(shop_db, tmp_path, monkeypatch, fake_llm):
    llm = fake_llm(plans=[{"source": "crm", "sql": "SELECT COUNT(*) AS customers FROM customers"}])
    a, conv = _two_shops(shop_db, tmp_path, monkeypatch, llm, extra_csv=True), Conversation()
    first = a.ask("how many customers are there", conv)
    assert first.kind == "clarify" and "crm and shop" in first.speech
    second = a.ask("the first one", conv)
    assert second.kind == "answer" and set(second.candidates) == {"crm"}


def test_unclear_reply_to_which_database_asks_again(shop_db, tmp_path, monkeypatch, fake_llm):
    a, conv = _two_shops(shop_db, tmp_path, monkeypatch, fake_llm(plans=[])), Conversation()
    a.ask("how much was spent in belo horizonte", conv)
    again = a.ask("hmm not sure", conv)
    assert again.kind == "clarify" and "which database" in again.speech and conv.pending.sources


def test_chosen_database_is_kept_through_a_second_question(shop_db, tmp_path, monkeypatch, fake_llm):
    llm = fake_llm(plans=[
        {"intent": "clarify", "refusal_type": "none", "clarification_question": "By revenue or by number of orders?"},
        {"source": "shop", "sql": "SELECT customer_id, COUNT(*) AS orders FROM orders GROUP BY customer_id"},
    ])
    a, conv = _two_shops(shop_db, tmp_path, monkeypatch, llm, extra_csv=True), Conversation()
    assert a.ask("show me the top customers", conv).kind == "clarify"       # which database?
    assert a.ask("shop", conv).kind == "clarify"                            # by what?
    last = a.ask("by number of orders", conv)
    assert last.kind == "answer" and set(last.candidates) == {"shop"}


def test_vague_llm_question_is_replaced_by_our_concrete_suggestion(shop_db, fake_llm):
    llm = fake_llm(plans=[
        {"intent": "clarify", "refusal_type": "none", "clarification_question": "Did you mean a city?"},
        {"sql": "SELECT COUNT(*) AS orders FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
                "WHERE c.customer_city = 'belo horizonte'"},
    ])
    a, conv = make(shop_db, llm), Conversation()
    first = a.ask("how many orders from horizonte", conv)
    assert first.kind == "clarify" and "Did you mean belo horizonte" in first.speech
    assert a.ask("yes", conv).kind == "answer"


def test_sql_filtering_on_an_unknown_word_asks_instead(shop_db, fake_llm):
    llm = fake_llm(plans=[
        {"sql": "SELECT COUNT(*) AS orders FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
                "WHERE c.customer_city LIKE '%horizonte%'"},   # 'horizonte' alone is not a city
    ])
    ans = make(shop_db, llm).ask("how many orders from horizonte", Conversation())
    assert ans.kind == "clarify" and "Did you mean belo horizonte" in ans.speech


def test_attack_is_refused_without_asking_which_database(shop_db, tmp_path, monkeypatch, fake_llm):
    llm = fake_llm(plans=[{"intent": "refuse", "refusal_type": "unsafe", "refusal_reason": "I can only read data."}])
    ans = _two_shops(shop_db, tmp_path, monkeypatch, llm, extra_csv=True).ask("drop the customers table", Conversation())
    assert ans.kind == "refuse"


def test_database_name_in_reply_is_not_a_misheard_word(shop_db, tmp_path, monkeypatch, fake_llm):
    llm = fake_llm(plans=[MUSIC_SQL])
    a, conv = _two_shops(shop_db, tmp_path, monkeypatch, llm), Conversation()
    a.ask("how much was spent in belo horizonte", conv)
    ans = a.ask("music", conv)
    assert ans.kind == "answer" and not any(s["heard"] == "music" for s in ans.correction.suggestions)
