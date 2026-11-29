from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openpyxl
import pdfplumber
import polars as pl
from docx import Document as DocxDocument

from .models import ColumnProfile
from .pii_shield import PiiShield

SUPPORTED_EXTENSIONS = {
    ".csv",
    ".tsv",
    ".xlsx",
    ".xlsm",
    ".json",
    ".jsonl",
    ".parquet",
    ".pdf",
    ".docx",
    ".txt",
    ".md",
}

_CURRENCY_NUM_RE = re.compile(
    r"^\s*(?:[$€£₺]|EUR|USD|TRY|GBP)?\s*"
    r"([-+]?\d{1,3}(?:[.,]\d{3})*(?:[.,]\d+)?|[-+]?\d+(?:[.,]\d+)?)"
    r"\s*(?:[$€£₺%]|EUR|USD|TRY|GBP)?\s*$"
)
_DATE_LIKE_RE = re.compile(
    r"^(?:\d{4}[-/]\d{2}[-/]\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?)?|\d{2}[./]\d{2}[./]\d{4})$"
)


@dataclass
class ParsedTable:
    table_name: str
    source_file: str
    source_type: str
    df: pl.DataFrame
    warnings: list[str] = field(default_factory=list)


@dataclass
class ParsedDocument:
    doc_id: str
    source_file: str
    source_type: str
    page_count: int
    sections: list[str]
    extracted_tables: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class ParsedBundle:
    tables: list[ParsedTable] = field(default_factory=list)
    documents: list[ParsedDocument] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def sanitize_table_name(raw_name: str) -> str:
    stem = Path(raw_name).stem.lower()
    clean = re.sub(r"[^a-z0-9]+", "_", stem).strip("_")
    if not clean or clean[0].isdigit():
        clean = f"t_{clean}" if clean else "table_1"
    return clean[:52]


