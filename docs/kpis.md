# Factory KPIs

The one place that defines the KPIs. The code is the source: `plugin/scripts/retro_kpi.py` (groups, labels, how projects combine) and `plugin/scripts/retro-scan` (how each value is computed). A value that cannot be measured is stored as null and shown as `n/m`, with the reason.

Order of importance: attention and corrections first, then cost and speed. Window: the scan window (a day for the daily row, 7 days for the week row).

## Constants

| Constant | Value | Meaning |
|---|---|---|
| `READ_WORDS_PER_MIN` | 230 | Reading speed of the owner |
| `TYPE_WORDS_PER_MIN` | 35 | Typing speed of the owner |
| `QUESTION_COST_MIN` | 0.2 | Minutes per question asked or tool call the owner rejected |
| `TYPED_WORDS_CAP` | 200 | Most typed words counted per touch |
| `ACK_WORDS` | 5 | A touch is a plain accept only up to this many words |

## Attention (lower is better)

| Name in reports | JSON key | Measures | Computed by | Source | Shows `n/m` when |
|---|---|---|---|---|---|
| Owner attention (minutes) | `attention_min` | Time the owner spent reading and typing | `attention_metric`: sum over touches of `heard / 230 + words / 35`, plus `0.2 * (questions + rejected tool calls)`. `heard` = words of the last assistant text read before the touch; `words` = words typed, capped at 200 | Session transcripts | No sessions |
| Questions asked | `questions` | Questions put to the owner | `scorecard`: count of AskUserQuestion questions | Session transcripts | No sessions |
| Avoidable share of questions | `avoidable_share` | Share of questions that had a recommended answer | `scorecard`: questions with an option labelled "(Recommended)" / questions | Session transcripts | No questions |
| Approval prompts | `approval_prompts` | Permission dialogs the owner had to answer | `prompt_counts`: rows with decision `owner`. Falls back to the count of hits on the ask rules when the log has no rows in the window | `attention/prompts.jsonl` in the state folder | No scan |
| Plain accepts | `ack_touches` | Touches that only said ok, yes, go, continue, approved, lgtm, sure | `scorecard`: touches of at most 5 words matching the accept pattern | Session transcripts | No sessions |

## Quality (lower is better, except where noted)

| Name in reports | JSON key | Measures | Computed by | Source | Shows `n/m` when |
|---|---|---|---|---|---|
| Interventions | `interventions` | Times the owner had to steer | `measure`: corrections + rejected tool calls | Session transcripts | No scan |
| Corrections | `corrections` | Owner messages that correct the team | `message_kind`: owner messages matching the correction pattern (no, don't, stop, wrong, again, you forgot, ...) | Session transcripts | No scan |
| Defects per PR | `defects_per_pr` | Defects found per merged PR | `mistake_metrics`: lines of kind `defect` dated in the window / merged PRs | `docs/factory/mistakes.md`, merged PR count (GitHub, or git when GitHub fails) | No `mistakes.md`; no merged PRs; GitHub skipped or unavailable |
| Repeat rate | `repeat_rate` | Share of mistakes that were made before | `mistake_metrics`: window lines whose theme has an earlier-dated line / window lines | `docs/factory/mistakes.md` | No `mistakes.md`; no mistakes in window |
| Majors per review at first review | `majors_first_review` | Blocker and Major findings per review, first version | `majors_first_review_metric`: Blocker or Major rows in the first committed version of each review report added in the window / reports | `docs/reviews/*.md` in git history of the default branch | No review reports in the window |

## Cost (lower is better)

| Name in reports | JSON key | Measures | Computed by | Source | Shows `n/m` when |
|---|---|---|---|---|---|
| Tokens per PR (no cache reads) | `tokens_per_pr` | Tokens spent per merged PR | `tokens_metric`: (input + cache write + output tokens, each message id counted once across main and subagent files) / merged PRs. Cache reads are left out (`SCALARS`) | Session transcripts, merged PR count | No merged PRs; GitHub skipped or unavailable; a row made before 0.12.1 (counted cache reads) |

## Speed (lower is better)

| Name in reports | JSON key | Measures | Computed by | Source | Shows `n/m` when |
|---|---|---|---|---|---|
| Time to done (hours) | `time_to_done_h` | Brainstorm to done in production | `time_to_done_metric`: median hours from an item's first `started` line to its first `prod` line in the window | `docs/factory/flow.md` | No `flow.md`; no item reached prod; `prod` line without a `started` line |
| Median run time (minutes) | `median_run_min` | How long the team works between two owner touches | `scorecard` with `run_gaps`: median minutes between consecutive touches of one main session | Session transcripts | Fewer than two touches in a session |

## Supporting metrics (in the scorecard, outside the four groups)

| JSON key | Measures | Computed by | Shows `n/m` when |
|---|---|---|---|
| `touches` | Times the owner was needed | `scorecard`: count of touches | Never |
| `compact_touches` | Touches that mention compact, handover or checkpoint | `scorecard` | Never |
| `repeat_ask_rate` | Share of questions asked before, or already decided | `scorecard` with `repeated_questions` / questions | No questions |
| `autonomy_ratio` | Share of sessions that needed the owner at most once | `scorecard`: sessions with at most 1 touch / sessions | No active sessions |
| `median_run_calls` | Median tool calls between two owner touches | `scorecard` with `run_gaps` | Fewer than two touches in a session |
| `business_checks` | Pass or fail of the project's own approved checks | `business_checks_metric` | Not requested; checks not approved |
| `task_cycle_h` | Hours from issue open to close of T-NNN issues closed in the window (median and p90). Not the speed KPI | `task_cycle_metric` | GitHub skipped or unavailable; no T-NNN issues closed |
| `tokens_per_pr_with_cache_reads` | Tokens per PR, cache reads included (label "Tokens per PR, cache reads included") | `tokens_metric`: all four token fields summed / merged PRs | Same as `tokens_per_pr` |

## How projects combine

`retro_kpi.py` `KPI_GROUPS`: counts are summed (`attention_min`, `questions`, `approval_prompts`, `ack_touches`, `interventions`, `corrections`). Ratios, medians and per-PR values are averaged over the projects that have a value (`combine`), a shortcut that is a mean of project ratios, not a ratio of summed counts.

## Where the numbers live

| What | Where |
|---|---|
| Weekly reports | `docs/retros/`, for example [2026-12-11-weekly-kpi-report.md](retros/2026-12-11-weekly-kpi-report.md) |
| Raw history | `~/.software-factory/kpi/history.jsonl` on the owner's machine, not in the repo |
| Scan (computes every value) | `plugin/scripts/retro-scan` |
| Groups, labels, combining | `plugin/scripts/retro_kpi.py` |
| Session rows | `~/.software-factory/kpi/sessions.jsonl`: one row per session per UTC day with the plugin version, written by `plugin/scripts/session-kpis` when a session starts or ends (only when the daily retro is on). `session-kpis --csv` prints them. To compare versions, divide by `tool_calls`: raw totals mostly show how much work ran |
| History store | `plugin/scripts/kpi_store.py` |
| Reports | `plugin/scripts/retro-digest`, `plugin/scripts/retro-daily` |
