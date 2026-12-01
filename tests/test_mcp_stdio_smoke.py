"""End-to-end MCP stdio JSON-RPC smoke test verifying SEP-1865 UI & ToolAnnotations."""

from __future__ import annotations

import base64
import json
import subprocess
import sys


def _run_stdio_session(messages: list[dict]) -> list[dict]:
    proc = subprocess.Popen(
        [sys.executable, "-m", "filedashboard_mcp.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None and proc.stdout is not None
    responses: list[dict] = []
    expected_ids = {m["id"] for m in messages if "id" in m}

    for msg in messages:
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()

    while len(responses) < len(expected_ids):
        line = proc.stdout.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        parsed = json.loads(line)
        if parsed.get("id") in expected_ids:
            responses.append(parsed)

    proc.stdin.close()
    proc.wait(timeout=15)
    return responses


def test_mcp_stdio_handshake_resources_annotations_and_default_call():
    responses = _run_stdio_session(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-smoke", "version": "1.0.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resources/read",
                "params": {"uri": "ui://filedashboard/dashboard.html"},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "open_file_dashboard", "arguments": {}},
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "app_ingest_files",
                    "arguments": {
                        "files": [
                            {
                                "name": "uploaded_orders.csv",
                                "content_base64": base64.b64encode(
                                    b"item,contact,amount\nValve A,alice@example.com,1200\nValve B,bob@example.com,1850\n"
                                ).decode("ascii"),
                            }
                        ],
                        "reset_workspace": True,
                    },
                },
            },
        ]
    )
    by_id = {r["id"]: r for r in responses}
    assert set(by_id.keys()) == {1, 2, 3, 4, 5, 6}

    # 1. Server info
    assert by_id[1]["result"]["serverInfo"]["name"] == "filedashboard-mcp"

    # 2. Tools, SEP-1865 entrypoints, and ToolAnnotations
    tools = {t["name"]: t for t in by_id[2]["result"]["tools"]}
    model_tools = [
        "open_file_dashboard",
        "ingest_workspace_files",
        "reconcile_cross_files",
        "detect_data_anomalies",
        "query_workspace_sql",
        "compare_documents",
    ]
    for name in model_tools:
        assert name in tools
        ann = tools[name].get("annotations") or {}
        assert ann.get("readOnlyHint") is True
        assert ann.get("destructiveHint") is False
        assert ann.get("openWorldHint") is False
        props = (tools[name].get("inputSchema") or {}).get("properties") or {}
        for param_name, param_schema in props.items():
            assert param_schema.get("description"), f"Missing description on {name}.{param_name}"

    entrypoints = (
        tools["open_file_dashboard"].get("_meta", {})
        .get("com.google.antigravity/ui", {})
        .get("entrypoints", [])
    )
    assert {e["type"] for e in entrypoints} == {"aux_pane", "global"}

    # 3. SEP-1865 resource MIME type
    resources = by_id[3]["result"]["resources"]
    ui_res = next(r for r in resources if r["uri"] == "ui://filedashboard/dashboard.html")
    assert ui_res["mimeType"] == "text/html;profile=mcp-app"

    # 4. Resource HTML content readable & supports direct MCP upload
    contents = by_id[4]["result"]["contents"]
    assert contents and "FileDashboard" in contents[0]["text"]
    assert "app_ingest_files" in contents[0]["text"]

    # 5. Default {} call returns clean structured snapshot
    call_res = by_id[5]["result"]
    assert not call_res.get("isError")
    sc = call_res["structuredContent"]
    assert sc["mode"] == "reconciliation"
    assert sc["pii_summary"]["total_masked"] > 0

    # 6. Direct MCP App file upload (base64 -> local DuckDB + PII masking)
    up_res = by_id[6]["result"]
    assert not up_res.get("isError")
    up_sc = up_res["structuredContent"]
    assert up_sc["isSample"] is False
    assert any(tb["source_file"] == "uploaded_orders.csv" for tb in up_sc["tables"])
    assert up_sc["pii_summary"]["total_masked"] >= 2
