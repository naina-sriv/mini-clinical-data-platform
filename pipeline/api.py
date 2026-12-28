from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from . import queries

_UI_HTML = Path(__file__).resolve().parent.parent / "static" / "index.html"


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


def create_app(db_path, demo_mode=False):
    app = FastAPI(title="Trialpath — Mini Clinical Data Platform")

    def answer(query):
        with queries.connect(db_path) as db:
            try:
                return {"patients": query(db)}
            except queries.Refused as refusal:
                raise HTTPException(403, str(refusal))

    @app.get("/", include_in_schema=False)
    def ui():
        return FileResponse(_UI_HTML)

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

    return app
