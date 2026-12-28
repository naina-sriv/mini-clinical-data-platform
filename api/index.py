import hashlib
import json
import os
import tempfile
from pathlib import Path

from pipeline.api import create_app
from pipeline.build import Builder
from tests import fixtures as fx

_DEMO_ROOT = Path(tempfile.gettempdir()) / "safecohort_demo"
_DB_PATH = _DEMO_ROOT / "out" / "clinical.db"
_STAMP_PATH = _DEMO_ROOT / "out" / "clinical.db.sha256"


def _fixture_fingerprint(data):
    root = Path(__file__).resolve().parent.parent
    hasher = hashlib.sha256()
    hasher.update(fx.DEMO_FIXTURE_VERSION.encode("utf-8"))
    hasher.update(json.dumps(data, sort_keys=True).encode("utf-8"))
    for rel in ("pipeline/build.py", "pipeline/rules.py", "pipeline/privacy.py", "pipeline/queries.py"):
        hasher.update((root / rel).read_bytes())
    return hasher.hexdigest()


def _build_fixture_db():
    data = fx.demo_dataset()
    stamp = _fixture_fingerprint(data)
    if _DB_PATH.exists() and _STAMP_PATH.exists():
        if _STAMP_PATH.read_text(encoding="utf-8").strip() == stamp:
            return _DB_PATH
    data_dir = fx.write(_DEMO_ROOT / "data", data)
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stage_", dir=_DEMO_ROOT) as stage:
        staging = Path(stage)
        Builder(data_dir, b"public-synthetic-demo-key").run(staging)
        os.replace(staging / "clinical.db", _DB_PATH)
        tmp_stamp = staging / "clinical.db.sha256"
        tmp_stamp.write_text(stamp, encoding="utf-8")
        os.replace(tmp_stamp, _STAMP_PATH)
    return _DB_PATH


app = create_app(_build_fixture_db(), demo_mode=True)
