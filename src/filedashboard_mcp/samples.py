from __future__ import annotations

import csv
import io
import random
from datetime import date, timedelta

import openpyxl
from docx import Document as DocxDocument
from fpdf import FPDF

SCENARIOS = {
    "procurement_audit": {
        "title": "Procurement Audit — 2025 Excel Orders vs. 2026 PDF Supplier Quote",
        "description": (
            "Cross-joins a 180-row Excel order log (with synthetic GDPR PII & 5 ML price outliers) "
            "directly against a real multi-column PDF supplier quote with fuzzy item names."
        ),
    },
    "contract_diff": {
        "title": "Contract Audit — SaaS Agreement v1.docx vs. v2.docx",
        "description": (
            "Compares two Word contracts side-by-side, extracting embedded pricing tables, "
            "masking personal contact PII, and surfacing hidden SLA, notice, and liability cap shifts."
        ),
    },
    "expenses_forecast": {
        "title": "Operations Spend — 12-Month CSV Trend Forecast & IsolationForest Anomalies",
        "description": (
            "Profiles 240 cloud & operations expense records, masks corporate IBANs/emails, "
            "detects abnormal spend spikes, and forecasts the next 3 months with 95% confidence bands."
        ),
    },
}

_CATALOG = [
    ("SKU-101", "Apex Servo Drive 400V", "Apex Motion GmbH", 1200.0),
    ("SKU-102", "Nordic PLC Gateway IP67", "Nordic Controls Ltd", 680.0),
    ("SKU-103", "Helios Optical Sensor 2m", "Helios Photonics AG", 95.0),
    ("SKU-104", "Vortex Power Supply 24V 10A", "Vortex Power Systems", 210.0),
    ("SKU-105", "Titan Industrial Switch 8-Port", "Titan Network Inc", 430.0),
    ("SKU-106", "Kinetix Encoder Cable 10m", "Kinetix Cables GmbH", 64.0),
    ("SKU-107", "Vertex Panel HMI 10-inch", "Vertex Automation Ltd", 940.0),
    ("SKU-108", "Orion Thermal Relay Module", "Orion Electrics BV", 145.0),
    ("SKU-109", "Stratos Aluminum Enclosure IP65", "Stratos Enclosures A.S.", 310.0),
    ("SKU-110", "Pulse Smart Energy Meter", "Pulse Metering GmbH", 275.0),
]

_QUOTE_2026_ITEMS = [
    ("SKU-101", "APEX SERVO-DRIVE 400V Rev2", 1495.0, "3 wks"),   # +24.6% FLAGGED
    ("SKU-102", "Nordic PLC Gateway (IP67)", 695.0, "2 wks"),     # +2.2% OK
    ("SKU-103", "Helios Optical Sensor 2m v2", 86.0, "1 wk"),     # -9.5% FLAGGED (savings)
    ("SKU-104", "Vortex Power Supply 24V 10A", 252.0, "2 wks"),   # +20.0% FLAGGED
    ("SKU-105", "Titan Industrial Switch 8P", 445.0, "4 wks"),    # +3.5% OK
    ("SKU-106", "Kinetix Encoder Cable 10m", 66.0, "1 wk"),       # +3.1% OK
    ("SKU-107", "Vertex Panel HMI 10 inch", 1110.0, "5 wks"),     # +18.1% FLAGGED
    ("SKU-108", "Orion Thermal Relay Module", 148.0, "2 wks"),    # +2.1% OK
    ("SKU-109", "Stratos Aluminum Enclosure IP65", 318.0, "3 wks"),  # +2.6% OK
    # SKU-110 intentionally omitted -> shows up as only_in_left (dropped from 2026 quote)
    ("SKU-111", "Zenith Edge IoT Logger Pro", 590.0, "2 wks"),    # Brand new item -> only_in_right
]

_BUYER_EMAILS = [
    "lena.weber@apex-demo.example",
    "mert.kaya@nordic-demo.example",
    "claire.dubois@helios-demo.example",
]
_IBANS = [
    "DE89 3704 0044 0532 0130 00",
    "TR33 0006 1005 1978 6457 8413 26",
    "NL91 ABNA 0417 1643 00",
]


