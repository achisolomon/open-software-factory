"""T-013 integration: a real retro-scan run feeds retro-check, so the two scripts agree on the role_inputs shape (#548)."""
import json
import unittest

from test_retro_check import load_check
from test_retro_scan import DeliveryTestCase, iso, NOW


class RoleInputsFlowTests(DeliveryTestCase):
    METRICS = {"noise_fires": 4, "incidents_without_root_cause": 0}

    def setUp(self):
        super().setUp()
        self.init_repo("x\n")
        name = f"software-developer-{iso(NOW)[:10]}.json"
        self.write(f"docs/factory/retro-inputs/{name}", json.dumps({"metrics": self.METRICS}))
        self.commit_all()
        self.scan_out = self.scan("--no-github")

    def test_a_retro_scan_role_input_resolves_in_retro_check_undivided_by_sessions(self):
        self.assertEqual(self.scan_out["role_inputs"], {"software-developer": self.METRICS})
        check = load_check()
        for sessions in (1, 7):
            with self.subTest(sessions=sessions):
                scan = {**self.scan_out, "sessions": sessions}
                self.assertEqual(check.metric_value(scan, "role_inputs.software-developer.noise_fires"), 4)
                self.assertEqual(check.metric_value(scan, "role_inputs.software-developer.incidents_without_root_cause"), 0)

    def test_a_boolean_in_role_inputs_is_not_a_number_in_retro_check(self):
        scan = {"sessions": 1, "role_inputs": {"software-developer": {"noise_fires": True}}}
        self.assertIsNone(load_check().metric_value(scan, "role_inputs.software-developer.noise_fires"))

    def test_a_role_that_the_scan_dropped_is_unknown_in_retro_check(self):
        self.assertIsNone(load_check().metric_value(self.scan_out, "role_inputs.sre-engineer.noise_fires"))


if __name__ == "__main__":
    unittest.main()
