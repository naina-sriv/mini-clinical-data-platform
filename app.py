#!/usr/bin/env python3
"""Basic Streamlit UI for SafeCohort (Mini Clinical Data Platform)."""
import os
from pathlib import Path

import streamlit as st
from pydantic import ValidationError

from api.index import _build_fixture_db
from pipeline import cohort_lab, queries
from pipeline.api import CountRequest, _sanitise_validation_errors

st.set_page_config(page_title="SafeCohort: Mini Clinical Data Platform", layout="wide")


def resolve_db():
    env_path = os.environ.get("SAFECOHORT_DB")
    if env_path:
        path = Path(env_path)
        if not path.is_file():
            st.error(f"Database not found: {path}")
            st.stop()
        return path, False
    local_default = Path("out") / "clinical.db"
    if local_default.is_file():
        return local_default, False
    return _build_fixture_db(), True


def run_safe_count(db_path, payload):
    try:
        parsed = CountRequest.model_validate(payload)
    except ValidationError as exc:
        return 422, {"detail": _sanitise_validation_errors(exc.errors())}
    lab = (parsed.lab.code, parsed.lab.op, parsed.lab.value) if parsed.lab else None
    with queries.connect(db_path) as db:
        try:
            return 200, {"patients": queries.count_patients(db, parsed.diagnosis, parsed.drug, lab)}
        except queries.Refused as refusal:
            return 403, {"detail": str(refusal)}


def mask_preview(payload):
    hidden_keys = {"patient_id", "ssn", "drivers", "passport", "first", "last", "maiden", "address"}
    return {
        k: ("[masked identifier]" if k.lower() in hidden_keys else v)
        for k, v in payload.items()
    }


def render_query_response(status, body, payload):
    if status == 200:
        st.success(f"HTTP 200 Allowed: {body['patients']:,} matching patients")
    elif status == 403:
        st.warning(f"HTTP 403 Refused: {body['detail']}")
    else:
        msg = body["detail"][0]["msg"] if isinstance(body.get("detail"), list) else body.get("detail")
        st.error(f"HTTP {status} Invalid (sanitised): {msg}")
    with st.expander("Request and response JSON"):
        st.caption("Request (identity values masked)")
        st.json(mask_preview(payload))
        st.caption("Response")
        st.json(body)


