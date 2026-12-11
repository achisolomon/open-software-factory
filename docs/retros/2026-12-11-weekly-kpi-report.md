# Factory KPI report, week ending 2026-12-11

The factory tracks four KPI groups: Attention (the owner's time), Quality, Cost and Speed. This report covers the 5 projects that had sessions between 2026-12-04 and 2026-12-11. Project names are anonymized: Factory plugin is this repository; Projects A to D are private projects.

## Summary

- **Attention.** The owner spent 26.2 hours: 274 questions (about 85% rated avoidable), 93 approval prompts and 113 corrections. Project A took half of that time.
- **The totals rose because of volume.** Project A ran 22 sessions this week against 7 the week before. Per session, friction fell in most projects:

  | Project | Ask prompts per session, earlier peak | This week |
  |---|---|---|
  | Project C | 12.6 (Nov 28) | 1.6 |
  | Factory plugin | 10.7 (Nov 28) | 1.4 |
  | Project A | 5.7 (Dec 6) | 1.5 |

- **Quality is the weak group.** In Projects A and B almost every first code review finds a Major issue (0.95 and 0.94 Majors per review). Corrections in Project A went from 21 to 56.
- **Speed is mostly unmeasured.** Projects have no flow file, and the GitHub API fails a certificate check inside the sandbox, so time to done and CI times show n/m.

## Scorecard

"prev" is the project's previous 7-day window. Only Projects A, B and C have one. The Project B previous window overlaps this one by 5 days.

### Attention

| Project | Sessions | Attention min | prev | Questions | prev | Avoidable | Approval prompts | prev |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Project A | 22 | 778 | 395 | 47 | 16 | 74% | 33 | 10 |
| Project B | 7 | 347 | 351 | 131 | 143 | 93% | 30 | 46 |
| Project C | 9 | 235 | 364 | 58 | 51 | 84% | 14 | 27 |
| Factory plugin | 10 | 160 | n/a | 34 | n/a | 91% | 14 | n/a |
| Project D | 1 | 54 | n/a | 4 | n/a | 100% | 2 | n/a |
| **Total** | 49 | **1573** | | **274** | | | **93** | |

### Quality

| Project | Corrections | prev | Majors per first review | prev | Defects per PR |
|---|---:|---:|---:|---:|---:|
| Project A | 56 | 21 | 0.95 | 1.9 | n/m |
| Project B | 22 | 23 | 0.94 | 0.64 | n/m |
| Project C | 25 | 32 | 0.55 | 0.45 | n/m |
| Factory plugin | 8 | n/a | n/m | n/a | n/m |
| Project D | 2 | n/a | 0.64 | n/a | n/m |

Defects per PR and repeat rate need a mistakes file in each project's main checkout. None has one yet.

### Cost

| Project | Tokens per PR (no cache reads) | prev |
|---|---:|---:|
| Factory plugin | 8.4M | n/a |
| Project A | 2.2M | 0.52M |
| Project C | 1.8M | 1.4M |
| Project B | 0.42M | 0.79M |
| Project D | 0.15M | n/a |

### Speed

| Project | Median run, minutes | prev | Time to done |
|---|---:|---:|---|
| Factory plugin | 7.6 | n/a | n/m |
| Project C | 7.5 | 4.0 | n/m |
| Project A | 4.6 | 3.9 | n/m |
| Project B | 4.4 | 4.9 | n/m |
| Project D | 2.3 | n/a | n/m |

## Trend since the first retro (per session, 7-day windows)

The KPI history starts on Dec 5. The retro friction history goes back to Nov 22. Windows of retros run close together overlap.

| Week ending | Project | Sessions | Corrections | Ask prompts | Hook blocks | Sandbox-off | Errors |
|---|---|---:|---:|---:|---:|---:|---:|
| Nov 22 | Factory plugin | 7 | 3.3 | 4.6 | 37.4 | 81.3 | 76.7 |
| Nov 25 | Project A | 3 | 0.3 | 3.0 | 8.7 | 20.3 | 24.7 |
| Nov 25 | Project C | 9 | 9.1 | 8.6 | 32.2 | 188.7 | 106.0 |
| Nov 28 | Project A | 7 | 16.0 | 2.1 | 6.1 | 41.7 | 34.3 |
| Nov 28 | Project C | 9 | 9.7 | 12.6 | 29.9 | 236.0 | 127.1 |
| Nov 28 | Factory plugin | 3 | 0.7 | 10.7 | 76.0 | 194.3 | 141.7 |
| Dec 4 | Project A | 7 | 1.6 | 1.6 | 4.7 | 31.7 | 24.6 |
| Dec 4 | Project C | 8 | 5.0 | 9.9 | 27.0 | 194.4 | 136.5 |
| Dec 4 | Factory plugin | 5 | 0.2 | 4.0 | 21.8 | 76.0 | 108.4 |
| Dec 4 | Project D | 2 | 0.0 | 1.0 | 2.5 | 33.0 | 11.5 |
| Dec 6 | Project A | 7 | 2.6 | 5.7 | 22.3 | 52.0 | 105.9 |
| Dec 6 | Project C | 8 | 4.6 | 8.6 | 26.8 | 169.1 | 130.2 |
| Dec 6 | Factory plugin | 9 | 0.7 | 3.6 | 25.4 | 148.0 | 108.8 |
| Dec 6 | Project D | 2 | 1.0 | 3.0 | 4.0 | 65.0 | 16.5 |
| Dec 9 | Project B | 6 | 3.8 | 7.7 | 24.3 | 188.3 | 154.3 |
| Dec 11 | Project A | 22 | 2.5 | 1.5 | 11.9 | 19.6 | 74.2 |
| Dec 11 | Project B | 7 | 3.1 | 4.3 | 9.7 | 112.9 | 63.3 |
| Dec 11 | Project C | 9 | 2.8 | 1.6 | 20.1 | 47.6 | 112.3 |
| Dec 11 | Factory plugin | 10 | 0.8 | 1.4 | 23.7 | 134.6 | 91.2 |
| Dec 11 | Project D | 1 | 2.0 | 2.0 | 6.0 | 120.0 | 26.0 |

What moved:

- **Ask prompts per session.** They fell in every project with history. Project C went from 12.6 at its peak to 1.6, and the Factory plugin from 10.7 to 1.4.
- **Sandbox-off commands per session.** Project C fell from 236 to 48 after the terraform change, and Project A from 52 to 20.
- **Hook blocks per session.** The Factory plugin and Project C stay at 20 to 25 per session. Path rules for agents are live, but agents still break them.

## Frictions and corrective actions per project

### Factory plugin

**Frictions measured**

- **Path hooks block agents often.** 129 of 237 blocks: 70 for paths outside the project, 42 for cd chains, 17 for variables in paths.
- **Many commands leave the sandbox.** 1346 ran outside it. GitHub CLI fails a certificate check inside the sandbox and retries outside.
- **Developer tasks are too big.** 56 dispatches averaged 95.4 tool calls each, with a p90 of 84.5 minutes.

**Actions**

- **Certificate fix (owner, proposal).** Make the sandboxed GitHub CLI trust the system certificates, or keep every GitHub CLI call standalone.
- **Task size cap (owner decides).** Developers hand back near 80 tool calls.
- **Mistakes file (open).** Add one so Quality KPIs can be measured.
- **Duplicate path rule (dropped).** The live rule already covers it. Blocks persist, so the next fix should be in the hook, not another rule.

### Project A (web application)

**Frictions measured**

- **Path blocks.** 108 for paths outside the project, 37 from the file-write gate, 31 for cd chains.
- **Corrections rose from 21 to 56.** The owner asked about 5 times for everything as code, with no manual steps.
- **Big tasks and weak first reviews.** 47 developer dispatches had a p90 of 61 minutes, and first reviews found 95 Majors in 100 reviews.

**Actions**

- **Brain note: everything as code (draft).** A manual step comes only with a step-by-step guide, and its output saved to a file.
- **Brain note: secrets (draft).** Never read or replace a secret value. The owner pastes it.
- **Split large coding tasks (next retro).**
- **Fix the facts file (open),** so the business checks can run.
- **Retired today:** the rule to save the full plan output to a file. Corrections per session rose after it went live.

### Project B (infrastructure)

**Frictions measured**

- **Work done in the wrong repository.** 5 of 22 corrections, and the most common hook block.
- **DevOps tasks are too big.** 91.5 tool calls each, with a p90 of 72 minutes.
- **Many commands leave the sandbox.** Terraform 122, shell scripts 105, read-only cloud logging 48.

**Actions**

- **Live today:** DevOps splits infrastructure work into one brief per environment and lane, under 30 minutes and about 60 tool calls.
- **Brain note (draft).** Every brief names the repository that owns the work.
- **Sandbox exclusions (owner, proposal).** Add them for terraform and read-only cloud reads.
- **Kept:** the env-variable command fix cut that shape from 18 to 3.9 per session.
- **Gap:** 131 questions, 93% avoidable, and no change addresses them yet.

### Project C (product)

**Frictions measured**

- **Shell-shape blocks.** About 137 of 181 blocks: 65 for shell form, 38 for paths outside the project, 28 for cd chains.
- **Read-only cloud log reads leave the sandbox.** 39 of them.
- **Avoidable questions and big tasks.** 58 questions, 84% avoidable. The owner repeated that GitHub issue edits need no approval. Developer tasks had a p90 of 64 minutes.

**Actions**

- **Sandbox exclusion (owner, proposal).** Exclude read-only cloud log reads.
- **Allow rules (owner decides).** Allow GitHub issue and epic edits.
- **Kept:** the terraform sandbox fix cut that shape from 25 to 8.8 per session.

### Project D (store)

**Frictions measured**

- **Remote-machine setup ran through chained ssh calls.** 51 of them, all outside the sandbox.
- **GitHub polling left the sandbox.** 11 of 15 GitHub writes ran outside it.

**Actions**

- **Brain note (draft).** Each remote action is one script, run with one standalone ssh call. Waiting uses a monitor, not sleep.

## Team commitments (from the team retro meetings)

| Role | Commitment | KPI | Due |
|---|---|---|---|
| Team lead | Check the decisions log and the approvals ledger before asking. Ask only true gate questions, batched once per wave. | questions | Dec 15 |
| Software developer | Self-review the diff against the checklist before handoff. Use absolute-path git, npm and gh flags only. | Majors per review | Dec 13 |
| Software architect | Put recurring review findings into each task's acceptance criteria. Split tasks over 5 files. | Majors per review | Dec 13 |
| Security engineer | Run the scanners the brief names in one batch. File all Majors in the first review. | Majors per review | Dec 13 |
| Test automation engineer | Run the affected tests first. File each Major once, with a failing test. | approval prompts | Dec 13 |
| DevOps engineer | Run each cloud CLI and git step as one standalone call. Run steps over 3 minutes in the background. | approval prompts | Dec 13 |
| UX/UI designer | Require the approved mock and spec in the brief. Check the result against the mock before approving. | Majors per review | Dec 13 |
| Project manager | Use the GitHub MCP tools first. Do one board sync per wave. | median run | Dec 13 |
| Product manager | Read the decisions log first. Ask at most 6 questions in one batch, each with a recommended option. | questions | Dec 13 |

## Decisions taken on 2026-12-11

- **Approved:** split DevOps infrastructure tasks per environment and lane.
- **Dropped:** three developer path and shell rules. They duplicated rules already live.
- **Retired:** the plan-output rule for Project A, because its metric got worse.

## Known gaps in the data

- **The meeting did not run.** Today's daily retro meeting found no scans to cover. The meeting before it heard only 1 of 13 roles.
- **Missing inputs.** No project has a mistakes file or a flow file in its main checkout. Two projects have invalid facts files, so the business checks did not run.
- **No CI or review data.** The GitHub API fails a certificate check inside the sandbox, so CI times and review comments are missing.
