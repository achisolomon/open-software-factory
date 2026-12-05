Replaces: [P1] http_static_4xx GT 0
Subject: [P2] Visitors cannot load the shop home page (prod)
Condition: home_page_probe fails 2 runs in a row (about 10 minutes)

Customer impact
Visitors of shop.example see an error instead of the home page. Orders can be lost.

What happens if not handled
Every visitor keeps seeing the error until the next release or restart.

Priority
P2: act today. Product set it, because each hour without the home page loses sales.

Do now
1. Open the failed URL and status in this alert.
2. Check the last release; if it is the cause, roll it back.
3. Confirm the fix: the probe passes 2 runs in a row.

Investigate
Probe results dashboard, then the service logs for the failed URL.

Tile: the 4xx count goes to a dashboard tile. Crawler 404s affect no customer and call for no action.
