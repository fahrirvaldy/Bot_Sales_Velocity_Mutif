# Production Readiness and Reconciliation Checklist

Branch: `hardening/production-readiness-2026-12-09`

## 1. What a successful run proves

The generated Parent has internal checks for:

- Exactly 30 x 24 hours in the rolling period.
- Daily windows with the configured one-second overlap and sequential batch indexes.
- Sales list completeness against each window's API `totalCount`.
- Shipped-only inclusion using `internal_status = SHIPPED`.
- Detail responses present for every shipped order selected from the list.
- Quantity preference: `qty_in_base`, falling back to `qty`.
- Inventory completeness using full pages and a final partial/empty page.
- Stock aggregation across all warehouses.
- Cross-checking each sales line's `item_id`, `item_code`, and `item_group_id` against inventory mappings.
- Consistency of duplicate order details in overlapping windows.
- Equality between unique-order units and aggregated product units.
- Product status counts adding to the total parent count.

A successful run with `reconciliation_status = PASS` establishes these internal invariants for that execution. It does **not** independently prove that the API source records match the intended business transactions or that all master data in Jubelio is correct.

## 2. Pre-test safeguards

- Export and back up the current Parent workflow.
- Copy the production Google spreadsheet; perform validation against the copy.
- Keep the generated Parent inactive until the first controlled manual run.
- Configure the Worker trigger fields exactly as listed in `COMPACT_WORKER_INTEGRATION_GUIDE.md`.
- Select the actual imported Worker workflows from each Parent Execute Workflow dropdown.
- Create the `Execution_Summary` tab and use the exact header row from the integration guide.
- Ensure the product tab contains only the product-level headers from the integration guide.
- Confirm the staging spreadsheet ID is configured in Parent. Do not clear or append into the production sheet during reconciliation.

## 3. Source reconciliation evidence required

Capture the following evidence from the same frozen 30-day period and timezone shown in the report.

### Inventory

1. Export or obtain a Jubelio inventory snapshot that includes `item_id`, `item_code`, `item_name`, `item_group_id`, and available stock fields.
2. Compare the API/workflow total row count with the source inventory export. The workflow's `inventory_rows_read` should equal the number of unique inventory item IDs.
3. Compare the workflow's `inventory_parent_count` with an independently prepared distinct-parent count using `item_group_id`, falling back to `item_id` for standalone items.
4. Select at least 20 inventory items across different pages, including grouped and standalone items. Compare all-warehouse available stock in the source with the workflow's stock contribution.
5. Compare at least 10 parent totals by summing all their child/standalone item available stock in the source export.

Record the sample item IDs, parent IDs, source stock, workflow stock, and difference. Every difference must be explained before release.

### Sales orders

1. Export or retrieve the source sales-order list for the exact same 30-day period, including `salesorder_id`, `transaction_date`, and `internal_status`.
2. Count records with `internal_status = SHIPPED`; compare with `orders_counted`.
3. Confirm that orders in other statuses are excluded.
4. Select at least 20 shipped orders, including orders close to daily window boundaries. Compare order IDs and statuses with the worker output.
5. For at least 20 selected shipped orders, compare every item line's `item_id`, `item_code`, `item_group_id`, and quantity. Confirm that `qty_in_base` is used where present and `qty` is used only when `qty_in_base` is absent/null.
6. Confirm that the workflow's `sales_lines_counted` uses positive-quantity detail lines, not the number of order headers.

Record order IDs and line-level source/workflow quantities. Do not share API tokens, credentials, or customer personal data in the evidence file.

### Product aggregation and DOI

1. Select at least 20 parent products from the output, covering:
   - a critical product with DOI below or equal to 14,
   - an active-stock product with DOI above 14,
   - a product with no sales during the window,
   - a grouped product with several child SKUs,
   - a standalone product.
2. Independently sum the selected parents' shipped quantities from source order details.
3. Independently sum their available stock across all warehouses.
4. Recalculate:
   - velocity = shipped quantity in the 30-day window / 30
   - DOI = available stock / unrounded velocity
   - no-sales rule: DOI 999 and `DEAD_STOCK`
   - positive-sales status: `KRITIS` when exact DOI <= 14, otherwise `AMAN`
5. Compare results using the unrounded velocity for DOI and status; displayed rounding must not decide the status.
6. Confirm output row count = inventory parent count and product parent IDs are unique.

## 4. Automated consistency checks in the generated report

The `Execution_Summary` tab must contain exactly one data row per run with:

- `reconciliation_status = PASS`
- `products_total = inventory_parent_count`
- `products_total = products_critical + products_safe + products_dead_stock`
- `orders_counted` equals the number of unique shipped order IDs after overlap deduplication
- `sales_lines_counted` equals positive-quantity detail lines on unique shipped orders
- `total_units_sold` equals the sum of product-level `total_sold_30d`
- `duplicate_orders_across_windows` is reported as a run-level count
- `unmapped_sales_lines = 0` and `parent_mapping_conflicts = 0`; otherwise calculation must fail before sheet clearing

The `Velocity_Report` tab must have one row per parent product. Run-level counts must not be repeated on every product row.

## 5. Operational acceptance

Before activation:

- Complete one successful manual run against the staging spreadsheet.
- Verify the product row count, summary row count, Telegram totals, and selected source reconciliations.
- Confirm a deliberately invalid mapping fixture fails before the old report is cleared.
- Confirm a deliberately incomplete sales-pagination fixture fails before the old report is cleared.
- Review the HTTP execution history for 429 responses. If any remain, do not increase concurrency; inspect the failing endpoint and other concurrent API usage.
- Run a second staging execution and compare counts and selected stable products. Differences must be attributable to source changes or the rolling-window timestamp.
- Back up the production spreadsheet and workflow before cutover.

## 6. Release decision

Do not label the workflow production-ready until all of the following are true:

- Code/connection validation passes.
- Worker trigger fields and Parent workflow references are correct in the actual n8n workspace.
- One staging execution completes without pagination, mapping, retry, or Sheets errors.
- Source reconciliation has zero unexplained differences for the checked inventory, orders, order lines, and selected parent totals.
- Execution summary and product rows reconcile exactly.
- No 429 error occurs during the accepted staging runs.
- Production spreadsheet target and schedule are confirmed by the owner.

A production release decision requires the above evidence. A Telegram message and a successful Google Sheets append alone are not sufficient evidence of data correctness.
