#!/usr/bin/env python3
"""Independently reconcile a Velocity/DOI CSV with sanitized Jubelio API exports."""
from __future__ import annotations
import argparse, csv, json, math, sys
from collections import Counter, defaultdict
from pathlib import Path
from validate_report_csv import validate as validate_report_csv

TOL = 1e-6
def fail(msg): raise ValueError(msg)
def read_json(path):
    with Path(path).open("r", encoding="utf-8-sig") as f: return json.load(f)
def number(value, label):
    try: x = float(value)
    except (TypeError, ValueError): fail(f"{label}: bukan angka ({value!r})")
    if not math.isfinite(x): fail(f"{label}: bukan angka finite")
    return x
def close(a,b,tol=TOL): return abs(a-b) <= tol
def pages(value,label):
    if isinstance(value,dict): value=[value]
    if not isinstance(value,list) or not value: fail(f"{label}: perlu array page yang tidak kosong")
    result=[]
    for i,p in enumerate(value,1):
        if not isinstance(p,dict) or not isinstance(p.get("data"),list):
            fail(f"{label}: page {i} harus memiliki data[]")
        result.append(p)
    return result
def details_array(value):
    if isinstance(value,dict):
        if isinstance(value.get("data"),list) and "items" not in value: value=value["data"]
        else: value=[value]
    if not isinstance(value,list): fail("Details JSON harus array/object detail")
    out=[]
    for i,d in enumerate(value,1):
        if isinstance(d,dict) and isinstance(d.get("data"),dict) and "items" not in d: d=d["data"]
        if not isinstance(d,dict): fail(f"Detail {i} bukan object")
        out.append(d)
    return out

