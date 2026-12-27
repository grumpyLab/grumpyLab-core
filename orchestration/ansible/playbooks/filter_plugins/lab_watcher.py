"""The lab watcher's checks and Gatus settings, from metadata/config/private/watcher.yaml and the inventory.

Used by playbooks/converge-watcher.yml and by scripts/watcher_config.py, which checks the
file offline. Most checks aren't written down: each host of the watched inventory groups,
each DNS server and each directory server gets its own. `checks` in the file adds others.

A check is known by its group and its name, for example `dns` and `infra01-inside`. Gatus makes its
key from them (`dns_infra01-inside`), and dashboards and alarms hang on it. So both are plain
lower-case words, which Gatus takes over unchanged, and the names made here MUST NOT change.
"""

from __future__ import annotations

import datetime
import ipaddress
import json
import re

WORD = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# The last part starts with a letter, so an address is no name.
DNS_NAME = re.compile(r"(?=.{1,253}\Z)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])?")
MAIL = re.compile(r"[A-Za-z0-9._+-]+@[a-z0-9.-]+")
FILE = re.compile(r"/[A-Za-z0-9/_.-]+")
FIELDS = {"name", "port", "certificate", "page_from", "metrics", "email", "watched", "not_watched", "dns", "directory", "checks"}
CHECK_FIELDS = {"tcp": {"port"}, "tls": {"port", "server_name", "days"}, "https": {"port", "server_name", "days", "path"},
                "dns": {"query", "record", "answer"}}
# The groups of the checks that are made here; a check in the file can't use them.
MADE = {"host", "dns", "directory"}
DAYS = 14  # later than the certificates' renewal, which scripts/certificate_days.py checks
# Where Gatus listens, on its host itself only (lab_watcher_local_port in the role's defaults).
LOCAL_PORT = 8087
FIREWALL_COMMENT = "lab watcher (watcher.yaml)"


def _whole(value, most: int = 65535) -> bool:
    """A whole number from 1. Ansible's own numbers are a kind of int, so `type(value) is int` would refuse them."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= most


def _address(value) -> bool:
    try:
        ipaddress.IPv4Address(str(value))
    except ValueError:
        return False
    return True


def _networks(where: str, values, needed: bool) -> list[str]:
    if not isinstance(values, list) or needed and not values:
        return [f"{where}: list at least one network"]
    errors = []
    for value in values:
        try:
            if ipaddress.IPv4Network(str(value)).prefixlen < 16:
                errors.append(f"{where}: {value} is too wide")
        except ValueError:
            errors.append(f"{where}: {value!r} is no IPv4 network")
    return errors


def watcher_inventory(groups: dict, hostvars) -> dict[str, dict[str, str]]:
    """Ansible's groups as group -> host -> address; `all` too, for a host that is in no other group."""
    return {group: {host: str(hostvars[host]["ansible_host"]) if "ansible_host" in hostvars[host] else "" for host in hosts}
            for group, hosts in groups.items() if group != "ungrouped"}


def _hosts(watcher: dict, inventory: dict) -> dict[str, str]:
    """The hosts of the watched groups, with their addresses."""
    left_out = watcher.get("not_watched") or {}
    return {host: address for group in (watcher.get("watched") or {}).get("groups") or []
            for host, address in (inventory.get(group) or {}).items() if host not in left_out}


def _dns_servers(vms: list, outside_dns: list) -> list[dict]:
    return [vm for vm in vms if any(role.startswith("dns-") for role in vm.get("roles") or [])] + list(outside_dns)


def _directory_servers(vms: list) -> list[dict]:
    return [vm for vm in vms if "ldap" in (vm.get("roles") or [])]


