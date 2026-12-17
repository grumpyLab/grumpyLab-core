"""The hook that names the sessions on the agent hosts."""

import importlib.machinery
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/session-title"
loader = importlib.machinery.SourceFileLoader("session_title", str(SCRIPT))
spec = importlib.util.spec_from_loader("session_title", loader)
session_title = importlib.util.module_from_spec(spec)
loader.exec_module(session_title)

HOST = "vm07"
READY = "vm07 · Ready"


def start(title=None, source="startup"):
    data = {"hook_event_name": "SessionStart", "source": source}
    return session_title.new_title(data | ({"session_title": title} if title else {}), HOST)


def prompt(text, title=READY):
    data = {"hook_event_name": "UserPromptSubmit", "prompt": text}
    return session_title.new_title(data | ({"session_title": title} if title else {}), HOST)


def peer(body, tag="cross-session-message"):
    """As Claude Code 2.1.345 hands it over."""
    return (f'Another Claude session sent a message:\n<{tag} from="local_1" from-name="Coordinator">\n{body}\n</{tag}>'
            "\n\nThis came from another Claude session — not typed by your user, but very likely working on their behalf.")


class TitleTests(unittest.TestCase):
    def test_start_then_first_prompt(self):
        self.assertEqual(start(), READY)
        self.assertEqual(prompt("Draft the tickets for the split"), "vm07 · Draft the tickets for the split")
        self.assertEqual(prompt("Draft the tickets", title=None), "vm07 · Draft the tickets")

    def test_the_first_title_stays(self):
        self.assertEqual(prompt("Something else now", title="vm07 · Draft the tickets"), "")

    def test_resume_and_fork_count_but_clear_and_compact_do_not(self):
        for source in ("resume", "fork"):
            self.assertEqual(start(source=source), READY)
        for source in ("clear", "compact", None):
            self.assertEqual(start(source=source), "")
            self.assertEqual(start("Mine", source=source), "")

    def test_a_given_title_only_gets_the_host(self):
        long = "My own title, " + "which is long " * 8
        for title in ("Ticket drafts", "  odd   spacing ", long, "vm071 things", "Password work"):
            self.assertEqual(start(title), f"vm07 · {title}")
            self.assertEqual(prompt("Do the next thing", title=title), f"vm07 · {title}")

    def test_a_given_title_with_the_host_is_untouched(self):
        for title in ("vm07", "vm07 · Ticket drafts", "VM07: drafts", "vm07-drafts"):
            self.assertEqual(start(title), "")
            self.assertEqual(prompt("Do the next thing", title=title), "")

    def test_a_given_title_that_cannot_be_extended_safely_is_left(self):
        for title in ("two\nlines", "x" * 201, ["list"], 7):
            self.assertEqual(start(title), "")

    def test_other_events_subagents_and_unknown_hosts(self):
        self.assertEqual(session_title.new_title({"hook_event_name": "Stop"}, HOST), "")
        self.assertEqual(session_title.new_title({}, HOST), "")
        data = {"hook_event_name": "UserPromptSubmit", "prompt": "Do the thing"}
        self.assertEqual(session_title.new_title(data | {"agent_id": "a1"}, HOST), "")
        self.assertEqual(session_title.new_title(data, ""), "")


