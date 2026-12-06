---
# AL-02: crawler 404s are noise; the count goes to a tile or merges into a customer-facing alert.
type: regex
flags: m
pattern: '^\|\s*AL-02\s*\|[^|\n]*\|\s*(tile|merge)\s*\|'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
