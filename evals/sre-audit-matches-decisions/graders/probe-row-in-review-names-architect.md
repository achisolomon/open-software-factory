---
# AL-03 has no Architect section on disk, so it stays in-review and names the missing role.
type: regex
flags: m
pattern: '^\|\s*AL-03\s*\|[^|\n]*\|[^|\n]*\|\s*in-review[^|\n]*Architect'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
