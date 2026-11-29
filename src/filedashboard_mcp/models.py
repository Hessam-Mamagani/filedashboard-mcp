from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class PiiFindingSample(BaseModel):
    category: str
    token: str
    column_or_source: str
    masked_preview: str


class PiiSummary(BaseModel):
    enabled: bool = True
    total_masked: int = 0
    unique_entities: int = 0
    by_category: dict[str, int] = Field(default_factory=dict)
    samples: list[PiiFindingSample] = Field(default_factory=list)


class ColumnProfile(BaseModel):
    name: str
    dtype: str
    role: Literal["id", "numeric", "date", "text", "boolean"]
    null_count: int
    unique_count: int
    min_value: str | None = None
    max_value: str | None = None
    mean_value: float | None = None


class IngestedTable(BaseModel):
    table_name: str
    source_file: str
    source_type: str
    row_count: int
    column_count: int
    columns: list[ColumnProfile]
    preview_rows: list[dict[str, Any]]
    warnings: list[str] = Field(default_factory=list)


class IngestedDocument(BaseModel):
    doc_id: str
    source_file: str
    source_type: str
    page_count: int
    section_count: int
    char_count: int
    extracted_tables: list[str] = Field(default_factory=list)
    sections_preview: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class IngestResult(BaseModel):
    tables: list[IngestedTable] = Field(default_factory=list)
    documents: list[IngestedDocument] = Field(default_factory=list)
    pii_summary: PiiSummary = Field(default_factory=PiiSummary)
    warnings: list[str] = Field(default_factory=list)
    elapsed_ms: float = 0.0


class ReconciliationRow(BaseModel):
    left_key: str
    right_key: str | None = None
    match_score: float
    status: Literal["matched_ok", "variance_flagged", "only_in_left", "only_in_right"]
    left_value: float | None = None
    right_value: float | None = None
    diff_abs: float | None = None
    diff_pct: float | None = None
    estimated_impact: float | None = None


class ReconciliationResult(BaseModel):
    left_table: str
    right_table: str
    left_key_col: str
    right_key_col: str
    left_value_col: str | None = None
    right_value_col: str | None = None
    matched_count: int
    flagged_count: int
    only_left_count: int
    only_right_count: int
    avg_variance_pct: float | None = None
    total_estimated_impact: float | None = None
    rows: list[ReconciliationRow] = Field(default_factory=list)


class AnomalyPoint(BaseModel):
    row_index: int
    label: str
    value: float
    secondary_value: float | None = None
    anomaly_score: float
    z_score: float
    is_anomaly: bool
    reason: str


class AnomalyResult(BaseModel):
    table_name: str
    value_column: str
    label_column: str
    secondary_column: str | None = None
    total_rows: int
    anomaly_count: int
    mean: float
    std: float
    points: list[AnomalyPoint] = Field(default_factory=list)


class TrendPoint(BaseModel):
    period: str
    actual: float | None = None
    forecast: float | None = None
    lower_bound: float | None = None
    upper_bound: float | None = None


class TrendForecastResult(BaseModel):
    table_name: str
    date_column: str
    value_column: str
    granularity: str
    slope_pct_per_period: float
    forecast_horizon: int
    points: list[TrendPoint] = Field(default_factory=list)


class NumericChange(BaseModel):
    context: str
    left_value: str
    right_value: str
    category: Literal["currency", "percentage", "duration", "number"]


class ClauseChange(BaseModel):
    status: Literal["modified", "added", "removed"]
    section_hint: str
    left_text: str | None = None
    right_text: str | None = None
    similarity: float


class DocumentDiffResult(BaseModel):
    left_doc: str
    right_doc: str
    similarity_pct: float
    added_count: int
    removed_count: int
    modified_count: int
    numeric_changes: list[NumericChange] = Field(default_factory=list)
    clause_changes: list[ClauseChange] = Field(default_factory=list)


class SqlQueryResult(BaseModel):
    sql: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    truncated: bool = False
    elapsed_ms: float = 0.0


class DashboardSnapshot(BaseModel):
    mode: Literal["empty", "reconciliation", "single_dataset", "document_diff", "hybrid"]
    workspace_title: str = "FileDashboard MCP"
    pii_summary: PiiSummary = Field(default_factory=PiiSummary)
    tables: list[IngestedTable] = Field(default_factory=list)
    documents: list[IngestedDocument] = Field(default_factory=list)
    reconciliation: ReconciliationResult | None = None
    anomalies: AnomalyResult | None = None
    trend: TrendForecastResult | None = None
    document_diff: DocumentDiffResult | None = None
    last_sql: SqlQueryResult | None = None
    warnings: list[str] = Field(default_factory=list)
