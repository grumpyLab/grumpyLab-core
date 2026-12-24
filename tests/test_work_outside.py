"""Tickets from outside (scripts/work_outside.py) on an invented organization: triage only, or an approval first."""

from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import work_next as wn  # noqa: E402
import work_outside as wo  # noqa: E402
from work_comments import comments_of  # noqa: E402

OWNER = "example-org"
KEY = f"{OWNER}/widget-core#5"
OUTSIDE = {f"{OWNER}/widget-core#8"}
SETTINGS = wn.Settings(OWNER, 7, ["widget-core", "widget-config"], {}, ["robot-a[bot]"], "pat", ["pat"])


def person(login, kind="User"):
    return {"login": login, "__typename": kind}


def said(minute, body, account="pat", edited=None, editor=None):
    return {"id": f"C{minute}", "databaseId": minute, "body": body, "createdAt": f"2026-03-01T10:{minute:02}:00Z",
            "author": person(account, "Bot" if account.startswith("robot") else "User"),
            "lastEditedAt": edited, "editor": person(editor) if editor else None}


def issue(author="robot-a", body="", labels=(), edited=None, renamed=None):
    return {"author": person(author, "Bot" if author.startswith("robot") else "User") if author else None,
            "body": body, "lastEditedAt": edited, "labels": {"nodes": [{"name": name} for name in labels]},
            "timelineItems": {"nodes": [{"createdAt": renamed}] if renamed else []}}


def gate(ticket, *comments):
    return wo.gate(KEY, ticket, comments_of(comments), OUTSIDE, SETTINGS)


class TriageTests(unittest.TestCase):
    def test_only_the_projects_accounts_write_project_tickets(self):
        for author in ("robot-a", "pat"):
            self.assertEqual(gate(issue(author)), wo.Gate())
        self.assertEqual(gate(issue("stranger")).triage, "stranger")
        self.assertEqual(gate(issue(None)).triage, "an unknown account")  # the account is gone
        # A person can't pass for an App by its name.
        self.assertTrue(wo.is_outside(person("robot-a"), SETTINGS))

    def test_an_approval_doesn_t_make_an_outside_ticket_work(self):
        self.assertEqual(gate(issue("stranger", labels=["outside"]), said(1, "Approved")).triage, "stranger")


