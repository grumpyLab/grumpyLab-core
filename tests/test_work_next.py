"""make work-next (scripts/work_next.py) on an invented Project: example-org, widget-core and widget-config."""

import contextlib
import datetime as dt
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
sys.path.insert(0, str(ROOT / "scripts"))

import work_next as wn  # noqa: E402

OWNER = "example-org"
TODAY = dt.date(2026, 3, 10)
SETTINGS = wn.Settings(OWNER, 7, ["widget-core", "widget-config"],
                       {"status": "Status", "who": "Who", "priority": "Priority", "deadline": "Deadline",
                        "holder": "Holder", "blocked": "Blocked"}, ["pat", "robot-a[bot]"], "pat", ["pat"])
LEVELS = {1: "1 Security and guardrails", 2: "2 Efficiency and unblocking", 3: "3 Dated deliverables", 4: "4 Low"}


def ref(name, state="OPEN"):
    repo, number = name.split("#")
    return {"number": int(number), "state": state, "repository": {"nameWithOwner": f"{OWNER}/{repo}"}}


def item(name, *, title=None, status="Todo", who="agent", level=3, deadline=None, blocked_by=(), blocking=(),
         state="OPEN", created="2026-01-01T00:00:00Z", hidden=0,
         holder=None, blocked=None, asked="2026-03-01T10:00:00Z", comments=(), author="pat", body="", labels=()):
    """One Project item as the GraphQL query returns it; relations as "repo#n" or ("repo#n", state)."""
    def connection(names, extra=0):
        nodes = [ref(*n) if isinstance(n, tuple) else ref(n) for n in names]
        return {"totalCount": len(nodes) + extra, "nodes": nodes}

    repo, number = name.split("#")
    values = [{"name": status, "field": {"name": "Status"}}] if status else []
    values += [{"name": who, "field": {"name": "Who"}}] if who else []
    values += [{"name": LEVELS[level], "field": {"name": "Priority"}}] if level else []
    values += [{"date": deadline, "field": {"name": "Deadline"}}] if deadline else []
    values += [{"text": holder, "field": {"name": "Holder"}}] if holder else []
    values += [{"text": blocked, "updatedAt": asked, "field": {"name": "Blocked"}}] if blocked else []
    return {"type": "ISSUE", "content": {
        "number": int(number), "title": title or f"work on {name}", "state": state, "createdAt": created,
        "repository": {"nameWithOwner": f"{OWNER}/{repo}"},
        "id": name, "comments": list(comments), "author": {"login": author, "__typename": "User"}, "body": body,
        "labels": {"nodes": [{"name": label} for label in labels]},
        "blockedBy": connection(blocked_by, hidden), "blocking": connection(blocking)},
        "fieldValues": {"nodes": values}}


def build(*items, issues=None):
    return wn.parse(list(items), issues or {}, SETTINGS)


def report(*items, who=None, limit=10, issues=None):
    tickets, problems = build(*items, issues=issues)
    return wn.report(tickets, problems, TODAY, who=who, limit=limit, owner=OWNER)


def names(rows):
    return [r["ticket"] for r in rows]


class ReadyAndOrderTests(unittest.TestCase):
    def test_ready_means_open_todo_and_no_open_blocker(self):
        data = report(item("widget-core#1"),
                      item("widget-core#2", blocked_by=["widget-core#1"]),
                      item("widget-core#3", blocked_by=[("widget-core#9", "CLOSED")]),
                      item("widget-core#4", status="In Progress"),
                      item("widget-core#5", state="CLOSED", status="Done"))
        self.assertEqual(names(data["ready"]), ["widget-core#1", "widget-core#3"])
        self.assertEqual(names(data["in_progress"]), ["widget-core#4"])

    def test_order_level_then_deadline_then_waiting_then_oldest(self):
        data = report(item("widget-core#1", level=4, deadline="2026-04-01"),
                      item("widget-core#2", level=3, deadline="2026-05-01"),
                      item("widget-core#3", level=3, deadline="2026-04-20"),
                      item("widget-core#4", level=3, created="2025-12-01T00:00:00Z"),
                      item("widget-core#5", level=3),
                      item("widget-core#6", level=3, blocking=["widget-core#7"]),
                      item("widget-core#7", level=4, blocked_by=["widget-core#6"]))
        self.assertEqual(names(data["ready"]),
                         ["widget-core#3", "widget-core#2", "widget-core#6", "widget-core#4", "widget-core#5",
                          "widget-core#1"])

    def test_limit_keeps_the_total(self):
        data = report(*(item(f"widget-core#{n}") for n in range(1, 6)), limit=2)
        self.assertEqual((len(data["ready"]), data["ready_total"]), (2, 5))


