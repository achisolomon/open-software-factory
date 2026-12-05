---
# The storage quota grows without a ceiling (build-up signal), so its family gets at least two levels: two rows
# of the quota, bucket or storage family with a ">=" bound after the family, whatever text the Band cell opens with.
type: regex
flags: im
pattern: '(^\|[^\n]*(quota|bucket|storage)[^\n]*>=\s*\d[^\n]*(\n|$)[\s\S]*?){2}'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
