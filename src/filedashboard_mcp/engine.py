from __future__ import annotations

import csv
import io
import math
import re
import time
from collections import defaultdict
from datetime import datetime
from typing import Any

import duckdb
import numpy as np
import polars as pl
from rapidfuzz import fuzz, process
from sklearn.ensemble import IsolationForest
from sklearn.linear_model import LinearRegression

from .ingestion import (
    ParsedDocument,
    ParsedTable,
    parse_file_bytes,
    parse_file_path,
    profile_dataframe,
)
from .models import (
    AnomalyPoint,
    AnomalyResult,
    ClauseChange,
    DashboardSnapshot,
    DocumentDiffResult,
    IngestedDocument,
    IngestedTable,
    IngestResult,
    NumericChange,
    ReconciliationResult,
    ReconciliationRow,
    SqlQueryResult,
    TrendForecastResult,
    TrendPoint,
)
from .pii_shield import PiiShield

SQL_ALLOWED_START_RE = re.compile(r"^\s*(?:SELECT|WITH|DESCRIBE|SHOW|SUMMARIZE)\b", re.IGNORECASE)
SQL_FORBIDDEN_RE = re.compile(
    r"\b(?:DROP|DELETE|INSERT|UPDATE|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|"
    r"COPY|EXPORT|IMPORT|PRAGMA|CALL|LOAD|INSTALL|SET|EXECUTE|"
    r"READ_CSV|READ_CSV_AUTO|READ_PARQUET|READ_JSON|READ_JSON_AUTO|READ_TEXT|GLOB)\b",
    re.IGNORECASE,
)

LEGAL_NOISE_RE = re.compile(
    r"\b(?:gmbh|ltd|limited|inc|corp|llc|ag|bv|ab|sas|srl|spa|rev\d*|v\d+(?:\.\d+)?|"
    r"a\.?s\.?|san\.?|tic\.?|sti\.?|ve)\b",
    re.IGNORECASE,
)

NUMERIC_TOKEN_RE = re.compile(
    r"(?:[€$£₺]\s?\d[\d,.]*|\d[\d,.]*\s?(?:EUR|USD|GBP|TRY|TL)|"
    r"\d+(?:\.\d+)?\s?%|\b\d+\s?(?:calendar\s+|business\s+)?(?:days?|weeks?|months?|years?|hours?)\b)",
    re.IGNORECASE,
)

_TR_FOLD = str.maketrans("İIıŞşĞğÜüÖöÇç", "iiissgguuoocc")


def normalize_entity_key(value: Any) -> str:
    """Normalize supplier/item names for reliable cross-file RapidFuzz reconciliation."""
    if value is None:
        return ""
    txt = str(value).translate(_TR_FOLD).lower()
    txt = LEGAL_NOISE_RE.sub(" ", txt)
    txt = re.sub(r"[^a-z0-9]+", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _serialize_cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float, bool, str)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return value
    return str(value)