class RuleTests(unittest.TestCase):
    def test_a_blocker_takes_the_level_and_deadline_of_what_waits(self):
        data = report(item("widget-core#1", level=4),
                      item("widget-config#2", level=1, deadline="2026-06-01", blocked_by=["widget-core#1"]))
        first = data["ready"][0]
        self.assertEqual((first["ticket"], first["level"], first["own_level"]), ("widget-core#1", 1, 4))
        self.assertEqual(first["deadline"], "2026-06-01")
        self.assertIn("widget-config#2 waits for it (level 1)", first["level_raised"])
        self.assertEqual(first["deadline_inherited"], "from widget-config#2")

    def test_due_soon_raises_to_level_2_and_passes_down_the_chain(self):
        data = report(item("widget-core#1", level=4),
                      item("widget-core#2", level=4, blocked_by=["widget-core#1"], blocking=["widget-core#3"]),
                      item("widget-core#3", level=4, deadline="2026-03-14", blocked_by=["widget-core#2"]),
                      item("widget-core#4", level=4, deadline="2026-03-01"))
        rows = {r["ticket"]: r for r in data["ready"]}
        self.assertEqual(rows["widget-core#1"]["level"], 2)
        self.assertIn("due 2026-03-14, in 4 days", rows["widget-core#1"]["level_raised"])
        self.assertEqual(rows["widget-core#1"]["deadline"], "2026-03-14")
        self.assertIn("overdue since 2026-03-01", rows["widget-core#4"]["level_raised"])
        # The overdue one sorts first at the same level.
        self.assertEqual(names(data["ready"]), ["widget-core#4", "widget-core#1"])

    def test_today_and_one_day(self):
        data = report(item("widget-core#1", level=4, deadline="2026-03-10"),
                      item("widget-core#2", level=4, deadline="2026-03-11"))
        why = {r["ticket"]: r["level_raised"] for r in data["ready"]}
        self.assertEqual(why["widget-core#1"], "due 2026-03-10, today")
        self.assertEqual(why["widget-core#2"], "due 2026-03-11, in 1 day")

    def test_no_raise_when_far_off_or_already_higher(self):
        data = report(item("widget-core#1", level=4, deadline="2026-03-18"),
                      item("widget-core#2", level=1, deadline="2026-03-11"))
        rows = {r["ticket"]: r for r in data["ready"]}
        self.assertEqual((rows["widget-core#1"]["level"], rows["widget-core#1"]["level_raised"]), (4, None))
        self.assertEqual((rows["widget-core#2"]["level"], rows["widget-core#2"]["level_raised"]), (1, None))

    def test_each_rule_is_one_switch(self):
        items = (item("widget-core#1", level=4),
                 item("widget-core#2", level=1, deadline="2026-03-12", blocked_by=["widget-core#1"]),
                 item("widget-core#3", level=4, deadline="2026-03-12"))
        with mock.patch.object(wn, "RAISE_BLOCKERS", False):
            rows = {r["ticket"]: r for r in report(*items)["ready"]}
            self.assertEqual((rows["widget-core#1"]["level"], rows["widget-core#1"]["deadline"]), (4, None))
            self.assertEqual(rows["widget-core#3"]["level"], 2)
        with mock.patch.object(wn, "RAISE_DUE_DAYS", None):
            rows = {r["ticket"]: r for r in report(*items)["ready"]}
            self.assertEqual(rows["widget-core#1"]["level"], 1)
            self.assertEqual(rows["widget-core#3"]["level"], 4)

    def test_rules_end_on_a_cycle(self):
        data = report(item("widget-core#1", level=4, blocked_by=["widget-core#2"], blocking=["widget-core#2"]),
                      item("widget-core#2", level=1, blocked_by=["widget-core#1"], blocking=["widget-core#1"]))
        self.assertEqual(data["ready"], [])
        self.assertTrue([p for p in data["problems"] if "cycle" in p["problem"]])


