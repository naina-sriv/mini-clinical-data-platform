import json
import sqlite3
from contextlib import closing
from pathlib import Path

from . import rules

REFUSED = (
    "Refused: the result would describe a group of fewer than "
    f"{rules.MIN_COUNT} patients."
)
OPERATORS = {">", ">=", "<", "<="}

RESEARCH_SQL = """
WITH first_drug AS (
    SELECT m.pid, MIN(m.start) AS first_date
    FROM medication m
    JOIN ingredient i ON i.med_id = m.id
    WHERE i.name = :drug
    GROUP BY m.pid
)
SELECT COUNT(*)
FROM first_drug f
JOIN patient p ON p.pid = f.pid
WHERE f.first_date >= p.adult_from
  AND EXISTS (
      SELECT 1 FROM condition c
      WHERE c.pid = f.pid AND c.code = :diagnosis
  )
  AND EXISTS (
      SELECT 1 FROM observation o
      WHERE o.pid = f.pid
        AND o.code = :lab
        AND o.date > f.first_date
        AND o.value > :threshold
  )
"""


class Refused(Exception):
    pass


def connect(db_path):
    uri = f"{Path(db_path).resolve().as_uri()}?mode=ro"
    return closing(sqlite3.connect(uri, uri=True))


def _allowed(total, count):
    return count >= rules.MIN_COUNT and not (0 < total - count < rules.MIN_COUNT)


def _guard(db, count):
    total = db.execute("SELECT COUNT(*) FROM patient").fetchone()[0]
    if not _allowed(total, count):
        raise Refused(REFUSED)
    return count


def count_patients(db, diagnosis=None, drug=None, lab=None):
    parts, params = ["SELECT pid FROM patient"], []
    if diagnosis:
        parts.append("SELECT pid FROM condition WHERE code=?")
        params.append(diagnosis)
    if drug:
        parts.append(
            "SELECT m.pid FROM medication m "
            "JOIN ingredient i ON i.med_id=m.id "
            "WHERE i.name=?"
        )
        params.append(drug.strip().lower())
    if lab:
        code, operator, value = lab
        if operator not in OPERATORS:
            raise ValueError("unsupported operator")
        parts.append(f"SELECT pid FROM observation WHERE code=? AND value {operator} ?")
        params += [code, value]
    sql = f"SELECT COUNT(*) FROM ({' INTERSECT '.join(parts)})"
    return _guard(db, db.execute(sql, params).fetchone()[0])


def research_question(db):
    params = {"drug": "metformin", "diagnosis": rules.DIABETES, "lab": rules.HBA1C, "threshold": 5.7}
    return _guard(db, db.execute(RESEARCH_SQL, params).fetchone()[0])


def get_report(db):
    row = db.execute("SELECT value FROM meta WHERE key='report'").fetchone()
    return json.loads(row[0]) if row else {}


def catalog(db):
    total = db.execute("SELECT COUNT(*) FROM patient").fetchone()[0]
    diagnoses = db.execute(
        "SELECT code, COUNT(DISTINCT pid) "
        "FROM condition GROUP BY code ORDER BY 2 DESC, 1"
    )
    drugs = db.execute(
        "SELECT i.name, COUNT(DISTINCT m.pid) FROM ingredient i "
        "JOIN medication m ON m.id=i.med_id GROUP BY i.name ORDER BY 2 DESC, 1"
    )
    labs = db.execute(
        "SELECT code, unit, COUNT(DISTINCT pid) "
        "FROM observation GROUP BY code, unit ORDER BY 3 DESC, 1"
    )
    diagnosis_items = [{"code": c, "patients": n} for c, n in diagnoses if _allowed(total, n)]
    drug_items = [{"name": name, "patients": n} for name, n in drugs if _allowed(total, n)]
    lab_items = [{"code": c, "unit": u, "patients": n} for c, u, n in labs if _allowed(total, n)]
    return {"diagnoses": diagnosis_items, "drugs": drug_items, "labs": lab_items}