def _strip_sql_comments(sql: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", no_block).strip()


def validate_readonly_sql(sql: str) -> str:
    cleaned = _strip_sql_comments(sql).rstrip(";").strip()
    if not cleaned:
        raise ValueError("SQL query cannot be empty.")
    if ";" in cleaned:
        raise ValueError("Multi-statement SQL is blocked in read-only sandbox mode.")
    if not SQL_ALLOWED_START_RE.match(cleaned):
        raise ValueError("Only read-only SELECT / WITH / DESCRIBE / SHOW / SUMMARIZE queries are allowed.")
    match = SQL_FORBIDDEN_RE.search(cleaned)
    if match:
        raise ValueError(f"Blocked non-read-only or filesystem SQL keyword: {match.group(0).upper()}")
    return cleaned


def _classify_numeric_token(tok: str) -> str:
    low = tok.lower()
    if "%" in tok:
        return "percentage"
    if any(sym in tok for sym in ("€", "$", "£", "₺")) or any(
        c in low for c in ("eur", "usd", "gbp", "try", "tl")
    ):
        return "currency"
    if any(u in low for u in ("day", "week", "month", "year", "hour")):
        return "duration"
    return "number"


def _parse_date_to_month(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s[:19], fmt)
            return dt.strftime("%Y-%m")
        except ValueError:
            continue
    m = re.match(r"^(\d{4})[-/](\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return None


def _next_months(last_ym: str, horizon: int) -> list[str]:
    try:
        year, month = (int(x) for x in last_ym.split("-"))
    except ValueError:
        return [f"T+{i}" for i in range(1, horizon + 1)]
    out: list[str] = []
    for _ in range(horizon):
        month += 1
        if month > 12:
            month = 1
            year += 1
        out.append(f"{year:04d}-{month:02d}")
    return out


class WorkspaceEngine:
    """In-memory privacy-first Python analytics engine backed by DuckDB, Polars, RapidFuzz, and scikit-learn."""

    def __init__(self, pii_enabled: bool = True) -> None:
        self.shield = PiiShield(enabled=pii_enabled)
        self.con = duckdb.connect(database=":memory:")
        self.tables: dict[str, ParsedTable] = {}
        self.documents: dict[str, ParsedDocument] = {}
        self.workspace_title: str = "FileDashboard MCP"
        self.warnings: list[str] = []
        self.reconciliation: ReconciliationResult | None = None
        self.anomalies: AnomalyResult | None = None
        self.trend: TrendForecastResult | None = None
        self.document_diff: DocumentDiffResult | None = None
        self.last_sql: SqlQueryResult | None = None

    def reset(self, title: str = "FileDashboard MCP") -> None:
        self.con.close()
        self.con = duckdb.connect(database=":memory:")
        self.shield.reset()
        self.tables.clear()
        self.documents.clear()
        self.workspace_title = title
        self.warnings.clear()
        self.reconciliation = None
        self.anomalies = None
        self.trend = None
        self.document_diff = None
        self.last_sql = None

    def _register_table(self, parsed: ParsedTable) -> IngestedTable:
        base_name = parsed.table_name
        name = base_name
        idx = 2
        while name in self.tables:
            name = f"{base_name}_{idx}"
            idx += 1
        parsed.table_name = name
        self.tables[name] = parsed

        tmp_view = f"__tmp_{name}"
        self.con.register(tmp_view, parsed.df)
        self.con.execute(f'CREATE OR REPLACE TABLE "{name}" AS SELECT * FROM "{tmp_view}"')
        self.con.unregister(tmp_view)

        profiles = profile_dataframe(parsed.df)
        preview = [
            {k: _serialize_cell(v) for k, v in row.items()}
            for row in parsed.df.head(8).to_dicts()
        ]
        return IngestedTable(
            table_name=name,
            source_file=parsed.source_file,
            source_type=parsed.source_type,
            row_count=parsed.df.height,
            column_count=parsed.df.width,
            columns=profiles,
            preview_rows=preview,
            warnings=list(parsed.warnings),
        )

    def _register_document(self, parsed: ParsedDocument) -> IngestedDocument:
        base_id = parsed.doc_id
        doc_id = base_id
        idx = 2
        while doc_id in self.documents:
            doc_id = f"{base_id}_{idx}"
            idx += 1
        parsed.doc_id = doc_id
        self.documents[doc_id] = parsed
        return IngestedDocument(
            doc_id=doc_id,
            source_file=parsed.source_file,
            source_type=parsed.source_type,
            page_count=parsed.page_count,
            section_count=len(parsed.sections),
            char_count=sum(len(s) for s in parsed.sections),
            extracted_tables=list(parsed.extracted_tables),
            sections_preview=parsed.sections[:4],
            warnings=list(parsed.warnings),
        )

    def ingest_file_bytes(
        self,
        files: list[tuple[str, bytes]],
        reset_workspace: bool = False,
        title: str | None = None,
    ) -> IngestResult:
        t0 = time.perf_counter()
        if reset_workspace:
            self.reset(title=title or "FileDashboard MCP")
        elif title:
            self.workspace_title = title

        ingested_tables: list[IngestedTable] = []
        ingested_docs: list[IngestedDocument] = []
        new_warnings: list[str] = []

        for filename, raw in files:
            try:
                bundle = parse_file_bytes(filename, raw, self.shield)
            except Exception as exc:
                msg = f"{filename}: failed to parse ({exc})"
                new_warnings.append(msg)
                self.warnings.append(msg)
                continue

            new_warnings.extend(bundle.warnings)
            self.warnings.extend(bundle.warnings)
            for tbl in bundle.tables:
                ingested_tables.append(self._register_table(tbl))
            for doc in bundle.documents:
                ingested_docs.append(self._register_document(doc))

        self._auto_analyze()
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        return IngestResult(
            tables=ingested_tables,
            documents=ingested_docs,
            pii_summary=self.shield.summary(),
            warnings=new_warnings,
            elapsed_ms=elapsed,
        )

    def ingest_paths(
        self,
        file_paths: list[str],
        reset_workspace: bool = False,
        title: str | None = None,
    ) -> IngestResult:
        loaded: list[tuple[str, bytes]] = []
        errors: list[str] = []
        for fp in file_paths:
            try:
                bundle_check = parse_file_path  # validate helper presence
                _ = bundle_check
                with open(fp, "rb") as fh:
                    from pathlib import Path

                    loaded.append((Path(fp).name, fh.read()))
            except Exception as exc:
                errors.append(f"{fp}: {exc}")

        result = self.ingest_file_bytes(loaded, reset_workspace=reset_workspace, title=title)
        result.warnings.extend(errors)
        self.warnings.extend(errors)
        return result

    def _pick_best_columns(self, df: pl.DataFrame) -> dict[str, str | None]:
        profiles = profile_dataframe(df)
        text_cols = [p for p in profiles if p.role == "text"]
        num_cols = [p for p in profiles if p.role == "numeric"]
        date_cols = [p for p in profiles if p.role == "date"]

        def _score_key(p: Any) -> int:
            name = p.name.lower()
            score = 0
            for kw in ("item", "desc", "product", "plan", "name", "sku", "vendor", "supplier"):
                if kw in name:
                    score += 10
            if "email" in name or "iban" in name or "note" in name:
                score -= 15
            return score

        def _score_val(p: Any) -> int:
            name = p.name.lower()
            score = 0
            for kw in ("unit_price", "price", "fee", "cost", "amount", "total", "eur", "usd", "revenue"):
                if kw in name:
                    score += 10
            if "unit_price" in name or "fee" in name:
                score += 6
            if "qty" in name or "quantity" in name or "lead" in name or "seat" in name:
                score -= 5
            return score

        def _score_qty(p: Any) -> int:
            name = p.name.lower()
            return 10 if any(kw in name for kw in ("qty", "quantity", "count", "units")) else -1

        key_col = max(text_cols, key=_score_key).name if text_cols else (df.columns[0] if df.columns else None)
        val_col = max(num_cols, key=_score_val).name if num_cols else None
        qty_candidates = [p for p in num_cols if _score_qty(p) > 0]
        qty_col = qty_candidates[0].name if qty_candidates else None
        date_col = date_cols[0].name if date_cols else None
        return {"key": key_col, "value": val_col, "qty": qty_col, "date": date_col}

    def _auto_analyze(self) -> None:
        self.reconciliation = None
        self.anomalies = None
        self.trend = None
        self.document_diff = None

        table_names = list(self.tables.keys())
        if len(table_names) >= 2:
            try:
                self.reconciliation = self.reconcile_tables(table_names[0], table_names[1])
            except Exception as exc:
                self.warnings.append(f"Auto-reconcile skipped: {exc}")

        # Pick largest numeric table for ML anomalies & trend forecast
        numeric_tables = [
            t
            for t in self.tables.values()
            if t.df.height >= 8 and self._pick_best_columns(t.df)["value"] is not None
        ]
        if numeric_tables:
            best_tbl = max(numeric_tables, key=lambda t: t.df.height)
            cols = self._pick_best_columns(best_tbl.df)
            if cols["value"]:
                try:
                    self.anomalies = self.detect_anomalies(
                        best_tbl.table_name,
                        value_column=cols["value"],
                        label_column=cols["key"],
                    )
                except Exception as exc:
                    self.warnings.append(f"Auto-anomaly skipped: {exc}")
            if cols["date"] and cols["value"]:
                try:
                    # For trends, prefer total/amount column if present
                    profiles = profile_dataframe(best_tbl.df)
                    trend_val = next(
                        (
                            p.name
                            for p in profiles
                            if p.role == "numeric"
                            and any(k in p.name.lower() for k in ("total", "amount", "revenue", "spend"))
                        ),
                        cols["value"],
                    )
                    self.trend = self.analyze_trend_forecast(
                        best_tbl.table_name,
                        date_column=cols["date"],
                        value_column=trend_val,
                    )
                except Exception as exc:
                    self.warnings.append(f"Auto-trend skipped: {exc}")

        doc_ids = [d.doc_id for d in self.documents.values() if len(d.sections) >= 2]
        if len(doc_ids) >= 2:
            try:
                self.document_diff = self.compare_documents(doc_ids[0], doc_ids[1])
            except Exception as exc:
                self.warnings.append(f"Auto-doc-diff skipped: {exc}")

    def query_sql(self, sql: str, max_rows: int = 200) -> SqlQueryResult:
        t0 = time.perf_counter()
        safe_sql = validate_readonly_sql(sql)
        cursor = self.con.execute(safe_sql)
        cols = [desc[0] for desc in (cursor.description or [])]
        fetched = cursor.fetchmany(max_rows + 1)
        truncated = len(fetched) > max_rows
        rows_slice = fetched[:max_rows]
        rows_dicts = [
            {col: _serialize_cell(val) for col, val in zip(cols, row, strict=True)}
            for row in rows_slice
        ]
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        res = SqlQueryResult(
            sql=safe_sql,
            columns=cols,
            rows=rows_dicts,
            row_count=len(rows_dicts),
            truncated=truncated,
            elapsed_ms=elapsed,
        )
        self.last_sql = res
        return res

    def reconcile_tables(
        self,
        left_table: str,
        right_table: str,
        left_key_col: str | None = None,
        right_key_col: str | None = None,
        left_value_col: str | None = None,
        right_value_col: str | None = None,
        similarity_threshold: float = 72.0,
        variance_flag_pct: float = 8.0,
    ) -> ReconciliationResult:
        if left_table not in self.tables:
            raise ValueError(f"Unknown left_table: '{left_table}'")
        if right_table not in self.tables:
            raise ValueError(f"Unknown right_table: '{right_table}'")

        ldf = self.tables[left_table].df
        rdf = self.tables[right_table].df
        l_picks = self._pick_best_columns(ldf)
        r_picks = self._pick_best_columns(rdf)

        l_key = left_key_col or l_picks["key"]
        r_key = right_key_col or r_picks["key"]
        l_val = left_value_col or l_picks["value"]
        r_val = right_value_col or r_picks["value"]
        l_qty = l_picks["qty"]

        if not l_key or not r_key:
            raise ValueError("Could not determine key columns for reconciliation.")

        def _aggregate_side(
            df: pl.DataFrame, key_col: str, val_col: str | None, qty_col: str | None
        ) -> dict[str, dict[str, Any]]:
            grouped: dict[str, dict[str, Any]] = {}
            for row in df.to_dicts():
                raw_k = row.get(key_col)
                if raw_k is None or not str(raw_k).strip():
                    continue
                display_k = str(raw_k).strip()
                norm_k = normalize_entity_key(display_k)
                if not norm_k:
                    continue
                entry = grouped.setdefault(
                    norm_k,
                    {"display": display_k, "vals": [], "qty": 0.0, "count": 0},
                )
                entry["count"] += 1
                if val_col and row.get(val_col) is not None:
                    try:
                        entry["vals"].append(float(row[val_col]))
                    except (TypeError, ValueError):
                        pass
                if qty_col and row.get(qty_col) is not None:
                    try:
                        entry["qty"] += float(row[qty_col])
                    except (TypeError, ValueError):
                        pass
            for entry in grouped.values():
                vals = entry["vals"]
                # Use median to prevent injected anomalies from distorting baseline unit price
                entry["agg_val"] = float(np.median(vals)) if vals else None
                entry["weight_qty"] = entry["qty"] if entry["qty"] > 0 else float(entry["count"])
            return grouped

        left_agg = _aggregate_side(ldf, l_key, l_val, l_qty)
        right_agg = _aggregate_side(rdf, r_key, r_val, None)

        right_norm_keys = list(right_agg.keys())
        matched_right_keys: set[str] = set()
        rows: list[ReconciliationRow] = []

        matched_count = 0
        flagged_count = 0
        only_left_count = 0
        variances: list[float] = []
        impacts: list[float] = []

        for l_norm, l_data in left_agg.items():
            best = (
                process.extractOne(l_norm, right_norm_keys, scorer=fuzz.token_sort_ratio)
                if right_norm_keys
                else None
            )
            if best and best[1] >= similarity_threshold:
                r_norm, score = best[0], round(float(best[1]), 1)
                matched_right_keys.add(r_norm)
                r_data = right_agg[r_norm]
                lv = l_data["agg_val"]
                rv = r_data["agg_val"]
                diff_abs: float | None = None
                diff_pct: float | None = None
                impact: float | None = None
                status = "matched_ok"

                if lv is not None and rv is not None:
                    diff_abs = round(rv - lv, 2)
                    if abs(lv) > 1e-9:
                        diff_pct = round(((rv - lv) / abs(lv)) * 100.0, 2)
                        variances.append(diff_pct)
                        if abs(diff_pct) >= variance_flag_pct:
                            status = "variance_flagged"
                            flagged_count += 1
                    impact = round(diff_abs * l_data["weight_qty"], 2)
                    impacts.append(impact)

                matched_count += 1
                rows.append(
                    ReconciliationRow(
                        left_key=l_data["display"],
                        right_key=r_data["display"],
                        match_score=score,
                        status=status,  # type: ignore[arg-type]
                        left_value=round(lv, 2) if lv is not None else None,
                        right_value=round(rv, 2) if rv is not None else None,
                        diff_abs=diff_abs,
                        diff_pct=diff_pct,
                        estimated_impact=impact,
                    )
                )
            else:
                only_left_count += 1
                lv = l_data["agg_val"]
                rows.append(
                    ReconciliationRow(
                        left_key=l_data["display"],
                        right_key=None,
                        match_score=round(float(best[1]), 1) if best else 0.0,
                        status="only_in_left",
                        left_value=round(lv, 2) if lv is not None else None,
                    )
                )

        only_right_count = 0
        for r_norm, r_data in right_agg.items():
            if r_norm not in matched_right_keys:
                only_right_count += 1
                rv = r_data["agg_val"]
                rows.append(
                    ReconciliationRow(
                        left_key=r_data["display"],
                        right_key=r_data["display"],
                        match_score=0.0,
                        status="only_in_right",
                        right_value=round(rv, 2) if rv is not None else None,
                    )
                )

        # Order flagged variances first by absolute % change
        priority = {"variance_flagged": 0, "only_in_right": 1, "only_in_left": 2, "matched_ok": 3}
        rows.sort(key=lambda r: (priority[r.status], -(abs(r.diff_pct) if r.diff_pct is not None else 0.0)))

        res = ReconciliationResult(
            left_table=left_table,
            right_table=right_table,
            left_key_col=l_key,
            right_key_col=r_key,
            left_value_col=l_val,
            right_value_col=r_val,
            matched_count=matched_count,
            flagged_count=flagged_count,
            only_left_count=only_left_count,
            only_right_count=only_right_count,
            avg_variance_pct=round(float(np.mean(variances)), 2) if variances else None,
            total_estimated_impact=round(float(sum(impacts)), 2) if impacts else None,
            rows=rows[:150],
        )
        self.reconciliation = res
        return res

    def detect_anomalies(
        self,
        table_name: str,
        value_column: str | None = None,
        label_column: str | None = None,
        contamination: float = 0.05,
    ) -> AnomalyResult:
        if table_name not in self.tables:
            raise ValueError(f"Unknown table: '{table_name}'")
        df = self.tables[table_name].df
        picks = self._pick_best_columns(df)
        val_col = value_column or picks["value"]
        lbl_col = label_column or picks["key"] or df.columns[0]
        if not val_col or val_col not in df.columns:
            raise ValueError(f"Numeric column not found in '{table_name}'.")

        profiles = profile_dataframe(df)
        sec_candidates = [
            p.name for p in profiles if p.role == "numeric" and p.name != val_col
        ]
        sec_col = sec_candidates[0] if sec_candidates else None

        valid_rows: list[tuple[int, str, float, float | None]] = []
        for idx, row in enumerate(df.to_dicts()):
            raw_v = row.get(val_col)
            if raw_v is None:
                continue
            try:
                v = float(raw_v)
            except (TypeError, ValueError):
                continue
            if math.isnan(v) or math.isinf(v):
                continue
            sv: float | None = None
            if sec_col and row.get(sec_col) is not None:
                try:
                    sv = float(row[sec_col])
                except (TypeError, ValueError):
                    sv = None
            lbl = str(row.get(lbl_col) or f"Row {idx + 1}")
            valid_rows.append((idx, lbl, v, sv))

        if len(valid_rows) < 6:
            raise ValueError(f"Table '{table_name}' needs at least 6 numeric rows for IsolationForest.")

        values = np.array([r[2] for r in valid_rows], dtype=float)
        mean_val = float(np.mean(values))
        median_val = float(np.median(values))
        std_val = float(np.std(values))

        # Per-group baseline z-score when a categorical label repeats (catches item-level spikes cleanly!)
        group_vals: dict[str, list[float]] = defaultdict(list)
        for _, lbl, v, _ in valid_rows:
            group_vals[lbl].append(v)

        group_ratios = np.array(
            [
                v / max(float(np.median(group_vals[lbl])), 1e-6)
                if len(group_vals[lbl]) >= 4
                else (v / max(median_val, 1e-6))
                for _, lbl, v, _ in valid_rows
            ],
            dtype=float,
        )

        features = np.column_stack([values, group_ratios])
        safe_contam = min(max(contamination, 0.01), 0.25)
        model = IsolationForest(contamination=safe_contam, random_state=42)
        preds = model.fit_predict(features)
        scores = -model.score_samples(features)  # Higher = more anomalous

        all_points: list[AnomalyPoint] = []
        for (row_idx, lbl, v, sv), pred, score, ratio in zip(
            valid_rows, preds, scores, group_ratios, strict=True
        ):
            z = (v - mean_val) / std_val if std_val > 1e-9 else 0.0
            is_anom = bool(pred == -1 and (ratio >= 2.0 or abs(z) >= 2.2))
            if is_anom:
                reason = f"{ratio:.1f}x baseline median (z={z:+.2f}) — flagged by IsolationForest"
            else:
                reason = "Within normal range"
            all_points.append(
                AnomalyPoint(
                    row_index=row_idx + 1,
                    label=lbl,
                    value=round(v, 2),
                    secondary_value=round(sv, 2) if sv is not None else None,
                    anomaly_score=round(float(score), 4),
                    z_score=round(float(z), 2),
                    is_anomaly=is_anom,
                    reason=reason,
                )
            )

        anomalies_only = [p for p in all_points if p.is_anomaly]
        normals = [p for p in all_points if not p.is_anomaly]
        # Keep every anomaly + up to 180 evenly sampled normal points for crisp chart rendering
        if len(normals) > 180:
            step = max(1, len(normals) // 180)
            normals = normals[::step][:180]
        display_points = sorted(anomalies_only + normals, key=lambda p: p.row_index)

        res = AnomalyResult(
            table_name=table_name,
            value_column=val_col,
            label_column=lbl_col,
            secondary_column=sec_col,
            total_rows=len(valid_rows),
            anomaly_count=len(anomalies_only),
            mean=round(mean_val, 2),
            std=round(std_val, 2),
            points=display_points,
        )
        self.anomalies = res
        return res

    def analyze_trend_forecast(
        self,
        table_name: str,
        date_column: str,
        value_column: str,
        horizon: int = 3,
    ) -> TrendForecastResult:
        if table_name not in self.tables:
            raise ValueError(f"Unknown table: '{table_name}'")
        df = self.tables[table_name].df
        bucket: dict[str, float] = defaultdict(float)
        for row in df.to_dicts():
            ym = _parse_date_to_month(row.get(date_column))
            raw_v = row.get(value_column)
            if not ym or raw_v is None:
                continue
            try:
                bucket[ym] += float(raw_v)
            except (TypeError, ValueError):
                continue

        if len(bucket) < 3:
            raise ValueError("Need at least 3 distinct time periods for trend forecast.")

        periods = sorted(bucket.keys())
        y = np.array([bucket[p] for p in periods], dtype=float)
        x = np.arange(len(periods), dtype=float).reshape(-1, 1)

        reg = LinearRegression().fit(x, y)
        fitted = reg.predict(x)
        residuals = y - fitted
        resid_std = float(np.std(residuals)) if len(residuals) > 2 else float(np.mean(y) * 0.08)

        slope_pct = (
            round((float(reg.coef_[0]) / max(float(np.mean(y)), 1e-6)) * 100.0, 2)
            if len(y) > 0
            else 0.0
        )

        points: list[TrendPoint] = [
            TrendPoint(period=p, actual=round(float(val), 2))
            for p, val in zip(periods, y, strict=True)
        ]

        future_periods = _next_months(periods[-1], horizon)
        for step_idx, fp in enumerate(future_periods, start=1):
            x_next = np.array([[len(periods) - 1 + step_idx]], dtype=float)
            pred = float(reg.predict(x_next)[0])
            band = 1.96 * resid_std * math.sqrt(1.0 + step_idx * 0.15)
            points.append(
                TrendPoint(
                    period=fp,
                    forecast=round(max(pred, 0.0), 2),
                    lower_bound=round(max(pred - band, 0.0), 2),
                    upper_bound=round(max(pred + band, 0.0), 2),
                )
            )

        res = TrendForecastResult(
            table_name=table_name,
            date_column=date_column,
            value_column=value_column,
            granularity="monthly",
            slope_pct_per_period=slope_pct,
            forecast_horizon=horizon,
            points=points,
        )
        self.trend = res
        return res

    def compare_documents(self, left_doc: str, right_doc: str) -> DocumentDiffResult:
        if left_doc not in self.documents:
            raise ValueError(f"Unknown document: '{left_doc}'")
        if right_doc not in self.documents:
            raise ValueError(f"Unknown document: '{right_doc}'")

        l_sec = self.documents[left_doc].sections
        r_sec = self.documents[right_doc].sections

        overall_sim = round(
            float(fuzz.token_set_ratio(" ".join(l_sec), " ".join(r_sec))),
            1,
        )

        matched_right: set[int] = set()
        clause_changes: list[ClauseChange] = []
        numeric_changes: list[NumericChange] = []
        modified_count = 0
        removed_count = 0

        for idx, l_text in enumerate(l_sec):
            best_idx = -1
            best_score = -1.0
            for r_idx, r_text in enumerate(r_sec):
                if r_idx in matched_right:
                    continue
                score = float(fuzz.token_set_ratio(l_text, r_text))
                if score > best_score:
                    best_score = score
                    best_idx = r_idx

            if best_idx >= 0 and best_score >= 48.0:
                matched_right.add(best_idx)
                r_text = r_sec[best_idx]
                exact_ratio = float(fuzz.ratio(l_text, r_text))
                if exact_ratio < 98.5:
                    modified_count += 1
                    hint = l_text[:48].split(":")[0].strip()
                    clause_changes.append(
                        ClauseChange(
                            status="modified",
                            section_hint=hint,
                            left_text=l_text,
                            right_text=r_text,
                            similarity=round(exact_ratio, 1),
                        )
                    )
                    l_nums = NUMERIC_TOKEN_RE.findall(l_text)
                    r_nums = NUMERIC_TOKEN_RE.findall(r_text)
                    for lv, rv in zip(l_nums, r_nums, strict=False):
                        if lv.strip().lower() != rv.strip().lower():
                            numeric_changes.append(
                                NumericChange(
                                    context=hint,
                                    left_value=lv.strip(),
                                    right_value=rv.strip(),
                                    category=_classify_numeric_token(rv),  # type: ignore[arg-type]
                                )
                            )
            else:
                removed_count += 1
                clause_changes.append(
                    ClauseChange(
                        status="removed",
                        section_hint=f"Removed clause #{idx + 1}",
                        left_text=l_text,
                        right_text=None,
                        similarity=0.0,
                    )
                )

        added_count = 0
        for r_idx, r_text in enumerate(r_sec):
            if r_idx not in matched_right:
                added_count += 1
                hint = r_text[:48].split(":")[0].strip()
                clause_changes.append(
                    ClauseChange(
                        status="added",
                        section_hint=hint,
                        left_text=None,
                        right_text=r_text,
                        similarity=0.0,
                    )
                )

        res = DocumentDiffResult(
            left_doc=left_doc,
            right_doc=right_doc,
            similarity_pct=overall_sim,
            added_count=added_count,
            removed_count=removed_count,
            modified_count=modified_count,
            numeric_changes=numeric_changes[:40],
            clause_changes=clause_changes[:40],
        )
        self.document_diff = res
        return res

    def export_reconciliation_csv(self) -> str:
        if not self.reconciliation:
            raise ValueError("No reconciliation result available to export.")
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "left_key",
                "right_key",
                "match_score",
                "status",
                "left_value",
                "right_value",
                "diff_abs",
                "diff_pct",
                "estimated_impact",
            ]
        )
        for r in self.reconciliation.rows:
            writer.writerow(
                [
                    r.left_key,
                    r.right_key or "",
                    r.match_score,
                    r.status,
                    r.left_value if r.left_value is not None else "",
                    r.right_value if r.right_value is not None else "",
                    r.diff_abs if r.diff_abs is not None else "",
                    r.diff_pct if r.diff_pct is not None else "",
                    r.estimated_impact if r.estimated_impact is not None else "",
                ]
            )
        return buf.getvalue()

    def snapshot(self) -> DashboardSnapshot:
        ingested_tables = [
            IngestedTable(
                table_name=t.table_name,
                source_file=t.source_file,
                source_type=t.source_type,
                row_count=t.df.height,
                column_count=t.df.width,
                columns=profile_dataframe(t.df),
                preview_rows=[
                    {k: _serialize_cell(v) for k, v in row.items()}
                    for row in t.df.head(8).to_dicts()
                ],
                warnings=list(t.warnings),
            )
            for t in self.tables.values()
        ]
        ingested_docs = [
            IngestedDocument(
                doc_id=d.doc_id,
                source_file=d.source_file,
                source_type=d.source_type,
                page_count=d.page_count,
                section_count=len(d.sections),
                char_count=sum(len(s) for s in d.sections),
                extracted_tables=list(d.extracted_tables),
                sections_preview=d.sections[:4],
                warnings=list(d.warnings),
            )
            for d in self.documents.values()
        ]

        if not ingested_tables and not ingested_docs:
            mode = "empty"
        elif self.reconciliation and self.document_diff:
            mode = "hybrid"
        elif self.reconciliation:
            mode = "reconciliation"
        elif self.document_diff:
            mode = "document_diff"
        else:
            mode = "single_dataset"

        return DashboardSnapshot(
            mode=mode,  # type: ignore[arg-type]
            workspace_title=self.workspace_title,
            pii_summary=self.shield.summary(),
            tables=ingested_tables,
            documents=ingested_docs,
            reconciliation=self.reconciliation,
            anomalies=self.anomalies,
            trend=self.trend,
            document_diff=self.document_diff,
            last_sql=self.last_sql,
            warnings=list(self.warnings[-12:]),
        )
