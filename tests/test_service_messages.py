"""One message when a service of ours fails, and one when it works again (core#449); never a mailbox full of them (core#489)."""

from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "orchestration/ansible/roles/service_messages"
UNIT = "playbook-runner-image"


class Program(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.tmp / "state"
        self.folder.mkdir()
        self.mails = self.tmp / "mails"
        self.mails.mkdir()
        self.mail_program(works=True)

    def mail_program(self, works):
        fake = self.tmp / "mail-program"
        fake.write_text(f'#!/bin/bash\n[ "$*" = "-i root" ] || exit 9\ncat > "{self.mails}/$(date +%s%N)"\n' if works else "#!/bin/bash\ncat > /dev/null\nexit 75\n")
        fake.chmod(0o755)

    def tell(self, what, unit=UNIT, **settings):
        return subprocess.run(["bash", str(ROLE / "files/service-message"), what, unit], capture_output=True, text=True,
                              env={"PATH": "/usr/bin:/bin", "SERVICE_MESSAGES_FOLDER": str(self.folder), "SERVICE_MESSAGES_SENDMAIL": str(self.tmp / "mail-program"),
                                   "SERVICE_MESSAGES_FAULTS": str(self.tmp / "faults"), **settings})

    def pause_is_over(self, unit=UNIT):
        """The end of the last outage, thirteen hours earlier than it was."""
        quiet = self.folder / f"{unit}:quiet"
        ended, times = quiet.read_text().split()
        quiet.write_text(f"{int(ended) - 13 * 3600} {times}\n")

    def subjects(self):
        return [next(line for line in mail.read_text().splitlines() if line.startswith("Subject: ")).split("] ")[1] for mail in sorted(self.mails.iterdir())]

    def test_one_message_for_an_outage_and_one_for_its_end(self):
        for what, subjects in (("recovered", []), ("failed", [f"{UNIT} fails"]), ("failed", [f"{UNIT} fails"]), ("recovered", [f"{UNIT} fails", f"{UNIT} works again"]),
                               ("recovered", [f"{UNIT} fails", f"{UNIT} works again"])):
            done = self.tell(what)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertEqual(self.subjects(), subjects)
        self.pause_is_over()
        self.tell("failed")
        self.assertEqual(self.subjects(), [f"{UNIT} fails", f"{UNIT} works again", f"{UNIT} fails"])
        self.assertNotIn("times more", sorted(self.mails.iterdir())[-1].read_text())

    def test_a_service_that_fails_and_works_in_turn_sends_two_messages(self):
        for _ in range(20):
            self.assertEqual(self.tell("failed").returncode, 0)
            self.assertEqual(self.tell("recovered").returncode, 0)
        self.assertEqual(self.subjects(), [f"{UNIT} fails", f"{UNIT} works again"])
        self.assertIn("If it fails again within 12 hours, there is no message.", sorted(self.mails.iterdir())[-1].read_text())
        # After the pause the next failure is reported, with the count; then the same again.
        self.pause_is_over()
        self.tell("failed")
        self.assertEqual(self.subjects()[2:], [f"{UNIT} fails"])
        self.assertIn("it had failed 19 times more. It fails and works in turn.", sorted(self.mails.iterdir())[-1].read_text())
        for _ in range(5):
            self.tell("recovered")
            self.tell("failed")
        self.assertEqual(self.subjects()[2:], [f"{UNIT} fails", f"{UNIT} works again"])

    def test_a_service_that_broke_for_good_in_the_pause_is_reported_after_it(self):
        self.tell("failed")
        self.tell("recovered")
        for _ in range(3):
            self.assertIn("no message in the first 12 hours", self.tell("failed").stdout)
        self.pause_is_over()
        self.tell("failed")
        self.tell("failed")
        self.assertEqual(self.subjects(), [f"{UNIT} fails", f"{UNIT} works again", f"{UNIT} fails"])

    def test_the_pause_is_a_setting_and_a_wrong_clock_or_note_silences_nothing(self):
        for note in ("99999999999 3\n", "0899 08\n", "nonsense\n", "", "1 2 3 4\n"):
            with self.subTest(note=note):
                for mail in self.mails.iterdir():
                    mail.unlink()
                (self.folder / UNIT).unlink(missing_ok=True)
                (self.folder / f"{UNIT}:quiet").write_text(note)
                self.assertEqual(self.tell("failed").returncode, 0)
                self.assertEqual(self.subjects(), [f"{UNIT} fails"])
        self.tell("recovered", SERVICE_MESSAGES_PAUSE_HOURS="0")
        self.tell("failed", SERVICE_MESSAGES_PAUSE_HOURS="0")
        self.assertEqual(self.subjects(), [f"{UNIT} fails", f"{UNIT} works again", f"{UNIT} fails"])
        self.assertEqual(self.tell("failed", SERVICE_MESSAGES_PAUSE_HOURS="a[$(id)]").returncode, 64)

    def test_a_missing_folder_is_made_again(self):
        self.folder.rmdir()
        for _ in range(5):
            self.assertEqual(self.tell("failed").returncode, 0)
        self.assertEqual(self.subjects(), [f"{UNIT} fails"])

    def test_without_a_note_one_message_names_that_fault_and_no_other_follows(self):
        """A file in the folder's place, because root can write into any folder."""
        self.folder.rmdir()
        self.folder.write_text("")
        for _ in range(5):
            done = self.tell("failed")
            self.assertEqual(done.returncode, 74)
            self.assertIn(f"{self.folder} can't be written, so there are no messages about {UNIT} until it can", done.stderr)
        self.assertEqual(self.subjects(), [f"{UNIT} fails, and its messages stop"])
        self.assertIn(f"The folder {self.folder} can't be written", next(self.mails.iterdir()).read_text())
        # Once it can, everything is as before.
        self.folder.unlink()
        self.tell("failed")
        self.tell("recovered")
        self.assertEqual(self.subjects()[1:], [f"{UNIT} fails", f"{UNIT} works again"])
        self.assertEqual(list((self.tmp / "faults").iterdir()), [])

    def test_where_nothing_can_be_noted_there_is_no_message(self):
        self.folder.rmdir()
        self.folder.write_text("")
        (self.tmp / "faults").write_text("")
        for _ in range(5):
            self.assertEqual(self.tell("failed").returncode, 74)
        self.assertEqual(self.subjects(), [])

    def test_services_do_not_share_an_outage(self):
        self.tell("failed")
        self.tell("failed", "another")
        self.tell("recovered", "another")
        self.assertEqual(self.subjects(), [f"{UNIT} fails", "another fails", "another works again"])
        self.assertEqual(sorted(file.name for file in self.folder.iterdir()), ["another:quiet", UNIT])

    def test_a_message_that_is_refused_is_tried_again(self):
        self.mail_program(works=False)
        self.assertNotEqual(self.tell("failed").returncode, 0)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.mail_program(works=True)
        self.assertEqual(self.tell("failed").returncode, 0)
        self.mail_program(works=False)
        self.assertNotEqual(self.tell("recovered").returncode, 0)
        self.mail_program(works=True)
        self.tell("recovered")
        self.assertEqual(self.subjects(), [f"{UNIT} fails", f"{UNIT} works again"])

    def test_a_host_without_a_mail_program_says_so(self):
        (self.tmp / "mail-program").unlink()
        done = self.tell("failed")
        self.assertEqual(done.returncode, 69)
        self.assertIn(f"this host has no mail program ({self.tmp}/mail-program), so nobody is told that {UNIT} failed", done.stderr)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_no_other_name_or_word_is_taken(self):
        for what, unit in (("failed", "../x"), ("failed", "a b"), ("failed", ""), ("failed", "-x"), ("stopped", UNIT)):
            self.assertEqual(self.tell(what, unit).returncode, 64, (what, unit))
        self.assertEqual(self.subjects(), [])

    def test_the_mail_says_where_to_look_and_nothing_that_the_service_said(self):
        self.tell("failed")
        [mail] = self.mails.iterdir()
        self.assertIn(f"sudo journalctl -u {UNIT} -n 50", mail.read_text())
        self.assertNotIn("$(journalctl", (ROLE / "files/service-message").read_text())


class Role(unittest.TestCase):
    def test_the_weekly_rebuild_has_it_after_its_own_role(self):
        play = yaml.safe_load((ROOT / "orchestration/ansible/playbooks/converge-playbook-runner.yml").read_text())[-1]
        names = [role if isinstance(role, str) else role["role"] for role in play["roles"]]
        self.assertEqual(names[-2:], ["playbook_runner", "service_messages"])
        self.assertEqual(play["roles"][-1]["service_messages_units"], [UNIT])
        self.assertIn(f"name: {UNIT}.service", (ROOT / "orchestration/ansible/roles/playbook_runner/tasks/checkouts.yml").read_text())

    def test_both_hooks_start_their_own_service(self):
        text = (ROLE / "tasks/main.yml").read_text()
        for line in ("OnFailure=service-failed@%N.service", "OnSuccess=service-recovered@%N.service", 'dest: "/etc/systemd/system/service-{{ item }}@.service"', "loop: [failed, recovered]",
                     "Environment=SERVICE_MESSAGES_PAUSE_HOURS={{ service_messages_pause_hours }}"):
            self.assertIn(line, text)


if __name__ == "__main__":
    unittest.main()
