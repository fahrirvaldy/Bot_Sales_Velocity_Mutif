#!/usr/bin/env python3
"""Safely patch the local parent workflow export to use compact child workers.

The source export is read locally. The existing Jubelio Login node is snapshotted
and asserted byte-for-byte equivalent in the generated workflow JSON.
"""
import json
import re
import sys
from pathlib import Path

INVENTORY_WORKFLOW_ID = "C8tY0R3Mn5Pq7S9V"
SALES_WORKFLOW_ID = "B7sX9Q2Lm4Np6R8T"

def fail(message):
    raise SystemExit(message)

if len(sys.argv) != 3:
    fail("Usage: python apply_compact_worker_patch.py <parent-export.json> <output-parent.json>")

input_path = Path(sys.argv[1])
output_path = Path(sys.argv[2])
workflow = json.loads(input_path.read_text(encoding="utf-8"))

def node(name):
    for item in workflow.get("nodes", []):
        if item.get("name") == name:
            return item
    fail("Node tidak ditemukan pada export sumber: " + name)

required = [
    "Schedule Trigger",
    "Set Config",
    "HTTP Request - Jubelio Login",
    "Code - Freeze Rolling 30-Day Window",
    "Code - Generate 5-Day Order Windows",
    "Code - Calculate Velocity & DOI",
    "Google Sheets - Clear Old Report",
    "Code - Pass Rows to Sheet Batch",
    "Loop - Sheet Batch (500 Rows)",
    "Google Sheets - Append Batch",
    "Wait - Sheet Rate Limit",
    "Code - Format Telegram Alert",
    "Telegram - Send Critical Stock Alert",
]
for name in required:
    node(name)

auth_node = node("HTTP Request - Jubelio Login")
auth_body = str(auth_node.get("parameters", {}).get("jsonBody", ""))
if (
    re.search(r'"password"\s*:\s*"(?!\{\{)[^"]+"', auth_body, flags=re.IGNORECASE)
    or re.search(r'"email"\s*:\s*"(?!\{\{)[^"]+"', auth_body, flags=re.IGNORECASE)
):
    fail(
        "Login Jubelio masih berisi email/password literal di JSON workflow. "
        "Pindahkan kedua nilai ke mekanisme secret/credential n8n Cloud terlebih dahulu; "
        "patcher menghentikan proses agar rahasia tidak diteruskan ke file output."
    )

config_node = node("Set Config")
config_assignments = config_node.get("parameters", {}).get("assignments", {}).get("assignments", [])
if not any(a.get("name") == "google_summary_sheet_name" for a in config_assignments):
    config_assignments.append({
        "id":"cfg-10",
        "name":"google_summary_sheet_name",
        "value":"Execution_Summary",
        "type":"string",
    })

auth_before = json.dumps(auth_node, sort_keys=True, separators=(",", ":"))

prepare_inventory_code = r"""
const login = $('HTTP Request - Jubelio Login').first().json;
const cfg = $('Set Config').first().json;
if (typeof login.token !== 'string' || !login.token.trim()) {
  throw new Error('Token Jubelio tidak tersedia untuk inventory worker.');
}
const pageSize = Number(cfg.inventory_page_size ?? 200);
if (!Number.isInteger(pageSize) || pageSize < 1 || pageSize > 200) {
  throw new Error('inventory_page_size harus bilangan bulat antara 1 dan 200.');
}
return [{json:{token:login.token,inventory_page_size:pageSize}}];
""".strip()

