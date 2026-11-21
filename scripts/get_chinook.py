"""Download the Chinook sample database (a digital music store, SQLite) -> data/chinook.db.
Source: https://github.com/lerocha/chinook-database (MIT licence, (c) Luis Rocha)."""
import urllib.request
from pathlib import Path

URL = "https://github.com/lerocha/chinook-database/raw/master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite"
DEST = Path(__file__).resolve().parent.parent / "data" / "chinook.db"

if __name__ == "__main__":
    DEST.parent.mkdir(parents=True, exist_ok=True)
    if DEST.exists():
        print(f"already there: {DEST}")
    else:
        urllib.request.urlretrieve(URL, DEST)
        print(f"saved {DEST} ({DEST.stat().st_size // 1024} KB)")
