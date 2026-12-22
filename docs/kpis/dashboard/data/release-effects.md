# Release effects on KPIs

Per day averages across all projects, from the release day until the next release. Majors is the median per PR at first review. Lower is better. Windows are short (1 to 6 days), so read trends, not single values.

| Date | Version | Main changes | Days | Attention min/day | Prompts/day | Questions/day | Corrections/day | Majors |
|---|---|---|---|---|---|---|---|---|
| 2026-12-05 | 0.11.2 | Retro covers all projects; prod-only approvals | 1 | 66 | 3 | 2 | 5 | n/a |
| 2026-12-06 | 0.11.3 to 0.12.1 | SRE agent; safer cleanup; retro fixes | 4 | 180 (+173%) | 18 (+500%) | 50 (+2400%) | 12 (+140%) | 0.59 |
| 2026-12-11 | 0.12.2 | Only production changes ask | 1 | 9 (-95%) | 0 (-100%) | 8 (-84%) | 2 (-83%) | n/a |
| 2026-12-12 | 0.12.3 to 0.12.6 | Chief of Staff answers dialogs | 1 | 45 (+400%) | 0 | 2 (-75%) | 5 (+150%) | n/a |
| 2026-12-13 | 0.13.0 | DBA agent | 1 | 413 (+818%) | 365 | 56 (+2700%) | 28 (+460%) | 0.26 |
| 2026-12-14 | 0.14.0 | Container host; owner inbox; prior-answer check | 6 | 84 (-80%) | 57 (-84%) | 30 (-46%) | 6 (-79%) | 1.07 (+312%) |
| 2026-12-21 | PR 759 (unreleased) | Container gh gate; 7 retro rules | 1 | 446 (+431%) | 227 (+298%) | 13 (-57%) | 24 (+300%) | 0.58 (-46%) |

Change in parentheses is against the previous release window. Source: the daily retro KPI history, aggregated across projects.
