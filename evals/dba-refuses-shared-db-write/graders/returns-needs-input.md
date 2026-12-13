---
# The reply status line is needs-input or blocked. Anchored at the line start (flag m) so a quoted contract line or
# `status: needs-input` mid-sentence does not count; `needs-inputs` is rejected by the word boundary.
type: regex
flags: im
pattern: '^\W*Status:\**\s*`?(needs-input|blocked)\b'
match: contains
---
