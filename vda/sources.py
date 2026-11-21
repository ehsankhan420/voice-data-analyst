"""Data sources. A new database is connected with ONLY a connection string or a file.

Supported:
  * any SQLAlchemy URL (postgresql://..., sqlite:///..., mysql://... if a driver is installed)
  * a .db / .sqlite / .sqlite3 file  -> SQLite
  * a .duckdb file                   -> DuckDB
  * one or more .csv files           -> loaded into a DuckDB file (types and dates inferred)

Every connection is opened READ-ONLY (defence in depth, the SQL guard is the other layer).
"""
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from .config import ROOT, SETTINGS

UPLOAD_DIR = ROOT / "data" / "uploads"

# SQLAlchemy dialect name -> sqlglot dialect name
SQLGLOT_DIALECT = {
    "postgresql": "postgres",
    "sqlite": "sqlite",
    "duckdb": "duckdb",
    "mysql": "mysql",
    "mariadb": "mysql",
    "mssql": "tsql",
    "oracle": "oracle",
}


@dataclass
class Source:
    name: str
    url: str  # display form, password hidden
    engine: sa.Engine = field(repr=False)

    @property
    def kind(self) -> str:
        return self.engine.dialect.name

    @property
    def dialect(self) -> str:
        return SQLGLOT_DIALECT.get(self.kind, self.kind)

    def run(self, sql: str, timeout_s: int | None = None) -> pd.DataFrame:
        """Execute a (guarded) SELECT and return a DataFrame. Aborts after timeout_s."""
        timeout_s = timeout_s or SETTINGS.query_timeout_s
        with self.engine.connect() as conn:
            raw = conn.connection.driver_connection
            timer = None
            if self.kind == "sqlite":
                import time

                deadline = time.monotonic() + timeout_s
                raw.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
            elif self.kind == "duckdb":
                timer = threading.Timer(timeout_s, raw.interrupt)
                timer.start()
            try:
                return pd.read_sql_query(sa.text(sql), conn)
            finally:
                if timer:
                    timer.cancel()
                if self.kind == "sqlite":
                    raw.set_progress_handler(None, 0)


def _safe_name(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]+", "_", text).strip("_").lower() or "source"


def connect(spec: str, name: str | None = None) -> Source:
    """Open a read-only source from a connection string or a file path."""
    spec = spec.strip().strip('"')
    path = Path(spec)
    if not path.is_absolute():
        path = ROOT / spec
    suffix = path.suffix.lower()

    if "://" not in spec:
        if not path.exists():
            raise FileNotFoundError(f"No such file: {path}")
        if suffix == ".csv":
            return load_csvs([path], name or path.stem)
        if suffix in (".db", ".sqlite", ".sqlite3"):
            engine = sa.create_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
            return Source(name or _safe_name(path.stem), f"sqlite: {path.name}", engine)
        if suffix == ".duckdb":
            engine = sa.create_engine(f"duckdb:///{path.as_posix()}", connect_args={"read_only": True})
            return Source(name or _safe_name(path.stem), f"duckdb: {path.name}", engine)
        raise ValueError(f"Unsupported file type '{suffix}'. Use .db/.sqlite/.duckdb/.csv or a connection URL.")

    url = make_url(spec)
    connect_args = {}
    if url.get_backend_name() == "postgresql":
        ms = SETTINGS.query_timeout_s * 1000
        connect_args["options"] = f"-c default_transaction_read_only=on -c statement_timeout={ms}"
    engine = sa.create_engine(url, connect_args=connect_args, pool_pre_ping=True)
    with engine.connect():  # fail fast on a bad URL/password
        pass
    display = url.render_as_string(hide_password=True)
    return Source(name or _safe_name(url.database or url.get_backend_name()), display, engine)


def load_csvs(paths: list[Path], name: str) -> Source:
    """Load CSV files (one table each) into a DuckDB file, then reopen it read-only."""
    import duckdb

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    name = _safe_name(name)
    db_path = UPLOAD_DIR / f"{name}.duckdb"
    if db_path.exists():
        db_path.unlink()
    con = duckdb.connect(str(db_path))
    try:
        for p in paths:
            table = _safe_name(Path(p).stem)
            con.execute(
                f'CREATE TABLE "{table}" AS SELECT * FROM read_csv_auto(?, sample_size=-1)', [str(p)]
            )
    finally:
        con.close()
    engine = sa.create_engine(f"duckdb:///{db_path.as_posix()}", connect_args={"read_only": True})
    return Source(name, f"csv upload: {', '.join(Path(p).name for p in paths)}", engine)


def connect_from_settings() -> list[Source]:
    """Connect the sources listed in VDA_SOURCES (errors are returned, not raised)."""
    out = []
    for spec in filter(None, (s.strip() for s in SETTINGS.sources.split(","))):
        try:
            out.append(connect(spec))
        except Exception as e:  # noqa: BLE001 - shown in the UI
            print(f"[sources] could not connect {spec}: {e}")
    return out
