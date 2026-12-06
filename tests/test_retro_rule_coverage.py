"""RF-02 (F-11, S-4): the retro agent's documented scheduled steps and the headless allow list agree both ways."""

import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1] / "plugin"
STATE = Path("/h/.software-factory")
RUN = STATE / "retros" / "2026-11-14" / "alpha"
USER_ONLY = {"approve", "drop", "retire", "keep"}
LAUNCHER_CHECKS = {"verdicts": "-verdicts.json", "trend": "-trend.json", "lessons": "-lessons.json", "kpis": "kpis.json"}


def load_daily():
    spec = importlib.util.spec_from_loader("retro-daily", SourceFileLoader("retro-daily", str(ROOT / "scripts" / "retro-daily")))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RuleCoverageTests(unittest.TestCase):
    def setUp(self):
        text = (ROOT / "agents" / "retro.md").read_text(encoding="utf-8").split("\n---\n", 1)[1]  # past the front matter
        self.lines = text.splitlines()
        # the Never section names the user's answers as commands the agent must not run: they document no step
        self.mentions = [(line, sub) for line in self.lines for sub in re.findall(r"retro-check ([a-z]+)", line)
                         if sub not in USER_ONLY]
        self.documented = {sub for _, sub in self.mentions}
        rules = load_daily().allowed_tools(Path("/opt/plugin"), STATE, RUN, "/w/alpha")
        self.rule_subs = {m.group(1) for r in rules if (m := re.match(r"Bash\(python3 /opt/plugin/scripts/retro-check ([a-z]+)", r))}
        self.daily = load_daily()

    def test_the_agent_file_documents_at_least_the_three_subcommands_the_agent_runs(self):
        self.assertTrue({"apply", "scrub", "publish"} <= self.documented, self.documented)

    def test_every_subcommand_the_agent_is_told_to_run_has_a_rule_and_every_rule_has_a_documented_step(self):
        runs_itself = self.documented - set(LAUNCHER_CHECKS)
        self.assertEqual(runs_itself - {"now"}, self.rule_subs)  # `now` is the user's on-demand start, not a rule

    def test_the_read_only_checks_are_documented_only_beside_the_file_a_scheduled_run_reads(self):
        for line, sub in self.mentions:
            if sub in LAUNCHER_CHECKS:
                self.assertIn(LAUNCHER_CHECKS[sub], line, f"retro-check {sub}")
                self.assertIn("scheduled run", line, f"retro-check {sub}")
        self.assertFalse(set(LAUNCHER_CHECKS) & self.rule_subs)

    def test_the_allowed_subcommand_line_gives_a_scheduled_run_only_the_rule_commands(self):  # RF02-S2
        (line,) = [l for l in self.lines if "run only these" in l]
        scheduled, run_now = line.split("In a run now", 1)
        names = lambda part: set(re.findall(r"`([a-z]+)`", part.split("Never run")[0]))
        self.assertEqual(names(scheduled) - {"retro-check"}, self.rule_subs)
        self.assertEqual(names(run_now), set(LAUNCHER_CHECKS))

    def test_the_launcher_files_named_in_the_agent_file_are_the_ones_the_launcher_writes(self):
        written = {path.name for path in self.daily.check_files(Path("<RUN>"), "<slug>").values()}
        self.assertEqual(written, {"<slug>-verdicts.json", "<slug>-trend.json", "<slug>-lessons.json", "kpis.json"})
        text = "\n".join(self.lines)
        for name in written:
            self.assertIn(f"<RUN>/{name}", text)

    def test_git_and_gh_are_denied_and_no_bash_rule_holds_the_project_path(self):
        denied = self.daily.disallowed_tools(Path("/h"), "/w/alpha")
        self.assertTrue({"Bash(git *)", "Bash(gh *)"} <= set(denied))
        rules = self.daily.allowed_tools(Path("/opt/plugin"), STATE, RUN, "/w/alpha")
        self.assertFalse([r for r in rules if r.startswith("Bash(") and "/w/alpha" in r])


if __name__ == "__main__":
    unittest.main()