class NeedTests(unittest.TestCase):
    def test_the_label_or_a_link_needs_an_approval(self):
        for ticket, why in ((issue(labels=["Outside"]), "it has the label outside"),
                            (issue(body="From outside: widget-core#8"), 'it has a line "From outside:"'),
                            (issue(body="See widget-core#8"), "it links widget-core#8")):
            with self.subTest(why):
                self.assertIn(why, gate(ticket).missing)
                self.assertIn(wo.NO_APPROVAL, gate(ticket).missing)
        self.assertEqual(gate(issue(body="See widget-core#9 and #10.", labels=["bug"])), wo.Gate())

    def test_the_line_needs_an_approval_whatever_it_names(self):
        repo = f"https://github.com/{OWNER}/widget-core"
        lines = {
            "a number that was not read (a moved ticket too)": "From outside: widget-core#4711",
            "an unknown repository": "From outside: nowhere#8",
            "another owner": "From outside: somebody/widget-core#8",
            "no number sign": "From outside: widget-core 8",
            "nothing": "From outside:",
            "a pull request": f"From outside: {repo}/pull/8",
            "a discussion": f"From outside: {repo}/discussions/8",
            "bold": "**From outside:** widget-core#4711",
            "bold without the colon": "__From outside__: widget-core#4711",
            "a list item": "- From outside: widget-core#4711",
            "a numbered item": "2. From outside: widget-core#4711",
            "quoted": "> From outside: widget-core#4711",
            "quoted, in a list, in bold": "> * **From outside:** widget-core#4711",
            "a heading": "### From outside: widget-core#4711",
            "a tag": "<b>From outside:</b> widget-core#4711",
            "a hidden comment": "<!-- From outside: widget-core#4711 -->",
            "capitals and spaces": "  FROM  OUTSIDE : widget-core#4711",
        }
        for name, line in lines.items():
            for body in (line, f"Why: a reason.\r\n\r\n{line}\r\nDone when it works."):
                with self.subTest(name, body=body):
                    self.assertIn('a line "From outside:"', gate(issue(body=body)).missing or "")
                    self.assertIsNone(gate(issue(body=body), said(1, "Approved")).missing)
        for prose in ("Requests from outside: how they are handled.", "This comes from outside the project."):
            with self.subTest(prose):
                self.assertEqual(gate(issue(body=prose)), wo.Gate())

    def test_no_text_takes_long(self):
        # GitHub takes 65,536 characters. Each row is tried alone, before the words and as many lines.
        size = 65_000
        for part in ("<>", "<", ">", "<a>", "</a", "<a ", "<!--", " ", "\t", "*", "_", "* ", "> ", "1.", "1", "-", "`", "'", '"', "#", "#1",
                     "/", ".", "a", "a/", "a-", "a.a/", ":", "from ", "from outside", "from outside ", "from outside*", "_from outside_",
                     "GH-", "GH-1", "github.com/", "github.com/a/a/", "\n", "\r\n", " \n", "\xa0", "é"):
            row = part * (size // len(part))
            for text in (row, row + "From outside", "From outside" + row, row + "\n" + "From outside:"):
                with self.subTest(part=part, start=text[:20], end=text[-20:]):
                    start = time.perf_counter()
                    wo.gate(KEY, issue(body=text), [], OUTSIDE, SETTINGS)
                    wo.comes_from(text, KEY, SETTINGS)
                    self.assertLess(time.perf_counter() - start, 2)
        self.assertIn('a line "From outside:"', gate(issue(body="<>" * 40 + "From outside: x")).missing)

    def test_every_way_to_name_an_issue_is_found(self):
        for text in ("#8", "(#8)", "GH-8", "widget-core#8", "Widget-Core#8", f"{OWNER}/widget-core#8",
                     f"https://github.com/{OWNER}/widget-core/issues/8#issuecomment-1", "<!-- #8 -->"):
            with self.subTest(text):
                self.assertEqual(wo.mentioned(f"See {text}.", KEY, SETTINGS), OUTSIDE)
        for text in ("#80", "other/widget-core#8", "elsewhere#8", "widget-config#8", "widget-core#5", "a#b"):
            with self.subTest(text):
                self.assertFalse(wo.mentioned(f"See {text}.", KEY, SETTINGS) & OUTSIDE)

    def test_the_line_from_outside_names_what_the_ticket_replaces(self):
        text = "Why: see #9.\n\nFrom outside: widget-core#8\n"
        self.assertEqual(wo.comes_from(text, KEY, SETTINGS), OUTSIDE)
        self.assertEqual(wo.comes_from("See widget-core#8.", KEY, SETTINGS), set())


class ApprovalTests(unittest.TestCase):
    def missing(self, *comments, **ticket):
        return gate(issue(labels=["outside"], **ticket), *comments).missing

    def test_an_approver_s_own_words_count(self):
        for words in ("Approved", "I approve", "approved.", "Approved!\n\nTake the short form."):
            with self.subTest(words):
                self.assertIsNone(self.missing(said(1, words)))

    def test_what_is_no_approval(self):
        cases = (
            ((said(1, "Approved", "stranger"),), wo.NO_APPROVAL),
            ((said(1, "Approved", "robot-a"),), wo.NO_APPROVAL),
            ((said(1, "Approved\n\nWritten by: Coordinator"),), wo.NO_APPROVAL),  # a session with the login
            ((said(1, "> Approved"),), wo.OTHER_WORDS),
            ((said(1, "Approved once the tests pass"),), wo.OTHER_WORDS),
            ((said(1, "Not approved"),), wo.OTHER_WORDS))
        for comments, why in cases:
            with self.subTest(comments[0]["body"]):
                self.assertIn(why, self.missing(*comments))

    def test_a_later_comment_takes_it_back_and_a_new_approval_gives_it_again(self):
        self.assertIn(wo.WITHDRAWN, self.missing(said(1, "Approved"), said(2, "Wait.")))
        # An answer to a question does so too, unless it approves again.
        self.assertIn(wo.WITHDRAWN, self.missing(said(1, "Approved"), said(2, "B")))
        self.assertIsNone(self.missing(said(1, "Approved"), said(2, "Approved\n\nB")))
        self.assertIsNone(self.missing(said(1, "Approved"), said(2, "Wait."), said(3, "Approved")))
        # Others can't take it back.
        self.assertIsNone(self.missing(said(1, "Approved"), said(2, "Wait.", "stranger"),
                                       said(3, "Done.\n\nWritten by: Agent A")))

    def test_an_edited_comment_doesn_t_count_and_doesn_t_hide(self):
        late = "2026-03-01T11:00:00Z"
        self.assertIn(wo.EDITED, self.missing(said(1, "Approved", edited=late, editor="pat")))
        self.assertIn(wo.EDITED, self.missing(said(1, "Approved", edited=late)))  # by an account that is gone
        # A withdrawal that somebody else dressed up as a session's text still counts as the newest.
        self.assertIn(wo.EDITED, self.missing(said(1, "Approved"),
                                              said(2, "Written by: Agent A", edited=late, editor="stranger")))

    def test_it_covers_only_the_text_that_was_approved(self):
        before, same, after = (f"2026-03-01T10:{minute}:00Z" for minute in ("04", "05", "06"))
        for change in ("edited", "renamed"):
            with self.subTest(change):
                self.assertIsNone(self.missing(said(5, "Approved"), **{change: before}))
                self.assertIn(wo.CHANGED, self.missing(said(5, "Approved"), **{change: same}))
                self.assertIn(wo.CHANGED, self.missing(said(5, "Approved"), **{change: after}))

    def test_without_approvers_nothing_is_approved(self):
        nobody = wn.Settings(OWNER, 7, ["widget-core"], {}, ["robot-a[bot]"], "pat")
        found = wo.gate(KEY, issue(labels=["outside"]), comments_of([said(1, "Approved")]), set(), nobody)
        self.assertIn(wo.NO_APPROVAL, found.missing)


class SettingsTests(unittest.TestCase):
    def load(self, approvers):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "work-tracking.yaml"
            file.write_text("github_project:\n  owner: example-org\n  number: 7\n  accounts: [pat, 'robot-a[bot]', sam]\n"
                            f"  operator_account: pat\n{approvers}")
            return wn.load_settings(file).approvers

    def test_the_approvers_come_from_the_configuration(self):
        self.assertEqual(self.load(""), [])
        self.assertEqual(self.load("  approvers: [pat]\n"), ["pat"])

    def test_an_agents_account_is_never_an_approver(self):
        for wrong in ("['robot-a[bot]']", "['other[bot]']", "[sam]", "pat", "[1]"):
            with self.subTest(wrong), self.assertRaisesRegex(wn.WorkError, "approvers"):
                self.load(f"  approvers: {wrong}\n")


if __name__ == "__main__":
    unittest.main()
