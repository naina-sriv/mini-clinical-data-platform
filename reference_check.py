#!/usr/bin/env python3
"""Independent raw-CSV sanity check for the research question.

Narrower raw-input assumptions (not a full normalisation oracle):
- Reads CSVs directly with no exact-row deduplication, death-date, future-date,
  or malformed-timestamp validation beyond `date.fromisoformat(text[:10])`.
- Recognises metformin solely by case-insensitive substring "metformin" (does
  not map brand names such as Glucophage or Janumet).
- Accepts HbA1c (4548-4) only when UNITS is literally "%" (does not convert
  mmol/mol or apply the 3-20% plausible range filter).
- Enforces both privacy refusal rules: count < 10 and complement 1..9 relative
  to distinct non-blank patient IDs read from patients.csv.
"""
import argparse
import csv
from datetime import date
from pathlib import Path


def _rows(folder, name):
    with open(folder / name, newline="", encoding="utf-8-sig") as handle:
        yield from csv.DictReader(handle)


def _day(text):
    try:
        return date.fromisoformat((text or "")[:10])
    except ValueError:
        return None


def _age(born, on):
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def evaluate(folder):
    folder = Path(folder)
    births = {}
    for row in _rows(folder, "patients.csv"):
        pid = (row.get("Id") or "").strip()
        if pid and pid not in births:
            births[pid] = _day(row.get("BIRTHDATE"))
    total = len(births)

    diabetic = {
        (row.get("PATIENT") or "").strip()
        for row in _rows(folder, "conditions.csv")
        if (row.get("CODE") or "").strip() == "44054006"
    }

    first = {}
    for row in _rows(folder, "medications.csv"):
        start = _day(row.get("START"))
        pid = (row.get("PATIENT") or "").strip()
        if start and pid and "metformin" in (row.get("DESCRIPTION") or "").lower():
            if pid not in first or start < first[pid]:
                first[pid] = start

    cohort = {
        pid
        for pid, start in first.items()
        if pid in diabetic and births.get(pid) and _age(births[pid], start) >= 18
    }

    matched = set()
    for row in _rows(folder, "observations.csv"):
        pid = (row.get("PATIENT") or "").strip()
        when = _day(row.get("DATE"))
        if (
            (row.get("CODE") or "").strip() == "4548-4"
            and pid in cohort
            and (row.get("UNITS") or "").strip() == "%"
            and when
        ):
            try:
                if when > first[pid] and float(row.get("VALUE")) > 5.7:
                    matched.add(pid)
            except (TypeError, ValueError):
                pass

    return total, len(matched)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    total, n = evaluate(parser.parse_args().data)
    if n < 10:
        print("Reference answer from raw files: refused (under 10)")
    elif 0 < total - n < 10:
        print("Reference answer from raw files: refused (small complement)")
    else:
        print(f"Reference answer from raw files: {n}")


if __name__ == "__main__":
    main()
