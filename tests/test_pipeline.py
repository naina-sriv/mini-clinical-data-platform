import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from pipeline import privacy, queries, rules
from pipeline.api import create_app
from pipeline.build import Builder
from tests import fixtures as fx

KEY = b"test-key"


def build(tmp_path, data, **options):
    out = tmp_path / "out"
    report = Builder(fx.write(tmp_path / "data", data), KEY, **options).run(out)
    return out, report


def answer(out):
    with queries.connect(out / "clinical.db") as db:
        return queries.research_question(db)


def reasons(report):
    return {(r["file"], r["reason"]): r["rows"] for r in report["rules"]}


def test_bad_inputs_are_logged_and_do_not_change_the_answer(tmp_path):
    out, report = build(tmp_path, fx.bad_inputs())
    found = reasons(report)
    obs = "observations.csv"
    assert found[obs, "blank or impossible DATE"] == 1
    assert found[obs, "unknown or rejected patient"] == 1
    assert found[obs, "exact duplicate row"] == 1
    assert found[obs, "blank VALUE"] == 1
    assert found[obs, "DATE is before birth"] == 1
    assert found[obs, "unit converted"] == 1
    assert found[obs, "unit cannot be converted to the standard unit for this test"] == 1
    assert found[obs, "value not numeric or outside plausible range"] == 1
    assert found["medications.csv", "impossible STOP cleared, row kept"] == 1
    assert answer(out) == 12


@pytest.mark.parametrize("shift", [True, False])
def test_boundaries(tmp_path, shift):
    data = fx.base()
    for n, born in ((13, "2000-03-01"), (14, "2000-03-02"), (15, "1970-01-01"), (16, "1970-01-01")):
        data["patients.csv"][n - 1] = fx.patient(n, born)
        data["conditions.csv"].append(fx.condition(n))
        data["medications.csv"].append(fx.medication(n))
    data["observations.csv"] += [fx.hba1c(13), fx.hba1c(14), fx.hba1c(15, when="2018-03-01T23:59:00Z"),
                                 fx.hba1c(16, value="5.7")]
    out, _ = build(tmp_path, data, shift_dates=shift)
    assert answer(out) == 13


def test_leap_day_birthday():
    assert rules.adult_from(date(2000, 2, 29)) == date(2018, 3, 1)


@pytest.mark.parametrize("text", [
    "Metformin hydrochloride 500 MG Oral Tablet", fx.DRUG, "Glucophage",
    "sitagliptin 50 MG / metformin hydrochloride 500 MG Oral Tablet [Janumet]"])
def test_metformin_is_recognised(text):
    assert "metformin" in rules.ingredients(text)


@pytest.mark.parametrize("text,expected", [
    ("Insulin Glargine 100 UNT/ML Injectable Solution", ["insulin glargine"]),
    ("1 ML Epoetin Alfa 4000 UNT/ML Injection", ["epoetin alfa"]),
    ("Nitroglycerin 0.4 MG/ACTUAT Mucosal Spray", ["nitroglycerin"]),
    ("albuterol 0.09 MG/ACTUAT Metered Dose Inhaler", ["albuterol"]),
    ("Acetaminophen 325 MG / Hydrocodone Bitartrate 5 MG Oral Tablet", ["acetaminophen", "hydrocodone"]),
    ("sodium chloride 9 MG/ML Injectable Solution", ["sodium chloride"]),
    ("120 ACTUAT Fluticasone propionate 0.044 MG/ACTUAT Metered Dose Inhaler", ["fluticasone propionate"]),
    ("60 ACTUAT Fluticasone propionate 0.25 MG/ACTUAT / salmeterol 0.05 MG/ACTUAT Dry Powder Inhaler",
     ["fluticasone propionate", "salmeterol"]),
    ("Levora 0.15/30 28 Day Pack", ["levora"]),
])
def test_ingredients_handles_unit_slashes_and_salts(text, expected):
    assert rules.ingredients(text) == expected


def test_parse_date_validates_time_and_offset():
    assert rules.parse_date("2020-01-31T23:59:59Z") == date(2020, 1, 31)
    assert rules.parse_date("2020-01-31T00:00:00+05:30") == date(2020, 1, 31)
    assert rules.parse_date("2020-01-31T25:99:00Z") is None
    assert rules.parse_date("2020-01-31T12:00:00+25:00") is None
    assert rules.parse_date("2023-02-30") is None


