import csv
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import demo
from pipeline import privacy, queries, rules
from pipeline.api import create_app
from pipeline.build import Builder
from tests import fixtures as fx

ROOT = Path(__file__).resolve().parent.parent

KEY = b"regression-key"


def build(tmp_path, data, shift=True, out_name="out", data_name="data"):
    src = fx.write(tmp_path / data_name, data)
    out = tmp_path / out_name
    report = Builder(src, KEY, shift_dates=shift, as_of=date(2026, 12, 28)).run(out)
    return out, report


def reasons(report):
    return {(r["file"], r["reason"]): r["rows"] for r in report["rules"]}


@pytest.mark.parametrize(
    "desc,expected",
    [
        ("Metformin ER 500 MG Oral Tablet", ["metformin"]),
        ("Metformin XR 500 MG", ["metformin"]),
        ("Metformin 500mg Oral Tablet", ["metformin"]),
        ("Glucophage XR 500 MG", ["metformin"]),
        ("Metformin Extended Release", ["metformin"]),
        ("Metformin Extended-Release Oral Tablet", ["metformin"]),
        ("Metformin-ER 500 MG", ["metformin"]),
        ("Metformin HCl ER 500 MG", ["metformin"]),
        ("Metformin ER HCl 500 MG", ["metformin"]),
        ("Metformin HCl 500mg / Sitagliptin 50mg", ["metformin", "sitagliptin"]),
        ("Metformin HCl 500mg + Empagliflozin 12.5mg", ["metformin", "empagliflozin"]),
        ("Metformin 500mg/Glyburide 2.5mg", ["metformin", "glyburide"]),
        ("Janumet XR 50/1000 MG", ["sitagliptin", "metformin"]),
        ("Fortamet 500 MG", ["metformin"]),
        ("Glumetza 1000mg", ["metformin"]),
        ("Riomet 500 MG/5 ML Oral Solution", ["metformin"]),
    ],
)
def test_medication_formulations_and_combinations(desc, expected):
    assert rules.ingredients(desc) == expected


@pytest.mark.parametrize("shift", [True, False])
def test_underage_metformin_er_then_adult_regular_metformin_excluded(tmp_path, shift):
    data = fx.base()
    data["patients.csv"][0][1] = "2000-01-01"
    data["medications.csv"][0] = fx.medication(
        1, start="2019-06-01", drug="Metformin 500mg Oral Tablet"
    )
    data["medications.csv"].append(
        fx.medication(1, start="2017-12-31", drug="Metformin ER 500 MG Oral Tablet")
    )
    out, _ = build(tmp_path, data, shift=shift)
    with queries.connect(out / "clinical.db") as db:
        assert queries.research_question(db) == 11


def test_same_day_and_exact_threshold_excluded(tmp_path):
    data = fx.base()
    # Patient 1: HbA1c on same written date as first metformin (despite UTC offset).
    data["observations.csv"][0] = fx.hba1c(1, when="2018-03-01T23:59:59-07:00", value="7.2")
    # Patient 2: HbA1c strictly later, but value is exactly 5.7%.
    data["observations.csv"][1] = fx.hba1c(2, when="2019-01-01", value="5.7")
    out, _ = build(tmp_path, data)
    with queries.connect(out / "clinical.db") as db:
        assert queries.research_question(db) == 10


