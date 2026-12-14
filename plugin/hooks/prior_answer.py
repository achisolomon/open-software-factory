"""Mechanical "check the records before asking": find a line in a project's decisions.md or project-facts.md that
already answers a question to the owner. Shared by ask_guard.py and question_guard.py. Stdlib only.

Never applies to questions tagged [prod], [gate], [cost] or [delete]: those are per-action approvals an old line
cannot answer, and decisions.md is agent-writable, so a forged line must never unlock one.

Match rule (deterministic): words of 5+ letters, minus STOPWORDS, with a simple suffix (ing, ed, es, s, e) stripped.
A line matches when it shares at least MIN_SHARED of them AND they cover at least MIN_COVERAGE of the question's
distinctive words, or when it names the same task, issue or PR id (T-012, T-012-1, #123) and shares at least
MIN_SHARED_WITH_ID. The line with the most shared words wins; the first one on a tie.
"""

import re
from pathlib import Path

RECORD_FILES = (Path("docs") / "factory" / "decisions.md", Path("docs") / "architecture" / "project-facts.md")
MIN_SHARED = 4
MIN_SHARED_WITH_ID = 2
MIN_COVERAGE = 0.6
MIN_WORD = 5
QUOTE_LIMIT = 160
ANSWER_LIMIT = 400
CHECKED_MARK = re.compile(r"\bchecked:", re.I)
NO_PRIOR_TAGS = ("[prod]", "[gate]", "[cost]", "[delete]")
TAG_TEXT = re.compile(r"\[[a-z]+\]", re.I)
SUFFIX = re.compile(r"(?:ing|ed|es|s)$")
STOPWORDS = frozenset(
    "about above after again against along also another around because before being below between both could "
    "doing during either every first found going great having their there these they those through under until "
    "using where which while whole would should shall might other still since than that then this what when "
    "with without your yours factory project decision decided owner team leader".split())
WORD = re.compile(r"[a-z]{%d,}" % MIN_WORD)
TASK_ID = re.compile(r"\bT-\d+(?:-\d+)?\b|#\d+\b", re.I)
ANSWER_PART = re.compile(r'\bA: "(.*)"(?: \(by:[^)]*\))?\s*$')


def stem(word):
    return SUFFIX.sub("", word).rstrip("e")  # engine and engines both become engin


STEMMED_STOPWORDS = frozenset(stem(w) for w in STOPWORDS)


def distinctive_words(text):
    words = WORD.findall(TAG_TEXT.sub(" ", text).lower())
    return {stem(w) for w in words if w not in STOPWORDS} - STEMMED_STOPWORDS


def task_ids(text):
    return {m.upper() for m in TASK_ID.findall(text)}


def is_match(question_words, question_ids, line):
    shared = len(question_words & distinctive_words(line))
    if shared >= MIN_SHARED and shared >= MIN_COVERAGE * len(question_words):
        return True
    return shared >= MIN_SHARED_WITH_ID and bool(question_ids & task_ids(line))


def can_be_answered_by_record(question_text):
    """False for per-action approval questions: an old line never answers them."""
    lowered = question_text.lower()
    return not any(tag in lowered for tag in NO_PRIOR_TAGS)


def find_prior_answer(question_text, roots, options_text=""):
    """(path, line number, line) of the best matching record line under the project roots, or None."""
    if not can_be_answered_by_record(question_text + " " + options_text):
        return None
    if CHECKED_MARK.search(question_text) or CHECKED_MARK.search(options_text):
        return None
    words, ids = distinctive_words(question_text), task_ids(question_text)
    best, best_score = None, 0
    for root in roots:
        for relative in RECORD_FILES:
            path = Path(root) / relative
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                score = len(words & distinctive_words(line))
                if score > best_score and is_match(words, ids, line):
                    best, best_score = (path, number, line.strip()), score
    return best


def quoted_line(line):
    """The first QUOTE_LIMIT characters, plus the `A: "..."` part when the limit would cut it off."""
    shown = line[:QUOTE_LIMIT]
    answer = ANSWER_PART.search(line)
    if answer and answer.group(0) not in shown:
        shown += f' ... A: "{answer.group(1)[:ANSWER_LIMIT]}"'
    return shown


def deny_reason(hit):
    path, number, line = hit
    return REASON.format(where=path, number=number, line=quoted_line(line))


REASON = (
    "Blocked: a record may already answer this question: {where}:{number}: \"{line}\". "
    "If this line answers it, act on it and say so in the status. "
    "If it does not, re-ask and add `Checked: <why that line does not answer>` to the question text."
)
