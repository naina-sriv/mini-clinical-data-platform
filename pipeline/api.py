from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from . import cohort_lab, queries

_ALLOWED_LOC_KEYS = {
    "body",
    "query",
    "path",
    "header",
    "diagnosis",
    "drug",
    "lab",
    "code",
    "op",
    "value",
    "scenario",
}
_SAFE_ERROR_MESSAGES = {
    "extra_forbidden": "Extra inputs are not permitted.",
    "string_pattern_mismatch": "Input format is invalid.",
    "literal_error": "Operator must be one of >, >=, <, or <=.",
    "multiple_of": "Numeric threshold supports at most two decimal places.",
    "finite_number": "Numeric value must be finite.",
    "float_parsing": "Expected a valid numeric value.",
    "float_type": "Expected a numeric value.",
    "string_type": "Expected a text value.",
    "string_too_long": "Text value exceeds the maximum allowed length.",
    "missing": "Required field is missing.",
    "json_invalid": "Malformed JSON request body.",
    "model_type": "Expected a JSON object.",
    "dict_type": "Expected a JSON object.",
}


def _sanitise_validation_errors(errors):
    cleaned = []
    for err in errors:
        raw_loc = err.get("loc", ())
        safe_loc = [
            part if (isinstance(part, int) or part in _ALLOWED_LOC_KEYS) else "(unexpected field)"
            for part in raw_loc
        ]
        err_type = str(err.get("type", "validation_error"))
        msg = _SAFE_ERROR_MESSAGES.get(err_type, "Invalid request input.")
        if err_type == "string_pattern_mismatch" and safe_loc:
            if safe_loc[-1] == "diagnosis":
                msg = "Diagnosis must be a 6 to 18 digit SNOMED code."
            elif safe_loc[-1] == "code":
                msg = "Lab code must match LOINC format (digits-digit)."
        elif err_type == "literal_error" and safe_loc and safe_loc[-1] == "scenario":
            msg = "Scenario must be one of threshold, calendar_day, or first_start."
        cleaned.append({"loc": safe_loc, "msg": msg, "type": err_type})
    return cleaned


class LabFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^\d{1,6}-\d$")
    op: Literal[">", ">=", "<", "<="]
    value: float = Field(multiple_of=0.01, allow_inf_nan=False)


class CountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diagnosis: Optional[str] = Field(default=None, pattern=r"^\d{6,18}$")
    drug: Optional[str] = Field(default=None, max_length=80)
    lab: Optional[LabFilter] = None


class CohortLabRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario: Literal["threshold", "calendar_day", "first_start"]


def create_app(db_path, demo_mode=False):
    app = FastAPI(title="SafeCohort: Mini Clinical Data Platform")

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"detail": _sanitise_validation_errors(exc.errors())},
        )

    @app.exception_handler(Exception)
    async def internal_error_handler(_request: Request, _exc: Exception):
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error."},
        )

    def answer(query):
        with queries.connect(db_path) as db:
            try:
                return {"patients": query(db)}
            except queries.Refused as refusal:
                raise HTTPException(403, str(refusal))

    @app.get("/", include_in_schema=False)
    def root():
        return {
            "name": "SafeCohort: Mini Clinical Data Platform",
            "mode": "synthetic-demo" if demo_mode else "local",
            "docs": "/docs",
            "ui": "Run `streamlit run app.py` for the dashboard.",
        }

    @app.get("/health")
    def health():
        return {"status": "ok", "mode": "synthetic-demo" if demo_mode else "local"}

    @app.get("/report")
    def report():
        with queries.connect(db_path) as db:
            return queries.get_report(db)

    @app.get("/catalog")
    def catalog():
        with queries.connect(db_path) as db:
            return queries.catalog(db)

    @app.post("/count")
    def count(request: CountRequest):
        lab = (request.lab.code, request.lab.op, request.lab.value) if request.lab else None
        return answer(lambda db: queries.count_patients(db, request.diagnosis, request.drug, lab))

    @app.get("/research-question")
    def research():
        return answer(queries.research_question)

    @app.get("/research-breakdown")
    def research_breakdown():
        with queries.connect(db_path) as db:
            return queries.research_breakdown(db)

    @app.post("/cohort-lab")
    def run_cohort_lab(request: CohortLabRequest):
        return cohort_lab.run_experiment(request.scenario)

    return app
