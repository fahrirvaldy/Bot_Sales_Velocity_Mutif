#!/usr/bin/env python3
"""Safely patch the local parent workflow export to use compact child workers.

The source export is read locally. The existing Jubelio Login node is snapshotted
and asserted byte-for-byte equivalent in the generated workflow JSON.
"""
import copy
import json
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

auth_before = json.dumps(node("HTTP Request - Jubelio Login"), sort_keys=True, separators=(",", ":"))
config_node = node("Set Config")
config_assignments = config_node["parameters"]["assignments"]["assignments"]
if not any(item.get("name") == "google_sheet_summary_name" for item in config_assignments):
    config_assignments.append({
        "id":"cfg-summary-1",
        "name":"google_sheet_summary_name",
        "value":"Execution_Summary",
        "type":"string",
    })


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
// Hitung velocity dan DOI, dengan validasi silang ID/SKU/group terhadap inventori lengkap.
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

if (!Number.isInteger(chunkDays) || chunkDays < 1 || chunkDays > 30) throw new Error('order_chunk_days tidak valid.');
if (!Number.isFinite(doiThreshold) || doiThreshold <= 0) throw new Error('doi_critical_threshold harus berupa angka positif.');
if (!stockData?.stock_by_parent || Number(stockData.inventory_rows_read || 0) === 0) throw new Error('Data inventori belum tervalidasi. Google Sheets tidak dibersihkan.');

const itemIdToParent = stockData.item_id_to_parent || {};
const skuToParent = stockData.sku_to_parent || {};
if (Object.keys(itemIdToParent).length === 0) throw new Error('Mapping item_id inventori kosong.');
if (Object.keys(skuToParent).length === 0) throw new Error('Mapping item_code inventori kosong.');
if (dailySummaries.length !== expectedWindows) throw new Error('Ringkasan daily worker tidak lengkap: diterima ' + dailySummaries.length + ' dari ' + expectedWindows + ' window.');

const byIndex = new Map();
for (const summary of dailySummaries) {
  const index = Number(summary.batch_index);
  if (!Number.isInteger(index) || index < 1 || index > expectedWindows || byIndex.has(index)) throw new Error('batch_index harian hilang, duplikat, atau di luar rentang.');
  byIndex.set(index, summary);
}
const exactStart = Date.parse(config.window_start_iso);
const exactEnd = Date.parse(config.window_end_iso);
if (!Number.isFinite(exactStart) || !Number.isFinite(exactEnd) || exactEnd - exactStart !== WINDOW_DAYS * DAY_MS) throw new Error('Timestamp rolling window tidak sama dengan 30 x 24 jam.');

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
  if (nominalStart !== wantedStart || nominalEnd !== wantedEnd || requestStart !== wantedRequestStart || requestEnd !== wantedEnd) throw new Error('Batas waktu worker ke-' + i + ' tidak sesuai rolling window berurutan.');
  const orders = Array.isArray(summary.orders) ? summary.orders : [];
  if (Number(summary.orders_fetched || 0) !== orders.length) throw new Error('Jumlah order ringkasan tidak sesuai pada window ' + i + '.');
}

const parentMap = new Map();
for (const [id, info] of Object.entries(stockData.stock_by_parent)) {
  const active = Number(info.active_stock);
  if (!Number.isFinite(active) || active < 0) throw new Error('Stok parent tidak valid untuk parent_id ' + id);
  parentMap.set(String(id), {parent_id:String(id),parent_name:String(info.parent_name || 'Group-' + id),active_stock:active,total_sold_30d:0});
}

const countedOrders = new Map();
let duplicateOrdersAcrossWindows = 0;
let salesLinesCounted = 0;
let unmappedSalesLines = 0;
let parentMappingConflicts = 0;

function canonicalOrderSignature(order) {
  const normalized = (Array.isArray(order.lines) ? order.lines : []).map(line => ({
    item_id:line.item_id == null ? null : String(line.item_id).trim(),
    item_code:line.item_code == null ? null : String(line.item_code).trim().toUpperCase(),
    item_group_id:line.item_group_id == null ? null : String(line.item_group_id).trim(),
    qty:Number(line.qty)
  })).sort((a,b) =>
    String(a.item_id || '').localeCompare(String(b.item_id || '')) ||
    String(a.item_code || '').localeCompare(String(b.item_code || '')) ||
    String(a.item_group_id || '').localeCompare(String(b.item_group_id || '')) ||
    a.qty - b.qty
  );
  return JSON.stringify(normalized);
}

