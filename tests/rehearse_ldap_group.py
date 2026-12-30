#!/usr/bin/env python3
"""Runs scripts/ldap_group.py against a real slapd in a container. By hand, where Podman and PyYAML are:

    python3 tests/rehearse_ldap_group.py

In place of the way over the jump host it runs the same commands in the container, with the real LDAP tools, LDAPS and
a certificate that is checked. One server only: that the second one gets the change is replication's work.
"""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ldap_group  # noqa: E402
from ldap_ids import LdapError  # noqa: E402

IMAGE, NAME, BASE = "localhost/ldap-group-rehearsal", "ldap-group-rehearsal", "dc=example,dc=com"
CONTAINERFILE = r"""FROM docker.io/library/debian:trixie-slim
RUN apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends slapd ldap-utils openssl ca-certificates >/dev/null 2>&1
COPY start tree.ldif /
RUN chmod 755 /start
CMD ["/start"]
"""
START = r"""#!/bin/bash
set -eu
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=ldap.example.com -addext subjectAltName=DNS:ldap.example.com -keyout /key -out /cert 2>/dev/null
cat /cert >> /etc/ssl/certs/ca-certificates.crt
mkdir -p /db && cat > /slapd.conf <<END
include /etc/ldap/schema/core.schema
include /etc/ldap/schema/cosine.schema
include /etc/ldap/schema/nis.schema
include /etc/ldap/schema/inetorgperson.schema
modulepath /usr/lib/ldap
moduleload back_mdb
TLSCertificateFile /cert
TLSCertificateKeyFile /key
database mdb
suffix dc=example,dc=com
directory /db
rootdn cn=admin,dc=example,dc=com
rootpw adm1n
access to attrs=userPassword by anonymous auth by * none
access to * by dn.base="cn=lookup,dc=example,dc=com" read by * none
END
slapadd -f /slapd.conf -l /tree.ldif
exec slapd -d 0 -f /slapd.conf -h ldaps:///
"""
TREE = """dn: dc=example,dc=com
objectClass: domain
dc: example

dn: ou=People,dc=example,dc=com
objectClass: organizationalUnit
ou: People

dn: ou=Groups,dc=example,dc=com
objectClass: organizationalUnit
ou: Groups

dn: cn=lookup,dc=example,dc=com
objectClass: organizationalRole
objectClass: simpleSecurityObject
cn: lookup
userPassword: l00kup
""" + "".join(f"""
dn: uid={name},ou=People,dc=example,dc=com
objectClass: inetOrgPerson
objectClass: posixAccount
uid: {name}
cn: {name}
sn: {name}
uidNumber: {number}
gidNumber: {number}
homeDirectory: /home/{name}
userPassword: x
""" for name, number in (("one", 70020), ("two", 70022), ("three", 70024))) + """
dn: cn=Lab-Printers,ou=Groups,dc=example,dc=com
objectClass: posixGroup
cn: Lab-Printers
gidNumber: 70016

dn: cn=lab-readers,ou=Groups,dc=example,dc=com
objectClass: groupOfNames
cn: lab-readers
member: uid=one,ou=People,dc=example,dc=com
"""
ENV = {"LDAP_BIND_DN": f"cn=lookup,{BASE}", "LDAP_BIND_PASSWORD": "l00kup", "LDAP_ADMIN_DN": f"cn=admin,{BASE}", "LDAP_ADMIN_PASSWORD": "adm1n"}


def in_container(argv, stdin):
    return subprocess.run(["podman", "exec", "--interactive", NAME, "sh", "-c", argv[-1]], input=stdin, capture_output=True, text=True, check=False)


def group(command, *members, gid=70010, answer="lab-admins", environ=ENV, name="lab-admins", runner=in_container):
    print(f"--- {command} {' '.join(members)}")
    args = argparse.Namespace(command=command, name=name, gid=gid, member=list(members))
    return ldap_group.run(args, environ=environ, runner=runner, asking=lambda text: answer)


def answer_lost(argv, stdin):
    """The server makes the change, and its answer doesn't come back."""
    result = in_container(argv, stdin)
    if "ldapmodify" in argv[-1]:
        raise subprocess.TimeoutExpired(argv, 120)
    return result


