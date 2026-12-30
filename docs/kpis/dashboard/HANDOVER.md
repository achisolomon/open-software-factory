# Handover 2026-12-22: public KPI dashboard

For the session that takes this forward. Everything you need is in this folder
(`docs/kpis/dashboard/` on branch `kpi-dashboard-handover`).

## Update 2026-12-30: merged with main at 0.14.4

This branch now contains main up to release 0.14.4. Read this section first: where it differs from
the text below, this section wins.

- **Done on main (PR 763, release 0.14.4):** every factory session writes its own KPIs when a session
  starts or ends, one row per session per UTC day with the plugin version, to
  `~/.software-factory/kpi/sessions.jsonl` (`plugin/scripts/session-kpis`, `--csv` prints them). It runs
  only on a machine where the daily retro is on. This covers the local half of step 2 of the plan.
- **Still to do:** the public export with its leak test, moving anonymized rows from each machine to the
  repo, the repo page, the `/kpis` web page, and the Action that refreshes it. Nothing is published yet.
- **Use both sources.** `sessions.jsonl` has attention, approval prompts, questions, corrections and
  median run. It has no majors at first review and no tokens per PR (it has raw tokens): those two still
  come from `history.jsonl`. Do not add the two sources together for the same KPI.
- **Session rows are private.** They hold the project folder name, a project key and the session id. None
  of the three may reach the public export. Count a session and day once: the newest row wins
  (`read_rows()`).
- **Owner requirement:** KPIs are published at the end of each session, in every project. Assumed, not yet
  confirmed by the owner: the daily retro also runs the publish, to catch a session that crashed.
- **Data to refresh:** `data/` stops at 2026-12-21. Add the rows since then and the releases 0.14.1 to
  0.14.4. "PR 759 (unreleased)" shipped in 0.14.1.
- **Website name:** the owner wrote opensoftware.ai; the site in `gh-pages` is opensoftwarefactory.ai.
- **One session only.** Start one Team Lead session for this work and close the others.

## Goal (owner, 2026-12-22)

Publish the factory's KPI trends to the world, in this repo and on opensoftwarefactory.ai.
Owner wording: "we show to the world that we are building, and we show that we have bugs,
and show the progress of the team." Honest numbers, bad days included. KPIs must keep being
reported automatically from every Team Lead wherever it runs (laptop sessions, factory host
containers, every project), so the page refreshes on its own.

## What exists

- A private prototype page the owner approved ("This looks very good"). Its design, to copy:
  1. Table at the top, "What each version changed, and what happened next": one row per
     release with date, version, main change, release notes, days in window, and per-day
     attention minutes, approval prompts, questions, corrections, plus median majors at first
     review. Each value shows its % change against the previous release window, green when
     better (lower), red when worse.
  2. Seven line charts, one per KPI: attention minutes, approval prompts, questions,
     corrections, majors at first review, tokens per PR (millions), median run (minutes).
     Each chart has a dashed vertical line per release, labeled with the version; hovering
     the line shows the headline and notes; hovering a point shows date, value, number of
     active projects and any release that day.
  3. A caveat line: windows are 1 to 6 days and the number of active projects varies, so
     compare trends, not single days.
- Data in `data/` (already anonymized, aggregated across projects, no project names):
  - `kpi_daily.csv`: day, attention_min, approval_prompts, questions, corrections,
    majors_first_review, tokens_per_pr_M, median_run_min, projects (active project count).
    Counts are summed across projects; majors, tokens per PR and run are medians across
    projects. The first day's tokens per PR (304M) was dropped as an outlier.
  - `releases.csv`: date, version, headline, notes (from CHANGELOG.md).
  - `release-effects.md`: the version table as Markdown (the team's copy).
- Source of truth (on each machine that runs the factory, not in the repo):
  `~/.software-factory/kpi/history.jsonl`, one row per project per day, written by the daily
  retro. Code that writes and reads it: `plugin/scripts/retro_kpi.py`,
  `plugin/scripts/kpi_store.py`, `plugin/scripts/retro-daily`, `plugin/scripts/retro-digest`,
  `retro-check kpis|trend`. KPI definitions: `docs/kpis.md`. Precedent for an anonymized
  public report: `docs/retros/2026-12-11-weekly-kpi-report.md`.
- Release effect rule: per-day mean of each count KPI from the release day until the next
  release (exclusive); majors is the median of days that have a value; % change against the
  previous release row.
- Website: branch `gh-pages` of this repo serves opensoftwarefactory.ai (multi-page site).

## Hard rules

- Anonymize everything public: never name a real project, client, person or local path.
  Use made-up labels ("project A") or aggregates only. Strip paths and session ids.
  The public export is an allowlist of fields, never a blocklist, and a test must fail if a
  non-allowlisted field or a known private name leaks (keep the private name list out of
  the repo: read it from a local, untracked file or a CI secret).
- No credentials held by Claude. Any publish job runs in GitHub Actions with the repo's own
  token, or through the owner's signed-in gh.
- No em dash characters in any text.
- Landing page: visuals over words; no code-drawn characters; each go-live step needs the
  owner's yes on a preview first.

## Suggested plan

1. Export: a script in `plugin/scripts` (for example `retro-check publish-kpis`) that reads
   history.jsonl and CHANGELOG.md, aggregates across projects and writes `kpi_daily.csv`,
   `releases.csv` and `release-effects.md` with the format above. Unit tests with fixtures,
   including the leak test.
2. Reporting from every Team Lead: each machine and each factory host container runs the
   daily retro and writes its own history.jsonl. Decide how their anonymized daily rows reach
   the export (for example a retro PR that updates `docs/kpis/dashboard/data/`), and make sure
   rows from a laptop and a container for the same project and day are not counted twice.
3. Repo page: `docs/kpis/dashboard/README.md` with the version table and charts as SVG made
   by the script, refreshed by the weekly retro PR.
4. Website: a `/kpis` page on gh-pages (static HTML with d3 or plain SVG from the same CSVs),
   linked from the nav and the README; a GitHub Action refreshes it from main.
5. Show the owner a preview before it goes live.

## Out of scope

Release 0.14.1 (cutting approval asks) runs in another session; it will add a 0.14.1 row.
