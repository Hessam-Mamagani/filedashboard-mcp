from __future__ import annotations

import os
from typing import Any

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from .engine import WorkspaceEngine
from .samples import SCENARIOS, generate_scenario_files
from .server import load_dashboard_html

app = FastAPI(
    title="FileDashboard MCP — Privacy-First Data & Document Cockpit",
    version="1.0.1",
)

_web_engine = WorkspaceEngine(pii_enabled=True)
_is_sample_mode = True
_cleared_explicitly = False


def _ensure_loaded() -> WorkspaceEngine:
    global _is_sample_mode
    if not _web_engine.tables and not _web_engine.documents and not _cleared_explicitly:
        title, files = generate_scenario_files("procurement_audit")
        _web_engine.ingest_file_bytes(files, reset_workspace=True, title=title)
        _is_sample_mode = True
    return _web_engine


def _snap_payload(eng: WorkspaceEngine) -> dict[str, Any]:
    data = eng.snapshot().model_dump()
    data["isSample"] = _is_sample_mode and bool(eng.tables or eng.documents)
    return data


class SqlRequest(BaseModel):
    sql: str
    max_rows: int = 150


class ReconcileRequest(BaseModel):
    left_table: str
    right_table: str
    left_key_col: str | None = None
    right_key_col: str | None = None
    left_value_col: str | None = None
    right_value_col: str | None = None
    variance_flag_pct: float = 8.0


class AnomalyRequest(BaseModel):
    table_name: str
    value_column: str | None = None
    label_column: str | None = None
    contamination: float = 0.05


class DocDiffRequest(BaseModel):
    left_doc: str
    right_doc: str


@app.get("/", response_class=HTMLResponse)
def serve_dashboard() -> HTMLResponse:
    return HTMLResponse(content=load_dashboard_html())


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "service": "filedashboard-mcp", "version": "1.0.1"}


@app.get("/api/scenarios")
def list_scenarios() -> dict[str, Any]:
    return {"scenarios": SCENARIOS}


@app.get("/api/snapshot")
def get_snapshot() -> dict[str, Any]:
    eng = _ensure_loaded()
    return _snap_payload(eng)


@app.post("/api/clear")
def clear_workspace() -> dict[str, Any]:
    global _is_sample_mode, _cleared_explicitly
    _web_engine.reset(title="FileDashboard")
    _is_sample_mode = False
    _cleared_explicitly = True
    return _snap_payload(_web_engine)


@app.post("/api/scenario/{scenario}")
def load_scenario(scenario: str) -> dict[str, Any]:
    global _is_sample_mode, _cleared_explicitly
    if scenario not in SCENARIOS:
        raise HTTPException(status_code=400, detail=f"Unknown scenario '{scenario}'.")
    title, files = generate_scenario_files(scenario)
    _web_engine.ingest_file_bytes(files, reset_workspace=True, title=title)
    _is_sample_mode = True
    _cleared_explicitly = False
    return _snap_payload(_web_engine)


@app.post("/api/upload")
async def upload_files(
    files: list[UploadFile] = File(...),  # noqa: B008
    reset: bool = Form(True),
) -> dict[str, Any]:
    global _is_sample_mode, _cleared_explicitly
    if not files:
        raise HTTPException(status_code=400, detail="Please upload at least one file.")
    payload: list[tuple[str, bytes]] = []
    for f in files:
        content = await f.read()
        payload.append((f.filename or "uploaded_file", content))
    _web_engine.ingest_file_bytes(payload, reset_workspace=reset, title="My Local Files")
    _is_sample_mode = False
    _cleared_explicitly = False
    return _snap_payload(_web_engine)


@app.post("/api/reconcile")
def api_reconcile(req: ReconcileRequest) -> dict[str, Any]:
    eng = _ensure_loaded()
    try:
        eng.reconcile_tables(
            left_table=req.left_table,
            right_table=req.right_table,
            left_key_col=req.left_key_col,
            right_key_col=req.right_key_col,
            left_value_col=req.left_value_col,
            right_value_col=req.right_value_col,
            variance_flag_pct=req.variance_flag_pct,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _snap_payload(eng)


@app.post("/api/anomalies")
def api_anomalies(req: AnomalyRequest) -> dict[str, Any]:
    eng = _ensure_loaded()
    try:
        eng.detect_anomalies(
            table_name=req.table_name,
            value_column=req.value_column,
            label_column=req.label_column,
            contamination=req.contamination,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _snap_payload(eng)


@app.post("/api/sql")
def api_sql(req: SqlRequest) -> dict[str, Any]:
    eng = _ensure_loaded()
    try:
        res = eng.query_sql(req.sql, max_rows=req.max_rows)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    snap = _snap_payload(eng)
    snap["sqlResult"] = res.model_dump()
    return snap


@app.post("/api/doc-diff")
def api_doc_diff(req: DocDiffRequest) -> dict[str, Any]:
    eng = _ensure_loaded()
    try:
        eng.compare_documents(req.left_doc, req.right_doc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _snap_payload(eng)


@app.get("/api/export/reconciliation.csv", response_class=PlainTextResponse)
def export_reconciliation_csv() -> PlainTextResponse:
    eng = _ensure_loaded()
    try:
        csv_text = eng.export_reconciliation_csv()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="filedashboard_reconciliation.csv"'},
    )


def main() -> None:
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "7860"))
    uvicorn.run("filedashboard_mcp.web:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
