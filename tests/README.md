# Tests

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2027-01-01

`make test` runs every test here with [`run.py`](run.py), and `make check` runs them with the other gates. One module: `scripts/toolbox python3 tests/run.py test_NAME.py`. Always start it with the runner: many modules started directly (`python3 tests/test_NAME.py`) run no test and still end without an error.

## The invented lab

Tests that need names or addresses use this one invented lab, never the real one ([publication](../docs/specifications/data-specification.md#publication)). Add to it here before using a new name.

| What | Invented value |
|---|---|
| Domain | `lab.example.com` |
| Hypervisors | `hv01`, `hv02`, `hv03` |
| Jump host | `gate01` |
| Infrastructure VMs | `infra01`, `infra02` |
| Primary network | `192.0.2.0/24`: hosts `.5` and up, build addresses `.200` and `.201`, the sandbox host `.60` |
| Second network | `198.51.100.0/24` |
| DMZ network | `203.0.113.0/24` |
| Sandbox NAT network | `10.10.0.0/24` |
| Other private ranges | `172.20.0.0/16`, where a test needs an address that is private but not in the lab |
| MAC addresses | `02:00:00:00:00:01` and up (locally administered) |

The documentation networks (RFC 5737) are used wherever the code accepts any address. A test that checks that a range is private uses the two private ranges above.