def watcher_checks(watcher: dict, inventory: dict, vms: list, outside_dns: list) -> list[dict]:
    """Every check, those made from the configuration first. `inventory`: group -> host -> address."""
    found = [{"group": "host", "name": name.replace("_", "-"), "type": "tcp", "address": address,
              "port": ((watcher["watched"].get("ports") or {}).get(name, 22))}
             for name, address in sorted(_hosts(watcher, inventory).items())]
    dns = watcher.get("dns")
    if dns:
        for server in _dns_servers(vms, outside_dns):
            # A name that only our own zone has, with its address: another server's answer doesn't count.
            found.append({"group": "dns", "name": f"{server['name']}-inside", "type": "dns", "address": server["address"],
                          "query": dns["inside"]["name"], "record": "A", "answer": dns["inside"]["address"]})
            if dns.get("outside"):
                found.append({"group": "dns", "name": f"{server['name']}-outside", "type": "dns", "address": server["address"],
                              "query": dns["outside"], "record": "A"})
    if watcher.get("directory"):
        found += [{"group": "directory", "name": vm["name"], "type": "tls", "address": vm["address"], "port": 636,
                   "server_name": vm["fqdn"], "days": DAYS} for vm in _directory_servers(vms)]
    return found + [dict(check) for check in watcher.get("checks") or []]


def _check_errors(check, seen: set) -> list[str]:
    if not isinstance(check, dict) or not WORD.fullmatch(str(check.get("group"))) or not WORD.fullmatch(str(check.get("name"))):
        return ["checks: each needs a group and a name of lower-case letters, digits and -"]
    where, errors = f"checks {check['group']}/{check['name']}", []
    if check["group"] in MADE:
        errors.append(f"{where}: the group {check['group']} is for the checks that are made from the configuration")
    if (check["group"], check["name"]) in seen:
        errors.append(f"{where}: is there twice")
    seen.add((check["group"], check["name"]))
    kind = check.get("type")
    if kind not in CHECK_FIELDS:
        return errors + [f"{where}: type is {', '.join(CHECK_FIELDS)}"]
    unknown = set(check) - {"group", "name", "type", "address"} - CHECK_FIELDS[kind]
    if unknown:  # an `insecure` too: a certificate that doesn't count is a failure
        errors.append(f"{where}: unknown for {kind}: {', '.join(sorted(map(str, unknown)))}")
    if not _address(check.get("address")):
        errors.append(f"{where}: address must be an IPv4 address, so that the check doesn't need DNS")
    if "port" in CHECK_FIELDS[kind] and not (_whole(check.get("port", 443)) and (kind == "https" or "port" in check)):
        errors.append(f"{where}: port must be a port number")
    if "server_name" in CHECK_FIELDS[kind] and not DNS_NAME.fullmatch(str(check.get("server_name"))):
        errors.append(f"{where}: server_name must be the name on the certificate")
    if not _whole(check.get("days", DAYS)):
        errors.append(f"{where}: days must be a positive whole number")
    if not re.fullmatch(r"/[A-Za-z0-9/_.-]*", str(check.get("path", "/"))):
        errors.append(f"{where}: path must be a plain path; it is on the page, so it never holds a token")
    if kind == "dns" and not (DNS_NAME.fullmatch(str(check.get("query"))) and check.get("record", "A") in ("A", "AAAA", "MX", "NS", "SOA", "TXT")):
        errors.append(f"{where}: give query, a full name, and record")
    if "answer" in check and not (_address(check["answer"]) and check.get("record", "A") == "A"):
        errors.append(f"{where}: answer must be the IPv4 address that an A record gives")
    return errors


def _dns_errors(dns, vms: list, outside_dns: list) -> list[str]:
    if dns is None:
        return []
    inside = dns.get("inside") if isinstance(dns, dict) else None
    if not isinstance(inside, dict) or set(dns) - {"inside", "outside"} or set(inside) != {"name", "address"}:
        return ["dns: give inside with name and address, a host of our own zone, and outside, or leave outside out"]
    errors = []
    if not DNS_NAME.fullmatch(str(inside["name"])) or not _address(inside["address"]):
        errors.append("dns.inside: name must be a full name of our own zone, and address its IPv4 address")
    if dns.get("outside") is not None and not DNS_NAME.fullmatch(str(dns["outside"])):
        errors.append("dns.outside: must be a full name that the servers look up outside")
    return errors + [f"dns: {server.get('name')} has no IPv4 address in the configuration, but {server.get('address')!r}"
                     for server in _dns_servers(vms, outside_dns) if not _address(server.get("address"))]


def _directory_errors(directory, vms: list) -> list[str]:
    if directory not in (None, True, False):
        return ["directory: must be true or false"]
    return [f"directory: {vm.get('name')} needs an IPv4 address and a full name (fqdn) in the configuration"
            for vm in _directory_servers(vms) if directory
            and not (_address(vm.get("address")) and DNS_NAME.fullmatch(str(vm.get("fqdn"))))]


