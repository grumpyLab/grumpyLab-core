# check-fast: slow (over 20 s in make check; make check-fast leaves it out)
"""The play check of Templar-rendered test expressions (tests/ansible_play.py, core#99)."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_play  # noqa: E402


@unittest.skipUnless(ansible_play.Templar and ansible_play.AVAILABLE, "ansible-core is needed")
class PlayCheckTests(unittest.TestCase):
    def test_cases_go_through_one_play_with_their_own_variables_and_host(self):
        results = ansible_play.play_render([
            ({"inventory_hostname": "node02", "x": 2}, "{{ inventory_hostname }}-{{ x }}"),
            ({"inventory_hostname": "node02", "x": 3}, "{{ inventory_hostname }}-{{ x }}"),
            ({"ansible_facts": {"os_family": "Debian"}}, "{{ ansible_facts.os_family }}"),
            ({}, "{{ 'a1' | regex_replace('(a)(1)', '\\2\\1') }}"),
            ({}, "{{ [1, 2] | map('string') | list }}"),
        ])
        self.assertEqual(results, [(True, "node02-2"), (True, "node02-3"), (True, "Debian"), (True, "1a"),
                                   (True, ["1", "2"])])

    def test_conditions_are_read_as_when_reads_them(self):
        # In a condition '\\x41' (two backslashes in the file) becomes the escape \x41, an "A".
        cases = [({"x": "A"}, "x is match('\\\\x41')"), ({"x": "B"}, "x is match('\\\\x41')"),
                 ({}, "not_defined_here == 1")]
        recorder = ansible_play.Recorder()
        self.assertEqual([recorder.condition(*case) for case in cases[:2]], [True, False])
        results = ansible_play.play_render([(v, ansible_play.Condition(c)) for v, c in cases])
        self.assertEqual(results[:2], [(True, True), (True, False)])
        self.assertFalse(results[2][0])
        recorder.check()

    def test_a_case_that_fails_only_in_the_play_is_reported(self):
        recorder = ansible_play.Recorder()
        self.assertEqual(recorder.render({"x": 1}, "{{ x + 1 }}"), 2)
        recorder.check()
        # As if Templar had accepted what the play refuses, or given another result.
        recorder.cases.append(({}, "{{ not_defined_here }}", "something"))
        recorder.cases.append(({"x": 1}, "{{ x + 1 }}", 3))
        with self.assertRaises(AssertionError) as caught:
            recorder.check()
        message = str(caught.exception)
        self.assertIn("'{{ not_defined_here }}' failed in a real play", message)
        self.assertIn("'{{ x + 1 }}': Templar gave 3, a real play 2", message)


if __name__ == "__main__":
    unittest.main()
