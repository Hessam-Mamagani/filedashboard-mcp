from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations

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
        "Open the interactive FileDashboard visual cockpit. Optionally provide local file paths "
        "(Excel, CSV, JSON, Parquet, PDF, Word, TXT/MD) or pick a built-in demo scenario "
        "('procurement_audit', 'contract_diff', 'expenses_forecast')."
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
    scenario: str | None = None,
    file_paths: list[str] | None = None,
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
        "Load one or more local CSV, Excel (.xlsx), JSON, Parquet, PDF, Word (.docx), or TXT/MD files "
        "into the local DuckDB workspace with automatic GDPR/KVKK PII masking, then auto-run "
        "reconciliation, IsolationForest anomalies, trend forecast, and document diff."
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
    file_paths: list[str],
    reset_workspace: bool = True,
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
        "Match rows across any two mounted tables (including PDF tables vs. Excel sheets) using "
        "RapidFuzz fuzzy entity normalization, computing exact value variances and flagged jumps."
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
    left_table: str,
    right_table: str,
    left_key_col: str | None = None,
    right_key_col: str | None = None,
    left_value_col: str | None = None,
    right_value_col: str | None = None,
    variance_flag_pct: float = 8.0,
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
        "Run scikit-learn IsolationForest outlier detection on a mounted table's numeric column "
        "to catch abnormal prices, duplicate spikes, or unexpected operational outliers."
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
    table_name: str,
    value_column: str | None = None,
    label_column: str | None = None,
    contamination: float = 0.05,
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
        "Execute a strictly read-only DuckDB SQL query (SELECT / WITH / DESCRIBE / SUMMARIZE) "
        "across any mounted Excel, CSV, JSON, Parquet, PDF, or Word tables."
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
def query_workspace_sql(sql: str, max_rows: int = 100) -> CallToolResult:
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
        "Compare two ingested Word, PDF, or text documents clause-by-clause and surface "
        "exact changed numbers, percentages, currencies, and contract durations."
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
def compare_documents(left_doc: str, right_doc: str) -> CallToolResult:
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


@mcp.tool(name="app_load_scenario", meta=APP_ONLY_META)
def app_load_scenario(scenario: str = "procurement_audit") -> CallToolResult:
    from .samples import SCENARIOS, generate_scenario_files

    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario '{scenario}'")
    eng = _raw_engine()
    title, files = generate_scenario_files(scenario)
    eng.ingest_file_bytes(files, reset_workspace=True, title=title)
    snap = eng.snapshot()
    return _tool_result_with_snapshot(f"Loaded scenario {scenario}", snap, extra={"isSample": True})


@mcp.tool(name="app_clear_workspace", meta=APP_ONLY_META)
def app_clear_workspace() -> CallToolResult:
    eng = _raw_engine()
    eng.reset(title="FileDashboard")
    snap = eng.snapshot()
    return _tool_result_with_snapshot("Workspace cleared", snap, extra={"isSample": False})


@mcp.tool(name="app_run_sql", meta=APP_ONLY_META)
def app_run_sql(sql: str) -> CallToolResult:
    eng = get_engine()
    res = eng.query_sql(sql, max_rows=100)
    snap = eng.snapshot()
    return _tool_result_with_snapshot("SQL OK", snap, extra={"sqlResult": res.model_dump()})


@mcp.tool(name="app_reconcile", meta=APP_ONLY_META)
def app_reconcile(
    left_table: str,
    right_table: str,
    variance_flag_pct: float = 8.0,
) -> CallToolResult:
    eng = get_engine()
    eng.reconcile_tables(left_table, right_table, variance_flag_pct=variance_flag_pct)
    snap = eng.snapshot()
    return _tool_result_with_snapshot("Reconciled", snap)


@mcp.tool(name="app_detect_anomalies", meta=APP_ONLY_META)
def app_detect_anomalies(
    table_name: str,
    value_column: str | None = None,
    contamination: float = 0.05,
) -> CallToolResult:
    eng = get_engine()
    eng.detect_anomalies(table_name=table_name, value_column=value_column, contamination=contamination)
    snap = eng.snapshot()
    return _tool_result_with_snapshot("Anomalies scanned", snap)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
