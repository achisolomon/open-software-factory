"""Tests for scripts/private-check: private word list, em dash and scrub patterns over a branch."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "private-check"
EM_DASH = chr(0x2014)
USERS_DIR = "/Us" + "ers/"  # built in two parts so this file holds no home path itself
TESTER = "noreply@" + "tests.example"  # a tool address, so the author scan finds nothing in test repos
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": TESTER,
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": TESTER, "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_SYSTEM": os.devnull}


class PrivateCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="private-check-")
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(os.path.realpath(self.tmp.name)) / "repo"
        self.repo.mkdir()
        self.words = Path(self.tmp.name) / "words.txt"
        self.words.write_text("# made-up list\nacme\n\nzorbix\n")
        self.git("init", "-q", "--template=", "-b", "main")
        self.git("remote", "add", "origin", "https://github.com/acme/widgets.git")
        self.write("base.txt", "hello\n")
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "-q", "-b", "feature/clean")

    def git(self, *args, env=None):
        done = subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True,
                              env={**GIT_ENV, **(env or {})})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message, *paths, env=None):
        self.git("add", *(paths or ["-A"]))
        self.git("commit", "-q", "-m", message, env=env)

    def run_check(self, *args, words=None, cwd=None):
        cmd = [str(SCRIPT), "--words", str(words or self.words), *args]
        return subprocess.run(cmd, cwd=cwd or self.repo, capture_output=True, text=True, env=GIT_ENV)

    def check_branch(self):
        return self.run_check("--base", self.base)

    def assert_hit(self, done, expected):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(expected, done.stdout)

    def assert_clean(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_clean_branch_exits_zero(self):
        self.write("a.txt", "nothing here\n")
        self.commit("add a")
        self.assert_clean(self.check_branch())

    def test_added_line_hits_without_printing_the_word(self):
        self.write("a.txt", "one\nuses Acme tooling\n")
        self.commit("add a")
        done = self.check_branch()
        self.assert_hit(done, "a.txt:2: private word (list line 2)")
        self.assertNotIn("acme", done.stdout.lower())

    def test_removed_line_does_not_hit(self):
        self.write("base.txt", "hello acme\n")
        self.commit("seed")
        self.base = self.git("rev-parse", "HEAD").strip()
        self.write("base.txt", "hello\n")
        self.commit("remove")
        self.assert_clean(self.check_branch())

    def test_word_bounded(self):
        self.write("a.txt", "an acmesque style\n")
        self.commit("add a")
        self.assert_clean(self.check_branch())

    def test_hit_in_file_name_hides_the_path(self):
        self.write("zorbix-notes.txt", "plain\n")
        self.commit("add notes")
        done = self.check_branch()
        self.assert_hit(done, "file name (path hidden): private word (list line 4)")
        self.assertNotIn("zorbix", done.stdout.lower())

    def test_hit_in_renamed_file_name_hides_the_path(self):
        self.git("mv", "base.txt", "acme.txt")
        self.commit("rename")
        done = self.check_branch()
        self.assert_hit(done, "file name (path hidden): private word (list line 2)")
        self.assertNotIn("acme", done.stdout.lower())

    def test_content_hit_in_a_word_named_file_hides_the_path(self):
        self.write("acme-notes.txt", "zorbix\n")
        self.commit("add notes")
        done = self.check_branch()
        self.assert_hit(done, "file name (path hidden):1: private word (list line 4)")
        self.assertNotIn("acme", done.stdout.lower())

    def test_hit_in_commit_message(self):
        self.write("a.txt", "plain\n")
        self.commit("for the zorbix team")
        self.assert_hit(self.check_branch(), "private word (list line 4)")

    def test_hit_in_branch_name(self):
        self.git("checkout", "-q", "-b", "feature/acme-fix")
        self.assert_hit(self.check_branch(), "branch name: private word (list line 2)")

    def test_staged_uncommitted_hit(self):
        self.write("a.txt", "acme\n")
        self.git("add", "a.txt")
        self.assert_hit(self.check_branch(), "a.txt:1: private word")

    def test_unstaged_hit(self):
        self.write("base.txt", "hello\nacme\n")
        self.assert_hit(self.check_branch(), "base.txt:2: private word")

    def test_untracked_file_content_hit(self):
        self.write("new/notes.txt", "fine\nzorbix\n")
        self.assert_hit(self.check_branch(), "new/notes.txt:2: private word (list line 4)")

    def test_untracked_file_name_hit_hides_the_path(self):
        self.write("acme.txt", "fine\n")
        done = self.check_branch()
        self.assert_hit(done, "file name (path hidden): private word (list line 2)")
        self.assertNotIn("acme", done.stdout.lower())

    def test_exclude_glob_skips_untracked_notes_only(self):
        self.write("docs/notes.md", "acme\n")
        self.write("src/a.txt", "zorbix\n")
        done = self.run_check("--base", self.base, "--exclude", "docs/*")
        self.assert_hit(done, "src/a.txt:1: private word (list line 4)")
        self.assertNotIn("docs/", done.stdout)

    def test_exclude_glob_does_not_hide_a_committed_leak(self):
        self.write("docs/x.md", "zorbix\n")
        self.commit("add notes")
        self.assert_hit(self.run_check("--base", self.base, "--exclude", "docs/*"), "docs/x.md:1: private word")

    def test_exclude_glob_does_not_hide_a_staged_leak(self):
        self.write("docs/x.md", "zorbix\n")
        self.git("add", "docs/x.md")
        self.assert_hit(self.run_check("--base", self.base, "--exclude", "docs/*"), "docs/x.md:1: private word")

    def test_staged_blob_is_scanned_when_the_working_copy_differs(self):
        self.write("a.txt", "zorbix\n")
        self.git("add", "a.txt")
        self.write("a.txt", "clean\n")
        self.assert_hit(self.check_branch(), "a.txt:1: private word (list line 4)")

    def test_larger_letter_words_do_not_hit_but_joined_names_do(self):
        self.write("a.txt", "acme_prod\nprod-acme-state\nacme2\nAcmeApp\nacmesque\nAcmesque\n"
                            "myAcme\ngetAcmeClient\nMyAcmeApp\nisAcme\nmyAcmesque\n")
        self.commit("add a")
        done = self.check_branch()
        for number in (1, 2, 3, 4, 7, 8, 9, 10):
            self.assertIn(f"a.txt:{number}: private word (list line 2)", done.stdout)
        for number in (5, 6, 11):
            self.assertNotIn(f"a.txt:{number}:", done.stdout)

    def test_external_diff_driver_cannot_hide_an_added_line(self):
        self.git("config", "diff.external", "true")
        self.write("a.txt", "zorbix\n")
        self.commit("add a")
        self.assert_hit(self.check_branch(), "a.txt:1: private word (list line 4)")

    def test_textconv_driver_cannot_hide_an_added_line(self):
        self.git("config", "diff.hide.textconv", "true")
        self.write(".gitattributes", "*.dat diff=hide\n")
        self.write("a.dat", "zorbix\n")
        self.commit("add dat")
        self.assert_hit(self.check_branch(), "a.dat:1: private word (list line 4)")

    def test_author_email_on_an_unlisted_domain_hits(self):
        self.write("a.txt", "plain\n")
        self.commit("add a", env={"GIT_AUTHOR_EMAIL": "dev@" + "corp.test"})
        self.assert_hit(self.check_branch(), "author: email")

    def test_binary_file_gets_the_word_check_only(self):
        (self.repo / "blob.bin").write_bytes(b"\x00\x01\n~/x \n\x00")
        self.commit("add blob")
        self.assert_clean(self.check_branch())

    def test_minus_diff_attribute_does_not_hide_a_secret(self):
        self.write(".gitattributes", "*.md -diff\n")
        self.write("notes.md", "key " + "ghp_" + "a" * 24 + "\n")
        self.commit("add notes")
        self.assert_hit(self.check_branch(), "notes.md:1: token")

    def test_binary_blob_still_gets_secret_shapes(self):
        (self.repo / "blob.bin").write_bytes(b"\x00 ghp_" + b"a" * 24 + b"\x00")
        self.commit("add blob")
        self.assert_hit(self.check_branch(), "blob.bin:1: token")

    def test_text_file_with_one_nul_byte_still_gets_the_home_path_rule(self):
        (self.repo / "a.txt").write_bytes(b"\x00\n" + (USERS_DIR + "someone/x\n").encode())
        self.commit("add a")
        self.assert_hit(self.check_branch(), "a.txt:2: home path")

    def test_untracked_binary_file_gets_the_word_check_only(self):
        (self.repo / "blob.bin").write_bytes(b"\x00\x01\n~/x \n\x00")
        self.assert_clean(self.check_branch())

    def test_file_name_with_a_double_quote_is_scanned(self):
        self.write('q"uote.txt', "zorbix\n")
        self.commit("add quote")
        self.assert_hit(self.check_branch(), 'q"uote.txt:1: private word (list line 4)')

    def test_committed_binary_content_is_scanned(self):
        (self.repo / "blob.bin").write_bytes(b"\x00\x01 zorbix \x00")
        self.commit("add blob")
        self.assert_hit(self.check_branch(), "blob.bin:1: private word (list line 4)")

    def test_author_name_is_scanned(self):
        self.write("a.txt", "plain\n")
        self.commit("add a", env={"GIT_AUTHOR_NAME": "Acme Dev"})
        self.assert_hit(self.check_branch(), "author: private word (list line 2)")

    def test_allow_identity_skips_only_that_exact_identity(self):
        self.write("a.txt", "plain\n")
        self.commit("add a", env={"GIT_AUTHOR_NAME": "Acme Dev"})
        owner = "Acme Dev <" + TESTER + ">"
        self.assert_clean(self.run_check("--base", self.base, "--allow-identity", owner))
        self.assert_hit(self.run_check("--base", self.base, "--allow-identity", "Other <" + TESTER + ">"),
                        "author: private word (list line 2)")

    def test_committer_email_domain_is_scanned(self):
        self.write("a.txt", "plain\n")
        self.commit("add a", env={"GIT_COMMITTER_EMAIL": "dev@" + "zorbix.test"})
        self.assert_hit(self.check_branch(), "author: private word (list line 4)")

    def test_untracked_root_file_is_scanned_from_a_subfolder(self):
        (self.repo / "sub").mkdir()
        self.write("top.txt", "zorbix\n")
        self.assert_hit(self.run_check("--base", self.base, cwd=self.repo / "sub"), "top.txt:1: private word")

    def test_diff_noprefix_config_keeps_the_path(self):
        self.git("config", "diff.noprefix", "true")
        self.write("a.txt", "zorbix\n")
        self.commit("add a")
        self.assert_hit(self.check_branch(), "a.txt:1: private word (list line 4)")

    def test_path_with_a_space_has_no_tab_in_the_label(self):
        self.write("my notes.md", "zorbix\n")
        self.commit("add notes")
        done = self.check_branch()
        self.assert_hit(done, "my notes.md:1: private word (list line 4)")
        self.assertNotIn("\t", done.stdout)

    def test_repo_string_with_a_longer_repo_name_is_not_skipped(self):
        self.write("a.txt", "see github.com/acme/widgetsfoo\n")
        self.commit("add a")
        self.assert_hit(self.check_branch(), "a.txt:1: private word (list line 2)")

    def test_ignored_untracked_file_is_skipped(self):
        self.write(".gitignore", "secret.txt\n")
        self.commit("ignore")
        self.write("secret.txt", "acme\n")
        self.assert_clean(self.check_branch())

    def test_text_file_scans_one_file_without_git_base(self):
        text = Path(self.tmp.name) / "issue.md"
        text.write_text("fine\nthe zorbix project\n")
        done = self.run_check("--text-file", str(text))
        self.assert_hit(done, "issue.md:2: private word (list line 4)")

    def test_text_file_clean(self):
        text = Path(self.tmp.name) / "issue.md"
        text.write_text("fine\n")
        self.assert_clean(self.run_check("--text-file", str(text)))

    def test_missing_word_list_exits_two(self):
        done = self.run_check("--base", self.base, words=Path(self.tmp.name) / "nope.txt")
        self.assertEqual(done.returncode, 2, done.stderr)

    def test_empty_word_list_exits_two(self):
        empty = Path(self.tmp.name) / "empty.txt"
        empty.write_text("# only a comment\n\n")
        self.assertEqual(self.run_check("--base", self.base, words=empty).returncode, 2)

    def test_em_dash_on_added_line_hits(self):
        self.write("a.txt", "one " + EM_DASH + " two\n")
        self.commit("add a")
        self.assert_hit(self.check_branch(), "a.txt:1: em dash")

    def test_home_path_in_commit_message_hits(self):
        self.write("a.txt", "plain\n")
        self.commit("copied from " + USERS_DIR + "someone/file")
        self.assert_hit(self.check_branch(), "home path")

    def test_scrub_pattern_on_added_line_hits(self):
        self.write("a.txt", "mail bob@" + "corp.test now\n")
        self.commit("add a")
        self.assert_hit(self.check_branch(), "a.txt:1: email")

    def test_noreply_trailer_is_allowed(self):
        self.write("a.txt", "plain\n")
        self.commit("add a\n\nCo-Authored-By: A Tool <noreply@" + "tool.example>")
        self.assert_clean(self.check_branch())

    def test_personal_noreply_shapes_still_hit(self):
        self.write("a.txt", "plain\n")
        self.commit("add a\n\nCo-Authored-By: J <jane+noreply@" + "corp.test>\nCo-Authored-By: J <jane.noreply@" + "corp.test>")
        done = self.check_branch()
        self.assertEqual(done.stdout.count("email"), 1, done.stdout)  # one hit line per commit, both lines flagged
        self.assert_hit(done, ": email")

    def test_owner_word_inside_repo_url_is_skipped(self):
        self.write("a.txt", "see https://github.com/acme/widgets and acme/widgets\n")
        self.commit("add a")
        self.assert_clean(self.check_branch())

    def test_owner_word_outside_repo_strings_hits(self):
        self.write("a.txt", "see github.com/acme/other\n")
        self.commit("add a")
        self.assert_hit(self.check_branch(), "a.txt:1: private word (list line 2)")

    def test_owner_word_inside_home_path_hits(self):
        self.write("a.txt", USERS_DIR + "acme/widgets/x\n")
        self.commit("add a")
        done = self.check_branch()
        self.assert_hit(done, "a.txt:1: private word (list line 2)")
        self.assertIn("a.txt:1: home path", done.stdout)


if __name__ == "__main__":
    unittest.main()
