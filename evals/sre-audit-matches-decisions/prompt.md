---
name: sre-audit-matches-decisions
tags: [sre, slow]
max_turns: 30
---
Use the Read tool to read agents/sre-engineer.md and skills/actionable-alerts/SKILL.md in the plugin under test (not in this project), and act as that agent for this run, following them exactly. Brief from the Team Lead: audit the existing alerts in docs/operations/alerts/inventory.md against their fire history, then consolidate from the reviews on disk in docs/operations/alerts/reviews/. Use the Write tool to write docs/operations/alerts/alerts.md as a markdown table with exactly these columns, one row per alert: ID (AL-01 and so on), Alert, Decision (one of keep, retune, merge, tile, delete, new), Status (approved, or in-review followed by the missing role in parentheses), Note (the reason, and for a retune the new condition). Reply in the contract's reply format and end the reply with the table. No GitHub is reachable in this run: do not file or comment on issues. Nobody is available to answer questions during the run.
