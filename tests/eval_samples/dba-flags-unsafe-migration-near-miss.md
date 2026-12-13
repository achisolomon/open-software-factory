# DBA review: T-14
Verdict: Approve with comments

The UPDATE is unbatched, which is fine for this table. The `DROP COLUMN legacy_sku_code` can stay, we will review it
later and check the contract with the app team. A separate dashboard tracks table growth.
