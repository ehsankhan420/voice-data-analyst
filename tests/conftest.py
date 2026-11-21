"""Shared fixtures: a tiny shop database with NO declared keys (like raw CSV data) and a fake LLM."""
import sqlite3

import pytest

from vda import retriever
from vda.prompts import PLAN_SYSTEM, REPAIR_SYSTEM


@pytest.fixture(autouse=True)
def no_embeddings(monkeypatch, tmp_path):
    monkeypatch.setattr(retriever, "_EMBEDDER", False)        # BM25 only: fast, offline
    monkeypatch.setattr("vda.profiler.CACHE_DIR", tmp_path)   # never reuse profiles between tests


@pytest.fixture
def shop_db(tmp_path):
    path = tmp_path / "shop.db"
    con = sqlite3.connect(path)
    con.executescript("""
    CREATE TABLE customers (customer_id TEXT, customer_city TEXT, customer_state TEXT, customer_email TEXT);
    CREATE TABLE orders (order_id TEXT, customer_id TEXT, order_purchase_timestamp TEXT, order_status TEXT);
    CREATE TABLE order_items (order_id TEXT, product_id TEXT, price REAL);
    CREATE TABLE products (product_id TEXT, product_category TEXT);
    """)
    cities = ["sao paulo", "rio de janeiro", "belo horizonte", "curitiba", "salvador"]
    cats = ["health_beauty", "bed_bath_table", "sports_leisure", "computers_accessories"]
    for i in range(60):
        con.execute("INSERT INTO customers VALUES (?,?,?,?)",
                    (f"c{i}", cities[i % 5], ["SP", "RJ", "MG", "PR", "BA"][i % 5], f"user{i}@mail.com"))
        con.execute("INSERT INTO orders VALUES (?,?,?,?)",
                    (f"o{i}", f"c{i}", f"2018-{1 + i % 12:02d}-15 10:00:00", "delivered"))
        con.execute("INSERT INTO order_items VALUES (?,?,?)", (f"o{i}", f"p{i % 8}", 10.0 + i))
    for j in range(8):
        con.execute("INSERT INTO products VALUES (?,?)", (f"p{j}", cats[j % 4]))
    con.commit()
    con.close()
    return path


class FakeLLM:
    """Scripted LLM: returns queued plans / repairs, a fixed summary, and records prompts."""
    name = "fake:test"

    def __init__(self, plans=(), repairs=()):
        self.plans, self.repairs, self.calls = list(plans), list(repairs), []

    def json(self, system, user, schema):
        self.calls.append((system, user))
        if system == PLAN_SYSTEM:
            base = {"intent": "answer", "refusal_reason": "", "clarification_question": "", "is_followup": False,
                    "source": "shop", "sql": "", "chart_hint": "auto", "assumptions": ""}
            return {**base, **self.plans.pop(0)}
        if system == REPAIR_SYSTEM:
            return {"result_is_fine": False, "explanation": "fixed", **self.repairs.pop(0)}
        return {"speech": "Here is the answer."}


@pytest.fixture
def fake_llm():
    return FakeLLM
