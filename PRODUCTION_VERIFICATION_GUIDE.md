# Production Verification Guide — Jubelio Sales Velocity & DOI

This guide is the release gate for `production/verification-hardening`.
It does not certify the workflow by itself; it defines the evidence required
before activation.

## Current deployment shape

- Parent workflow: coordinates login, inventory worker, 30 rolling daily sales windows,
  calculation, Google Sheets, and Telegram.
- Inventory child: fetches every inventory page and aggregates stock across all warehouses.
- Sales child: fetches daily order lists, accepts only `internal_status = SHIPPED`,
  fetches detail records, and returns compact per-order / per-parent quantities.
- Parent and children must remain inactive while configuration and reconciliation are in progress.

## Required security gate

The existing repository workflow export contains a Jubelio login secret embedded in
the HTTP Request body. Treat that credential as compromised because it has been stored
in version control. Rotate the Jubelio password/session immediately and do not reuse
the exposed value. Before production, replace the inline secret with a supported
n8n Cloud secret/credential mechanism. Do not commit a live username, password, token,
or exported execution payload containing authentication headers.

Removing a secret from the latest JSON file does not remove it from prior Git commits.
Repository history cleanup and any changes to the protected main branch require the
repository owner's explicit approval. This work branch does not modify main.

## Changes in this hardening branch

- Inventory API pagination interval increased to 1,000 ms.
- Sales list pagination interval increased to 1,500 ms.
- Sales detail batching reduced to 3 requests per batch with a 1,500 ms interval.
- Retry enabled on inventory, sales list, and sales detail HTTP nodes (3 tries,
  5,000 ms wait).
- A one-second wait was added before each daily sales worker returns to the parent,
  to avoid immediately bursting the next day's first request.
- Telegram wording now says "Prioritas Restock (DOI terendah)" so the list is not
  misrepresented as a pure velocity ranking.
- The patched parent writes product-level fields to `Velocity_Report` and one
  execution-level row to a separate `Execution_Summary` tab.
- An independent source-to-report reconciliation script is provided at
  `scripts/verify_sales_velocity_report.py`.

These settings reduce request pressure; they do not guarantee that a 429 response
cannot occur. If 429 persists, stop repeat runs and inspect other simultaneous API
traffic before increasing the request interval further.

## Import and configure the hardened workflows

1. Export a backup of the current Parent and both child workflows from n8n.
2. Rotate the Jubelio login credential. Replace both literal login fields with
   references to a supported n8n Cloud secret/credential mechanism before exporting
   the Parent JSON used by the patcher. The patcher intentionally refuses literal
   email/password values.
3. Import the updated Inventory and Sales child JSON files from this branch. Their
   trigger input definitions are now included in the JSON. After import, open each
   trigger node and confirm the fields appear; n8n may assign new workflow IDs.
4. Start from the stable pre-worker Parent export, not a Parent that has already been
   patched to call the child workflows. Run the patcher locally against that export.
   The patcher preserves the login node exactly and leaves the Parent inactive.
5. Import the generated Parent as a separate copy. In both Execute Workflow nodes,
   select the newly imported child workflows from the n8n workflow list; do not rely
   on the IDs stored in the exported JSON.
6. Create the `Execution_Summary` tab and replace the header row of `Velocity_Report`
   with the exact schemas listed below. Set `period_start` and `period_end` in
   `Execution_Summary` to plain-text format so their ISO-8601 offsets remain intact.
7. Keep all three workflows inactive until the first manual Parent run and source
   reconciliation pass.

The patcher creates a new Parent JSON file locally; it does not edit the n8n workspace
or activate workflows. Import and workflow selection remain explicit operator steps.

## Source exports required for a complete reconciliation

Create these five files from the same exact execution window. Keep timestamps and IDs
unchanged. Remove authorization headers, tokens, email addresses, and other secrets
before sharing.

1. `inventory_pages.json`: every response page from GET `/inventory/`, with each
   page retaining its `data[]` envelope. Use the actual configured page size
   (normally 200). Include the final partial or empty page that proves pagination ended.
2. `sales_windows.json`: the raw order-list pages for every daily date window. Each
   array entry must include `batch_index`, `window_start`, `window_end`,
   `nominal_window_start`, `nominal_window_end`, and `pages[]`. Each page must
   retain `data[]` and `totalCount`. Include both SHIPPED and non-SHIPPED orders,
   because the audit independently checks the status filter and page totals.
3. `sales_order_details.json`: one raw detail response for every unique SHIPPED
   `salesorder_id` in the union of the daily windows. Each detail must retain
   `salesorder_id` and `items[]`, including `item_id`, `item_group_id`,
   `qty_in_base`, and `qty` where present.
