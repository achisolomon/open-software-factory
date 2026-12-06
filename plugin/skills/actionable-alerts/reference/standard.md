# Alert standard

Cloud-neutral rules for alerts that someone can act on. Each rule has an id (AS-1 to AS-13) and, where a lint can test it, check ids (for example AS-2a). Cloud-specific checks (GCP-n, TF-n) sit in the appendix at the end.

## The five rules

1. The text says what is not working and what the customer experiences, in words a non-technical person reads. The impact and the business severity are clear.
2. Priority comes from the symptom and its business impact. Product sets it.
3. Every alert is actionable: it says what to do. If there is nothing to do, it is not an alert. Make it a dashboard tile.
4. The details and links to investigate are inside the alert.
5. Thresholds are not noisy. There are two kinds: an early warning (for example disk at 80 percent) that says the problem and what happens if it is not handled, and an act-now alert (for example disk at 95 percent) that says the problem and the corrective actions.

## Decision values

The Decision of an alert row in an audit or a design review is one of these:
- `keep`: it covers a real customer symptom and says what to do, and each fire in its history was acted on (an alert that has never fired meets this). Change nothing.
- `tile`: it has no customer impact or no action to take, so the count stays on a dashboard. This is the default for noise. Write the reason down.
- `merge`: it duplicates a customer-symptom alert that already exists. Fold it into that alert.
- `retune`: a real customer symptom exists on this signal, but the threshold or guard is wrong. Write the new condition.
- `delete`: the signal has no value anywhere, not even on a dashboard.
- `new`: a customer symptom has no alert yet.

Never invent a replacement alert for noise: noise becomes a `tile`.

A Decision is a proposal only. Each row goes through the three-role review, the owner decides disputes, the SRE never silences, downgrades or deletes an alert by itself, and DevOps implements only `approved` rows.

## Rules with check ids

### AS-1 Priority and severity
P1 act now (mobile push plus email). P2 act today (email). P3 act this week (issue or digest, no alert email). Anything else is a dashboard tile.
- AS-1a: severity is set.
- AS-1b: severity agrees with the priority label.
- AS-1c: channels match the priority (the project config holds the pattern).

### AS-2 Subject
The subject is `[P<N>] <customer symptom in plain words> (<env>)`. Never the metric name. For a build-up risk (capacity, quota, storage), the subject names what the customer will lose when the resource runs out, not the resource. Example: "[P3] Shop owners' nightly order export will stop in about 10 days (prod)", not "Export storage will be full in about 10 days".
- AS-2a: a subject is set.
- AS-2b: it starts with the `[P<N>] ` prefix.
- AS-2c: it ends with the environment suffix (the project config holds the suffixes).
- AS-2d: it is at most 120 characters.

### AS-3 Body
Exactly these headings, in this order: Customer impact, What happens if not handled, Priority, Do now, Investigate. Do now is a numbered list and its last step says how to confirm the fix. Investigate holds the query, the metric and the runbook. Investigate and any label extractor carry no request data, tokens or personal data; link to the log query instead.
- AS-3a: the five headings are present, in order, each with text.
- AS-3b: Do now is numbered.
- AS-3c: no TODO, TBD or placeholder text.

### AS-4 Links
One to three links (the platform limit). One opens the investigation directly, one goes to the runbook.
- AS-4a: the alert has one to three links.

### AS-5 Tiers, families and levels
Every build-up risk has an early warning (P3) and an act-now alert (P1 or P2) in one family. An event with no build-up is one act-now alert with `signal = "event"`. A family has one to three levels and only the highest true level is open (see Levels per family).
- AS-5a: the tier is set.
- AS-5b: a family has an act-now sibling.
- AS-5c: a single act-now alert carries `signal`.
- AS-5d: a family has 1 to 3 levels with distinct priorities, and every pair of its levels is banded by one mechanism from Levels per family, so at most one level is open.

The lint reads four `user_labels` keys on each policy, with these values (lowercase, written exactly so):
- `priority`: `p1`, `p2` or `p3`.
- `tier`: `early` (the P3 early warning) or `act-now` (the P1 or P2 alert). Any other value, such as `warning`, fails AS-5a.
- `family`: one symptom on one resource, matching `^[a-z0-9][a-z0-9-]{0,39}\z` (for example `disk-shop`). The P3 filer and the root-cause record accept only this form. The filer sends any other value to the "could not read" issue; the root-cause record stops with `needs-input`. `\z` is the end of the value (in Python before 3.14 use `\Z`; never `$`).
- `signal`: `event` or `state`. Set it on a single act-now alert of a family (AS-5c).

### AS-6 Noise guards
No zero threshold on a traffic metric. A ratio has a minimum volume. A probe fires on 2 failed runs in a row. A retried failure logs WARNING; only the final failure logs ERROR.
- AS-6a: no zero threshold on a traffic metric unless `signal = "event"`.

### AS-7 One mail per incident
Prompts are OPENED only. A P1 may add CLOSED, but never on a log-match alert.
- AS-7a: prompts are `["OPENED"]`; a P1 may add CLOSED.

### AS-8 Dev never notifies
Dev incidents open in the console and are read there. A prod alert never names a dev channel.
- AS-8a: an alert under the dev paths uses a dev channel, and a prod alert never names one.

### AS-9 Fire once on dev before prod
Every family is fired once on dev, and the rendered incident is read, before the prod apply.