def test_date_shifting_preserves_offsets_order_and_answer(tmp_path):
    data = fx.base()
    data["patients.csv"][0][1] = "2000-03-01"
    data["medications.csv"][0] = fx.medication(1, start="2018-03-01")
    data["observations.csv"][0] = fx.hba1c(1, when="2018-03-02", value="6.1")

    out_s, _ = build(tmp_path, data, shift=True, out_name="shifted", data_name="d1")
    out_u, _ = build(tmp_path, data, shift=False, out_name="unshifted", data_name="d2")

    with queries.connect(out_s / "clinical.db") as ds, queries.connect(
        out_u / "clinical.db"
    ) as du:
        assert queries.research_question(ds) == queries.research_question(du) == 12
        pid1 = privacy.pseudonym(KEY, fx.pid(1))
        a_s, m_s, o_s = (
            ds.execute("SELECT adult_from FROM patient WHERE pid=?", (pid1,)).fetchone()[0],
            ds.execute("SELECT start FROM medication WHERE pid=?", (pid1,)).fetchone()[0],
            ds.execute("SELECT date FROM observation WHERE pid=?", (pid1,)).fetchone()[0],
        )
        a_u, m_u, o_u = (
            du.execute("SELECT adult_from FROM patient WHERE pid=?", (pid1,)).fetchone()[0],
            du.execute("SELECT start FROM medication WHERE pid=?", (pid1,)).fetchone()[0],
            du.execute("SELECT date FROM observation WHERE pid=?", (pid1,)).fetchone()[0],
        )
        # Every table for the same patient shifts by the exact same offset.
        off_a = date.fromisoformat(a_s) - date.fromisoformat(a_u)
        off_m = date.fromisoformat(m_s) - date.fromisoformat(m_u)
        off_o = date.fromisoformat(o_s) - date.fromisoformat(o_u)
        assert off_a == off_m == off_o
        assert -365 <= off_a.days <= -1
        assert a_s == m_s < o_s


def test_lab_quality_units_nonfinite_malformed_and_categorical(tmp_path):
    data = fx.base()
    # Blank units must not outvote known unit mg/dL.
    data["observations.csv"] += [
        ["2019-01-01", fx.pid(1), "enc", "2345-7", "Glucose", "100", "", "numeric"],
        ["2019-01-02", fx.pid(2), "enc", "2345-7", "Glucose", "105", "", "numeric"],
        ["2019-01-03", fx.pid(3), "enc", "2345-7", "Glucose", "110", "mg/dL", "numeric"],
    ]
    # Canonical HbA1c with blank unit must be rejected.
    data["observations.csv"].append(
        ["2019-02-01", fx.pid(1), "enc", "4548-4", "HbA1c", "6.2", "", "numeric"]
    )
    # Non-finite and malformed numeric values must be rejected.
    for val in ("NaN", "Inf", "-Infinity", "1e999"):
        data["observations.csv"].append(
            ["2019-03-01", fx.pid(1), "enc", "2345-7", "Glucose", val, "mg/dL", "numeric"]
        )
    for val in ("abc", "1,200", "<5.0"):
        data["observations.csv"].append(
            ["2019-03-02", fx.pid(1), "enc", "2345-7", "Glucose", val, "mg/dL", "numeric"]
        )
    # Non-finite value without TYPE column is also rejected.
    data["observations.csv"].append(
        ["2019-03-03", fx.pid(1), "enc", "2345-7", "Glucose", "nan", "mg/dL", ""]
    )
    # Genuinely unitless categorical observation shared by >= 10 patients is preserved.
    for i in range(1, 13):
        data["observations.csv"].append(
            ["2019-04-01", fx.pid(i), "enc", "72166-2", "Smoking status", "Never smoker", "", "text"]
        )

    out, report = build(tmp_path, data)
    found = reasons(report)
    assert found["observations.csv", "missing unit where standard unit is known"] == 3
    assert found["observations.csv", "non-finite numeric VALUE (NaN/Inf)"] == 5
    assert found["observations.csv", "malformed numeric VALUE"] == 3

    with sqlite3.connect(out / "clinical.db") as db:
        assert db.execute(
            "SELECT DISTINCT unit FROM observation WHERE code='2345-7'"
        ).fetchall() == [("mg/dL",)]
        assert db.execute(
            "SELECT COUNT(*) FROM observation WHERE code='2345-7'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*), text, unit FROM observation WHERE code='72166-2' GROUP BY text, unit"
        ).fetchall() == [(12, "Never smoker", "")]


def test_sanitised_validation_errors_hide_values_and_keys(tmp_path):
    out, _ = build(tmp_path, fx.base())
    secret_id = fx.pid(1)
    with TestClient(create_app(out / "clinical.db")) as client:
        cases = [
            {"patient_id": secret_id},
            {secret_id: "value"},
            {"diagnosis": f"{secret_id} OR 1=1"},
            {"drug": f"metformin-{secret_id}-" + ("x" * 100)},
            {"lab": {"code": secret_id, "op": "==", "value": "bad"}},
        ]
        for payload in cases:
            res = client.post("/count", json=payload)
            assert res.status_code == 422
            assert secret_id not in res.text
            assert "input" not in res.text.lower() or "extra inputs" in res.text.lower() or "invalid request input" in res.text.lower() or "input format" in res.text.lower()
            for item in res.json()["detail"]:
                assert "input" not in item
                assert "ctx" not in item
        # Malformed raw JSON body must not echo submitted ID either.
        bad = client.post(
            "/count",
            content=f'{{"drug": "{secret_id}',
            headers={"Content-Type": "application/json"},
        )
        assert bad.status_code == 422
        assert secret_id not in bad.text