def now():
    return in_container([f"slapcat -f /slapd.conf -a cn=lab-admins | grep -E '^(dn|objectClass|gidNumber|memberUid):' | sort"], "").stdout


def refused(text, *arguments, **options):
    before = now()
    try:
        group(*arguments, **options)
    except LdapError as error:
        assert text in str(error), error
        assert now() == before
        print(f"refused: {error}")
        return
    raise AssertionError(f"not refused: {text}")


def main():
    with tempfile.TemporaryDirectory() as folder:
        for name, text in (("Containerfile", CONTAINERFILE), ("start", START), ("tree.ldif", TREE)):
            Path(folder, name).write_text(text)
        directory = Path(folder, "configuration", ldap_group.DIRECTORY)
        directory.parent.mkdir(parents=True)
        directory.write_text(yaml.safe_dump({"ldap": {"base_dn": BASE, "uris": ["ldaps://ldap.example.com"]}}))
        subprocess.run(["podman", "build", "--quiet", "--tag", IMAGE, folder], check=True)
        subprocess.run(["podman", "rm", "--force", "--time", "0", NAME], capture_output=True, check=False)
        subprocess.run(["podman", "run", "--detach", "--hostname", "ldap.example.com", "--name", NAME, IMAGE], check=True, capture_output=True)
        try:
            subprocess.run(["podman", "exec", NAME, "bash", "-c", "for i in {1..50}; do (exec 3<>/dev/tcp/127.0.0.1/636) 2>/dev/null && exit 0; sleep 0.2; done; exit 1"], check=True)
            with mock.patch.object(ldap_group, "tree", return_value=Path(folder, "configuration")), mock.patch.object(ldap_group, "managed_accounts", return_value=[]), \
                    mock.patch("ldap_ids.default_jump", return_value="nobody@nowhere"):
                assert group("plan", "one", "two") == 0 and now() == ""
                assert group("set", "one", "two") == 0
                expected = f"dn: cn=lab-admins,ou=Groups,{BASE}\ngidNumber: 70010\nmemberUid: one\nmemberUid: two\nobjectClass: posixGroup\n"
                assert now() == expected, now()
                assert group("set", "one", "two", answer=None) == 0 and now() == expected
                assert group("set", "one", "three") == 0 and now() == expected.replace("two", "three").replace("memberUid: one\nmemberUid: three", "memberUid: one\nmemberUid: three")
                refused("no person with the login nobody", "set", "nobody")
                refused("no person with the login ONE", "set", "ONE")
                refused("with the number 70010", "set", "one", gid=70012)
                refused("not confirmed", "set", "two", answer="no")
                refused("refused the change: ldapmodify as admin failed (rc 50)", "set", "two", environ={**ENV, "LDAP_ADMIN_DN": ENV["LDAP_BIND_DN"], "LDAP_ADMIN_PASSWORD": "l00kup"})
                refused("refuses the login of its admin", "set", "two", environ={**ENV, "LDAP_ADMIN_PASSWORD": "wrong"})
                refused("must be set", "set", "two", environ={**ENV, "LDAP_ADMIN_PASSWORD": ""})
                refused("one is a person's login", "set", "two", name="one", gid=70014)
                refused("spells this group Lab-Printers", "set", "two", name="lab-printers", gid=70016)
                refused("ldapsearch as bind failed", "set", "two", environ={**ENV, "LDAP_BIND_PASSWORD": "wrong"})
                refused("another kind of entry (groupOfNames)", "plan", "one", name="lab-readers", gid=70012)
                try:
                    group("set", "one", runner=answer_lost)
                    raise AssertionError("a lost answer went unnoticed")
                except LdapError as error:
                    assert "may have been made" in str(error), error
                assert group("set", "one", answer=None) == 0 and "three" not in now()
                subprocess.run(["podman", "exec", NAME, "bash", "-c", "ldapdelete -x -H ldaps://ldap.example.com -D cn=admin,dc=example,dc=com -w adm1n cn=lab-admins,ou=Groups,dc=example,dc=com"], check=True)
                refused("the number 70020 is in use", "set", "one", gid=70020)
        finally:
            subprocess.run(["podman", "rm", "--force", "--time", "0", NAME], capture_output=True, check=False)
    print("everything passed")


if __name__ == "__main__":
    main()
