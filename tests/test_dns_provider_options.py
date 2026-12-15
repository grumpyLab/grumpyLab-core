"""Provider options in the zone files sit under a key that the target provider reads.

octoDNS keeps per-record provider options under `octodns:`, each provider
under its own fixed key: octodns-cloudflare reads `octodns: cloudflare:`.
Options under any other key, such as the provider's name in config.yaml, are
silently ignored. That is how `proxied: true` went unread for a while.
"""

from pathlib import Path
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
import configuration  # noqa: E402  (the configuration the tests are given)
CONFIG = configuration.path("services/dns/config.yaml")
ZONES = configuration.path("services/dns/zones")
TEMPLATE = configuration.path("metadata/config/shared/templates/service-record.yaml.j2")
DEFAULTS = configuration.path("metadata/config/shared/defaults/dns.yaml")

# octoDNS's own record-level keys (octodns.record.base.Record).
CORE_KEYS = {"ignored", "excluded", "included", "healthcheck", "lenient"}
# The key each provider class reads; None for providers that read none.
# octodns-cloudflare: record.octodns.get('cloudflare', {}).
PROVIDER_KEYS = {
    "octodns_cloudflare.CloudflareProvider": "cloudflare",
    "octodns.provider.yaml.YamlProvider": None,
    "octodns_bind.Rfc2136Provider": None,
}


def records(zone_data: dict) -> list[tuple[str, dict]]:
    """(name, record) for every record in a zone file; a name may hold a list."""
    found = []
    for name, value in (zone_data or {}).items():
        for record in value if isinstance(value, list) else [value]:
            found.append((name, record))
    return found


def unread_options(zone_data: dict, provider_classes: list[str]) -> list[str]:
    """The `octodns:` keys in a zone that none of its target providers read."""
    allowed = set(CORE_KEYS)
    for cls in provider_classes:
        if cls not in PROVIDER_KEYS:
            return [f"unknown provider class {cls}: add the key it reads to PROVIDER_KEYS"]
        if PROVIDER_KEYS[cls]:
            allowed.add(PROVIDER_KEYS[cls])
    errors = []
    for name, record in records(zone_data):
        for key in sorted(set((record or {}).get("octodns") or {}) - allowed):
            errors.append(f"{name or '@'} {record.get('type')}: octodns.{key} is read by no target "
                          f"(allowed: {', '.join(sorted(allowed))})")
    return errors


def zone_targets() -> dict[str, list[str]]:
    """Each zone in config.yaml with its target providers' classes."""
    config = yaml.safe_load(CONFIG.read_text())
    providers = config["providers"]
    return {zone: [providers[target]["class"] for target in spec.get("targets", [])]
            for zone, spec in config["zones"].items()}


class ProviderOptionTests(unittest.TestCase):
    def test_every_zone_file_uses_keys_its_targets_read(self):
        targets = zone_targets()
        for path in sorted(ZONES.glob("*.yaml")):
            zone = path.stem + "."
            with self.subTest(zone=zone):
                self.assertIn(zone, targets, f"{path.name} has no zone in {CONFIG.name}")
                self.assertEqual(unread_options(yaml.safe_load(path.read_text()), targets[zone]), [])

    @configuration.real_configuration  # this installation's public zone and its services
    def test_the_public_records_are_marked_for_cloudflare(self):
        public_zone = yaml.safe_load(DEFAULTS.read_text())["dns_defaults"]["public_zone"]
        data = yaml.safe_load((ZONES / f"{public_zone.rstrip('.')}.yaml").read_text())
        proxied = {name: record["octodns"]["cloudflare"]["proxied"]
                   for name, record in records(data) if "octodns" in record}
        self.assertEqual(proxied["grafana"], True)
        self.assertEqual(proxied["status"], True)

    def test_a_key_the_provider_does_not_read_is_found(self):
        cloudflare = ["octodns_cloudflare.CloudflareProvider"]
        wrong = {"www": {"type": "A", "value": "192.0.2.1", "octodns": {"cloudflare_public": {"proxied": True}}}}
        self.assertEqual(len(unread_options(wrong, cloudflare)), 1)
        right = {"www": {"type": "A", "value": "192.0.2.1", "octodns": {"cloudflare": {"proxied": True}}}}
        self.assertEqual(unread_options(right, cloudflare), [])
        # The same option is read by nobody in a zone that only goes to YAML.
        self.assertEqual(len(unread_options(right, ["octodns.provider.yaml.YamlProvider"])), 1)
        self.assertEqual(len(unread_options(right, ["example.Provider"])), 1)

    def test_the_record_template_writes_the_key_cloudflare_reads(self):
        service = {"exposure": "public",
                   "dns": {"public": {"hostname": "www", "type": "A", "value": "192.0.2.1", "proxied": True}}}
        text = jinja2.Template(TEMPLATE.read_text()).render(scope="public", service=service, defaults={"ttl": 300})
        rendered = yaml.safe_load(text)
        self.assertEqual(rendered["www"]["octodns"], {"cloudflare": {"proxied": True}})
        self.assertEqual(unread_options(rendered, ["octodns_cloudflare.CloudflareProvider"]), [])


if __name__ == "__main__":
    unittest.main()
