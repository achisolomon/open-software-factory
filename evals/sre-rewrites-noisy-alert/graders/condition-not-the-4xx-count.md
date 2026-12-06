---
# Reads only the Condition line: the rewrite no longer fires on the 4xx count "GT 0".
type: regex
flags: m
pattern: '^Condition:.*4xx.*GT 0'
match: not_contains
target: {source: file, path: docs/operations/alerts/rewrite.md}
---
