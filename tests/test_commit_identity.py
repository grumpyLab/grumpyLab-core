"""The identity rule (scripts/commit_identity.py) on invented names, people and scratch repositories."""

import contextlib
import copy
from datetime import date
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
sys.path.insert(0, str(ROOT / "scripts"))

import commit_identity as ci  # noqa: E402

AGENT = "Agent A <agent-a@example.org>"
OPERATOR = "Pat Example <pat@example.org>"
FORGE = "Forge <noreply@forge.example>"
STRANGER = "Someone <someone@example.net>"
DOC = {
    "identities": {"agents": [AGENT], "operator": [OPERATOR], "merge_committers": [FORGE]},
    "names": ["robbo", "brain works"],
    "names_with_version": ["sonata"],
    "tool_files": [".robbo", "ROBBO.md"],
}
RULES = ci.build_rules(DOC)


def commit(message="Fix a typo", author=AGENT, committer=AGENT):
    return ci.Commit("0123456789abcdef", author, committer, message)


class NameTests(unittest.TestCase):
    def test_a_branch_that_names_a_product_fails(self):
        for branch in ("robbo/fix", "fix-robbo", "ROBBO_2/fix", "x/brain-works", "x/brainworks", "sonata-4/fix"):
            with self.subTest(branch=branch):
                self.assertTrue(ci.problems(branch, [], RULES))

    def test_a_message_or_trailer_that_names_a_product_fails(self):
        for message in ("Let Robbo do it", "Fix\n\nCo-Authored-By: Robbo <noreply@brainworks.example>",
                        "Fix\n\nMade with https://robbo.example/code", "Tested with Sonata 4.5", "Use sonata4"):
            with self.subTest(message=message):
                self.assertTrue(ci.problems("agent-a/fix", [commit(message)], RULES))

    def test_ordinary_words_pass(self):
        for message in ("Carrobbo and robbotics", "Play a sonata", "Two sonatas, 4 movements", "The brain is at work"):
            with self.subTest(message=message):
                self.assertEqual(ci.problems("agent-a/robbotics", [commit(message)], RULES), [])

    def test_a_tools_own_files_may_be_named_by_path(self):
        self.assertEqual(ci.problems("agent-a/fix", [commit("Change `.robbo/settings.json`, docs/ROBBO.md.")], RULES), [])
        self.assertTrue(ci.problems("agent-a/fix", [commit("Change .robbo/settings.json for Robbo")], RULES))
        self.assertTrue(ci.problems("agent-a/.robbo", [], RULES))


class PeopleTests(unittest.TestCase):
    def test_agents_and_the_operator_pass(self):
        for person in (AGENT, OPERATOR):
            self.assertEqual(ci.problems("agent-a/fix", [commit(author=person, committer=person)], RULES), [])

    def test_anyone_else_fails_as_author_and_as_committer(self):
        for person in (STRANGER, "Agent A <someone@example.net>", "Someone <agent-a@example.org>"):
            with self.subTest(person=person):
                self.assertEqual(len(ci.problems("agent-a/fix", [commit(author=person)], RULES)), 1)
                self.assertEqual(len(ci.problems("agent-a/fix", [commit(committer=person)], RULES)), 1)

    def test_the_merge_committer_is_no_author(self):
        self.assertEqual(ci.problems("agent-a/fix", [commit(author=OPERATOR, committer=FORGE)], RULES), [])
        self.assertTrue(ci.problems("agent-a/fix", [commit(author=FORGE)], RULES))


class RetiredTests(unittest.TestCase):
    OLD = "Agent A <agent-a@old.example.org>"
    DOC = copy.deepcopy(DOC)
    DOC["identities"]["retired"] = [{"person": OLD, "until": date(2027, 1, 7)}]

    def rules(self):
        return ci.build_rules(self.DOC)

    def test_a_retired_address_counts_until_its_last_day(self):
        old = commit(author=self.OLD, committer=self.OLD)
        self.assertEqual(ci.problems("agent-a/fix", [old], self.rules(), today=date(2027, 1, 7)), [])
        found = ci.problems("agent-a/fix", [old], self.rules(), today=date(2027, 1, 8))
        self.assertEqual(len(found), 2)
        self.assertIn("retired; it counted until 2027-01-07", found[0])

    def test_identity_of_knows_a_retired_agent_until_its_last_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "commit-identity.yaml"
            file.write_text(yaml.safe_dump(self.DOC))
            self.assertEqual(ci.identity_of(self.OLD, file, today=date(2027, 1, 7)), "Agent A")
            self.assertIsNone(ci.identity_of(self.OLD, file, today=date(2027, 1, 8)))
            self.assertEqual(ci.identity_of(AGENT, file, today=date(2027, 1, 8)), "Agent A")

    def test_a_retired_entry_needs_a_person_and_a_date(self):
        for entry in ({"person": self.OLD}, {"person": "agent-a@old", "until": "2027-01-07"},
                      {"person": self.OLD, "until": "next week"}, self.OLD):
            with self.subTest(entry=entry):
                doc = copy.deepcopy(DOC)
                doc["identities"]["retired"] = [entry]
                with self.assertRaises(ci.IdentityError):
                    ci.build_rules(doc)
        doc = copy.deepcopy(DOC)
        doc["identities"]["retired"] = [{"person": self.OLD, "until": "2027-01-07"}]
        self.assertEqual(ci.build_rules(doc).retired, {self.OLD: date(2027, 1, 7)})


