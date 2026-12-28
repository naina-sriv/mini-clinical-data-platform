# SafeCohort design and AI log

[Setup](README.md) | [Proposal](proposal/PROPOSAL.tex) | [Printable summary](DESIGN_ONE_PAGE.pdf) | [Summary source](DESIGN_ONE_PAGE.html)

## Architecture

The Python [builder](pipeline/build.py) reads four synthetic CSVs into an in-memory SQLite database. It validates and links records, normalises values, removes identifiers and rebuilds the clinical tables in a stable order. After scanning for identifiers, it compacts the database with `VACUUM` and stages the database, audit log and report. Each file is replaced separately. On a replacement error, the builder attempts to restore the previous files.

[Streamlit](app.py) and [FastAPI](pipeline/api.py) both call the same [read-only queries](pipeline/queries.py). The dashboard does not need a running API server.

| Entry point | Data source |
| --- | --- |
| `python -m streamlit run app.py` | Uses `SAFECOHORT_DB` if set. Otherwise it opens `out/clinical.db` or falls back to the generated demo. An invalid override stops the app. |
| `python serve.py --out out` | Requires `clinical.db` in the selected directory. The root returns JSON and `/docs` lists the API operations. |
| [Vercel entry point](api/index.py) | Serves the API with generated data only. A fingerprint of the fixture and pipeline files determines when to rebuild the cached database. |

## Research question

`GET /research-question` counts each qualifying patient once. The query finds the earliest recognised metformin start **before** checking age. A patient who started extended-release metformin at 17 and restarted at 19 is ineligible.

| Rule | Interpretation |
| --- | --- |
| Type 2 diabetes | SNOMED `44054006` on any valid date. |
| Age | The first metformin start must fall on or after the 18th birthday. For a leap-day birth, the cutoff is 1 March in a non-leap year. |
| HbA1c | At least one LOINC `4548-4` result strictly above 5.7% on a strictly later calendar day. Exactly 5.7% and later times on the start day do not qualify. |

`POST /count` intersects diagnosis, generic ingredient and lab filters. It has no age or event-ordering rule. Use the research endpoint for the study answer.

## Ingestion and audit

| Input | Handling |
| --- | --- |
| Patient links | Load `patients.csv` first. Reject empty or repeated patient IDs, invalid birth dates and events with unknown or rejected patients. |
| Dates and duplicates | Remove exact rows by SHA-256 before reducing timestamps to their written dates. Validate times and offsets without converting time zones. Reject impossible event dates and events before birth, after death or beyond the run date. Clear and log invalid stop or death dates so valid starts survive. |
| Medications | [Ingredient rules](pipeline/rules.py) remove strengths, release forms and applicable salts, split combinations and map known brands. For example, Janumet maps to sitagliptin and metformin. |
| Lab values | Reject blanks, malformed numeric values and non-finite numbers. Honour categorical observations. Convert HbA1c from mmol/mol to percent and retain numeric values from 3% through 20% under the project's validation rule. |
| Units | Prefer the configured unit, otherwise the most frequent nonblank unit for the code. Keep unitless tests when no unit is known. Reject incompatible units without a defined conversion. |

The local `rejects.csv` lists file, line, action and reason. Each file in `report.json` should satisfy `rows_read = rows_loaded + rows_rejected + rows_removed`. The separate `rows_changed` field counts logged changes. Never add it to the row total. The `normalizations` section counts medication names normalised, timestamps reduced to dates, unit conversions and unit case corrections.

## Privacy and limits

- [Privacy rules](pipeline/privacy.py) replace patient IDs with keyed HMAC-SHA256 pseudonyms. Names, addresses, birth dates and external IDs stay out of clinical tables. The builder drops rare observation text and scans for source identifiers, including short names in context. A match stops the build before publication.
- The builder calculates the 18th birthday before shifting all dates for a patient back by the same 1 to 365 days. This preserves ordering and eligibility. Only the adult cutoff is stored. Other age thresholds require a rebuild.
- Counts below 10 and counts leaving 1 to 9 patients outside the cohort are refused. `GET /catalog` uses the same filter. `GET /research-breakdown` also hides intermediate results when two of its six stages would differ by 1 to 9. `GET /report` hides small audit counts and related totals that could reveal them by subtraction.
- The API masks unexpected field names and excludes submitted values from validation errors. The dashboard masks the identity probe in the request preview.

