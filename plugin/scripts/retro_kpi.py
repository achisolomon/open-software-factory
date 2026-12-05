"""The four KPI groups of the Retro Engine (D-12): one table used by the report, the digest and the tests.

Scorecard keys stay flat and unrenamed; a group only says which keys belong together, in what order, and how a
group value of several projects is combined ("sum" for counts, "mean" for ratios and medians). Stdlib only.
"""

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
        ("tokens_per_pr", "Tokens per PR", "mean"),)),
    ("speed", "Speed", (
        ("time_to_done_h", "Time to done (hours)", "mean"),
        ("median_run_min", "Median run time (minutes)", "mean"))),
)
# In the scorecard but outside the four groups.
SUPPORTING = ("touches", "compact_touches", "repeat_ask_rate", "autonomy_ratio", "median_run_calls", "business_checks",
              "task_cycle_h")
# Keys whose scorecard value is a dict: how it reduces to one number.
SCALARS = {"tokens_per_pr": lambda v: sum(v.values()), "time_to_done_h": lambda v: v["median"],
           "majors_first_review": lambda v: v["per_review"]}
HEADLINE_FALLBACK = {"approval_prompts": "ask_hits", "corrections": "corrections"}  # rows made before RT-009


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