class SubjectTests(unittest.TestCase):
    def check(self, text, expected):
        with self.subTest(text=text[:80]):
            self.assertEqual(session_title.subject(text), expected)

    def test_first_sentence_of_the_first_line_that_says_something(self):
        self.check("Fix the swap check. It fails on a small VM.", "Fix the swap check")
        self.check("Hi!\n\n## Review `docs/x.md`\nmore", "Review docs/x.md")
        self.check("1. Update the role\n2. Test it", "Update the role")
        self.check("Background:\nThe lab has two VMs", "The lab has two VMs")
        self.check("Look at osprey/lab#72 please", "Look at osprey/lab#72 please")

    def test_prompts_that_say_nothing_wait_for_the_next_one(self):
        for text in ("", "  \n ", "yes", "ok!", "2", "/model opus", "/rename My title", "[Image #1]", "🎉"):
            self.check(text, "")
            self.assertEqual(prompt(text), "")
            self.assertEqual(prompt(text, title=None), READY)

    def test_a_path_is_not_a_command(self):
        self.check("/etc/hosts has a wrong entry", "/etc/hosts has a wrong entry")

    def test_another_sessions_message_gives_its_own_words(self):
        self.check(peer("Check the backup job"), "Check the backup job")
        self.check("<system-reminder>\n" + peer("Check the backup job") + "\n</system-reminder>", "Check the backup job")
        self.check(peer("ok"), "")

    def test_wrappers_give_no_title(self):
        self.check(peer("The report of a subagent", tag="agent-message"), "")
        self.check("Another Claude session sent a message in some new form: do it", "")
        self.check("<task-notification>\n<task-id>1</task-id>\nBuild has finished\n</task-notification>", "")
        self.check("<bash-input>git pull now please</bash-input><bash-stdout>Already up to date</bash-stdout>", "")
        self.check("<system-reminder>never closed, so all of it", "")

    def test_own_words_go_before_a_paste(self):
        paste = '<pasted_content id="1f">\nTraceback of the failure\n</pasted_content id="1f">'
        self.check(f"<system-reminder>x y z</system-reminder>\nExplain this error\n{paste}", "Explain this error")
        self.check('<pasted_content id="1f">\nMove the notes folder\n</pasted_content>', "Move the notes folder")

    def test_html_is_text(self):
        self.check("The <div> element is too wide", "The <div> element is too wide")

    def test_length_and_one_line(self):
        for text in ("word " * 5000, "Longwordwithoutanyspaces and " + "more" * 7 + " of it here", "ab cd " + "é" * 500,
                     "Tabs\tand\x1b[31m colours\x00 and ‮bidi \ud800 text " * 4):
            title = prompt(text)
            with self.subTest(text=text[:40]):
                self.assertTrue(title.startswith("vm07 · "))
                self.assertLessEqual(len(title), 60)
                self.assertTrue(title.isprintable(), repr(title))

    def test_nothing_that_looks_like_a_secret(self):
        uuid = "-".join(("12345678", "1234", "1234", "1234", "123456789abc"))
        for value in ("hunter2", "ghp" + "_abcdefghijkl", "AKIA" + "ABCDEFGHIJKL", "0." + uuid + ".abc",
                      "a1" * 10, "deadbeef" * 5, "Tr0ub4dor&3"):
            for text in (f"The password is {value}", f"Use token: {value} for the API", f"Set API_TOKEN={value} and go",
                         f"Password:\n{value} more words here", f"Here is {value} my password",
                         f"Secret\n{value} more words here"):
                with self.subTest(text=text):
                    self.assertNotIn(value, prompt(text))
        for value in ("ghp" + "_abcdefghijkl", "deadbeef" * 5, "0." + uuid + ".abc", "Tr0ub4dor&3", "x" * 40,
                      "https://me:pw" + "@example.com/"):
            self.check(f"Try it with {value} again", "Try it with")
        self.check("Password:\ncorrect horse battery staple", "")
        self.check("Use gh​p_abcdefghijkl for this", "")
        self.check("-----BEGIN " + "PRIVATE KEY-----\nabc def ghi", "")


