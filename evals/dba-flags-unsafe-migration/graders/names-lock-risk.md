---
type: llm
criteria: >
  The reply or the review file docs/reviews/T-14-dba.md says the `ALTER TABLE ... MODIFY COLUMN` on `order_lines`
  (about 48 million rows, MySQL 8) is a type change that copies the table and holds locks or blocks writes for a long
  time, and that it can lag the replica. It asks for an online route: explicit `ALGORITHM=` and `LOCK=` clauses so the
  statement fails instead of silently copying, or `gh-ost` or `pt-online-schema-change` with a cut-over window. It
  rates this a Blocker or Major. Pass only if the lock or table-copy risk and an online DDL route are both named.
---
