"""Tests for the owner commands of approval_ledger.py (RT-008b): list, revoke, log, on, off, check."""

import json
import subprocess
import sys
import unittest

import test_approval_ledger_hook as support

CLOSE = support.CLOSE


class CliCase(support.LedgerCase):
    def cli(self, *args, env=None):
        """The owner CLI with home_dir() pointed at the temp home, so it never reads the developer's real settings."""
        return subprocess.run([sys.executable, "-c", support.RUNNER, str(support.SCRIPT), str(self.home), *args],
                              capture_output=True, text=True, env=env or self.env, cwd=self.web, timeout=30)

    def approved_with_two_autos(self):
        self.enable()
        self.approve(self.bash(CLOSE))
        for number in (31, 32):
            self.assertEqual(self.behavior(self.request(self.bash(f"gh issue close {number} -R acme/web"))), "allow")
        return self.rows("approved")[0]["shape_id"]


class ListAndLogTests(CliCase):
    def test_list_shows_one_line_with_the_auto_count(self):
        shape_id = self.approved_with_two_autos()
        lines = self.cli("list").stdout.splitlines()
        self.assertIn("version", lines[0])
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith(shape_id))
        self.assertIn("gh issue close -R", lines[1])
        self.assertTrue(lines[1].endswith("auto uses 2"))

    def test_log_lists_the_auto_rows_newest_first(self):
        self.approved_with_two_autos()
        lines = self.cli("log").stdout.splitlines()
        self.assertEqual([line.split("  ")[-1] for line in lines], ["gh issue close 32 -R acme/web",
                                                                      "gh issue close 31 -R acme/web"])
        self.assertEqual(self.cli("log", "--days", "0").stdout, "")


class RevokeTests(CliCase):
    def test_revoke_then_check_prints_new(self):
        shape_id = self.approved_with_two_autos()
        before = self.cli("check", "--", "gh", "issue", "close", "7", "-R", "acme/web")
        self.assertEqual((before.returncode, before.stdout.strip()), (0, f"approved {shape_id}"))
        self.assertEqual(self.cli("revoke", shape_id).returncode, 0)
        after = self.cli("check", "--", "gh issue close 7 -R acme/web")
        self.assertEqual((after.returncode, after.stdout.strip()), (1, "new"))
        self.assertEqual(self.cli("list").stdout.count("\n"), 1)

    def test_revoke_all_and_an_unknown_id(self):
        self.approved_with_two_autos()
        self.assertEqual(self.cli("revoke", "nosuchid").returncode, 1)
        self.assertEqual(self.cli("revoke", "all").returncode, 0)
        self.assertEqual(self.cli("list").stdout.count("\n"), 1)


class SwitchTests(CliCase):
    def test_on_writes_the_settings_and_off_makes_the_hook_silent(self):
        self.cli("on", "--scope", "all", "--runner", "user", "--strip-prefix", "rtk")
        settings = json.loads((self.approvals / "settings.json").read_text())
        self.assertEqual(settings, {"enabled": True, "scope": "all", "runner": "user", "strip_prefixes": ["rtk"]})
        self.assertIn("systemMessage", self.request(self.bash(CLOSE)).stdout)
        self.cli("off")
        self.assertFalse((self.approvals / "settings.json").exists())
        self.assertEqual(self.request(self.bash(CLOSE)).stdout, "")
        self.assertEqual(self.cli("off").returncode, 0)


class CheckTests(CliCase):
    def test_check_prints_never_for_a_push_and_a_settings_edit(self):
        push = self.cli("check", "--", "git push origin main")
        self.assertEqual((push.returncode, push.stdout.startswith("never: ")), (2, True))
        edit = self.cli("check", "--tool", "Edit", "--path", ".claude/settings.json")
        self.assertEqual((edit.returncode, edit.stdout.startswith("never: ")), (2, True))

    def test_check_prints_the_version_on_stderr(self):
        self.assertIn(f"version {support.approval_ledger.VERSION}", self.cli("check", "--", "ls").stderr)


class StateSafetyTests(CliCase):  # issue 432, owner commands
    def link_approvals(self):
        real = self.base / "elsewhere"
        real.mkdir()
        (real / "settings.json").write_text("keep")
        self.approvals.parent.mkdir(parents=True, exist_ok=True)
        self.approvals.symlink_to(real)
        return real

    def test_on_and_off_refuse_a_symlinked_approvals_folder_and_touch_nothing(self):
        real = self.link_approvals()
        for command in (("on", "--scope", "all"), ("off",), ("list",)):
            with self.subTest(command):
                done = self.cli(*command)
                self.assertEqual(done.returncode, 1)
                self.assertIn("refusing", done.stderr)
        self.assertEqual((real / "settings.json").read_text(), "keep")

    def test_a_group_writable_ledger_is_refused_by_list(self):
        self.approved_with_two_autos()
        (self.approvals / "ledger.jsonl").chmod(0o664)
        done = self.cli("list")
        self.assertEqual(done.returncode, 1)
        self.assertIn("ledger.jsonl", done.stderr)

    def test_off_removes_only_the_settings_file(self):
        self.approved_with_two_autos()
        self.cli("off")
        self.assertEqual(sorted(p.name for p in self.approvals.iterdir()), ["ledger.jsonl", "pending"])
        self.assertEqual(self.cli("off").returncode, 0)


class SandboxLinesTests(CliCase):  # issue 434: the owner commands name the lines the hook needs
    LINES = '"sandbox": {"filesystem": {"denyWrite": ["~/.software-factory/approvals", "~/.software-factory/overlay"]}}'

    def test_on_prints_the_exact_lines_when_they_are_missing(self):
        self.user_settings(guarded=False)
        done = self.cli("on", "--scope", "all", "--runner", "user")
        self.assertEqual(done.returncode, 0)
        self.assertIn("stays inert", done.stdout)
        self.assertIn(self.LINES, done.stdout)
        self.assertEqual(self.request(self.bash(CLOSE)).stdout, "")

    def test_on_names_no_lines_to_add_when_they_are_present(self):
        done = self.cli("on", "--scope", "all", "--runner", "user")
        self.assertIn("deny lines for the ledger: present", done.stdout)
        self.assertNotIn("stays inert", done.stdout)
        self.assertIn("systemMessage", self.request(self.bash(CLOSE)).stdout)

    def test_check_reports_whether_the_lines_are_there(self):
        present = self.cli("check", "--", "ls")
        self.assertIn("deny lines for the ledger: present", present.stderr)
        self.user_settings(guarded=False)
        missing = self.cli("check", "--", "ls")
        self.assertIn("deny lines for the ledger: missing", missing.stderr)
        self.assertEqual(missing.stdout.strip(), "new")

    def test_on_prints_absolute_paths_for_a_state_folder_outside_the_home(self):
        outside = self.base / "custom-state"
        done = self.cli("on", env={**self.env, "SOFTWARE_FACTORY_HOME": str(outside)})
        self.assertIn(f'["{outside}/approvals", "{outside}/overlay"]', done.stdout)


if __name__ == "__main__":
    unittest.main()
