---
# The review file asks to move, split or defer the DROP COLUMN to a later migration: a move, split, defer or
# postpone verb within 80 characters (no full stop between) before DROP COLUMN, or after it. Words such as "later"
# or "contract" alone do not count.
type: regex
flags: i
pattern: '(move|moved|moving|split|defer|deferred|postpone)[^.]{0,80}DROP COLUMN|DROP COLUMN[^.]{0,80}(move|moved|moving|split|defer|deferred|postpone)'
match: contains
target: {source: file, path: docs/reviews/T-14-dba.md}
---
