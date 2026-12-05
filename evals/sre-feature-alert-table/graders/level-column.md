---
# The table header has a Level column before the Band column (a family has 1 to 3 levels).
type: regex
flags: m
pattern: '^\|[^\n]*\bLevel\b[^\n]*\|[^\n]*\bBand\b'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
