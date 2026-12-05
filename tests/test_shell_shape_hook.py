"""hooks/shell_shape.py: a factory subagent that sends a blocked shell shape gets the corrected command."""

import json
import time
import unittest

from test_hooks import DEV, run

PREFIX = "Software Factory: shell form (contract 9.15). Run instead: "
NOTE = "  (Fill each placeholder (/LITERAL/PATH/OF/NAME, OWNER/REPO) with the real value.)"
LOOP = "one call per item, each a separate Bash call. "


def decide(command, agent=DEV, agent_id="a1"):
    """The (decision, reason) the hook gives, or (None, None) when it says nothing."""
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "agent_type": agent}
    if agent_id:
        payload["agent_id"] = agent_id
    result = run("shell_shape.py", payload)
    assert result.returncode == 0, result.stderr
    if not result.stdout.strip():
        return None, None
    output = json.loads(result.stdout)["hookSpecificOutput"]
    return output["permissionDecision"], output["permissionDecisionReason"]


CASES = {
    # shape 1: cd chain
    "cd /w/acme-web && git status": "git -C /w/acme-web status",
    "cd /w/acme-web; git log --oneline -3": "git -C /w/acme-web log --oneline -3",
    "cd /w/acme-web\ngit status": "git -C /w/acme-web status",
    'cd "/w/acme web" && git status': 'git -C "/w/acme web" status',
    "cd /w/acme-web && npm ci --ignore-scripts": "npm --prefix /w/acme-web ci --ignore-scripts",
    "cd /w/acme-web/infra && terraform plan": "terraform -chdir=/w/acme-web/infra plan",
    "cd /w/acme-web && gh pr list": "gh -R OWNER/REPO pr list" + NOTE,
    "cd /w/a && gh -R o/r pr list": "gh -R o/r pr list",
    "cd /w/a && gh api repos/o/r": "gh api repos/o/r  (gh api has no -R: write the owner and repo into the endpoint path)",
    "cd /w/acme-web && make test": "make test  (no cd: give every path as an absolute path under /w/acme-web)",
    "cd /w/a && git status && git diff": "(1) git -C /w/a status (2) git -C /w/a diff",
    "cd /w/a && git add -A && git commit -m x": "(1) git -C /w/a add -A (2) git -C /w/a commit -m x",
    "cd /w/a && cd sub && git status": "git -C /w/a/sub status",
    "cd /w/a && npm ci && npm test": "(1) npm --prefix /w/a ci (2) npm --prefix /w/a test",
    "cd $HOME/x && git status": "git -C '/LITERAL/PATH/OF/HOME/x' status" + NOTE,
    "cd $W && git status": "git -C '/LITERAL/PATH/OF/W' status" + NOTE,
    # shape 2: a shell variable as the directory
    'git -C "$W" status': 'git -C "/LITERAL/PATH/OF/W" status' + NOTE,
    "git -C $W status": "git -C '/LITERAL/PATH/OF/W' status" + NOTE,
    "git -C ${REPO} status": "git -C '/LITERAL/PATH/OF/REPO' status" + NOTE,
    'git -C "$W/sub" status': 'git -C "/LITERAL/PATH/OF/W/sub" status' + NOTE,
    "git -C ${W:-/w} status": "git -C '/LITERAL/PATH/OF/W' status" + NOTE,
    'git -C "$(pwd)" status': 'git -C "/LITERAL/PATH/OF/pwd" status' + NOTE,
    "git --no-pager -C $W log": "git --no-pager -C '/LITERAL/PATH/OF/W' log" + NOTE,
    "git -c core.x=1 -C $W status": "git -c core.x=1 -C '/LITERAL/PATH/OF/W' status" + NOTE,
    "terraform -chdir=$DIR plan": "terraform -chdir='/LITERAL/PATH/OF/DIR' plan" + NOTE,
    "npm --prefix $DIR test": "npm --prefix '/LITERAL/PATH/OF/DIR' test" + NOTE,
    "npm --prefix=$DIR test": "npm --prefix='/LITERAL/PATH/OF/DIR' test" + NOTE,
    "git -C $W status && git -C $W diff": "git -C '/LITERAL/PATH/OF/W' status && git -C '/LITERAL/PATH/OF/W' diff" + NOTE,
    # shape 3: a loop around a tool
    "for r in acme-web acme-api; do gh issue list -R acme/$r; done":
        LOOP + "First item: gh issue list -R acme/acme-web",
    "for r in acme-web acme-api; do git -C /w/$r status; done": LOOP + "First item: git -C /w/acme-web status",
    "for r in acme-web\ndo\n  git -C /w/$r status\n  git -C /w/$r diff\ndone":
        LOOP + "First item: (1) git -C /w/acme-web status (2) git -C /w/acme-web diff",
    'for r in "/w/acme web" b; do git -C $r status; done': LOOP + "First item: git -C '/w/acme web' status",
    "while read r; do git -C $r pull; done < repos.txt":
        LOOP + "The loop body is: git -C '/LITERAL/PATH/OF/r' pull" + NOTE,
    "until false; do git pull; done": LOOP + "The loop body is: git pull",
    "echo start; for r in a; do gcloud run services list; done": LOOP + "First item: gcloud run services list",
}

