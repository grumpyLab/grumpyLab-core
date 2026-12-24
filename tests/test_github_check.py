"""The read-only check of the GitHub setup against the configuration (grumpyLab-core#122)."""

import copy
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import github_check  # noqa: E402

WANTED = {
    "organization": {"slug": "example-org"},
    "repositories": {
        "core": {"visibility": "public", "issues": True, "wiki": False, "discussions": False, "ruleset": "main"},
        "config": {"visibility": "private", "issues": True, "wiki": False, "discussions": False, "ruleset": "none"},
        "all": {"default_branch": "main", "merge": {"squash": True, "merge_commit": False, "rebase": False,
                                                    "auto_merge": False},
                "delete_branch_on_merge": True, "branch_protection": "unread"},
    },
    "rulesets": {"main": {"title": "main only", "target": "branch", "branches": ["~DEFAULT_BRANCH"],
                          "enforcement": "active", "rules": ["update", "deletion", "non_fast_forward"]}},
    "labels": {"hold": ["core", "config"], "weakness": ["config"]},
    "project": {"number": 1, "title": "Work", "public": False,
                "fields": {"Who": {"type": "single_select", "options": ["agent", "operator", "both"]},
                           "Holder": {"type": "text"}},
                "views": {"Next": {"layout": "table", "filter": "is:open"}},
                "workflows": ["Item closed"]},
    "apps": {"names": ["agent-app"], "permissions": {"contents": "write", "metadata": "read"}, "events": "none"},
}


def github(changes=None):
    """GitHub's answers for WANTED, as a fake of gh: {argument tuple: answer}."""
    repo = {"visibility": "public", "has_issues": True, "has_wiki": False, "has_discussions": False,
            "default_branch": "main", "allow_squash_merge": True, "allow_merge_commit": False,
            "allow_rebase_merge": False, "allow_auto_merge": False, "delete_branch_on_merge": True}
    answers = {
        ("--paginate", "orgs/example-org/repos?per_page=100"): [{"name": "core"}, {"name": "config"}],
        ("repos/example-org/core",): {**repo, "name": "core"},
        ("repos/example-org/config",): {**repo, "name": "config", "visibility": "private"},
        ("--paginate", "repos/example-org/core/rulesets"): [{"id": 7}],
        ("repos/example-org/core/rulesets/7",): {
            "name": "main only", "target": "branch", "enforcement": "active",
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
            "rules": [{"type": "deletion"}, {"type": "update"}, {"type": "non_fast_forward"}]},
        ("--paginate", "repos/example-org/config/rulesets"): None,  # a 403 on the Free plan
        ("--paginate", "repos/example-org/core/labels"): [{"name": "bug"}, {"name": "hold"}],
        ("--paginate", "repos/example-org/config/labels"): [{"name": "hold"}, {"name": "weakness"}],
        ("apps/agent-app",): {"permissions": {"contents": "write", "metadata": "read"}, "events": []},
        "graphql": {"data": {"organization": {"projectV2": {
            "title": "Work", "public": False,
            "fields": {"nodes": [{"name": "Title", "dataType": "TITLE"},
                                 {"name": "Who", "dataType": "SINGLE_SELECT",
                                  "options": [{"name": "agent"}, {"name": "operator"}, {"name": "both"}]},
                                 {"name": "Holder", "dataType": "TEXT"}, {}]},
            "views": {"nodes": [{"name": "Next", "layout": "TABLE_LAYOUT", "filter": "is:open"}]},
            "workflows": {"nodes": [{"name": "Item closed", "enabled": True},
                                    {"name": "Item added to project", "enabled": False}]}}}}},
    }
    for key, value in (changes or {}).items():
        answers[key] = value
    calls = []

    def call(args):
        calls.append(args)
        return copy.deepcopy(answers["graphql" if args[0] == "graphql" else tuple(args)])
    return call, calls