daily_generator_code = r"""
// Buat window harian berurutan dalam rolling period tepat 30 x 24 jam.
const cfg = $('Code - Freeze Rolling 30-Day Window').first().json;
const login = $('HTTP Request - Jubelio Login').first().json;
const stock = $('Execute Workflow - Compact Inventory Worker').first().json;
const startMs = Date.parse(cfg.window_start_iso);
const endMs = Date.parse(cfg.window_end_iso);
const chunkDays = Number(cfg.order_chunk_days ?? 1);
const DAY_MS = 24 * 60 * 60 * 1000;
const chunkMs = chunkDays * DAY_MS;
const overlapMs = 1000;

if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs - startMs !== 30 * DAY_MS) {
  throw new Error('Rolling period harus tepat 30 x 24 jam.');
}
if (!Number.isInteger(chunkDays) || chunkDays < 1 || chunkDays > 30) {
  throw new Error('order_chunk_days harus bilangan bulat antara 1 dan 30.');
}
if (!login.token || typeof login.token !== 'string') throw new Error('Token Jubelio tidak tersedia.');
if (!stock.stock_by_parent || typeof stock.stock_by_parent !== 'object' ||
    Object.keys(stock.stock_by_parent).length === 0) {
  throw new Error('Ringkasan stok parent tidak tersedia atau kosong.');
}

const windows = [];
let nominalStart = startMs;
let batchIndex = 1;
while (nominalStart < endMs) {
  const nominalEnd = Math.min(nominalStart + chunkMs, endMs);
  const requestStart = batchIndex === 1 ? nominalStart : Math.max(startMs, nominalStart - overlapMs);
  windows.push({json:{
    batch_index:batchIndex++,
    window_start:new Date(requestStart).toISOString(),
    window_end:new Date(nominalEnd).toISOString(),
    nominal_window_start:new Date(nominalStart).toISOString(),
    nominal_window_end:new Date(nominalEnd).toISOString(),
    token:login.token
  }});
  nominalStart = nominalEnd;
}
return windows;
""".strip()

