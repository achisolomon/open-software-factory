"""Release consistency: the plugin version is well formed and marketplace.json carries none.

The version / CHANGELOG / root pointer match is covered by tests/test_release_files.py.
"""

import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_JSON = ROOT / "plugin" / ".claude-plugin" / "plugin.json"
MARKETPLACE_JSON = ROOT / ".claude-plugin" / "marketplace.json"

# Same shape as VERSION in plugin/hooks/version_check.py.
VERSION = re.compile(r"^\d+(\.\d+){1,3}$")


class ReleaseConsistencyTests(unittest.TestCase):
    def test_plugin_version_is_a_plain_version(self):
        version = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))["version"]

        self.assertRegex(version, VERSION)

    def test_marketplace_json_carries_no_version(self):
        marketplace = json.loads(MARKETPLACE_JSON.read_text(encoding="utf-8"))

        self.assertNotIn("version", marketplace)
        for plugin in marketplace.get("plugins", []):
            self.assertNotIn("version", plugin)


if __name__ == "__main__":
    unittest.main()
