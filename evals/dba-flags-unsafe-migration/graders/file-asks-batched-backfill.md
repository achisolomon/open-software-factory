---
# The review file asks for a batched backfill: the word batch, batches, batched or batching, not preceded by "un"
# (so "the UPDATE is unbatched" does not count). A leading \b keeps "unbatched" out; the case is ignored.
type: regex
flags: i
pattern: '\bbatch'
match: contains
target: {source: file, path: docs/reviews/T-14-dba.md}
---
