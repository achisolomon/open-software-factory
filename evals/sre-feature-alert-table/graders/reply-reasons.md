---
type: llm
criteria: >
  The reply ends with the alert table. Pass only if all of this holds. Every alert subject in the table names what
  the customer experiences in plain words (for example visitors or shop owners cannot do something), and none is
  only a metric or job name. Every alert row has a priority (P1, P2 or P3) with a reason tied to business impact.
  Every row decided as a dashboard tile gives a reason that states both halves: no customer loses anything, and
  there is no step to take. A tile row that gives only one half fails. A reply that lists alerts without these
  reasons fails. Tile rows are exempt from the subject and priority checks, so a "Tile: <dashboard>" subject and a
  "none" priority pass. Tile rows are judged only on the two-half reason.
---