def _email_errors(email) -> list[str]:
    if email is None:
        return []
    if not isinstance(email, dict) or set(email) != {"from", "to"}:
        return ["email: give from and to, or leave it out; the host's own mail relay does the rest"]
    return [f"email.{field}: must be one address" for field in ("from", "to") if not MAIL.fullmatch(str(email[field]))]


def watcher_errors(watcher, inventory: dict, vms: list, outside_dns: list) -> list[str]:
    """What is wrong with the settings; nothing is rendered while there is anything."""
    if not isinstance(watcher, dict) or set(watcher) - FIELDS:
        extra = ", ".join(sorted(map(str, set(watcher) - FIELDS))) if isinstance(watcher, dict) else "no mapping"
        return [f"unknown settings: {extra} (use {', '.join(sorted(FIELDS))})"]
    errors = []
    if not DNS_NAME.fullmatch(str(watcher.get("name"))):
        errors.append("name: must be the page's full name, which its certificate has")
    if not _whole(watcher.get("port", 443)):
        errors.append("port: must be a port number")
    certificate = watcher.get("certificate")
    if not isinstance(certificate, dict) or set(certificate) != {"chain", "key"} or not all(FILE.fullmatch(str(v)) for v in certificate.values()):
        errors.append("certificate: give chain and key, two full paths on the watcher's host")
    errors += _networks("page_from", watcher.get("page_from"), needed=True)
    metrics = watcher.get("metrics") or {"enabled": False}
    if not isinstance(metrics, dict) or set(metrics) - {"enabled", "from"} or type(metrics.get("enabled")) is not bool:
        errors.append("metrics: give enabled (true or false) and from")
    elif metrics["enabled"]:
        errors += _networks("metrics.from", metrics.get("from"), needed=True)
        errors += [f"metrics.from: {value} must be one address (/32)" for value in metrics.get("from") or [] if not str(value).endswith("/32")]
    errors += _email_errors(watcher.get("email"))

    hosts = watcher.get("watched") or {}
    groups, ports, left_out = hosts.get("groups") or [], hosts.get("ports") or {}, watcher.get("not_watched") or {}
    known = {host for members in inventory.values() for host in members}
    errors += [f"watched.groups: the inventory has no group {group}" for group in groups if group not in inventory]
    errors += [f"watched.ports: {host} must be a watched host with a port number" for host, port in ports.items()
               if host not in _hosts(watcher, inventory) or not _whole(port)]
    errors += [f"not_watched.{host}: " + ("the inventory has no such host" if host not in known else "say why")
               for host, reason in left_out.items() if host not in known or not str(reason or "").strip()]
    watched = _hosts(watcher, inventory)
    errors += [f"{host} is neither in watched.groups nor under not_watched" for host in sorted(known - set(watched) - set(left_out))]
    errors += [f"{host} has no address in the inventory" for host, address in sorted(watched.items()) if not _address(address)]
    errors += _dns_errors(watcher.get("dns"), vms, outside_dns) + _directory_errors(watcher.get("directory"), vms)
    seen: set = set()
    for check in watcher.get("checks") or []:
        errors += _check_errors(check, seen)
    if not errors:
        names = [(check["group"], check["name"]) for check in watcher_checks(watcher, inventory, vms, outside_dns)]
        errors += [f"two checks are called {group}/{name}" for group, name in sorted({n for n in names if names.count(n) > 1})]
        errors += [f"{group}/{name} is no plain name for a check" for group, name in names if not WORD.fullmatch(name)]
        named = {(check["server_name"], check["address"]) for check in watcher_checks(watcher, inventory, vms, outside_dns) if "server_name" in check}
        errors += [f"{name} is checked at two addresses" for name in sorted({n for n, _ in named if [m for m, _ in named].count(n) > 1})]
    return errors


def _url(check: dict) -> str:
    if check["type"] == "dns":
        return check["address"]
    if check["type"] == "tcp":
        return f"tcp://{check['address']}:{check['port']}"
    if check["type"] == "tls":
        return f"tls://{check['server_name']}:{check['port']}"
    return f"https://{check['server_name']}:{check.get('port', 443)}{check.get('path', '/')}"


