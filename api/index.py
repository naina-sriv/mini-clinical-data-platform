import os
import tempfile
from pathlib import Path

from pipeline.api import create_app
from pipeline.build import Builder
from tests import fixtures as fx

_DEMO_ROOT = Path(tempfile.gettempdir()) / "trialpath_demo"
_DB_PATH = _DEMO_ROOT / "out" / "clinical.db"


def _build_fixture_db():
    if _DB_PATH.exists():
        return _DB_PATH
    data = fx.bad_inputs()
    data["conditions.csv"].append(["2015-01-01", "", fx.pid(20), "enc", "99999999", "Rare disease"])
    data["observations.csv"].append(fx.hba1c(1, when="2020-01-31T25:99:00Z"))
    data["observations.csv"].append(fx.hba1c(4, when="2019-04-04", value="50", unit="MMOL/MOL"))
    data["medications.csv"].append(fx.medication(8, start="2019-05-05", stop="2099-01-01"))
    data["patients.csv"][0][6] = "Blank"
    data["patients.csv"][1][6] = "Young"
    data_dir = fx.write(_DEMO_ROOT / "data", data)
    staging = _DEMO_ROOT / f"out_{os.getpid()}"
    Builder(data_dir, b"public-synthetic-demo-key").run(staging)
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staging / "clinical.db", _DB_PATH)
    return _DB_PATH


app = create_app(_build_fixture_db(), demo_mode=True)
