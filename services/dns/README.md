# OctoDNS integration

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-23

The DNS of the public and the private scope is kept as octoDNS YAML: the settings and one file per zone are in the configuration's `services/dns/`, and this folder of the core holds the Python packages octoDNS needs (`requirements.txt`).

- **Rules, providers, and commands:** [technical specification, DNS](../../docs/specifications/technical-specification.md#dns).
- **Changing a zone, undoing a change, bringing in a zone:** the runbook [Change a DNS zone](../../docs/runbooks/change-a-dns-zone.md).
- **The private servers:** [technical specification](../../docs/specifications/technical-specification.md#private-dns-servers) and the runbook [Converge the private DNS server](../../docs/runbooks/converge-dns-server.md).
- **`public` and `private`:** the [designation model](../../docs/specifications/data-specification.md#environment-and-designation-model).
