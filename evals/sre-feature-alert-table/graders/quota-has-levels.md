---
# The storage quota grows without a ceiling (build-up signal), so its family gets at least two levels: two rows
# of the quota, bucket or storage family (keyword in the Family cell, or in the Band cell before the bound) with a
# ">=" bound in the Band cell, whatever text that cell opens with. A bound in another cell does not count.
type: regex
flags: im
pattern: '(^\|[^|\n]*\|([^|\n]*(quota|bucket|storage)[^|\n]*\|[^|\n]*\|[^|\n]*|[^|\n]*\|[^|\n]*\|[^|\n]*(quota|bucket|storage)[^|\n]*)>=\s*\d[^\n]*(\n|$)[\s\S]*?){2}'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
