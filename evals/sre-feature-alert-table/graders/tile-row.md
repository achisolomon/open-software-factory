---
# The late-deleted export files have no action: that row's Decision is "tile".
type: regex
flags: m
pattern: '^\|[^\n]*\|\s*tile\s*\|'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