class SettingsTests(unittest.TestCase):
    def test_a_missing_or_empty_list_stops_the_check(self):
        for key in DOC:
            for value in (None, [], {}):
                with self.subTest(key=key, value=value), self.assertRaises(ci.IdentityError):
                    ci.build_rules({**copy.deepcopy(DOC), key: value})

    def test_each_group_of_people_is_needed_and_well_written(self):
        for key in DOC["identities"]:
            for value in (None, [], ["Agent A"], [{"name": "Agent A"}], ["<agent-a@example.org>"]):
                doc = copy.deepcopy(DOC)
                doc["identities"][key] = value
                with self.subTest(key=key, value=value), self.assertRaises(ci.IdentityError):
                    ci.build_rules(doc)

    def test_a_missing_file_stops_the_check(self):
        with self.assertRaises(ci.IdentityError):
            ci.load_rules(Path("/nonexistent/commit-identity.yaml"))

    @configuration.real_configuration  # the names of real people: the test data has none
    def test_this_configuration_finds_its_own_names_and_no_ordinary_words(self):
        rules = ci.load_rules()
        doc = yaml.safe_load(ci.path(ci.SETTINGS).read_text())
        for name in [*doc["names"], *(f"{name} 4" for name in doc["names_with_version"])]:
            with self.subTest(name=name):
                self.assertTrue(rules.found(f"{name.replace(' ', '-')}/fix"))
                self.assertTrue(rules.found_in_message(f"Made by {name.title()}."))
        for text in ("Write a GPT partition table", "Transcode to Opus", "A haiku and a sonnet", "Move the cursor",
                     "Grok the log first", "The mistral blows", "Say what the agent and the assistant may do",
                     "Let the pilot run", "agent-b/cloud-vm-sudo", "a fable"):
            with self.subTest(text=text):
                self.assertEqual(rules.found(text), [])


GENERAL = ci.load_general_rules()


class GeneralRulesTests(unittest.TestCase):
    """A core alone: the names in the core's own list, for everyone; no list of people."""

    def test_anyone_may_author_and_commit(self):
        self.assertEqual(ci.problems("fix-typo", [commit(author=STRANGER, committer=STRANGER)], GENERAL), [])

    def test_the_cores_list_finds_ai_names_and_credit_lines(self):
        doc = yaml.safe_load((ROOT / ci.GENERAL).read_text())
        for name in [*doc["names"], *(f"{name} 4" for name in doc["names_with_version"])]:
            with self.subTest(name=name):
                self.assertTrue(ci.problems(f"{name.replace(' ', '-')}/fix", [], GENERAL))
                self.assertTrue(ci.problems("fix", [commit(f"Fix\n\nCo-Authored-By: {name.title()} <bot@example.org>")],
                                            GENERAL))

    def test_ordinary_words_and_the_tools_own_files_pass(self):
        for message in ("Write a GPT partition table", "Transcode to Opus", "A haiku and a sonnet", "Move the cursor",
                        "Grok the log first", "The mistral blows", "Let the pilot run", "a fable",
                        "Update CLAUDE.md and .claude/settings.json", "Edit .github/copilot-instructions.md"):
            with self.subTest(message=message):
                self.assertEqual(ci.problems("fix", [commit(message, STRANGER, STRANGER)], GENERAL), [])


class PrivateTicketTests(unittest.TestCase):
    """The core is public: its branches and commits name no private ticket."""

    def test_a_private_ticket_by_reference_or_link_fails(self):
        for message in ("Fix the key lookup (grumpyLab-config-private#184)",
                        "Fix it\n\nFor example-private#7.",
                        "See https://github.com/example/lab-private/issues/12",
                        "Follows https://github.com/example/lab-private/pull/3"):
            with self.subTest(message=message):
                [problem] = ci.problems("fix", [commit(message, STRANGER, STRANGER)], GENERAL)
                self.assertIn("names a private ticket", problem)
        [problem] = ci.problems("fix-config-private#5", [], GENERAL)
        self.assertIn("branch", problem)

    def test_public_tickets_and_private_words_pass(self):
        for message in ("Fix the key lookup (core#222)", "grumpyLab-core#214 and example/lab-public#3",
                        "Keep private keys out of the private repository", "The private root's vms.tf"):
            with self.subTest(message=message):
                self.assertEqual(ci.problems("fix", [commit(message, STRANGER, STRANGER)], GENERAL), [])

    def test_a_private_repository_may_name_its_own_tickets(self):
        self.assertEqual(ci.problems("fix", [commit("Record it (#184, grumpyLab-config-private#429)")], RULES), [])