Two separate requests can still expose a small difference. For example, counts for HbA1c at least 5.7% and strictly above 5.7% could differ by one. The local prototype has no authentication, rate limits or query history. Before shared use, we would authenticate users, compare patient sets across requests and endpoints, block differences of 1 to 9, and limit query frequency.

SQLite avoids a separate server, but the in-memory build must fit in RAM. Exact matching misses near-duplicates, and drug rules may miss unlisted brands. The store remains pseudonymous. Keep source files, local outputs and the key private.

## Cohort Lab

A plausible total can hide a wrong comparison. [Cohort Lab](pipeline/cohort_lab.py) changes one field for 10 of 32 generated patients. It builds both variants in temporary directories with date shifting enabled and disabled, then runs the same guarded research query. The active database stays untouched.

Use the **Cohort Lab** tab or send `{"scenario":"threshold"}` to `POST /cohort-lab`.

| Scenario | Variant A | Variant B |
| --- | --- | --- |
| `threshold` | HbA1c of 5.7% | HbA1c of 5.8% |
| `calendar_day` | Later on the same written day | Next written day, with a different UTC offset |
| `first_start` | Start at 17, restart at 19 | Start at 18, restart at 19 |

Each comparison returned 12 versus 22 patients with either date setting. Refusals, unsafe differences and mismatched runs withhold the comparison. The process caches verified, publishable results.

## Verification

At code revision `996fcd1`, all 92 tests passed. The shared [demo fixture](tests/fixtures.py) produced the following results.

| Check | Observed result |
| --- | --- |
| Research count | 12 of 32 patients with and without date shifting. The independent CSV check also returned 12. |
| Observation audit | 22 read, 14 loaded, 7 rejected and 1 duplicate removed. Two unit conversions were logged separately. |
| Combined filters | Diagnosis `38341003` returned 13, metformin returned 12 and their intersection returned HTTP 403 without a count. |
| Identifier handling | The identity probe returned HTTP 422 without echoing the value. An identifier in a drug name blocked the build and left the previous database unchanged. |

The historical Coherent result was 66 of 3,539 patients at `cfc7f29`. The full dataset was unavailable for this revision. To check a local copy, run both commands on the same directory.

```sh
python demo.py --data path/to/coherent-clinical-data-csv
python reference_check.py --data path/to/coherent-clinical-data-csv
```

The demo compares shifted and unshifted builds, then runs the generated examples. Two refusals do not establish numeric equality. The reference script checks raw CSVs with fewer rules. It searches for the word metformin and accepts percent units only. It skips brand mapping, unit conversion, deduplication and several date checks.

## AI usage log

| Work | What changed after review |
| --- | --- |
| Pipeline tests and cleaning | AI helped draft tests and parsing rules. Review caught dosage separators being treated as drug combinations and an unsupported tenfold globulin conversion. We corrected the parser and rejected the conversion. |
| Storage and API review | AI-assisted checks identified retained SQLite data, source row ordering and validation errors that could echo keys. We enabled secure deletion, rebuilt sorted tables without observation line numbers, compacted the database and sanitised errors. |
| Demo and audit | AI helped build the shared fixture, report counters and shift checks. We replaced a rare-only example with two individually valid filters, masked the identity probe and added the missing complement check to the reference script. |
| Cohort Lab and dashboard | An early comparison labelled a withheld result as verified. We fixed the label and added a regression test. Streamlit replaced the earlier HTML interface and reuses the existing query functions, avoiding a second eligibility calculation. |
| Documentation | AI helped revise the proposal, walkthrough and design notes. We checked the dashboard, API and CLI against the shared fixture and kept the historical Coherent benchmark separate. |
