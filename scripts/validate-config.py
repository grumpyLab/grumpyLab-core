#!/usr/bin/env python3
from __future__ import annotations

import ipaddress
from pathlib import Path
import re
import sys

import yaml
from secrets_manager_catalog import catalog_keys
from checkout_paths import Tree, named_file, tree, yaml_problem
from proxmox_config import Config, ConfigError
import agent_access_config
import ansible_login_keys
import config_check
import dns_server_config
import identity_server_config
import mail_config
import operators_config
import root_keys_config
import vm_size_classes
import watcher_config

VALID_EXPOSURE = {"private", "public", "hybrid", "both"}
EXPOSURE_ALIASES = {"both": "hybrid"}


def reason(exc: Exception) -> str:
    """What to print for an error: for YAML only the line, never the text in it."""
    return yaml_problem(exc) if isinstance(exc, yaml.YAMLError) else str(exc)


def load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise SystemExit(f"Configuration validation failed: {path} is {yaml_problem(exc)}") from None
    return data or {}


def validate_secrets_catalog(root: Path | Tree) -> list[str]:
    path = root / "metadata/config/shared/secrets-manager-catalog.yaml"
    if not path.exists():
        return [f"missing secrets catalog: {path}"]

    try:
        catalog_keys(path)
    except ValueError as exc:
        return [str(exc)]
    return []


