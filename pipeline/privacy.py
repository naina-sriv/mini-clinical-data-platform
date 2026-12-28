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
NAME_ID_COLUMNS = ("Id", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST", "MAIDEN")
_DATA_TABLES = ("patient", "condition", "medication", "ingredient", "observation")
_SHORT_SCAN_COLUMNS = {
    ("medication", "generic"),
    ("ingredient", "name"),
    ("observation", "text"),
}
_STRONG_CUE_RE = re.compile(
    r"\b(?:patient|pt|mr|mrs|ms|miss|dr|attn|name)\.?\s+([a-z]{1,2})\b"
)
_FOR_CUE_RE = re.compile(
    r"\b(?:for|to|of|by|from|dear|hi|hello)\s+([a-z]{1,2})\b"
)
_SAFE_SHORT_WORDS = {
    "al", "am", "an", "as", "at", "be", "by", "ca", "cl", "co", "cr", "cu",
    "dl", "do", "dr", "ec", "er", "fe", "go", "he", "hs", "id", "if", "im",
    "in", "ir", "is", "it", "iu", "iv", "kg", "la", "me", "mg", "ml", "mr",
    "ms", "my", "na", "no", "od", "of", "ok", "on", "or", "ph", "po", "pr",
    "qd", "sa", "sc", "sl", "so", "sq", "sr", "to", "ug", "ul", "up", "us",
    "vs", "we", "xl", "xr", "zn", "hr",
}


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


def _has_short_leak(value, tokens, short_one, short_two):
    if not short_one and not short_two:
        return False
    for match in _STRONG_CUE_RE.finditer(value):
        tok = match.group(1)
        if (len(tok) == 1 and tok in short_one) or (len(tok) == 2 and tok in short_two):
            return True
    for match in _FOR_CUE_RE.finditer(value):
        tok = match.group(1)
        if len(tok) == 2 and tok in short_two:
            return True
        if len(tok) == 1 and tok in short_one and tok not in ("a", "i"):
            return True
    risky_two = short_two - _SAFE_SHORT_WORDS
    return bool(risky_two and (tokens & risky_two))


def find_leaks(db, identifiers, short_identifiers=None):
    words = {i.lower() for i in identifiers if len(i) >= 3 and " " not in i}
    phrases = [i.lower() for i in identifiers if " " in i and len(i.strip()) >= 3]
    short_source = identifiers if short_identifiers is None else short_identifiers
    short_one = {i.lower() for i in short_source if len(i) == 1 and i.isalpha()}
    short_two = {i.lower() for i in short_source if len(i) == 2 and i.isalpha()}
    leaks = []
    present = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for table in _DATA_TABLES:
        if table not in present:
            continue
        for row in db.execute(f"PRAGMA table_info({table})"):
            column = row[1]
            scan_short = (table, column) in _SHORT_SCAN_COLUMNS
            query = (
                f"SELECT DISTINCT {column} FROM {table} "
                f"WHERE typeof({column})='text'"
            )
            for (value,) in db.execute(query):
                lower = value.lower()
                tokens = set(re.split(r"[^a-z0-9\-]+", lower))
                if tokens & words or any(p in lower for p in phrases):
                    leaks.append((table, column))
                    break
                if scan_short and _has_short_leak(lower, tokens, short_one, short_two):
                    leaks.append((table, column))
                    break
    return leaks