def reconcile(report_path, inventory_path, orders_path, details_path):
    validate_report_csv(Path(report_path))
    with Path(report_path).open("r",encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    sums=[r for r in rows if r.get("record_type","").strip()=="EXECUTION_SUMMARY"]
    products=[r for r in rows if r.get("record_type","").strip()=="PRODUCT"]
    summary=sums[0]
    report={str(r["parent_id"]).strip():r for r in products}

    # Inventory: page completeness, unique items, all-warehouse stock, parent/name grouping.
    inv_pages=pages(read_json(inventory_path),"Inventory")
    page_size=int(number(summary["inventory_page_size"],"inventory_page_size"))
    if not 1 <= page_size <= 200: fail("inventory_page_size harus 1..200")
    for i,p in enumerate(inv_pages[:-1],1):
        if len(p["data"]) != page_size: fail(f"Inventory page {i} tidak penuh sebelum page terakhir")
    last_count=len(inv_pages[-1]["data"])
    if last_count >= page_size: fail("Inventory page terakhir masih penuh; pagination belum terbukti selesai")
    inv_rows=[x for p in inv_pages for x in p["data"]]
    if len(inv_rows) != int(number(summary["inventory_rows_read"],"inventory_rows_read")): fail("Jumlah inventory rows source/report berbeda")
    if sum(bool(p["data"]) for p in inv_pages) != int(number(summary["inventory_pages_read"],"inventory_pages_read")): fail("Inventory non-empty page count berbeda")
    if len(inv_pages) != int(number(summary["inventory_requests_read"],"inventory_requests_read")): fail("Inventory request count berbeda")
    if last_count != int(number(summary["inventory_last_page_rows"],"inventory_last_page_rows")): fail("Jumlah baris page inventori terakhir berbeda")

    by_parent={}
    item_ids=set()
    negative=0
    for idx,item in enumerate(inv_rows,1):
        raw_id=item.get("item_id")
        item_id=str(raw_id).strip() if raw_id is not None else ""
        if not item_id: fail(f"Inventory row {idx}: item_id kosong")
        if item_id in item_ids: fail(f"Inventory duplicate item_id: {item_id}")
        item_ids.add(item_id)
        raw_group=item.get("item_group_id")
        group=str(raw_group).strip() if raw_group is not None and str(raw_group).strip() else ""
        parent_id=group or item_id

        totals=item.get("total_stocks")
        if isinstance(totals,dict) and totals.get("available") is not None:
            stock=number(totals["available"],f"{item_id}.total_stocks.available")
            if stock < 0: negative += 1
            stock=max(0.0,stock)
        elif isinstance(item.get("location_stocks"),list):
            stock=0.0
            for loc in item["location_stocks"]:
                if not isinstance(loc,dict) or loc.get("available") is None: fail(f"{item_id}: location_stocks.available kosong")
                v=number(loc["available"],f"{item_id}.location.available")
                if v < 0: negative += 1
                stock += max(0.0,v)
        else: fail(f"{item_id}: total_stocks.available/location_stocks tidak ada")

        name=str(item.get("item_name") or "").strip()
        if parent_id not in by_parent:
            by_parent[parent_id]={"parent_name":name or f"Group-{parent_id}",
                "parent_name_source":"PARENT_ITEM_MATCH" if item_id==parent_id and name else "MEMBER_FALLBACK",
                "active_stock":0.0}
        p=by_parent[parent_id]
        p["active_stock"] += stock
        if item_id==parent_id and name:
            p["parent_name"]=name
            p["parent_name_source"]="PARENT_ITEM_MATCH"

    if len(by_parent) != int(number(summary["inventory_parent_count"],"inventory_parent_count")): fail("Inventory parent count source/report berbeda")
    if negative != int(number(summary["negative_available_rows"],"negative_available_rows")): fail("Negative available rows source/report berbeda")
    if int(number(summary["duplicate_inventory_rows"],"duplicate_inventory_rows")) != 0: fail("Report melaporkan duplicate inventory rows")

    # Orders: complete pagination, stable totalCount, unique IDs, SHIPPED-only set.
    order_export=read_json(orders_path)
    if not isinstance(order_export,dict) or not isinstance(order_export.get("request"),dict) or not isinstance(order_export.get("pages"),list):
        fail("Sales orders JSON harus berbentuk {request:{transaction_date_from,transaction_date_to},pages:[...]}")
    request=order_export["request"]
    if str(request.get("transaction_date_from") or "") != str(summary["period_start_iso"]):
        fail("Sales transaction_date_from pada ekspor tidak sama dengan timestamp awal report")
    if str(request.get("transaction_date_to") or "") != str(summary["period_end_iso"]):
        fail("Sales transaction_date_to pada ekspor tidak sama dengan timestamp akhir report")
    order_pages=pages(order_export["pages"],"Sales orders")
    totals=[]
    for i,p in enumerate(order_pages,1):
        if p.get("totalCount") is not None: totals.append(int(number(p["totalCount"],f"orders page {i}.totalCount")))
    if not totals or len(set(totals)) != 1: fail("Sales totalCount hilang atau berubah antar page")
    all_orders=[x for p in order_pages for x in p["data"]]
    if len(all_orders) != totals[0]: fail(f"Sales rows {len(all_orders)} tidak sama dengan totalCount {totals[0]}")
    for i,p in enumerate(order_pages[:-1],1):
        if len(p["data"]) != 100: fail(f"Sales page {i} tidak penuh sebelum page terakhir")
    if len(order_pages) >= 100 and len(all_orders) < totals[0]: fail("Sales pagination mencapai limit 100 page sebelum totalCount terpenuhi")

    seen=set(); shipped=set()
    for i,o in enumerate(all_orders,1):
        raw=o.get("salesorder_id") or o.get("id")
        oid=str(raw).strip() if raw is not None else ""
        if not oid: fail(f"Sales order row {i}: salesorder_id kosong")
        if oid in seen: fail(f"Duplicate salesorder_id: {oid}")
        seen.add(oid)
        if str(o.get("internal_status") or "").strip().upper()=="SHIPPED": shipped.add(oid)

    detail_list=details_array(read_json(details_path))
    detail_map={}
    for d in detail_list:
        raw=d.get("salesorder_id") or d.get("id")
        oid=str(raw).strip() if raw is not None else ""
        if not oid: fail("Sales detail tanpa salesorder_id")
        if oid in detail_map: fail(f"Duplicate detail salesorder_id: {oid}")
        detail_map[oid]=d
    if set(detail_map) != shipped:
        miss=sorted(shipped-set(detail_map))[:10]; extra=sorted(set(detail_map)-shipped)[:10]
        fail(f"Detail coverage tidak cocok. Missing={miss}; extra/non-SHIPPED={extra}")

    # Raw SHIPPED detail aggregation by item_group_id, falling back to item_id.
    sold=defaultdict(float); line_count=0
    for oid in sorted(shipped):
        items=detail_map[oid].get("items")
        if not isinstance(items,list) or not items: fail(f"Order SHIPPED {oid}: items[] kosong")
        positive=0
        for n,line in enumerate(items,1):
            raw_qty=line.get("qty_in_base") if line.get("qty_in_base") is not None else line.get("qty")
            if raw_qty is None: fail(f"{oid} line {n}: qty_in_base/qty kosong")
            qty=number(raw_qty,f"{oid} line {n} quantity")
            if qty < 0: fail(f"{oid} line {n}: quantity negatif")
            if qty==0: continue
            raw_item=line.get("item_id")
            item_id=str(raw_item).strip() if raw_item is not None else ""
            raw_group=line.get("item_group_id")
            group=str(raw_group).strip() if raw_group is not None and str(raw_group).strip() else ""
            parent_id=group or item_id
            if not parent_id: fail(f"{oid} line {n}: item_group_id/item_id kosong")
            if parent_id not in by_parent: fail(f"{oid} menggunakan parent {parent_id} yang tidak ada dalam inventory")
            sold[parent_id] += qty
            positive += 1
            line_count += 1
        if positive==0: fail(f"Order SHIPPED {oid}: tidak ada quantity positif")

    if len(shipped) != int(number(summary["orders_counted"],"orders_counted")): fail("Unique SHIPPED order count source/report berbeda")
    if line_count != int(number(summary["sales_lines_counted"],"sales_lines_counted")): fail("Sales line count source/report berbeda")
    if not close(sum(sold.values()),number(summary["total_units_sold"],"total_units_sold")): fail("Total units source/report berbeda")
    if set(by_parent) != set(report): fail("Set parent_id source inventory dan report berbeda")

    threshold=number(summary["doi_critical_threshold"],"doi_critical_threshold")
    counts=Counter(); mismatch=[]
    for pid,src in by_parent.items():
        row=report[pid]
        quantity=sold.get(pid,0.0); velocity=quantity/30.0
        doi=999.0 if quantity==0 else src["active_stock"]/velocity
        status="DEAD_STOCK" if quantity==0 else ("KRITIS" if doi <= threshold else "AMAN")
        expected={
            "parent_name":src["parent_name"],
            "parent_name_source":src["parent_name_source"],
            "total_sold_30d":quantity,
            "active_stock":src["active_stock"],
            "sales_velocity_per_day":round(velocity,2),
            "days_of_inventory":999.0 if quantity==0 else round(doi,2),
            "status_stok":status,
        }
        for field,want in expected.items():
            actual=row.get(field,"")
            if isinstance(want,str):
                ok=str(actual).strip()==want
            else:
                ok=close(number(actual,f"{pid}.{field}"),want,0.011 if field in {"sales_velocity_per_day","days_of_inventory"} else TOL)
            if not ok: mismatch.append(f"{pid} {field}: report={actual!r}, source={want!r}")
        counts[status] += 1
    if mismatch: fail("Perbedaan produk/source:\n- " + "\n- ".join(mismatch[:30]))

    name_counts=Counter(p["parent_name_source"] for p in by_parent.values())
    summary_checks={
        "parent_names_from_master":name_counts["PARENT_ITEM_MATCH"],
        "parent_names_fallback":name_counts["MEMBER_FALLBACK"],
        "critical_products":counts["KRITIS"],
        "safe_products":counts["AMAN"],
        "dead_stock_products":counts["DEAD_STOCK"],
    }
    for field,want in summary_checks.items():
        if int(number(summary[field],field)) != want: fail(f"Summary {field} source/report berbeda")

    return [
        "SOURCE_RECONCILIATION=PASS",
        f"INVENTORY_ROWS={len(inv_rows)}",
        f"INVENTORY_PARENTS={len(by_parent)}",
        f"SHIPPED_ORDERS={len(shipped)}",
        f"SHIPPED_DETAIL_RECORDS={len(detail_list)}",
        f"SALES_LINES={line_count}",
        f"PRODUCTS_MATCHED={len(report)}",
        f"STATUS_COUNTS=KRITIS:{counts['KRITIS']},AMAN:{counts['AMAN']},DEAD_STOCK:{counts['DEAD_STOCK']}",
        f"PARENT_NAMES_FROM_MASTER={name_counts['PARENT_ITEM_MATCH']}",
        f"PARENT_NAMES_FALLBACK={name_counts['MEMBER_FALLBACK']}",
        "NOTE=Perbandingan menggunakan ekspor API Jubelio yang independen dan disanitasi."
    ]

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--report",required=True,type=Path)
    ap.add_argument("--inventory",required=True,type=Path)
    ap.add_argument("--orders",required=True,type=Path)
    ap.add_argument("--details",required=True,type=Path)
    args=ap.parse_args()
    try:
        for line in reconcile(args.report,args.inventory,args.orders,args.details): print(line)
        return 0
    except Exception as exc:
        print(f"SOURCE_RECONCILIATION=FAIL: {exc}",file=sys.stderr)
        return 1
if __name__=="__main__": raise SystemExit(main())
