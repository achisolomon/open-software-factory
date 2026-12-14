"""Mechanical "check the records before asking": find a line in a project's decisions.md or project-facts.md that
already answers a question to the owner. Shared by ask_guard.py and question_guard.py. Stdlib only.

Match rule (deterministic): a line matches when it shares at least MIN_SHARED distinctive words with the question
(words of 5+ letters, minus STOPWORDS), or when it names the same task, issue or PR id (T-012, T-012-1, #123) and
shares at least 1 distinctive word. The line with the most shared words wins; the first one on a tie.
"""

import re
from pathlib import Path

RECORD_FILES = (Path("docs") / "factory" / "decisions.md", Path("docs") / "architecture" / "project-facts.md")
MIN_SHARED = 3
MIN_WORD = 5
QUOTE_LIMIT = 160
CHECKED_MARK = "checked:"
STOPWORDS = frozenset(
    "about above after again against along also another around because before being below between both could "
    "doing during either every first found going great having their there these they those through under until "
    "using where which while whole would should shall might other still since than that then this what when "
    "with without your yours".split())
WORD = re.compile(r"[a-z]{%d,}" % MIN_WORD)
TASK_ID = re.compile(r"\bT-\d+(?:-\d+)?\b|#\d+\b", re.I)

REASON = (
    "Blocked: a record may already answer this question: {where}:{number}: \"{line}\". "
    "If this line answers it, act on it and say so in the status. "
    "If it does not, re-ask and add `Checked: <why that line does not answer>` to the question text."
)


def distinctive_words(text):
    return set(WORD.findall(text.lower())) - STOPWORDS


def task_ids(text):
    return {m.upper() for m in TASK_ID.findall(text)}


def is_match(question_words, question_ids, line):
    shared = len(question_words & distinctive_words(line))
    return shared >= MIN_SHARED or (shared >= 1 and bool(question_ids & task_ids(line)))


def find_prior_answer(question_text, roots):
    """(path, line number, line) of the best matching record line under the project roots, or None."""
    if CHECKED_MARK in question_text.lower():
        return None
    words, ids = distinctive_words(question_text), task_ids(question_text)
    best, best_score = None, 0
    for root in roots:
        for relative in RECORD_FILES:
            path = Path(root) / relative
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                score = len(words & distinctive_words(line))
                if score > best_score and is_match(words, ids, line):
                    best, best_score = (path, number, line.strip()), score
    return best


def deny_reason(hit):
    path, number, line = hit
    return REASON.format(where=path, number=number, line=line[:QUOTE_LIMIT])