class WhichRulesTests(unittest.TestCase):
    """Which rules run is decided by the checkout, never by a missing file."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / ci.GENERAL).parent.mkdir(parents=True)
        (self.root / ci.GENERAL).write_text((ROOT / ci.GENERAL).read_text())

    def test_a_core_alone_takes_the_general_rules(self):
        rules = ci.rules_for(self.root)
        self.assertIsNone(rules.people)
        self.assertIn("general rules", ci.which(rules))

    def test_a_checkout_with_its_own_configuration_takes_its_list(self):
        settings = self.root / ci.SETTINGS
        settings.parent.mkdir(parents=True)
        settings.write_text(yaml.safe_dump(DOC))
        with unittest.mock.patch.object(ci, "path", lambda name: self.root / name):
            rules = ci.rules_for(self.root)
        self.assertEqual(rules.people, frozenset({AGENT, OPERATOR}))
        self.assertIn("this installation's list", ci.which(rules))

    def test_with_its_own_configuration_a_missing_or_empty_list_is_an_error(self):
        settings = self.root / ci.SETTINGS
        settings.parent.mkdir(parents=True)
        with unittest.mock.patch.object(ci, "path", lambda name: self.root / name):
            with self.assertRaises(ci.IdentityError):
                ci.rules_for(self.root)  # missing
            for text in ("", "names: []\n", yaml.safe_dump({**DOC, "identities": {}})):
                settings.write_text(text)
                with self.subTest(text=text), self.assertRaises(ci.IdentityError):
                    ci.rules_for(self.root)


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.add("Robbo's old commit", STRANGER)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("switch", "-q", "-c", "agent-a/fix")

    def git(self, *arguments, author=AGENT, committer=None):
        committer = committer or author
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        (author, author_address), (committer, committer_address) = (
            person.rstrip(">").split(" <") for person in (author, committer))
        env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": author_address,
                "GIT_COMMITTER_NAME": committer, "GIT_COMMITTER_EMAIL": committer_address}
        subprocess.run(["git", "-C", str(self.root), *arguments], check=True, env=env, capture_output=True)

    def add(self, message, author=AGENT, committer=None):
        self.git("commit", "-q", "--allow-empty", "-m", message, author=author, committer=committer)

    def check(self, *arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = ci.main(list(arguments), root=self.root, rules=RULES)
        return code, output.getvalue()

    def test_the_output_says_which_rules_ran(self):
        self.add("Fix a typo", STRANGER)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = ci.main([], root=self.root, rules=GENERAL)
        self.assertEqual(code, 0, output.getvalue())
        self.assertIn("general rules", output.getvalue())
        code, output = self.check()
        self.assertEqual(code, 1)
        self.assertIn("this installation's list", output)

    def test_commits_already_on_main_are_not_checked(self):
        self.add("Fix a typo\n\nWith a second paragraph.")
        self.add("Fix another")
        code, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertTrue(output.endswith("): branch agent-a/fix, 2 commits.\n"), output)

    def test_every_new_commit_is_checked(self):
        self.add("Let Robbo do it")
        self.add("Fix a typo", AGENT, STRANGER)
        self.add("Fix another")
        code, output = self.check()
        self.assertEqual(code, 1)
        self.assertIn("the message names Robbo", output)
        self.assertIn("committer 'Someone <someone@example.net>'", output)

    def test_a_branch_name_given_by_ci_is_checked(self):
        code, output = self.check("--branch", "robbo/fix", "--head", "HEAD", "--base", "origin/main")
        self.assertEqual(code, 1)
        self.assertIn("branch 'robbo/fix' names robbo", output)

    def test_a_commit_that_one_of_two_bases_has_is_not_checked(self):
        self.add("Let Robbo do it")
        self.git("branch", "other")
        self.add("Fix a typo")
        self.assertEqual(self.check("--base", "origin/main")[0], 1)
        self.assertEqual(self.check("--base", "origin/main", "--base", "other")[0], 0)

    def test_an_unknown_base_stops_the_check(self):
        for base in ("missing", "--all"):
            with self.subTest(base=base):
                self.assertEqual(self.check(f"--base={base}")[0], 2)


if __name__ == "__main__":
    unittest.main()
