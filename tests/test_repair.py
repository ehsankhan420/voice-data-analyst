"""The join check used before running a query."""
from vda.repair import bad_join



RELS = [{"from": "city.country_id", "to": "country.country_id"}, {"from": "address.city_id", "to": "city.city_id"}]


def test_join_on_the_wrong_key_is_flagged():
    sql = ("SELECT SUM(1) FROM country AS co JOIN city AS ci ON co.country_id = ci.city_id "
           "JOIN address AS a ON ci.city_id = a.city_id")
    problem = bad_join(sql, "sqlite", RELS)
    assert problem and "country.country_id = city.country_id" in problem


def test_join_on_the_known_key_is_fine():
    sql = ("SELECT SUM(1) FROM country JOIN city ON city.country_id = country.country_id "
           "JOIN address ON address.city_id = city.city_id")
    assert bad_join(sql, "sqlite", RELS) is None
