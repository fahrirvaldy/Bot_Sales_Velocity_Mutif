# Compact Worker Integration Guide

Branch: `hardening/production-readiness-2026-12-09`

Run static package checks locally with `python scripts/validate_compact_workers.py` before importing the generated workflow. The check parses workflow JSON, checks node connections and embedded JavaScript syntax, runs the parent patcher against the committed baseline, and verifies login-node preservation. It does not contact live services.

## Components

- `Jubelio Sales Velocity & DOI Monitor (Production v2 - Parent Product).json`: stable parent source export. The patcher generates a separate compact parent file locally; this committed source file is not overwritten.
- `Jubelio Inventory Compact Worker (Child).json`: fetches all inventory pages, validates pagination, aggregates stock from all warehouses, and returns both stock-by-parent and item/SKU-to-parent lookup maps.
- `Jubelio Sales Detail Compact Worker (Child).json`: handles one date window, validates sales pagination against `totalCount`, filters `internal_status = SHIPPED`, fetches details, and returns compact line keys (`item_id`, `item_code`, `item_group_id`, `qty`) per order. The parent uses both lookup maps to compare `item_id`, `item_code`, and `item_group_id` before calculating velocity; conflicting or unmapped sales lines stop the run before Google Sheets is cleared.
- `scripts/apply_compact_worker_patch.py`: patches a local parent export. It asserts that the existing Jubelio login node is unchanged.

## Worker trigger inputs

The trigger node in each Worker must use **Define using fields below**.

Inventory Worker fields:

| Name | Type |
|---|---|
| `token` | String |
| `inventory_page_size` | Number |

Sales Detail Worker fields:

| Name | Type |
|---|---|
| `token` | String |
| `batch_index` | Number |
| `window_start` | String |
| `window_end` | String |
| `nominal_window_start` | String |
| `nominal_window_end` | String |

The workers do not perform a Jubelio login. Parent passes the access token and date/page parameters. Do not paste credentials or a token into a Worker manually.

## Rate-control settings in this branch

- Inventory pagination interval: 500 ms; HTTP retry: 3 attempts with 10-second wait.
- Sales list pagination interval: 1,500 ms; HTTP retry: 3 attempts with 10-second wait.
- Sales detail batching: 2 requests per batch, 2,000 ms between batches; HTTP retry: 3 attempts with 10-second wait.

These are conservative starting settings after the reported HTTP 429 error. A 429 can still occur if the company account is under load or if other workflows/apps are calling the API. If 429 continues, stop repeated manual executions and review the exact failing HTTP node and timestamps before changing the rate again.

## Apply locally

1. Download/clone this branch.
2. Use the **original Production v2 Parent export** that was used as the input to the earlier compact patch and that still contains the node `Code - Generate 5-Day Order Windows`. Keep the export on your own computer because it contains the current login configuration. Back up the currently running compact Parent separately. Do not pass an already-patched compact Parent export to this baseline patcher; it expects the original node layout.
3. If earlier compact Workers already exist in n8n, rename those previous versions (for example, add `- previous` to their names) or update them in place. Then import the two updated Worker JSON files into the same n8n workspace/project as Parent so you can clearly identify the hardened versions.
4. Open each Worker's `When Executed by Another Workflow` node and configure the fields listed above. Save both Workers.
5. Run `python scripts/validate_compact_workers.py` locally and confirm it exits successfully.
6. Run the local patcher against that original local Parent export:

```bash
python scripts/apply_compact_worker_patch.py \
  "Jubelio Sales Velocity & DOI Monitor (Production v2 - Parent Product).json" \
  "Jubelio Sales Velocity & DOI Monitor (Compact Workers).json"
```

7. Import the generated `Jubelio Sales Velocity & DOI Monitor (Compact Workers).json` as a new workflow.
8. In both Parent `Execute Workflow` nodes, select the imported Worker using the n8n workflow picker. Do not rely on the example workflow IDs embedded in the JSON; import may assign different IDs.
9. Confirm the Parent's Jubelio login node remains unchanged. Do not copy credentials into either Worker.

## Google Sheets layout required by the generated Parent

The Parent writes product-level rows to the configured `Velocity_Report` tab and writes one run-level summary row to a separate tab named `Execution_Summary`.

Create the `Execution_Summary` tab in the target spreadsheet before testing. Its first row must contain these headers in this exact order:

```text
updated_at,period_start,period_end,products_total,products_critical,products_safe,products_dead_stock,orders_counted,sales_lines_counted,inventory_rows_read,inventory_pages_read,inventory_requests_read,inventory_parent_count,duplicate_orders_across_windows,unmapped_sales_lines,parent_mapping_conflicts,total_units_sold,sales_windows_count,reconciliation_status
```

The `Velocity_Report` tab should contain these product-level headers:

```text
updated_at,parent_id,parent_name,total_sold_30d,sales_velocity_per_day,active_stock,days_of_inventory,status_stok
```

Back up the current sheet before changing its header row. Remove old run-level columns from `Velocity_Report`; those fields now belong in `Execution_Summary`. The generated workflow clears data rows but retains each tab's header row.

## Test in a staging spreadsheet first

1. Make a copy of the production spreadsheet.
2. Use the copy's spreadsheet ID in Parent `Set Config` during validation.
3. Confirm the two Execute Workflow nodes select the correct imported workers.
4. Keep Parent inactive until the manual test is ready. Do not activate either Worker as a scheduled workflow.
5. Execute Parent once. Check that the report contains one row per inventory parent and the summary tab contains exactly one row.
6. Confirm the internal summary reports `reconciliation_status = PASS`. This means internal order-to-product unit totals reconciled; it does not by itself prove source-system correctness.
7. Complete the external Jubelio sample checks in `PRODUCTION_READINESS_CHECKLIST.md` before moving the production spreadsheet ID back into Set Config.

## Flow

```
Schedule Trigger
  -> Set Config
  -> Freeze exact rolling 30-day window
  -> Existing Jubelio Login node (unchanged)
  -> Inventory Worker (once)
  -> Generate daily sales windows (30 by default)
  -> Sales Detail Worker (once per window, sequentially)
  -> Validate item/SKU/group mapping against inventory
  -> Calculate Velocity & DOI
  -> Clear/write Velocity_Report in 500-row batches
  -> Build/clear/write one Execution_Summary row
  -> Telegram notification
```

## Important limitations

- Successful execution data is not saved by the parent or workers; failed execution data is retained. Export execution evidence before clearing any manual test data.
- Inventory pagination has no documented `totalCount` in the API YAML. The worker therefore requires full pages until a final partial/empty page is observed and stops at its configured page bound.
- Sales list pagination is checked using `totalCount`; it still uses the existing page size of 100.
- The one-second overlap at daily window boundaries is deduplicated by order ID. Duplicate order detail signatures must match; otherwise the calculation fails.
- Synthetic tests are not a live test of this n8n Cloud workspace, Jubelio account, or Google Sheet.
