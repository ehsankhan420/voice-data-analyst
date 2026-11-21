from vda.profiler import profile, schema_text
from vda.sources import connect


def test_profile_infers_relationships_and_flags(shop_db):
    prof = profile(connect(str(shop_db), "shop"))
    rels = {(r["from"], r["to"]) for r in prof["relationships"]}
    assert ("orders.customer_id", "customers.customer_id") in rels
    assert ("order_items.product_id", "products.product_id") in rels
    cols = {c["name"]: c for c in prof["tables"]["customers"]["columns"]}
    assert cols["customer_email"]["pii"]
    assert cols["customer_city"]["categorical"]
    ts = {c["name"]: c for c in prof["tables"]["orders"]["columns"]}["order_purchase_timestamp"]
    assert ts["kind"] == "date_text"
    assert prof["date_range"]["max"] == "2018-12-15"


def test_schema_text_hides_pii_samples(shop_db):
    prof = profile(connect(str(shop_db), "shop"))
    text = schema_text(prof, ["customers", "orders"])
    assert "@mail.com" not in text
    assert "JOINS:" in text
