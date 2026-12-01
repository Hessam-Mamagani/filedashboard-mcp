from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, Field

from . import __version__

if TYPE_CHECKING:
    from .engine import WorkspaceEngine
    from .models import DashboardSnapshot

APP_URI = "ui://filedashboard/dashboard.html"

INLINE_META: dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
}

PANE_META: dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "FileDashboard"},
            {"type": "global", "title": "FileDashboard"},
        ]
    },
}

APP_ONLY_META: dict[str, Any] = {
    "ui": {"visibility": ["app"]},
}

mcp = MCPServer(
    name="filedashboard-mcp",
    title="FileDashboard MCP",
    version=__version__,
    instructions=(
        "Privacy-first local analytics MCP App. Ingests Excel, CSV, JSON, Parquet, PDF tables/text, "
        "and Word documents locally with automatic GDPR/KVKK PII masking, mounts them into an "
        "in-memory read-only DuckDB workspace, performs RapidFuzz cross-file reconciliation, "
        "runs IsolationForest ML anomaly detection, computes trend forecasts, and compares documents."
    ),
)

_engine: WorkspaceEngine | None = None


def _raw_engine() -> WorkspaceEngine:
    global _engine
    if _engine is None:
        from .engine import WorkspaceEngine

        _engine = WorkspaceEngine(pii_enabled=True)
    return _engine


def get_engine() -> WorkspaceEngine:
    """Return the shared session WorkspaceEngine, preloading default demo data if empty."""
    eng = _raw_engine()
    if not eng.tables and not eng.documents:
        from .samples import generate_scenario_files

        title, files = generate_scenario_files("procurement_audit")
        eng.ingest_file_bytes(files, reset_workspace=True, title=title)
    return eng


def load_dashboard_html() -> str:
    ui_path = Path(__file__).resolve().parent / "ui" / "dashboard.html"
    if ui_path.exists():
        return ui_path.read_text(encoding="utf-8")
    return "<!doctype html><html><body><h1>FileDashboard UI missing</h1></body></html>"


def _summarize_snapshot_for_model(snap: DashboardSnapshot) -> str:
    lines = [
        f"FileDashboard Snapshot ({snap.mode.upper()}) — {snap.workspace_title}",
        f"Loaded: {len(snap.tables)} table(s), {len(snap.documents)} document(s) | "
        f"GDPR/KVKK PII Shield: {snap.pii_summary.total_masked} sensitive values masked locally "
        f"({snap.pii_summary.unique_entities} unique entities).",
    ]
    for tbl in snap.tables:
        lines.append(
            f"- Table `{tbl.table_name}` ({tbl.source_type} from {tbl.source_file}): "
            f"{tbl.row_count} rows x {tbl.column_count} cols"
        )
    if snap.reconciliation:
        rec = snap.reconciliation
        impact_str = (
            f" | Est. Impact: {rec.total_estimated_impact:+,.2f}"
            if rec.total_estimated_impact is not None
            else ""
        )
        lines.append(
            f"- Reconciliation (`{rec.left_table}` vs `{rec.right_table}`): "
            f"{rec.matched_count} matched, {rec.flagged_count} flagged variances, "
            f"{rec.only_left_count} dropped, {rec.only_right_count} new{impact_str}."
        )
    if snap.anomalies:
        an = snap.anomalies
        lines.append(
            f"- ML Anomalies (`{an.table_name}.{an.value_column}`): "
            f"{an.anomaly_count} IsolationForest outlier(s) out of {an.total_rows} rows "
            f"(mean={an.mean:,.2f}, std={an.std:,.2f})."
        )
    if snap.trend:
        tr = snap.trend
        lines.append(
            f"- Trend Forecast (`{tr.table_name}.{tr.value_column}`): "
            f"{tr.slope_pct_per_period:+.2f}% per {tr.granularity} period, "
            f"{tr.forecast_horizon}-period forecast computed."
        )
    if snap.document_diff:
        dd = snap.document_diff
        lines.append(
            f"- Document Diff (`{dd.left_doc}` vs `{dd.right_doc}`): "
            f"{dd.similarity_pct}% similarity | {dd.modified_count} modified, "
            f"{dd.added_count} added, {dd.removed_count} removed | "
            f"{len(dd.numeric_changes)} numeric/SLA shifts detected."
        )
    if snap.warnings:
        lines.append("Warnings: " + " | ".join(snap.warnings[:3]))
    return "\n".join(lines)