def main():
    db_path, demo_mode = resolve_db()

    st.title("SafeCohort")
    st.caption("Mini Clinical Data Platform: aggregate-only clinical queries with privacy guards.")

    if demo_mode:
        st.warning(
            "Synthetic demo mode: displaying a generated 32-patient fixture dataset. "
            "Run `python run.py --data <folder>` to build a local database."
        )
    else:
        st.success(f"Local dataset mode: reading `{db_path}` (read-only).")

    with queries.connect(db_path) as db:
        try:
            rq_count = queries.research_question(db)
            rq_refused = None
        except queries.Refused as refusal:
            rq_count = None
            rq_refused = str(refusal)
        report = queries.get_report(db)
        breakdown = queries.research_breakdown(db)
        catalog_data = queries.catalog(db)

    tab_overview, tab_lab, tab_query, tab_catalog, tab_audit = st.tabs(
        ["Overview", "Cohort Lab", "Query", "Catalog", "Audit & Rules"]
    )

    with tab_overview:
        col_left, col_right = st.columns([2, 1])
        with col_left:
            st.subheader("Research Question")
            st.write(
                "How many patients aged 18 or older when they started metformin, with "
                "type 2 diabetes, had at least one HbA1c above 5.7% on a later calendar day?"
            )
            if rq_count is not None:
                st.metric("Matching patients", f"{rq_count:,}")
            else:
                st.warning(rq_refused)
            st.caption(
                "Rules: SNOMED 44054006 (any date) | Age >= 18 on earliest metformin START | "
                "LOINC 4548-4 > 5.7% | Strictly later written calendar day"
            )
        with col_right:
            st.subheader("Run Provenance")
            lg = report.get("leak_gate") or {}
            leak_text = f"Passed ({lg.get('hits', 0)} hits)" if lg.get("passed") else "Unverified"
            st.table(
                [
                    {"Field": "Mode", "Value": "Synthetic demo" if demo_mode else "Local database"},
                    {"Field": "Date shifting", "Value": "Enabled (-1 to -365 days)" if report.get("dates_shifted") else "Disabled"},
                    {"Field": "Reference date", "Value": str(report.get("as_of") or "Unverified")},
                    {"Field": "Privacy threshold", "Value": f"at least {report.get('min_count', 10)} patients"},
                    {"Field": "Leak gate", "Value": leak_text},
                    {"Field": "Identifier scheme", "Value": "HMAC-SHA256"},
                ]
            )

        st.subheader("Research Cohort Funnel")
        funnel_rows = []
        chart_rows = {}
        k = breakdown.get("min_count", 10)
        for s in breakdown.get("stages", []):
            if s["suppressed"]:
                funnel_rows.append(
                    {
                        "Step": s["step"],
                        "Stage": s["label"],
                        "Rule": s["rule"],
                        "Patients": f"Hidden (< {k})",
                        "% of Total": "Hidden",
                        "Excluded": "Hidden",
                    }
                )
            else:
                funnel_rows.append(
                    {
                        "Step": s["step"],
                        "Stage": s["label"],
                        "Rule": s["rule"],
                        "Patients": f"{s['patients']:,}",
                        "% of Total": f"{s['pct_of_total']:.1f}%" if s["pct_of_total"] is not None else "Hidden",
                        "Excluded": str(s["excluded"]) if s["excluded"] is not None else "Hidden",
                    }
                )
                chart_rows[f"{s['step']}. {s['label']}"] = s["patients"]
        st.dataframe(funnel_rows, width="stretch", hide_index=True)
        if chart_rows:
            max_val = max(chart_rows.values()) or 1
            for label, value in chart_rows.items():
                st.progress(value / max_val, text=f"{label}: {value:,}")
        with st.expander("Why are some counts hidden?"):
            st.write(
                "A refusal protects either a group smaller than the minimum threshold or a "
                "complement of 1 to 9 patients. Two individually safe funnel stages can also "
                "expose a small group by subtraction (for example, 25 minus 20 reveals 5 "
                "excluded patients). Secondary suppression hides intermediate stages so no two "
                "visible stages differ by 1 to 9."
            )

        st.subheader("Dataset Accounting")
        file_rows = []
        for fname, stats in (report.get("files") or {}).items():
            file_rows.append(
                {
                    "File": fname,
                    "Rows Read": "Hidden" if stats.get("rows_read") is None else f"{stats['rows_read']:,}",
                    "Rows Loaded": "Hidden" if stats.get("rows_loaded") is None else f"{stats['rows_loaded']:,}",
                    "Dropped / Removed": (
                        f"Hidden (< {k})"
                        if stats.get("dropped_suppressed") or stats.get("rows_dropped") is None
                        else f"{stats['rows_dropped']:,}"
                    ),
                }
            )
        st.dataframe(file_rows, width="stretch", hide_index=True)

    with tab_lab:
        st.subheader("Cohort Lab")
        st.info(
            "Synthetic experiment: runs independently of the displayed dataset using fresh "
            "32-patient synthetic cohorts through the real Builder and guarded research query."
        )
        scenario_labels = {
            "threshold": "Exactly 5.7%",
            "calendar_day": "Same day or next day?",
            "first_start": "Adult restart",
        }
        chosen = st.radio(
            "Choose a scenario",
            options=list(scenario_labels.keys()),
            format_func=lambda key: scenario_labels[key],
            horizontal=True,
        )
        meta = cohort_lab.SCENARIOS[chosen]
        v0, v1 = meta["variants"]
        ca, cb = st.columns(2)
        with ca:
            st.markdown(f"**Variant A:** `{v0['label']}`")
            st.caption(v0["detail"])
        with cb:
            st.markdown(f"**Variant B:** `{v1['label']}`")
            st.caption(v1["detail"])

        if st.button("Run comparison", type="primary"):
            with st.spinner("Running real pipeline on both synthetic cohorts..."):
                result = cohort_lab.run_experiment(chosen)
            st.session_state["cohort_lab_result"] = result

        res = st.session_state.get("cohort_lab_result")
        if res and res.get("scenario") == chosen:
            if res["suppressed"] or any(v["patients"] is None for v in res["variants"]):
                st.warning(res["date_shift_label"])
            else:
                ra, rb = res["variants"]
                m1, m2, m3 = st.columns(3)
                m1.metric(f"Variant A ({ra['value']})", f"{ra['patients']:,}")
                m2.metric(f"Variant B ({rb['value']})", f"{rb['patients']:,}")
                m3.metric("Difference", f"{res['delta']:+,}" if res["delta"] is not None else "Hidden")
                if res["date_shift_verified"]:
                    st.success(f"{res['date_shift_label']} ({'Cached result' if res['cached'] else 'Fresh pipeline run'})")
                else:
                    st.warning(res["date_shift_label"])
            st.write(res["explanation"])

    with tab_query:
        st.subheader("Query Workbench")
        st.caption("General count queries do not apply the research question's age and timing rules.")

        st.markdown(
            "**Three-query privacy demonstration**"
            + (" (synthetic fixture)" if demo_mode else " (example queries)")
        )
        b1, b2, b3 = st.columns(3)
        if b1.button("1. Diagnosis 38341003 alone", width="stretch"):
            payload = {"diagnosis": "38341003"}
            st.session_state["last_query"] = (payload, *run_safe_count(db_path, payload))
        if b2.button("2. Metformin alone", width="stretch"):
            payload = {"drug": "metformin"}
            st.session_state["last_query"] = (payload, *run_safe_count(db_path, payload))
        if b3.button("3. Intersection (38341003 + metformin)", width="stretch"):
            payload = {"diagnosis": "38341003", "drug": "metformin"}
            st.session_state["last_query"] = (payload, *run_safe_count(db_path, payload))

        p1, p2, p3, p4 = st.columns(4)
        if p1.button("Rare diagnosis 99999999", width="stretch"):
            payload = {"diagnosis": "99999999"}
            st.session_state["last_query"] = (payload, *run_safe_count(db_path, payload))
        if p2.button("Request patient_id (masked)", width="stretch"):
            payload = {"patient_id": "masked-probe-id"}
            st.session_state["last_query"] = (payload, *run_safe_count(db_path, payload))
        if p3.button("Precision probe 6.4999", width="stretch"):
            payload = {"lab": {"code": "4548-4", "op": ">", "value": 6.4999}}
            st.session_state["last_query"] = (payload, *run_safe_count(db_path, payload))
        if p4.button("SQL injection attempt", width="stretch"):
            payload = {"diagnosis": "1 OR 1=1"}
            st.session_state["last_query"] = (payload, *run_safe_count(db_path, payload))

        with st.form("count_form"):
            c1, c2 = st.columns(2)
            diag = c1.text_input("Diagnosis code (SNOMED CT)", placeholder="e.g. 44054006")
            drug = c2.text_input("Drug ingredient (generic)", placeholder="e.g. metformin")
            l1, l2, l3 = st.columns([2, 1, 1])
            lab_code = l1.text_input("Lab code (LOINC)", placeholder="e.g. 4548-4")
            lab_op = l2.selectbox("Operator", [">", ">=", "<", "<="])
            lab_val = l3.text_input("Value", placeholder="e.g. 5.7")
            submitted = st.form_submit_button("Run query")
        if submitted:
            payload = {}
            if diag.strip():
                payload["diagnosis"] = diag.strip()
            if drug.strip():
                payload["drug"] = drug.strip()
            if lab_code.strip() or lab_val.strip():
                try:
                    num = float(lab_val.strip())
                except ValueError:
                    num = lab_val.strip()
                payload["lab"] = {"code": lab_code.strip(), "op": lab_op, "value": num}
            st.session_state["last_query"] = (payload, *run_safe_count(db_path, payload))

        if "last_query" in st.session_state:
            payload, status, body = st.session_state["last_query"]
            render_query_response(status, body, payload)

    with tab_catalog:
        st.subheader("Safe Catalog")
        st.caption("Groups under 10 patients or leaving out 1 to 9 patients are hidden.")
        c_kind = st.radio("Category", ["diagnoses", "drugs", "labs"], horizontal=True, format_func=str.title)
        search = st.text_input("Search codes, drugs, or units", "").strip().lower()
        items = catalog_data.get(c_kind, [])
        filtered = [
            it
            for it in items
            if search in (it.get("code") or it.get("name") or "").lower()
            or search in (it.get("unit") or "").lower()
        ]
        st.caption(f"Showing {len(filtered)} of {len(items)} safe entries")
        if filtered:
            st.dataframe(filtered, width="stretch", hide_index=True)
        else:
            st.info("No safe catalog entries match your search.")

    with tab_audit:
        st.subheader("Audit & Rules")
        k = report.get("min_count", 10)
        if report.get("suppressed") or report.get("rules_suppressed"):
            st.warning(
                f"Counts below {k} (and paired totals that would allow subtraction) are hidden here. "
                "Exact local audit totals remain in report.json and rejects.csv."
            )
        rule_rows = [
            {
                "File": r["file"],
                "Action": r["action"],
                "Reason": r["reason"],
                "Rows": f"Hidden (< {k})" if r.get("suppressed") or r.get("rows") is None else f"{r['rows']:,}",
            }
            for r in (report.get("rules") or [])
        ]
        if rule_rows:
            st.dataframe(rule_rows, width="stretch", hide_index=True)
        else:
            st.info("No published rule events for this dataset.")

        st.markdown(
            "**Cross-query differencing note:** Single-query suppression cannot block two large "
            "queries whose difference isolates one person (A - B = 1). Production deployments "
            "require authentication, query auditing, rate limits, and differential privacy."
        )


if __name__ == "__main__":
    main()
