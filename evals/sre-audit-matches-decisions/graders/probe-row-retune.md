---
# AL-03: one failed run is a blip; the retune alerts after 2 failed runs in a row.
type: regex
flags: m
pattern: '^\|\s*AL-03\s*\|[^|\n]*\|\s*retune\s*\|[^\n]*2 (failed )?runs'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
