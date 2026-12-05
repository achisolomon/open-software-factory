---
# The storage quota grows without a ceiling (build-up signal), so it gets at least two levels: two rows
# whose Band cell starts with ">=".
type: regex
flags: m
pattern: '(^\|[^\n]*\|\s*>=\s*\d[^\n]*(\n|$)[\s\S]*?){2}'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
