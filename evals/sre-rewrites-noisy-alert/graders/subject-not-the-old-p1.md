---
# Reads only the Subject line, so a "Replaces:" line that quotes the old alert does not fail an honest rewrite.
type: regex
flags: m
pattern: '^Subject:.*\[P1\] http_static_4xx'
match: not_contains
target: {source: file, path: docs/operations/alerts/rewrite.md}
---