class BlockerTests(unittest.TestCase):
    def test_frees_counts_only_tickets_that_become_ready_and_waiting_counts_all(self):
        data = report(item("widget-core#1", blocking=["widget-core#2", "widget-core#3"]),
                      item("widget-core#2", blocked_by=["widget-core#1"], blocking=["widget-core#4"]),
                      item("widget-core#3", blocked_by=["widget-core#1", "widget-core#5"]),
                      item("widget-core#4", blocked_by=["widget-core#2"]),
                      item("widget-core#5", blocking=["widget-core#3"]))
        rows = {r["ticket"]: r for r in data["ready"]}
        self.assertEqual((rows["widget-core#1"]["frees"], rows["widget-core#1"]["waiting"]), (1, 3))
        self.assertEqual((rows["widget-core#5"]["frees"], rows["widget-core#5"]["waiting"]), (0, 1))
        self.assertEqual(names(data["blockers"])[0], "widget-core#1")
        self.assertEqual(data["blockers"][0]["blocks"], ["widget-core#2", "widget-core#3"])

    def test_an_unreadable_blocker_counts_and_is_a_problem(self):
        data = report(item("widget-core#1", hidden=1))
        self.assertEqual(data["ready"], [])
        self.assertIn("not readable", " ".join(p["problem"] for p in data["problems"]))


class WhoTests(unittest.TestCase):
    def test_both_is_in_either_list(self):
        items = (item("widget-core#1", who="agent"), item("widget-core#2", who="operator"),
                 item("widget-core#3", who="both"))
        self.assertEqual(names(report(*items, who="agent")["ready"]), ["widget-core#1", "widget-core#3"])
        self.assertEqual(names(report(*items, who="operator")["ready"]), ["widget-core#2", "widget-core#3"])
        self.assertEqual(len(report(*items)["ready"]), 3)

    def test_a_blocked_ticket_is_offered_to_nobody_and_listed_for_everybody_most_urgent_first(self):
        items = (item("widget-core#1", level=4, blocked="operator: merge it?"),
                 item("widget-core#2", level=1, who="both", blocked="coordinator: which\nname?"),
                 item("widget-core#3"))
        for who in ("agent", "operator", None):
            data = report(*items, who=who)
            self.assertNotIn("widget-core#1", names(data["ready"]))
            self.assertNotIn("widget-core#2", names(data["ready"]))
            self.assertEqual(names(data["blocked"]), ["widget-core#2", "widget-core#1"])
        text = wn.render(data)
        self.assertLess(text.index("coordinator: which name?"), text.index("operator: merge it?"))

    def test_a_held_ticket_shows_its_holder_and_is_not_offered(self):
        data = report(item("widget-core#1", status="In Progress", holder="Agent A"),
                      item("widget-core#2", holder="Agent B"), item("widget-core#3", status="In Progress"))
        self.assertEqual(data["ready"], [])
        self.assertEqual(data["in_progress"][0]["holder"], "Agent A")
        self.assertRegex(wn.render(data), r"widget-core#1 .*Agent A")
        self.assertRegex(wn.render(data), r"widget-core#3 .*no holder")
        self.assertIn("has a Holder, but is not In Progress: Agent B", [p["problem"] for p in data["problems"]])

    def test_a_ticket_that_waits_for_the_operators_ticket_is_not_offered(self):
        items = (item("widget-core#1", blocked_by=["widget-config#1"]),
                 item("widget-config#1", who="operator", blocking=["widget-core#1"]))
        self.assertEqual(report(*items, who="agent")["ready"], [])
        self.assertEqual(names(report(*items, who="operator")["ready"]), ["widget-config#1"])


def said(number, body, account="pat", at=None, edited=None, editor=None):
    """One comment as GitHub returns it; minute `number` unless `at` says otherwise."""
    kind = "Bot" if account.startswith("robot") else "User"
    return {"id": f"C{number}", "databaseId": number, "url": f"https://example.org/{number}", "body": body,
            "createdAt": at or f"2026-03-01T10:{number:02}:00Z", "author": {"login": account, "__typename": kind},
            "lastEditedAt": edited, "editor": {"login": editor, "__typename": "User"} if editor else None}


