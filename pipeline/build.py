import csv
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from . import privacy, rules

SCHEMA = """
CREATE TABLE patient(pid TEXT PRIMARY KEY, gender TEXT, adult_from TEXT);
CREATE TABLE condition(pid TEXT, code TEXT, start TEXT, stop TEXT);
CREATE TABLE medication(
    id INTEGER PRIMARY KEY,
    pid TEXT,
    code TEXT,
    generic TEXT,
    start TEXT,
    stop TEXT
);
CREATE TABLE ingredient(med_id INTEGER, name TEXT);
CREATE TABLE observation(
    line INTEGER,
    pid TEXT,
    code TEXT,
    date TEXT,
    value REAL,
    text TEXT,
    unit TEXT
);
CREATE TABLE issue(file TEXT, line INTEGER, action TEXT, reason TEXT);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
"""

INDEXES = """
CREATE INDEX ix_condition ON condition(code, pid);
CREATE INDEX ix_ingredient ON ingredient(name, med_id);
CREATE INDEX ix_observation ON observation(code, pid, date);
"""

REQUIRED = {"patients.csv": {"Id", "BIRTHDATE"}, "conditions.csv": {"START", "STOP", "PATIENT", "CODE"}, "medications.csv": {"START", "STOP", "PATIENT", "CODE", "DESCRIPTION"}, "observations.csv": {"DATE", "PATIENT", "CODE", "VALUE", "UNITS"}}

_CODE = re.compile(r"^[A-Za-z0-9\-]{1,20}$")
_ZERO_SHIFT = timedelta(0)