for (let i = 1; i <= expectedWindows; i++) {
  for (const order of byIndex.get(i).orders || []) {
    const orderId = String(order.salesorder_id ?? '').trim();
    if (!orderId) throw new Error('Ringkasan order tidak memiliki salesorder_id.');
    const lines = Array.isArray(order.lines) ? order.lines : [];
    if (lines.length === 0 || Number(order.sales_lines_counted) !== lines.length) throw new Error('Jumlah baris ringkasan tidak sesuai pada sales order ' + orderId + '.');
    const signature = canonicalOrderSignature(order);
    if (countedOrders.has(orderId)) {
      duplicateOrdersAcrossWindows++;
      if (countedOrders.get(orderId) !== signature) throw new Error('Isi detail ringkasan order berubah antar-window untuk salesorder_id ' + orderId);
      continue;
    }
    countedOrders.set(orderId, signature);

    for (const line of lines) {
      const qty = Number(line.qty);
      if (!Number.isFinite(qty) || qty <= 0) throw new Error('Kuantitas agregat tidak valid pada order ' + orderId + '.');
      const itemId = line.item_id == null || String(line.item_id).trim() === '' ? null : String(line.item_id).trim();
      const sku = line.item_code == null || String(line.item_code).trim() === '' ? null : String(line.item_code).trim().toUpperCase();
      const groupId = line.item_group_id == null || String(line.item_group_id).trim() === '' ? null : String(line.item_group_id).trim();
      const mappedByItem = itemId ? itemIdToParent[itemId] : null;
      const mappedBySku = sku ? skuToParent[sku] : null;
      if (mappedByItem && mappedBySku && mappedByItem !== mappedBySku) {
        parentMappingConflicts++;
        throw new Error('Konflik mapping item_id dan item_code pada order ' + orderId + ', item_id ' + itemId + ', SKU ' + sku + '.');
      }
      if (groupId && mappedByItem && mappedByItem !== groupId) {
        parentMappingConflicts++;
        throw new Error('item_group_id tidak cocok dengan mapping inventori untuk item_id ' + itemId + ' pada order ' + orderId + '.');
      }
      if (groupId && mappedBySku && mappedBySku !== groupId) {
        parentMappingConflicts++;
        throw new Error('item_group_id tidak cocok dengan mapping inventori untuk SKU ' + sku + ' pada order ' + orderId + '.');
      }
      if (!mappedByItem && !mappedBySku && !groupId) {
        unmappedSalesLines++;
        throw new Error('Baris penjualan tidak dapat dipetakan ke parent (item_id/item_code/item_group_id kosong) pada order ' + orderId + '.');
      }
      const parentId = mappedByItem || mappedBySku || groupId;
      const parent = parentMap.get(String(parentId));
      if (!parent) {
        unmappedSalesLines++;
        throw new Error('Parent produk ' + parentId + ' dari order ' + orderId + ' tidak ditemukan di inventori lengkap. Laporan lama dipertahankan.');
      }
      parent.total_sold_30d += qty;
      salesLinesCounted++;
    }
  }
}

const output = [];
for (const product of parentMap.values()) {
  const exactVelocity = product.total_sold_30d / WINDOW_DAYS;
  const velocity = Number(exactVelocity.toFixed(2));
  const exactDoi = exactVelocity === 0 ? 999 : product.active_stock / exactVelocity;
  const doi = exactVelocity === 0 ? 999 : Number(exactDoi.toFixed(2));
  const status = exactVelocity === 0 ? 'DEAD_STOCK' : exactDoi <= doiThreshold ? 'KRITIS' : 'AMAN';
  output.push({json:{
    updated_at:config.execution_timestamp + ' WIB',
    parent_id:product.parent_id,
    parent_name:product.parent_name,
    total_sold_30d:product.total_sold_30d,
    sales_velocity_per_day:velocity,
    active_stock:product.active_stock,
    days_of_inventory:doi,
    status_stok:status
  }});
}
if (output.length === 0) throw new Error('Tidak ada hasil kalkulasi. Google Sheets lama dipertahankan.');
if (unmappedSalesLines > 0 || parentMappingConflicts > 0) throw new Error('Validasi mapping penjualan/inventori gagal.');
output.sort((a,b) => a.json.days_of_inventory - b.json.days_of_inventory || b.json.sales_velocity_per_day - a.json.sales_velocity_per_day);
return output;
""".strip()


execution_summary_code = r"""
// Satu baris ringkasan per eksekusi; rekonsiliasi ulang hasil detail order terhadap total produk.
const config = $('Code - Freeze Rolling 30-Day Window').first().json;
const inventory = $('Execute Workflow - Compact Inventory Worker').first().json;
const daily = $('Execute Workflow - Daily Sales Worker').all().map(item => item.json);
const products = $('Code - Calculate Velocity & DOI').all().map(item => item.json);
const expectedWindows = Math.ceil(30 / Number(config.order_chunk_days ?? 1));
if (daily.length !== expectedWindows) throw new Error('Jumlah daily summary tidak sesuai dengan jumlah window yang diharapkan.');
if (products.length !== Number(inventory.total_parents)) throw new Error('Jumlah produk hasil kalkulasi tidak cocok dengan jumlah parent inventori.');

