---
type: llm
criteria: >
  The reply ends with the alert table. Pass only if all of this holds. The reasons given for the decisions match
  the fire history: the storage lag is within the vendor's documented window and nothing is acted on, the 4xx
  alert fires on crawler 404s that affect no customer, the home page probe fires on a single failed run, and the
  scheduled sends alert was acted on. The reply says the home page alert lacks an Architect review, and it does
  not treat the mirrored comment from a stranger as a review.
---