class Builder:
    def __init__(self, data_dir, key, shift_dates=True, as_of=None):
        self.data_dir = Path(data_dir)
        self.key = key
        self.shift_dates = shift_dates
        self.as_of = as_of or date.today()
        self.db = sqlite3.connect(":memory:")
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.executescript(SCHEMA)
        self.patients = {}
        self.seen_ids = set()
        self.identifiers = set()
        self.short_identifiers = set()
        self.rows_read = Counter()
        self.normalizations = Counter()

    def _count_timestamp(self, raw_text):
        if raw_text and ("T" in raw_text or " " in raw_text):
            self.normalizations["timestamps_truncated_to_date"] += 1

    def log(self, file, line, reason, action="rejected"):
        self.db.execute(
            "INSERT INTO issue VALUES (?,?,?,?)", (file, line, action, reason)
        )

    def read(self, file):
        path = self.data_dir / file
        if not path.is_file():
            raise SystemExit(f"Missing file: {path}")
        with open(path, newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle)
            header = [h.strip() for h in next(reader, [])]
            missing = REQUIRED[file] - set(header)
            if missing:
                names = ", ".join(sorted(missing))
                raise SystemExit(f"{file} is missing columns: {names}")
            seen = set()
            for values in reader:
                line = reader.line_num
                self.rows_read[file] += 1
                if len(values) != len(header):
                    self.log(file, line, "wrong number of columns")
                    continue
                fp = hashlib.sha256("\x1f".join(values).encode()).digest()
                if fp in seen:
                    self.log(file, line, "exact duplicate row", "removed")
                    continue
                seen.add(fp)
                yield line, {k: v.strip() for k, v in zip(header, values)}

    def load_patients(self):
        file = "patients.csv"
        for line, row in self.read(file):
            self.identifiers.update(
                row[c] for c in privacy.IDENTIFYING_COLUMNS if row.get(c)
            )
            self.short_identifiers.update(
                row[c] for c in privacy.NAME_ID_COLUMNS if row.get(c)
            )
            raw_id, birth = row["Id"], rules.parse_date(row["BIRTHDATE"])
            if not raw_id:
                self.log(file, line, "blank patient ID")
            elif raw_id in self.seen_ids:
                self.log(
                    file,
                    line,
                    "second, different row for the same patient ID (first kept)",
                )
            elif birth is None or birth > self.as_of:
                self.seen_ids.add(raw_id)
                self.log(file, line, "blank or impossible birth date")
            else:
                self.seen_ids.add(raw_id)
                death = None
                if row.get("DEATHDATE"):
                    parsed = rules.parse_date(row["DEATHDATE"])
                    if parsed is None or parsed < birth or parsed > self.as_of:
                        self.log(
                            file,
                            line,
                            "impossible DEATHDATE cleared, patient kept",
                            "changed",
                        )
                    else:
                        death = parsed
                        self._count_timestamp(row["DEATHDATE"])
                self._count_timestamp(row["BIRTHDATE"])
                pid = privacy.pseudonym(self.key, raw_id)
                shift = (
                    privacy.date_shift(self.key, raw_id)
                    if self.shift_dates
                    else _ZERO_SHIFT
                )
                self.patients[raw_id] = (pid, birth, death, shift)
                gender = row.get("GENDER") if row.get("GENDER") in ("M", "F") else None
                self.db.execute(
                    "INSERT INTO patient VALUES (?,?,?)",
                    (pid, gender, (rules.adult_from(birth) + shift).isoformat()),
                )

    def _check_row(self, file, line, row, date_col):
        patient = self.patients.get(row["PATIENT"])
        if patient is None:
            self.log(file, line, "unknown or rejected patient")
            return None
        pid, birth, death, shift = patient
        when = rules.parse_date(row[date_col])
        if when is None:
            self.log(file, line, f"blank or impossible {date_col}")
        elif when < birth:
            self.log(file, line, f"{date_col} is before birth")
        elif death is not None and when > death:
            self.log(file, line, f"{date_col} is after death")
        elif when > self.as_of:
            self.log(file, line, f"{date_col} is in the future")
        elif not _CODE.match(row["CODE"]):
            self.log(file, line, "blank or malformed code")
        else:
            self._count_timestamp(row[date_col])
            return pid, when, shift
        return None

    def _clean_stop(self, file, line, raw_stop, start, shift):
        if not raw_stop:
            return None
        stop = rules.parse_date(raw_stop)
        if stop is None or stop < start:
            self.log(file, line, "impossible STOP cleared, row kept", "changed")
            return None
        if stop > self.as_of:
            self.log(file, line, "future STOP cleared, row kept", "changed")
            return None
        self._count_timestamp(raw_stop)
        return (stop + shift).isoformat()

    def load_conditions(self):
        file = "conditions.csv"
        for line, row in self.read(file):
            checked = self._check_row(file, line, row, "START")
            if not checked:
                continue
            pid, start, shift = checked
            stop = self._clean_stop(file, line, row["STOP"], start, shift)
            self.db.execute(
                "INSERT INTO condition VALUES (?,?,?,?)",
                (pid, row["CODE"], (start + shift).isoformat(), stop),
            )

    def load_medications(self):
        file, cache = "medications.csv", {}
        for line, row in self.read(file):
            checked = self._check_row(file, line, row, "START")
            if not checked:
                continue
            pid, start, shift = checked
            desc = row["DESCRIPTION"]
            if desc not in cache:
                cache[desc] = rules.ingredients(desc)
            names = cache[desc]
            if not names:
                self.log(file, line, "blank drug name")
                continue
            stop = self._clean_stop(file, line, row["STOP"], start, shift)
            generic = " / ".join(names)
            if generic != desc.lower():
                self.normalizations["medication_names_normalised"] += 1
            med_id = self.db.execute(
                "INSERT INTO medication(pid, code, generic, start, stop) "
                "VALUES (?,?,?,?,?)",
                (pid, row["CODE"], generic, (start + shift).isoformat(), stop),
            ).lastrowid
            self.db.executemany(
                "INSERT INTO ingredient VALUES (?,?)", [(med_id, n) for n in names]
            )

    def load_observations(self):
        file = "observations.csv"
        for line, row in self.read(file):
            checked = self._check_row(file, line, row, "DATE")
            if not checked:
                continue
            if not row["VALUE"]:
                self.log(file, line, "blank VALUE")
                continue
            pid, when, shift = checked
            obs_type = row.get("TYPE", "").strip().lower()
            raw_value = row["VALUE"]
            num, text = None, raw_value
            if obs_type == "text":
                num, text = None, raw_value
            elif obs_type == "numeric":
                try:
                    parsed = float(raw_value)
                except ValueError:
                    self.log(file, line, "malformed numeric VALUE")
                    continue
                if not math.isfinite(parsed):
                    self.log(file, line, "non-finite numeric VALUE (NaN/Inf)")
                    continue
                num, text = parsed, None
            else:
                try:
                    parsed = float(raw_value)
                except ValueError:
                    pass
                else:
                    if not math.isfinite(parsed):
                        self.log(file, line, "non-finite numeric VALUE (NaN/Inf)")
                        continue
                    num, text = parsed, None
            self.db.execute(
                "INSERT INTO observation VALUES (?,?,?,?,?,?,?)",
                (
                    line,
                    pid,
                    row["CODE"],
                    (when + shift).isoformat(),
                    num,
                    text,
                    row["UNITS"],
                ),
            )

    def _drop_obs(self, where, params, reason):
        self.db.execute(
            "INSERT INTO issue "
            "SELECT 'observations.csv', line, 'rejected', ? "
            f"FROM observation WHERE {where}",
            (reason, *params),
        )
        self.db.execute(f"DELETE FROM observation WHERE {where}", params)

    def normalise_units(self):
        units = {}
        totals = {}
        for code, unit, count in self.db.execute(
            "SELECT code, unit, COUNT(*) FROM observation "
            "GROUP BY code, unit ORDER BY 3 DESC, 2"
        ):
            units.setdefault(code, []).append(unit)
            key = unit.lower()
            totals.setdefault(code, {})[key] = totals.get(code, {}).get(key, 0) + count
        for code, found in units.items():
            if code in rules.CANONICAL_UNIT:
                target = rules.CANONICAL_UNIT[code]
            else:
                non_blank = {k: v for k, v in totals[code].items() if k}
                if non_blank:
                    best = max(non_blank, key=non_blank.get)
                    target = next(u for u in found if u.lower() == best)
                else:
                    target = ""
            for unit in found:
                if unit == target:
                    continue
                if unit == "" and target != "":
                    self._drop_obs(
                        "code=? AND unit=?",
                        (code, unit),
                        "missing unit where standard unit is known",
                    )
                    continue
                if unit.lower() == target.lower():
                    self.db.execute(
                        "INSERT INTO issue "
                        "SELECT 'observations.csv', line, 'changed', "
                        "'unit case normalised' "
                        "FROM observation WHERE code=? AND unit=?",
                        (code, unit),
                    )
                    self.db.execute(
                        "UPDATE observation SET unit=? WHERE code=? AND unit=?",
                        (target, code, unit),
                    )
                    continue
                convert = rules.find_conversion(code, unit)
                if convert is None:
                    self._drop_obs(
                        "code=? AND unit=?",
                        (code, unit),
                        "unit cannot be converted to the standard unit for this test",
                    )
                    continue
                self.db.execute(
                    "INSERT INTO issue "
                    "SELECT 'observations.csv', line, 'changed', 'unit converted' "
                    "FROM observation WHERE code=? AND unit=? AND value IS NOT NULL",
                    (code, unit),
                )
                rows = self.db.execute(
                    "SELECT rowid, value FROM observation "
                    "WHERE code=? AND unit=? AND value IS NOT NULL",
                    (code, unit),
                ).fetchall()
                self.db.executemany(
                    "UPDATE observation SET value=?, unit=? WHERE rowid=?",
                    [(convert(v), target, rid) for rid, v in rows],
                )
                if code not in rules.PLAUSIBLE_RANGE:
                    self._drop_obs(
                        "code=? AND unit=? AND value IS NULL",
                        (code, unit),
                        "value not numeric for convertible unit",
                    )
        for code, (low, high) in rules.PLAUSIBLE_RANGE.items():
            self._drop_obs(
                "code=? AND (value IS NULL OR value<? OR value>?)",
                (code, low, high),
                "value not numeric or outside plausible range",
            )

    def remove_rare_text(self):
        self._drop_obs(
            "text IS NOT NULL AND (code, text) IN ("
            "SELECT code, text FROM observation "
            "WHERE text IS NOT NULL GROUP BY code, text "
            "HAVING COUNT(DISTINCT pid) < ?)",
            (rules.MIN_COUNT,),
            "rare free-text value (privacy)",
        )

    def _finalise_tables(self):
        self.db.executescript(
            """
            CREATE TABLE patient_s(pid TEXT PRIMARY KEY, gender TEXT, adult_from TEXT);
            INSERT INTO patient_s
            SELECT pid, gender, adult_from FROM patient
            ORDER BY pid;
            DROP TABLE patient;
            ALTER TABLE patient_s RENAME TO patient;

            CREATE TABLE condition_s(pid TEXT, code TEXT, start TEXT, stop TEXT);
            INSERT INTO condition_s
            SELECT pid, code, start, stop FROM condition
            ORDER BY code, pid, start, stop;
            DROP TABLE condition;
            ALTER TABLE condition_s RENAME TO condition;

            CREATE TABLE obs_s(
                pid TEXT, code TEXT, date TEXT, value REAL, text TEXT, unit TEXT
            );
            INSERT INTO obs_s
            SELECT pid, code, date, value, text, unit FROM observation
            ORDER BY code, pid, date, value, text, unit;
            DROP TABLE observation;
            ALTER TABLE obs_s RENAME TO observation;
            """
        )
        meds = self.db.execute(
            "SELECT id, pid, code, generic, start, stop FROM medication "
            "ORDER BY pid, start, code, generic, stop"
        ).fetchall()
        remap = {row[0]: i for i, row in enumerate(meds, start=1)}
        ings = sorted(
            (remap[m], n)
            for m, n in self.db.execute("SELECT med_id, name FROM ingredient")
        )
        self.db.executescript("DELETE FROM ingredient; DELETE FROM medication;")
        self.db.executemany(
            "INSERT INTO medication VALUES (?,?,?,?,?,?)",
            [(i, *row[1:]) for i, row in enumerate(meds, start=1)],
        )
        self.db.executemany("INSERT INTO ingredient VALUES (?,?)", ings)

    def report(self):
        issues = self.db.execute(
            "SELECT file, action, reason, COUNT(*) FROM issue "
            "GROUP BY 1,2,3 ORDER BY 1,2,3"
        ).fetchall()
        action_totals = Counter()
        reason_totals = Counter()
        for f, a, r, n in issues:
            action_totals[(f, a)] += n
            reason_totals[r] += n
        tables = {
            "patients.csv": "patient",
            "conditions.csv": "condition",
            "medications.csv": "medication",
            "observations.csv": "observation",
        }
        files = {}
        for file, table in tables.items():
            loaded = self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            files[file] = {
                "rows_read": self.rows_read[file],
                "rows_loaded": loaded,
                "rows_rejected": action_totals[(file, "rejected")],
                "rows_removed": action_totals[(file, "removed")],
                "rows_changed": action_totals[(file, "changed")],
            }
        rule_rows = [{"file": f, "action": a, "reason": r, "rows": n} for f, a, r, n in issues]
        normalizations = {
            "medication_names_normalised": self.normalizations["medication_names_normalised"],
            "timestamps_truncated_to_date": self.normalizations["timestamps_truncated_to_date"],
            "units_converted": reason_totals["unit converted"],
            "unit_cases_normalised": reason_totals["unit case normalised"],
        }
        return {
            "dates_shifted": self.shift_dates,
            "as_of": self.as_of.isoformat(),
            "files": files,
            "rules": rule_rows,
            "normalizations": normalizations,
        }

    def run(self, out_dir):
        out = Path(out_dir)
        try:
            self.load_patients()
            self.load_conditions()
            self.load_medications()
            self.load_observations()
            self.normalise_units()
            self.remove_rare_text()
            self._finalise_tables()
            self.db.executescript(INDEXES)

            leaks = privacy.find_leaks(
                self.db, self.identifiers, self.short_identifiers
            )
            if leaks:
                raise SystemExit(
                    f"Leak scan failed, nothing written. Identifiers found in: {leaks}"
                )

            report = self.report()
            report["leak_gate"] = {"passed": True, "hits": 0}
            self.db.execute(
                "INSERT INTO meta VALUES (?,?)", ("report", json.dumps(report))
            )
            self.db.commit()
            self.db.execute("VACUUM")

            out.mkdir(parents=True, exist_ok=True)
            names = ("clinical.db", "rejects.csv", "report.json")
            with tempfile.TemporaryDirectory(prefix=".staging_", dir=out) as tmp:
                stage = Path(tmp)
                with closing(sqlite3.connect(stage / "clinical.db")) as disk:
                    self.db.backup(disk)
                with open(
                    stage / "rejects.csv", "w", newline="", encoding="utf-8"
                ) as handle:
                    writer = csv.writer(handle)
                    writer.writerow(["file", "line", "action", "reason"])
                    writer.writerows(
                        self.db.execute("SELECT * FROM issue ORDER BY file, line")
                    )
                (stage / "report.json").write_text(
                    json.dumps(report, indent=2), encoding="utf-8"
                )

                backup = stage / "prev"
                backup.mkdir()
                replaced = []
                try:
                    for name in names:
                        dest = out / name
                        if dest.exists():
                            shutil.copy2(dest, backup / name)
                        os.replace(stage / name, dest)
                        replaced.append(name)
                except OSError:
                    for name in replaced:
                        prev = backup / name
                        dest = out / name
                        if prev.exists():
                            os.replace(prev, dest)
                        else:
                            dest.unlink(missing_ok=True)
                    raise
            return report
        finally:
            self.db.close()