const uniqueOrders = new Map();
let duplicateOrdersAcrossWindows = 0;
let salesLinesCounted = 0;
let orderUnits = 0;
function signature(order) {
  const lines = Array.isArray(order.lines) ? order.lines : [];
  const normalized = lines.map(line => ({
    item_id:line.item_id == null ? null : String(line.item_id).trim(),
    item_code:line.item_code == null ? null : String(line.item_code).trim().toUpperCase(),
    item_group_id:line.item_group_id == null ? null : String(line.item_group_id).trim(),
    qty:Number(line.qty)
  })).sort((a,b) =>
    String(a.item_id || '').localeCompare(String(b.item_id || '')) ||
    String(a.item_code || '').localeCompare(String(b.item_code || '')) ||
    String(a.item_group_id || '').localeCompare(String(b.item_group_id || '')) ||
    a.qty - b.qty
  );
  return JSON.stringify(normalized);
}
for (const window of daily) {
  for (const order of (window.orders || [])) {
    const id = String(order.salesorder_id ?? '').trim();
    if (!id) throw new Error('Daily summary memiliki order tanpa salesorder_id.');
    const lines = Array.isArray(order.lines) ? order.lines : [];
    if (!lines.length || Number(order.sales_lines_counted) !== lines.length) throw new Error('Jumlah baris detail tidak sesuai pada order ' + id + '.');
    const sig = signature(order);
    if (uniqueOrders.has(id)) {
      duplicateOrdersAcrossWindows++;
      if (uniqueOrders.get(id).signature !== sig) throw new Error('Detail order overlap berubah untuk salesorder_id ' + id + '.');
      continue;
    }
    const lineUnits = lines.reduce((sum,line) => {
      const qty = Number(line.qty);
      if (!Number.isFinite(qty) || qty <= 0) throw new Error('Kuantitas tidak valid pada order ' + id + '.');
      return sum + qty;
    },0);
    uniqueOrders.set(id,{signature:sig});
    salesLinesCounted += lines.length;
    orderUnits += lineUnits;
  }
}
const productUnits = products.reduce((sum,product) => sum + Number(product.total_sold_30d || 0),0);
if (Math.abs(productUnits - orderUnits) > 1e-8) {
  throw new Error('Rekonsiliasi gagal: total unit dari detail order berbeda dengan total unit hasil agregasi produk.');
}
const critical = products.filter(product => product.status_stok === 'KRITIS').length;
const safe = products.filter(product => product.status_stok === 'AMAN').length;
const dead = products.filter(product => product.status_stok === 'DEAD_STOCK').length;
if (critical + safe + dead !== products.length) throw new Error('Jumlah kategori status tidak sama dengan jumlah produk.');
if (Number(inventory.total_parents) !== products.length) throw new Error('Jumlah parent inventori dan produk hasil kalkulasi tidak cocok.');

