"""factory-backfill: creates the missing mistakes.md and flow.md, never overwrites, refuses non-factory folders."""

import importlib.machinery
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"
SCRIPT = PLUGIN / "scripts" / "factory-backfill"
SCAN = PLUGIN / "scripts" / "retro-scan"


def run(*folders):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, folders)], capture_output=True, text=True)


def load(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="backfill-")
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(os.path.realpath(self.tmp.name)) / "acme-web"
        self.factory = self.project / "docs" / "factory"
        self.factory.mkdir(parents=True)
        (self.factory / "status.md").write_text("# Status\n")

    def test_creates_both_files_then_keeps_them(self):
        first = run(self.project)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual([line.rsplit(": ", 1)[1] for line in first.stdout.splitlines()], ["created", "created"])
        before = {n: (self.factory / n).read_text() for n in ("mistakes.md", "flow.md")}
        second = run(self.project)
        self.assertEqual([line.rsplit(": ", 1)[1] for line in second.stdout.splitlines()], ["kept", "kept"])
        self.assertEqual(before, {n: (self.factory / n).read_text() for n in before})

    def test_never_overwrites_an_existing_file(self):
        (self.factory / "mistakes.md").write_text("# Mine\n")
        result = run(self.project)
        self.assertIn("mistakes.md: kept", result.stdout)
        self.assertEqual((self.factory / "mistakes.md").read_text(), "# Mine\n")

    def test_refuses_a_folder_without_status_md(self):
        other = Path(self.tmp.name) / "plain"
        other.mkdir()
        result = run(other)
        self.assertEqual(result.returncode, 1)
        self.assertIn("refused", result.stderr)
        self.assertEqual(list(other.iterdir()), [])

    def refused(self, folder, **env):
        result = subprocess.run([sys.executable, str(SCRIPT), str(folder)], capture_output=True, text=True,
                                env=dict(os.environ, **env))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("refused", result.stderr)

    def test_refuses_root_home_and_a_folder_above_home(self):
        home = Path(self.tmp.name) / "home" / "me"
        (home / "docs" / "factory").mkdir(parents=True)
        (home / "docs" / "factory" / "status.md").write_text("# Status\n")
        for folder in (Path("/"), home, home.parent):
            self.refused(folder, HOME=str(home))
        self.assertFalse((home / "docs" / "factory" / "mistakes.md").exists())

    def test_refuses_a_path_with_dotdot(self):
        self.refused(self.project / "docs" / "..")
        self.assertFalse((self.factory / "mistakes.md").exists())

    def test_refuses_a_symlinked_project_or_factory_folder_and_writes_nothing_outside(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "status.md").write_text("# Status\n")
        linked = self.project.parent / "linked-factory"
        (linked / "docs").mkdir(parents=True)
        (linked / "docs" / "factory").symlink_to(outside)
        self.refused(linked)
        link_project = self.project.parent / "link-project"
        link_project.symlink_to(self.project)
        self.refused(link_project)
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["status.md"])
        self.assertFalse((self.factory / "mistakes.md").exists())

    def test_created_mistakes_file_has_no_sample_entry_and_takes_a_scan_line(self):
        run(self.project)
        scan = load(SCAN, "retro_scan_for_backfill")
        self.assertEqual(scan.mistake_lines(str(self.project)), [])
        with open(self.factory / "mistakes.md", "a") as f:
            f.write("- 2026-12-05 | developer | defect | splash-size | Logo shrank | Rule: pin | promoted: -\n")
        self.assertEqual(scan.mistake_lines(str(self.project)), [("2026-12-05", "defect", "splash-size")])

    def test_flow_template_states_the_marker_format(self):
        run(self.project)
        text = (self.factory / "flow.md").read_text()
        self.assertTrue(text.startswith("# Flow\n"))
        self.assertIn("| started |", text)
        self.assertIn("| prod |", text)


class InitTextTests(unittest.TestCase):
    def test_skill_and_team_lead_name_the_files(self):
        skill = (PLUGIN / "skills" / "factory-init" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("`docs/factory/flow.md`", skill)
        self.assertIn("confirm all five files exist", skill)
        lead = (PLUGIN / "agents" / "team-lead.md").read_text(encoding="utf-8")
        self.assertIn("If `docs/factory/mistakes.md` or `flow.md` is missing, create it from the template in the first "
                      "task-branch commit.", lead)
        phases = (PLUGIN / "reference" / "team-lead-phases.md").read_text(encoding="utf-8")
        self.assertIn("# Flow template", phases)


if __name__ == "__main__":
    unittest.main()