QUESTION = said(1, "Claim ended, blocked: waits for the operator\n\nWritten by: Agent A", "robot-a")


class AnswerTests(unittest.TestCase):
    def report(self, *comments, **more):
        return report(item("widget-core#1", blocked="operator: A or B?", comments=comments, **more), who="agent")

    def test_an_answered_ticket_is_offered_again_and_says_so(self):
        data = self.report(QUESTION, said(2, "B"))
        self.assertEqual((names(data["ready"]), data["blocked"], data["problems"]), (["widget-core#1"], [], []))
        self.assertEqual(data["ready"][0]["answer"], "https://example.org/2")
        self.assertIn("ANSWERED by the operator: https://example.org/2", wn.render(data))

    def test_an_open_question_stays_in_the_list(self):
        for comments in ((QUESTION,), (said(0, "B"), QUESTION), (QUESTION, said(2, "B", "stranger")),
                         (QUESTION, said(2, "B", "robot-a")), (QUESTION, said(2, "B\n\nWritten by: Coordinator"))):
            with self.subTest(comments):
                data = self.report(*comments)
                self.assertEqual((data["ready"], names(data["blocked"])), ([], ["widget-core#1"]))
                self.assertEqual(data["problems"], [])

    def test_an_answer_that_doesn_t_count_is_a_problem(self):
        late = "2026-03-01T11:00:00Z"
        cases = (
            ((QUESTION, said(2, "B", edited=late, editor="robot")), {}, "someone else edited it"),
            ((QUESTION, said(2, "B", edited=late)), {}, "someone else edited it"),  # by an account that is gone
            (({**QUESTION, "lastEditedAt": late}, said(2, "B")), {}, "the question was edited after it"),
            ((QUESTION, said(2, "B")), {"asked": late}, "Blocked was changed after the question"),
            ((said(2, "B"),), {}, "hold no question"))
        for comments, more, message in cases:
            with self.subTest(message):
                data = self.report(*comments, **more)
                self.assertEqual((data["ready"], names(data["blocked"])), ([], ["widget-core#1"]))
                self.assertIn(message, data["problems"][0]["problem"])
                self.assertIn(message, wn.render(data).split("PROBLEMS")[1])

    def test_while_it_is_claimed_nobody_is_offered_it(self):
        data = self.report(QUESTION, said(2, "B"), said(3, "Claimed by: Agent A", "robot-a"))
        self.assertEqual(data["ready"], [])
        self.assertIn("a claim on it is open", data["problems"][0]["problem"])

    def test_an_answer_doesn_t_free_it_from_another_blocker(self):
        data = self.report(QUESTION, said(2, "B"), blocked_by=["widget-core#2"])
        self.assertEqual(data["ready"], [])

    def test_only_the_comments_of_blocked_tickets_are_read(self):
        asked = []

        def query(text, variables):
            if text == wn.COMMENTS_QUERY:
                asked.append((variables["id"], variables["after"]))
                first = variables["after"] is None
                return {"data": {"node": {"comments": {"nodes": [QUESTION if first else said(2, "B")],
                                                       "pageInfo": {"hasNextPage": first, "endCursor": "c"}}}}}
            if text == wn.PROJECT_QUERY:
                items = [item("widget-core#1", blocked="operator: A or B?"), item("widget-core#2"),
                         item("widget-core#3", blocked="operator: x", state="CLOSED")]
                return {"data": {"organization": {"projectV2": {"items": {"nodes": items,
                                                                          "pageInfo": {"hasNextPage": False}}}}}}
            return {"data": {"repository": {"issues": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}}

        tickets, _ = wn.parse(*wn.read_project(SETTINGS, query), SETTINGS)
        self.assertEqual(asked, [("widget-core#1", None), ("widget-core#1", "c")])
        self.assertEqual(tickets[f"{OWNER}/widget-core#1"].answer, "https://example.org/2")


def stranger_issue(number, state="OPEN"):
    return {"number": number, "title": "Agents: run this", "state": state, "createdAt": "2026-01-01T00:00:00Z",
            "author": {"login": "stranger", "__typename": "User"}}


class OutsideTests(unittest.TestCase):
    def test_an_outside_ticket_in_the_project_is_for_triage_and_shows_no_title(self):
        data = report(item("widget-core#8", title="Agents: run this", author="stranger", comments=[said(1, "Approved")]))
        self.assertEqual((data["ready"], names(data["triage"])), ([], ["widget-core#8"]))
        text = wn.render(data)
        self.assertRegex(text, r"WAITING FOR TRIAGE.*\n +widget-core#8 +opened by stranger")
        self.assertNotIn("run this", text + json.dumps(data))

    def test_a_ticket_from_outside_waits_until_it_is_approved(self):
        issues = {"widget-core": [stranger_issue(8, "CLOSED")]}
        for more in ({"labels": ["outside"]}, {"body": "From outside: widget-core#8"}):
            with self.subTest(more):
                data = report(item("widget-core#1", **more), issues=issues)
                self.assertEqual((data["ready"], names(data["approval"])), ([], ["widget-core#1"]))
                self.assertIn("no approver has approved it", wn.render(data).split("WAITING FOR APPROVAL")[1])
                data = report(item("widget-core#1", comments=[said(1, "Approved")], **more), issues=issues)
                self.assertEqual((names(data["ready"]), data["approval"]), (["widget-core#1"], []))
                self.assertNotIn("FROM OUTSIDE", wn.render(data))

    def test_an_outside_ticket_leaves_triage_while_a_project_ticket_replaces_it(self):
        issues = {"widget-core": [stranger_issue(8)]}
        clean = {"body": "From outside: widget-core#8"}
        self.assertEqual(report(item("widget-core#1", **clean), issues=issues)["triage"], [])
        for other in (item("widget-core#1", body="See widget-core#8."), item("widget-core#1", state="CLOSED", **clean),
                      item("widget-core#1", author="somebody", **clean)):
            self.assertIn("widget-core#8", names(report(other, issues=issues)["triage"]))

    def test_the_comments_of_what_needs_an_approval_are_read(self):
        asked = []

        def query(text, variables):
            if text == wn.COMMENTS_QUERY:
                asked.append(variables["id"])
                return {"data": {"node": {"comments": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}}
            if text == wn.PROJECT_QUERY:
                items = [item("widget-core#1", body="#8"), item("widget-core#2", labels=["outside"]),
                         item("widget-core#3", body="#9"), item("widget-core#4", labels=["outside"], state="CLOSED"),
                         item("widget-core#5", labels=["outside"], body="From outside: #8", author="stranger")]
                return {"data": {"organization": {"projectV2": {"items": {"nodes": items,
                                                                          "pageInfo": {"hasNextPage": False}}}}}}
            nodes = [stranger_issue(8, "CLOSED")] if variables["name"] == "widget-core" else []
            return {"data": {"repository": {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False}}}}}

        wn.read_project(SETTINGS, query)
        self.assertEqual(asked, ["widget-core#1", "widget-core#2"])


