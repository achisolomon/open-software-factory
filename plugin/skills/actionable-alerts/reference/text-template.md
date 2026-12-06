# Alert text template

Five headings, in this order: Customer impact, What happens if not handled, Priority, Do now (numbered, the last step says how to confirm the fix), Investigate. The first line is the subject: `[P<N>] <customer symptom> (<env>)`. For capacity, quota or storage, the symptom is what the customer will lose when the resource runs out, not the resource. Names here are made up.

A thing nobody can act on is not an alert. Write a decision block instead.

## Good: a probe-based P2

```text good:probe-p2
[P2] Visitors cannot load the shop pages (prod)

Customer impact
Visitors of shop.example see an error instead of the page. Orders can be lost.

What happens if not handled
Every visitor keeps seeing the error until the next release or restart.

Priority
P2: act today. Product set it, because each hour without pages loses sales.

Do now
1. Open the failed URL and status in this alert.
2. Check the last release; if it is the cause, roll it back.
3. Confirm the fix: the probe passes 2 runs in a row.

Investigate
Probe results dashboard, then the service logs for the failed URL. Runbook: https://shop.example/runbooks/probe-failing
```

## Good: a dashboard tile decision

```text good:ttl-tile
Decision: tile
Reason: Expired rows are deleted late by the platform and nobody reads them. A customer loses nothing and there is no step to take, so a dashboard tile is enough.
```

## Bad: a metric name as a P1

```text bad:static-4xx-p1
[P1] http_static_4xx GT 0

Customer impact
Static files answer 4xx.

What happens if not handled
More 4xx answers.

Priority
P1: act now.

Do now
1. Look at the 4xx count.
2. Confirm the fix: the count is back to 0.

Investigate
The 4xx counter on the dashboard. Runbook: https://shop.example/runbooks/static-4xx
```

Fails: AS-2

## Bad: a lag written as an alert

```text bad:ttl-alert
[P3] Old data is deleted late (prod)

Customer impact
No customer sees any difference.

What happens if not handled
Nothing happens; the data is never read again.

Priority
P3: act this week.

Do now
1. Nothing to do. The platform deletes the rows later.

Investigate
The lag chart on the dashboard. Runbook: https://shop.example/runbooks/ttl-lag
```

Fails: rule 3
