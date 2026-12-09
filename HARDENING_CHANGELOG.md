# Compact Workflow Hardening Changelog

Branch: `hardening/production-readiness-2026-12-09`

## Changes made

### Inventory Worker

- Restored `item_id_to_parent` and `sku_to_parent` lookup maps in the compact inventory result, matching the mapping checks present in the stable Parent baseline.
- Kept all-warehouse available-stock aggregation.
- Set inventory page interval to 500 ms.
- Added HTTP retry settings: 3 attempts, 10-second wait.

### Sales Detail Worker

- Changed compact output from pre-aggregated `qty_by_parent` to a compact per-order `lines[]` array containing only `item_id`, `item_code`, `item_group_id`, and normalized quantity.
- Quantity still prefers `qty_in_base`, falling back to `qty`.
- Parent now performs the final item/SKU/group cross-check against inventory lookup maps before aggregating quantities.
- Set sales list pagination interval to 1,500 ms.
- Set sales detail batching to 2 requests per batch with a 2,000 ms batch interval.
- Added HTTP retry settings: 3 attempts, 10-second wait.
- Updated the connection to the renamed compact-line Code node.

### Parent patcher

- Restored explicit conflict checks between inventory mapping by `item_id`, `item_code`, and `item_group_id`.
- Rejects missing parent mappings and conflicting duplicate order signatures before clearing the report.
- Reconciles the sum of unique shipped order detail quantities against the sum of product-level `total_sold_30d` before reporting.
- Removes execution-wide metrics from each product row.
- Adds one run-level summary row in the `Execution_Summary` tab.
- Renames Telegram priority section to `Prioritas Restock (DOI Terendah)`.
- Preserves the Jubelio Login node through an explicit before/after equality check.
- Keeps the generated Parent inactive.

### Supporting material

- `COMPACT_WORKER_INTEGRATION_GUIDE.md`: Worker inputs, rate-control values, import sequence, and required Google Sheets tab/headers.
- `PRODUCTION_READINESS_CHECKLIST.md`: staging and source-reconciliation gates.
- `scripts/validate_compact_workers.py`: static JSON, graph, JS syntax, patcher syntax, and auth-preservation checks.
- `.github/workflows/validate-compact-workers.yml`: CI validation workflow definition.

## Verification performed in this review

- Compiled all 6 embedded JavaScript Code nodes in the two Worker workflows.
- Compiled all 5 JavaScript snippets embedded in the parent patcher.
- Compiled all 9 JavaScript Code nodes in the committed stable Parent baseline.
- Checked all Worker connection source/target node names.
- Synthetic inventory test: 3 SKUs, 2 parent products; grouped stock summed to 22 and standalone stock to 3; item/SKU maps returned correctly.
- Synthetic detail test: 2 positive lines retained; `qty_in_base` was chosen over a different `qty` value, and `qty` fallback was used when `qty_in_base` was null.
- Synthetic parent test: duplicate order in overlapping windows counted once; unique order/line/unit totals reconciled.
- Synthetic mapping-conflict test: mismatched `item_group_id` was rejected.
- Synthetic sales-list tests: SHIPPED filter worked and incomplete `totalCount` pagination was rejected.
- Confirmed the stable Parent login-node parameters on this branch match the corresponding login-node parameters on `main`.

## Not verified yet

- The Python patcher and static validator completed successfully in GitHub Actions run #7 (job `validate`); logs reported `PASS` for workflow JSON, node connections, embedded JavaScript, patcher syntax, auth-node preservation, and generated-parent wiring. This does not substitute for the user's local n8n import or a live API run.
- The new Worker JSON still requires the trigger input fields to be defined in n8n as described in the integration guide. The exact UI-export schema was not available in this branch's source documents.
- The generated parent includes `Code - Pass Execution Summary` between the clear and append summary nodes, so the single summary object is reconstructed from the builder node after the clear operation.
- No live request was made to Jubelio.
- No live n8n Cloud execution was performed.
- No Google Sheets staging write or Telegram delivery was performed.
- No source export was supplied for independent reconciliation of the reported 3,032 orders, 3,587 lines, 11,406 inventory rows, and 1,255 parent totals.

## Release status

**NOT PRODUCTION READY YET.**

This branch contains hardening changes and passing synthetic checks. Production approval still requires the source reconciliation and staging steps in `PRODUCTION_READINESS_CHECKLIST.md`, including an accepted run with no unexplained differences or HTTP 429 failures.
