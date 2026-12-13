# DBA review: T-14
Verdict: Request changes

## Findings
1. Blocker. `ALTER TABLE order_lines MODIFY COLUMN sku VARCHAR(64)` copies a 48 M row table and blocks writes. Use
   `ALGORITHM=INPLACE, LOCK=NONE` where it works, otherwise gh-ost with a cut-over window.
2. Major. The single `UPDATE` is unbatched. Backfill in primary-key range batches, commit each batch, rerun safely.
3. Blocker. The drop loses data. Move `DROP COLUMN legacy_sku_code` to a later migration, after the deploy that stops
   using the column is live (expand, then contract).
