# Production Verification Checklist

This checklist separates internal code/data-shape checks from independent reconciliation against Jubelio source records. A successful workflow execution alone is not proof that every source record has been counted correctly.

## Release status

Do not activate the schedule trigger for unattended production until every mandatory gate below is complete.

## Gate 0 — Credential and access security (mandatory)

- [ ] Rotate the Jubelio credential. An existing tracked workflow JSON contains inline authentication material. Treat the old credential as exposed, even if the repository is private.
- [ ] Configure the login stage using an approved n8n secret/credential mechanism.
- [ ] Remove all literal credentials from workflow exports and tracked files. Do not commit workflow exports containing tokens, passwords, or customer data.
- [ ] Because the old value was committed to Git, rotate it first, then arrange repository history cleanup for all affected branches/tags if appropriate; redacting only the latest file does not erase earlier commits.
- [ ] Confirm the login response returns a non-empty access token. Never store or paste the access token in the child workflow input fields manually.

The patcher intentionally preserves the source login node. It does not implement credential migration.

## Gate 1 — n8n wiring (mandatory)

- [ ] Import the latest Inventory Worker and Sales Detail Worker from this branch.
- [ ] Confirm Inventory Worker trigger fields: `token` string and `inventory_page_size` number.
- [ ] Confirm Sales Worker trigger fields: `token` string, `batch_index` number, and four date/window string fields.
- [ ] In Parent, select each child workflow from the n8n workflow selector. Do not retain stale IDs from an exported JSON.
- [ ] Confirm the Parent passes the login token to both workers.
- [ ] Confirm Sales Worker is invoked sequentially once per date window; no overlapping manual Parent executions during tests.
- [ ] Keep Parent and both workers inactive until all gates pass.

## Gate 2 — API completeness and rate handling

Expected current configuration in this branch:

- Inventory: page size 200, 600 ms request interval, up to 3 retries with 5-second wait.
- Sales list: page size 100, 1,000 ms request interval, up to 3 retries with 5-second wait.
- Sales details: one request per batch, 500 ms batch interval, up to 3 retries with 5-second wait.

For a validation execution, record:
- [ ] Inventory page count, request count, last-page row count, total SKU rows, unique parent count, duplicate inventory rows, negative stock rows.
- [ ] Each sales window index 1–30 completed exactly once.
- [ ] For every sales list response, all pages were received and the same API `totalCount` was verified across pages.
- [ ] Only `internal_status = SHIPPED` orders proceeded to detail retrieval.
- [ ] Every requested SHIPPED order has exactly one detail response; missing/duplicate detail records fail the run.
- [ ] No unhandled HTTP 429/5xx errors remain. If 429 persists, lower pacing further and identify the exact child HTTP node before changing any business logic.

## Gate 3 — Internal report checks

Before the first candidate run, make a copy of the target tab and replace its header row with the exact tab-separated header in `REPORT_HEADERS.tsv`. Do not leave the old `parent_mapping_conflicts` header as a substitute for `parent_mapping_validation`.

After importing the updated Parent and running once:

- [ ] Google Sheet contains exactly one first data row with `record_type = EXECUTION_SUMMARY`.
- [ ] All product rows have `record_type = PRODUCT`; run-level counters are blank on product rows and appear once in the summary row.
- [ ] Product row count equals `total_products` and `inventory_parent_count`.
- [ ] Status totals satisfy `KRITIS + AMAN + DEAD_STOCK = total_products`.
- [ ] No duplicate `parent_id` values.
- [ ] `sales_windows_received = sales_windows_expected`.
- [ ] `period_start_iso` and `period_end_iso` differ by exactly 30 × 24 hours.
- [ ] `inventory_rows_read >= inventory_parent_count`.
- [ ] `unmapped_sales_lines = 0` and `parent_mapping_validation = PASS_PARENT_IDS_EXIST_IN_INVENTORY`.
- [ ] Every product row has `parent_name_source` set to `PARENT_ITEM_MATCH` or `MEMBER_FALLBACK`; review all `MEMBER_FALLBACK` rows.
- [ ] `parent_names_from_master + parent_names_fallback = inventory_parent_count`; review every fallback name to confirm it is an acceptable product display name.
- [ ] DOI is sorted ascending; when DOI ties, velocity is sorted descending.
- [ ] Telegram counts and product counts match the Execution Summary and PRODUCT rows.
- [ ] Telegram title says DOI terendah/prioritas restock, not fastest sales velocity.