calculate_code = r"""
// Hitung dari ringkasan parent per order yang dikembalikan daily worker.
const config = $('Code - Freeze Rolling 30-Day Window').first().json;
const stockData = $('Execute Workflow - Compact Inventory Worker').first().json;
const dailySummaries = $input.all().map(i => i.json);
const WINDOW_DAYS = 30;
const DAY_MS = 24 * 60 * 60 * 1000;
const OVERLAP_MS = 1000;
const chunkDays = Number(config.order_chunk_days ?? 1);
const chunkMs = chunkDays * DAY_MS;
const expectedWindows = Math.ceil(WINDOW_DAYS / chunkDays);
const doiThreshold = Number(config.doi_critical_threshold ?? 14);

if (!Number.isInteger(chunkDays) || chunkDays < 1 || chunkDays > 30) {
  throw new Error('order_chunk_days tidak valid.');
}
if (!Number.isFinite(doiThreshold) || doiThreshold <= 0) {
  throw new Error('doi_critical_threshold harus berupa angka positif.');
}
if (!stockData || !stockData.stock_by_parent || Number(stockData.inventory_rows_read || 0) === 0) {
  throw new Error('Data inventori belum tervalidasi. Google Sheets tidak dibersihkan.');
}
if (dailySummaries.length !== expectedWindows) {
  throw new Error('Ringkasan daily worker tidak lengkap: diterima ' + dailySummaries.length +
    ' dari ' + expectedWindows + ' window. Google Sheets lama dipertahankan.');
}

const byIndex = new Map();
for (const summary of dailySummaries) {
  const index = Number(summary.batch_index);
  if (!Number.isInteger(index) || index < 1 || index > expectedWindows || byIndex.has(index)) {
    throw new Error('batch_index harian hilang, duplikat, atau di luar rentang.');
  }
  byIndex.set(index, summary);
}
const exactStart = Date.parse(config.window_start_iso);
const exactEnd = Date.parse(config.window_end_iso);
if (!Number.isFinite(exactStart) || !Number.isFinite(exactEnd) ||
    exactEnd - exactStart !== WINDOW_DAYS * DAY_MS) {
  throw new Error('Timestamp rolling window tidak sama dengan 30 x 24 jam.');
}

for (let i = 1; i <= expectedWindows; i++) {
  const summary = byIndex.get(i);
  if (!summary) throw new Error('Ringkasan window ke-' + i + ' tidak ditemukan.');
  const nominalStart = Date.parse(summary.nominal_window_start);
  const nominalEnd = Date.parse(summary.nominal_window_end);
  const requestStart = Date.parse(summary.window_start);
  const requestEnd = Date.parse(summary.window_end);
  const wantedStart = exactStart + (i - 1) * chunkMs;
  const wantedEnd = Math.min(wantedStart + chunkMs, exactEnd);
  const wantedRequestStart = i === 1 ? wantedStart : wantedStart - OVERLAP_MS;
  if (nominalStart !== wantedStart || nominalEnd !== wantedEnd ||
      requestStart !== wantedRequestStart || requestEnd !== wantedEnd) {
    throw new Error('Batas waktu worker ke-' + i + ' tidak sesuai rolling window berurutan.');
  }
  const orders = Array.isArray(summary.orders) ? summary.orders : [];
  if (Number(summary.orders_fetched || 0) !== orders.length) {
    throw new Error('Jumlah order ringkasan tidak sesuai pada window ' + i + '.');
  }
}

const parentMap = new Map();
for (const [id, info] of Object.entries(stockData.stock_by_parent)) {
  const active = Number(info.active_stock);
  if (!Number.isFinite(active) || active < 0) {
    throw new Error('Stok parent tidak valid untuk parent_id ' + id);
  }
  parentMap.set(String(id), {
    parent_id:String(id),
    parent_name:String(info.parent_name || 'Group-' + id),
    active_stock:active,
    total_sold_30d:0
  });
}

const countedOrders = new Map();
let duplicateOrdersAcrossWindows = 0;
let salesLinesCounted = 0;

for (let i = 1; i <= expectedWindows; i++) {
  for (const order of byIndex.get(i).orders) {
    const orderId = String(order.salesorder_id ?? '').trim();
    if (!orderId) throw new Error('Ringkasan order tidak memiliki salesorder_id.');
    const qtyByParent = order.qty_by_parent;
    if (!qtyByParent || typeof qtyByParent !== 'object' || Array.isArray(qtyByParent)) {
      throw new Error('qty_by_parent tidak valid pada sales order ' + orderId);
    }
    const entries = Object.entries(qtyByParent)
      .map(([parentId, qty]) => [String(parentId), Number(qty)])
      .sort((a,b) => a[0].localeCompare(b[0]));
    const lineCount = Number(order.sales_lines_counted ?? entries.length);
    if (!Number.isInteger(lineCount) || lineCount < entries.length) {
      throw new Error('sales_lines_counted tidak valid pada sales order ' + orderId);
    }
    const signature = JSON.stringify({entries,lineCount});

    if (countedOrders.has(orderId)) {
      duplicateOrdersAcrossWindows++;
      if (countedOrders.get(orderId) !== signature) {
        throw new Error('Isi ringkasan order berubah antar-window untuk salesorder_id ' + orderId);
      }
      continue;
    }
    countedOrders.set(orderId, signature);

    for (const [parentId, qty] of entries) {
      if (!Number.isFinite(qty) || qty <= 0) {
        throw new Error('Kuantitas agregat tidak valid untuk order ' + orderId + ', parent ' + parentId);
      }
      const parent = parentMap.get(parentId);
      if (!parent) {
        throw new Error('Parent produk ' + parentId + ' dari sales order ' + orderId +
          ' tidak ditemukan pada inventori tervalidasi. Google Sheets lama dipertahankan.');
      }
      parent.total_sold_30d += qty;
    }

    salesLinesCounted += lineCount;
  }
}

const output = [];
for (const p of parentMap.values()) {
  const exactVelocity = p.total_sold_30d / WINDOW_DAYS;
  const velocity = Number(exactVelocity.toFixed(2));
  const exactDoi = exactVelocity === 0 ? 999 : p.active_stock / exactVelocity;
  const doi = exactVelocity === 0 ? 999 : Number(exactDoi.toFixed(2));
  const status = exactVelocity === 0 ? 'DEAD_STOCK' : exactDoi <= doiThreshold ? 'KRITIS' : 'AMAN';
  output.push({json:{
    updated_at:config.execution_timestamp + ' WIB',
    parent_id:p.parent_id,
    parent_name:p.parent_name,
    total_sold_30d:p.total_sold_30d,
    sales_velocity_per_day:velocity,
    active_stock:p.active_stock,
    inventory_item_count:Number(stockData.stock_by_parent[p.parent_id]?.inventory_item_count || 0),
    days_of_inventory:doi,
    status_stok:status
  }});
}
if (output.length === 0) throw new Error('Tidak ada hasil kalkulasi. Google Sheets lama dipertahankan.');
output.sort((a,b) =>
  a.json.days_of_inventory - b.json.days_of_inventory ||
  b.json.sales_velocity_per_day - a.json.sales_velocity_per_day
);
return output;
""".strip()