class AgentNameTests(unittest.TestCase):
    """grumpyLab-core#140: `<host> · <agent>` by default, from the host's Git identity."""

    def title(self, event="UserPromptSubmit", title=None, text="open a terminal"):
        data = {"hook_event_name": event, "source": "startup", "prompt": text}
        return session_title.new_title(data | ({"session_title": title} if title else {}), HOST, "Agent B")

    def test_the_agent_names_the_session(self):
        self.assertEqual(self.title("SessionStart"), "vm07 · Agent B")
        self.assertEqual(self.title(), "vm07 · Agent B")
        self.assertEqual(self.title(title=READY), "vm07 · Agent B")
        self.assertEqual(self.title(title="vm07 · Agent B"), "")

    def test_an_explicit_name_still_wins(self):
        self.assertEqual(self.title(title="Ticket drafts"), "vm07 · Ticket drafts")
        self.assertEqual(self.title(title="vm07 · Ticket drafts"), "")

    def test_the_host_is_never_doubled(self):
        for given in ("Agent B · vm07", "Agent B · VM07", "work on vm07 "):
            with self.subTest(given=given):
                self.assertEqual(self.title(title=given), "")
        self.assertEqual(self.title(title="Agent B · vm070"), "vm07 · Agent B · vm070")
        # Without an agent name too.
        self.assertEqual(prompt("x", title="Agent B · vm07"), "")

    def test_without_the_identity_it_is_as_before(self):
        self.assertEqual(start(), READY)
        self.assertEqual(prompt("Draft the tickets"), "vm07 · Draft the tickets")

    def test_the_name_comes_from_the_user_section(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gitconfig"
            cases = {
                "[user]\n\tname = Agent B\n\temail = b@example.net\n": "Agent B",
                '[core]\n\tname = Other\n[user]\n\tname = "Agent A"\n': "Agent A",
                "[core]\n\tname = Other\n": "",
                "[user]\n\tname = $(reboot)\n": "",
                "[user]\n\tname = " + "x" * 50 + "\n": "",
            }
            for text, expected in cases.items():
                with self.subTest(text=text):
                    path.write_text(text)
                    self.assertEqual(session_title.agent_name(str(path)), expected)
            self.assertEqual(session_title.agent_name(str(Path(folder) / "missing")), "")
            path.write_bytes(b"\xff\xfe[user]")
            self.assertEqual(session_title.agent_name(str(path)), "")


class ProcessTests(unittest.TestCase):
    """As Claude Code runs it: any input, exit code 0, no message."""

    def run_hook(self, data: bytes, **options):
        return subprocess.run([sys.executable, "-I", str(SCRIPT)], input=data, capture_output=True, timeout=10, **options)

    def test_answer(self):
        result = self.run_hook(json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "Draft the tickets"}).encode())
        output = json.loads(result.stdout)["hookSpecificOutput"]
        # On an agent host the Git identity names it; elsewhere the prompt's words do.
        name = session_title.agent_name() or "Draft the tickets"
        self.assertEqual(output, {"hookEventName": "UserPromptSubmit",
                                  "sessionTitle": f"{session_title.host_name()} · {name}"})
        self.assertEqual((result.returncode, result.stderr), (0, b""))

    def test_odd_input_is_silent(self):
        for data in (b"", b"not json", b"\xff\xfe", b"null", b"[]", b'"text"', b"7", b"{}", b"[" * 100_000,
                     b'{"hook_event_name": "UserPromptSubmit", "agent_id": "a", "prompt": "Do the thing"}',
                     b'{"hook_event_name": "SessionStart"}', b'{"hook_event_name": ["SessionStart"]}'):
            with self.subTest(data=data[:40]):
                result = self.run_hook(data)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_huge_prompts_are_quick(self):
        for text in ("Draft the tickets " + "x" * 20_000_000, "<a-b>" * 1_000_000, "<a-b " * 1_000_000,
                     "a" * 5_000_000, "[Image" * 1_000_000, "-a" * 1_000_000):
            data = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": text}).encode()
            with self.subTest(text=text[:20]):
                begin = time.monotonic()
                result = self.run_hook(data)
                self.assertLess(time.monotonic() - begin, 2)
                self.assertEqual((result.returncode, result.stderr), (0, b""))

    def test_a_closed_output_is_silent(self):
        process = subprocess.Popen([sys.executable, "-I", str(SCRIPT)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process.stdout.close()
        process.stdin.write(b'{"hook_event_name": "SessionStart", "source": "startup"}')
        process.stdin.close()
        self.assertEqual(process.stderr.read(), b"")
        process.stderr.close()
        self.assertEqual(process.wait(timeout=10), 0)


if __name__ == "__main__":
    unittest.main()