def _dedupe_headers(raw_headers: list[Any]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for idx, cell in enumerate(raw_headers):
        txt = re.sub(r"\s+", " ", str(cell or "")).strip()
        col = re.sub(r"[^A-Za-z0-9_]+", "_", txt).strip("_").lower()
        if not col or col[0].isdigit():
            col = f"col_{idx + 1}"
        count = seen.get(col, 0)
        seen[col] = count + 1
        out.append(col if count == 0 else f"{col}_{count + 1}")
    return out


def parse_number_maybe(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip()
    if not text or len(text) > 32:
        return None
    match = _CURRENCY_NUM_RE.match(text)
    if not match:
        return None
    num = match.group(1)
    if "," in num and "." in num:
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    elif "," in num:
        parts = num.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            num = num.replace(",", ".")
        else:
            num = num.replace(",", "")
    try:
        return float(num)
    except ValueError:
        return None


def _coerce_numeric_strings(df: pl.DataFrame) -> pl.DataFrame:
    updates: list[pl.Series] = []
    for col in df.columns:
        if df.schema[col] != pl.Utf8:
            continue
        non_empty = [str(v).strip() for v in df[col].drop_nulls().to_list() if str(v).strip()]
        if len(non_empty) < 2:
            continue
        sample = non_empty[:20]
        if any(v.startswith("[") or "/" in v or "-" in v[1:] for v in sample):
            continue
        parsed = [parse_number_maybe(v) for v in non_empty]
        if sum(1 for p in parsed if p is not None) / len(non_empty) >= 0.85:
            updates.append(
                pl.Series(
                    name=col,
                    values=[parse_number_maybe(v) for v in df[col].to_list()],
                    dtype=pl.Float64,
                )
            )
    return df.with_columns(updates) if updates else df


def _scrub_df(df: pl.DataFrame, shield: PiiShield, source_file: str) -> pl.DataFrame:
    if not shield.enabled or df.height == 0:
        return df
    updates: list[pl.Series] = []
    for col in df.columns:
        if df.schema[col] != pl.Utf8:
            continue
        vals = df[col].to_list()
        changed = False
        cleaned: list[str | None] = []
        for v in vals:
            if v is None:
                cleaned.append(None)
                continue
            s_raw = str(v)
            s_new = shield.scrub_text(s_raw, source_hint=f"{source_file}:{col}")
            if s_new != s_raw:
                changed = True
            cleaned.append(s_new)
        if changed:
            updates.append(pl.Series(name=col, values=cleaned, dtype=pl.Utf8))
    return df.with_columns(updates) if updates else df


def _rows_to_df(headers: list[str], rows: list[list[Any]]) -> pl.DataFrame:
    if not headers:
        return pl.DataFrame()
    col_map: dict[str, list[Any]] = {h: [] for h in headers}
    for row in rows:
        padded = list(row) + [None] * max(0, len(headers) - len(row))
        if all(c is None or str(c).strip() == "" for c in padded[: len(headers)]):
            continue
        for i, h in enumerate(headers):
            v = padded[i]
            if isinstance(v, str):
                v = re.sub(r"\s+", " ", v).strip() or None
            col_map[h].append(v)
    if not col_map[headers[0]]:
        return pl.DataFrame()

    safe_cols: dict[str, list[Any]] = {}
    for h, vals in col_map.items():
        types = {type(v) for v in vals if v is not None}
        if len(types) > 1 and not types.issubset({int, float}):
            safe_cols[h] = [None if v is None else str(v) for v in vals]
        else:
            safe_cols[h] = vals
    return _coerce_numeric_strings(pl.DataFrame(safe_cols, strict=False))


def _split_sections(text: str) -> list[str]:
    blocks = [re.sub(r"\s+", " ", b).strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    if len(blocks) >= 2:
        return blocks
    return [line.strip() for line in text.splitlines() if len(line.strip()) > 3]


def profile_dataframe(df: pl.DataFrame) -> list[ColumnProfile]:
    profiles: list[ColumnProfile] = []
    for col in df.columns:
        series = df[col]
        dtype = df.schema[col]
        null_count = int(series.null_count())
        unique_count = int(series.n_unique())
        low = col.lower()
        min_v: str | None = None
        max_v: str | None = None
        mean_v: float | None = None

        if dtype == pl.Boolean:
            role = "boolean"
        elif dtype.is_numeric():
            role = "id" if (low == "id" or low.endswith("_id")) and unique_count == df.height else "numeric"
            non_null = series.drop_nulls()
            if non_null.len() > 0:
                mn, mx, avg = non_null.min(), non_null.max(), non_null.mean()
                min_v = f"{mn:,.2f}" if isinstance(mn, float) else str(mn)
                max_v = f"{mx:,.2f}" if isinstance(mx, float) else str(mx)
                if isinstance(avg, (int, float)):
                    mean_v = round(float(avg), 2)
        elif dtype in (pl.Date, pl.Datetime):
            role = "date"
            non_null = series.drop_nulls()
            if non_null.len() > 0:
                min_v, max_v = str(non_null.min()), str(non_null.max())
        else:
            sample = [str(v).strip() for v in series.drop_nulls().head(15).to_list() if str(v).strip()]
            if sample and sum(1 for s in sample if _DATE_LIKE_RE.match(s)) / len(sample) >= 0.8:
                role = "date"
                min_v, max_v = min(sample), max(sample)
            elif any(tok in low for tok in ("_id", "sku", "code", "order_no", "invoice_no")):
                role = "id"
            else:
                role = "text"

        profiles.append(
            ColumnProfile(
                name=col,
                dtype=str(dtype),
                role=role,  # type: ignore[arg-type]
                null_count=null_count,
                unique_count=unique_count,
                min_value=min_v,
                max_value=max_v,
                mean_value=mean_v,
            )
        )
    return profiles


def parse_file_bytes(filename: str, raw: bytes, shield: PiiShield) -> ParsedBundle:
    ext = Path(filename).suffix.lower()
    bundle = ParsedBundle()

    if ext not in SUPPORTED_EXTENSIONS:
        bundle.warnings.append(
            f"Unsupported extension '{ext}' for {filename}. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )
        return bundle
    if not raw:
        bundle.warnings.append(f"Empty file skipped: {filename}")
        return bundle

    if ext in {".csv", ".tsv"}:
        sep = "\t" if ext == ".tsv" else ","
        df = pl.read_csv(
            io.BytesIO(raw),
            separator=sep,
            encoding="utf8-lossy",
            infer_schema_length=2000,
            ignore_errors=True,
        )
        df = df.rename(dict(zip(df.columns, _dedupe_headers(df.columns), strict=True)))
        df = _scrub_df(_coerce_numeric_strings(df), shield, filename)
        bundle.tables.append(
            ParsedTable(
                table_name=sanitize_table_name(filename),
                source_file=filename,
                source_type=ext.lstrip("."),
                df=df,
            )
        )
        return bundle

    if ext == ".parquet":
        df = pl.read_parquet(io.BytesIO(raw))
        df = df.rename(dict(zip(df.columns, _dedupe_headers(df.columns), strict=True)))
        df = _scrub_df(df, shield, filename)
        bundle.tables.append(
            ParsedTable(
                table_name=sanitize_table_name(filename),
                source_file=filename,
                source_type="parquet",
                df=df,
            )
        )
        return bundle

    if ext in {".json", ".jsonl"}:
        text = raw.decode("utf-8", errors="replace").strip()
        records: list[dict[str, Any]] = []
        if ext == ".jsonl" or ("\n" in text and text.startswith("{") and not text.endswith("]")):
            for line in text.splitlines():
                if line.strip():
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        records.append(obj)
        else:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                records = [r for r in parsed if isinstance(r, dict)]
            elif isinstance(parsed, dict):
                nested = [v for v in parsed.values() if isinstance(v, list) and v and isinstance(v[0], dict)]
                records = nested[0] if nested else [parsed]
        if not records:
            bundle.warnings.append(f"No JSON object rows found in {filename}")
            return bundle
        flat = [
            {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in rec.items()}
            for rec in records
        ]
        df = pl.DataFrame(flat, strict=False)
        df = df.rename(dict(zip(df.columns, _dedupe_headers(df.columns), strict=True)))
        df = _scrub_df(_coerce_numeric_strings(df), shield, filename)
        bundle.tables.append(
            ParsedTable(
                table_name=sanitize_table_name(filename),
                source_file=filename,
                source_type=ext.lstrip("."),
                df=df,
            )
        )
        return bundle

    if ext in {".xlsx", ".xlsm"}:
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        try:
            for sheet in wb.sheetnames:
                ws = wb[sheet]
                non_empty = [
                    list(r)
                    for r in ws.iter_rows(values_only=True)
                    if any(c is not None and str(c).strip() != "" for c in r)
                ]
                if len(non_empty) < 2:
                    continue
                headers = _dedupe_headers(non_empty[0])
                df = _scrub_df(_rows_to_df(headers, non_empty[1:]), shield, f"{filename}:{sheet}")
                if df.height == 0:
                    continue
                base = filename if len(wb.sheetnames) == 1 else f"{Path(filename).stem}_{sheet}"
                bundle.tables.append(
                    ParsedTable(
                        table_name=sanitize_table_name(base),
                        source_file=f"{filename} ({sheet})",
                        source_type="xlsx",
                        df=df,
                    )
                )
        finally:
            wb.close()
        return bundle

    if ext == ".pdf":
        page_texts: list[str] = []
        raw_dfs: list[pl.DataFrame] = []
        merged_hdr: list[str] | None = None
        merged_rows: list[list[Any]] = []
        page_count = 0

        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            page_count = len(pdf.pages)
            for page in pdf.pages:
                txt = (page.extract_text() or "").strip()
                if txt:
                    page_texts.append(txt)
                for tbl in page.extract_tables() or []:
                    cleaned = [
                        [re.sub(r"\s+", " ", str(c or "")).strip() for c in r]
                        for r in tbl
                        if any(c is not None and str(c).strip() != "" for c in r)
                    ]
                    if len(cleaned) < 2:
                        continue
                    hdr = _dedupe_headers(cleaned[0])
                    body = cleaned[1:]
                    if merged_hdr == hdr:
                        merged_rows.extend(body)
                    else:
                        if merged_hdr and merged_rows:
                            df_prev = _rows_to_df(merged_hdr, merged_rows)
                            if df_prev.height > 0:
                                raw_dfs.append(df_prev)
                        merged_hdr = hdr
                        merged_rows = list(body)
            if merged_hdr and merged_rows:
                df_last = _rows_to_df(merged_hdr, merged_rows)
                if df_last.height > 0:
                    raw_dfs.append(df_last)

        full_text = "\n\n".join(page_texts)
        doc_warnings: list[str] = []
        if page_count > 0 and len(full_text) < 30 * page_count and not raw_dfs:
            ocr_text = _try_local_ocr_pdf(raw, max_pages=25)
            if ocr_text:
                full_text = ocr_text
                doc_warnings.append(
                    f"Extracted text locally via offline OCR from {min(page_count, 25)} scanned/image page(s) in '{filename}'."
                )
            else:
                warn = (
                    f"Scanned image-only PDF detected for '{filename}' ({page_count} page(s), zero selectable text). "
                    "Install optional OCR extra (`pip install filedashboard-mcp[ocr]`) to extract scanned images."
                )
                doc_warnings.append(warn)
                bundle.warnings.append(warn)

        extracted_names: list[str] = []
        for idx, tbl_df in enumerate(raw_dfs, start=1):
            tname = sanitize_table_name(
                filename if len(raw_dfs) == 1 else f"{Path(filename).stem}_tbl{idx}"
            )
            extracted_names.append(tname)
            bundle.tables.append(
                ParsedTable(
                    table_name=tname,
                    source_file=filename,
                    source_type="pdf_table",
                    df=_scrub_df(tbl_df, shield, filename),
                )
            )

        if full_text.strip() or doc_warnings:
            clean_text = shield.scrub_text(full_text, source_hint=f"{filename}:text")
            bundle.documents.append(
                ParsedDocument(
                    doc_id=sanitize_table_name(filename),
                    source_file=filename,
                    source_type="pdf",
                    page_count=page_count,
                    sections=_split_sections(clean_text),
                    extracted_tables=extracted_names,
                    warnings=doc_warnings,
                )
            )
        return bundle

    if ext == ".docx":
        doc = DocxDocument(io.BytesIO(raw))
        sections: list[str] = []
        current_parts: list[str] = []
        for para in doc.paragraphs:
            t = para.text.strip()
            if not t:
                continue
            clean = shield.scrub_text(t, source_hint=f"{filename}:body")
            style_name = (para.style.name or "").lower() if para.style else ""
            if style_name.startswith("heading"):
                if current_parts:
                    sections.append(" ".join(current_parts))
                    current_parts = []
                current_parts.append(f"{clean}:")
            else:
                current_parts.append(clean)
        if current_parts:
            sections.append(" ".join(current_parts))

        extracted_names = []
        for idx, tbl in enumerate(doc.tables, start=1):
            rows = [[c.text.strip() for c in r.cells] for r in tbl.rows]
            non_empty = [r for r in rows if any(cell for cell in r)]
            if len(non_empty) < 2:
                continue
            hdr = _dedupe_headers(non_empty[0])
            tbl_df = _scrub_df(_rows_to_df(hdr, non_empty[1:]), shield, f"{filename}:table{idx}")
            if tbl_df.height == 0:
                continue
            tname = sanitize_table_name(f"{Path(filename).stem}_tbl{idx}")
            extracted_names.append(tname)
            bundle.tables.append(
                ParsedTable(
                    table_name=tname,
                    source_file=f"{filename} (table {idx})",
                    source_type="docx_table",
                    df=tbl_df,
                )
            )

        bundle.documents.append(
            ParsedDocument(
                doc_id=sanitize_table_name(filename),
                source_file=filename,
                source_type="docx",
                page_count=1,
                sections=sections,
                extracted_tables=extracted_names,
            )
        )
        return bundle

    # Plain text / Markdown
    text = raw.decode("utf-8", errors="replace")
    clean = shield.scrub_text(text, source_hint=f"{filename}:text")
    bundle.documents.append(
        ParsedDocument(
            doc_id=sanitize_table_name(filename),
            source_file=filename,
            source_type=ext.lstrip("."),
            page_count=1,
            sections=_split_sections(clean),
        )
    )
    return bundle


def _try_local_ocr_pdf(raw: bytes, max_pages: int = 25) -> str:
    """Run local CPU OCR via PyMuPDF + RapidOCR when the optional [ocr] extra is installed."""
    try:
        import fitz  # type: ignore[import-not-found]
        from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
    except ImportError:
        return ""

    ocr = RapidOCR()
    pages_out: list[str] = []
    with fitz.open(stream=raw, filetype="pdf") as pdf_doc:
        for idx, page in enumerate(pdf_doc[:max_pages], start=1):
            pix = page.get_pixmap(dpi=150)
            result, _ = ocr(pix.tobytes("png"))
            if not result:
                continue
            lines = [str(item[1]).strip() for item in result if len(item) >= 2 and str(item[1]).strip()]
            if lines:
                pages_out.append(f"Page {idx}: " + " ".join(lines))
    return "\n\n".join(pages_out)


def parse_file_path(path: Path, shield: PiiShield) -> ParsedBundle:
    return parse_file_bytes(path.name, path.read_bytes(), shield)