def test_death_date_and_future_stop_and_unit_case(tmp_path):
    data = fx.base()
    data["patients.csv"][0][2] = "2019-06-01"
    data["observations.csv"].append(fx.hba1c(1, when="2019-06-02", value="7.1"))
    data["patients.csv"][1][2] = "2099-01-01"
    data["medications.csv"].append(fx.medication(3, start="2019-01-01", stop="2099-01-01"))
    data["observations.csv"].append(fx.hba1c(4, when="2019-03-03", value="48", unit="MMOL/MOL"))
    data["observations.csv"] += [
        ["2019-03-03", fx.pid(5), "enc", "2345-7", "Glucose", "100", "mg/dL", "numeric"],
        ["2019-03-04", fx.pid(6), "enc", "2345-7", "Glucose", "110", "MG/DL", "numeric"],
    ]
    out, report = build(tmp_path, data)
    found = reasons(report)
    assert found["observations.csv", "DATE is after death"] == 1
    assert found["patients.csv", "impossible DEATHDATE cleared, patient kept"] == 1
    assert found["medications.csv", "future STOP cleared, row kept"] == 1
    assert found["observations.csv", "unit converted"] == 1
    assert found["observations.csv", "unit case normalised"] == 1
    assert answer(out) == 12


def test_duplicate_patient_id_after_invalid_first_row(tmp_path):
    data = fx.base()
    bad_first = fx.patient(20, born="2023-02-30")
    data["patients.csv"][19] = bad_first
    data["patients.csv"].append(fx.patient(20, born="1980-01-01"))
    out, report = build(tmp_path, data)
    found = reasons(report)
    assert found["patients.csv", "blank or impossible birth date"] == 1
    assert found["patients.csv", "second, different row for the same patient ID (first kept)"] == 1
    assert answer(out) == 12


def test_common_english_names_do_not_trigger_leak_gate(tmp_path):
    data = fx.base()
    data["patients.csv"][0][6] = "Blank"
    data["patients.csv"][1][6] = "Date"
    data["patients.csv"][2][6] = "Changed"
    data["observations.csv"].append(fx.hba1c(1, when="2023-02-30"))
    out, _ = build(tmp_path, data)
    assert answer(out) == 12


def test_no_identifiers_in_any_output(tmp_path):
    data = fx.base()
    out, _ = build(tmp_path, data)
    blob = b"".join(p.read_bytes() for p in out.iterdir()).lower()
    for row in data["patients.csv"]:
        for value in (row[0], row[1], row[3], row[4], row[5], row[6], row[7], row[10]):
            assert value.lower().encode() not in blob


def test_leak_scan_blocks_the_build(tmp_path):
    data = fx.base()
    data["medications.csv"].append(fx.medication(1, drug="Aspirin for Testlast1 81 MG"))
    with pytest.raises(SystemExit, match="Leak scan failed"):
        build(tmp_path, data)
    assert not (tmp_path / "out" / "clinical.db").exists()


def test_rare_free_text_is_removed(tmp_path):
    data = fx.base()
    data["observations.csv"].append(
        ["2019-01-01", fx.pid(1), "enc", "11111-1", "Note", "lives above the bakery", "", "text"])
    out, _ = build(tmp_path, data)
    assert b"bakery" not in (out / "clinical.db").read_bytes()


def test_ids_are_stable_and_keyed():
    assert privacy.pseudonym(KEY, "a") == privacy.pseudonym(KEY, "a")
    assert privacy.pseudonym(KEY, "a") != privacy.pseudonym(b"other", "a")


def test_api_counts_and_refusals(tmp_path):
    data = fx.base()
    data["conditions.csv"].append(["2015-01-01", "", fx.pid(20), "enc", "99999999", "Rare disease"])
    out, _ = build(tmp_path, data)
    client = TestClient(create_app(out / "clinical.db"))

    assert client.get("/health").json() == {"status": "ok", "mode": "local"}
    home = client.get("/")
    assert home.status_code == 200 and "SafeCohort" in home.text
    assert client.get("/report").json()["files"]["patients.csv"]["rows_loaded"] == 32
    catalog = client.get("/catalog").json()
    assert catalog["diagnoses"] == [{"code": "44054006", "patients": 12}]
    assert catalog["drugs"] == [{"name": "metformin", "patients": 12}]
    assert catalog["labs"] == [{"code": "4548-4", "unit": "%", "patients": 12}]

    assert client.post("/count", json={"drug": "Metformin"}).json() == {"patients": 12}
    assert client.post("/count", json={"lab": {"code": "4548-4", "op": ">", "value": 5.65}}).json() == {"patients": 12}
    assert client.get("/research-question").json() == {"patients": 12}
    for query in ({"diagnosis": "99999999"}, {"diagnosis": "99999999", "drug": "metformin"}):
        response = client.post("/count", json=query)
        assert response.status_code == 403 and "patients" not in response.json()
    assert client.post("/count", json={"patient_id": fx.pid(1)}).status_code == 422
    assert client.post("/count", json={"lab": {"code": "4548-4", "op": ">", "value": 6.4999}}).status_code == 422
    assert client.post("/count", json={"diagnosis": "1 OR 1=1"}).status_code == 422


