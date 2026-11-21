import pytest
import sqlalchemy as sa

from vda.sources import connect, load_csvs


def test_sqlite_is_read_only(shop_db):
    src = connect(str(shop_db), "shop")
    with pytest.raises(Exception):
        with src.engine.begin() as c:   # even bypassing the guard, writes fail
            c.execute(sa.text("DELETE FROM orders"))
    assert len(src.run("SELECT * FROM orders")) == 60


def test_csv_upload_becomes_read_only_duckdb(tmp_path, monkeypatch):
    monkeypatch.setattr("vda.sources.UPLOAD_DIR", tmp_path / "up")
    csv = tmp_path / "sales.csv"
    csv.write_text("region,sold_on,amount\nnorth,2024-01-05,10\nsouth,2024-02-01,20\n")
    src = load_csvs([csv], "sales")
    assert src.dialect == "duckdb"
    assert src.run("SELECT SUM(amount) AS total FROM sales").iloc[0, 0] == 30
    with pytest.raises(Exception):
        with src.engine.begin() as c:
            c.execute(sa.text("DELETE FROM sales"))
