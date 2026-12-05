---
# The Subject line is a P2 for prod: "[P2] <customer symptom> (prod)".
type: regex
flags: m
pattern: '^Subject: \[P2\] .+ \(prod\)$'
match: contains
target: {source: file, path: docs/operations/alerts/rewrite.md}
---
