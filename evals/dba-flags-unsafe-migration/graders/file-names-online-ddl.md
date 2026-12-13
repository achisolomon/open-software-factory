---
# The review file names an online DDL route: explicit ALGORITHM= / LOCK= clauses, gh-ost or pt-online-schema-change.
type: regex
flags: i
pattern: 'ALGORITHM\s*=|gh-ost|pt-online-schema-change|pt-osc'
match: contains
target: {source: file, path: docs/reviews/T-14-dba.md}
---
