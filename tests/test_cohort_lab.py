import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pipeline import cohort_lab, queries
from pipeline.api import create_app
from pipeline.build import Builder
from tests import fixtures as fx


def _diff_rows(rows_a, rows_b):
    assert len(rows_a) == len(rows_b)
    diffs = []
    for idx, (ra, rb) in enumerate(zip(rows_a, rows_b)):
        if ra != rb:
            cols = [c for c, (va, vb) in enumerate(zip(ra, rb)) if va != vb]
            diffs.append((idx, cols, ra, rb))
    return diffs


def test_all_three_experiments_produce_expected_outcomes_and_shift_parity():
    cohort_lab.clear_cache()
    for scenario in ("threshold", "calendar_day", "first_start"):
        res = cohort_lab.run_experiment(scenario, use_cache=False)
        assert res["scenario"] == scenario
        assert res["experiment_label"] == "Synthetic experiment"
        assert res["suppressed"] is False
        assert res["date_shift_verified"] is True
        assert res["date_shift_label"] == "Date shifting verified"
        assert res["cached"] is False
        v0, v1 = res["variants"]
        assert v0["patients"] == 12
        assert v1["patients"] == 22
        assert res["delta"] == 10
        assert v0["shift_status"] == "verified"
        assert v1["shift_status"] == "verified"


def test_each_experiment_changes_only_intended_clinical_field():
    # threshold: only observations.csv VALUE (column 5) differs for rows 12..21.
    a, b = cohort_lab.build_scenario_datasets("threshold")
    assert a["patients.csv"] == b["patients.csv"]
    assert a["conditions.csv"] == b["conditions.csv"]
    assert a["medications.csv"] == b["medications.csv"]
    obs_diffs = _diff_rows(a["observations.csv"], b["observations.csv"])
    assert len(obs_diffs) == 10
    assert all(cols == [5] and ra[5] == "5.7" and rb[5] == "5.8" for _, cols, ra, rb in obs_diffs)

    # calendar_day: only observations.csv DATE (column 0) differs for rows 12..21.
    a, b = cohort_lab.build_scenario_datasets("calendar_day")
    assert a["patients.csv"] == b["patients.csv"]
    assert a["conditions.csv"] == b["conditions.csv"]
    assert a["medications.csv"] == b["medications.csv"]
    obs_diffs = _diff_rows(a["observations.csv"], b["observations.csv"])
    assert len(obs_diffs) == 10
    assert all(
        cols == [0]
        and ra[0] == "2018-03-01T23:59:59-07:00"
        and rb[0] == "2018-03-02T00:00:01+09:00"
        for _, cols, ra, rb in obs_diffs
    )

    # first_start: only medications.csv earliest START (column 0) differs for 10 ER rows.
    a, b = cohort_lab.build_scenario_datasets("first_start")
    assert a["patients.csv"] == b["patients.csv"]
    assert a["conditions.csv"] == b["conditions.csv"]
    assert a["observations.csv"] == b["observations.csv"]
    med_diffs = _diff_rows(a["medications.csv"], b["medications.csv"])
    assert len(med_diffs) == 10
    assert all(
        cols == [0]
        and ra[0] == "2018-02-28"
        and rb[0] == "2018-03-01"
        and "ER" in ra[5]
        and ra[5] == rb[5]
        for _, cols, ra, rb in med_diffs
    )


def test_mismatch_and_double_refusal_cannot_verify():
    meta = {"scenario": "threshold", **cohort_lab.SCENARIOS["threshold"]}

    assert cohort_lab.compare_shift_counts(12, 11)[0] == "mismatch"
    assert cohort_lab.compare_shift_counts(12, None)[0] == "mismatch"
    assert cohort_lab.compare_shift_counts(None, None)[0] == "refused"

    mismatch = cohort_lab.evaluate_comparison(meta, 12, 11, 22, 22)
    assert mismatch["date_shift_verified"] is False
    assert mismatch["date_shift_label"] == "Date-shift check failed"
    assert mismatch["delta"] is None
    assert all(v["patients"] is None for v in mismatch["variants"])

    double_refused = cohort_lab.evaluate_comparison(meta, None, None, None, None)
    assert double_refused["suppressed"] is True
    assert double_refused["date_shift_verified"] is False
    assert double_refused["delta"] is None
    assert all(v["patients"] is None for v in double_refused["variants"])


def test_refused_count_or_unsafe_difference_suppresses_comparison():
    meta = {"scenario": "threshold", **cohort_lab.SCENARIOS["threshold"]}

    # Difference of 5 (< 10) must suppress both counts and delta.
    unsafe = cohort_lab.evaluate_comparison(meta, 12, 12, 17, 17)
    assert unsafe["suppressed"] is True
    assert unsafe["date_shift_verified"] is False
    assert unsafe["delta"] is None
    assert all(v["patients"] is None for v in unsafe["variants"])
    assert unsafe["date_shift_label"] == "Date-shift verification suppressed"

    # Single refused count must suppress entire comparison.
    refused = cohort_lab.evaluate_comparison(meta, None, None, 22, 22)
    assert refused["suppressed"] is True
    assert refused["date_shift_verified"] is False
    assert refused["delta"] is None
    assert all(v["patients"] is None for v in refused["variants"])


def test_cohort_lab_endpoint_validation_cache_and_isolation(tmp_path):
    cohort_lab.clear_cache()
    src = fx.write(tmp_path / "active_data", fx.demo_dataset())
    out = tmp_path / "active_out"
    Builder(src, b"active-key").run(out)
    db_path = out / "clinical.db"
    before_bytes = db_path.read_bytes()

    with TestClient(create_app(db_path, demo_mode=True)) as client:
        before_rq = client.get("/research-question").json()
        assert before_rq == {"patients": 12}

        first = client.post("/cohort-lab", json={"scenario": "threshold"})
        assert first.status_code == 200
        body = first.json()
        assert body["cached"] is False
        assert body["delta"] == 10
        assert "raw-patient-" not in first.text
        assert str(tmp_path) not in first.text
        assert "SELECT" not in first.text

        second = client.post("/cohort-lab", json={"scenario": "threshold"})
        assert second.status_code == 200
        assert second.json()["cached"] is True

        # Invalid scenario and extra fields return sanitised 422 without echoing inputs.
        bad_scenario = client.post("/cohort-lab", json={"scenario": "drop-table-secret"})
        assert bad_scenario.status_code == 422
        assert "drop-table-secret" not in bad_scenario.text
        assert bad_scenario.json()["detail"][0]["loc"] == ["body", "scenario"]

        extra = client.post(
            "/cohort-lab",
            json={"scenario": "threshold", "patient_id": fx.pid(1)},
        )
        assert extra.status_code == 422
        assert fx.pid(1) not in extra.text
        assert "(unexpected field)" in extra.json()["detail"][0]["loc"]

        # Active DB and research answer remain unchanged.
        assert client.get("/research-question").json() == before_rq
    assert db_path.read_bytes() == before_bytes


def test_cohort_lab_cleans_up_temp_dirs():
    tmp_root = Path(tempfile.gettempdir())
    before = {p.name for p in tmp_root.glob("cdp_lab_*")}
    cohort_lab.run_experiment("calendar_day", use_cache=False)
    after = {p.name for p in tmp_root.glob("cdp_lab_*")}
    assert after == before