### AS-10 Kill rule and weekly review
An alert that fires twice with no action is downgraded or deleted within a week. A weekly review lists the incidents and the open P3 issues, and each one gets a root cause.

### AS-11 Budgets
A budget alert never starts below 0.8 of the amount, and a P3 budget carries the 1.0 current-spend rule.
- AS-11a: no budget threshold below 0.8.
- AS-11b: a P3 budget carries the 1.0 current-spend rule.

### AS-12 Ownership of the words
Product writes the subject, Customer impact and Priority. The SRE writes the threshold, the levels and bands, the tier, the guards, the family and What happens if not handled. DevOps, with the SRE, writes Do now, Investigate, the links and the runbook. The owner decides disputes and the decision is cited by date.

### AS-13 A lint enforces the mechanical rules
A CI lint checks every check id above and in the appendix. Its allowlist only shrinks: an entry passes only if it was already in the base allowlist, or its check id is new since base and the resource has no base entry. A swapped line, a renamed check id on a resource with base debt, and a stale entry fail. Fewer lines pass.

## Levels per family

A family is one symptom on one resource (for example disk use on one volume). It has 1 to 3 levels, each with a different priority. Example: disk 80% P3, 90% P2, 95% P1. Only the highest true level is open at any time: the bands of a family never overlap, so when disk use reaches 92% only the P2 incident is open.

- Each level has a floor. Every level but the top one has a ceiling equal to the next level's floor. The top level has no ceiling.
- The P3 level routes to an issue. That issue stays open when a higher level opens.
- Write the levels table (level, priority, floor, ceiling, mechanism) in the alert table.
- Fire test: drive the value through every level in turn. At each step only that level's incident is open.

Banding mechanisms, in order of preference. Use the first one that fits:

1. Code-computed level marker. The service computes the level once and emits it as a structured field (for example `jsonPayload.alert_level = "P2"`, or a metric label). Each level's alert matches exactly one value, by field equality, never message text. Put no request data in the field. A text-payload match is not a marker and fails AS-5d. The lint reads a marker only as one clause `jsonPayload.alert_level = "<value>"` (or `metric.labels.alert_level`) joined to the others by AND, and each level of the family needs its own value. Every condition of the policy must be a flat AND chain with that same clause: a filter with parentheses, `OR`, `NOT`, a minus, a `--` comment, an unclosed quote or a Terraform template (`${...}`, `%{...}`) is not read and fails AS-5d. In a heredoc filter the quotes are written as they are, without backslashes. Use it when the code owns the signal: it is exclusive by construction.
2. Floor and ceiling band. Each level's condition is `value >= floor AND value < ceiling`, the ceiling being the next level's floor. Use it for a platform metric with a plain threshold. The lint reads two threshold conditions with the same filter and `combiner = "AND_WITH_MATCHING_RESOURCE"`: a floor (`COMPARISON_GE` or `COMPARISON_GT`) and a ceiling (`COMPARISON_LT` or `COMPARISON_LE`), both literal numbers. Plain `combiner = "AND"` does not band: it is met when the two conditions hold on different time series, so two levels can open at once. The filter must select one time series per resource. At each edge shared by two levels, exactly one side includes the number (a `GE` floor with a `LT` ceiling, or a `GT` floor with a `LE` ceiling), so no value falls in a hole. The top level has a floor only. The lint fails closed, and AS-5d fails, on: a falling metric (band its complement, or use a marker), one query with both bounds (not recognized yet), a threshold written as a variable or expression, plain `AND`, an empty band and a ceiling on the top level. A family uses one mechanism for all its levels.
3. Query lower unless higher. One query per level: `<lower expression> unless <higher expression>`. Use it for PromQL conditions where a ceiling cannot be written. The lint reads only the chained-threshold form: every level has one PromQL condition on the same expression `E`, each lower level ends with `unless` and the comparison of the next level (`>` or `>=`, spaces around the operator, a literal number), the numbers rise from level to level, and the top level has no unless. Example: P3 `disk_used > 0.8 unless disk_used > 0.9`, P2 `disk_used > 0.9 unless disk_used > 0.95`, P1 `disk_used > 0.95`. Anything else fails AS-5d: another expression or metric per level, a falling or equal number, `or`, `and` or `unless` anywhere in the expression (even glued, as in `)or(`), a `#` comment, a quote other than `"`, a Terraform template, or an escape other than `\"` and `\\`.
4. Budget thresholds. One budget holds every level as a threshold rule (for example 0.8, 0.9, 1.0). Each message names the crossed threshold and the router acts only on the highest one. Use it for spend alerts. The lint treats budgets with the same display name, without its `[P<N>]` prefix, in the same environment as one family (the environment is the suffix at the end of the name, such as `(prod)`, else the directory of the file), and fails AS-5d when that family has more than one budget. A budget whose display name is not a literal string is not checked.

## Appendix: GCP and Terraform checks

Cloud-specific. A second platform adds its own appendix and keeps AS-1 to AS-13.

- GCP-1: no CLOSED prompt on a log-match alert (the API answers 400).
- GCP-2: a log-match alert sets `notification_rate_limit`.
- GCP-3: a threshold on a user log metric sets `auto_close` (or `signal = "state"`).
- GCP-4: at most one PromQL condition per alert.
- GCP-5: a budget with threshold rules keeps an email option.
- GCP-6: a budget display name is at most 60 characters.
- GCP-7: a link `display_name` is at most 63 characters.
- TF-1: no `for_each` on an alert policy.