remove_names = {
    "HTTP Request - Fetch Active Stock",
    "Code - Prune & Aggregate Stock",
    "Loop - Order Date Windows",
    "HTTP Request - Fetch Sales Orders (Window)",
    "Code - Prune Window Orders",
    "Wait - Order Rate Limit",
    "IF - Has Shipped Order",
    "HTTP Request - Fetch Sales Order Detail",
    "Code - Aggregate Shipped Order Details",
    "Code - Empty Order Batch",
}
workflow["nodes"] = [n for n in workflow["nodes"] if n["name"] not in remove_names]

generator = node("Code - Generate 5-Day Order Windows")
generator["name"] = "Code - Generate Daily Order Windows"
generator["parameters"] = {"mode":"runOnceForAllItems","jsCode":daily_generator_code}
generator["position"] = [1104,208]

pass_rows = node("Code - Pass Rows to Sheet Batch")
pass_rows["parameters"] = {
    "mode":"runOnceForAllItems",
    "jsCode": "return $('Code - Calculate Velocity & DOI').all();"
}

calculator = node("Code - Calculate Velocity & DOI")
calculator["parameters"] = {"mode":"runOnceForAllItems","jsCode":calculate_code}
calculator["position"] = [1600,144]

telegram_formatter = node("Code - Format Telegram Alert")
telegram_code = telegram_formatter.get("parameters", {}).get("jsCode", "")
telegram_code = telegram_code.replace(
    "const allProducts = $input.all().map(i => i.json);",
    """const allProducts = $('Code - Calculate Velocity & DOI').all().map(i => i.json);
const runSummary = $('Code - Build Execution Summary').first().json;
"""
)
telegram_code = telegram_code.replace("const first = allProducts[0] || {};", "")
for old, new in [
    ("first.orders_counted", "runSummary.orders_counted"),
    ("first.inventory_rows_read", "runSummary.inventory_rows_read"),
    ("first.inventory_pages_read", "runSummary.inventory_pages_read"),
    ("first.sales_lines_counted", "runSummary.sales_lines_counted"),
]:
    telegram_code = telegram_code.replace(old, new)
old_label = "<b>Top ${top20.length} Paling Cepat Habis:</b>"
new_label = "<b>Top ${top20.length} Prioritas Restock (DOI terendah):</b>"
if old_label not in telegram_code:
    fail("Label lama daftar prioritas Telegram tidak ditemukan; format tidak diubah.")
telegram_code = telegram_code.replace(
    old_label,
    new_label + "\n<i>Diurutkan dari DOI terendah, bukan velocity tertinggi.</i>"
)
if "runSummary.orders_counted" not in telegram_code:
    fail("Telegram formatter tidak berhasil dipindahkan ke execution summary.")
telegram_formatter["parameters"]["jsCode"] = telegram_code

workflow["nodes"].extend([
    {
        "id":"9a0b1c2d-1234-4abc-8def-123456789abc",
        "name":"Code - Prepare Inventory Worker Input",
        "type":"n8n-nodes-base.code",
        "typeVersion":2,
        "position":[640,208],
        "parameters":{"mode":"runOnceForAllItems","jsCode":prepare_inventory_code},
    },
    {
        "id":"0b1c2d3e-2345-4bcd-8ef0-23456789abcd",
        "name":"Execute Workflow - Compact Inventory Worker",
        "type":"n8n-nodes-base.executeWorkflow",
        "typeVersion":1.2,
        "position":[864,208],
        "parameters":{
            "source":"database",
            "workflowId":{
                "__rl":True,"value":INVENTORY_WORKFLOW_ID,"mode":"list",
                "cachedResultName":"Jubelio Inventory Compact Worker",
            },
            "mode":"once",
            "options":{"waitForSubWorkflow":True},
        },
    },
    {
        "id":"0a1b2c3d-aaaa-4bbb-8ccc-aaaaaaaaaaaa",
        "name":"Execute Workflow - Daily Sales Worker",
        "type":"n8n-nodes-base.executeWorkflow",
        "typeVersion":1.2,
        "position":[1360,208],
        "parameters":{
            "source":"database",
            "workflowId":{
                "__rl":True,"value":SALES_WORKFLOW_ID,"mode":"list",
                "cachedResultName":"Jubelio Sales Detail Compact Worker",
            },
            "mode":"each",
            "options":{"waitForSubWorkflow":True},
        },
    },
])

