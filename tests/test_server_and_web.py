from fastapi.testclient import TestClient

from filedashboard_mcp import server
from filedashboard_mcp.web import app


def test_mcp_tools_and_sep1865_resource():
    html = server.dashboard_app_html()
    assert "FileDashboard MCP" in html
    assert "ui/initialize" in html

    res = server.open_file_dashboard(scenario="procurement_audit")
    assert res.structured_content is not None
    assert res.structured_content["mode"] == "reconciliation"
    assert res.structured_content["pii_summary"]["total_masked"] > 0

    sql_res = server.query_workspace_sql('SELECT COUNT(*) AS n FROM "orders_2025"')
    assert sql_res.structured_content is not None
    assert sql_res.structured_content["sqlResult"]["rows"][0]["n"] == 180

    doc_res = server.open_file_dashboard(scenario="contract_diff")
    assert doc_res.structured_content is not None
    assert doc_res.structured_content["document_diff"] is not None


def test_fastapi_web_endpoints_and_file_upload():
    client = TestClient(app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "FileDashboard MCP" in r_home.text

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_snap = client.get("/api/snapshot")
    assert r_snap.status_code == 200
    assert len(r_snap.json()["tables"]) >= 1

    # Upload custom CSV + JSON files via multipart API
    csv_bytes = (
        b"sku,item_name,price_eur,contact\n"
        b"A1,Servo Motor 400V,1000,ops@test-client.example\n"
        b"A2,Safety Switch,250,ops@test-client.example\n"
    )
    json_bytes = (
        b'[{"sku":"A1","item_name":"SERVO MOTOR 400V Rev2","price_eur":1250},'
        b'{"sku":"A2","item_name":"Safety Switch","price_eur":255}]'
    )
    r_up = client.post(
        "/api/upload",
        files=[
            ("files", ("base.csv", csv_bytes, "text/csv")),
            ("files", ("quote.json", json_bytes, "application/json")),
        ],
        data={"reset": "true"},
    )
    assert r_up.status_code == 200
    up_data = r_up.json()
    assert len(up_data["tables"]) == 2
    assert up_data["pii_summary"]["total_masked"] == 2
    assert up_data["reconciliation"]["flagged_count"] == 1

    # Read-only SQL guard via API returns HTTP 400 on write attempt
    r_bad_sql = client.post("/api/sql", json={"sql": "DROP TABLE base"})
    assert r_bad_sql.status_code == 400

    # Export reconciliation CSV
    r_csv = client.get("/api/export/reconciliation.csv")
    assert r_csv.status_code == 200
    assert "Servo Motor 400V" in r_csv.text
