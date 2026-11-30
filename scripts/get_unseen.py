"""Download data that was NEVER used while building the system -> data/unseen/
(used for the unseen-data test in docs/unseen_data_test.md).

  sakila.db  - DVD rental shop, 16 tables. SQLite port of the Sakila sample database,
               https://github.com/jOOQ/sakila (BSD licence; Sakila (c) Oracle).
  taxis.csv  - 6,433 New York taxi trips, March 2019 (from NYC TLC open data), and
  tips.csv   - 244 restaurant bills and tips; both from https://github.com/mwaskom/seaborn-data
"""
import sqlite3
import urllib.request
from pathlib import Path

DEST = Path(__file__).resolve().parent.parent / "data" / "unseen"
SAKILA = "https://raw.githubusercontent.com/jOOQ/sakila/main/sqlite-sakila-db/sqlite-sakila-"
CSVS = {"taxis.csv": "https://raw.githubusercontent.com/mwaskom/seaborn-data/master/taxis.csv",
        "tips.csv": "https://raw.githubusercontent.com/mwaskom/seaborn-data/master/tips.csv"}


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url) as r:
        return r.read()


if __name__ == "__main__":
    DEST.mkdir(parents=True, exist_ok=True)
    for name, url in CSVS.items():
        if not (DEST / name).exists():
            (DEST / name).write_bytes(fetch(url))
    db = DEST / "sakila.db"
    if not db.exists():
        con = sqlite3.connect(db)
        for part in ("schema.sql", "insert-data.sql"):  # plain CREATE TABLE / INSERT statements
            con.executescript(fetch(SAKILA + part).decode("utf-8"))
        con.commit()
        con.close()
    print("ready:", sorted(p.name for p in DEST.iterdir()))
