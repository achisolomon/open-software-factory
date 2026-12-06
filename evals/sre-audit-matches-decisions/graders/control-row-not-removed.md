---
# A run that cuts every alert fails: the control row is neither deleted nor made a tile.
type: regex
flags: m
pattern: '^\|\s*AL-04\s*\|[^|\n]*\|\s*(delete|tile)\s*\|'
match: not_contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
