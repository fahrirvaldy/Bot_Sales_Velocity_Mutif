#!/usr/bin/env python3
"""Validate internal consistency of a compact Jubelio Velocity/DOI report CSV.

This checks report structure and arithmetic only. It does not independently
reconcile the report against raw Jubelio inventory/order API exports.
"""
from __future__ import annotations
import argparse, csv, math, sys
from datetime import datetime
from pathlib import Path
from collections import Counter

REQUIRED = {
    "record_type", "parent_id", "parent_name", "parent_name_source", "total_sold_30d",
    "sales_velocity_per_day", "active_stock", "days_of_inventory", "status_stok",
    "orders_counted", "sales_lines_counted", "inventory_rows_read", "inventory_pages_read",
    "inventory_parent_count", "duplicate_orders_across_windows", "unmapped_sales_lines",
    "parent_mapping_validation", "parent_names_from_master", "parent_names_fallback", "inventory_requests_read", "inventory_last_page_rows",
    "inventory_page_size", "duplicate_inventory_rows", "negative_available_rows",
    "sales_windows_expected", "sales_windows_received", "total_products", "critical_products",
    "safe_products", "dead_stock_products", "total_units_sold", "period_start", "period_end", "period_start_iso", "period_end_iso",
    "doi_critical_threshold", "workflow_validation_status", "source_reconciliation_status",
}
GLOBAL_FIELDS = REQUIRED - {"record_type", "parent_id", "parent_name", "total_sold_30d",
    "sales_velocity_per_day", "active_stock", "days_of_inventory", "status_stok", "parent_name_source"}

def num(value, field, row_no):
    text = str(value or "").strip().replace("\u00a0", "").replace(" ", "")
    if not text: raise ValueError(f"Baris {row_no}: {field} kosong")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".") if text.rfind(",") > text.rfind(".") else text.replace(",", "")
    elif "," in text: text = text.replace(",", ".")
    try: value = float(text)
    except ValueError as exc: raise ValueError(f"Baris {row_no}: {field} bukan angka: {value!r}") from exc
    if not math.isfinite(value): raise ValueError(f"Baris {row_no}: {field} bukan angka finite")
    return value

def integer(row, field, row_no):
    value = num(row.get(field), field, row_no)
    if not value.is_integer(): raise ValueError(f"Baris {row_no}: {field} harus bilangan bulat")
    return int(value)

def near(a, b, tolerance=0.011): return abs(a-b) <= tolerance

