"""Each bad-<id> fixture and its good--<id> twin differ by at most MAX_DIFF_LINES lines (Q-2)."""
import difflib
import os
import unittest

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "alert-lint")
MAX_DIFF_LINES = 5


def read_lines(name):
    with open(os.path.join(FIXTURES, name, "main.tf"), encoding="utf-8") as handle:
        return handle.read().splitlines()


def changed_lines(bad_name, good_name):
    diff = difflib.unified_diff(read_lines(good_name), read_lines(bad_name), lineterm="", n=0)
    return [line for line in diff if line[0] in "+-" and not line.startswith(("+++", "---"))]


class FixturePairTest(unittest.TestCase):
    def test_a_bad_fixture_differs_from_its_good_twin_by_at_most_five_lines(self):
        names = sorted(os.listdir(FIXTURES))
        pairs = [(name, "good--" + name[len("bad-"):]) for name in names if name.startswith("bad-")]
        pairs = [(bad, good) for bad, good in pairs if good in names]
        self.assertTrue(pairs, "no bad and good fixture pairs found")
        for bad, good in pairs:
            with self.subTest(pair=bad):
                self.assertLessEqual(len(changed_lines(bad, good)), MAX_DIFF_LINES)


if __name__ == "__main__":
    unittest.main()
