#!/usr/bin/env python3
"""Static validation for the compact Jubelio n8n workflow package.

This does not call Jubelio, n8n Cloud, Google Sheets, or Telegram.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "Jubelio Inventory Compact Worker (Child).json"
SALES = ROOT / "Jubelio Sales Detail Compact Worker (Child).json"
PARENT = ROOT / "Jubelio Sales Velocity & DOI Monitor (Production v2 - Parent Product).json"
PATCHER = ROOT / "scripts" / "apply_compact_worker_patch.py"


def fail(message):
    raise SystemExit("FAIL: " + message)


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        fail(f"Invalid JSON in {path.name}: {exc}")


def validate_connections(workflow, label):
    names = {node.get("name") for node in workflow.get("nodes", [])}
    if len(names) != len(workflow.get("nodes", [])):
        fail(f"{label}: duplicate or missing node names")
    for source, outputs in workflow.get("connections", {}).items():
        if source not in names:
            fail(f"{label}: connection source not found: {source}")
        for branches in outputs.values():
            for branch in branches or []:
                for edge in branch or []:
                    if edge.get("node") not in names:
                        fail(f"{label}: connection target not found: {edge.get('node')}")


def validate_js(workflow, label):
    for node in workflow.get("nodes", []):
        code = node.get("parameters", {}).get("jsCode")
        if not code:
            continue
        wrapped = "function __n8n_node_code__() {\n" + code + "\n}\n"
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as handle:
            handle.write(wrapped)
            temp_path = Path(handle.name)
        try:
            result = subprocess.run(
                ["node", "--check", str(temp_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                fail(f"{label}/{node.get('name')}: JavaScript syntax error: {result.stderr.strip()}")
        finally:
            temp_path.unlink(missing_ok=True)


def validate():
    inventory = load_json(INVENTORY)
    sales = load_json(SALES)
    parent_source = load_json(PARENT)

    validate_connections(inventory, "Inventory Worker")
    validate_connections(sales, "Sales Worker")
    validate_js(inventory, "Inventory Worker")
    validate_js(sales, "Sales Worker")

    inventory_names = {node.get("name") for node in inventory.get("nodes", [])}
    sales_names = {node.get("name") for node in sales.get("nodes", [])}
    if "Code - Aggregate All-Warehouse Stock" not in inventory_names:
        fail("Inventory Worker aggregate node is missing")
    if "Code - Compact Order Lines" not in sales_names:
        fail("Sales Worker compact order-line node is missing")
    if "Code - Aggregate Parent Quantities" in sales_names:
        fail("Obsolete parent aggregation node remains in Sales Worker")

    inventory_code = next(node for node in inventory["nodes"] if node["name"] == "Code - Aggregate All-Warehouse Stock")["parameters"]["jsCode"]
    sales_code = next(node for node in sales["nodes"] if node["name"] == "Code - Compact Order Lines")["parameters"]["jsCode"]
    if "item_id_to_parent:itemIdToParent" not in inventory_code or "sku_to_parent:skuToParent" not in inventory_code:
        fail("Inventory Worker does not return both item and SKU parent lookup maps")
    if "item_group_id:groupId" not in sales_code or "qty_in_base" not in sales_code or "orders" not in sales_code:
        fail("Sales Worker does not preserve compact line-level mapping fields and base quantity")

    subprocess.run([sys.executable, "-m", "py_compile", str(PATCHER)], check=True)
    with tempfile.TemporaryDirectory() as tmp:
        generated = Path(tmp) / "parent-compact-test.json"
        result = subprocess.run(
            [sys.executable, str(PATCHER), str(PARENT), str(generated)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            fail("Parent patcher failed: " + result.stderr.strip())
        parent_generated = load_json(generated)
        validate_connections(parent_generated, "Generated Parent")
        validate_js(parent_generated, "Generated Parent")

        original_login = next(node for node in parent_source["nodes"] if node.get("name") == "HTTP Request - Jubelio Login")
        generated_login = next(node for node in parent_generated["nodes"] if node.get("name") == "HTTP Request - Jubelio Login")
        if original_login != generated_login:
            fail("Jubelio login node was modified by the patcher")

        generated_names = {node.get("name") for node in parent_generated.get("nodes", [])}
        required = {
            "Execute Workflow - Compact Inventory Worker",
            "Execute Workflow - Daily Sales Worker",
            "Code - Calculate Velocity & DOI",
            "Code - Build Execution Summary",
            "Code - Pass Execution Summary",
            "Google Sheets - Clear Old Execution Summary",
            "Google Sheets - Append Execution Summary",
        }
        missing = sorted(required - generated_names)
        if missing:
            fail("Generated Parent missing required nodes: " + ", ".join(missing))
        if parent_generated.get("active") is not False:
            fail("Generated Parent must remain inactive")

        config = next(node for node in parent_generated["nodes"] if node.get("name") == "Set Config")
        assignments = config.get("parameters", {}).get("assignments", {}).get("assignments", [])
        if not any(item.get("name") == "google_sheet_summary_name" and item.get("value") == "Execution_Summary" for item in assignments):
            fail("Generated Parent is missing Execution_Summary configuration")

    print("PASS: workflow JSON, node connections, embedded JavaScript, patcher syntax, auth-node preservation, and generated-parent wiring.")
    print("NOTE: This is static/synthetic validation only; no live API, n8n, Sheets, or Telegram call was made.")


if __name__ == "__main__":
    validate()
