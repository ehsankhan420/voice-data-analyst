"""Download the Northwind sample database (SQLite port) -> data/northwind.db.
Used only as the "never seen during development" database for the generality check.
Source: https://github.com/jpwhite3/northwind-SQLite3 (MIT licence, (c) JP White)."""
import urllib.request
from pathlib import Path

URL = "https://github.com/jpwhite3/northwind-SQLite3/raw/main/dist/northwind.db"
DEST = Path(__file__).resolve().parent.parent / "data" / "northwind.db"

if __name__ == "__main__":
    DEST.parent.mkdir(parents=True, exist_ok=True)
    if DEST.exists():
        print(f"already there: {DEST}")
    else:
        urllib.request.urlretrieve(URL, DEST)
        print(f"saved {DEST} ({DEST.stat().st_size // 1024} KB)")
