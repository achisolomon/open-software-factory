"""PreToolUse hook (Bash) for Software Factory sessions: the only hook that may answer allow.

Under `Approvals: prod-only` in the project facts it lets a few commands through without a prompt when it can
prove they touch only a non-prod target. Everything else stays silent, so `gate.py` and the user's own permission
rules decide. It never answers deny or ask. Any doubt, error or timeout is silence (prod).
"""

import os


def single_simple_command(text):
    """The words of text when it is exactly one simple command, else None.

    Simple means one pipeline segment with no operator or redirect, no command substitution, no heredoc, no
    NAME=value word and no wrapper (sudo, env, xargs, ...). Both hooks use this one predicate (gate.py imports it), so the command that is judged is the command that runs.
    A word with "$" or a backtick is unresolved at hook time, so it also counts as not simple.
    """
    import gate  # imported here because gate.py imports this module at its top

    try:
        tokens, bodies, subs = gate.lex(text.strip())
    except ValueError:
        return None
    words = [token for token, _ in tokens]
    if not words or bodies or subs or any(is_op for _, is_op in tokens):
        return None
    if gate.ASSIGNMENT.match(words[0]) or os.path.basename(words[0]) in gate.WRAPPERS:
        return None
    if any(c in word for word in words for c in "$`"):
        return None
    return words