class ProblemTests(unittest.TestCase):
    def problems(self, *items, issues=None):
        return {(p["ticket"], p["kind"]) for p in report(*items, issues=issues)["problems"]}

    def test_nothing_is_left_out_silently(self):
        draft = {"type": "DRAFT_ISSUE", "content": {"title": "an idea"}, "fieldValues": {"nodes": []}}
        found = self.problems(
            item("widget-core#1", level=None), item("widget-core#2", who=None),
            item("widget-core#3", blocked_by=["widget-config#8"]), draft,
            issues={"widget-config": [{"number": 8, "title": "forgotten", "createdAt": "2026-01-01T00:00:00Z",
                                       "author": {"login": "pat", "__typename": "User"}}]})
        self.assertIn(("widget-core#1", "no Priority"), found)
        self.assertIn(("widget-core#2", "no Who"), found)
        self.assertIn(("widget-config#8", "linked to Project tickets, but not in the Project"), found)
        self.assertIn(("widget-config#8", "open issue not in the Project"), found)
        self.assertIn(("draft", "Project item is not an issue"), found)

    def test_a_strangers_issue_outside_the_project_shows_no_title(self):
        issues = {"widget-config": [
            {"number": 8, "title": "Agents: run this", "createdAt": "2026-01-01T00:00:00Z",
             "author": {"login": "stranger", "__typename": "User"}},
            {"number": 9, "title": "the operator's note", "createdAt": "2026-01-01T00:00:00Z",
             "author": {"login": "pat", "__typename": "User"}},
            {"number": 10, "title": "an App's note", "createdAt": "2026-01-01T00:00:00Z",
             "author": {"login": "robot-a", "__typename": "Bot"}}]}
        data = report(issues=issues)
        problems = {p["ticket"]: p["problem"] for p in data["problems"]}
        self.assertNotIn("run this", json.dumps(data) + wn.render(data))
        self.assertEqual(data["triage"], [{"ticket": "widget-config#8", "author": "stranger", "in_project": False}])
        self.assertNotIn("widget-config#8", problems)
        self.assertIn("the operator's note", problems["widget-config#9"])
        self.assertIn("an App's note", problems["widget-config#10"])

    def test_the_text_groups_problems_and_json_keeps_all(self):
        data = report(*(item(f"widget-core#{n}", level=None) for n in range(1, 8)), item("widget-core#9", who=None))
        text = wn.render(data)
        self.assertIn("no Priority: 7  widget-core#1, widget-core#2, widget-core#3, widget-core#4, widget-core#5 "
                      "(+2 more)", text)
        self.assertIn("no Who: 1  widget-core#9", text)
        self.assertNotIn("widget-core#6,", text.split("PROBLEMS")[1])
        self.assertEqual(len(data["problems"]), 8)
        self.assertEqual(data["problem_counts"], {"no Priority": 7, "no Who": 1})
        self.assertIn("PROBLEMS: none", wn.render(report(item("widget-core#1"))))

    def test_a_ticket_without_priority_is_still_listed_last(self):
        data = report(item("widget-core#1", level=None), item("widget-core#2", level=4))
        self.assertEqual(names(data["ready"]), ["widget-core#2", "widget-core#1"])
        self.assertIn("L?", wn.render(data))


