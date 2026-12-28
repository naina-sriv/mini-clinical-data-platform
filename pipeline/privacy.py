import hashlib
import hmac
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path

IDENTIFYING_COLUMNS = (
    "Id",
    "SSN",
    "DRIVERS",
    "PASSPORT",
    "FIRST",
    "LAST",
    "MAIDEN",
    "ADDRESS",
    "ZIP",
    "BIRTHPLACE",
    "LAT",
    "LON",
)
_DATA_TABLES = ("patient", "condition", "medication", "ingredient", "observation")


def load_key(path):
    if os.environ.get("CDP_SECRET"):
        return os.environ["CDP_SECRET"].encode()
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(secrets.token_hex(32), encoding="utf-8")
    key = path.read_text(encoding="utf-8").strip()
    if not key:
        raise SystemExit(f"Key file {path} is empty; delete it and run again.")
    return key.encode()


def _digest(key, purpose, value):
    return hmac.new(key, f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def pseudonym(key, patient_id):
    return "P" + _digest(key, "id", patient_id)[:16]


def date_shift(key, patient_id):
    return timedelta(days=-(int(_digest(key, "shift", patient_id), 16) % 365 + 1))


def find_leaks(db, identifiers):
    words = {i.lower() for i in identifiers if len(i) >= 3 and " " not in i}
    phrases = [i.lower() for i in identifiers if " " in i]
    leaks = []
    present = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for table in _DATA_TABLES:
        if table not in present:
            continue
        for row in db.execute(f"PRAGMA table_info({table})"):
            column = row[1]
            query = (
                f"SELECT DISTINCT {column} FROM {table} "
                f"WHERE typeof({column})='text'"
            )
            for (value,) in db.execute(query):
                value = value.lower()
                tokens = set(re.split(r"[^a-z0-9\-]+", value))
                if tokens & words or any(p in value for p in phrases):
                    leaks.append((table, column))
                    break
    return leaks
