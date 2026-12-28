"""Review cases for mini-clinical-data-platform, commit cfc7f29.

Place in tests/ and run python -m pytest -q tests/test_review.py
The failures demonstrate proposed acceptance criteria. These are not part of
the original test suite. All data comes from the project's synthetic fixtures.
"""
from datetime import date

import pytest
from fastapi.testclient import TestClient

from pipeline import queries
from pipeline.api import create_app
from pipeline.build import Builder
from tests import fixtures as fx


def build(tmp_path, data, shift=True):
    src = fx.write(tmp_path / "input", data)
    out = tmp_path / "out"
    Builder(src, b"fixture-only", shift_dates=shift, as_of=date(2026, 12, 28)).run(out)
    return out / "clinical.db"


def cohort_size(path):
    with queries.connect(path) as db:
        return queries.research_question(db)


@pytest.mark.parametrize("shift", [True, False])
def test_first_start_age_and_calendar_day(tmp_path, shift):
    data = fx.base()
    data["patients.csv"][0][1] = "2000-01-01"
    # Started at 17, then received another prescription at 18.
    data["medications.csv"].append(fx.medication(1, start="2017-12-31"))
    # A diagnosis after the observation still counts.
    data["conditions.csv"][1][0] = "2020-01-01"
    # Same written date, despite the UTC offset. This patient is excluded.
    data["observations.csv"][2][0] = "2018-03-01T23:59:59-07:00"
    # Two qualifying tests still count as one patient.
    data["observations.csv"].append(fx.hba1c(4, when="2021-04-04"))
    assert cohort_size(build(tmp_path, data, shift)) == 10


@pytest.mark.parametrize("size,status", [(9, 403), (10, 200), (22, 200), (23, 403)])
def test_count_and_complement_boundaries(tmp_path, size, status):
    data = fx.base()
    for file, make in [("conditions.csv", fx.condition),
                       ("medications.csv", fx.medication),
                       ("observations.csv", fx.hba1c)]:
        data[file] = [make(n) for n in range(1, size + 1)]
    with TestClient(create_app(build(tmp_path, data))) as client:
        for response in [client.get("/research-question"),
                         client.post("/count", json={"drug": "metformin"})]:
            assert response.status_code == status
            if status == 200:
                assert response.json() == {"patients": size}
            else:
                assert "patients" not in response.json()


@pytest.mark.parametrize("drug", ["Metformin ER 500 MG Oral Tablet",
                                  "Metformin 500mg Oral Tablet"])
def test_metformin_formulation_is_counted(tmp_path, drug):
    data = fx.base()
    data["medications.csv"][0] = fx.medication(1, drug=drug)
    assert cohort_size(build(tmp_path, data)) == 12


def test_first_metformin_er_before_eighteenth_birthday(tmp_path):
    data = fx.base()
    data["patients.csv"][0][1] = "2000-01-01"
    data["medications.csv"].append(
        fx.medication(1, start="2017-12-31", drug="Metformin ER 500 MG Oral Tablet")
    )
    assert cohort_size(build(tmp_path, data)) == 11


def test_validation_does_not_echo_submitted_id(tmp_path):
    with TestClient(create_app(build(tmp_path, fx.base()))) as client:
        response = client.post("/count", json={"patient_id": fx.pid(1)})
        assert response.status_code == 422
        assert fx.pid(1) not in response.text


def test_small_population_is_not_disclosed_in_public_report(tmp_path):
    data = {file: rows[:7] for file, rows in fx.base().items()}
    with TestClient(create_app(build(tmp_path, data))) as client:
        assert client.get("/research-question").status_code == 403
        report = client.get("/report")
        if report.status_code in (401, 403, 404):
            return
        assert report.status_code == 200
        info = report.json().get("files", {}).get("patients.csv", {})
        for field in ("rows_loaded", "rows_read"):
            assert str(info.get(field)) != "7"


def test_short_surname_not_retained_in_drug_text(tmp_path):
    data = fx.base()
    data["patients.csv"][0][7] = "Li"
    data["medications.csv"].append(fx.medication(1, drug="Aspirin for Li 81 MG"))
    try:
        path = build(tmp_path, data)
    except SystemExit as error:
        # Rejecting the build is also a safe outcome.
        assert "leak" in str(error).lower() or "identifier" in str(error).lower()
        assert not (tmp_path / "out" / "clinical.db").exists()
        return
    with queries.connect(path) as db:
        names = db.execute("SELECT generic FROM medication UNION SELECT name FROM ingredient")
        assert all("for li" not in name.lower() for (name,) in names)


def test_blank_unit_does_not_outvote_known_unit(tmp_path):
    data = fx.base()
    for i, unit in enumerate(["", "", "mg/dL"], 1):
        data["observations.csv"].append(
            ["2019-01-01", fx.pid(i), "enc", "2345-7", "Glucose", "100", unit, "numeric"]
        )
    with queries.connect(build(tmp_path, data)) as db:
        units = db.execute("SELECT DISTINCT unit FROM observation WHERE code='2345-7'")
        assert units.fetchall() == [("mg/dL",)]


def test_nonfinite_numeric_lab_is_not_published_as_text(tmp_path):
    data = fx.base()
    for i in range(1, 11):
        data["observations.csv"].append(
            ["2019-01-01", fx.pid(i), "enc", "2345-7", "Glucose", "NaN", "mg/dL", "numeric"]
        )
    with queries.connect(build(tmp_path, data)) as db:
        assert db.execute("SELECT COUNT(*) FROM observation WHERE code='2345-7'").fetchone()[0] == 0
