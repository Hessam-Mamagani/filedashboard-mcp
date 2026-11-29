import pytest
from fpdf import FPDF

from filedashboard_mcp.engine import WorkspaceEngine, validate_readonly_sql
from filedashboard_mcp.samples import generate_scenario_files


def test_procurement_excel_vs_pdf_reconciliation_and_anomalies():
    eng = WorkspaceEngine(pii_enabled=True)
    title, files = generate_scenario_files("procurement_audit")
    res = eng.ingest_file_bytes(files, reset_workspace=True, title=title)

    assert len(res.tables) == 2
    assert res.pii_summary.total_masked > 100

    snap = eng.snapshot()
    assert snap.reconciliation is not None
    rec = snap.reconciliation
    # 9 items match across messy names ("APEX SERVO-DRIVE 400V Rev2"), 1 dropped, 1 brand new
    assert rec.matched_count == 9
    assert rec.only_left_count == 1
    assert rec.only_right_count == 1
    assert rec.flagged_count >= 4

    # Verify zero raw email/IBAN leaked into mounted DuckDB SQL rows
    sql_res = eng.query_sql('SELECT buyer_email, payout_iban FROM "orders_2025" LIMIT 5')
    assert sql_res.row_count == 5
    for row in sql_res.rows:
        assert "@" not in str(row["buyer_email"])
        assert str(row["buyer_email"]).startswith("[EMAIL_")
        assert str(row["payout_iban"]).startswith("[IBAN_")

    # Verify IsolationForest detects injected price spikes
    assert snap.anomalies is not None
    assert snap.anomalies.anomaly_count >= 3

    # Verify Trend Forecast computed across 2025 monthly orders
    assert snap.trend is not None
    assert len(snap.trend.points) >= 12

    # Verify CSV export works and has no raw PII
    csv_text = eng.export_reconciliation_csv()
    assert "left_key,right_key" in csv_text
    assert "apex-demo.example" not in csv_text


def test_contract_docx_diff_detects_sla_and_liability_shifts():
    eng = WorkspaceEngine(pii_enabled=True)
    title, files = generate_scenario_files("contract_diff")
    eng.ingest_file_bytes(files, reset_workspace=True, title=title)

    snap = eng.snapshot()
    assert snap.document_diff is not None
    dd = snap.document_diff
    assert dd.modified_count >= 4
    assert dd.added_count >= 1
    assert len(dd.numeric_changes) >= 3

    # Embedded Word pricing tables are also extracted and reconciled!
    assert len(snap.tables) == 2
    assert snap.reconciliation is not None
    assert snap.reconciliation.matched_count == 3


def test_expenses_csv_forecast_and_anomalies():
    eng = WorkspaceEngine(pii_enabled=True)
    title, files = generate_scenario_files("expenses_forecast")
    eng.ingest_file_bytes(files, reset_workspace=True, title=title)
    snap = eng.snapshot()

    assert snap.mode == "single_dataset"
    assert snap.anomalies is not None and snap.anomalies.anomaly_count >= 3
    assert snap.trend is not None and snap.trend.slope_pct_per_period > 0


def test_readonly_sql_guard_blocks_mutations_and_fs_escape():
    assert validate_readonly_sql("SELECT 1;").upper() == "SELECT 1"
    for bad in [
        "DROP TABLE orders_2025",
        "DELETE FROM orders_2025",
        "COPY orders_2025 TO 'out.csv'",
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT 1; SELECT 2",
        "PRAGMA version",
    ]:
        with pytest.raises(ValueError):
            validate_readonly_sql(bad)


def test_scanned_empty_pdf_emits_clean_ocr_warning():
    # Generate a blank PDF page with zero text layer to simulate a scanned image PDF
    pdf = FPDF()
    pdf.add_page()
    blank_pdf = bytes(pdf.output())

    eng = WorkspaceEngine(pii_enabled=True)
    res = eng.ingest_file_bytes([("scanned_invoice.pdf", blank_pdf)], reset_workspace=True)
    assert any("Scanned image-only PDF" in w for w in res.warnings)