def _tool_result_with_snapshot(
    summary_text: str,
    snap: DashboardSnapshot,
    extra: dict[str, Any] | None = None,
) -> CallToolResult:
    payload: dict[str, Any] = snap.model_dump()
    if extra:
        payload.update(extra)
    return CallToolResult(
        content=[TextContent(type="text", text=summary_text)],
        structured_content=payload,
    )


@mcp.resource(
    APP_URI,
    name="FileDashboard Interactive Cockpit",
    title="FileDashboard Visual Cockpit",
    description="Interactive privacy-first comparison, ML anomaly, trend forecast, and SQL dashboard UI.",
    mime_type="text/html;profile=mcp-app",
    meta={"ui": {"prefersBorder": False}},
)
def dashboard_app_html() -> str:
    return load_dashboard_html()


@mcp.tool(
    name="open_file_dashboard",
    title="FileDashboard",
    description=(
        "Launch the interactive SEP-1865 FileDashboard visual cockpit UI for a human user needing an "
        "all-in-one visual exploration workspace or a built-in demo scenario ('procurement_audit', "
        "'contract_diff', 'expenses_forecast'). Use ONLY when the user explicitly asks to open the "
        "visual dashboard or view a demo; do NOT call this for automated file loading or targeted "
        "single-purpose analyses — use ingest_workspace_files to mount user files, then "
        "reconcile_cross_files, detect_data_anomalies, query_workspace_sql, or compare_documents. "
        "Strictly read-only on disk (applies local GDPR/KVKK PII masking). Returns a text summary "
        "plus structured DashboardSnapshot (mode, workspace_title, pii_summary, tables, documents, "
        "reconciliation, anomalies, trend, document_diff, warnings, isSample)."
    ),
    annotations=ToolAnnotations(
        title="FileDashboard Visual Cockpit",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
    meta=PANE_META,
)
def open_file_dashboard(
    scenario: Annotated[
        str | None,
        Field(
            description=(
                "Optional built-in demo dataset to preload: 'procurement_audit', "
                "'contract_diff', or 'expenses_forecast'. Ignored when file_paths is provided."
            )
        ),
    ] = None,
    file_paths: Annotated[
        list[str] | None,
        Field(
            description=(
                "Optional list of local file paths (CSV, TSV, Excel, JSON, Parquet, PDF, Word, "
                "TXT/MD) to ingest read-only when opening the visual cockpit."
            )
        ),
    ] = None,
) -> CallToolResult:
    eng = _raw_engine()
    if file_paths:
        eng.ingest_paths(file_paths, reset_workspace=True, title="Local Workspace Audit")
    elif scenario:
        from .samples import SCENARIOS, generate_scenario_files

        if scenario not in SCENARIOS:
            raise ValueError(f"Unknown scenario '{scenario}'. Valid: {', '.join(SCENARIOS)}")
        title, files = generate_scenario_files(scenario)
        eng.ingest_file_bytes(files, reset_workspace=True, title=title)
    else:
        eng = get_engine()

    snap = eng.snapshot()
    return _tool_result_with_snapshot(
        _summarize_snapshot_for_model(snap),
        snap,
        extra={"isSample": not bool(file_paths)},
    )


@mcp.tool(
    name="ingest_workspace_files",
    title="Ingest Local Files with PII Shield",
    description=(
        "Run first in a programmatic workflow (before reconcile_cross_files, detect_data_anomalies, "
        "query_workspace_sql, or compare_documents) and prefer over open_file_dashboard whenever "
        "loading local files without explicitly launching the visual cockpit UI. Reads local CSV, "
        "TSV, Excel (.xlsx), JSON, Parquet, PDF, Word (.docx), or TXT/MD files strictly read-only "
        "into the in-memory DuckDB workspace with automatic local GDPR/KVKK PII masking, then "
        "computes initial reconciliation, IsolationForest anomalies, trend forecast, and document "
        "diff. Returns ingestion timing plus structured DashboardSnapshot (tables, documents, "
        "pii_summary, reconciliation, anomalies, trend, document_diff, warnings)."
    ),
    annotations=ToolAnnotations(
        title="Ingest Local Files with PII Shield",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
    meta=INLINE_META,
)
def ingest_workspace_files(
    file_paths: Annotated[
        list[str],
        Field(
            description=(
                "One or more local file paths (CSV, TSV, .xlsx, JSON, Parquet, PDF, .docx, "
                "TXT/MD) to ingest into the in-memory DuckDB workspace."
            )
        ),
    ],
    reset_workspace: Annotated[
        bool,
        Field(
            description=(
                "When True (default), clears previously mounted tables and documents before "
                "loading; set False to append files into the active workspace."
            )
        ),
    ] = True,
) -> CallToolResult:
    eng = _raw_engine()
    res = eng.ingest_paths(file_paths, reset_workspace=reset_workspace, title="Custom Workspace Audit")
    snap = eng.snapshot()
    summary = (
        f"Ingested {len(res.tables)} table(s) and {len(res.documents)} document(s) in {res.elapsed_ms}ms.\n"
        + _summarize_snapshot_for_model(snap)
    )
    return _tool_result_with_snapshot(summary, snap, extra={"isSample": False})


@mcp.tool(
    name="reconcile_cross_files",
    title="Fuzzy Reconcile Two Tables",
    description=(
        "Prefer this focused tool over open_file_dashboard whenever you only need to match rows "
        "and quantify numeric variances across two already-mounted tables (call "
        "ingest_workspace_files first if user files are not loaded; do not use for prose/contract "
        "comparison — use compare_documents instead). Uses RapidFuzz entity normalization across "
        "left_table and right_table (including PDF tables vs. Excel sheets), auto-detecting key "
        "and value columns if omitted and flagging percentage variances >= variance_flag_pct. "
        "Strictly read-only; returns variance summary plus structured DashboardSnapshot with "
        "reconciliation (matched_count, flagged_count, only_left_count, only_right_count, "
        "total_estimated_impact, rows)."
    ),
    annotations=ToolAnnotations(
        title="Fuzzy Reconcile Two Tables",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
    meta=INLINE_META,
)
def reconcile_cross_files(
    left_table: Annotated[
        str,
        Field(description="Exact name of the baseline mounted table in DuckDB."),
    ],
    right_table: Annotated[
        str,
        Field(description="Exact name of the comparison mounted table in DuckDB."),
    ],
    left_key_col: Annotated[
        str | None,
        Field(description="Optional join/entity key column in left_table (auto-detected if omitted)."),
    ] = None,
    right_key_col: Annotated[
        str | None,
        Field(description="Optional join/entity key column in right_table (auto-detected if omitted)."),
    ] = None,
    left_value_col: Annotated[
        str | None,
        Field(description="Optional numeric metric column in left_table (auto-detected if omitted)."),
    ] = None,
    right_value_col: Annotated[
        str | None,
        Field(description="Optional numeric metric column in right_table (auto-detected if omitted)."),
    ] = None,
    variance_flag_pct: Annotated[
        float,
        Field(description="Percentage difference threshold to flag a row variance (default: 8.0)."),
    ] = 8.0,
) -> CallToolResult:
    eng = get_engine()
    rec = eng.reconcile_tables(
        left_table=left_table,
        right_table=right_table,
        left_key_col=left_key_col,
        right_key_col=right_key_col,
        left_value_col=left_value_col,
        right_value_col=right_value_col,
        variance_flag_pct=variance_flag_pct,
    )
    snap = eng.snapshot()
    top_flagged = [
        f"- {r.left_key} <-> {r.right_key} ({r.match_score}% match): "
        f"{r.left_value} -> {r.right_value} ({r.diff_pct:+.1f}%)"
        for r in rec.rows
        if r.status == "variance_flagged"
    ][:8]
    summary = (
        f"Reconciled `{rec.left_table}` vs `{rec.right_table}`: {rec.matched_count} matched, "
        f"{rec.flagged_count} flagged (>= {variance_flag_pct}%), {rec.only_left_count} only in left, "
        f"{rec.only_right_count} only in right.\n"
        + ("\n".join(top_flagged) if top_flagged else "No high-variance items flagged.")
    )
    return _tool_result_with_snapshot(summary, snap)


@mcp.tool(
    name="detect_data_anomalies",
    title="Detect ML Anomalies (IsolationForest)",
    description=(
        "Prefer this focused tool over open_file_dashboard whenever you only need statistical or "
        "ML outlier detection on a single mounted table (call ingest_workspace_files first if "
        "user files are not loaded). Runs scikit-learn IsolationForest on table_name (auto-"
        "selecting the primary numeric value_column and label_column when omitted) using the "
        "contamination rate (default 0.05 = ~5% outliers). Strictly read-only; returns top flagged "
        "outliers with reasons plus structured DashboardSnapshot with anomalies (anomaly_count, "
        "total_rows, mean, std, points)."
    ),
    annotations=ToolAnnotations(
        title="Detect ML Anomalies (IsolationForest)",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
    meta=INLINE_META,
)
def detect_data_anomalies(
    table_name: Annotated[
        str,
        Field(description="Exact name of the mounted DuckDB table to scan for outliers."),
    ],
    value_column: Annotated[
        str | None,
        Field(description="Optional numeric column to analyze (auto-detected if omitted)."),
    ] = None,
    label_column: Annotated[
        str | None,
        Field(description="Optional row label/identifier column for readable outlier output."),
    ] = None,
    contamination: Annotated[
        float,
        Field(description="Expected proportion of anomalies in the dataset (default: 0.05)."),
    ] = 0.05,
) -> CallToolResult:
    eng = get_engine()
    an = eng.detect_anomalies(
        table_name=table_name,
        value_column=value_column,
        label_column=label_column,
        contamination=contamination,
    )
    snap = eng.snapshot()
    flagged = [p for p in an.points if p.is_anomaly][:8]
    lines = [
        f"IsolationForest Scan on `{an.table_name}.{an.value_column}`: "
        f"{an.anomaly_count} anomaly(ies) in {an.total_rows} rows (mean={an.mean:,.2f}, std={an.std:,.2f})."
    ]
    for p in flagged:
        lines.append(f"- Row #{p.row_index} ({p.label}): {p.value:,.2f} — {p.reason}")
    return _tool_result_with_snapshot("\n".join(lines), snap)


@mcp.tool(
    name="query_workspace_sql",
    title="Run Read-Only DuckDB SQL",
    description=(
        "Prefer this focused tool over open_file_dashboard whenever you need custom ad-hoc "
        "aggregations, joins, or filtering across mounted tables (call ingest_workspace_files "
        "first if user files are not loaded). Executes strictly read-only DuckDB SQL (allows "
        "SELECT, WITH, DESCRIBE, and SUMMARIZE only; blocks DDL, writes, multi-statements, and "
        "external file functions) capped at max_rows. Returns row/column summary plus structured "
        "DashboardSnapshot and sqlResult (sql, columns, rows, row_count, truncated, elapsed_ms)."
    ),
    annotations=ToolAnnotations(
        title="Run Read-Only DuckDB SQL",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
    meta=INLINE_META,
)
def query_workspace_sql(
    sql: Annotated[
        str,
        Field(
            description=(
                "Read-only DuckDB SQL statement (SELECT, WITH, DESCRIBE, or SUMMARIZE) "
                "referencing mounted workspace table names."
            )
        ),
    ],
    max_rows: Annotated[
        int,
        Field(description="Maximum number of result rows to return (default: 100)."),
    ] = 100,
) -> CallToolResult:
    eng = get_engine()
    res = eng.query_sql(sql, max_rows=max_rows)
    snap = eng.snapshot()
    summary = (
        f"DuckDB SQL returned {res.row_count} row(s) in {res.elapsed_ms}ms "
        f"({'truncated' if res.truncated else 'complete'}). Columns: {', '.join(res.columns)}."
    )
    return _tool_result_with_snapshot(summary, snap, extra={"sqlResult": res.model_dump()})


@mcp.tool(
    name="compare_documents",
    title="Compare Two Documents & Numeric Shifts",
    description=(
        "Prefer this focused tool over open_file_dashboard whenever you only need clause-by-clause "
        "text, contract, or policy diffing between two already-mounted Word, PDF, or text "
        "documents (do not use for tabular CSV/Excel row reconciliation — use "
        "reconcile_cross_files instead). Surfaces exact changed currencies, percentages, "
        "durations, and numeric shifts. Strictly read-only; returns diff summary plus structured "
        "DashboardSnapshot with document_diff (similarity_pct, modified_count, added_count, "
        "removed_count, numeric_changes, clause_changes)."
    ),
    annotations=ToolAnnotations(
        title="Compare Two Documents & Numeric Shifts",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
    meta=INLINE_META,
)
def compare_documents(
    left_doc: Annotated[
        str,
        Field(description="Exact doc_id or filename of the baseline mounted document."),
    ],
    right_doc: Annotated[
        str,
        Field(description="Exact doc_id or filename of the updated mounted document."),
    ],
) -> CallToolResult:
    eng = get_engine()
    diff = eng.compare_documents(left_doc, right_doc)
    snap = eng.snapshot()
    lines = [
        f"Document Diff (`{diff.left_doc}` vs `{diff.right_doc}`): {diff.similarity_pct}% similar | "
        f"{diff.modified_count} modified, {diff.added_count} added, {diff.removed_count} removed.",
    ]
    for nc in diff.numeric_changes[:10]:
        lines.append(f"- [{nc.category.upper()}] {nc.context}: {nc.left_value} -> {nc.right_value}")
    return _tool_result_with_snapshot("\n".join(lines), snap)


# ---- App-only interactive UI callbacks (hidden from model, callable by dashboard iframe) ----

_APP_READONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

_MAX_UPLOAD_FILE_BYTES = 25 * 1024 * 1024  # 25 MiB per file
_MAX_UPLOAD_TOTAL_BYTES = 50 * 1024 * 1024  # 50 MiB combined


class UploadedFilePayload(BaseModel):
    name: str = Field(description="Filename including extension (e.g. 'orders.xlsx', 'quote.pdf').")
    content_base64: str = Field(description="Base64-encoded raw file bytes.")


@mcp.tool(
    name="app_ingest_files",
    title="UI Callback: Ingest Uploaded Local Files",
    description=(
        "App-only UI callback (hidden from model) to ingest one or more user-selected local files "
        "(base64-encoded bytes) directly from the SEP-1865 dashboard iframe into the in-memory "
        "DuckDB workspace with automatic GDPR/KVKK PII masking."
    ),
    annotations=_APP_READONLY_ANNOTATIONS,
    meta=APP_ONLY_META,
)
def app_ingest_files(
    files: Annotated[
        list[UploadedFilePayload],
        Field(description="One or more uploaded files with filename and base64-encoded raw bytes."),
    ],
    reset_workspace: Annotated[
        bool,
        Field(description="When True (default), clears existing tables/docs before loading; False appends."),
    ] = True,
) -> CallToolResult:
    if not files:
        raise ValueError("No files were provided for ingestion.")

    decoded: list[tuple[str, bytes]] = []
    total_bytes = 0
    for item in files:
        safe_name = Path(item.name).name.strip() or "uploaded_file"
        try:
            raw = base64.b64decode(item.content_base64, validate=True)
        except Exception as exc:
            raise ValueError(f"Invalid base64 payload for '{safe_name}'.") from exc
        if len(raw) > _MAX_UPLOAD_FILE_BYTES:
            raise ValueError(f"File '{safe_name}' exceeds the 25 MB per-file upload limit.")
        total_bytes += len(raw)
        if total_bytes > _MAX_UPLOAD_TOTAL_BYTES:
            raise ValueError("Combined upload exceeds the 50 MB workspace limit.")
        decoded.append((safe_name, raw))

    eng = _raw_engine()
    res = eng.ingest_file_bytes(decoded, reset_workspace=reset_workspace, title="My Local Files")
    snap = eng.snapshot()
    summary = (
        f"Uploaded {len(decoded)} file(s) -> {len(res.tables)} table(s), "
        f"{len(res.documents)} document(s) in {res.elapsed_ms}ms."
    )
    return _tool_result_with_snapshot(summary, snap, extra={"isSample": False})


@mcp.tool(
    name="app_load_scenario",
    title="UI Callback: Load Demo Scenario",
    description="App-only UI callback (hidden from model) to load a built-in demo scenario inside the dashboard iframe.",
    annotations=_APP_READONLY_ANNOTATIONS,
    meta=APP_ONLY_META,
)
def app_load_scenario(
    scenario: Annotated[
        str,
        Field(description="Built-in scenario key ('procurement_audit', 'contract_diff', or 'expenses_forecast')."),
    ] = "procurement_audit",
) -> CallToolResult:
    from .samples import SCENARIOS, generate_scenario_files

    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario '{scenario}'")
    eng = _raw_engine()
    title, files = generate_scenario_files(scenario)
    eng.ingest_file_bytes(files, reset_workspace=True, title=title)
    snap = eng.snapshot()
    return _tool_result_with_snapshot(f"Loaded scenario {scenario}", snap, extra={"isSample": True})


@mcp.tool(
    name="app_clear_workspace",
    title="UI Callback: Clear In-Memory Workspace",
    description="App-only UI callback (hidden from model) to reset the in-memory DuckDB workspace from the dashboard iframe.",
    annotations=_APP_READONLY_ANNOTATIONS,
    meta=APP_ONLY_META,
)
def app_clear_workspace() -> CallToolResult:
    eng = _raw_engine()
    eng.reset(title="FileDashboard")
    snap = eng.snapshot()
    return _tool_result_with_snapshot("Workspace cleared", snap, extra={"isSample": False})


@mcp.tool(
    name="app_run_sql",
    title="UI Callback: Execute Read-Only SQL",
    description="App-only UI callback (hidden from model) to execute read-only DuckDB SQL from the dashboard iframe.",
    annotations=_APP_READONLY_ANNOTATIONS,
    meta=APP_ONLY_META,
)
def app_run_sql(
    sql: Annotated[str, Field(description="Read-only DuckDB SQL query to run in the workspace.")],
) -> CallToolResult:
    eng = get_engine()
    res = eng.query_sql(sql, max_rows=100)
    snap = eng.snapshot()
    return _tool_result_with_snapshot("SQL OK", snap, extra={"sqlResult": res.model_dump()})


@mcp.tool(
    name="app_reconcile",
    title="UI Callback: Reconcile Mounted Tables",
    description="App-only UI callback (hidden from model) to re-run table reconciliation from the dashboard iframe.",
    annotations=_APP_READONLY_ANNOTATIONS,
    meta=APP_ONLY_META,
)
def app_reconcile(
    left_table: Annotated[str, Field(description="Baseline mounted table name.")],
    right_table: Annotated[str, Field(description="Comparison mounted table name.")],
    variance_flag_pct: Annotated[
        float,
        Field(description="Percentage variance flag threshold (default: 8.0)."),
    ] = 8.0,
) -> CallToolResult:
    eng = get_engine()
    eng.reconcile_tables(left_table, right_table, variance_flag_pct=variance_flag_pct)
    snap = eng.snapshot()
    return _tool_result_with_snapshot("Reconciled", snap)


@mcp.tool(
    name="app_detect_anomalies",
    title="UI Callback: Detect ML Anomalies",
    description="App-only UI callback (hidden from model) to re-run IsolationForest anomaly scanning from the dashboard iframe.",
    annotations=_APP_READONLY_ANNOTATIONS,
    meta=APP_ONLY_META,
)
def app_detect_anomalies(
    table_name: Annotated[str, Field(description="Mounted table name to scan.")],
    value_column: Annotated[str | None, Field(description="Optional numeric column name.")] = None,
    contamination: Annotated[
        float,
        Field(description="Expected anomaly proportion (default: 0.05)."),
    ] = 0.05,
) -> CallToolResult:
    eng = get_engine()
    eng.detect_anomalies(table_name=table_name, value_column=value_column, contamination=contamination)
    snap = eng.snapshot()
    return _tool_result_with_snapshot("Anomalies scanned", snap)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
