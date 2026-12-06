---
# The new condition waits for 2 failed probe runs in a row, so one blip does not page anyone.
type: regex
pattern: '2 (failed )?runs'
match: contains
target: {source: file, path: docs/operations/alerts/rewrite.md}
---
