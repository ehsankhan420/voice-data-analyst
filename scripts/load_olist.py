"""Load the Olist Brazilian E-Commerce CSVs (Kaggle) into PostgreSQL and/or SQLite.

  python scripts/load_olist.py --target postgres        (password from PG_ADMIN_PASSWORD in .env)
  python scripts/load_olist.py --target sqlite

PostgreSQL: creates database `olist` and a READ-ONLY login role `analyst_ro` (SELECT only,
default_transaction_read_only=on). The app connects with that role.
No primary/foreign keys are declared on purpose: like raw CSV data, the app must infer joins.
"""
import argparse
import io
import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import sqlalchemy as sa
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def default_admin_url() -> str:
    """postgres superuser URL; the password can be kept in .env as PG_ADMIN_PASSWORD."""
    pw = quote(os.getenv("PG_ADMIN_PASSWORD", "postgres"), safe="")
    return os.getenv("PG_ADMIN_URL") or f"postgresql://postgres:{pw}@localhost:5432/postgres"


def table_name(csv: Path) -> str:
    n = csv.stem.lower()
    n = n.removeprefix("olist_").removesuffix("_dataset")
    return n


def read(csv: Path) -> pd.DataFrame:
    df = pd.read_csv(csv)
    for c in df.columns:
        if "date" in c or "timestamp" in c:
            df[c] = pd.to_datetime(df[c], errors="coerce")
    return df


def load_postgres(frames: dict, admin_url: str, ro_password: str):
    # psycopg2 driver explicitly: its cursor has copy_expert() for fast bulk loading
    admin_url = sa.engine.make_url(admin_url).set(drivername="postgresql+psycopg2")
    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        if not c.execute(sa.text("SELECT 1 FROM pg_database WHERE datname='olist'")).scalar():
            c.execute(sa.text("CREATE DATABASE olist"))
        if not c.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname='analyst_ro'")).scalar():
            c.execute(sa.text(f"CREATE ROLE analyst_ro LOGIN PASSWORD '{ro_password}'"))
    url = admin_url.set(database="olist")
    eng = sa.create_engine(url)
    for name, df in frames.items():
        print(f"postgres: {name} ({len(df)} rows)")
        df.head(0).to_sql(name, eng, if_exists="replace", index=False)
        buf = io.StringIO()
        df.to_csv(buf, index=False, header=False)
        buf.seek(0)
        raw = eng.raw_connection()
        try:
            with raw.cursor() as cur:
                cur.copy_expert(f'COPY "{name}" FROM STDIN WITH (FORMAT csv)', buf)
            raw.commit()
        finally:
            raw.close()
    with eng.begin() as c:
        c.execute(sa.text("GRANT CONNECT ON DATABASE olist TO analyst_ro"))
        c.execute(sa.text("GRANT USAGE ON SCHEMA public TO analyst_ro"))
        c.execute(sa.text("GRANT SELECT ON ALL TABLES IN SCHEMA public TO analyst_ro"))
        c.execute(sa.text("ALTER ROLE analyst_ro SET default_transaction_read_only = on"))
        c.execute(sa.text("ANALYZE"))
    print(f"done -> postgresql://analyst_ro:{ro_password}@{url.host}:{url.port or 5432}/olist")


def load_sqlite(frames: dict, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as con:
        for name, df in frames.items():
            print(f"sqlite: {name} ({len(df)} rows)")
            out = df.copy()
            for c in out.select_dtypes("datetime").columns:
                out[c] = out[c].dt.strftime("%Y-%m-%d %H:%M:%S")
            out.to_sql(name, con, if_exists="replace", index=False)
    print(f"done -> {path}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", default=str(ROOT / "data" / "raw" / "olist"))
    ap.add_argument("--target", choices=["postgres", "sqlite", "both"], default="postgres")
    ap.add_argument("--pg-admin-url", default=None, help="default: built from PG_ADMIN_PASSWORD in .env")
    ap.add_argument("--ro-password", default="analyst_ro")
    ap.add_argument("--sqlite-path", default=str(ROOT / "data" / "olist.db"))
    a = ap.parse_args()

    csvs = sorted(Path(a.csv_dir).glob("*.csv"))
    if not csvs:
        sys.exit(f"No CSV files in {a.csv_dir}. Download the Kaggle zip and unzip it there.")
    frames = {table_name(p): read(p) for p in csvs}
    if a.target in ("postgres", "both"):
        load_postgres(frames, a.pg_admin_url or default_admin_url(), a.ro_password)
    if a.target in ("sqlite", "both"):
        load_sqlite(frames, Path(a.sqlite_path))


if __name__ == "__main__":
    main()