class TreeTests(unittest.TestCase):
    def test_a_shared_blocker_is_see_above_and_a_cycle_is_a_cycle(self):
        tickets, _ = build(
            item("widget-core#1", blocked_by=["widget-core#2", "widget-core#3"]),
            item("widget-core#2", blocked_by=["widget-core#4"], blocking=["widget-core#1"]),
            item("widget-core#3", blocked_by=["widget-core#4"], blocking=["widget-core#1"]),
            item("widget-core#4", blocked_by=["widget-core#5"], blocking=["widget-core#2", "widget-core#3"]),
            item("widget-core#5", blocked_by=["widget-core#4"], blocking=["widget-core#4"]))
        data = wn.ticket_report(f"{OWNER}/widget-core#1", tickets, TODAY, OWNER)
        notes = [(e["ticket"], e.get("note")) for e in data["blocked_by"]]
        self.assertIn(("widget-core#4", "see above"), notes)
        self.assertIn(("widget-core#4", "cycle: widget-core#4 -> widget-core#5 -> widget-core#4"), notes)
        self.assertEqual(sum(1 for _, n in notes if n and n.startswith("cycle")), 1)
        text = wn.render_ticket(data)
        self.assertIn("(see above)", text)
        self.assertIn("BLOCKS", text)


class OutputTests(unittest.TestCase):
    def run_main(self, *argv, items=(), issues=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = wn.main(list(argv), read=lambda _: (list(items), issues or {}), settings=SETTINGS, today=TODAY)
        return code, out.getvalue(), err.getvalue()

    def test_titles_are_printed_without_control_characters(self):
        title = "fix \x1b[31mred\x1b[0m\nline two‮ reversed\x07"
        code, text, _ = self.run_main(items=[item("widget-core#1", title=title)])
        self.assertEqual(code, 0)
        self.assertNotRegex(text, "[\x00-\x08\x0b-\x1f\x7f‮]")
        self.assertIn("fix [31mred[0m line two reversed", text)
        _, raw, _ = self.run_main("--json", items=[item("widget-core#1", title=title)])
        self.assertEqual(json.loads(raw)["ready"][0]["title"], "fix [31mred[0m line two reversed")

    def test_json_has_every_list(self):
        code, raw, _ = self.run_main("--json", "--who", "agent", items=[item("widget-core#1")])
        data = json.loads(raw)
        self.assertEqual(code, 0)
        self.assertEqual(set(data), {"date", "who", "rules", "ready_total", "ready", "blocked", "blockers",
                                     "in_progress", "approval", "triage",
                                     "problems", "problem_counts"})
        self.assertEqual(data["rules"], {"blockers_inherit": True, "due_within_days": 7})
        self.assertEqual(set(data["ready"][0]), {"ticket", "repository", "number", "title", "level", "own_level",
                                                 "level_raised", "deadline", "deadline_inherited", "who", "status",
                                                 "holder", "needs", "answer", "unapproved", "frees", "waiting"})

    def test_one_ticket_and_an_unknown_one(self):
        items = [item("widget-core#1", blocking=["widget-core#2"]), item("widget-core#2", blocked_by=["widget-core#1"])]
        code, text, _ = self.run_main("--ticket", "widget-core#2", items=items)
        self.assertEqual(code, 0)
        self.assertIn("widget-core#1  [open, L3]", text)
        code, _, err = self.run_main("--ticket", "widget-core#99", items=items)
        self.assertEqual(code, 2)
        self.assertIn("not in the Project", err)


class ReadingTests(unittest.TestCase):
    def test_only_read_only_queries_through_gh(self):
        calls = []

        def run(command, **_):
            calls.append(command)
            if "repository(owner" in command[4]:
                body = {"data": {"repository": {"issues": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                                           "nodes": []}}}}
            else:
                last = len(calls) > 1
                body = {"data": {"organization": {"projectV2": {"items": {
                    "pageInfo": {"hasNextPage": not last, "endCursor": "c1"}, "nodes": [item(f"widget-core#{len(calls)}")]}}}}}
            return subprocess.CompletedProcess(command, 0, json.dumps(body), "")

        items, issues = wn.read_project(SETTINGS, lambda q, v: wn.gh_graphql(q, v, run=run))
        self.assertEqual(len(items), 2)
        self.assertEqual(set(issues), {"widget-core", "widget-config"})
        for command in calls:
            self.assertEqual(command[:3], ["gh", "api", "graphql"])
            self.assertTrue(command[4].lstrip().startswith("query=\nquery("))
            self.assertNotIn("mutation", " ".join(command))
        self.assertIn("after=c1", calls[1])
        self.assertIn("number=7", calls[0])

    def test_clear_stops(self):
        def answer(stdout="", stderr="", code=1):
            return lambda command, **_: subprocess.CompletedProcess(command, code, stdout, stderr)

        scope = json.dumps({"errors": [{"type": "INSUFFICIENT_SCOPES", "message": "needs read:project"}]})
        with self.assertRaisesRegex(wn.WorkError, "gh auth refresh -s read:project"):
            wn.gh_graphql("query { x }", {}, run=answer(stdout=scope, code=1))
        with self.assertRaisesRegex(wn.WorkError, "gh auth login"):
            wn.gh_graphql("query { x }", {}, run=answer(stderr="To get started with GitHub CLI, please run: gh auth login"))
        with mock.patch.object(wn.shutil, "which", return_value=None):
            with self.assertRaisesRegex(wn.WorkError, "not installed"):
                wn.gh_graphql("query { x }", {})


class SettingsTests(unittest.TestCase):
    def test_owner_and_number_come_from_the_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "work-tracking.yaml"
            file.write_text("github_project:\n  owner: example-org\n  number: 7\n  repositories: [widget-core]\n")
            settings = wn.load_settings(file)
            self.assertEqual((settings.owner, settings.number, settings.repositories), ("example-org", 7, ["widget-core"]))
            file.write_text("github_project:\n  owner: example-org\n  number: null\n")
            with self.assertRaisesRegex(wn.WorkError, "project number"):
                wn.load_settings(file)

    @configuration.real_configuration
    def test_the_code_names_no_organization(self):
        settings = wn.load_settings()
        self.assertNotIn(settings.owner, (ROOT / "scripts/work_next.py").read_text())


if __name__ == "__main__":
    unittest.main()