def test_short_identifier_context_and_no_false_positives(tmp_path):
    # Legitimate short medical tokens (Mg, Er, Al) and article "a" must not false-positive.
    ok_data = fx.base()
    ok_data["patients.csv"][0][6] = "Al"
    ok_data["patients.csv"][0][7] = "Mg"
    ok_data["patients.csv"][1][6] = "Er"
    ok_data["patients.csv"][2][6] = "A"
    ok_data["medications.csv"][0] = fx.medication(1, drug="Metformin ER 500 MG Oral Tablet")
    ok_data["medications.csv"][1] = fx.medication(2, drug="Aspirin for a headache 81 MG")
    out, _ = build(tmp_path, ok_data, out_name="ok_out", data_name="ok_data")
    assert (out / "clinical.db").is_file()

    # Recipient-cue leak with 1-char surname must be blocked.
    bad_data = fx.base()
    bad_data["patients.csv"][0][7] = "X"
    bad_data["medications.csv"].append(fx.medication(1, drug="Aspirin patient X 81 MG"))
    with pytest.raises(SystemExit, match="Leak scan failed"):
        build(tmp_path, bad_data, out_name="bad_out", data_name="bad_data")
    assert not (tmp_path / "bad_out" / "clinical.db").exists()


@pytest.mark.parametrize("size,status", [(9, 403), (10, 200), (11, 200)])
def test_cohort_boundaries_9_10_11(tmp_path, size, status):
    data = fx.base()
    for file, make in (
        ("conditions.csv", fx.condition),
        ("medications.csv", fx.medication),
        ("observations.csv", fx.hba1c),
    ):
        data[file] = [make(n) for n in range(1, size + 1)]
    out, _ = build(tmp_path, data)
    with TestClient(create_app(out / "clinical.db")) as client:
        rq = client.get("/research-question")
        assert rq.status_code == status
        bd = client.get("/research-breakdown").json()
        if status == 200:
            assert rq.json() == {"patients": size}
            assert bd["final_patients"] == size
            assert bd["final_suppressed"] is False
        else:
            assert "patients" not in rq.json()
            assert bd["final_patients"] is None
            assert bd["final_suppressed"] is True


def test_public_report_suppresses_small_counts_and_blocks_subtraction(tmp_path):
    # Case 1: total < 10 -> entire public report suppresses counts and rules.
    small = {file: rows[:7] for file, rows in fx.base().items()}
    s_out, s_local = build(tmp_path, small, out_name="small_out", data_name="small_data")
    # Local report.json preserves exact audit statistics.
    assert s_local["files"]["patients.csv"]["rows_loaded"] == 7
    with TestClient(create_app(s_out / "clinical.db")) as client:
        rep = client.get("/report").json()
        assert rep["suppressed"] is True
        assert rep["rules"] == []
        for stats in rep["files"].values():
            assert stats["rows_read"] is None
            assert stats["rows_loaded"] is None

    # Case 2: total >= 10, but observations has 7 dropped rows -> hide rows_read & rows_dropped.
    out, local = build(tmp_path, fx.bad_inputs(), out_name="badin_out", data_name="badin_data")
    assert local["files"]["observations.csv"]["rows_read"] == 20
    assert local["files"]["observations.csv"]["rows_loaded"] == 13
    with TestClient(create_app(out / "clinical.db")) as client:
        rep = client.get("/report").json()
        assert rep["suppressed"] is False
        obs = rep["files"]["observations.csv"]
        assert obs["rows_loaded"] == 13
        assert obs["rows_read"] is None
        assert obs["rows_dropped"] is None
        assert obs["dropped_suppressed"] is True
        assert all(r["rows"] is None for r in rep["rules"] if r["file"] == "observations.csv")