4. `Velocity_Report.csv`: a CSV export of the product report tab from Google Sheets.
5. `Execution_Summary.csv`: a CSV export of the one-row execution summary tab.

The patched parent expects a tab named `Execution_Summary`. Create this tab in the
target spreadsheet and add these exact headers in row 1 before importing/running the
patched Parent workflow:

```text
record_type,updated_at,period_start,period_end,window_days,product_parent_count,critical_count,safe_count,dead_stock_count,orders_counted,sales_lines_counted,inventory_rows_read,inventory_pages_read,inventory_parent_count,duplicate_orders_across_windows,unmapped_sales_lines,parent_mapping_conflicts,total_units_sold
```

The product tab `Velocity_Report` should have these headers in row 1:

```text
updated_at,parent_id,parent_name,total_sold_30d,sales_velocity_per_day,active_stock,inventory_item_count,days_of_inventory,status_stok
```

Do not use a different date window for any of these files. The window must be exactly
30 x 24 hours. Daily request windows overlap by one second; duplicate order IDs across
windows are counted once and their compact contents must agree.

## Run independent reconciliation

From a machine with Python 3:

```bash
python scripts/verify_sales_velocity_report.py \
  --inventory-pages inventory_pages.json \
  --sales-windows sales_windows.json \
  --sales-details sales_order_details.json \
  --report-csv Velocity_Report.csv \
  --summary-csv Execution_Summary.csv \
  --window-start "YYYY-MM-DDTHH:MM:SS.000+07:00" \
  --window-end "YYYY-MM-DDTHH:MM:SS.000+07:00" \
  --inventory-page-size 200 \
  --sales-page-size 100 \
  --chunk-days 1 \
  --doi-threshold 14
```

First run the script's deterministic self-test:

```bash
python scripts/verify_sales_velocity_report.py --self-test
```

A successful full run prints `RECONCILIATION PASS`. Any missing page, missing detail,
duplicate item ID, missing parent, quantity mismatch, status mismatch, or difference
in a product's stock / sales / velocity / DOI causes a failure.

## Expected business rules under the current approved specification

- Sales source: only orders with `internal_status` exactly `SHIPPED` after trim and
  case normalization.
- Time range: exactly 30 x 24 hours ending at the frozen execution timestamp
  (Asia/Jakarta display; ISO timestamps retain their offsets).
- Stock: all warehouses; use `total_stocks.available` when present, otherwise sum
  `location_stocks[].available`.
- Product parent: `item_group_id`, otherwise standalone `item_id`.
- Quantity: `qty_in_base`, falling back to `qty` only when the former is null/missing.
- Velocity: positive sold quantity / 30 days.
- DOI: active stock / exact (unrounded) velocity; round to two decimals for display.
- Current classification: no sales in the period => DOI 999 and `DEAD_STOCK`;
  otherwise DOI <= 14 => `KRITIS`; otherwise `AMAN`.
- Duplicate orders at one-second boundaries are counted once.

Changing the no-sales / zero-stock classification is a business-rule change and must
be approved separately; do not alter it as part of technical verification.

## Release acceptance checklist

- [ ] New Jubelio credentials have been rotated and are not embedded in JSON.
- [ ] Parent references the actual imported child workflow IDs in the user's n8n project.
- [ ] Both child trigger nodes define the input fields expected by their validation Code nodes.
- [ ] The exact target spreadsheet ID has been confirmed.
- [ ] `Velocity_Report` and `Execution_Summary` tabs have the required header rows.
- [ ] One manual run completes without HTTP 429, missing pages, missing details, or mapping errors.
- [ ] The independent reconciliation script prints `RECONCILIATION PASS`.
- [ ] Sheet row count equals the complete parent count (currently reported as 1,255).
- [ ] Telegram summary counts match the reconciled sheet and execution summary.
- [ ] The report tab contains product-level fields only; global run diagnostics live in `Execution_Summary`.
- [ ] A second consecutive run is checked for stable counts when source data has not materially changed.
- [ ] Only then activate the Parent workflow; children stay callable by the Parent and need not be scheduled independently.

## What the current Telegram output proves — and does not prove

The user-provided run reports 1,255 parents, 11,406 inventory rows over 58 pages,
3,032 SHIPPED orders, 3,587 positive sales lines, zero detected duplicate orders,
zero unmapped sales lines, and zero mapping conflicts. The category subtotal
2 + 159 + 1,094 equals 1,255. Those are internally consistent execution results.
They are not an independent proof of source completeness or correct mapping; the
source export reconciliation above is still required.
