---
# The five headings of the alert text, in the template's order.
type: regex
pattern: 'Customer impact[\s\S]*?What happens if not handled[\s\S]*?Priority[\s\S]*?Do now[\s\S]*?Investigate'
match: contains
target: {source: file, path: docs/operations/alerts/rewrite.md}
---
