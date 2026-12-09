#!/usr/bin/env python3
"""Independent reconciliation for a Jubelio Sales Velocity / DOI report.

Input contracts:
- inventory JSON: {"pages":[{"data":[...]}]} or a list of page envelopes.
- sales windows JSON: [{"batch_index":1,"window_start":"...","window_end":"...",
  "nominal_window_start":"...","nominal_window_end":"...","pages":[{"data":[...],"totalCount":N}]}]
- sales details JSON: a list of Jubelio sales-order detail objects, one per SHIPPED order.
- report CSV: exported Google Sheet product rows.

This tool deliberately recalculates the report from source exports; it does not
trust the workflow's own summary counts as the source of truth.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path


def fail(message: str) -> None:
    raise ValueError(message)


def read_json(path: str):
    with Path(path).open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def as_decimal(value, label: str) -> Decimal:
    try:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                fail(f"{label}: nilai kosong")
            # Accept Indonesian decimal comma in CSV exports.
            if "," in value and "." not in value:
                value = value.replace(",", ".")
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        fail(f"{label}: bukan angka yang valid: {value!r}")
    if not result.is_finite():
        fail(f"{label}: nilai tidak finite")
    return result


def js_round2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def parse_dt(value: str, label: str) -> datetime:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        fail(f"{label}: timestamp ISO-8601 tidak valid: {value!r}")


def extract_pages(payload, label: str):
    if isinstance(payload, dict) and isinstance(payload.get("pages"), list):
        raw_pages = payload["pages"]
    elif isinstance(payload, list):
        raw_pages = payload
    else:
        fail(f"{label}: format harus berupa array halaman atau object dengan pages[].")
    pages = []
    for index, page in enumerate(raw_pages, 1):
        if isinstance(page, dict) and isinstance(page.get("data"), list):
            pages.append(page)
        elif isinstance(page, dict) and isinstance(page.get("items"), list):
            pages.append({**page, "data": page["items"]})
        else:
            fail(f"{label}: halaman {index} tidak memiliki data[]/items[].")
    if not pages:
        fail(f"{label}: tidak ada halaman.")
    return pages


def verify_page_shape(pages, page_size: int, label: str):
    if page_size < 1:
        fail(f"{label}: page size harus positif.")
    for i, page in enumerate(pages[:-1], 1):
        if len(page["data"]) != page_size:
            fail(f"{label}: halaman {i} berisi {len(page['data'])}, seharusnya {page_size}.")
    if len(pages[-1]["data"]) >= page_size:
        fail(f"{label}: halaman terakhir masih penuh; akhir pagination belum terbukti.")
    return sum(len(p["data"]) for p in pages), sum(bool(p["data"]) for p in pages)


def parent_id_for(row, label: str) -> str:
    group = row.get("item_group_id")
    if group is not None and str(group).strip():
        return str(group).strip()
    item = row.get("item_id")
    if item is not None and str(item).strip():
        return str(item).strip()
    fail(f"{label}: item tidak memiliki item_group_id maupun item_id.")


def available_stock(item, label: str) -> Decimal:
    total = item.get("total_stocks")
    if isinstance(total, dict) and total.get("available") is not None:
        value = as_decimal(total["available"], label + ".total_stocks.available")
    elif isinstance(item.get("location_stocks"), list):
        value = Decimal("0")
        for i, loc in enumerate(item["location_stocks"], 1):
            if loc.get("available") is None:
                fail(f"{label}: location_stocks[{i}].available tidak ada.")
            value += as_decimal(loc["available"], label + f".location_stocks[{i}].available")
    else:
        fail(f"{label}: total_stocks.available dan location_stocks tidak ada.")
    return max(Decimal("0"), value)


def audit_inventory(path: str, page_size: int):
    pages = extract_pages(read_json(path), "inventori")
    row_count, nonempty_pages = verify_page_shape(pages, page_size, "inventori")
    seen = set()
    parents = {}
    for page_no, page in enumerate(pages, 1):
        for row_no, item in enumerate(page["data"], 1):
            label = f"inventori halaman {page_no} baris {row_no}"
            item_id = item.get("item_id")
            if item_id is None or not str(item_id).strip():
                fail(f"{label}: item_id tidak ada.")
            item_id = str(item_id).strip()
            if item_id in seen:
                fail(f"inventori: item_id duplikat {item_id}.")
            seen.add(item_id)
            pid = parent_id_for(item, label)
            info = parents.setdefault(pid, {
                "parent_id": pid,
                "parent_name": str(item.get("item_name") or f"Group-{pid}").strip(),
                "active_stock": Decimal("0"),
                "inventory_item_count": 0,
            })
            info["active_stock"] += available_stock(item, label)
            info["inventory_item_count"] += 1
    if not parents:
        fail("inventori tidak memiliki produk.")
    return parents, {
        "inventory_rows_read": row_count,
        "inventory_pages_read": nonempty_pages,
        "inventory_requests_read": len(pages),
        "inventory_parent_count": len(parents),
    }


def audit_sales_windows(path: str, start: datetime, end: datetime,
                        chunk_days: int, page_size: int):
    windows = read_json(path)
    if not isinstance(windows, list):
        fail("sales_windows harus berupa array.")
    if (end - start) != timedelta(days=30):
        fail("periode wajib tepat 30 x 24 jam.")
    if chunk_days < 1 or chunk_days > 30:
        fail("chunk_days harus antara 1 dan 30.")
    expected_count = (30 + chunk_days - 1) // chunk_days
    if len(windows) != expected_count:
        fail(f"jumlah window {len(windows)} tidak sama dengan ekspektasi {expected_count}.")

    orders_by_id = {}
    duplicate_count = 0
    shipped_ids = set()
    for index, window in enumerate(sorted(windows, key=lambda x: int(x.get("batch_index", 0))), 1):
        if int(window.get("batch_index", -1)) != index:
            fail(f"sales window batch_index hilang/duplikat pada urutan {index}.")
        nominal_start = parse_dt(window.get("nominal_window_start"), f"window {index} nominal start")
        nominal_end = parse_dt(window.get("nominal_window_end"), f"window {index} nominal end")
        request_start = parse_dt(window.get("window_start"), f"window {index} request start")
        request_end = parse_dt(window.get("window_end"), f"window {index} request end")
        expected_nominal_start = start + timedelta(days=(index - 1) * chunk_days)
        expected_nominal_end = min(expected_nominal_start + timedelta(days=chunk_days), end)
        expected_request_start = expected_nominal_start if index == 1 else expected_nominal_start - timedelta(seconds=1)
        if (nominal_start, nominal_end, request_start, request_end) != (
            expected_nominal_start, expected_nominal_end, expected_request_start, expected_nominal_end
        ):
            fail(f"batas waktu window {index} tidak cocok dengan periode rolling 30 hari.")

        pages = extract_pages(window.get("pages"), f"sales window {index}")
        received, _ = verify_page_shape(pages, page_size, f"sales window {index}")
        totals = [p.get("totalCount") for p in pages if p.get("totalCount") is not None]
        if not totals:
            fail(f"sales window {index}: totalCount tidak tersedia.")
        totals = [int(v) for v in totals]
        if any(v != totals[0] for v in totals):
            fail(f"sales window {index}: totalCount berubah antarhalaman.")
        if received != totals[0]:
            fail(f"sales window {index}: diterima {received}, totalCount {totals[0]}.")

        ids_in_window = set()
        for page in pages:
            for order in page["data"]:
                raw_id = order.get("salesorder_id", order.get("id"))
                if raw_id is None:
                    fail(f"sales window {index}: order tanpa salesorder_id.")
                oid = str(raw_id)
                if oid in ids_in_window:
                    fail(f"sales window {index}: order duplikat {oid} dalam satu window.")
                ids_in_window.add(oid)
                status = str(order.get("internal_status") or "").strip().upper()
                if oid in orders_by_id:
                    if orders_by_id[oid] != status:
                        fail(f"status order {oid} berubah antar-window.")
                    if status == "SHIPPED":
                        duplicate_count += 1
                else:
                    orders_by_id[oid] = status
                if status == "SHIPPED":
                    shipped_ids.add(oid)

    return shipped_ids, duplicate_count, {
        "sales_list_unique_orders_seen": len(orders_by_id),
        "orders_counted": len(shipped_ids),
        "duplicate_orders_across_windows": duplicate_count,
        "sales_windows_read": len(windows),
    }


def audit_details(path: str, shipped_ids: set[str], parents: dict):
    raw = read_json(path)
    if isinstance(raw, dict) and isinstance(raw.get("details"), list):
        details = raw["details"]
    elif isinstance(raw, list):
        details = raw
    else:
        fail("sales_order_details harus berupa array atau object dengan details[].")
    details_by_id = {}
    for detail in details:
        if isinstance(detail.get("data"), dict):
            detail = detail["data"]
        oid_raw = detail.get("salesorder_id", detail.get("id"))
        if oid_raw is None:
            fail("detail order tidak memiliki salesorder_id.")
        oid = str(oid_raw)
        if oid in details_by_id:
            fail(f"detail sales order duplikat: {oid}.")
        details_by_id[oid] = detail
    detail_ids = set(details_by_id)
    missing = shipped_ids - detail_ids
    extra = detail_ids - shipped_ids
    if missing:
        fail(f"detail SHIPPED hilang untuk {len(missing)} order; contoh {sorted(missing)[:10]}.")
    if extra:
        fail(f"detail tersedia untuk order yang bukan daftar SHIPPED: contoh {sorted(extra)[:10]}.")

    sold = {pid: Decimal("0") for pid in parents}
    total_lines = 0
    for oid in sorted(shipped_ids):
        detail = details_by_id[oid]
        items = detail.get("items")
        if not isinstance(items, list) or not items:
            fail(f"detail order {oid}: items[] kosong/tidak ada.")
        positive_lines = 0
        for line_no, line in enumerate(items, 1):
            raw_qty = line.get("qty_in_base")
            if raw_qty is None:
                raw_qty = line.get("qty")
            if raw_qty is None:
                fail(f"order {oid} baris {line_no}: qty_in_base/qty tidak ada.")
            qty = as_decimal(raw_qty, f"order {oid} baris {line_no} quantity")
            if qty < 0:
                fail(f"order {oid} baris {line_no}: quantity negatif.")
            if qty == 0:
                continue
            pid = parent_id_for(line, f"order {oid} baris {line_no}")
            if pid not in parents:
                fail(f"order {oid} baris {line_no}: parent {pid} tidak ditemukan di inventori.")
            sold[pid] += qty
            positive_lines += 1
            total_lines += 1
        if positive_lines == 0:
            fail(f"order SHIPPED {oid} tidak memiliki quantity positif.")
    return sold, total_lines, len(shipped_ids)


def read_report_csv(path: str):
    with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(f, dialect=dialect)
        rows = list(reader)
    if not rows:
        fail("report CSV kosong.")
    return rows


def audit_report(path: str, parents, sold, sales_lines, order_count,
                 inventory_metrics, duplicate_count, threshold: Decimal):
    rows = read_report_csv(path)
    by_id = {}
    for row in rows:
        pid = str(row.get("parent_id") or "").strip()
        if not pid:
            fail("baris laporan tidak memiliki parent_id.")
        if pid in by_id:
            fail(f"parent_id duplikat pada laporan: {pid}.")
        by_id[pid] = row
    if set(by_id) != set(parents):
        missing = sorted(set(parents) - set(by_id))
        extra = sorted(set(by_id) - set(parents))
        fail(f"daftar parent laporan berbeda. Hilang={missing[:10]}, ekstra={extra[:10]}.")

    expected_status_counts = defaultdict(int)
    for pid, inv in parents.items():
        row = by_id[pid]
        total_sold = sold[pid]
        exact_velocity = total_sold / Decimal("30")
        exact_doi = Decimal("999") if exact_velocity == 0 else inv["active_stock"] / exact_velocity
        status = "DEAD_STOCK" if exact_velocity == 0 else (
            "KRITIS" if exact_doi <= threshold else "AMAN"
        )
        expected_status_counts[status] += 1
        expected = {
            "total_sold_30d": total_sold,
            "active_stock": inv["active_stock"],
            "sales_velocity_per_day": js_round2(exact_velocity),
            "days_of_inventory": Decimal("999") if exact_velocity == 0 else js_round2(exact_doi),
        }
        for field, wanted in expected.items():
            if field not in row:
                fail(f"kolom {field} tidak tersedia pada CSV.")
            got = as_decimal(row[field], f"{pid}.{field}")
            if got != wanted:
                fail(f"{pid}.{field}: report={got}, hasil hitung ulang={wanted}.")
        if "inventory_item_count" in row:
            got_items = as_decimal(row["inventory_item_count"], f"{pid}.inventory_item_count")
            if got_items != Decimal(inv["inventory_item_count"]):
                fail(f"{pid}.inventory_item_count: report={got_items}, hasil hitung ulang={inv['inventory_item_count']}.")
        if str(row.get("status_stok") or "").strip().upper() != status:
            fail(f"{pid}.status_stok: report={row.get('status_stok')}, ekspektasi={status}.")

        expected_globals = {
            "orders_counted": order_count,
            "sales_lines_counted": sales_lines,
            "inventory_rows_read": inventory_metrics["inventory_rows_read"],
            "inventory_pages_read": inventory_metrics["inventory_pages_read"],
            "inventory_parent_count": inventory_metrics["inventory_parent_count"],
            "duplicate_orders_across_windows": duplicate_count,
            "unmapped_sales_lines": 0,
            "parent_mapping_conflicts": 0,
        }
        for field, wanted in expected_globals.items():
            if field in row and str(row[field]).strip() != str(wanted):
                fail(f"{pid}.{field}: report={row[field]}, ekspektasi global={wanted}.")

    return {
        "report_rows": len(rows),
        "status_counts": dict(expected_status_counts),
    }




def audit_summary_csv(path: str, start: datetime, end: datetime, report_metrics: dict,
                      sold: dict, sales_lines: int, orders_counted: int,
                      inventory_metrics: dict, duplicate_count: int):
    rows = read_report_csv(path)
    if len(rows) != 1:
        fail(f"Execution_Summary harus berisi tepat satu baris data; ditemukan {len(rows)}.")
    row = rows[0]
    expected = {
        "window_days": 30,
        "product_parent_count": report_metrics["report_rows"],
        "critical_count": report_metrics["status_counts"].get("KRITIS", 0),
        "safe_count": report_metrics["status_counts"].get("AMAN", 0),
        "dead_stock_count": report_metrics["status_counts"].get("DEAD_STOCK", 0),
        "orders_counted": orders_counted,
        "sales_lines_counted": sales_lines,
        "inventory_rows_read": inventory_metrics["inventory_rows_read"],
        "inventory_pages_read": inventory_metrics["inventory_pages_read"],
        "inventory_parent_count": inventory_metrics["inventory_parent_count"],
        "duplicate_orders_across_windows": duplicate_count,
        "unmapped_sales_lines": 0,
        "parent_mapping_conflicts": 0,
        "total_units_sold": sum(sold.values(), Decimal("0")),
    }
    for field, wanted in expected.items():
        if field not in row:
            fail(f"kolom {field} tidak tersedia pada Execution_Summary.")
        got = as_decimal(row[field], f"Execution_Summary.{field}")
        if got != Decimal(str(wanted)):
            fail(f"Execution_Summary.{field}: report={got}, hasil hitung ulang={wanted}.")
    if "period_start" not in row or "period_end" not in row:
        fail("Execution_Summary harus memiliki period_start dan period_end.")
    if parse_dt(row["period_start"], "Execution_Summary.period_start") != start:
        fail("Execution_Summary.period_start berbeda dari rentang sumber.")
    if parse_dt(row["period_end"], "Execution_Summary.period_end") != end:
        fail("Execution_Summary.period_end berbeda dari rentang sumber.")
    return {"execution_summary_rows": len(rows), "summary_status": "PASS"}


def self_test():
    start = parse_dt("2026-01-01T00:00:00+07:00", "test start")
    end = start + timedelta(days=30)
    inventory = [
        {"item_id": "sku-1", "item_group_id": "G1", "item_name": "Group One",
         "total_stocks": {"available": 2}},
        {"item_id": "sku-2", "item_group_id": "G1", "item_name": "Group One",
         "total_stocks": {"available": 3}},
        {"item_id": "sku-3", "item_name": "Standalone",
         "total_stocks": {"available": 4}},
    ]
    parents = {}
    for item in inventory:
        pid = parent_id_for(item, "self-test")
        info = parents.setdefault(pid, {"parent_id": pid, "parent_name": item["item_name"],
                                       "active_stock": Decimal("0"), "inventory_item_count": 0})
        info["active_stock"] += available_stock(item, "self-test")
        info["inventory_item_count"] += 1
    assert parents["G1"]["active_stock"] == Decimal("5")
    assert parents["sku-3"]["active_stock"] == Decimal("4")
    shipped = {"SO-1"}
    details = {"SO-1": {"items": [
        {"item_id": "sku-1", "item_group_id": "G1", "qty_in_base": 2},
        {"item_id": "sku-2", "item_group_id": "G1", "qty": 1},
    ]}}
    sold = {pid: Decimal("0") for pid in parents}
    lines = 0
    for line in details["SO-1"]["items"]:
        qty = as_decimal(line.get("qty_in_base", line.get("qty")), "test qty")
        if qty > 0:
            sold[parent_id_for(line, "self-test")] += qty
            lines += 1
    assert shipped == set(details)
    assert lines == 2
    assert sold["G1"] == Decimal("3")
    vel = sold["G1"] / Decimal("30")
    assert js_round2(Decimal("5") / vel) == Decimal("50.00")
    assert sold["sku-3"] == 0
    print("SELF-TEST PASS: parent stock mapping, qty fallback, line count, velocity, DOI, and no-sales rule.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--inventory-pages")
    parser.add_argument("--sales-windows")
    parser.add_argument("--sales-details")
    parser.add_argument("--report-csv")
    parser.add_argument("--summary-csv")
    parser.add_argument("--window-start")
    parser.add_argument("--window-end")
    parser.add_argument("--inventory-page-size", type=int, default=200)
    parser.add_argument("--sales-page-size", type=int, default=100)
    parser.add_argument("--chunk-days", type=int, default=1)
    parser.add_argument("--doi-threshold", type=Decimal, default=Decimal("14"))
    args = parser.parse_args()

    if args.self_test:
        self_test()
        return 0
    required = [args.inventory_pages, args.sales_windows, args.sales_details,
                args.report_csv, args.summary_csv, args.window_start, args.window_end]
    if any(v is None for v in required):
        parser.error("Berikan semua file sumber, report CSV, dan window-start/window-end, atau gunakan --self-test.")
    try:
        start = parse_dt(args.window_start, "window-start")
        end = parse_dt(args.window_end, "window-end")
        parents, inventory_metrics = audit_inventory(args.inventory_pages, args.inventory_page_size)
        shipped_ids, duplicates, sales_metrics = audit_sales_windows(
            args.sales_windows, start, end, args.chunk_days, args.sales_page_size
        )
        sold, sales_lines, orders_counted = audit_details(args.sales_details, shipped_ids, parents)
        report_metrics = audit_report(
            args.report_csv, parents, sold, sales_lines, orders_counted,
            inventory_metrics, duplicates, args.doi_threshold
        )
        summary_metrics = audit_summary_csv(
            args.summary_csv, start, end, report_metrics, sold, sales_lines,
            orders_counted, inventory_metrics, duplicates
        )
        print("RECONCILIATION PASS")
        print(json.dumps({
            **inventory_metrics, **sales_metrics,
            "orders_counted": orders_counted,
            "sales_lines_counted": sales_lines,
            "duplicate_orders_across_windows": duplicates,
            **report_metrics, **summary_metrics,
        }, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print("RECONCILIATION FAIL: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
