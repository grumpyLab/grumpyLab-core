"""make work-file (scripts/work_ticket.py): a new ticket, complete, on an invented GitHub."""

import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import work_next as wn  # noqa: E402
import work_ticket as wt  # noqa: E402
from test_work_ticket import CORE, OWNER, PRIVATE, SETTINGS, GitHub  # noqa: E402

import configuration  # noqa: E402  (the configuration the tests are given)

# work-file is a live goal: make runs it only on a live copy, here with fakes only.
_LIVE = contextlib.ExitStack()


def setUpModule():
    configuration.live_copy(_LIVE)


def tearDownModule():
    _LIVE.close()


PRIORITIES = ("1 Security and guardrails", "2 Efficiency and unblocking", "3 Dated deliverables", "4 Low")
BODY = "Why: the widgets drift.\n\n**Done when** they don't.\n\n**Who:** agent"


class Hub(GitHub):
    """The invented GitHub, with what work-file asks and writes."""

    def __init__(self, *tickets, fields=("Status", "Who", "Priority")):
        super().__init__(*tickets)
        self.fields, self.created = fields, []

    def answer(self, query, v, account, kind):
        if self.fail(query):
            raise wn.WorkError("no connection")
        if query == wt.FILE_QUERY:
            options = {"Status": ("Todo", "In Progress", "Done"), "Who": ("agent", "operator", "both"),
                       "Priority": PRIORITIES}
            nodes = [{"id": f, "name": f, "dataType": "SINGLE_SELECT", "options": [{"id": f"{f}:{o}", "name": o}
                                                                                 for o in options[f]]}
                     for f in self.fields]
            return {"data": {"repository": {"id": f"R:{v['name']}"} if v["name"] in SETTINGS.repositories else None,
                             "organization": {"projectV2": {"id": "P7", "fields": {"nodes": nodes}}}}}
        if query == wt.CREATE_ISSUE:
            self.writes.append(query)
            number = 100 + len(self.created)
            name = f"{v['repository'][2:]}#{number}"
            self.created.append(name)
            self.issues[name] = {"state": "OPEN", "comments": [], "blocked_by": [], "values": {}, "times": {},
                                 "title": v["title"], "body": v["body"], "item": None}
            return {"data": {"createIssue": {"issue": {"id": name, "number": number,
                                                       "url": f"https://example.org/{name}"}}}}
        if query == wt.ADD_ITEM:
            self.writes.append(query)
            self.issues[v["content"]]["item"] = v["project"]
            return {"data": {"addProjectV2ItemById": {"item": {"id": v["content"]}}}}
        return super().answer(query, v, account, kind)