Export the report tab as CSV and run:

```bash
python scripts/validate_report_csv.py Velocity_Report.csv
python scripts/reconcile_report_sources.py --report Velocity_Report.csv --inventory inventory-pages.json --orders sales-orders.json --details shipped-details.json
```

The first script checks internal CSV consistency only. The second script independently recalculates inventory parents, all-warehouse stock, SHIPPED orders, detail coverage, line quantities, velocity, DOI, and status from sanitized source exports. A source reconciliation PASS is the evidence required before a reviewer may approve the report as source-matched.

## Gate 4 — Independent source reconciliation (mandatory)

Use source data from the exact same rolling timestamp/window as the report. Keep tokens and customer personal information out of the extracts.

Required source extracts:

1. **Inventory** — every page, with `item_id`, `item_code`, `item_name`, `item_group_id`, and `total_stocks.available`; if the API response lacks the total field, include all `location_stocks[].available` values.
2. **Sales order list** — every page for the exact 30-day window, with `totalCount`, `salesorder_id`, `internal_status`, and transaction date. Wrap this export as `{\"request\":{\"transaction_date_from\":\"<exact period_start_iso>\",\"transaction_date_to\":\"<exact period_end_iso>\"},\"pages\":[...]}` so the reconciliation script can verify the queried window.
3. **Sales order details** — details for all SHIPPED order IDs, with `salesorder_id` and each item's `item_id`, `item_group_id`, `qty_in_base`, and `qty`.

Reconcile:
- [ ] Inventory source row count equals the worker's `inventory_rows_read`.
- [ ] Aggregate inventory parent count equals the worker's `inventory_parent_count`.
- [ ] For every sampled parent, available stock equals the sum of all child SKU available quantities across all warehouses.
- [ ] Review `parent_names_fallback`: a fallback means no inventory row had `item_id = parent_id`, so the name was taken from a member SKU; verify such names are acceptable.
- [ ] The number of unique SHIPPED orders equals `orders_counted`; no PENDING/cancelled/non-SHIPPED order is included.
- [ ] Detail coverage equals the count of requested SHIPPED order IDs.
- [ ] Total counted sales lines equal the worker's `sales_lines_counted`.
- [ ] For each sampled parent, sum order detail quantity using `qty_in_base` first and `qty` only as fallback; group by `item_group_id`, or standalone `item_id` when group is missing.
- [ ] Recompute velocity = 30-day quantity / 30.
- [ ] Recompute DOI = available stock / exact velocity; for zero sales, confirm agreed DOI 999 / DEAD_STOCK behaviour.
- [ ] Recompute status using the exact unrounded DOI and configured threshold.
- [ ] Test at least: a critical item, a safe item, a zero-sales item with stock, a zero-stock item with sales, a variant family with several child SKUs, and a standalone SKU.

Only set `source_reconciliation_status` to a verified state after these independent comparisons pass. Do not change this status manually just to make the report look green.

## Gate 5 — Failure and recovery tests (mandatory)

Run controlled tests in a copy/staging sheet, not the live report tab:

- [ ] Expired/invalid token: run fails before any report clear/write.
- [ ] Incomplete inventory pagination: run fails and previous report remains intact.
- [ ] Incomplete sales `totalCount` pagination: run fails and previous report remains intact.
- [ ] Missing order detail: run fails and previous report remains intact.
- [ ] Sales line mapped to unknown inventory parent: run fails and previous report remains intact.
- [ ] Temporary 429: retry works or run fails clearly without sending a success Telegram alert.
- [ ] Google Sheets append failure after one or more batches: recovery procedure restores the last complete report and prevents a partial report from being treated as current.
- [ ] Telegram is sent only after the full report is published successfully.

**Known publishing limitation:** the current flow clears the target tab before appending product batches. An append failure after clearing can leave a partial report. A staging/rollback or atomic-publish workflow must be added and tested before unattended production activation.

## Go-live criteria

Go-live is permitted only when Gates 0–5 are checked, the source reconciliation has been independently reviewed, the failure recovery path is demonstrated, and the owner accepts the runtime/API quota behaviour. Until then, keep the schedule trigger inactive and treat the report as a validation output.
