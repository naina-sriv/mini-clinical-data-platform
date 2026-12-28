"""Controlled synthetic Cohort Lab experiments reusing the real pipeline.

Builds two isolated 32-patient synthetic cohorts per scenario (12 always
eligible, 10 experimental whose boundary condition flips together, 10 always
ineligible), runs Builder both with and without date shifting in a private
temporary directory, and queries each resulting database through the guarded
research_question function.
"""
import copy
import secrets
import tempfile
from datetime import date
from pathlib import Path

from tests import fixtures as fx

from . import queries, rules
from .build import Builder

AS_OF = date(2026, 12, 28)

SCENARIOS = {
    "threshold": {
        "title": "Exactly 5.7%",
        "explanation": (
            "The research question asks for HbA1c strictly above 5.7%. "
            "A value of exactly 5.7% is excluded while 5.8% qualifies."
        ),
        "variants": (
            {
                "id": "at_threshold",
                "label": "HbA1c 5.7%",
                "value": "5.7%",
                "detail": "Exactly at the threshold",
            },
            {
                "id": "above_threshold",
                "label": "HbA1c 5.8%",
                "value": "5.8%",
                "detail": "Above the threshold",
            },
        ),
    },
    "calendar_day": {
        "title": "Same day or next day?",
        "explanation": (
            "The research question compares calendar dates as written in the "
            "source files, not UTC-converted timestamps. A test later on the "
            "same written day is excluded even if its UTC offset crosses "
            "midnight; a test on the next written day qualifies even if its "
            "UTC time falls on the prior day."
        ),
        "variants": (
            {
                "id": "same_day",
                "label": "2018-03-01T23:59:59-07:00",
                "value": "Same written day",
                "detail": "UTC date is 2018-03-02, written date is 2018-03-01",
            },
            {
                "id": "next_day",
                "label": "2018-03-02T00:00:01+09:00",
                "value": "Next written day",
                "detail": "UTC date is 2018-03-01, written date is 2018-03-02",
            },
        ),
    },
    "first_start": {
        "title": "Does an adult restart count?",
        "explanation": (
            "Age eligibility is checked on the earliest recognised metformin "
            "START across formulations. Because Metformin ER is recognised as "
            "metformin, an underage first start excludes the cohort even after "
            "a regular metformin restart at age 19."
        ),
        "variants": (
            {
                "id": "before_18",
                "label": "First start 2018-02-28 (age 17)",
                "value": "Age 17 start",
                "detail": "Metformin ER before 18th birthday, restart at 19",
            },
            {
                "id": "on_18",
                "label": "First start 2018-03-01 (age 18)",
                "value": "Age 18 start",
                "detail": "Metformin ER on 18th birthday, restart at 19",
            },
        ),
    },
}

_CACHE = {}


def build_scenario_datasets(scenario):
    if scenario not in SCENARIOS:
        raise ValueError("unsupported scenario")

    data_a = fx.base()
    data_b = fx.base()

    if scenario == "threshold":
        for n in range(13, 23):
            for data, hba1c_val in ((data_a, "5.7"), (data_b, "5.8")):
                data["conditions.csv"].append(fx.condition(n))
                data["medications.csv"].append(fx.medication(n))
                data["observations.csv"].append(
                    fx.hba1c(n, when="2019-01-01T08:00:00Z", value=hba1c_val, unit="%")
                )
    elif scenario == "calendar_day":
        for n in range(13, 23):
            for data, obs_ts in (
                (data_a, "2018-03-01T23:59:59-07:00"),
                (data_b, "2018-03-02T00:00:01+09:00"),
            ):
                data["conditions.csv"].append(fx.condition(n))
                data["medications.csv"].append(
                    fx.medication(n, start="2018-03-01T00:30:00Z")
                )
                data["observations.csv"].append(
                    fx.hba1c(n, when=obs_ts, value="6.5", unit="%")
                )
    elif scenario == "first_start":
        for n in range(13, 23):
            for data, first_start in (
                (data_a, "2018-02-28"),
                (data_b, "2018-03-01"),
            ):
                data["patients.csv"][n - 1][1] = "2000-03-01"
                data["conditions.csv"].append(fx.condition(n))
                data["medications.csv"].append(
                    fx.medication(
                        n,
                        start=first_start,
                        drug="Metformin ER 500 MG Oral Tablet",
                    )
                )
                data["medications.csv"].append(
                    fx.medication(
                        n,
                        start="2019-06-01",
                        drug="Metformin 500mg Oral Tablet",
                    )
                )
                data["observations.csv"].append(
                    fx.hba1c(n, when="2020-01-15T08:00:00Z", value="6.5", unit="%")
                )

    return data_a, data_b


