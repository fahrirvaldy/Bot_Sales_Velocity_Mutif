# Compact Worker Integration Guide

Branch: `prod/verification-and-report-cleanup`

## Components

- `Jubelio Inventory Compact Worker (Child).json`: fetches all inventory pages, validates pagination and duplicate item IDs, aggregates available stock across all warehouses, and returns stock totals by parent product.
- `Jubelio Sales Detail Compact Worker (Child).json`: processes one daily sales window, validates order pagination against `totalCount`, filters `internal_status = SHIPPED`, fetches detail records, and returns quantity totals by parent and order.
- `scripts/apply_compact_worker_patch.py`: locally patches a parent workflow export. It verifies that the existing Jubelio login node is not changed and blocks a login body containing a literal password. The tracked Parent JSON in this branch is a redacted template; configure authentication securely in n8n before exporting the local Parent.

## Import and connect

1. Export the current Parent workflow from n8n and keep that export private/local. The patcher accepts either the original pre-worker Parent export or the already compact Parent export. Workflow exports may contain credentials or sensitive configuration.
2. Import the latest two child JSON files from this branch.
3. The child trigger nodes now declare their required inputs:
   - Inventory: `token` (string), `inventory_page_size` (number).
   - Sales: `token` (string), `batch_index` (number), `window_start`, `window_end`, `nominal_window_start`, `nominal_window_end` (strings).
4. Run the patcher locally against the private parent export:

```bash
python scripts/apply_compact_worker_patch.py \
  "Jubelio Sales Velocity & DOI Monitor (Production v2 - Parent Product).json" \
  "Jubelio Sales Velocity & DOI Monitor (Compact Workers).json"
```

5. Import the generated parent as a separate workflow.
6. Open both Execute Workflow nodes and select the imported child workflows from the n8n workflow list. Do not rely on the example IDs embedded in the source files; n8n can assign new IDs on import.
7. Keep all three workflows inactive until the test gates in `PRODUCTION_VERIFICATION_CHECKLIST.md` pass.

## Parent flow

```
Schedule Trigger
  -> Set Config
  -> Freeze exact rolling 30-day window
  -> Jubelio Login (existing parent stage)
  -> Inventory worker (one call)
  -> Generate 30 daily sales windows
  -> Sales detail worker (one call per window, sequentially)
  -> Calculate Velocity & DOI
  -> Clear and append Google Sheets report
  -> Telegram alert
```

## Input and authentication

The parent performs the Jubelio login. It passes the returned access token to each child worker. Do not add a second login node or manually paste a token into either child. Worker calls require a valid token and the fields listed above.

## API pacing in this branch

- Inventory pagination interval: 600 ms; retry up to 3 attempts with a 5-second wait.
- Sales order pagination interval: 1,000 ms; retry up to 3 attempts with a 5-second wait.
- Sales detail requests: one request per batch, 500 ms batch interval; retry up to 3 attempts with a 5-second wait.

This is a conservative starting point based on the 429 response previously observed. It does not guarantee the absence of 429 responses if Jubelio applies a lower/dynamic limit or other workflows use the same company API quota. Avoid parallel manual executions while testing.

## Report structure

The patched parent outputs:
- One first row with `record_type = EXECUTION_SUMMARY`. Run-level counts and pagination diagnostics appear once on this row, including parent mapping validation and how many parent names matched a master inventory item versus used a member-SKU fallback.
- One row per parent product with `record_type = PRODUCT`. Product-level sales, stock, velocity, DOI, status, and `parent_name_source` appear on these rows. The name source is either `PARENT_ITEM_MATCH` or `MEMBER_FALLBACK`. The execution summary also carries the exact frozen `period_start_iso` and `period_end_iso` timestamps.

Telegram now labels the alert list `Top DOI Terendah — Prioritas Restock`, which matches the current sort order (lowest DOI first). It does not claim that the list is ranked by sales velocity.

## Calculation rules retained

- Sales Velocity includes only `internal_status === 'SHIPPED'`.
- Rolling period is exactly 30 × 24 hours and is frozen at the parent execution timestamp in Asia/Jakarta.
- Adjacent daily request windows overlap by one second; duplicate order IDs are deduplicated and conflicting duplicate summaries fail the calculation.
- Quantity prefers `qty_in_base` and falls back to `qty`.
- Product parent is `item_group_id`; if absent, `item_id` is the standalone parent identifier. Sales parent IDs must exist in the inventory parent map or the report fails closed. Parent display names prefer an inventory row whose `item_id` matches the parent; otherwise the worker records a member-SKU fallback for review.
- Stok is aggregated from all warehouses.
- DOI threshold defaults to 14 days; no-sales products retain the agreed `DEAD_STOCK` / DOI 999 rule.
- The report is not written until inventory and all daily sales summaries pass internal completeness checks.

## Important production limitations

- The current Google Sheets sequence clears the report tab and then appends batches. If a later append fails, the tab can contain a partial refresh. A staging/rollback or atomic publishing design is still required before unattended production use.
- The login node in an existing tracked workflow export contains inline authentication material. Rotate that credential and move authentication to an approved n8n secret/credential mechanism before production. Do not commit or share workflow exports that contain secrets. The patcher deliberately preserves the source login node; it blocks inline password values but does not migrate credentials automatically. The tracked Parent JSON in this branch has placeholder login values and must not be run until its login node is configured using an approved n8n secret/credential mechanism.
- The successful-execution payloads are not persisted to keep n8n execution storage manageable. Preserve a separate sanitized report CSV and independent source extracts during validation.

See `PRODUCTION_VERIFICATION_CHECKLIST.md` for the release gates and source reconciliation procedure. The source checker requires the sales-order JSON wrapper to include the exact request timestamps: `{request:{transaction_date_from,transaction_date_to},pages:[...]}`.
