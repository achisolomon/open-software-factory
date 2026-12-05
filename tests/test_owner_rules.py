"""Tests for scripts/owner-rules (real temp git repos)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "plugin" / "scripts" / "owner-rules"
PLUGIN_JSON = SCRIPT.parents[1] / ".claude-plugin" / "plugin.json"
LEDGER = "docs/testing/owner-rules.md"
HEADER = "| ID | Rule | Files | Test | Added | Status |\n|---|---|---|---|---|---|\n"


def row(rid="OR-01", rule="Both builds", files="`scripts/build-*.sh`, `ci.yml`",
        test="`tests/test_entry.py::test_both`", added="2026-11-28", status="active"):
    return f"| {rid} | {rule} | {files} | {test} | {added} | {status} |\n"


def run_script(cwd, *args, script=SCRIPT):
    result = subprocess.run([sys.executable, str(script), *args], cwd=cwd, capture_output=True, text=True)
    return result.returncode, result.stdout, result.stderr


class RepoTestCase(unittest.TestCase):
    def setUp(self):
        parent = os.environ.get("FACTORY_TMP")
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.tmp = tempfile.mkdtemp(dir=parent)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.test")
        self.git("config", "user.name", "T")
        self.write("tests/test_entry.py", "def test_both():\n    pass\n")
        self.write("scripts/build-ios.sh", "echo ios\n")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.tmp, check=True, capture_output=True)

    def write(self, rel, text):
        path = Path(self.tmp, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message="c"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def ledger(self, *rows):
        self.write(LEDGER, HEADER + "".join(rows))

    def run_cli(self, *args):
        code, out, err = run_script(self.tmp, *args)
        self.assertNotIn("Traceback", err)
        return code, (json.loads(out) if out.strip() else None)

    def base_with(self, *rows):
        """Commit a ledger on main, then branch so changes are against `main`."""
        self.ledger(*rows)
        self.commit("base")
        self.git("checkout", "-q", "-b", "work")


class CheckTests(RepoTestCase):
    def test_valid_ledger_exits_0_with_row_count(self):
        self.ledger(row(), row(rid="OR-02", test="`tests/test_entry.py`"))
        self.assertEqual(self.run_cli("check"), (0, {"rows": 2, "problems": [], "weakened": []}))

    def test_missing_ledger_exits_0_with_zero_rows(self):
        self.assertEqual(self.run_cli("check"), (0, {"rows": 0, "problems": [], "weakened": []}))

    def test_missing_test_file_exits_1(self):
        self.ledger(row(test="`tests/nope.py::test_x`"))
        code, out = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("does not exist", out["problems"][0])

    def test_test_name_not_in_file_exits_1(self):
        self.ledger(row(test="`tests/test_entry.py::test_missing`"))
        code, out = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("test_missing", out["problems"][0])

    def test_name_must_match_as_a_word(self):
        self.ledger(row(test="`tests/test_entry.py::test_bot`"))
        self.assertEqual(self.run_cli("check")[0], 1)

    def check_name_in(self, body, name="test_a"):
        self.write("tests/t.py", body)
        self.ledger(row(test=f"`tests/t.py::{name}`"))
        return self.run_cli("check")

    def assert_name_missing(self, body, name="test_a"):
        code, out = self.check_name_in(body, name)
        self.assertEqual(code, 1)
        self.assertTrue(any(name in p for p in out["problems"]), out)

    def test_name_only_in_a_comment_exits_1(self):
        self.assert_name_missing("# test_a\n")

    def test_name_only_in_a_string_exits_1(self):
        self.assert_name_missing('s = "test_a"\n')

    def test_name_only_as_a_call_exits_1(self):
        self.assert_name_missing("print(test_a)\ntest_a()\n")

    def test_python_file_with_syntax_error_exits_1(self):
        code, out = self.check_name_in("def test_a(:\n")
        self.assertEqual(code, 1)
        self.assertTrue(any("does not parse" in p for p in out["problems"]), out)

    def test_name_defined_passes(self):
        self.assertEqual(self.check_name_in("def test_a():\n    pass\n")[0], 0)

    def test_class_path_needs_the_test_inside_the_class(self):
        self.assert_name_missing("def test_a(): pass\nclass Foo:\n    def test_b(self): pass\n", "Foo::test_a")

    def test_reversed_path_exits_1(self):
        self.assert_name_missing("def test_a(): pass\nclass Foo: pass\n", "test_a::Foo")

    def test_class_nested_in_a_class_is_not_top_level(self):
        self.assert_name_missing("class Bar:\n    class Foo:\n        def test_x(self): pass\n", "Foo::test_x")

    def test_bare_name_nested_in_a_function_exits_1(self):
        self.assert_name_missing("def outer():\n    def test_a(): pass\n")

    def test_class_path_with_the_test_inside_passes(self):
        self.assertEqual(self.check_name_in("class Foo:\n    def test_a(self): pass\n", "Foo::test_a")[0], 0)

    def test_bare_name_of_a_method_in_a_top_level_class_passes(self):
        self.assertEqual(self.check_name_in("class Foo:\n    def test_a(self): pass\n")[0], 0)

    def test_empty_fields_exit_1(self):
        for kwargs in ({"rid": ""}, {"rule": ""}, {"files": ""}, {"test": ""}):
            with self.subTest(kwargs):
                self.ledger(row(**kwargs))
                self.assertEqual(self.run_cli("check")[0], 1)

    def test_repeated_id_exits_1(self):
        self.ledger(row(), row())
        code, out = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertTrue(any("repeats" in p for p in out["problems"]))

    def test_bad_status_and_wrong_column_count_exit_1(self):
        for text in (row(status="retired"), "| OR-01 | only | three |\n"):
            with self.subTest(text):
                self.ledger(text)
                self.assertEqual(self.run_cli("check")[0], 1)

    def test_retired_row_may_name_a_deleted_test(self):
        self.ledger(row(test="`tests/gone.py`", status="retired (owner yes 2026-11-29)"))
        self.assertEqual(self.run_cli("check")[0], 0)


class WeakenedTests(RepoTestCase):
    def test_unchanged_ledger_is_not_weakened(self):
        self.base_with(row())
        self.assertEqual(self.run_cli("check", "--base", "main"), (0, {"rows": 1, "problems": [], "weakened": []}))

    def test_deleted_row_exits_3(self):
        self.base_with(row(), row(rid="OR-02"))
        self.ledger(row())
        code, out = self.run_cli("check", "--base", "main")
        self.assertEqual(code, 3)
        self.assertIn("OR-02: row deleted", out["weakened"][0])

    def test_dropped_test_ref_exits_3(self):
        self.write("tests/test_other.py", "def test_o():\n    pass\n")
        self.base_with(row(test="`tests/test_entry.py::test_both`, `tests/test_other.py`"))
        self.ledger(row())
        code, out = self.run_cli("check", "--base", "main")
        self.assertEqual(code, 3)
        self.assertIn("test refs dropped", out["weakened"][0])

    def test_narrowed_files_exits_3(self):
        self.base_with(row())
        self.ledger(row(files="`scripts/build-*.sh`"))
        code, out = self.run_cli("check", "--base", "main")
        self.assertEqual(code, 3)
        self.assertIn("Files narrowed", out["weakened"][0])

    def test_status_leaving_active_without_owner_yes_exits_3(self):
        self.base_with(row())
        self.ledger(row(status="retired"))
        code, out = self.run_cli("check", "--base", "main")
        self.assertEqual(code, 3)
        self.assertIn("status left active", out["weakened"][0])
        self.assertEqual(self.run_cli("check")[0], 1)

    def test_widened_files_and_added_test_are_fine(self):
        self.base_with(row())
        self.ledger(row(files="`scripts/build-*.sh`, `ci.yml`, `extra/*`",
                        test="`tests/test_entry.py::test_both`, `tests/test_entry.py`"))
        self.assertEqual(self.run_cli("check", "--base", "main")[0], 0)

    def test_owner_yes_mark_allows_retirement_and_narrowing(self):
        self.base_with(row())
        self.ledger(row(files="`scripts/build-*.sh`", status="changed (owner yes 2026-11-29)"))
        self.assertEqual(self.run_cli("check", "--base", "main")[0], 0)
        self.ledger(row(status="retired (owner yes 2026-11-29)"))
        self.assertEqual(self.run_cli("check", "--base", "main")[0], 0)

    def test_owner_yes_mark_never_allows_a_deleted_row(self):
        self.base_with(row(), row(rid="OR-02", status="retired (owner yes 2026-11-01)"))
        self.ledger(row())
        self.assertEqual(self.run_cli("check", "--base", "main")[0], 3)

    def test_old_owner_yes_mark_does_not_excuse_a_later_narrowing(self):
        old = "changed (owner yes 2026-11-01)"
        self.base_with(row(status=old))
        self.ledger(row(files="`scripts/build-*.sh`", status=old))
        self.assertEqual(self.run_cli("check", "--base", "main")[0], 3)

    def test_base_without_a_ledger_is_not_weakened(self):
        self.write("README.md", "x\n")
        self.commit("base")
        self.git("checkout", "-q", "-b", "work")
        self.ledger(row())
        self.assertEqual(self.run_cli("check", "--base", "main")[0], 0)


class AffectedTests(RepoTestCase):
    def affected(self, *args):
        code, out = self.run_cli("affected", "main", *args)
        self.assertEqual(code, 0)
        return out

    def test_committed_change_under_a_glob_lists_the_rule(self):
        self.base_with(row())
        self.write("scripts/build-android.sh", "x\n")
        self.commit("c")
        self.assertEqual(self.affected(), {"rules": [{"id": "OR-01", "tests": ["tests/test_entry.py::test_both"]}],
                                           "tests": ["tests/test_entry.py::test_both"]})

    def test_staged_unstaged_and_untracked_changes_count(self):
        for kind in ("staged", "unstaged", "untracked"):
            with self.subTest(kind):
                self.setUp()
                self.base_with(row())
                if kind == "unstaged":
                    self.write("scripts/build-ios.sh", "changed\n")
                else:
                    self.write("scripts/build-new.sh", "x\n")
                if kind == "staged":
                    self.git("add", "-A")
                self.assertEqual([r["id"] for r in self.affected()["rules"]], ["OR-01"])

    def test_renamed_file_counts_by_old_and_new_path(self):
        self.base_with(row(files="`scripts/build-*.sh`"))
        Path(self.tmp, "tools").mkdir()
        self.git("mv", "scripts/build-ios.sh", "tools/ios.sh")
        self.assertEqual([r["id"] for r in self.affected()["rules"]], ["OR-01"])
        self.git("checkout", "-q", "-f", "main")
        self.git("checkout", "-q", "-B", "work")
        self.git("mv", "tests/test_entry.py", "scripts/build-moved.sh")
        self.assertEqual([r["id"] for r in self.affected()["rules"]], ["OR-01"])

    def test_unrelated_change_lists_nothing(self):
        self.base_with(row())
        self.write("docs/readme.md", "x\n")
        self.commit("c")
        self.assertEqual(self.affected(), {"rules": [], "tests": []})

    def test_changed_row_lists_the_rule_without_a_file_change(self):
        self.base_with(row())
        self.ledger(row(rule="Both builds, reworded"))
        self.assertEqual([r["id"] for r in self.affected()["rules"]], ["OR-01"])

    def test_retired_rows_are_excluded(self):
        self.base_with(row(status="retired (owner yes 2026-11-29)"))
        self.write("scripts/build-android.sh", "x\n")
        self.assertEqual(self.affected()["rules"], [])

    def test_missing_ledger_lists_nothing(self):
        self.write("README.md", "x\n")
        self.commit("base")
        self.assertEqual(self.affected(), {"rules": [], "tests": []})

    def test_diff_is_against_the_merge_base(self):
        self.base_with(row())
        self.git("checkout", "-q", "main")
        self.write("scripts/build-main-only.sh", "x\n")
        self.commit("main moves on")
        self.git("checkout", "-q", "work")
        self.assertEqual(self.affected()["rules"], [])


class MergeBaseTests(RepoTestCase):
    def test_check_ignores_rows_added_to_base_after_the_branch_point(self):
        self.base_with(row())
        self.git("checkout", "-q", "main")
        self.ledger(row(), row(rid="OR-02"))
        self.commit("main gains a row")
        self.git("checkout", "-q", "work")
        self.assertEqual(self.run_cli("check", "--base", "main"), (0, {"rows": 1, "problems": [], "weakened": []}))

    def test_affected_ignores_rows_changed_on_base_after_the_branch_point(self):
        self.base_with(row())
        self.git("checkout", "-q", "main")
        self.ledger(row(rule="Reworded on main"))
        self.commit("main rewords a row")
        self.git("checkout", "-q", "work")
        self.assertEqual(self.run_cli("affected", "main"), (0, {"rules": [], "tests": []}))


class GlobNormalisationTests(RepoTestCase):
    def affected_ids(self, files, new_path):
        self.base_with(row(files=files))
        self.write(new_path, "x\n")
        code, out = self.run_cli("affected", "main")
        self.assertEqual(code, 0)
        return [r["id"] for r in out["rules"]]

    def test_leading_dot_slash_is_stripped(self):
        self.assertEqual(self.affected_ids("`./lib/*`", "lib/a.py"), ["OR-01"])

    def test_trailing_slash_means_everything_under_the_directory(self):
        self.assertEqual(self.affected_ids("`src/`", "src/deep/b.py"), ["OR-01"])

    def test_normalised_glob_is_not_seen_as_narrowing(self):
        self.base_with(row(files="`lib/*`"))
        self.ledger(row(files="`./lib/*`"))
        self.assertEqual(self.run_cli("check", "--base", "main")[0], 0)


class TestRefBoundaryTests(RepoTestCase):
    def test_refs_outside_the_repo_are_problems(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        (outside / "t.py").write_text("def test_x():\n    pass\n")
        os.symlink(outside, Path(self.tmp, "linked"))
        self.write("sub/t.py", "def test_x():\n    pass\n")
        for ref in (f"{outside}/t.py::test_x", "../t.py", "sub/../../t.py", "linked/t.py::test_x"):
            with self.subTest(ref):
                self.ledger(row(test=f"`{ref}`"))
                code, out = self.run_cli("check")
                self.assertEqual(code, 1)
                self.assertIn("outside the repository", out["problems"][0])

    def test_dotdot_that_stays_inside_the_repo_is_fine(self):
        self.write("sub/x.py", "")
        self.ledger(row(test="`sub/../tests/test_entry.py::test_both`"))
        self.assertEqual(self.run_cli("check")[0], 0)


class RowParsingTests(RepoTestCase):
    def test_row_without_leading_pipe_is_a_problem(self):
        self.ledger(row(), "OR-02 | Rule | `ci.yml` | `tests/test_entry.py` | 2026-11-28 | active |\n")
        code, out = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("no leading pipe", out["problems"][0])

    def test_prose_with_few_pipes_is_ignored(self):
        self.write(LEDGER, HEADER + row() + "Notes: a | b\n")
        self.assertEqual(self.run_cli("check")[0], 0)

    def test_utf8_bom_ledger_is_read_by_check_and_affected(self):
        path = Path(self.tmp, LEDGER)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xef\xbb\xbf" + (HEADER + row()).encode())
        self.commit("bom ledger")
        self.git("checkout", "-q", "-b", "work")
        self.write("scripts/build-new.sh", "x\n")
        self.assertEqual(self.run_cli("check", "--base", "main"), (0, {"rows": 1, "problems": [], "weakened": []}))
        code, out = self.run_cli("affected", "main")
        self.assertEqual((code, [r["id"] for r in out["rules"]]), (0, ["OR-01"]))

    def test_ids_repeat_case_insensitively(self):
        self.ledger(row(rid="OR-01"), row(rid="or-01"))
        code, out = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertTrue(any("repeats" in p for p in out["problems"]))


class FailClosedTests(RepoTestCase):
    def test_unreadable_base_ledger_blob_exits_2_not_no_ledger(self):
        self.base_with(row())
        blob = subprocess.run(["git", "rev-parse", f"main:{LEDGER}"], cwd=self.tmp, capture_output=True,
                              text=True, check=True).stdout.strip()
        os.remove(Path(self.tmp, ".git", "objects", blob[:2], blob[2:]))
        for args in (("check", "--base", "main"), ("affected", "main")):
            with self.subTest(args):
                code, out = self.run_cli(*args)
                self.assertEqual(code, 2)
                self.assertEqual(list(out), ["error"])


class FailureTests(RepoTestCase):
    def assert_error(self, code, out):
        self.assertEqual(code, 2)
        self.assertEqual(list(out), ["error"])

    def test_bad_ref_exits_2(self):
        self.ledger(row())
        self.commit("base")
        self.assert_error(*self.run_cli("check", "--base", "no-such-ref"))
        self.assert_error(*self.run_cli("affected", "no-such-ref"))

    def test_non_repo_folder_exits_2(self):
        # The system temp dir, not FACTORY_TMP: that one sits inside the project's own repo.
        with tempfile.TemporaryDirectory() as plain:
            code, out, err = run_script(plain, "check")
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)
        self.assertIn("error", json.loads(out))

    def test_unreadable_ledger_exits_2(self):
        os.makedirs(Path(self.tmp, LEDGER))
        self.assert_error(*self.run_cli("check"))

    def test_unknown_command_exits_2_with_json(self):
        self.assert_error(*self.run_cli("bogus"))

    def test_ledger_outside_the_repo_exits_2(self):
        self.assert_error(*self.run_cli("check", "--ledger", "/etc/hosts"))


class VersionTests(unittest.TestCase):
    def test_version_is_read_from_plugin_json(self):
        expected = json.loads(PLUGIN_JSON.read_text())["version"]
        code, out, _ = run_script(os.getcwd(), "--version")
        self.assertEqual((code, out.strip()), (0, expected))

    def test_vendored_copy_prints_the_baked_in_version(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("FACTORY_TMP")) as tmp:
            vendored = Path(tmp, "scripts", "factory", "owner-rules")
            vendored.parent.mkdir(parents=True)
            vendored.write_text(SCRIPT.read_text().replace('BAKED_VERSION = "unknown"', 'BAKED_VERSION = "9.9.9"'))
            code, out, _ = run_script(tmp, "--version", script=vendored)
        self.assertEqual((code, out.strip()), (0, "9.9.9"))


if __name__ == "__main__":
    unittest.main()
