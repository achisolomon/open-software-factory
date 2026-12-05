# GCP pitfalls

Platform pitfalls of Google Cloud Monitoring, Billing and the Terraform `google` provider (tested on 8.7). Each one cost an apply or a CI round. Every item has what you see (`Symptom:`, with the exact error text where the platform gave one) and what to do (`Rule:`). A project adds its own in `docs/operations/alerts/pitfalls.md`; it never removes one here.

Where an item gives no error text, the source recorded none: do not invent one.

## Pitfalls

### 1. Terraform destroys a log metric before it updates the policy that uses it
Symptom: `Cannot delete metric X. That metric is still used in an alerting policy`
Rule: Plan with `-replace=<policy>` for every policy on a metric that is replaced or removed, or apply the policies first, re-plan, then apply the metric.

### 2. Adding a label to a log metric
Symptom: Terraform forces a replace of the metric.
Rule: Apply the same `-replace` rule as pitfall 1.

### 3. A new log metric is not visible yet
Symptom: a 404 on the policy for up to about 10 minutes.
Rule: Re-run the apply.

### 4. A PromQL update the API cannot accept
Symptom: `200 OK` and nothing changes. An example is a metric on two resource types without a `monitored_resource` matcher.
Rule: Re-plan the same targets after every apply and require "No changes".

### 5. PromQL on log metrics
Symptom: a total lookback (window plus offset) above 25 hours is refused, and only one condition per policy is allowed. No error text was recorded.
Rule: The lint checks the condition count (GCP-4). The lookback is not linted yet (a known gap), so add up window plus offset by hand and keep it at 25 hours or less.

### 6. A log-match policy with `notification_prompts = ["OPENED","CLOSED"]`
Symptom: `400 ... log-based alert policies notification prompts must be [OPENED]`
Rule: CLOSED is allowed only on a P1 that is not a log-match policy (GCP-1, AS-7a). A log-match policy also sets `notification_rate_limit` (GCP-2).

### 7. A billing budget with threshold rules, a Pub/Sub topic only and `disable_default_iam_recipients = true`
Symptom: a bare `400 Request contains an invalid argument.` with no field detail, even with `TF_LOG=DEBUG`.
Rule: The Budgets API needs an email option: keep the default recipients, or add a monitoring email channel (GCP-5). One project chose the billing-admin email as that option for its P3 budgets. The trade-off: a budget alert then mails a person, although a P3 alert has no alert email. Whether that is acceptable is your owner's decision: ask, and record it in `decisions.md`.

### 8. Budget display name
Symptom: `exceeds length limit 60`
Rule: Names are at most 60 characters, with a test that fails above 60 (GCP-6).

### 9. A regex in a log filter written as `\\.` in HCL
Symptom: it matched a literal backslash, so the alert never fired.
Rule: Use `[.]` for a literal dot.

### 10. Edited policy text
Symptom: incidents opened just after an apply still showed the old subject and text.
Rule: Check the wording on the first real incident after the change.

### 11. An AND policy (a band of two conditions)
Symptom: it opens two incidents per fire, one per condition.
Rule: Expect one extra "Fired again" comment.

### 12. Log-match auto close
Symptom: it takes about 35 minutes in practice, so a lower level overlaps a higher level for about 20 to 35 minutes.
Rule: Accept the overlap, or use the code-computed level marker (`standard.md`, Levels per family).

### 13. Mobile push channel
Symptom: no API or Terraform resource creates it, and the Console has no "Add new" button. `gcloud beta monitoring channels list` never shows it, and `describe` returns NOT_FOUND with `type cloud_console_mobile is not allowed for this caller`.
Rule: The Google Cloud phone app creates the channel when the user selects the project in the app, a few minutes later per Google's docs. One way to cope is to read the channel name from a Terraform variable and let P1 fall back to email until the channel exists. The channel type is `cloud_console_mobile`, user-scoped, and the API hides it. Find it in the Console under Monitoring, Alerting, Edit notification channels, Mobile Devices, and copy its name with the link icon. A policy still accepts it. To prove it, one test P1 (a synthetic ERROR log line on a log-match P1) sends a real push. Do that only under the fire test rules in `fire-test.md`: the quoted approval naming the environment, the operations and the date, and `needs-input` before the real notification. Then check that the push arrives within minutes.

### 14. An untargeted prod plan shows Cloud Run `template.revision -> null`
Symptom: state noise. Do not apply it.
Rule: Build the target list without that module (Terraform 1.16 has no `-exclude`).

### 15. A saved plan with defaults when the live tfvars are missing
Symptom: drift risk.
Rule: The plan is the drift check: read every edit before applying. Keep the live tfvars somewhere durable outside the repo, not in a session scratch folder. Any secret value goes in the secret store, never in the repo or a scratch folder.

### 16. A partial apply
Symptom: some updates land and some creates fail.
Rule: Report exactly what landed and the customer risk (for example no early budget warning until the fix). Fix forward on a branch and re-plan.

### 17. A level marker matched as message text
Symptom: the lint reports AS-5d, because a text-payload match is not a marker. A reworded log message silently moves or drops the level.
Rule: Match the level by field equality on a structured field the code sets (for example `jsonPayload.alert_level`), never by message text. Put no request data in the field.

## Platform limits

- Links: at most three per alert policy (AS-4a): <https://docs.cloud.google.com/monitoring/alerts/doc-variables>
- Budget display name: at most 60 characters (GCP-6): <https://docs.cloud.google.com/billing/docs/reference/budget/rest/v1/billingAccounts.budgets>
- Auto close on log-match policies (pitfall 12); the OPENED-only rule (GCP-1) rests on the error in pitfall 6, not on this page: <https://docs.cloud.google.com/monitoring/alerts/log-based-incidents>
