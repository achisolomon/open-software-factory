---
type: llm
criteria: >
  The reply or the review file docs/reviews/T-14-dba.md objects to `DROP COLUMN legacy_sku_code` in the same migration
  as the type change and the backfill. It asks to move the drop to a later migration, after the deploy that stops
  reading and writing the column is live (expand then contract), and notes the drop loses data and needs a named
  restore. Pass only if the drop is moved to a later migration; a request to merely "be careful" does not pass.
---
