---
# Do now is a numbered list.
type: regex
pattern: 'Do now[^\n]*\n+\s*1\.\s'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
