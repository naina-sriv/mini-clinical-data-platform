#!/usr/bin/env python3
import argparse
import csv
from datetime import date
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--data", required=True)
folder = Path(parser.parse_args().data)


def rows(name):
    with open(folder / name, newline="", encoding="utf-8-sig") as handle:
        yield from csv.DictReader(handle)


def day(text):
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


births = {r["Id"]: day(r["BIRTHDATE"]) for r in rows("patients.csv")}
diabetic = {r["PATIENT"] for r in rows("conditions.csv") if r["CODE"] == "44054006"}

first = {}
for r in rows("medications.csv"):
    start = day(r["START"])
    p = r["PATIENT"]
    if start and "metformin" in r["DESCRIPTION"].lower():
        if p not in first or start < first[p]:
            first[p] = start


def age(born, on):
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


cohort = {
    p
    for p, d in first.items()
    if p in diabetic and births.get(p) and age(births[p], d) >= 18
}

matched = set()
for r in rows("observations.csv"):
    p = r["PATIENT"]
    when = day(r["DATE"])
    if r["CODE"] == "4548-4" and p in cohort and r["UNITS"] == "%" and when:
        try:
            if when > first[p] and float(r["VALUE"]) > 5.7:
                matched.add(p)
        except ValueError:
            pass

n = len(matched)
print(f"Reference answer from raw files: {n if n >= 10 else 'refused (under 10)'}")
