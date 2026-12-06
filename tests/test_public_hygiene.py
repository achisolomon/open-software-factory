"""Shape and em dash checks over the public paths the SRE agent work adds (design section 2).

Every listed path must exist.
"""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
NEW_PATHS = (
    "plugin/agents/sre-engineer.md",
    "plugin/skills/actionable-alerts",
    "plugin/scripts/alert-lint",
    "plugin/hooks/alert_review_due.py",
    "tests/test_alert_lint.py",
    "tests/fixtures/alert-lint",
    "tests/test_p3_issue_filer.py",
    "tests/fixtures/p3-issue-filer",
    "evals/sre-feature-alert-table",
    "evals/sre-audit-matches-decisions",
    "evals/sre-rewrites-noisy-alert",
)
EM_DASH = chr(0x2014)
HOME_PATH = re.compile(r"/Users/|/home/[\w.-]+")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
ALLOWED_EMAIL = re.compile(r"@example\.(?:com|org)$|^no-?reply@", re.I)  # exact local part: jane+noreply@ is a person
SERVICE_ACCOUNT = re.compile(r"[\w.-]+@([\w-]+)\.iam\.gserviceaccount\.com|@[\w.-]*gserviceaccount\.com")
ID_SHAPES = (("gs:// bucket", re.compile(r"gs://([\w.-]+)")),
             ("projects/<id>", re.compile(r"projects/([\w-]+)")),
             ("billing account", re.compile(r"\b([0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6})\b")))
CHANNEL = re.compile(r"notificationChannels/\d+")


def problems(text):
    """Names of the rules `text` breaks, one entry per break."""
    found = []
    if EM_DASH in text:
        found.append("em dash")
    if HOME_PATH.search(text):
        found.append("home path")
    for match in EMAIL.finditer(text):
        if not (ALLOWED_EMAIL.search(match.group()) or "gserviceaccount.com" in match.group()):
            found.append("email")
    for match in SERVICE_ACCOUNT.finditer(text):
        if "example" not in (match.group(1) or ""):
            found.append("service account")
    for name, rx in ID_SHAPES:
        found += [name for match in rx.finditer(text) if "example" not in match.group(1)]
    found += ["notification channel" for _ in CHANNEL.finditer(text)]
    return found


def new_files():
    for entry in NEW_PATHS:
        path = ROOT / entry
        if path.is_file():
            yield path
        elif path.is_dir():
            yield from sorted(p for p in path.rglob("*") if p.is_file())


class ProblemsTests(unittest.TestCase):
    def test_flags_em_dash(self):
        self.assertEqual(problems("a " + EM_DASH + " b"), ["em dash"])

    def test_flags_home_paths(self):
        self.assertEqual(problems("/Us" + "ers/x"), ["home path"])
        self.assertEqual(problems("/ho" + "me/dev/x"), ["home path"])

    def test_flags_personal_email_but_not_placeholders(self):
        self.assertEqual(problems("bob@" + "corp.test"), ["email"])
        self.assertEqual(problems("bob@" + "example.com bob@" + "example.org noreply@" + "tool.test no-reply@" + "tool.test"), [])

    def test_personal_noreply_shapes_are_flagged(self):
        for address in ("jane+noreply@" + "corp.test", "jane.noreply@" + "corp.test", "bob@" + "noreplyfoo.test"):
            with self.subTest(address=address):
                self.assertEqual(problems(address), ["email"])

    def test_service_account_needs_an_example_project(self):
        self.assertEqual(problems("sa@" + "shop-prod.iam.gserviceaccount.com"), ["service account"])
        self.assertEqual(problems("sa@" + "example-project.iam.gserviceaccount.com"), [])

    def test_flags_ids_unless_example(self):
        self.assertEqual(problems("gs://shop-state"), ["gs:// bucket"])
        self.assertEqual(problems("projects/shop-prod"), ["projects/<id>"])
        self.assertEqual(problems("ABCDEF-123456-ABCDEF"), ["billing account"])
        self.assertEqual(problems("gs://example-state projects/example-project"), [])

    def test_flags_notification_channel_digits(self):
        self.assertEqual(problems("notificationChannels/12345"), ["notification channel"])
        self.assertEqual(problems("notificationChannels/${var.channel}"), [])


class NewPathsTests(unittest.TestCase):
    def test_every_new_path_exists(self):
        for entry in NEW_PATHS:
            with self.subTest(path=entry):
                self.assertTrue((ROOT / entry).exists())

    def test_new_public_files_are_clean(self):
        for path in new_files():
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertEqual(problems(path.read_text(errors="replace")), [])


if __name__ == "__main__":
    unittest.main()
