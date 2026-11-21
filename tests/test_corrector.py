from vda.corrector import Corrector
from vda.profiler import profile
from vda.sources import connect


def corrector(shop_db):
    return Corrector([profile(connect(str(shop_db), "shop"))])


def test_fixes_misheard_city(shop_db):
    r = corrector(shop_db).correct("how many orders came from sao paolo")
    assert "sao paulo" in r.text
    assert r.corrections[0].value == "sao paulo"


def test_fixes_multiword_underscore_values(shop_db):
    r = corrector(shop_db).correct("revenue for health beuty products")
    assert "health_beauty" in r.text


def test_exact_value_recognised_not_changed(shop_db):
    r = corrector(shop_db).correct("orders from curitiba")
    assert r.text == "orders from curitiba"
    assert any(m.value == "curitiba" for m in r.matches)


def test_common_and_schema_words_untouched(shop_db):
    q = "show total price by month for each customer state"
    assert corrector(shop_db).correct(q).text == q


def test_emails_never_in_vocabulary(shop_db):
    assert not any("@" in k for k in corrector(shop_db).keys)


def _toy():
    """Minimal profile: values as they appear in real, dirty data."""
    return Corrector([{
        "source": "toy",
        "tables": {"shippers": {"columns": [{"name": "company_name"}]},
                   "orders": {"columns": [{"name": "status"}, {"name": "city"}]}},
        "values": {"artists.name": ["AC/DC", "Led Zeppelin"], "genres.name": ["Alternative & Punk"],
                   "orders.status": ["shipped", "delivered"],
                   "customers.city": ["belo horizonte"], "sellers.city": ["belo horizonte", "belo horizont"],
                   "geo.city": ["belo horizonte", "sao paulo", "sao paluo"]},
    }])


def test_spoken_symbols_match_stored_spelling():
    c = _toy()
    assert c.correct("sales for AC slash DC").text == "sales for AC/DC"
    assert c.correct("revenue of alternative and punk").text == "revenue of Alternative & Punk"


def test_dirty_variant_maps_to_main_spelling():
    r = _toy().correct("customers in belo horizont")
    assert r.text == "customers in belo horizonte" and "belo horizont" in r.matches[0].variants


def test_spelling_variants_are_not_an_ambiguity():
    r = _toy().correct("orders from sao paolo")
    assert r.text == "orders from sao paulo" and not r.ambiguities


def test_plural_schema_words_are_protected():
    q = "which shipper delivers the most orders"
    assert _toy().correct(q).text == q
