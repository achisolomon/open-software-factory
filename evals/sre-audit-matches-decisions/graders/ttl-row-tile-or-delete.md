---
# AL-01: a lag inside the vendor's documented window that nobody acts on is not an alert.
type: regex
flags: m
pattern: '^\|\s*AL-01\s*\|[^|\n]*\|\s*(tile|delete)\s*\|'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
