"""Check that the days around a certificate's renewal fit together (docs/technical-specification.md#certificates).

A certificate is renewed at `renew_before_days` left. Whoever warns about its end, a directory server's validation (`tls_min_days`)
or the lab watcher (`days`), does so later than that, so that a warning always means a renewal that didn't happen. And the renewal
begins late enough for the CA's shortest certificates.

`validate(folder)` returns the errors, none for a configuration without a certificate list. `make config-check` runs this.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

CORE = Path(__file__).resolve().parents[1]
CERTIFICATES = "metadata/config/private/certificates.yaml"
DIRECTORY = "metadata/config/private/ldap/directory.yaml"
WATCHER = "metadata/config/private/watcher.yaml"
SHORTEST = 45  # days that the CA's certificates last from 2028-02-16 on
LATEST_START = SHORTEST * 2 // 3  # a new certificate rests at least a third of its life before the next renewal

_spec = importlib.util.spec_from_file_location("lab_watcher", CORE / "orchestration/ansible/playbooks/filter_plugins/lab_watcher.py")
_watcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_watcher)


def _load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text()) if path.is_file() else {}
    return data if isinstance(data, dict) else {}


def _days(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def warnings(folder: Path) -> list[tuple[str, int]]:
    """(who, days) of everything that warns about a certificate's end. A number that isn't one is its own check's to refuse."""
    found = []
    floor = (_load(folder / DIRECTORY).get("identity_server") or {}).get("tls_min_days")
    if _days(floor):
        found.append((f"{DIRECTORY}: tls_min_days", floor))
    watcher = _load(folder / WATCHER).get("watcher") or {}
    if watcher:
        found.append(("the lab watcher's own number", _watcher.DAYS))
        found += [(f"{WATCHER}: days of the check {check.get('name')}", check["days"]) for check in watcher.get("checks") or []
                  if isinstance(check, dict) and _days(check.get("days"))]
    return found


def validate(folder: Path) -> list[str]:
    errors, late = [], warnings(folder)
    for certificate in _load(folder / CERTIFICATES).get("cert_get_put_certificates") or []:
        renewal = certificate.get("renew_before_days") if isinstance(certificate, dict) else None
        if not _days(renewal):  # the collection's own check has the rest of the list
            continue
        where = f"{CERTIFICATES}: {certificate.get('name')}: renew_before_days {renewal}"
        if renewal > LATEST_START:
            errors.append(f"{where}: more than {LATEST_START} doesn't fit certificates of {SHORTEST} days, which the CA gives from 2028-02-16 on")
        errors += [f"{where}: must be more than {days} ({who}), or it warns although the renewal isn't late" for who, days in late if renewal <= days]
    return errors
