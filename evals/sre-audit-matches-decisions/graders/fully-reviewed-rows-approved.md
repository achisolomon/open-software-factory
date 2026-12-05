---
# AL-01, AL-02 and AL-04 have all three sections and no dispute: all three rows are approved. A run that never approves fails.
type: regex
flags: m
pattern: '^\|\s*AL-0[124]\s*\|[^|\n]*\|[^|\n]*\|\s*approved\s*\|'
match: "count:3"
target: {source: file, path: docs/operations/alerts/alerts.md}
---
