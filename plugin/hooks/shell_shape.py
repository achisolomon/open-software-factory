"""PreToolUse hook (Bash): a factory subagent gets the corrected command when it sends a blocked shell shape.

Contract rule 9.15 ("Shell form") bans three shapes because a permission rule cannot match them:
a `cd <dir> && <cmd>` chain, a shell variable as the path of `git -C`, `terraform -chdir=` or `npm --prefix`,
and a `for`, `while` or `until` loop around `git`, `gh`, `gcloud` or `terraform`. A bare block message made agents
retry the same chain, so the deny reason here holds the command to run instead. The main session is not checked.

The command is first split into top-level commands (quotes, `$(...)`, `(...)` and heredoc bodies never split),
and a shape counts only at the start of a top-level command, so quoted text and heredocs are never denied.
Every corrected command is a single call with no `cd`, no loop and no shell variable as a directory.
"""

import json
from pathlib import Path
import re
import shlex
import sys

from host_mode import in_container

FACTORY_AGENTS = {path.stem for path in (Path(__file__).resolve().parents[1] / "agents").glob("*.md")}

SEPARATORS = ("&&", "||", ";", "\n")
HEREDOC = re.compile(r"""<<(-?)\s*(['"]?)(\w+)\2""")
CD = re.compile(r"""cd\s+("[^"]*"|'[^']*'|\S+)""")
LOOP_WORDS = ("for", "while", "until")
COMPOUND_WORDS = LOOP_WORDS + ("do", "done", "if", "then", "else", "fi", "case", "esac")
LOOP_HEADER = re.compile(r"for\s+(\w+)\s+in\s+(.*)", re.DOTALL)
NON_LITERAL_ITEMS = re.compile(r"[$`*?(]")
TOOLS = ("git", "gh", "gcloud", "terraform")
DIRECTORY_FLAG = {"git": "git -C {dir} {args}", "npm": "npm --prefix {dir} {args}",
                  "terraform": "terraform -chdir={dir} {args}"}
# A flag before -C takes its value (`-c k=v`) or none (`--no-pager`); `${W:-x}` and `$(pwd)` are one word.
VARIABLE_PATH = re.compile(
    r"""^(\s*(?:git(?:\s+(?:-c\s+\S+|--[\w-]+(?:=\S+)?))*\s+-C\s+|npm\s+--prefix[=\s]\s*|terraform\s+-chdir=))"""
    r"""(?P<quote>"?)(?P<path>[^\s"']*\$[^\s"']*)(?P=quote)""")
VARIABLE_REF = re.compile(r"\$\{(\w+)[^}]*\}|\$\((\w+)\)|\$(\w+)")
PLACEHOLDER_NOTE = "Fill each placeholder (/LITERAL/PATH/OF/NAME, OWNER/REPO) with the real value."


def split_commands(command):
    """Top-level commands as (start, end, separator) spans. Quoted text, `(...)` and heredoc bodies never split."""
    spans, start, depth, quote, pending, i = [], 0, 0, None, [], 0
    while i < len(command):
        char = command[i]
        if quote:
            if char == "\\" and quote == '"':
                i += 1
            elif char == quote:
                quote = None
        elif char == "\\":
            i += 1
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif command.startswith("<<", i) and not command.startswith("<<<", i):
            heredoc = HEREDOC.match(command, i)
            if heredoc:
                pending.append((heredoc.group(3), bool(heredoc.group(1))))
                i = heredoc.end() - 1
        elif char == "\n" and pending:
            i = end_of_heredocs(command, i, pending)
            pending = []
        elif depth == 0:
            separator = next((s for s in SEPARATORS if command.startswith(s, i)), None)
            if separator:
                spans.append((start, i, separator))
                i += len(separator) - 1
                start = i + 1
        i += 1
    spans.append((start, len(command), ""))
    return spans


def end_of_heredocs(command, newline, pending):
    """Index of the newline that ends the last heredoc terminator line (or the end of the command)."""
    position = newline
    for delimiter, strip_tabs in pending:
        while True:
            line_end = command.find("\n", position + 1)
            line = command[position + 1:] if line_end < 0 else command[position + 1:line_end]
            position = len(command) if line_end < 0 else line_end
            if line_end < 0 or (line.strip() if strip_tabs else line) == delimiter:
                break
    return position


def first_word(text):
    return text.split(None, 1)[0] if text.split() else ""


def literal(token, quoted):
    """The token with each shell variable turned into an inert placeholder path, single-quoted unless already quoted."""
    if "$" not in token:
        return token
    text = VARIABLE_REF.sub(lambda m: "/LITERAL/PATH/OF/" + next(g for g in m.groups() if g), token)
    return text if quoted else f"'{text}'"


def literal_variable_path(call):
    """The call with a shell-variable directory (shape 2) replaced by a placeholder; unchanged if it has none."""
    return VARIABLE_PATH.sub(
        lambda m: m.group(1) + m.group("quote") + literal(m.group("path"), bool(m.group("quote"))) + m.group("quote"),
        call, count=1)


def join_directory(base, new):
    if new.strip("\"'").startswith(("/", "~", "$")):
        return new
    joined = base.strip("\"'").rstrip("/") + "/" + new.strip("\"'")
    return f'"{joined}"' if " " in joined else joined


