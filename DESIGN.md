# Design, Limits & AI Log

**Flow:** 4 CSVs -> validate, de-duplicate, normalise, de-identify (in memory)
-> sort & drop line links -> leak scan -> SQLite -> aggregate-only API.

## Rules

Counts are written to `report.json` and served at `GET /report`.

- Exact duplicates removed by raw-row hash before timestamps are cut to calendar
  dates.
- Dates kept as written (`YYYY-MM-DD`, no timezone shift); timestamp times and
  offsets validated. Impossible, pre-birth, post-death, or future dates
  rejected; bad/future `STOP` or `DEATHDATE` cleared and logged (row kept so a
  first metformin date cannot shift).
- Unknown patients, duplicate patient IDs (even after a bad first row), and
  blank values rejected; blank `STOP` means ongoing.
- Drugs parsed to generic ingredients: strength, form, brand, salt, dosage
  slashes (`100 UNT/ML`), and pack ratios (`0.15/30`) stripped; combo drugs
  (`MG / Drug`) split.
- Units: HbA1c in `%` (`mmol/mol` converted case-insensitively, range `3–20`).
  Exact 1:1 alias `[iU]/L -> U/L` converted for liver enzymes (`6768-6`,
  `1920-8`, `1742-6`). Others use most common unit (case-normalised);
  incompatible/ambiguous units rejected (e.g. eGFR `33914-3` `mL/min` vs
  `mL/min/{1.73_m2}`, globulin `10834-0` where Coherent's `g/L` values
  `2.0–3.5` are mislabelled `g/dL`).

## Real-data check (`coherent-clinical-data-csv`, ~47s, answer = `66`)

- Parity: shifted (`66`) = unshifted (`66`) = independent `reference_check.py`
  (`66`).
- `patients`: 3,539 / 3,539.
- `conditions`: 35,874 / 35,874.
- `medications`: 371,069 / 371,210 (`70` bad `STOP` cleared, `141` `START`
  1 day after death rejected).
- `observations`: 1,455,674 / 1,480,409 (`1,249` dupes, `30` conversions,
  `14,649` rejected units, `4,547` HbA1c `2.3–2.9%` out of range, `2,081`
  post-death rows, `2,209` rare free-text removed).

## Privacy & bonuses

Allow-list schema, keyed HMAC IDs, no names, addresses, IDs, ZIP, birthplace,
coordinates, encounters, DOB, or DOD stored. Free text shared by `< 10`
patients removed. Tables rebuilt sorted without `observation.line` and
`VACUUM`ed (`secure_delete=ON`). Counts `< 10` or leaving out `1–9` patients
refused.

- **Date shifting:** 1–365 days back per patient across all files; 18th birthday
  (`adult_from`) computed before shifting so leap years never flip `18+`.
- **Our features:**
  1. **Leak gate** scans clinical output tables against raw identifiers before
     writing (audit tables `issue`/`meta` excluded to avoid false alarms on
     names like `"Blank"`).
  2. **`GET /catalog` & `GET /report`** let researchers discover safe codes
     (`133` diagnoses, `111` drugs, `142` labs) and rule counts.

## Multiple queries revealing one person (not coded)

`A` and `B = A without one trait` can both exceed 10 while `A - B = 1`. The
small-count rule and 2-decimal lab limit cannot block this (nor `>= 5.7` minus
`> 5.7`). Mitigation: authenticate & log queries; restrict filters/thresholds;
audit each query's patient set against prior ones and refuse differences of
`1–9`; rate-limit; add differential-privacy noise with per-user budgets for
wider release (prevents collusion).

## Limits / left out

No auth, rate limiting, or query audit (local use; DB is pseudonymous, not
anonymous). Only `adult_from` (18+) is stored—other age cutoffs require
re-ingesting. Rule-based drug parser (unlisted brands missed); exact-match dedup
only; in-memory build.

## AI log

- Used AI to draft the tests.
- Caught & fixed:
  1. Deleted rows left in SQLite free pages -> `secure_delete` + `VACUUM`.
  2. `observation.line` linked back to raw rows -> dropped + sorted rebuild.
  3. `ingredients()` mangled `UNT/ML`, `ACTUAT`, and `0.15/30` -> fixed regexes
     (148/148 clean).
  4. `find_leaks()` scanned `issue.reason` (false alarms on `"Blank"`) and
     missed `ZIP`/`BIRTHPLACE`/`LAT`/`LON`.
  5. `parse_date()` missed invalid times (`25:99`), `DEATHDATE`/future `STOP`
     unchecked, Windows URI broke on spaces.
  6. **10× globulin bug** (`10834-0` `g/L` held `2.0–3.5`) caught in audit ->
     conversion removed.
- My changes & rejections: rejected Streamlit/React/Docker/Postgres in favour of stdlib SQLite + one `static/index.html` so the code stays easy to edit live; rejected deploying the real Coherent DB publicly (Vercel uses synthetic fixtures only); rejected the `10834-0` globulin `×10` conversion after the raw-data audit; loosened lab threshold step from `0.1` to `0.01` for cutoffs like `5.65`; simplified `build.py` and trimmed this doc to one page.
