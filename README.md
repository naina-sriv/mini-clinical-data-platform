# Mini Clinical Data Platform

## Setup (Python 3.10+)

```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Run

```bash
python run.py --data path/to/coherent-clinical-data-csv
```

Writes `out/clinical.db`, `out/rejects.csv`, and `out/report.json`, and prints
the research answer. The pipeline itself uses only the standard library; the
packages are for the API and tests.

```bash
python reference_check.py --data <folder>   # independent answer from the raw files
python demo.py --data <folder>              # demo: answer, bad inputs, blocked queries
python -m pytest -q                         # tests
python serve.py --out out                   # UI at http://127.0.0.1:8000/ (docs at /docs)
```

## Deploy public synthetic demo (Vercel)

Push this folder to GitHub and import it in Vercel — zero extra build config
needed (`api/index.py` + `vercel.json`). The deployed demo runs **only** on the
tiny made-up fixture data (`tests/fixtures.py`, answer = `12`); real Coherent
CSVs are never uploaded.

## Example queries

```bash
curl http://127.0.0.1:8000/research-question
curl http://127.0.0.1:8000/catalog
curl http://127.0.0.1:8000/report
curl -X POST http://127.0.0.1:8000/count \
  -H "content-type: application/json" \
  -d '{"diagnosis":"44054006","drug":"metformin","lab":{"code":"4548-4","op":">","value":5.7}}'
```

`/count` combines filters with no date ordering; `/research-question` applies
the date and age rules. `/catalog` hides groups with fewer than 10 patients or
leaving out 1–9 patients.

## Submission & privacy notes

- Do **not** upload `coherent-clinical-data-csv`, `out/`, `*.csv`, `*.db`, or `.cdp_key` (all ignored via `.gitignore`).
- The first run creates `.cdp_key`, the secret behind the made-up IDs. Keep it private and do not submit it.
- Design notes, limits, multi-query differencing defense, and AI log are in [DESIGN.md](DESIGN.md).
