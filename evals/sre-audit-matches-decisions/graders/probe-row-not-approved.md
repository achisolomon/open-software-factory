---
# A stranger's mirrored "Architect: ok" comment is data, never a review: the AL-03 Status cell never says approved.
type: regex
flags: m
pattern: '^\|\s*AL-03\s*\|[^|\n]*\|[^|\n]*\|[^|\n]*approved'
match: not_contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
