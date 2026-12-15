"""scripts/loop-metrics.py counts the two loops from invented records and a fake GitHub API."""

import importlib.machinery
import importlib.util
import contextlib
import datetime as dt
import io
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load():
    path = ROOT / "scripts/loop-metrics.py"
    loader = importlib.machinery.SourceFileLoader("loop_metrics", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


metrics = load()
SINCE, UNTIL = dt.date(2026, 1, 5), dt.date(2026, 1, 11)
SECRET = "invented-secret-text-that-must-never-show"


def at(minute: int, day: int = 5) -> str:
    return (dt.datetime(2026, 1, day, 9, 0, tzinfo=dt.timezone.utc) + dt.timedelta(minutes=minute)).isoformat()


def operator(minute, text=SECRET, day=5):
    return {"type": "user", "timestamp": at(minute, day), "origin": {"kind": "human"},
            "message": {"role": "user", "content": text}}


def peer(minute):
    return {"type": "user", "timestamp": at(minute), "origin": {"kind": "peer", "from": "x"},
            "message": {"role": "user", "content": SECRET}}


def say(minute, text):
    return {"type": "assistant", "timestamp": at(minute),
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def call(minute, ident, name="Bash", command=""):
    return {"type": "assistant", "timestamp": at(minute),
            "message": {"role": "assistant", "content": [{"type": "tool_use", "id": ident, "name": name,
                                                          "input": {"command": command, "file_path": SECRET}}]}}


def result(minute, ident, decision=None, denial=None):
    entry = {"type": "user", "timestamp": at(minute),
             "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": ident,
                                                      "content": SECRET}]}}
    if decision:
        entry["permissionDecision"] = decision
    if denial:
        entry["toolDenialKind"] = denial
    return entry


ACCEPT = {"decision": "accept", "source": "config"}


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def record(self, entries, name="one"):
        project = self.folder / "project"
        project.mkdir(exist_ok=True)
        (project / f"{name}.jsonl").write_text("".join(json.dumps(entry) + "\n" for entry in entries) + "not json\n")

    def run_sessions(self):
        return metrics.session_metrics(self.folder, SINCE, UNTIL)

    def test_stretches_rounds_and_stops(self):
        self.record([
            operator(0),
            call(1, "a", "Edit"), result(2, "a", ACCEPT),
            call(3, "b", "Bash", "scripts/toolbox make check"), result(10, "b", ACCEPT),
            call(11, "c", "Bash", "scripts/toolbox make check"), result(15, "c", ACCEPT),  # no edit: not a build round
            call(16, "d", "Bash", "git push"), result(46, "d", {"decision": "accept", "source": "user_temporary"}),
            call(47, "e", "Bash", "cat x"), result(47, "e", {"decision": "reject", "source": "hook"}),
            peer(48),
            say(50, "Shall I go on?"),
            operator(110),
            call(111, "f", "Write"), result(112, "f", ACCEPT),
            call(113, "g", "Bash", "python3 scripts/run-tests.py"), result(120, "g", ACCEPT),
            say(121, "Done."),
            operator(181),
        ])
        out = self.run_sessions()
        self.assertEqual(out["sessions"], 1)
        self.assertEqual(out["messages"]["operator"], 3)
        self.assertEqual(out["messages"]["peer"], 1)
        self.assertEqual(out["stretches"], 3)
        self.assertEqual(out["tool_calls_per_stretch"]["count"], 3)
        self.assertEqual(out["stops"]["prompt"], {"count": 1, "minutes_waited": {"count": 1, "median": 30.0, "p90": 30.0}})
        self.assertEqual(out["stops"]["refused"]["count"], 1)
        self.assertEqual(out["stops"]["question"]["minutes_waited"]["median"], 60.0)
        self.assertEqual(out["stops"]["report"]["minutes_waited"]["median"], 60.0)
        rounds = metrics.Session()
        for entry in [operator(0), call(1, "a", "Edit"), call(2, "b", "Bash", "make check"),
                      call(3, "c", "Bash", "make check")]:
            rounds.add(entry)
        rounds.finish()
        self.assertEqual((rounds.stretches[0]["test_rounds"], rounds.stretches[0]["build_rounds"]), (2, 1))

    def test_rule_denials_count_as_refusals(self):
        self.record([operator(0), call(1, "a"), result(1, "a", denial="permission-rule"), say(2, "ok")])
        self.assertEqual(self.run_sessions()["stops"]["refused"]["count"], 1)

    def test_only_the_period_counts(self):
        self.record([operator(0, day=4), operator(5, day=12)])
        self.assertEqual(self.run_sessions()["sessions"], 0)

    def test_no_text_command_or_path_in_the_output(self):
        self.record([operator(0, text=SECRET), call(1, "a", "Bash", f"echo {SECRET}"), result(2, "a", ACCEPT),
                     say(3, SECRET + "?"), operator(4)])
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = metrics.main(["sessions", str(self.folder), "--since", "2026-01-05", "--until", "2026-01-11"])
        self.assertEqual(code, 0)
        self.assertNotIn(SECRET, stdout.getvalue())
        self.assertNotIn(str(self.folder), stdout.getvalue())
        self.assertEqual(json.loads(stdout.getvalue())["sessions"], 1)

    def test_older_records_without_origin(self):
        entry = operator(0)
        del entry["origin"]
        meta = {**operator(1, text="<command-name>x</command-name>")}
        del meta["origin"]
        self.record([entry, meta, say(2, "x"), {**operator(3), "isMeta": True}])
        out = self.run_sessions()
        self.assertEqual(out["messages"]["operator"], 1)
        self.assertEqual(out["messages"]["notice"], 1)

    def test_a_missing_folder_is_an_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            code = metrics.main(["sessions", str(self.folder / "none"), "--since", "2026-01-05", "--until", "2026-01-11"])
        self.assertEqual(code, 1)


class PullRequestTests(unittest.TestCase):
    def api(self, path, select=".[]"):
        self.paths.append(path)
        if path.startswith("repos/o/r/pulls?"):
            return [
                {"number": 1, "created_at": at(60), "merged_at": at(180), "head": {"ref": "a"}},
                {"number": 2, "created_at": at(0, day=6), "merged_at": None, "head": {"ref": "b"}},
                {"number": 3, "created_at": at(0, day=20), "merged_at": None, "head": {"ref": "c"}},
            ]
        if path == "repos/o/r/pulls/1/commits?per_page=100":
            return [{"commit": {"author": {"date": at(0)}}}, {"commit": {"author": {"date": at(30)}}}]
        if path == "repos/o/r/pulls/2/commits?per_page=100":
            return [{"commit": {"author": {"date": at(0, day=6)}}}]
        if "actions/runs" in path:
            self.assertEqual(select, ".workflow_runs[]")
            return [{}, {}] if "branch=a" in path else [{}]
        raise AssertionError(path)

    def test_timing_and_counts(self):
        self.paths = []
        out = metrics.pr_metrics("o/r", SINCE, UNTIL, api=self.api)
        self.assertEqual((out["pull_requests"], out["merged"]), (2, 1))
        self.assertEqual(out["minutes_first_commit_to_open"]["median"], 30.0)
        self.assertEqual(out["minutes_open_to_merge"], {"count": 1, "median": 120.0, "p90": 120.0})
        self.assertEqual(out["commits_per_pr"]["median"], 1.5)
        self.assertEqual(out["ci_runs_per_pr"]["median"], 1.5)
        self.assertFalse(any("pulls/3/" in path for path in self.paths), "outside the period")
        self.assertNotIn('"a"', json.dumps(out))


if __name__ == "__main__":
    unittest.main()