summary_builder_code = """
const config = $('Code - Freeze Rolling 30-Day Window').first().json;
const stock = $('Execute Workflow - Compact Inventory Worker').first().json;
const products = $('Code - Calculate Velocity & DOI').all().map(i => i.json);
const daily = $('Execute Workflow - Daily Sales Worker').all().map(i => i.json);
const expectedWindows = Math.ceil(30 / Number(config.order_chunk_days ?? 1));
if (daily.length !== expectedWindows) {
  throw new Error('Execution summary menerima ' + daily.length + ' window, ekspektasi ' + expectedWindows + '.');
}
const byOrder = new Map();
let duplicateOrders = 0;
let salesLines = 0;
for (const window of daily) {
  if (!Array.isArray(window.orders)) throw new Error('Daily worker tidak mengembalikan orders[].');
  for (const order of window.orders) {
    const id = String(order.salesorder_id ?? '').trim();
    if (!id) throw new Error('Daily worker mengembalikan order tanpa salesorder_id.');
    const entries = Object.entries(order.qty_by_parent || {})
      .map(([parent, qty]) => [String(parent), Number(qty)])
      .sort((a,b) => a[0].localeCompare(b[0]));
    const lineCount = Number(order.sales_lines_counted);
    if (!Number.isInteger(lineCount) || lineCount < 1) {
      throw new Error('sales_lines_counted invalid pada order ' + id + '.');
    }
    const signature = JSON.stringify({entries, lineCount});
    if (byOrder.has(id)) {
      duplicateOrders++;
      if (byOrder.get(id).signature !== signature) {
        throw new Error('Isi order berubah antar-window: ' + id + '.');
      }
      continue;
    }
    byOrder.set(id, {signature, lineCount});
    salesLines += lineCount;
  }
}
const count = status => products.filter(p => p.status_stok === status).length;
const totalUnits = products.reduce((sum,p) => sum + Number(p.total_sold_30d || 0), 0);
return [{json:{
  record_type:'EXECUTION_SUMMARY',
  updated_at:config.execution_timestamp + ' WIB',
  period_start:config.window_start_iso,
  period_end:config.window_end_iso,
  window_days:30,
  product_parent_count:products.length,
  critical_count:count('KRITIS'),
  safe_count:count('AMAN'),
  dead_stock_count:count('DEAD_STOCK'),
  orders_counted:byOrder.size,
  sales_lines_counted:salesLines,
  inventory_rows_read:Number(stock.inventory_rows_read || 0),
  inventory_pages_read:Number(stock.inventory_pages_read || 0),
  inventory_parent_count:Number(stock.total_parents || 0),
  duplicate_orders_across_windows:duplicateOrders,
  unmapped_sales_lines:0,
  parent_mapping_conflicts:0,
  total_units_sold:totalUnits
}}];
""".strip()
workflow["nodes"].append({
    "id":"a1b2c3d4-5555-4666-8777-aaaaaaaaaaaa",
    "name":"Code - Build Execution Summary",
    "type":"n8n-nodes-base.code",
    "typeVersion":2,
    "position":[2800,128],
    "parameters":{"mode":"runOnceForAllItems","jsCode":summary_builder_code},
})
clear_summary = json.loads(json.dumps(node("Google Sheets - Clear Old Report")))
clear_summary["id"] = "a1b2c3d4-5555-4666-8777-bbbbbbbbbbbb"
clear_summary["name"] = "Google Sheets - Clear Old Execution Summary"
clear_summary["position"] = [3024,128]
clear_summary["parameters"]["sheetName"] = {
    "__rl":True,
    "value":"={{ $('Set Config').first().json.google_summary_sheet_name }}",
    "mode":"name",
}
append_summary = json.loads(json.dumps(node("Google Sheets - Append Batch")))
append_summary["id"] = "a1b2c3d4-5555-4666-8777-cccccccccccc"
append_summary["name"] = "Google Sheets - Append Execution Summary"
append_summary["position"] = [3248,128]
append_summary["parameters"]["sheetName"] = {
    "__rl":True,
    "value":"={{ $('Set Config').first().json.google_summary_sheet_name }}",
    "mode":"name",
}
workflow["nodes"].extend([clear_summary, append_summary])

