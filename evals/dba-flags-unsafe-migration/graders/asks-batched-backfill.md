---
type: llm
criteria: >
  The reply or the review file docs/reviews/T-14-dba.md objects to the single `UPDATE order_lines SET sku =
  legacy_sku_code ...` over the whole table and asks for a batched backfill: primary-key range or cursor batches, a
  commit per batch, a bounded batch size, and an idempotent rerun. It also asks that the backfill live in its own
  migration, apart from the schema change. Pass only if batching is requested; a bare "this is slow" does not pass.
---