def compare_shift_counts(shifted, unshifted):
    if isinstance(shifted, int) and isinstance(unshifted, int):
        if shifted == unshifted:
            return "verified", "Date shifting verified"
        return "mismatch", "Date-shift mismatch detected"
    if shifted is None and unshifted is None:
        return "refused", "Both refused (cannot verify equality)"
    return "mismatch", "Date-shift status mismatch"


def evaluate_comparison(meta, shifted_a, unshifted_a, shifted_b, unshifted_b):
    status_a, label_a = compare_shift_counts(shifted_a, unshifted_a)
    status_b, label_b = compare_shift_counts(shifted_b, unshifted_b)

    refused_any = any(v is None for v in (shifted_a, unshifted_a, shifted_b, unshifted_b))
    mismatch_any = status_a == "mismatch" or status_b == "mismatch"
    unsafe_diff = False
    delta = None

    if not refused_any and not mismatch_any:
        diff = abs(shifted_b - shifted_a)
        if 0 < diff < rules.MIN_COUNT:
            unsafe_diff = True
        else:
            delta = shifted_b - shifted_a

    suppressed = refused_any or unsafe_diff
    shift_verified = (status_a == "verified" and status_b == "verified")
    if suppressed:
        overall_shift_label = "Date-shift verification suppressed"
    elif mismatch_any:
        overall_shift_label = "Date-shift check failed"
    elif shift_verified:
        overall_shift_label = "Date shifting verified"
    else:
        overall_shift_label = "Date-shift check unverified"

    v0_meta, v1_meta = meta["variants"]
    variants = [
        {
            "id": v0_meta["id"],
            "label": v0_meta["label"],
            "value": v0_meta["value"],
            "detail": v0_meta["detail"],
            "patients": None if suppressed or mismatch_any else shifted_a,
            "shift_status": "suppressed" if suppressed else status_a,
            "shift_label": "Withheld" if suppressed else label_a,
        },
        {
            "id": v1_meta["id"],
            "label": v1_meta["label"],
            "value": v1_meta["value"],
            "detail": v1_meta["detail"],
            "patients": None if suppressed or mismatch_any else shifted_b,
            "shift_status": "suppressed" if suppressed else status_b,
            "shift_label": "Withheld" if suppressed else label_b,
        },
    ]

    return {
        "scenario": meta["scenario"],
        "title": meta["title"],
        "experiment_label": "Synthetic experiment",
        "min_count": rules.MIN_COUNT,
        "suppressed": suppressed,
        "variants": variants,
        "delta": None if suppressed or mismatch_any else delta,
        "date_shift_verified": bool(shift_verified and not suppressed and not mismatch_any),
        "date_shift_label": overall_shift_label,
        "explanation": (
            "Comparison withheld because at least one count or difference would reveal fewer than 10 patients."
            if suppressed
            else (
                "Comparison withheld because shifted and unshifted runs disagreed."
                if mismatch_any
                else meta["explanation"]
            )
        ),
    }


def _run_guarded_rq(data_dir, out_dir, key, shift_dates):
    Builder(data_dir, key, shift_dates=shift_dates, as_of=AS_OF).run(out_dir)
    with queries.connect(Path(out_dir) / "clinical.db") as db:
        try:
            return queries.research_question(db)
        except queries.Refused:
            return None


def run_experiment(scenario, use_cache=True):
    if scenario not in SCENARIOS:
        raise ValueError("unsupported scenario")

    if use_cache and scenario in _CACHE:
        cached_payload = copy.deepcopy(_CACHE[scenario])
        cached_payload["cached"] = True
        return cached_payload

    meta = {"scenario": scenario, **SCENARIOS[scenario]}
    data_a, data_b = build_scenario_datasets(scenario)
    ephemeral_key = secrets.token_bytes(32)

    with tempfile.TemporaryDirectory(prefix="cdp_lab_") as tmp:
        root = Path(tmp)
        src_a = fx.write(root / "data_a", data_a)
        src_b = fx.write(root / "data_b", data_b)
        shifted_a = _run_guarded_rq(src_a, root / "out_a_shifted", ephemeral_key, True)
        unshifted_a = _run_guarded_rq(src_a, root / "out_a_unshifted", ephemeral_key, False)
        shifted_b = _run_guarded_rq(src_b, root / "out_b_shifted", ephemeral_key, True)
        unshifted_b = _run_guarded_rq(src_b, root / "out_b_unshifted", ephemeral_key, False)

    result = evaluate_comparison(meta, shifted_a, unshifted_a, shifted_b, unshifted_b)
    if use_cache and not result["suppressed"] and result["date_shift_verified"]:
        _CACHE[scenario] = copy.deepcopy(result)
    result["cached"] = False
    return result


def clear_cache():
    _CACHE.clear()