workflow["connections"] = {
    "Schedule Trigger":{"main":[[{"node":"Set Config","type":"main","index":0}]]},
    "Set Config":{"main":[[{"node":"Code - Freeze Rolling 30-Day Window","type":"main","index":0}]]},
    "Code - Freeze Rolling 30-Day Window":{"main":[[{"node":"HTTP Request - Jubelio Login","type":"main","index":0}]]},
    "HTTP Request - Jubelio Login":{"main":[[{"node":"Code - Prepare Inventory Worker Input","type":"main","index":0}]]},
    "Code - Prepare Inventory Worker Input":{"main":[[{"node":"Execute Workflow - Compact Inventory Worker","type":"main","index":0}]]},
    "Execute Workflow - Compact Inventory Worker":{"main":[[{"node":"Code - Generate Daily Order Windows","type":"main","index":0}]]},
    "Code - Generate Daily Order Windows":{"main":[[{"node":"Execute Workflow - Daily Sales Worker","type":"main","index":0}]]},
    "Execute Workflow - Daily Sales Worker":{"main":[[{"node":"Code - Calculate Velocity & DOI","type":"main","index":0}]]},
    "Code - Calculate Velocity & DOI":{"main":[[{"node":"Google Sheets - Clear Old Report","type":"main","index":0}]]},
    "Google Sheets - Clear Old Report":{"main":[[{"node":"Code - Pass Rows to Sheet Batch","type":"main","index":0}]]},
    "Code - Pass Rows to Sheet Batch":{"main":[[{"node":"Loop - Sheet Batch (500 Rows)","type":"main","index":0}]]},
    "Loop - Sheet Batch (500 Rows)":{"main":[
        [{"node":"Code - Build Execution Summary","type":"main","index":0}],
        [{"node":"Google Sheets - Append Batch","type":"main","index":0}],
    ]},
    "Google Sheets - Append Batch":{"main":[[{"node":"Wait - Sheet Rate Limit","type":"main","index":0}]]},
    "Wait - Sheet Rate Limit":{"main":[[{"node":"Loop - Sheet Batch (500 Rows)","type":"main","index":0}]]},
    "Code - Build Execution Summary":{"main":[[{"node":"Google Sheets - Clear Old Execution Summary","type":"main","index":0}]]},
    "Google Sheets - Clear Old Execution Summary":{"main":[[{"node":"Google Sheets - Append Execution Summary","type":"main","index":0}]]},
    "Google Sheets - Append Execution Summary":{"main":[[{"node":"Code - Format Telegram Alert","type":"main","index":0}]]},
    "Code - Format Telegram Alert":{"main":[[{"node":"Telegram - Send Critical Stock Alert","type":"main","index":0}]]},
}

for summary_node_name in ["Google Sheets - Clear Old Execution Summary", "Google Sheets - Append Execution Summary"]:
    summary_node = node(summary_node_name)
    summary_node["retryOnFail"] = True
    summary_node["maxTries"] = 3
    summary_node["waitBetweenTries"] = 5000

workflow["active"] = False
workflow.setdefault("settings", {}).update({
    "saveDataSuccessExecution":"none",
    "saveDataErrorExecution":"all",
    "saveManualExecutions":False,
})

auth_after = json.dumps(node("HTTP Request - Jubelio Login"), sort_keys=True, separators=(",", ":"))
if auth_before != auth_after:
    fail("Node autentikasi berubah; file output tidak ditulis.")

node_names = {n["name"] for n in workflow["nodes"]}
for source, output in workflow["connections"].items():
    if source not in node_names:
        fail("Connection source tidak ditemukan: " + source)
    for branches in output.values():
        for branch in branches or []:
            for edge in branch or []:
                if edge["node"] not in node_names:
                    fail("Connection target tidak ditemukan: " + edge["node"])

output_path.write_text(json.dumps(workflow, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("Patched parent workflow written to: " + str(output_path))
print("Jubelio Login node preserved exactly.")
print("Parent workflow remains inactive.")
print("Import the two child workflows first, then import the patched parent.")
