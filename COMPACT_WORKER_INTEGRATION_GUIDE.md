# Compact Worker Integration Guide

Branch: `arch/compact-daily-sales-aggregation`

## Added child workflows

- `Jubelio Inventory Compact Worker (Child).json`: fetches inventory pages, checks pagination completeness and duplicate IDs, aggregates available stock across all warehouses, and returns stock totals by parent product.
- `Jubelio Sales Detail Compact Worker (Child).json`: processes one daily sales window, validates sales pagination against `totalCount`, filters `internal_status = SHIPPED`, fetches order details in batches of five with a one-second interval, and returns parent quantities by order.
- `scripts/apply_compact_worker_patch.py`: locally patches the parent workflow export. It preserves the existing `HTTP Request - Jubelio Login` node and refuses to write output if that node changes.

## Apply locally

1. Download/clone this branch.
2. Export the existing parent workflow from n8n. Keep that export local; it contains the current login node.
3. Import the two child workflows into the same n8n Cloud workspace:
   - `Jubelio Inventory Compact Worker (Child).json`
   - `Jubelio Sales Detail Compact Worker (Child).json`
4. Run the local patch script against your downloaded parent export:

```bash
python scripts/apply_compact_worker_patch.py \
  "Jubelio Sales Velocity & DOI Monitor (Production v2 - Parent Product).json" \
  "Jubelio Sales Velocity & DOI Monitor (Compact Workers).json"
```

5. Import `Jubelio Sales Velocity & DOI Monitor (Compact Workers).json` into n8n.
6. Open the two Execute Workflow nodes. Confirm/select the imported child workflows by name:
   - `Jubelio Inventory Compact Worker`
   - `Jubelio Sales Detail Compact Worker`

   n8n may assign new internal workflow IDs on import. If the stored ID does not resolve, select the matching workflow in the node dropdown. Do not modify the login node.
7. Keep all three workflows inactive until the first manual execution completes and passes the checks below. Activate only the parent after successful validation.

## Parent flow after patch

```
Schedule Trigger
  -> Set Config
  -> Freeze exact rolling 30-day window
  -> Existing Jubelio Login node (unchanged)
  -> Inventory worker (once)
  -> Generate daily sales windows (30 by default)
  -> Sales detail worker (once per window; wait for each child)
  -> Calculate Velocity & DOI
  -> Existing Google Sheets and Telegram reporting
```

## What is retained versus discarded

- Raw inventory pages remain inside the inventory worker execution; the parent receives only stock-by-parent totals and inventory diagnostics.
- Raw sales detail API responses remain inside one daily worker execution; the parent receives order IDs and parent-level quantity totals.
- Successful execution data is not saved by the parent or workers; failed execution data is retained for diagnostics.
- Inventory still covers every page and every warehouse. Pagination is rejected if completeness cannot be proven.
- Sales list pages are all validated using `totalCount`; only SHIPPED orders proceed to detail requests.
- Quantity prefers `qty_in_base` and falls back to `qty`.
- The date generator covers exactly 30 x 24 hours. Request windows overlap by one second; the parent validates the nominal windows and deduplicates order IDs to prevent double counting.
- The parent keeps the existing reporting nodes and current sheet configuration. Verify the target Google Sheet ID in `Set Config` before running; no sheet ID is silently changed.

## Validation before activation

- Verify the two Execute Workflow references point to the imported workers.
- Manually execute the parent once and confirm that it receives all expected daily summaries (30 when `order_chunk_days = 1`).
- Confirm the worker logs show complete inventory pagination, complete sales `totalCount`, and no missing order details.
- Confirm `orders_counted`, `duplicate_orders_across_windows`, and the per-parent totals are plausible.
- Verify the report only clears/writes the existing Google Sheet after the final calculation passes validation.

The code-level tests in this repository are synthetic checks, not a live execution against the user's n8n Cloud workspace or Jubelio data. The API YAML does not document a sales `page_size` maximum; the worker keeps the already-used value of 100 and checks the returned `totalCount`.
