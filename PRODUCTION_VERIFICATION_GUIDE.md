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
- An independent source-to-report reconciliation script is provided at
  `scripts/verify_sales_velocity_report.py`.

These settings reduce request pressure; they do not guarantee that a 429 response
cannot occur. If 429 persists, stop repeat runs and inspect other simultaneous API
traffic before increasing the request interval further.

## Source exports required for a complete reconciliation

Create these four files from the same exact execution window. Keep timestamps and IDs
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
- [ ] The exact target spreadsheet ID and tab names have been confirmed.
- [ ] One manual run completes without HTTP 429, missing pages, missing details, or mapping errors.
- [ ] The independent reconciliation script prints `RECONCILIATION PASS`.
- [ ] Sheet row count equals the complete parent count (currently reported as 1,255).
- [ ] Telegram summary counts match the reconciled sheet and execution summary.
- [ ] A second consecutive run is checked for stable counts when source data has not materially changed.
- [ ] Only then activate the Parent workflow; children stay callable by the Parent and need not be scheduled independently.

## What the current Telegram output proves — and does not prove

The user-provided run reports 1,255 parents, 11,406 inventory rows over 58 pages,
3,032 SHIPPED orders, 3,587 positive sales lines, zero detected duplicate orders,
zero unmapped sales lines, and zero mapping conflicts. The category subtotal
2 + 159 + 1,094 equals 1,255. Those are internally consistent execution results.
They are not an independent proof of source completeness or correct mapping; the
source export reconciliation above is still required.
