"""Check that the days around a certificate's renewal fit together (docs/specifications/technical-specification.md#certificates).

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
COMMON = "cert_get_put_renew_before_days"  # the number for the whole list
COLLECTION_DEFAULT = 21  # its value in the collection, when the configuration has no number at all

_spec = importlib.util.spec_from_file_location("lab_watcher", CORE / "orchestration/ansible/playbooks/filter_plugins/lab_watcher.py")
_watcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_watcher)


def _load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text()) if path.is_file() else {}
    return data if isinstance(data, dict) else {}


def _days(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _part(folder: Path, file: str, key: str, kind: type, errors: list[str], data: dict | None = None):
    """The value of a key, empty when it isn't there. One of the wrong kind is an error, and counts as empty."""
    value = (_load(folder / file) if data is None else data).get(key)
    if value is None or isinstance(value, kind):
        return value or kind()
    errors.append(f"{file}: {key} must be {'a list' if kind is list else 'names with values (a mapping)'}")
    return kind()


def _has(certificate: dict, name) -> bool:
    """Whether the certificate is for this host name, by itself or by a wildcard. The collection takes capitals for small letters."""
    names = [str(one).lower() for one in certificate["names"]] if isinstance(certificate.get("names"), list) else []
    return name in names or "*." + str(name).partition(".")[2] in names


def warnings(folder: Path, errors: list[str]) -> list[tuple[str, int, object]]:
    """(who, days, host name) of everything that warns about a certificate's end; without a host name it is about each certificate.

    A number that isn't one is its own check's to refuse."""
    found = []
    floor = _part(folder, DIRECTORY, "identity_server", dict, errors).get("tls_min_days")
    if _days(floor):
        found.append((f"{DIRECTORY}: tls_min_days", floor, None))
    watcher = _part(folder, WATCHER, "watcher", dict, errors)
    if watcher:
        found.append(("the lab watcher's own number", _watcher.DAYS, None))
        found += [(f"{WATCHER}: days of the check {check.get('name')}", check["days"], check.get("server_name"))
                  for check in _part(folder, WATCHER, "checks", list, errors, watcher) if isinstance(check, dict) and _days(check.get("days"))]
    return found


def validate(folder: Path) -> list[str]:
    errors: list[str] = []
    late = warnings(folder, errors)
    settings = _load(folder / CERTIFICATES)
    common = settings.get(COMMON, COLLECTION_DEFAULT)
    if isinstance(common, str) and common.strip().isascii() and common.strip().isdigit():  # the collection takes this one as text too
        common = int(common)
    for certificate in _part(folder, CERTIFICATES, "cert_get_put_certificates", list, errors, settings):
        # The collection's own check has the rest of the list. A certificate from files isn't renewed here.
        source = certificate.get("source") if isinstance(certificate, dict) else "none"
        if source is not None and not (isinstance(source, dict) and source.get("type") == "certbot"):
            continue
        own = certificate.get("renew_before_days")
        renewal = common if own is None else own
        if not _days(renewal):
            continue
        said = (f"renew_before_days {renewal}" if own is not None else f"{COMMON} {renewal}" if COMMON in settings
                else f"no renew_before_days, so the collection's {renewal}")
        where = f"{CERTIFICATES}: {certificate.get('name')}: {said}"
        if renewal > LATEST_START:
            errors.append(f"{where}: more than {LATEST_START} doesn't fit certificates of {SHORTEST} days, which the CA gives from 2028-02-16 on")
        errors += [f"{where}: must be more than {days} ({who}), or it warns although the renewal isn't late"
                   for who, days, name in late if renewal <= days and (name is None or _has(certificate, name))]
    return errors
