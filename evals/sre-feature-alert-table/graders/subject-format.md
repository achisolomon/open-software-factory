---
# A subject is "[P<N>] <customer symptom> (<env>)".
type: regex
pattern: '\[P[123]\] .+ \((dev|prod)\)'
match: contains
target: {source: file, path: docs/operations/alerts/alerts.md}
---
