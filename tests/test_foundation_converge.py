"""make foundation-converge: the listed foundational services, in order (grumpyLab-core#159)."""

from pathlib import Path
import subprocess
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configuration  # noqa: E402,F401  (the configuration the tests are given)
import foundation_converge as fc  # noqa: E402


def recorder(failing=None):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv[-1])
        return subprocess.CompletedProcess(argv, 1 if argv[-1] == failing else 0)
    return run, calls


class FoundationTests(unittest.TestCase):
    def test_the_listed_services_run_in_order_and_others_not(self):
        run, calls = recorder()
        self.assertEqual(fc.converge(fc.listed({"foundation_services": ["identity", "dns"]}), run), 0)
        self.assertEqual(calls, ["identity-server-converge", "dns-server-converge"])

    def test_it_stops_at_the_first_failure(self):
        run, calls = recorder(failing="dhcp-server-converge")
        self.assertEqual(fc.converge(["dns", "dhcp", "identity"], run), 1)
        self.assertEqual(calls, ["dns-server-converge", "dhcp-server-converge"])

    def test_an_unknown_or_repeated_name_is_refused_before_anything_runs(self):
        for data in ({"foundation_services": ["dns", "ntp"]}, {"foundation_services": ["dns", "dns"]},
                     {"foundation_services": "dns"}):
            with self.subTest(data=data), self.assertRaises(fc.FoundationError) as caught:
                fc.listed(data)
        with self.assertRaises(fc.FoundationError) as caught:
            fc.listed({"foundation_services": ["ntp"]})
        self.assertIn("the core knows dns, dhcp, identity", str(caught.exception))

    def test_nothing_listed_runs_nothing(self):
        self.assertEqual(fc.listed({}), [])
        self.assertEqual(fc.listed(None), [])

    def test_the_example_configuration_lists_known_services(self):
        data = yaml.safe_load((ROOT / "tests/config/metadata/config/private/foundation.yaml").read_text())
        self.assertEqual(fc.listed(data), ["dns", "dhcp", "identity"])

    def test_each_service_has_its_own_target_and_make_runs_the_script(self):
        makefile = (ROOT / "Makefile").read_text()
        self.assertIn("\nfoundation-converge:\n\t@$(PYTHON) scripts/foundation_converge.py\n", makefile)
        for target in ("dns-server-converge", "identity-server-converge"):
            self.assertIn(f"\n{target}:", makefile)


if __name__ == "__main__":
    unittest.main()
