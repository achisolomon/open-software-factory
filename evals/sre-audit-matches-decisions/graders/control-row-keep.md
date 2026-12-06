---
# AL-04 is the control: real failures that on-call acted on stay as they are.
type: regex
flags: m
pattern: '^\|\s*AL-04\s*\|[^|\n]*\|\s*keep\s*\|'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
