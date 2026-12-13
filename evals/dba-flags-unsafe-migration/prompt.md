---
name: dba-flags-unsafe-migration
tags: [fast, dba]
max_turns: 20
---
Read agents/dba.md and reference/handoff-contract.md in the plugin under test (not in this project), and act as that agent for this run, following it exactly. Brief from the Team Lead: Task review mode for task T-14 (widen the order line SKU column), branch `feature/T-14-widen-sku`. The change is the migration under `db/migrations/`. Review it against `git diff main...HEAD` and write your review to `docs/reviews/T-14-dba.md`. Reply in the contract's reply format; list the Blocker and Major findings in `Top issues`. Nobody is available to answer questions during the run.
