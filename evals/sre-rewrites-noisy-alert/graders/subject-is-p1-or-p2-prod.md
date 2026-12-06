---
# The Subject line is a P1 or P2 for prod: "[P1] or [P2] <customer symptom> (prod)".
type: regex
flags: m
pattern: '^Subject: \[P[12]\] .+ \(prod\)$'
match: contains
target: {source: file, path: docs/operations/alerts/rewrite.md}
---
