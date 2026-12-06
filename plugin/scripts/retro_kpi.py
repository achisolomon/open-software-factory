"""The four KPI groups of the Retro Engine (D-12): one table used by the report, the digest and the tests.

Scorecard keys stay flat and unrenamed; a group only says which keys belong together, in what order, and how a
group value of several projects is combined ("sum" for counts, "mean" for ratios and medians). Stdlib only.
"""

import datetime
import re

KPI_GROUPS = (
    ("attention", "Attention", (
        ("attention_min", "Owner attention (minutes)", "sum"),
        ("questions", "Questions asked", "sum"),
        ("avoidable_share", "Avoidable share of questions", "mean"),
        ("approval_prompts", "Approval prompts", "sum"),
        ("ack_touches", "Plain accepts", "sum"))),
    ("quality", "Quality", (
        ("interventions", "Interventions", "sum"),
        ("corrections", "Corrections", "sum"),
        ("defects_per_pr", "Defects per PR", "mean"),
        ("repeat_rate", "Repeat rate", "mean"),
        ("majors_first_review", "Majors per review at first review", "mean"))),
    ("cost", "Cost", (
        ("tokens_per_pr", "Tokens per PR (no cache reads)", "mean"),)),
    ("speed", "Speed", (
        ("time_to_done_h", "Time to done (hours)", "mean"),
        ("median_run_min", "Median run time (minutes)", "mean"))),
)
# In the scorecard but outside the four groups.
SUPPORTING = ("touches", "compact_touches", "repeat_ask_rate", "autonomy_ratio", "median_run_calls", "business_checks",
              "task_cycle_h", "tokens_per_pr_with_cache_reads")
SUPPORTING_LABELS = {"tokens_per_pr_with_cache_reads": "Tokens per PR, cache reads included"}
SUPPORTING_SOURCE = {"tokens_per_pr_with_cache_reads": "tokens_per_pr"}  # supporting key: the scorecard entry it reads
LEGACY_TOKENS_WHY = "counted cache reads before 0.12.1"
# Keys whose scorecard value is a dict: how it reduces to one number.
SCALARS = {"tokens_per_pr": lambda v: sum(n for field, n in v.items() if field != "cache_read"),
           "tokens_per_pr_with_cache_reads": lambda v: sum(v.values()), "time_to_done_h": lambda v: v["median"],
           "majors_first_review": lambda v: v["per_review"]}
HEADLINE_FALLBACK = {"approval_prompts": "ask_hits", "corrections": "corrections"}  # rows made before RT-009


NOT_MEASURED = "n/m"
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def day_of(record):
    """The day (YYYY-MM-DD) a store record's window ended, or None."""
    day = str(record.get("until"))[:10]
    return day if DAY.fullmatch(day) else None


def is_day_row(record):
    """False for a 7-day week row: its sums are not one day's numbers (F-1)."""
    return record.get("kind") != "week" and record.get("window_days") != 7


def is_week_row(record):
    """True for a 7-day week row. window_days must be the int 7: rows from before 0.12.1 have none."""
    return record.get("kind") == "week" and type(record.get("window_days")) is int and record["window_days"] == 7


def row_pair(record):
    """(groups, whys) of a store record. A row made before 0.12.1 has no `tokens_per_pr_with_cache_reads`: its tokens
    counted cache reads, so they are not comparable and read as not measured."""
    groups, whys = record["groups"], dict(record.get("whys") or {})
    cost = groups.get("cost") or {}
    if "tokens_per_pr_with_cache_reads" not in (record.get("supporting") or {}) and cost.get("tokens_per_pr") is not None:
        groups = dict(groups, cost=dict(cost, tokens_per_pr=None))
        whys["tokens_per_pr"] = LEGACY_TOKENS_WHY
    return groups, whys


def newest_per_project(records, keep):
    """{slug: (row day, newest record)} over the day rows whose day `keep` accepts. Newest means the latest day, then
    the latest `at`."""
    newest = {}
    for record in records:
        slug, row_day = record.get("project_slug"), day_of(record)
        if not (is_day_row(record) and row_day and keep(row_day)):
            continue
        held = newest.get(slug)
        if held is None or (row_day, str(record.get("at"))) >= (held[0], str(held[1].get("at"))):
            newest[slug] = (row_day, record)
    return newest


def day_rows(records, day):
    """(groups, whys) of the day's newest daily record of each project: the store is the one source (RT-015)."""
    return [row_pair(r) for _d, r in newest_per_project(records, lambda d: d == day).values()]


def newest_rows(records, day, lookback_days=7):
    """[(row day, record)] of each project's newest daily record that ended on or before `day`, at most
    `lookback_days` earlier. A project with none in that span is left out."""
    oldest = (datetime.date.fromisoformat(day) - datetime.timedelta(days=lookback_days)).isoformat()
    return list(newest_per_project(records, lambda d: oldest <= d <= day).values())


def combine(values, how):
    """One number of several projects: counts add up, ratios and medians are averaged (shortcut: a mean of project
    ratios, not a ratio of summed counts; upgrade when the store keeps counts)."""
    values = [v for v in values if v is not None]
    if not values:
        return None
    return round(sum(values) if how == "sum" else sum(values) / len(values), 2)


def aggregate(rows):
    """({group: {key: number or None}}, {key: why}) over per-project (groups, whys) pairs. Shared by the digest and the
    daily meeting, so both sum the same way."""
    groups, whys = {}, {}
    for group, _title, kpis in KPI_GROUPS:
        groups[group] = {}
        for key, _label, how in kpis:
            groups[group][key] = combine([(g.get(group) or {}).get(key) for g, _w in rows], how)
            if groups[group][key] is None:
                whys[key] = next((w[key] for _g, w in rows if key in w), NOT_MEASURED)
    return groups, whys


def group_keys():
    return [key for _g, _t, kpis in KPI_GROUPS for key, _l, _a in kpis]


def groups_table():
    """KPI_GROUPS as plain data, for `retro-check kpis`."""
    return [{"group": g, "title": t, "kpis": [{"key": k, "label": l, "combine": a} for k, l, a in kpis]}
            for g, t, kpis in KPI_GROUPS]


def scalar(key, entry):
    """(value or None, why or None) of one scorecard entry {"value": ..., "why": ...}."""
    if not isinstance(entry, dict):
        return None, "not measured"
    value = entry.get("value")
    if value is None:
        return None, entry.get("why", "not measured")
    try:
        return (SCALARS[key](value) if key in SCALARS else value), None
    except (KeyError, TypeError, AttributeError):
        return None, "not measured"


def groups_of(scan):
    """({group: {key: number or None}}, {key: why}) of a scan or a history row (it has `scorecard`, maybe `headline`)."""
    card, headline = scan.get("scorecard") or {}, scan.get("headline") or {}
    groups, whys = {}, {}
    for group, _title, kpis in KPI_GROUPS:
        groups[group] = {}
        for key, _label, _how in kpis:
            if key not in card and key in HEADLINE_FALLBACK and HEADLINE_FALLBACK[key] in headline:
                card = dict(card, **{key: {"value": headline[HEADLINE_FALLBACK[key]]}})
            value, why = scalar(key, card.get(key))
            groups[group][key] = value
            if value is None:
                whys[key] = why or "not measured"
    return groups, whys
