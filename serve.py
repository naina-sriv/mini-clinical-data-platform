#!/usr/bin/env python3
import argparse
from pathlib import Path

import uvicorn

from pipeline.api import create_app

parser = argparse.ArgumentParser()
parser.add_argument("--out", default="out")
parser.add_argument("--port", type=int, default=8000)
args = parser.parse_args()

db_path = Path(args.out) / "clinical.db"
if not db_path.is_file():
    raise SystemExit(
        f"Database not found: {db_path}. Run `python run.py --data <folder>` first."
    )
uvicorn.run(create_app(db_path), host="127.0.0.1", port=args.port)