def test_research_breakdown_secondary_suppression_blocks_small_diffs(tmp_path):
    # Construct 50 patients with stages: [50, 25, 20, 15, 12, 11].
    # Differences 25-20=5, 20-15=5, 15-12=3, 12-11=1 are all 1..9!
    data = {
        "patients.csv": [fx.patient(n) for n in range(1, 51)],
        "conditions.csv": [fx.condition(n) for n in range(1, 26)],
        "medications.csv": [fx.medication(n) for n in range(1, 21)],
        "observations.csv": [],
    }
    # Patients 1..15 start metformin as adults; 16..20 start at age 17.
    for n in range(16, 21):
        data["patients.csv"][n - 1][1] = "2005-01-01"
    # Patients 1..12 have HbA1c after start; 1..11 > 5.7%, patient 12 == 5.5%.
    for n in range(1, 12):
        data["observations.csv"].append(fx.hba1c(n, value="6.8"))
    data["observations.csv"].append(fx.hba1c(12, value="5.5"))

    out, _ = build(tmp_path, data)
    with TestClient(create_app(out / "clinical.db")) as client:
        rq = client.get("/research-question")
        assert rq.status_code == 200
        assert rq.json()["patients"] == 11
        bd = client.get("/research-breakdown").json()
        assert bd["final_patients"] == 11
        assert bd["any_suppressed"] is True

        visible = [s for s in bd["stages"] if not s["suppressed"]]
        for i in range(len(visible)):
            assert visible[i]["patients"] >= 10
            for j in range(i + 1, len(visible)):
                diff = visible[i]["patients"] - visible[j]["patients"]
                assert diff == 0 or diff >= 10
        # Suppressed stages must not leak counts, percentages, or excluded counts.
        for s in bd["stages"]:
            if s["suppressed"]:
                assert s["patients"] is None
                assert s["pct_of_total"] is None
                assert s["pct_of_prev"] is None
                assert s["excluded"] is None


def test_failed_rebuild_preserves_previous_outputs(tmp_path):
    out, _ = build(tmp_path, fx.base())
    names = ("clinical.db", "rejects.csv", "report.json")
    before = {name: (out / name).read_bytes() for name in names}

    # 1. Leak scan failure must leave previous outputs intact.
    leak = fx.base()
    leak["medications.csv"].append(fx.medication(1, drug="Aspirin for Testlast1 81 MG"))
    with pytest.raises(SystemExit, match="Leak scan failed"):
        Builder(fx.write(tmp_path / "leak", leak), KEY).run(out)
    assert {name: (out / name).read_bytes() for name in names} == before

    # 2. Missing column failure must leave previous outputs intact.
    missing_col = tmp_path / "missing_col"
    fx.write(missing_col, fx.base())
    (missing_col / "observations.csv").write_text("DATE,PATIENT,CODE,VALUE\n")
    with pytest.raises(SystemExit, match="UNITS"):
        Builder(missing_col, KEY).run(out)
    assert {name: (out / name).read_bytes() for name in names} == before

    # 3. Missing file failure must leave previous outputs intact.
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(SystemExit, match="Missing file"):
        Builder(empty, KEY).run(out)
    assert {name: (out / name).read_bytes() for name in names} == before

    # No leftover staging directories.
    assert [p.name for p in out.iterdir() if p.name.startswith(".staging_")] == []


def test_vercel_synthetic_entrypoint_loads():
    import api.index as vercel_app

    with TestClient(vercel_app.app) as client:
        assert client.get("/health").json() == {"status": "ok", "mode": "synthetic-demo"}
        assert client.get("/research-question").status_code == 200
        assert client.get("/research-breakdown").status_code == 200
        assert client.get("/report").status_code == 200
        # Intersection scenario: each query passes alone, combined fails with 403.
        assert client.post("/count", json={"drug": "metformin"}).status_code == 200
        assert client.post(
            "/count", json={"diagnosis": fx.DEMO_INTERSECTION_DIAGNOSIS}
        ).status_code == 200
        inter = client.post(
            "/count",
            json={"diagnosis": fx.DEMO_INTERSECTION_DIAGNOSIS, "drug": "metformin"},
        )
        assert inter.status_code == 403 and "patients" not in inter.json()


