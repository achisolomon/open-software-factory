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