def test_connect_handles_spaces_in_path(tmp_path):
    out = tmp_path / "folder with spaces"
    Builder(fx.write(tmp_path / "data", fx.base()), KEY).run(out)
    with queries.connect(out / "clinical.db") as db:
        assert queries.research_question(db) == 12


def test_complement_of_a_small_group_is_refused(tmp_path):
    data = fx.base()
    data["conditions.csv"] = [fx.condition(n) for n in range(1, 30)]
    out, _ = build(tmp_path, data)
    with queries.connect(out / "clinical.db") as db, pytest.raises(queries.Refused):
        queries.count_patients(db, diagnosis="44054006")
    client = TestClient(create_app(out / "clinical.db"))
    assert client.get("/catalog").json()["diagnoses"] == []


def test_observation_line_column_removed(tmp_path):
    out, _ = build(tmp_path, fx.base())
    with sqlite3.connect(out / "clinical.db") as db:
        cols = [r[1] for r in db.execute("PRAGMA table_info(observation)")]
    assert "line" not in cols


def test_missing_column_stops_the_run(tmp_path):
    folder = fx.write(tmp_path / "data", fx.base())
    (folder / "observations.csv").write_text("DATE,PATIENT,CODE,VALUE\n")
    with pytest.raises(SystemExit, match="UNITS"):
        Builder(folder, KEY).run(tmp_path / "out")


def test_majority_unit_is_case_insensitive(tmp_path):
    data = fx.base()
    for i in range(6):
        data["observations.csv"].append(
            ["2019-04-01", fx.pid(1), "enc", "2345-7", "Glucose", str(100 + i), "mg/dL", "numeric"]
        )
    for i in range(5):
        data["observations.csv"].append(
            ["2019-04-02", fx.pid(2), "enc", "2345-7", "Glucose", str(100 + i), "MG/DL", "numeric"]
        )
    for i in range(8):
        data["observations.csv"].append(
            ["2019-04-03", fx.pid(3), "enc", "2345-7", "Glucose", str(5 + i), "mmol/L", "numeric"]
        )
    out, _ = build(tmp_path, data)
    with sqlite3.connect(out / "clinical.db") as db:
        units = db.execute(
            "SELECT unit, COUNT(*) FROM observation WHERE code='2345-7' GROUP BY unit"
        ).fetchall()
    assert units == [("mg/dL", 11)]


def test_non_numeric_row_in_converted_unit_is_dropped(tmp_path):
    data = fx.base()
    for i in range(12):
        data["observations.csv"].append(
            ["2019-04-01", fx.pid(i + 1), "enc", "6768-6", "ALP", "50", "U/L", "numeric"]
        )
    for i in range(10):
        data["observations.csv"].append(
            ["2019-04-02", fx.pid(i + 1), "enc", "6768-6", "ALP", "high", "[iU]/L", "text"]
        )
    out, report = build(tmp_path, data)
    with sqlite3.connect(out / "clinical.db") as db:
        units = db.execute(
            "SELECT unit, COUNT(*) FROM observation WHERE code='6768-6' GROUP BY unit"
        ).fetchall()
    assert units == [("U/L", 12)]
    assert reasons(report)["observations.csv", "value not numeric for convertible unit"] == 10


def test_ingredients_preserves_hyphenated_names_and_strengths():
    assert rules.ingredients("5-fluorouracil 50 MG/ML Injectable Solution") == ["5-fluorouracil"]
    assert rules.ingredients("24 HR Fluticasone / Salmeterol 100-50 MCG Inhalation") == [
        "fluticasone",
        "salmeterol",
    ]


def test_header_whitespace_and_unsupported_operator(tmp_path):
    data = fx.base()
    folder = tmp_path / "data"
    folder.mkdir()
    for name, rows in data.items():
        hdr = fx.HEADERS[name].split(",")
        if name == "patients.csv":
            hdr[0] = " Id "
        with open(folder / name, "w", newline="", encoding="utf-8") as handle:
            import csv

            writer = csv.writer(handle)
            writer.writerow(hdr)
            writer.writerows(rows)
    out = tmp_path / "out"
    Builder(folder, KEY).run(out)
    with queries.connect(out / "clinical.db") as db:
        assert queries.count_patients(db) == 32
        with pytest.raises(ValueError):
            queries.count_patients(db, lab=("4548-4", "==", 5.7))
