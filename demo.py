#!/usr/bin/env python3
import argparse
import sys
import tempfile
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from pipeline.api import create_app
from pipeline.build import Builder
from tests import fixtures as fx


def build_and_fetch_rq(data_dir, out_dir, shift_dates, as_of):
    report = Builder(data_dir, b"demo-key", shift_dates=shift_dates, as_of=as_of).run(out_dir)
    with TestClient(create_app(Path(out_dir) / "clinical.db")) as client:
        res = client.get("/research-question")
        return report, res.status_code, res.json()


def compare_shift(label, shifted, unshifted):
    s_status, s_body = shifted
    u_status, u_body = unshifted
    print(f"  {label}:")
    print(f"    with date shifting:    HTTP {s_status} {s_body}")
    print(f"    without date shifting: HTTP {u_status} {u_body}")
    if (
        s_status == 200
        and u_status == 200
        and isinstance(s_body.get("patients"), int)
        and s_body.get("patients") == u_body.get("patients")
    ):
        print(f"    -> VERIFIED MATCH ({s_body['patients']})")
        return True
    if s_status == 403 and u_status == 403:
        print("    -> BOTH REFUSED (cannot verify numeric equality; privacy guard active)")
        return True
    print("    -> MISMATCH (shift comparison failed)")
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", help="official or local synthetic CSV folder (optional)")
    args = parser.parse_args()

    as_of = date.today()
    all_ok = True

    with tempfile.TemporaryDirectory(prefix="cdp_demo_") as tmp:
        tmp = Path(tmp)

        if args.data:
            print("== Official synthetic dataset (local synthetic CSVs) ==")
            _, s_code, s_body = build_and_fetch_rq(args.data, tmp / "local_shifted", True, as_of)
            _, u_code, u_body = build_and_fetch_rq(args.data, tmp / "local_unshifted", False, as_of)
            if not compare_shift("Research question parity", (s_code, s_body), (u_code, u_body)):
                all_ok = False
            print()

        print("== Generated synthetic fixture (bad inputs + intersection scenario) ==")
        demo_data = fx.demo_dataset()
        data_dir = fx.write(tmp / "demo_data", demo_data)
        shifted_out = tmp / "demo_shifted"
        report, s_code, s_body = build_and_fetch_rq(data_dir, shifted_out, True, as_of)
        _, u_code, u_body = build_and_fetch_rq(data_dir, tmp / "demo_unshifted", False, as_of)

        for rule in report["rules"]:
            print(
                f"  {rule['rows']:>2} {rule['action']:<8} "
                f"{rule['file']:<17} {rule['reason']}"
            )
        if not compare_shift("Fixture shift parity", (s_code, s_body), (u_code, u_body)):
            all_ok = False

        print("\n== Local normalization summary (exact local audit) ==")
        for key, value in report.get("normalizations", {}).items():
            print(f"  {key}: {value}")

        print("\n== Local row reconciliation ==")
        for file, stats in report["files"].items():
            reconciled = (
                stats["rows_loaded"] + stats["rows_rejected"] + stats["rows_removed"]
            )
            ok = reconciled == stats["rows_read"]
            if not ok:
                all_ok = False
            print(
                f"  {file:<17} read={stats['rows_read']} loaded={stats['rows_loaded']} "
                f"rejected={stats['rows_rejected']} removed={stats['rows_removed']} "
                f"changed={stats['rows_changed']} ({'ok' if ok else 'MISMATCH'})"
            )

        with TestClient(create_app(shifted_out / "clinical.db", demo_mode=True)) as client:
            print("\n== Research cohort breakdown (privacy-safe) ==")
            for stage in client.get("/research-breakdown").json()["stages"]:
                count = "suppressed" if stage["suppressed"] else stage["patients"]
                print(f"  {stage['step']}. {stage['label']:<26} {count}")

            print("\n== Safe catalog (rare diagnosis 99999999 hidden) ==")
            print(" ", client.get("/catalog").json())

            print("\n== Queries (including valid intersection attack) ==")
            queries_to_run = [
                ("drug metformin alone", {"drug": "metformin"}, 200),
                (
                    f"diagnosis {fx.DEMO_INTERSECTION_DIAGNOSIS} alone",
                    {"diagnosis": fx.DEMO_INTERSECTION_DIAGNOSIS},
                    200,
                ),
                (
                    f"intersection {fx.DEMO_INTERSECTION_DIAGNOSIS} + metformin",
                    {"diagnosis": fx.DEMO_INTERSECTION_DIAGNOSIS, "drug": "metformin"},
                    403,
                ),
                (
                    "HbA1c > 5.65",
                    {"lab": {"code": "4548-4", "op": ">", "value": 5.65}},
                    200,
                ),
                (
                    f"rare diagnosis {fx.DEMO_RARE_DIAGNOSIS} alone",
                    {"diagnosis": fx.DEMO_RARE_DIAGNOSIS},
                    403,
                ),
                (
                    "identity field probe (patient_id masked)",
                    {"patient_id": fx.pid(1)},
                    422,
                ),
                (
                    "precision probe (lab value 6.4999)",
                    {"lab": {"code": "4548-4", "op": ">", "value": 6.4999}},
                    422,
                ),
                (
                    "SQL injection probe",
                    {"diagnosis": "1 OR 1=1"},
                    422,
                ),
            ]
            for label, payload, expected in queries_to_run:
                response = client.post("/count", json=payload)
                body = response.json()
                detail = body["detail"][0]["msg"] if response.status_code == 422 else body
                ok = response.status_code == expected
                if not ok:
                    all_ok = False
                if label.startswith("identity field probe") and fx.pid(1) in response.text:
                    all_ok = False
                    detail = "ERROR: identifier echoed in response"
                print(f"  {label}\n    -> HTTP {response.status_code} {detail}")

        print("\n== Leak gate & safe rebuild preservation ==")
        before_bytes = (shifted_out / "clinical.db").read_bytes()
        leak_data = fx.base()
        leak_data["medications.csv"].append(
            fx.medication(1, drug="Aspirin for Testlast1 81 MG")
        )
        try:
            Builder(fx.write(tmp / "leak_data", leak_data), b"demo-key", as_of=as_of).run(
                shifted_out
            )
            print("  ERROR: leak gate failed to block build")
            all_ok = False
        except SystemExit as exc:
            preserved = (shifted_out / "clinical.db").read_bytes() == before_bytes
            if not preserved:
                all_ok = False
            print(f"  Blocked as expected: {exc}")
            print(f"  Prior clinical.db preserved byte-for-byte: {preserved}")

    if not all_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