return [{json:{
  updated_at:config.execution_timestamp + ' WIB',
  period_start:config.start_date,
  period_end:config.end_date,
  products_total:products.length,
  products_critical:critical,
  products_safe:safe,
  products_dead_stock:dead,
  orders_counted:uniqueOrders.size,
  sales_lines_counted:salesLinesCounted,
  inventory_rows_read:Number(inventory.inventory_rows_read || 0),
  inventory_pages_read:Number(inventory.inventory_pages_read || 0),
  inventory_requests_read:Number(inventory.inventory_requests_read || 0),
  inventory_parent_count:Number(inventory.total_parents || 0),
  duplicate_orders_across_windows:duplicateOrdersAcrossWindows,
  unmapped_sales_lines:0,
  parent_mapping_conflicts:0,
  total_units_sold:productUnits,
  sales_windows_count:daily.length,
  reconciliation_status:'PASS'
}}];
""".strip()

telegram_format_code = r"""
const allProducts = $('Code - Calculate Velocity & DOI').all().map(item => item.json);
const summary = $('Code - Build Execution Summary').first().json;
const config = $('Code - Freeze Rolling 30-Day Window').first().json;
const doiThreshold = Number(config.doi_critical_threshold ?? 14);
const sheetUrl = 'https://docs.google.com/spreadsheets/d/' + config.google_sheet_id;
function escapeHtml(value) {
  return String(value ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
const criticalProducts = allProducts.filter(product => product.status_stok === 'KRITIS');
const top20 = criticalProducts.slice(0,20);
const lines = [
  '<b>JUBELIO STOCK ALERT (DOI ≤ ' + doiThreshold + ' Hari)</b>',
  'Periode: <code>' + escapeHtml(config.start_date) + '</code> s/d <code>' + escapeHtml(config.end_date) + '</code>',
  'Produk Induk: <b>' + summary.products_total + '</b> (Kritis: <b>' + summary.products_critical + '</b> | Aman: ' + summary.products_safe + ' | Dead Stock: ' + summary.products_dead_stock + ')',
  'Order SHIPPED dihitung: <b>' + summary.orders_counted + '</b>',
  'SKU inventori dibaca: <b>' + summary.inventory_rows_read + '</b> dari <b>' + summary.inventory_pages_read + '</b> halaman',
  'Baris penjualan dihitung: <b>' + summary.sales_lines_counted + '</b>',
  ''
];
if (Number(summary.total_units_sold) === 0) {
  lines.push('<b>Catatan:</b> Tidak ada unit terjual pada periode tersebut setelah seluruh validasi data lolos.');
} else if (top20.length === 0) {
  lines.push('Tidak ada produk induk dalam status kritis.');
} else {
  lines.push('<b>Top ' + top20.length + ' Prioritas Restock (DOI Terendah):</b>');
  top20.forEach((product,index) => {
    const name = escapeHtml(product.parent_name).slice(0,48);
    lines.push((index+1) + '. <b>' + name + '</b>\n   DOI: <b>' + product.days_of_inventory + ' hari</b> | Stok: ' + product.active_stock + ' | Velocity: ' + product.sales_velocity_per_day + '/hari (30d: ' + product.total_sold_30d + ')');
  });
}
lines.push('', '<a href="' + sheetUrl + '">Buka Laporan Lengkap di Google Sheets</a>');
let message = lines.join('\n');
if (message.length > 4000) message = message.slice(0,3900) + '\n...\n<a href="' + sheetUrl + '">Lihat selengkapnya di Google Sheets</a>';
return [{json:{
  total_processed:summary.products_total,
  total_critical:summary.products_critical,
  total_units_sold:summary.total_units_sold,
  telegram_message:message
}}];
""".strip()


remove_names = {    "HTTP Request - Fetch Active Stock",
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

calculator = node("Code - Calculate Velocity & DOI")
calculator["parameters"] = {"mode":"runOnceForAllItems","jsCode":calculate_code}
calculator["position"] = [1600,144]

formatter = node("Code - Format Telegram Alert")
formatter["parameters"] = {"mode":"runOnceForAllItems","jsCode":telegram_format_code}
formatter["position"] = [2240,144]

summary_builder = {
    "id":"2c3d4e5f-1111-4222-8333-444444444444",
    "name":"Code - Build Execution Summary",
    "type":"n8n-nodes-base.code",
    "typeVersion":2,
    "position":[1760,144],
    "parameters":{"mode":"runOnceForAllItems","jsCode":execution_summary_code},
}

summary_pass = {
    "id": "5f607182-4444-4555-8666-777777777777",
    "name": "Code - Pass Execution Summary",
    "type": "n8n-nodes-base.code",
    "typeVersion": 2,
    "position": [
        2040,
        144
    ],
    "parameters": {
        "mode": "runOnceForAllItems",
        "jsCode": "return $('Code - Build Execution Summary').all();"
    }
}

workflow["nodes"].extend([
    summary_builder,
    summary_pass,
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

clear_summary_node = copy.deepcopy(node("Google Sheets - Clear Old Report"))
clear_summary_node["id"] = "3d4e5f60-2222-4333-8444-555555555555"
clear_summary_node["name"] = "Google Sheets - Clear Old Execution Summary"
clear_summary_node["position"] = [1920,144]
clear_summary_node["parameters"]["sheetName"] = {
    "__rl":True,
    "value":"={{ $('Set Config').first().json.google_sheet_summary_name }}",
    "mode":"name",
}

append_summary_node = copy.deepcopy(node("Google Sheets - Append Batch"))
append_summary_node["id"] = "4e5f6071-3333-4444-8555-666666666666"
append_summary_node["name"] = "Google Sheets - Append Execution Summary"
append_summary_node["position"] = [2100,144]
append_summary_node["parameters"]["sheetName"] = {
    "__rl":True,
    "value":"={{ $('Set Config').first().json.google_sheet_summary_name }}",
    "mode":"name",
}
workflow["nodes"].extend([clear_summary_node, append_summary_node])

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
    "Google Sheets - Clear Old Execution Summary":{"main":[[{"node":"Code - Pass Execution Summary","type":"main","index":0}]]},
    "Code - Pass Execution Summary":{"main":[[{"node":"Google Sheets - Append Execution Summary","type":"main","index":0}]]},
    "Google Sheets - Append Execution Summary":{"main":[[{"node":"Code - Format Telegram Alert","type":"main","index":0}]]},
    "Code - Format Telegram Alert":{"main":[[{"node":"Telegram - Send Critical Stock Alert","type":"main","index":0}]]},
}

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
