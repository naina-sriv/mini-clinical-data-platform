import json
import sqlite3
from contextlib import closing
from pathlib import Path

from . import rules

REFUSED = (
    "Refused: the result or its complement would describe a group of fewer than "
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
    if not row:
        return {}
    report = json.loads(row[0])
    total = db.execute("SELECT COUNT(*) FROM patient").fetchone()[0]
    raw_files = report.get("files", {})
    raw_rules = report.get("rules", [])
    raw_norms = report.get("normalizations", {})

    if total < rules.MIN_COUNT:
        return {
            "dates_shifted": report.get("dates_shifted"),
            "as_of": report.get("as_of"),
            "leak_gate": report.get("leak_gate"),
            "min_count": rules.MIN_COUNT,
            "suppressed": True,
            "files": {
                file: {
                    "rows_read": None,
                    "rows_loaded": None,
                    "rows_dropped": None,
                    "rows_rejected": None,
                    "rows_removed": None,
                    "rows_changed": None,
                    "suppressed": True,
                }
                for file in raw_files
            },
            "rules": [],
            "rules_suppressed": True,
            "normalizations": {},
            "normalizations_suppressed": True,
        }

    safe_rules = []
    files_with_suppressed_drop = set()
    for r in raw_rules:
        count = r.get("rows", 0)
        if 0 < count < rules.MIN_COUNT:
            safe_rules.append({**r, "rows": None, "suppressed": True})
            if r.get("action") in ("rejected", "removed"):
                files_with_suppressed_drop.add(r.get("file"))
        else:
            safe_rules.append({**r, "suppressed": False})

    safe_files = {}
    for file, stats in raw_files.items():
        read_n = stats.get("rows_read", 0)
        loaded_n = stats.get("rows_loaded", 0)
        dropped_n = read_n - loaded_n
        rejected_n = stats.get("rows_rejected")
        removed_n = stats.get("rows_removed")
        changed_n = stats.get("rows_changed")
        safe_changed = (
            None if (changed_n is not None and 0 < changed_n < rules.MIN_COUNT) else changed_n
        )
        if loaded_n < rules.MIN_COUNT:
            safe_files[file] = {
                "rows_read": None,
                "rows_loaded": None,
                "rows_dropped": None,
                "rows_rejected": None,
                "rows_removed": None,
                "rows_changed": None,
                "suppressed": True,
                "dropped_suppressed": True,
            }
        elif (0 < dropped_n < rules.MIN_COUNT) or (file in files_with_suppressed_drop):
            safe_files[file] = {
                "rows_read": None,
                "rows_loaded": loaded_n,
                "rows_dropped": None,
                "rows_rejected": None,
                "rows_removed": None,
                "rows_changed": safe_changed,
                "suppressed": False,
                "dropped_suppressed": True,
            }
        else:
            safe_files[file] = {
                "rows_read": read_n,
                "rows_loaded": loaded_n,
                "rows_dropped": dropped_n,
                "rows_rejected": rejected_n,
                "rows_removed": removed_n,
                "rows_changed": safe_changed,
                "suppressed": False,
                "dropped_suppressed": False,
            }

    safe_norms = {
        key: (None if (0 < val < rules.MIN_COUNT) else val)
        for key, val in raw_norms.items()
    }

    return {
        "dates_shifted": report.get("dates_shifted"),
        "as_of": report.get("as_of"),
        "leak_gate": report.get("leak_gate"),
        "min_count": rules.MIN_COUNT,
        "suppressed": False,
        "files": safe_files,
        "rules": safe_rules,
        "rules_suppressed": any(r["suppressed"] for r in safe_rules),
        "normalizations": safe_norms,
        "normalizations_suppressed": any(v is None for v in safe_norms.values()),
    }


BREAKDOWN_SQL = """
WITH first_drug AS (
    SELECT m.pid, MIN(m.start) AS first_date
    FROM medication m
    JOIN ingredient i ON i.med_id = m.id
    WHERE i.name = :drug
    GROUP BY m.pid
),
diabetic AS (
    SELECT DISTINCT pid FROM condition WHERE code = :diagnosis
),
cohort AS (
    SELECT
        p.pid,
        CASE WHEN d.pid IS NOT NULL THEN 1 ELSE 0 END AS has_diabetes,
        CASE WHEN d.pid IS NOT NULL AND f.pid IS NOT NULL THEN 1 ELSE 0 END AS has_drug,
        CASE WHEN d.pid IS NOT NULL AND f.pid IS NOT NULL
             AND f.first_date >= p.adult_from THEN 1 ELSE 0 END AS is_adult,
        CASE WHEN d.pid IS NOT NULL AND f.pid IS NOT NULL
             AND f.first_date >= p.adult_from
             AND EXISTS (
                 SELECT 1 FROM observation o
                 WHERE o.pid = p.pid AND o.code = :lab AND o.date > f.first_date
             ) THEN 1 ELSE 0 END AS has_lab_after,
        CASE WHEN d.pid IS NOT NULL AND f.pid IS NOT NULL
             AND f.first_date >= p.adult_from
             AND EXISTS (
                 SELECT 1 FROM observation o
                 WHERE o.pid = p.pid AND o.code = :lab
                   AND o.date > f.first_date AND o.value > :threshold
             ) THEN 1 ELSE 0 END AS has_high_lab
    FROM patient p
    LEFT JOIN diabetic d ON d.pid = p.pid
    LEFT JOIN first_drug f ON f.pid = p.pid
)
SELECT
    COUNT(*),
    COALESCE(SUM(has_diabetes), 0),
    COALESCE(SUM(has_drug), 0),
    COALESCE(SUM(is_adult), 0),
    COALESCE(SUM(has_lab_after), 0),
    COALESCE(SUM(has_high_lab), 0)
FROM cohort
"""

_BREAKDOWN_META = (
    ("total", "All patients", "Total de-identified patients loaded into clinical.db"),
    ("diabetes", "Type 2 diabetes", f"Diagnosis SNOMED {rules.DIABETES} recorded on any date"),
    ("metformin", "Prescribed metformin", "At least one normalised metformin prescription (any age)"),
    ("adult_start", "Age 18+ at first start", "Earliest metformin START date on or after 18th birthday"),
    ("hba1c_after", "HbA1c after start", f"LOINC {rules.HBA1C} measured on a strictly later calendar day"),
    ("eligible", "HbA1c > 5.7% after start", "At least one qualifying HbA1c strictly above 5.7%"),
)


def _safe_stage_visibility(counts):
    total = counts[0]
    if total < rules.MIN_COUNT:
        return [False] * len(counts)
    show = [_allowed(total, c) for c in counts]
    # Secondary suppression: no two visible stages may differ by 1..MIN_COUNT-1.
    changed = True
    while changed:
        changed = False
        for i in range(len(counts)):
            if not show[i]:
                continue
            for j in range(i + 1, len(counts)):
                if not show[j]:
                    continue
                diff = counts[i] - counts[j]
                if 0 < diff < rules.MIN_COUNT:
                    hide_idx = i if i > 0 else j
                    show[hide_idx] = False
                    changed = True
                    break
            if changed:
                break
    return show


def research_breakdown(db):
    params = {
        "drug": "metformin",
        "diagnosis": rules.DIABETES,
        "lab": rules.HBA1C,
        "threshold": 5.7,
    }
    counts = list(db.execute(BREAKDOWN_SQL, params).fetchone())
    show = _safe_stage_visibility(counts)
    total = counts[0]
    stages = []
    for idx, ((key, label, rule_text), count, visible) in enumerate(
        zip(_BREAKDOWN_META, counts, show)
    ):
        prev_visible = idx > 0 and show[idx - 1]
        prev_count = counts[idx - 1] if idx > 0 else None
        pct_of_total = round((count / total) * 100, 1) if visible and total > 0 else None
        pct_of_prev = (
            round((count / prev_count) * 100, 1)
            if visible and prev_visible and prev_count
            else None
        )
        excluded = (
            (prev_count - count) if visible and prev_visible else None
        )
        stages.append(
            {
                "step": idx + 1,
                "key": key,
                "label": label,
                "rule": rule_text,
                "patients": count if visible else None,
                "pct_of_total": pct_of_total,
                "pct_of_prev": pct_of_prev,
                "excluded": excluded,
                "suppressed": not visible,
            }
        )
    return {
        "min_count": rules.MIN_COUNT,
        "final_patients": counts[-1] if show[-1] else None,
        "final_suppressed": not show[-1],
        "any_suppressed": not all(show),
        "stages": stages,
    }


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