def validate_proxmox(root: Tree) -> tuple[list[str], list[str], list[str]]:
    """Image catalog, template placement, access model, and sandbox config: (errors, pending, warnings)."""
    try:
        config = Config(root.core, root.config)
        errors, pending = config.validate()
        return errors, pending, [] if errors else config.warnings()
    except (ConfigError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        return [f"proxmox configuration: {reason(exc)}"], [], []


def validate_jump_hosts(root: Path | Tree) -> list[str]:
    """The agent jump hosts, read as scripts/agent-jump reads them: one bad entry breaks every connection."""
    path = root / "metadata/config/private/agent-access.yaml"
    if not path.exists():
        return []
    try:
        access = agent_access_config.read_mappings(path.read_text())
        errors = [f"{path.name}: {error}" for error in agent_access_config.errors(access)]
        hosts = agent_access_config.jump_hosts(access)
    except ValueError as exc:
        return [f"{path.name}: {exc}"]
    for host in hosts:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            continue
        errors.append(f"{path.name}: jump host {host} must be a name, not an IP address")
    return errors


def validate_agent_hosts(root: Path | Tree) -> tuple[list[str], list[str]]:
    """Errors, and the values the production agent-host converge refuses to run without."""
    path = root / "metadata/config/private/agent-hosts.yaml"
    settings = load_yaml(path)
    errors, pending = [], []
    if not settings.get("agent_host_authorized_keys"):
        pending.append(f"{path.name}: agent_host_authorized_keys")
    managed = settings.get("agent_host_managed_settings")
    try:
        if not managed or not named_file(root, managed, (".json",)).is_file():
            pending.append(f"{path.name}: {managed or 'agent_host_managed_settings'} does not exist yet")
    except ValueError as exc:
        errors.append(f"{path.name}: agent_host_managed_settings {exc}")
    return errors, pending


# A service that runs somewhere carries its operational posture
# (docs/specifications/data-specification.md#required-operational-metadata).
OPERATIONAL_FIELDS = ("owner", "fqdn", "health_check", "logging", "metrics", "backup", "runbook")


def validate_operational_fields(services: dict) -> list[str]:
    """Each service with a runtime names every operational field, none of them empty."""
    errors = []
    for name, service in services.items():
        if isinstance(service, dict) and "runtime" in service:
            missing = [field for field in OPERATIONAL_FIELDS if service.get(field) in (None, "", [], {})]
            if missing:
                errors.append(f"{name}: a service with a runtime needs {', '.join(missing)}")
    return errors


def runbooks(node, where: str = ""):
    """(where, value) of every field called runbook, at any depth."""
    if isinstance(node, dict):
        where = f"{where}{node['name']}." if isinstance(node.get("name"), str) else where
        for key, value in node.items():
            if key == "runbook":
                yield f"{where}{key}", value
            else:
                yield from runbooks(value, where if isinstance(value, list) else f"{where}{key}.")
    elif isinstance(node, list):
        for item in node:
            yield from runbooks(item, where)


def validate_runbooks(root) -> list[str]:
    """Each runbook that a service or a host names is there, in the core or the configuration, so nobody looks for it in an outage."""
    errors = []
    for path in [root / "metadata/config/shared/services.yaml", *sorted((root.config / "hosts").rglob("*.yaml"))]:
        for where, value in runbooks(load_yaml(path)):
            name = value.split("#", 1)[0] if isinstance(value, str) else ""
            if not re.fullmatch(r"docs/[\w./-]+\.md", name) or ".." in name or not any((side / name).is_file() for side in (root.core, root.config)):
                errors.append(f"{path.name}: {where}: {value!r} is no document of the core or the configuration; give its path, docs/….md")
    return errors


def main() -> int:
    root = tree()  # the configuration tree: GRUMPYLAB_CONFIG_DIR, or this checkout
    if unreadable := config_check.unreadable(root.config):  # before anything else is read
        print("Configuration validation failed:", file=sys.stderr)
        for error in unreadable:
            print(f" - {error}", file=sys.stderr)
        return 1
    defaults = load_yaml(root / "metadata/config/shared/defaults/services.yaml").get("defaults", {})
    services = load_yaml(root / "metadata/config/shared/services.yaml").get("services", {})
    public_overrides = load_yaml(root / "metadata/config/public/dns/overrides.yaml").get("overrides", {}).get("services", {})
    private_overrides = load_yaml(root / "metadata/config/private/dns/overrides.yaml").get("overrides", {}).get("services", {})

    errors: list[str] = []
    for name, service in services.items():
        exposure = service.get("exposure")
        if exposure not in VALID_EXPOSURE:
            errors.append(f"{name}: invalid exposure '{exposure}'")
            continue

        normalized_exposure = EXPOSURE_ALIASES.get(exposure, exposure)
        dns = service.get("dns", {})
        if normalized_exposure in {"public", "hybrid"} and "public" not in dns:
            errors.append(f"{name}: missing public dns block")
        if normalized_exposure in {"private", "hybrid"} and "private" not in dns:
            errors.append(f"{name}: missing private dns block")
        if normalized_exposure == "private" and "public" in dns:
            errors.append(f"{name}: private service must not define public dns")

    errors.extend(validate_operational_fields(services))
    errors.extend(config_check.shared_firewall_rules(root.config))
    errors.extend(validate_runbooks(root))

    for scope_name, overrides in (("public", public_overrides), ("private", private_overrides)):
        for name in overrides:
            if name not in services:
                errors.append(f"{scope_name}: override references unknown service '{name}'")

    errors.extend(validate_secrets_catalog(root))
    errors.extend(validate_jump_hosts(root))
    try:
        errors.extend(operators_config.validate(root))
    except yaml.YAMLError as exc:
        errors.append(f"operators.yaml, or the inventory it is compared with: {reason(exc)}")
    try:
        errors.extend(ansible_login_keys.validate(root))
    except yaml.YAMLError as exc:
        errors.append(f"ansible-login-keys.yaml: {reason(exc)}")
    try:
        errors.extend(root_keys_config.validate(root))
    except yaml.YAMLError as exc:
        errors.append(f"root-keys.yaml, or the inventory it is compared with: {reason(exc)}")
    proxmox_errors, proxmox_pending, proxmox_warnings = validate_proxmox(root)
    errors.extend(proxmox_errors)
    for item in proxmox_pending:
        print(f"pending (DISCOVER: find it on the live system; DECIDE: the operator chooses): {item}")
    for item in proxmox_warnings:
        print(f"warning: {item}")
    try:
        dns_errors, dns_pending = dns_server_config.validate(root)
    except (KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        dns_errors, dns_pending = [f"dns-server.yaml: {reason(exc)}"], []
    errors.extend(dns_errors)
    try:
        errors.extend(vm_size_classes.validate(root))
    except yaml.YAMLError as exc:
        errors.append(f"VM size classes: {reason(exc)}")
    for item in dns_pending:
        print(f"pending (DISCOVER: find it on the live system; DECIDE: the operator chooses): {item}")
    try:
        size_pending = vm_size_classes.pending(root)
    except yaml.YAMLError:
        size_pending = []  # validate() above already reported the file
    for item in size_pending:
        print(f"pending (DISCOVER, see docs/specifications/technical-specification.md#vm-size-classes): {item}")
    try:
        ldap_errors, ldap_pending = identity_server_config.validate(root)
        ldap_warnings = identity_server_config.unknown_logins(root)
    except (AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        ldap_errors, ldap_pending, ldap_warnings = [f"directory.yaml: {reason(exc)}"], [], []
    errors.extend(ldap_errors)
    for item in ldap_warnings:
        print(f"WARNING: {item}")
    for item in ldap_pending:
        print(f"pending (DISCOVER: find it on the live system; DECIDE: the operator chooses): {item}")
    try:
        errors.extend(watcher_config.validate(root))
    except (AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        errors.append(f"watcher.yaml: {reason(exc)}")
    try:
        errors.extend(mail_config.validate(root))
    except (AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        errors.append(f"mail.yaml: {reason(exc)}")
    agent_errors, agent_pending = validate_agent_hosts(root)
    errors.extend(agent_errors)
    for item in agent_pending:
        print(f"pending (DISCOVER: find it on the live system; DECIDE: the operator chooses): {item}")

    print(f"Loaded {len(services)} shared services with default TTL {defaults.get('ttl', 'unset')}")
    if errors:
        print("Configuration validation failed:", file=sys.stderr)
        for error in errors:
            print(f" - {error}", file=sys.stderr)
        return 1

    print("Configuration validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
