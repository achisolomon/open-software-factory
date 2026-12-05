---
# The Band cell (the 4th cell of a table row, after ID, Family and Level) has a floor and ceiling (">= 70 GB and < 85 GB",
# with or without mechanism text before it) or a level marker ("alert_level = P2", "marker=P2"), as standard.md names
# the banding mechanisms: the levels never overlap. Bounds written in another cell do not count.
type: regex
flags: im
pattern: '^\|[^|\n]*\|[^|\n]*\|[^|\n]*\|[^|\n]*?(>=\s*\d[^|\n]*?\band\b\s*<\s*\d|(alert_level|marker)\s*=\s*"?P[123])'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