def _build_orders_xlsx() -> bytes:
    rng = random.Random(42)
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Orders2025"
    ws.append(
        [
            "order_id",
            "order_date",
            "item_name",
            "supplier",
            "qty",
            "unit_price_eur",
            "total_eur",
            "buyer_email",
            "payout_iban",
        ]
    )

    start = date(2025, 1, 5)
    anomaly_indices = {22, 67, 114, 148, 169}
    for i in range(180):
        _, item_name, supplier, base_price = _CATALOG[i % len(_CATALOG)]
        d = start + timedelta(days=int(i * 2.0))
        qty = rng.randint(2, 18)
        price = round(base_price * rng.uniform(0.97, 1.03), 2)
        if i in anomaly_indices:
            price = round(base_price * rng.uniform(3.4, 5.2), 2)
        total = round(price * qty, 2)
        ws.append(
            [
                f"ORD-2025-{1001 + i}",
                d.isoformat(),
                item_name,
                supplier,
                qty,
                price,
                total,
                _BUYER_EMAILS[i % len(_BUYER_EMAILS)],
                _IBANS[i % len(_IBANS)],
            ]
        )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_supplier_quote_pdf() -> bytes:
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 10, "APEX INDUSTRIAL SUPPLY - 2026 ANNUAL PRICE QUOTE", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9)
    pdf.cell(
        0,
        6,
        "Quote Ref: QT-2026-884 | Account Rep: sales.desk@apex-demo.example | Phone: +49 89 4120 7788",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.cell(
        0,
        6,
        "Settlement IBAN: DE89 3704 0044 0532 0130 00 | Valid Through: 2026-12-31",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(4)

    # Render bordered structured grid so pdfplumber extracts exact rows cleanly
    col_widths = [24, 96, 36, 30]
    headers = ["SKU", "Item Description", "Quoted Price EUR", "Lead Time"]
    pdf.set_font("Helvetica", "B", 9)
    for w, h in zip(col_widths, headers, strict=True):
        pdf.cell(w, 8, h, border=1, align="L")
    pdf.ln()

    pdf.set_font("Helvetica", "", 9)
    for sku, desc, price, lead in _QUOTE_2026_ITEMS:
        pdf.cell(col_widths[0], 7, sku, border=1)
        pdf.cell(col_widths[1], 7, desc, border=1)
        pdf.cell(col_widths[2], 7, f"EUR {price:,.2f}", border=1, align="R")
        pdf.cell(col_widths[3], 7, lead, border=1, align="C")
        pdf.ln()

    pdf.ln(5)
    pdf.set_font("Helvetica", "I", 8)
    pdf.multi_cell(
        0,
        5,
        "Terms: Prices exclude VAT. Expedited delivery surcharge of 12% applies for orders below EUR 5,000.",
    )
    return bytes(pdf.output())


def _build_contract_docx(version: int) -> bytes:
    doc = DocxDocument()
    doc.add_heading(f"Enterprise Cloud SaaS Agreement (v{version}.0)", level=1)

    if version == 1:
        clauses = [
            (
                "1. Service Level & Uptime",
                "Provider guarantees 99.9% monthly platform uptime measured across EU production clusters. "
                "Service credits of 10% apply if availability falls below target.",
            ),
            (
                "2. Termination & Notice Period",
                "Either party may terminate this agreement for convenience with 30 calendar days written notice. "
                "No automatic renewal uplift applies during the initial 24 months.",
            ),
            (
                "3. Data Residency & Privacy",
                "All customer data shall remain strictly within Frankfurt (eu-central-1) data centers "
                "under GDPR compliance. Contact privacy@apex-demo.example or +49 89 4120 7788.",
            ),
            (
                "4. Limitation of Liability",
                "Aggregate liability for either party shall not exceed EUR 50,000 or 12 months of paid fees.",
            ),
            (
                "5. Billing Details",
                "Invoices are due within 30 days to IBAN DE89 3704 0044 0532 0130 00.",
            ),
        ]
        tiers = [
            ("Starter Plan", "10 seats", "EUR 490"),
            ("Business Plan", "50 seats", "EUR 1,850"),
            ("Enterprise Plan", "250 seats", "EUR 4,900"),
        ]
    else:
        clauses = [
            (
                "1. Service Level & Uptime",
                "Provider targets 99.5% monthly platform uptime measured across global production clusters. "
                "Service credits of 5% apply only after 8 consecutive hours of outage.",
            ),
            (
                "2. Termination & Notice Period",
                "Customer must provide 90 calendar days written notice prior to renewal. "
                "Annual renewals include an automatic 12% price indexation uplift.",
            ),
            (
                "3. Data Residency & Privacy",
                "Customer data may be replicated between Frankfurt (eu-central-1) and US East (us-east-1) "
                "for disaster recovery. Contact legal.ops@apex-demo.example or +49 89 4120 7788.",
            ),
            (
                "4. Limitation of Liability",
                "Aggregate liability for Provider shall not exceed EUR 15,000 or 3 months of paid fees.",
            ),
            (
                "5. Billing Details",
                "Invoices are due within 14 days to IBAN DE89 3704 0044 0532 0130 00.",
            ),
            (
                "6. AI Telemetry Usage",
                "Provider may collect anonymized workflow metadata to train internal optimization models "
                "unless Customer opts out in writing 30 days prior to renewal.",
            ),
        ]
        tiers = [
            ("Starter Plan", "10 seats", "EUR 590"),
            ("Business Plan", "50 seats", "EUR 2,290"),
            ("Enterprise Plan", "250 seats", "EUR 5,950"),
        ]

    for heading, body in clauses:
        doc.add_heading(heading, level=2)
        doc.add_paragraph(body)

    table = doc.add_table(rows=1, cols=3)
    hdr_cells = table.rows[0].cells
    hdr_cells[0].text = "Plan Tier"
    hdr_cells[1].text = "Included Capacity"
    hdr_cells[2].text = "Monthly Fee EUR"
    for tier, cap, fee in tiers:
        row_cells = table.add_row().cells
        row_cells[0].text = tier
        row_cells[1].text = cap
        row_cells[2].text = fee

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _build_expenses_csv() -> bytes:
    rng = random.Random(99)
    categories = [
        ("Cloud Compute", 4200.0),
        ("Database & Storage", 2100.0),
        ("Observability & Logs", 950.0),
        ("API & LLM Tokens", 1350.0),
        ("CI/CD & DevTools", 680.0),
    ]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["expense_id", "expense_date", "category", "cost_center", "amount_eur", "owner_email", "vendor_iban"])
    spike_indices = {35, 92, 140, 188, 215}

    start = date(2025, 1, 2)
    for idx in range(240):
        cat, base = categories[idx % len(categories)]
        d = start + timedelta(days=int(idx * 1.5))
        month_growth = 1.0 + (d.month - 1) * 0.032
        amount = round(base * month_growth * rng.uniform(0.92, 1.09), 2)
        if idx in spike_indices:
            amount = round(amount * rng.uniform(3.8, 5.4), 2)
        writer.writerow(
            [
                f"EXP-{2001 + idx}",
                d.isoformat(),
                cat,
                f"CC-{(idx % 4) + 1:02d}",
                amount,
                _BUYER_EMAILS[idx % len(_BUYER_EMAILS)],
                _IBANS[idx % len(_IBANS)],
            ]
        )
    return buf.getvalue().encode("utf-8")


def generate_scenario_files(scenario: str = "procurement_audit") -> tuple[str, list[tuple[str, bytes]]]:
    if scenario == "procurement_audit":
        return SCENARIOS[scenario]["title"], [
            ("orders_2025.xlsx", _build_orders_xlsx()),
            ("supplier_quote_2026.pdf", _build_supplier_quote_pdf()),
        ]
    if scenario == "contract_diff":
        return SCENARIOS[scenario]["title"], [
            ("saas_agreement_v1.docx", _build_contract_docx(1)),
            ("saas_agreement_v2.docx", _build_contract_docx(2)),
        ]
    if scenario == "expenses_forecast":
        return SCENARIOS[scenario]["title"], [
            ("cloud_expenses_2025.csv", _build_expenses_csv()),
        ]
    raise ValueError(f"Unknown scenario '{scenario}'. Valid options: {', '.join(SCENARIOS)}")