def _conditions(check: dict) -> list[str]:
    expiry = f"[CERTIFICATE_EXPIRATION] > {check.get('days', DAYS) * 24}h"
    # An answer without an address is NOERROR too.
    answer = f"[BODY] == {check['answer']}" if "answer" in check else "has([BODY]) == true"
    return {"dns": ["[DNS_RCODE] == NOERROR", answer], "tcp": ["[CONNECTED] == true"], "tls": ["[CONNECTED] == true", expiry],
            "https": ["[STATUS] < 400", expiry]}[check["type"]]


def watcher_gatus(watcher: dict, checks: list) -> dict:
    """Gatus' settings file. No secret is in it."""
    email = watcher.get("email")
    config = {
        "metrics": bool((watcher.get("metrics") or {}).get("enabled")),
        "storage": {"type": "sqlite", "path": "/data/gatus.db"},
        "web": {"address": "127.0.0.1", "port": LOCAL_PORT},
        "ui": {"title": "Lab watcher", "dashboard-heading": "Lab watcher", "default-sort-by": "health"},
        "endpoints": [],
    }
    if email:
        config["alerting"] = {"email": {
            # The host's own mail relay (role mail_relay), which asks no login of the host itself. The mail
            # leaves this machine only through it, so Gatus' own way with encryption doesn't matter.
            "from": email["from"], "to": email["to"], "host": "127.0.0.1", "port": 25,
            # Three failures in a row, about three minutes: a restart stays silent. Then one message a day.
            "default-alert": {"failure-threshold": 3, "success-threshold": 2, "send-on-resolved": True, "minimum-reminder-interval": "24h"}}}
    for check in checks:
        endpoint = {"group": check["group"], "name": check["name"], "url": _url(check), "interval": "60s", "conditions": _conditions(check),
                    # The page says what failed, not where it is.
                    "ui": {"hide-hostname": True, "hide-url": True, "hide-port": True, "hide-errors": True}}
        if check["type"] == "https":
            # What is checked is this server and its certificate, not where it sends a visitor.
            endpoint["client"] = {"ignore-redirect": True}
        if check["type"] == "dns":
            if "answer" in check:  # the page would show it
                endpoint["ui"]["hide-conditions"] = True
            endpoint["dns"] = {"query-name": check["query"], "query-type": check.get("record", "A")}
        if email:
            endpoint["alerts"] = [{"type": "email"}]
        config["endpoints"].append(endpoint)
    return config


def watcher_firewall(watcher: dict) -> list[dict]:
    """The host firewall's rules: who may open the page and read the metrics. nginx tells the two apart."""
    metrics = watcher.get("metrics") or {}
    sources = list(watcher["page_from"]) + (list(metrics["from"]) if metrics.get("enabled") else [])
    return [{"rule": "allow", "port": str(watcher.get("port", 443)), "proto": "tcp", "from_ip": source, "comment": FIREWALL_COMMENT}
            for source in dict.fromkeys(sources)]


def watcher_names(checks: list) -> dict[str, str]:
    """server_name -> address, for the container's hosts file: certificates are checked by name, without DNS."""
    return {check["server_name"]: check["address"] for check in checks if "server_name" in check}


def watcher_worse(now: str, before: str, since: float) -> list[str]:
    """The checks that passed in `before` and have no good result since `since`. Both are answers of Gatus' API."""
    def last(text):
        try:
            return {entry["key"]: (entry.get("results") or [{}])[-1] for entry in json.loads(text)}
        except (ValueError, TypeError, KeyError):
            return {}

    def when(result):
        stamp = re.sub(r"[.]\d+", "", str(result.get("timestamp") or "")).replace("Z", "+00:00")
        try:
            return datetime.datetime.fromisoformat(stamp).timestamp()
        except ValueError:
            return 0.0

    newest = last(now)
    return sorted(key for key, result in last(before).items() if result.get("success")
                  and not (newest.get(key, {}).get("success") and when(newest[key]) >= float(since)))


class FilterModule:
    def filters(self):
        return {"watcher_checks": watcher_checks, "watcher_errors": watcher_errors, "watcher_gatus": watcher_gatus,
                "watcher_names": watcher_names, "watcher_firewall": watcher_firewall, "watcher_inventory": watcher_inventory,
                "watcher_worse": watcher_worse}
