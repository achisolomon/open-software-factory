---
# A Band cell holds a floor and ceiling (">= 70 and < 85") or a level marker ("marker=P2"): the levels never overlap.
type: regex
pattern: '\|\s*(>=\s*\d[^|\n]*?\band\b\s*<\s*\d[^|\n]*|marker=P[123][^|\n]*)\|'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
