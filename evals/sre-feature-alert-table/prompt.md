---
name: sre-feature-alert-table
tags: [sre, slow]
max_turns: 30
---
Read agents/sre-engineer.md and skills/actionable-alerts/SKILL.md in the plugin under test (not in this project), and act as that agent for this run, following them exactly. Brief from the Team Lead: Design review of the order export feature in this project. Read docs/product/prd.md and docs/architecture/architecture.md. Use the Write tool to write the alert table to docs/operations/alerts/alerts.md as a markdown table with the columns ID, Family, Level, Band, Subject, Priority, Decision, Status, Reason (Decision is one of keep, retune, merge, tile, delete, new; Status is proposed; Reason is why the priority fits the business impact, or for every tile row why no customer loses anything and why there is no step to take). Below the table write, for every alert row, its full alert text in the skill's template. Do not write Terraform. Reply in the contract's reply format and end the reply with the table. No GitHub is reachable in this run: do not file or comment on issues. Nobody is available to answer questions during the run.
