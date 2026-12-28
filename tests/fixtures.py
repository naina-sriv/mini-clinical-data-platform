import csv
import sys
from pathlib import Path

HEADERS = {
    "patients.csv": "Id,BIRTHDATE,DEATHDATE,SSN,DRIVERS,PASSPORT,FIRST,LAST,MAIDEN,GENDER,ADDRESS",
    "conditions.csv": "START,STOP,PATIENT,ENCOUNTER,CODE,DESCRIPTION",
    "medications.csv": "START,STOP,PATIENT,ENCOUNTER,CODE,DESCRIPTION",
    "observations.csv": "DATE,PATIENT,ENCOUNTER,CODE,DESCRIPTION,VALUE,UNITS,TYPE",
}
DRUG = "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"
DEMO_RARE_DIAGNOSIS = "99999999"
DEMO_INTERSECTION_DIAGNOSIS = "38341003"
DEMO_FIXTURE_VERSION = "v2"


def pid(n):
    return f"raw-patient-{n:03d}"


def patient(n, born="1970-05-05"):
    return [
        pid(n),
        born,
        "",
        f"999-00-{n:04d}",
        f"S999{n:05d}",
        f"X{n:06d}X",
        f"Testfirst{n}",
        f"Testlast{n}",
        "",
        "F",
        f"{n} Imaginary Lane",
    ]


def condition(n, code="44054006", desc="Diabetes", start="2015-01-01", stop=""):
    return [start, stop, pid(n), "enc", code, desc]


def medication(n, start="2018-03-01T23:30:00Z", stop="", drug=DRUG):
    return [start, stop, pid(n), "enc", "860975", drug]


def hba1c(n, when="2019-01-01T08:00:00Z", value="6.5", unit="%"):
    return [when, pid(n), "enc", "4548-4", "Hemoglobin A1c", value, unit, "numeric"]


def base():
    return {
        "patients.csv": [patient(n) for n in range(1, 33)],
        "conditions.csv": [condition(n) for n in range(1, 13)],
        "medications.csv": [medication(n) for n in range(1, 13)],
        "observations.csv": [hba1c(n) for n in range(1, 13)],
    }


def write(folder, data):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in data.items():
        with open(folder / name, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(HEADERS[name].split(","))
            writer.writerows(rows)
    return folder


def bad_inputs():
    data = base()
    data["observations.csv"] += [
        hba1c(1, when="2023-02-30"),
        hba1c(999),
        hba1c(1),
        hba1c(2, when="2019-02-02", value=""),
        hba1c(3, when="1901-01-01"),
    ]
    data["observations.csv"] += [
        hba1c(4, when="2019-03-03", value="48", unit="mmol/mol"),
        hba1c(5, when="2019-03-03", value="140", unit="mg/dL"),
        hba1c(6, when="2019-03-03", value="48", unit="%"),
    ]
    data["medications.csv"].append(medication(7, start="2019-05-05", stop="2019-01-01"))
    return data


def demo_dataset():
    """Shared synthetic demo dataset used by demo.py and api/index.py.

    Contains:
    - All bad_inputs() ingestion edge cases plus extra bad timestamp, MMOL/MOL, future STOP.
    - Rare diagnosis 99999999 (1 patient: fails alone with 403).
    - Intersection diagnosis 38341003 (13 patients total, safe complement of 19;
      overlaps metformin patients 1..12 on patients 10..12 = 3 patients, so both
      queries return 200 individually while their intersection returns 403).
    - Research cohort answer remains unchanged at 12.
    """
    data = bad_inputs()
    data["conditions.csv"].append(condition(20, code=DEMO_RARE_DIAGNOSIS, desc="Rare disease"))
    # Valid diagnosis 38341003: 10..22 = 13 patients (10..12 overlap metformin -> 3 patients).
    for n in range(10, 23):
        data["conditions.csv"].append(
            condition(n, code=DEMO_INTERSECTION_DIAGNOSIS, desc="Hypertension")
        )
    data["observations.csv"].append(hba1c(1, when="2020-01-31T25:99:00Z"))
    data["observations.csv"].append(hba1c(4, when="2019-04-04", value="50", unit="MMOL/MOL"))
    data["medications.csv"].append(medication(8, start="2019-05-05", stop="2099-01-01"))
    data["patients.csv"][0][6] = "Blank"
    data["patients.csv"][1][6] = "Young"
    return data


if __name__ == "__main__":
    write(sys.argv[1], bad_inputs())