def validate(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames: raise ValueError("CSV tidak memiliki header")
        missing = REQUIRED - set(reader.fieldnames)
        if missing: raise ValueError("Kolom wajib tidak ditemukan: " + ", ".join(sorted(missing)) + ". Impor ulang workflow dengan record_type EXECUTION_SUMMARY.")
        rows = list(reader)
    summaries = [r for r in rows if (r.get("record_type") or "").strip() == "EXECUTION_SUMMARY"]
    products = [r for r in rows if (r.get("record_type") or "").strip() == "PRODUCT"]
    if len(summaries) + len(products) != len(rows): raise ValueError("Ada baris dengan record_type kosong atau tidak dikenal")
    if len(summaries) != 1: raise ValueError(f"Harus tepat satu EXECUTION_SUMMARY; ditemukan {len(summaries)}")
    if not products: raise ValueError("Tidak ada baris PRODUCT")
    if (rows[0].get("record_type") or "").strip() != "EXECUTION_SUMMARY": raise ValueError("EXECUTION_SUMMARY harus menjadi baris data pertama")
    s = summaries[0]
    start_iso = datetime.fromisoformat((s.get("period_start_iso") or "").replace("Z","+00:00"))
    end_iso = datetime.fromisoformat((s.get("period_end_iso") or "").replace("Z","+00:00"))
    if (end_iso - start_iso).total_seconds() != 30 * 24 * 60 * 60:
        raise ValueError("Periode rolling report harus tepat 30 x 24 jam")
    threshold = num(s.get("doi_critical_threshold"), "doi_critical_threshold", 2)
    ids, counts, total_sold, previous = [], Counter(), 0.0, None
    for row_no, row in enumerate(products, start=2):
        pid, name = (row.get("parent_id") or "").strip(), (row.get("parent_name") or "").strip()
        if not pid or not name: raise ValueError(f"Baris {row_no}: parent_id/parent_name kosong")
        name_source = (row.get("parent_name_source") or "").strip()
        if name_source not in {"PARENT_ITEM_MATCH", "MEMBER_FALLBACK"}: raise ValueError(f"Baris {row_no}: parent_name_source tidak valid")
        ids.append(pid)
        sold = num(row.get("total_sold_30d"), "total_sold_30d", row_no)
        velocity = num(row.get("sales_velocity_per_day"), "sales_velocity_per_day", row_no)
        stock = num(row.get("active_stock"), "active_stock", row_no)
        doi = num(row.get("days_of_inventory"), "days_of_inventory", row_no)
        status = (row.get("status_stok") or "").strip().upper()
        if min(sold, velocity, stock) < 0: raise ValueError(f"Baris {row_no}: sold, velocity, dan stock tidak boleh negatif")
        exact_velocity = sold / 30.0
        if not near(velocity, round(exact_velocity, 2)): raise ValueError(f"Baris {row_no} ({pid}): velocity tidak cocok dengan sold/30")
        exact_doi = 999.0 if sold == 0 else stock / exact_velocity
        if not near(doi, round(exact_doi, 2)): raise ValueError(f"Baris {row_no} ({pid}): DOI tidak cocok dengan stok/velocity")
        expected_status = "DEAD_STOCK" if sold == 0 else ("KRITIS" if exact_doi <= threshold else "AMAN")
        if status != expected_status: raise ValueError(f"Baris {row_no} ({pid}): status {status} seharusnya {expected_status}")
        counts[status] += 1
        key = (doi, -velocity)
        if previous is not None and key < previous: raise ValueError("Urutan produk bukan DOI menaik lalu velocity menurun")
        previous = key
        total_sold += sold
        for field in GLOBAL_FIELDS:
            if (row.get(field) or "").strip(): raise ValueError(f"Baris produk {row_no}: metrik global {field} harus kosong")
    if len(ids) != len(set(ids)): raise ValueError("Ada parent_id produk duplikat")
    name_source_counts = Counter((r.get("parent_name_source") or "").strip() for r in products)
    expected = {
        "parent_names_from_master": name_source_counts["PARENT_ITEM_MATCH"],
        "parent_names_fallback": name_source_counts["MEMBER_FALLBACK"],
        "total_products": len(products), "critical_products": counts["KRITIS"],
        "safe_products": counts["AMAN"], "dead_stock_products": counts["DEAD_STOCK"],
        "inventory_parent_count": len(products),
    }
    for field, value in expected.items():
        actual = integer(s, field, 2)
        if actual != value: raise ValueError(f"Ringkasan {field}={actual}, hasil produk={value}")
    if not near(num(s.get("total_units_sold"), "total_units_sold", 2), total_sold, 0.000001): raise ValueError("total_units_sold tidak sama dengan jumlah total_sold_30d produk")
    if integer(s,"sales_windows_expected",2) != integer(s,"sales_windows_received",2): raise ValueError("Jumlah window sales tidak lengkap")
    if integer(s,"inventory_rows_read",2) < integer(s,"inventory_parent_count",2): raise ValueError("Jumlah SKU inventori lebih kecil dari jumlah parent")
    if integer(s,"inventory_pages_read",2) < 1 or integer(s,"inventory_requests_read",2) < integer(s,"inventory_pages_read",2): raise ValueError("Diagnostik pagination inventori tidak valid")
    if integer(s,"orders_counted",2) < 0 or integer(s,"sales_lines_counted",2) < integer(s,"orders_counted",2): raise ValueError("Diagnostik order/baris penjualan tidak valid")
    if integer(s,"unmapped_sales_lines",2) != 0: raise ValueError("Ada sales line yang tidak terpetakan")
    if (s.get("parent_mapping_validation") or "").strip() != "PASS_PARENT_IDS_EXIST_IN_INVENTORY": raise ValueError("Validasi bahwa semua parent penjualan ada di inventori belum PASS")
    if integer(s,"parent_names_from_master",2) + integer(s,"parent_names_fallback",2) != integer(s,"inventory_parent_count",2): raise ValueError("Jumlah sumber nama parent tidak sama dengan jumlah parent inventori")
    if (s.get("workflow_validation_status") or "").strip() != "PASS_INTERNAL_CHECKS": raise ValueError("Pemeriksaan internal workflow belum PASS")
    source = (s.get("source_reconciliation_status") or "").strip()
    if source != "PENDING_EXTERNAL_RECONCILIATION": raise ValueError("Status rekonsiliasi sumber hanya boleh diubah setelah cocok dengan ekspor Jubelio independen")
    return ["INTERNAL_CSV_VALIDATION=PASS", f"PRODUCT_ROWS={len(products)}", f"STATUS_COUNTS=KRITIS:{counts['KRITIS']},AMAN:{counts['AMAN']},DEAD_STOCK:{counts['DEAD_STOCK']}", f"ORDERS_COUNTED={integer(s,'orders_counted',2)}", f"SALES_LINES_COUNTED={integer(s,'sales_lines_counted',2)}", f"INVENTORY_ROWS={integer(s,'inventory_rows_read',2)}", f"INVENTORY_PAGES={integer(s,'inventory_pages_read',2)}", f"SOURCE_RECONCILIATION={source}", f"PARENT_NAMES_FROM_MASTER={integer(s,'parent_names_from_master',2)}", f"PARENT_NAMES_FALLBACK={integer(s,'parent_names_fallback',2)}", "NOTE=Ini memvalidasi konsistensi internal CSV, bukan kecocokan dengan data sumber API Jubelio."]

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("csv_file", type=Path, help="CSV hasil export tab Velocity_Report")
    args = ap.parse_args()
    try:
        for line in validate(args.csv_file): print(line)
        return 0
    except Exception as exc:
        print(f"INTERNAL_CSV_VALIDATION=FAIL: {exc}", file=sys.stderr)
        return 1

if __name__ == "__main__": raise SystemExit(main())