class Case(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()
        self.lab = []  # what the lab check finds

    def filing(self, me="Agent A"):
        return wt.Filing(SETTINGS, me, self.hub.as_account("robot-a[bot]", "Bot"), lambda _: None,
                         lab_check=lambda text: list(self.lab))

    def new(self):
        [name] = self.hub.created
        return self.hub.issues[name]


class FilingTests(Case):
    def test_a_ticket_is_filed_complete(self):
        done = self.filing().file("widget-core", "Widgets stop drifting", BODY, "2", "agent")
        self.assertIn("widget-core#100 is filed", done)
        issue = self.new()
        self.assertEqual(issue["title"], "Widgets stop drifting")
        self.assertEqual(issue["body"], BODY + "\n\nWritten by: Agent A")
        self.assertEqual(issue["item"], "P7")
        self.assertEqual(issue["values"], {"Status": "Status:Todo", "Who": "Who:agent",
                                           "Priority": "Priority:2 Efficiency and unblocking"})

    def test_the_tickets_it_waits_for_are_marked(self):
        done = self.filing().file("widget-private", "After the others", BODY, "4", "both", f"{CORE}, {PRIVATE}")
        self.assertIn("waiting for widget-core#1, widget-private#2", done)
        self.assertEqual(self.new()["blocked_by"], [CORE, PRIVATE])

    def test_nothing_is_written_when_something_is_wrong(self):
        self.hub.issues[PRIVATE]["state"] = "CLOSED"
        for args, message in (
                (("other-repo", "t", BODY, "2", "agent"), "no repository of the Project"),
                (("widget-core", "t", BODY, "5", "agent"), "PRIORITY is a level"),
                (("widget-core", "t", BODY, "2 Efficiency", "agent"), "PRIORITY is a level"),
                (("widget-core", "t", BODY, "2", "nobody"), "no single option for 'nobody'"),
                (("widget-private", "t", BODY, "2", "agent", PRIVATE), "is closed and blocks nothing"),
                (("widget-core", "t", BODY, "2", "agent", f"{CORE},{PRIVATE}"),
                 "widget-core is public and can't wait for widget-private#2, which is private"),
                (("widget-core", "t", BODY, "2", "agent", "nonsense"), "is no ticket")):
            with self.subTest(message):
                with self.assertRaisesRegex(wn.WorkError, message):
                    self.filing().file(*args)
        self.assertEqual(self.hub.writes, [])
        self.assertEqual(self.hub.created, [])

    def test_a_project_without_the_field_files_nothing(self):
        self.hub.fields = ("Status", "Who")
        with self.assertRaisesRegex(wn.WorkError, "no field 'Priority'.*nothing was filed"):
            self.filing().file("widget-core", "t", BODY, "2", "agent")
        self.assertEqual(self.hub.writes, [])

    def test_lab_values_are_refused_in_a_public_repository_only(self):
        self.lab = ["address", "fqdn"]
        with self.assertRaisesRegex(wn.WorkError, r"widget-core is public.*\(address, fqdn\)"):
            self.filing().file("widget-core", "t", BODY, "1", "agent")
        self.assertEqual(self.hub.writes, [])
        self.assertIn("is filed", self.filing().file("widget-private", "t", BODY, "1", "agent"))

    def test_a_failure_after_the_issue_exists_says_what_is_left(self):
        self.hub.fail = lambda query: query == wt.SET_OPTION
        with self.assertRaisesRegex(wn.WorkError, r"widget-core#100 is filed \(added to the Project\), "
                                                  r"but not complete: no connection.*ask the coordinator"):
            self.filing().file("widget-core", "t", BODY, "3", "operator")


class LabCheckTests(unittest.TestCase):
    def test_only_the_kinds_are_given_never_the_values(self):
        values = mock.Mock()
        finding = mock.Mock(kind="address")
        with mock.patch("publication_check.build_values", return_value=values), \
                mock.patch("publication_check.scan_text", return_value=[finding, finding]), \
                mock.patch.object(wn, "require_live", return_value=Path("/config")):
            self.assertEqual(wt.lab_values_in("text"), ["address"])

    def test_no_lab_values_no_public_ticket(self):
        import publication_check as pc
        with mock.patch("publication_check.build_values", side_effect=pc.CheckError("a source is missing")), \
                mock.patch.object(wn, "require_live", return_value=Path("/config")):
            with self.assertRaisesRegex(wn.WorkError, "can't be checked"):
                wt.lab_values_in("text")


class CommandTests(Case):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve() / ".ticket-text"
        self.folder.mkdir()
        patch = mock.patch.object(wt, "TEXT_FOLDER", self.folder)
        patch.start()
        self.addCleanup(patch.stop)
        (self.folder / "body.md").write_text(BODY)

    def run_main(self, **values):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = wt.main(["file"], desk=lambda me: self.filing(me), identity=lambda op: "Agent A",
                           environment={f"WORK_{k}": v for k, v in values.items()})
        return code, out.getvalue(), err.getvalue()

    def test_the_command_files_from_the_text_folder(self):
        code, out, err = self.run_main(REPO="widget-core", TITLE="Widgets stop drifting",
                                       BODY_FILE=str(self.folder / "body.md"), PRIORITY="2", WHO="Agent")
        self.assertEqual(code, 0, err)
        self.assertIn("is filed", out)
        self.assertEqual(self.new()["values"]["Who"], "Who:agent")

    def test_a_long_text_fits_but_not_an_endless_one(self):
        (self.folder / "long.md").write_text("x" * (wt.TEXT_LIMIT * 3))
        (self.folder / "endless.md").write_text("x" * (wt.BODY_LIMIT + 1))
        good = dict(REPO="widget-core", TITLE="t", PRIORITY="2", WHO="agent")
        self.assertEqual(self.run_main(**good, BODY_FILE=str(self.folder / "long.md"))[0], 0)
        code, _, err = self.run_main(**good, BODY_FILE=str(self.folder / "endless.md"))
        self.assertEqual(code, 2)
        self.assertIn(f"longer than {wt.BODY_LIMIT}", err)

    def test_wrong_use_writes_nothing(self):
        body = str(self.folder / "body.md")
        for values, message in (
                ({"REPO": "widget-core", "TITLE": "t", "PRIORITY": "2", "WHO": "agent"}, "needs BODY_FILE"),
                ({"TITLE": "t", "BODY_FILE": body, "PRIORITY": "2"}, "needs REPO, WHO"),
                ({"REPO": "widget-core", "TITLE": "t", "BODY_FILE": body, "PRIORITY": "2", "WHO": "x"},
                 "WHO is agent, operator or both"),
                ({"REPO": "widget-core", "TITLE": "a\nb", "BODY_FILE": body, "PRIORITY": "2", "WHO": "agent"},
                 "one line"),
                ({"REPO": "widget-core", "TITLE": "t", "BODY_FILE": "/etc/passwd", "PRIORITY": "2", "WHO": "agent"},
                 "directly in"),
                ({"REPO": "widget-core", "TITLE": "t", "BODY_FILE": body, "PRIORITY": "2", "WHO": "agent",
                  "TICKET": CORE}, "takes no TICKET")):
            with self.subTest(message):
                code, _, err = self.run_main(**values)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        self.assertEqual(self.hub.writes, [])

    def test_make_passes_the_values_as_they_are(self):
        title = "Widgets: $(shell echo no) `id` it's 50% # y"
        with tempfile.TemporaryDirectory() as folder:
            show = Path(folder) / "show"
            show.write_text("#!/bin/sh\nprintf '%s|%s|%s|%s|%s|%s|%s' \"$2\" \"$WORK_REPO\" \"$WORK_TITLE\" "
                            "\"$WORK_BODY_FILE\" \"$WORK_PRIORITY\" \"$WORK_WHO\" \"$WORK_BY\"\n")
            show.chmod(0o755)
            result = subprocess.run(["make", "-s", "-o", "venv", "work-file", f"PYTHON={show}", "REPO=widget-core",
                                     f"TITLE={title}", "BODY_FILE=.ticket-text/b.md", "PRIORITY=2", "WHO=agent",
                                     f"BY={CORE}"], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(result.stdout, f"file|widget-core|{title}|.ticket-text/b.md|2|agent|{CORE}", result.stderr)


if __name__ == "__main__":
    unittest.main()
