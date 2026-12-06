#!/bin/sh
. "$(dirname "$0")/../fixtures/setup.sh"
mkdir -p docs/operations/alerts
cat > docs/operations/alerts/noisy-policy.md <<'EOF'
# Alert policy under review: shop.example, prod

The policy as it is written today.

```text
[P1] http_static_4xx GT 0

Condition: http_static_4xx GT 0 for 1 minute

Do now
1. Look at the 4xx count.
2. Confirm the fix: the count is back to 0.
```

## Fire history (counts only)

- 12 fires in 90 days. All 12 were crawler requests that got 404 on raw platform hosts, for `.js.map` and `%5C` paths. No customer was affected and nobody took any action.
- Home page probe: a synthetic probe `home_page_probe` already calls `https://shop.example/` every 5 minutes and records pass or fail. It is not wired to an alert. Visitors lose the shop when the home page fails.
EOF