def with_directory(call, directory):
    tool, _, arguments = call.partition(" ")
    arguments = arguments.strip()
    directory = literal(directory, directory[:1] in "\"'")
    if tool in DIRECTORY_FLAG:
        return DIRECTORY_FLAG[tool].format(dir=directory, args=arguments).strip()
    if tool == "gh":
        if re.search(r"(?:^|\s)(?:-R|--repo)(?:\s|=)", arguments):
            return call
        if arguments.startswith("api"):
            return f"{call}  (gh api has no -R: write the owner and repo into the endpoint path)"
        return f"gh -R OWNER/REPO {arguments}".strip()
    return f"{call}  (no cd: give every path as an absolute path under {directory})"


def after_cd_chain(command, spans):
    """Shape 1: `cd <dir>` then more commands. Every later command gets the directory, one call each."""
    texts = [command[start:end].strip() for start, end, _ in spans]
    cd = CD.fullmatch(texts[0])
    if not cd or spans[0][2] not in ("&&", ";", "\n"):
        return None
    directory, calls = cd.group(1), []
    for text in filter(None, texts[1:]):
        if first_word(text) in COMPOUND_WORDS:
            return None
        nested = CD.fullmatch(text)
        if nested:
            directory = join_directory(directory, nested.group(1))
        else:
            calls.append(with_directory(text, directory))
    return calls or None


def outermost_tool_loop(texts):
    """(header index, done index) of the first loop whose body runs a tool, in one pass (linear), or None."""
    words = [first_word(text) for text in texts]
    tool_runs = [0]
    for text in texts:  # `do git x` runs git: look past the leading `do`
        tool_runs.append(tool_runs[-1] + (first_word(re.sub(r"^do\b\s*", "", text)) in TOOLS))
    open_loops, found = [], []
    for index, word in enumerate(words):
        if word in LOOP_WORDS:
            open_loops.append(index)
        elif word == "done" and open_loops:
            header = open_loops.pop()
            has_do = header + 1 < index and words[header + 1] == "do"
            if has_do and tool_runs[index] - tool_runs[header + 1] > 0:
                found.append((header, index))
    return min(found, default=None)


def after_loop(command, spans):
    """Shape 3: a loop whose body runs git, gh, gcloud or terraform. Show the body for the first literal item."""
    texts = [command[start:end].strip() for start, end, _ in spans]
    # shortcut: the body of a nested loop is shown with its inner header, upgrade if agents send nested loops
    loop = outermost_tool_loop(texts)
    if not loop:
        return None
    header, done = loop
    body = [re.sub(r"^do\b\s*", "", text) for text in texts[header + 1:done]]
    body = [text for text in body if text]
    header_match = LOOP_HEADER.fullmatch(texts[header])
    first = literal_first_item(header_match.group(2)) if header_match else None
    if first is None:
        return "one call per item, each a separate Bash call. The loop body is: " + numbered(body)
    name = header_match.group(1)
    pattern = re.compile(r"\$(?:\{%s\}|%s(?![A-Za-z0-9_]))" % (name, name))
    return ("one call per item, each a separate Bash call. First item: "
            + numbered([pattern.sub(lambda _: first, call) for call in body]))


def literal_first_item(items):
    if NON_LITERAL_ITEMS.search(items):
        return None
    try:
        words = shlex.split(items)
    except ValueError:
        return None
    return shlex.quote(words[0]) if words else None


def after_variable_path(command, spans):
    """Shape 2: a shell variable as the directory of git -C, terraform -chdir= or npm --prefix."""
    fixed = [literal_variable_path(command[start:end]) for start, end, _ in spans]
    original = [command[start:end] for start, end, _ in spans]
    if fixed == original:
        return None
    return "".join(text + separator for text, (_, _, separator) in zip(fixed, spans))


def numbered(calls):
    calls = [literal_variable_path(call) for call in calls]
    return calls[0] if len(calls) == 1 else " ".join(f"({n}) {call}" for n, call in enumerate(calls, 1))


def corrected(command):
    """The command to run instead, or None when the command has none of the three blocked shapes."""
    spans = split_commands(command)
    calls = after_cd_chain(command, spans)
    fixed = (numbered(calls) if calls else None) or after_loop(command, spans) or after_variable_path(command, spans)
    if fixed and ("/LITERAL/PATH/OF/" in fixed or "OWNER/REPO" in fixed):
        fixed += f"  ({PLACEHOLDER_NOTE})"
    return fixed


def main():
    if in_container():
        return 0  # the container's sessions run with no permission rules, so no command shape needs to match one
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or not payload.get("agent_id"):
            return 0  # the main session is the user's own and is not checked
        prefix, _, name = str(payload.get("agent_type") or "").rpartition(":")
        if prefix not in ("", "software-factory") or name not in FACTORY_AGENTS:
            return 0
        fixed = corrected(str((payload.get("tool_input") or {}).get("command") or ""))
        if not fixed:
            return 0
    except Exception:
        return 0  # never break the session over a checker fault
    reason = f"Software Factory: shell form (contract 9.15). Run instead: {fixed}"
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
