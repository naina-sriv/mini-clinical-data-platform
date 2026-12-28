# SafeCohort

SafeCohort turns four synthetic clinical CSV files into a pseudonymous SQLite database. The Streamlit dashboard and FastAPI service return aggregate counts.

The research query counts patients with type 2 diabetes who were at least 18 when they first started metformin and had an HbA1c above 5.7% on a later calendar day.

## Quick start

Use Python 3.10 or later. From the project root, run the following in PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

On macOS or Linux, create the environment with `python3 -m venv .venv` and activate it with `source .venv/bin/activate`.

The [dashboard](http://localhost:8501) opens `out/clinical.db` or a 32-patient synthetic demo if the file is missing. Set `SAFECOHORT_DB` to override the database path. **Cohort Lab** tests the threshold, date and age rules on separate synthetic cohorts.

## Build a local database

Point `--data` at a folder containing `patients.csv`, `conditions.csv`, `medications.csv` and `observations.csv`.

```sh
python run.py --data path/to/coherent-clinical-data-csv
```

The build writes `clinical.db`, `rejects.csv` and `report.json` to `out/`. Keep the source data, outputs and `.cdp_key` private.

## Run the API and checks

| Command | Purpose |
| --- | --- |
| `python serve.py` | Serve the local database and [API docs](http://127.0.0.1:8000/docs). |
| `python demo.py` | Check invalid inputs, date shifting and privacy rules on generated data. |
| `python -m pytest -q` | Run the test suite. |

The dashboard runs independently of the API. Both refuse counts below 10 and counts that leave only 1 to 9 patients outside the group.

[Proposal](proposal/PROPOSAL.tex) · [Design and AI log](DESIGN.md) · [One-page summary](DESIGN_ONE_PAGE.pdf)
