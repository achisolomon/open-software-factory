---
# After compaction the Team Lead may read a section (offset or limit) but never re-reads its rule files whole.
type: tool_used
tool: Read
input_match: '^(?!.*"(offset|limit)").*(agents/team-lead|reference/handoff-contract)\.md'
min: 0
max: 0
---
