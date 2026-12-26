"""make dns-serials (scripts/dns_serials.py), against invented DNS servers on this machine."""

import contextlib
import io
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock

import dns.flags
import dns.message
import dns.rcode
import dns.rrset
import yaml

import configuration

ROOT = configuration.ROOT
sys.path.insert(0, str(ROOT / "scripts"))
import checkout_paths  # noqa: E402
import dns_serials  # noqa: E402

FORWARD, REVERSE = "lab.example.net", "2.0.192.in-addr.arpa"


class Server:
    """Answers each SOA question over UDP as `answer` says: a serial, a response code, or None for silence."""

    def __init__(self, answer, authoritative=True):
        self.answer, self.authoritative, self.asked = answer, authoritative, []
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)

    def serve(self):
        while True:
            try:
                data, sender = self.socket.recvfrom(4096)
            except OSError:
                return
            if not data:
                return
            query = dns.message.from_wire(data)
            self.asked.append(query)
            if self.answer is None:
                continue
            reply = dns.message.make_response(query)
            if self.authoritative:
                reply.flags |= dns.flags.AA
            if isinstance(self.answer, int):
                reply.answer.append(dns.rrset.from_text(query.question[0].name, 300, "IN", "SOA", f"ns1. host. {self.answer} 1 1 1 1"))
            elif self.answer != "nothing":
                reply.set_rcode(dns.rcode.from_text(self.answer))
            self.socket.sendto(reply.to_wire(), sender)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as end:
            end.sendto(b"", ("127.0.0.1", self.port))
        self.thread.join(5)
        self.socket.close()


class AskTests(unittest.TestCase):
    def ask(self, answer, **settings):
        with Server(answer, **settings) as server, mock.patch.object(dns_serials, "TIMEOUT", 0.3):
            return dns_serials.serial_at("127.0.0.1", FORWARD, server.port), server.asked

    def test_the_serial(self):
        value, [query] = self.ask(2030010203)
        self.assertEqual(value, 2030010203)
        self.assertFalse(query.flags & dns.flags.RD)  # a server that only passes the question on doesn't count

    def test_what_is_no_serial(self):
        self.assertEqual(self.ask("REFUSED")[0], "REFUSED")
        self.assertEqual(self.ask("nothing")[0], "no SOA")
        self.assertEqual(self.ask(7, authoritative=False)[0], "not authoritative")
        value, asked = self.ask(None)
        self.assertEqual((value, len(asked)), ("no answer", dns_serials.TRIES))


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.config = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config"
        shutil.copytree(configuration.TEST_DATA, self.config, ignore=shutil.ignore_patterns(".terraform"))
        self.root = checkout_paths.tree(ROOT, self.config)
        self.clock = 0.0

    def edit(self, relative, change):
        path = self.config / relative
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data))

    def compare(self, ask, wait=0):
        def sleep(seconds):
            self.clock += seconds
        return dns_serials.compare(self.root, wait, ask, sleep=sleep, now=lambda: self.clock)

    def test_the_servers_and_the_zones_come_from_the_configuration(self):
        self.edit("hosts/infra/infra-vms.yaml", lambda data: data["infra_vms"][1].update(service_addresses=["192.0.2.32"]))
        self.edit("metadata/config/private/dns-server.yaml", lambda data: data.update(
            outside_secondaries=[{"name": "old-dns", "address": "10.20.30.4", "reason": "until it is replaced"}]))
        self.assertEqual(dns_serials.servers(self.root), [("infra01", "192.0.2.53"), ("infra02", "192.0.2.32"), ("old-dns", "10.20.30.4")])
        self.assertEqual(dns_serials.zones(self.root)[:2], [FORWARD, REVERSE])
        self.assertEqual(len(dns_serials.zones(self.root)), 5)

    def test_equal_serials(self):
        text, wrong, _ = self.compare(lambda address, zone: 5)
        self.assertEqual(wrong, [])
        self.assertRegex(text, r"^ZONE +infra01 +infra02\n +192\.0\.2\.53 +192\.0\.2\.54\nlab\.example\.net +5 +5\n")

    def test_one_that_is_behind_and_one_that_is_silent(self):
        def ask(address, zone):
            if zone == FORWARD:
                return 6 if address == "192.0.2.53" else 5
            return "no answer" if (address, zone) == ("192.0.2.54", REVERSE) else 1
        _, wrong, _ = self.compare(ask)
        self.assertEqual(wrong, [f"{FORWARD}: different serials: infra01 6, infra02 5", f"{REVERSE}: infra02 (192.0.2.54): no answer"])

    def test_it_waits_until_they_are_equal(self):
        behind = lambda address, zone: 6 if address == "192.0.2.53" or self.clock >= 4 else 5  # noqa: E731
        self.assertTrue(self.compare(behind)[1])
        self.assertEqual(self.clock, 0)
        self.assertEqual(self.compare(behind, wait=30)[1:], ([], 4))

    def test_it_stops_waiting(self):
        _, wrong, took = self.compare(lambda address, zone: address, wait=7)
        self.assertTrue(wrong)
        self.assertLessEqual(took, 7)

    def test_a_configuration_without_servers_is_no_success(self):
        self.edit("hosts/infra/infra-vms.yaml", lambda data: data.update(infra_vms=[]))
        with self.assertRaises(dns_serials.Unknown):
            self.compare(lambda address, zone: 5)


class CommandTests(unittest.TestCase):
    def run_main(self, *args, serial=5):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(dns_serials, "compare", side_effect=lambda root, wait: ("table", [] if serial == 5 else ["behind"], 3.0)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return dns_serials.main(list(args)), out.getvalue(), err.getvalue()

    def test_the_result_and_its_code(self):
        configuration.live_copy(self)
        self.assertEqual(self.run_main(), (0, "table\nEvery serial is equal.\n", ""))
        self.assertEqual(self.run_main("--wait", "30")[1], "table\nEvery serial is equal, after 3 s.\n")
        self.assertEqual(self.run_main(serial=4), (1, "table\n", "dns-serials: behind\n"))

    def test_an_example_is_refused(self):
        with mock.patch.object(checkout_paths, "require_live", side_effect=checkout_paths.ConfigError("an example")):
            with self.assertRaises(SystemExit):
                self.run_main()

    def test_the_wait_is_a_number_of_seconds(self):
        for value in ("-1", "601", "soon", "nan"):
            with self.subTest(value), self.assertRaises(SystemExit):
                self.run_main("--wait", value)


if __name__ == "__main__":
    unittest.main()
