#!/usr/bin/env python3
import argparse
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from pipeline.api import create_app
from pipeline.build import Builder
from tests import fixtures as fx

parser = argparse.ArgumentParser()
parser.add_argument("--data", help="real data folder (optional)")
args = parser.parse_args()


def run(data_dir, out, **options):
    report = Builder(data_dir, b"demo-key", **options).run(out)
    return TestClient(create_app(f"{out}/clinical.db")), report


with tempfile.TemporaryDirectory(prefix="cdp_demo_") as tmp:
    tmp = Path(tmp)

    if args.data:
        print("== Real data ==")
        for label, shift in (
            ("with date shifting", True),
            ("without date shifting", False),
        ):
            out = tmp / ("real_shifted" if shift else "real_unshifted")
            client, _ = run(args.data, out, shift_dates=shift)
            answer = client.get("/research-question").json()
            print(f"  Research question, {label}:", answer)

    print("\n== Bad inputs (made-up data) ==")
    data = fx.bad_inputs()
    data["conditions.csv"].append(
        ["2015-01-01", "", fx.pid(20), "enc", "99999999", "Rare disease"]
    )
    data["observations.csv"].append(fx.hba1c(1, when="2020-01-31T25:99:00Z"))
    data["observations.csv"].append(
        fx.hba1c(4, when="2019-04-04", value="50", unit="MMOL/MOL")
    )
    data["medications.csv"].append(
        fx.medication(8, start="2019-05-05", stop="2099-01-01")
    )
    data["patients.csv"][0][6] = "Blank"
    data["patients.csv"][1][6] = "Young"
    client, report = run(fx.write(tmp / "bad_data", data), tmp / "bad_out")
    for rule in report["rules"]:
        print(
            f"  {rule['rows']:>2} {rule['action']:<8} "
            f"{rule['file']:<17} {rule['reason']}"
        )
    print("  Research question (expected 12):", client.get("/research-question").json())

    print("\n== Safe catalog (rare diagnosis 99999999 is hidden) ==")
    print(" ", client.get("/catalog").json())

    print("\n== Leak gate (raw name injected into drug text) ==")
    leak_data = fx.base()
    leak_data["medications.csv"].append(
        fx.medication(1, drug="Aspirin for Testlast1 81 MG")
    )
    try:
        run(fx.write(tmp / "leak_data", leak_data), tmp / "leak_out")
    except SystemExit as exc:
        print(f"  Blocked as expected: {exc}")

    print("\n== Queries ==")
    for query in (
        {"drug": "metformin"},
        {"lab": {"code": "4548-4", "op": ">", "value": 5.65}},
        {"diagnosis": "99999999"},
        {"diagnosis": "99999999", "drug": "metformin"},
        {"patient_id": fx.pid(1)},
        {"lab": {"code": "4548-4", "op": ">", "value": 6.4999}},
        {"diagnosis": "1 OR 1=1"},
    ):
        response = client.post("/count", json=query)
        body = response.json()
        detail = body["detail"][0]["msg"] if response.status_code == 422 else body
        print(f"  {query}\n    -> {response.status_code} {detail}")