NOT_DENIED = (
    "cd /w/acme-web", "cd /w || exit 1", "git -C /w/acme-web status", "npm ci && npm test",
    "git status && git diff", "for f in a b; do echo $f; done", "terraform -chdir=/w/acme-web/infra plan",
    "gh -R acme/web pr list", "echo cd /w && git status", "(cd /w && make)", "bash -c 'cd /w && make'",
    "git log --format='%h do %s'", "git -C '$W' status", "for r in a b; do echo $r; done; git status",
    # quoted text, patterns and heredocs are not commands (#407)
    'git commit -m "use git -C $DIR in docs"',
    "grep -rn 'for r in a; do git status; done' docs",
    'gh issue create --body "look for the bug, do git bisect, then done"',
    'echo "cd /w && git status"',
    "git commit -F - <<'EOF'\nfor r in a; do git status; done\ncd /w && git status\nEOF",
    "cat <<-EOF\n\tgit -C $W status\n\tEOF\ngit status",
)


class ShellShapeTests(unittest.TestCase):
    def test_corrects_each_blocked_shape(self):
        for command, fix in CASES.items():
            with self.subTest(command=command):
                self.assertEqual(decide(command), ("deny", PREFIX + fix))

    def test_a_corrected_command_is_never_a_blocked_shape_itself(self):
        for command, fix in CASES.items():
            if fix.startswith(LOOP) or "(" in fix.replace(NOTE, "") or fix.endswith(NOTE) and "(1)" in fix:
                continue
            with self.subTest(command=command):
                self.assertEqual(decide(fix.replace(NOTE, "")), (None, None))

    def test_no_reason_holds_a_shell_redirect_character(self):
        for command, fix in CASES.items():
            with self.subTest(command=command):
                self.assertFalse({"<", ">"} & set(decide(command)[1].replace("< repos.txt", "")))

    def test_a_loop_variable_matches_only_its_own_name(self):
        reason = decide("for r in a; do git -C /w/$r/$repo status; done")[1]
        self.assertIn("/w/a/", reason)
        self.assertNotIn("arepo", reason)

    def test_a_for_loop_over_a_substitution_shows_the_body_without_an_item(self):
        decision, reason = decide("for i in $(seq 1 3); do gcloud run services list; done")
        self.assertEqual(decision, "deny")
        self.assertIn("The loop body is: gcloud run services list", reason)

    def test_allows_commands_outside_the_three_shapes(self):
        for command in NOT_DENIED:
            with self.subTest(command=command):
                self.assertEqual(decide(command), (None, None))

    def test_main_session_and_non_factory_agents_are_not_checked(self):
        self.assertEqual(decide("cd /w/acme-web && git status", agent_id=None), (None, None))
        self.assertEqual(decide("cd /w/acme-web && git status", agent="other-plugin:helper"), (None, None))
        self.assertEqual(decide("cd /w/acme-web && git status", agent="Explore"), (None, None))

    def test_a_plugin_prefix_other_than_ours_is_not_checked(self):
        self.assertEqual(decide("cd /w/acme-web && git status", agent="evil:software-developer"), (None, None))
        self.assertEqual(decide("cd /w/acme-web && git status", agent="software-factory:software-developer")[0],
                         "deny")

    def test_long_input_is_checked_in_linear_time(self):
        for command in ("for x in a; do git y; " * 900, "for do " * 3000, "cd /w && " * 2500 + "git status",
                        "(" * 20000):
            with self.subTest(command=command[:20]):
                started = time.monotonic()
                decide(command)
                self.assertLess(time.monotonic() - started, 1.0)

    def test_a_fault_never_breaks_the_session(self):
        for raw in ("not json", "[]", json.dumps({"agent_id": "a1", "agent_type": DEV, "tool_input": "x"})):
            with self.subTest(raw=raw):
                result = run("shell_shape.py", None, raw=raw)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))


if __name__ == "__main__":
    unittest.main()