def test_demo_script_masks_identity_probe_and_passes_intersection():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "demo.py")],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    for forbidden in ("raw-patient-", "999-00-", "Testfirst", "Testlast", "Imaginary Lane"):
        assert forbidden not in out
        assert forbidden not in proc.stderr
    assert "identity field probe (patient_id masked)" in out
    assert "-> HTTP 422 Extra inputs are not permitted." in out
    assert "drug metformin alone\n    -> HTTP 200 {'patients': 12}" in out
    assert f"diagnosis {fx.DEMO_INTERSECTION_DIAGNOSIS} alone\n    -> HTTP 200 {{'patients': 13}}" in out
    assert f"intersection {fx.DEMO_INTERSECTION_DIAGNOSIS} + metformin\n    -> HTTP 403" in out
    assert "VERIFIED MATCH (12)" in out
    assert "Prior clinical.db preserved byte-for-byte: True" in out


def test_demo_shift_compare_handles_match_refusal_and_mismatch(capsys):
    assert demo.compare_shift("eq", (200, {"patients": 12}), (200, {"patients": 12})) is True
    assert "VERIFIED MATCH (12)" in capsys.readouterr().out

    assert demo.compare_shift("refused", (403, {"detail": "Refused"}), (403, {"detail": "Refused"})) is True
    msg = capsys.readouterr().out
    assert "BOTH REFUSED" in msg and "VERIFIED MATCH" not in msg

    assert demo.compare_shift("diff", (200, {"patients": 12}), (200, {"patients": 11})) is False
    assert "MISMATCH" in capsys.readouterr().out
    assert demo.compare_shift("mixed", (200, {"patients": 10}), (403, {"detail": "Refused"})) is False
    assert "MISMATCH" in capsys.readouterr().out


def test_api_index_rebuilds_when_cached_demo_stamp_is_stale(tmp_path, monkeypatch):
    import api.index as vercel_app

    monkeypatch.setattr(vercel_app, "_DEMO_ROOT", tmp_path)
    monkeypatch.setattr(vercel_app, "_DB_PATH", tmp_path / "out" / "clinical.db")
    monkeypatch.setattr(vercel_app, "_STAMP_PATH", tmp_path / "out" / "clinical.db.sha256")

    db_path = vercel_app._build_fixture_db()
    assert db_path.is_file()
    # Corrupt cache file and write an outdated stamp; rebuild must replace it.
    db_path.write_bytes(b"stale-db")
    vercel_app._STAMP_PATH.write_text("outdated-stamp", encoding="utf-8")

    rebuilt = vercel_app._build_fixture_db()
    assert rebuilt.read_bytes() != b"stale-db"
    with queries.connect(rebuilt) as db:
        assert queries.research_question(db) == 12


@pytest.mark.parametrize(
    "matched,expected_line",
    [
        (9, "Reference answer from raw files: refused (under 10)"),
        (25, "Reference answer from raw files: refused (small complement)"),
        (22, "Reference answer from raw files: 22"),
    ],
)
def test_reference_check_under10_and_complement_refusals(tmp_path, matched, expected_line):
    data = {
        "patients.csv": [fx.patient(n) for n in range(1, 33)],
        "conditions.csv": [fx.condition(n) for n in range(1, matched + 1)],
        "medications.csv": [fx.medication(n) for n in range(1, matched + 1)],
        "observations.csv": [fx.hba1c(n) for n in range(1, matched + 1)],
    }
    src = fx.write(tmp_path / "ref_data", data)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "reference_check.py"), "--data", str(src)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == expected_line
    if matched == 25:
        assert "25" not in proc.stdout