class CompareTests(unittest.TestCase):
    def differences(self, changes=None, wanted=None):
        call, _ = github(changes)
        return github_check.compare(wanted or WANTED, github_check.read_github(wanted or WANTED, call))

    def test_a_match_has_no_differences(self):
        self.assertEqual(self.differences(), [])

    def test_each_kind_of_difference_is_named(self):
        call, _ = github()
        cases = {
            ("repos/example-org/config",): ({**call(["repos/example-org/config"]), "visibility": "public"},
                                             "config: visibility is 'public'"),
            ("repos/example-org/core",): ({**call(["repos/example-org/core"]), "allow_auto_merge": True},
                                           "core: merge is"),
            ("--paginate", "repos/example-org/core/rulesets"): ([], "no ruleset 'main only'"),
            ("--paginate", "repos/example-org/config/rulesets"): ([{"id": 7}], "has rulesets"),
            ("--paginate", "repos/example-org/core/labels"): ([{"name": "hold"}, {"name": "later"}],
                                                              "label 'later' is not in the file"),
            ("--paginate", "repos/example-org/config/labels"): ([{"name": "hold"}], "label 'weakness' is on []"),
            ("apps/agent-app",): ({"permissions": {"contents": "write", "metadata": "read", "workflows": "write"},
                                   "events": []}, "app agent-app: permissions"),
        }
        for key, (answer, expected) in cases.items():
            if key == ("--paginate", "repos/example-org/config/rulesets"):
                extra = {("repos/example-org/config/rulesets/7",): call(["repos/example-org/core/rulesets/7"])}
            else:
                extra = {}
            with self.subTest(key=key):
                found = self.differences({key: answer, **extra})
                self.assertTrue(any(expected in line for line in found), found)

    def test_project_differences(self):
        call, _ = github()
        project = call(["graphql"])
        node = project["data"]["organization"]["projectV2"]
        node["views"]["nodes"][0]["filter"] = "is:open -is:blocked"
        node["fields"]["nodes"][1]["options"].reverse()
        node["workflows"]["nodes"][1]["enabled"] = True
        found = self.differences({"graphql": project})
        for text in ("field 'Who'", "views are", "enabled workflows are"):
            self.assertTrue(any(text in line for line in found), (text, found))

    def test_unread_is_not_compared(self):
        wanted = copy.deepcopy(WANTED)
        wanted["repositories"]["core"]["wiki"] = "unread"
        call, _ = github({("repos/example-org/core",): {**github()[0](["repos/example-org/core"]), "has_wiki": True}})
        self.assertEqual(github_check.compare(wanted, github_check.read_github(wanted, call)), [])


class ReadOnlyTests(unittest.TestCase):
    def test_every_request_only_reads(self):
        call, calls = github()
        github_check.read_github(WANTED, call)
        for args in calls:
            self.assertFalse({"-X", "--method", "--input"} & set(args), args)
        source = (ROOT / "scripts/github_check.py").read_text()
        self.assertNotIn("mutation", source.lower())
        self.assertNotIn("--method", source)

    def test_a_403_is_none_and_other_errors_stop(self):
        def run(answer):
            return lambda command, **kwargs: subprocess.CompletedProcess(command, *answer)
        self.assertIsNone(github_check.gh(["x"], run((1, '{"message":"no"}', "gh: no (HTTP 403)\n"))))
        with self.assertRaises(github_check.CheckError):
            github_check.gh(["x"], run((1, "", "gh: boom (HTTP 500)\n")))
        listed = github_check.gh(["--paginate", "x"], run((0, '{"a": 1}\n{"a": 2}\n', "")))
        self.assertEqual(listed, [{"a": 1}, {"a": 2}])

    def test_a_ticket_s_state_is_read(self):
        asked = []
        self.assertEqual(github_check.ticket_state("example-org/core#7", lambda args: asked.append(args) or {"state": "open"}), "open")
        self.assertEqual(asked, [["repos/example-org/core/issues/7"]])
        self.assertIsNone(github_check.ticket_state("example-org/core#8", lambda args: None))

    def test_make_runs_it_on_the_host(self):
        makefile = (ROOT / "Makefile").read_text()
        self.assertIn("\ngithub-check: venv\n\t@$(PYTHON) scripts/github_check.py\n", makefile)


if __name__ == "__main__":
    unittest.main()
