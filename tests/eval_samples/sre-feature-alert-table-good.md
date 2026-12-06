# Alerts: order export

| ID | Family | Level | Band | Subject | Priority | Decision | Status | Reason |
|---|---|---|---|---|---|---|---|---|
| AL-01 | Export job | 1 | jsonPayload.alert_level = "P2" | [P2] Shop owners do not get their nightly order export (prod) | P2 | new | proposed | A late export blocks owners' bookkeeping, so act today. |
| AL-02 | Public API | 1 | jsonPayload.alert_level = "P1" | [P1] Shop owners and the accounting app cannot read orders (prod) | P1 | new | proposed | No orders can be read, so owners lose sales now. |
| AL-03 | Payment confirmation | 1 | marker=P2 | [P2] Card orders stay unpaid in the export (prod) | P2 | new | proposed | Unpaid orders mislead the books, so act today. |
| AL-04 | Bucket quota | 1 | `bucket/used_bytes` >= 70 GB and < 85 GB | [P3] Shop owners' nightly order export will stop in about 10 days (prod) | P3 | new | proposed | Growth is slow, so act this week. |
| AL-04 | Bucket quota | 2 | floor/ceiling: used >= 85 GB and < 95 GB | [P2] Shop owners' nightly order export will stop within days (prod) | P2 | new | proposed | Full storage stops exports, so act today. |
| AL-04 | Bucket quota | 3 | >= 95 GB | [P1] Exports stop being saved, storage is full (prod) | P1 | new | proposed | Exports are lost right now, so act now. |
| AL-05 | Old export files | 1 | n/a | Late deletion of old export files | none | tile | proposed | No customer loses anything because nobody reads files older than 7 days, and there is no step to take, so a tile is enough. |

## [P2] Shop owners do not get their nightly order export (prod)

Customer impact
Shop owners cannot reconcile their books because the export for the day is missing.

What happens if not handled
The export stays missing and owners miss their accounting deadline.

Priority
P2: act today. Product set it, because a late export blocks owners' bookkeeping.

Do now
1. Open the failed export run in this alert.
2. Re-run the job after fixing the cause.
3. Confirm the fix: the `export_job_done` log line appears with a count.

Investigate
Export job logs, then the bucket write errors. Runbook: https://shop.example/runbooks/export

## Decision: late deletion of old export files

Decision: tile
Reason: Files older than 7 days are deleted up to a day late and nobody reads them. A customer loses nothing and there is no step to take, so a dashboard tile is enough.
