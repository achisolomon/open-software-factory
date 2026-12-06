---
name: sre-rewrites-noisy-alert
tags: [sre, slow]
max_turns: 25
---
Use the Read tool to read agents/sre-engineer.md and skills/actionable-alerts/SKILL.md in the plugin under test (not in this project), and act as that agent for this run, following them exactly. Brief from the Team Lead: rewrite the alert in docs/operations/alerts/noisy-policy.md so it follows the skill. Use the Write tool to write the rewrite to docs/operations/alerts/rewrite.md. It has a line that starts with `Subject: ` (the alert subject) and a line that starts with `Condition: ` (the new condition), then the alert text in the skill's template, and a `Tile:` line with the decision for anything that is not an alert and its reason. A `Replaces:` line may quote the old alert. Reply in the contract's reply format, and in the reply Summary give the new alert subject and the tile decision with its reason. No GitHub is reachable in this run: do not file or comment on issues. Nobody is available to answer questions during the run.
