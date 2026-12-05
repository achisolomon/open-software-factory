"""hooks/shell_shape.py: a factory subagent that sends a blocked shell shape gets the corrected command."""

import json
import unittest

from test_hooks import DEV, run

PREFIX = "Software Factory: shell form (contract 9.15). Run instead: "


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


class ShellShapeTests(unittest.TestCase):
    def test_corrects_each_blocked_shape(self):
        cases = {
            "cd /w/acme-web && git status": "git -C /w/acme-web status",
            "cd /w/acme-web; git log --oneline -3": "git -C /w/acme-web log --oneline -3",
            'cd "/w/acme web" && git status': 'git -C "/w/acme web" status',
            "cd /w/acme-web && npm ci --ignore-scripts": "npm --prefix /w/acme-web ci --ignore-scripts",
            "cd /w/acme-web/infra && terraform plan": "terraform -chdir=/w/acme-web/infra plan",
            "cd /w/acme-web && gh pr list": "gh -R <owner/repo> pr list",
            "cd /w/acme-web && make test":
                "make test  (no cd: give every path as an absolute path under /w/acme-web)",
            'git -C "$W" status': "git -C <literal path of $W> status",
            "git -C $W status": "git -C <literal path of $W> status",
            "git -C ${REPO} status": "git -C <literal path of $REPO> status",
            "terraform -chdir=$DIR plan": "terraform -chdir=<literal path of $DIR> plan",
            "npm --prefix $DIR test": "npm --prefix <literal path of $DIR> test",
            "for r in acme-web acme-api; do gh issue list -R acme/$r; done":
                "one call per item, each a separate Bash call. First item: gh issue list -R acme/acme-web",
            "for r in acme-web acme-api; do git -C /w/$r status; done":
                "one call per item, each a separate Bash call. First item: git -C /w/acme-web status",
            "while read r; do git -C $r pull; done < repos.txt":
                "one call per item, each a separate Bash call. The loop body is: git -C $r pull",
        }
        for command, fix in cases.items():
            with self.subTest(command=command):
                self.assertEqual(decide(command), ("deny", PREFIX + fix))

    def test_a_for_loop_over_a_substitution_shows_the_body_without_an_item(self):
        decision, reason = decide("for i in $(seq 1 3); do gcloud run services list; done")
        self.assertEqual(decision, "deny")
        self.assertIn("The loop body is: gcloud run services list", reason)

    def test_allows_commands_outside_the_three_shapes(self):
        for command in ("cd /w/acme-web", "git -C /w/acme-web status", "npm ci && npm test",
                        "git status && git diff", "for f in a b; do echo $f; done",
                        "terraform -chdir=/w/acme-web/infra plan", "gh -R acme/web pr list",
                        "echo cd /w && git status"):
            with self.subTest(command=command):
                self.assertEqual(decide(command), (None, None))

    def test_main_session_and_non_factory_agents_are_not_checked(self):
        self.assertEqual(decide("cd /w/acme-web && git status", agent_id=None), (None, None))
        self.assertEqual(decide("cd /w/acme-web && git status", agent="other-plugin:helper"), (None, None))
        self.assertEqual(decide("cd /w/acme-web && git status", agent="Explore"), (None, None))

    def test_a_fault_never_breaks_the_session(self):
        for raw in ("not json", "[]", json.dumps({"agent_id": "a1", "agent_type": DEV, "tool_input": "x"})):
            with self.subTest(raw=raw):
                result = run("shell_shape.py", None, raw=raw)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))


if __name__ == "__main__":
    unittest.main()