def test_second_distinct_dataset_and_temporal_edge_cases(tmp_path):
    # Completely different patient IDs and cohort size (14 qualifying out of 40).
    def alt_id(n):
        return f"alt-subj-{1000 + n}"

    def alt_patient(n, born="1980-06-15"):
        return [alt_id(n), born, "", f"888-11-{n:04d}", f"D{n:06d}", f"P{n:06d}", f"F{n}", f"Surname{n}", "", "M", f"{n} Oak Rd"]

    patients = [alt_patient(n) for n in range(1, 41)]
    conditions = []
    medications = []
    observations = []

    # 1..14 qualify: 1 turns 18 on exact start date; 14 has multiple qualifying labs (counted once).
    patients[0][1] = "2000-03-01"
    for n in range(1, 15):
        conditions.append(["2016-01-01", "", alt_id(n), "e", "44054006", "Diabetes"])
        medications.append(["2018-03-01T10:00:00Z", "", alt_id(n), "e", "860975", "Metformin 500mg Oral Tablet"])
        observations.append(["2018-03-02T01:00:00+09:00", alt_id(n), "e", "4548-4", "HbA1c", "5.71", "%", "numeric"])
    observations.append(["2019-07-01", alt_id(14), "e", "4548-4", "HbA1c", "7.4", "%", "numeric"])
    # Exact duplicate rows across files must not double-count.
    conditions.append(conditions[0])
    medications.append(medications[0])
    observations.append(observations[0])

    # 15: same-day timestamp with UTC offset flipping UTC day -> excluded.
    conditions.append(["2016-01-01", "", alt_id(15), "e", "44054006", "Diabetes"])
    medications.append(["2018-03-01T00:30:00Z", "", alt_id(15), "e", "860975", "Metformin 500mg Oral Tablet"])
    observations.append(["2018-03-01T23:59:59-07:00", alt_id(15), "e", "4548-4", "HbA1c", "8.0", "%", "numeric"])

    # 16: exact 5.7% threshold -> excluded.
    conditions.append(["2016-01-01", "", alt_id(16), "e", "44054006", "Diabetes"])
    medications.append(["2018-03-01", "", alt_id(16), "e", "860975", "Metformin ER 500 MG"])
    observations.append(["2019-01-01", alt_id(16), "e", "4548-4", "HbA1c", "5.7", "%", "numeric"])

    # 17: started Metformin ER at 17, restarted regular metformin at 19 -> excluded.
    patients[16][1] = "2000-05-05"
    conditions.append(["2016-01-01", "", alt_id(17), "e", "44054006", "Diabetes"])
    medications.append(["2018-05-04", "", alt_id(17), "e", "860975", "Metformin ER 500 MG Oral Tablet"])
    medications.append(["2019-06-01", "", alt_id(17), "e", "860975", "Metformin 500mg Oral Tablet"])
    observations.append(["2020-01-01", alt_id(17), "e", "4548-4", "HbA1c", "7.0", "%", "numeric"])

    dataset = {
        "patients.csv": patients,
        "conditions.csv": conditions,
        "medications.csv": medications,
        "observations.csv": observations,
    }
    out_s, rep_s = build(tmp_path, dataset, shift=True, out_name="alt_s", data_name="alt_d1")
    out_u, _ = build(tmp_path, dataset, shift=False, out_name="alt_u", data_name="alt_d2")

    with queries.connect(out_s / "clinical.db") as ds, queries.connect(out_u / "clinical.db") as du:
        assert queries.research_question(ds) == 14
        assert queries.research_question(du) == 14
    for stats in rep_s["files"].values():
        assert stats["rows_read"] == stats["rows_loaded"] + stats["rows_rejected"] + stats["rows_removed"]


def test_row_reconciliation_rejects_csv_and_normalizations_suppression(tmp_path):
    data = fx.demo_dataset()
    out, report = build(tmp_path, data)
    for stats in report["files"].values():
        assert stats["rows_read"] == stats["rows_loaded"] + stats["rows_rejected"] + stats["rows_removed"]
    norms = report["normalizations"]
    assert norms["medication_names_normalised"] == 14
    assert norms["timestamps_truncated_to_date"] == 24
    assert norms["units_converted"] == 2
    assert norms["unit_cases_normalised"] == 0

    with open(out / "rejects.csv", newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == ["file", "line", "action", "reason"]
    joined = "\n".join(",".join(r) for r in rows[1:])
    assert "raw-patient-" not in joined
    assert "Testlast" not in joined

    with TestClient(create_app(out / "clinical.db")) as client:
        pub = client.get("/report").json()
        assert pub["normalizations"]["medication_names_normalised"] == 14
        assert pub["normalizations"]["timestamps_truncated_to_date"] == 24
        # units_converted is 2 (< 10) -> must be suppressed on GET /report.
        assert pub["normalizations"]["units_converted"] is None
        assert pub["normalizations_suppressed"] is True
