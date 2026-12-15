# Tests

`make test` runs every test here; `make check` runs them with the other gates.

## The invented lab

Tests that need names or addresses use this one invented lab, never the real one ([publication](../docs/data-specification.md#publication)). Add to it here before using a new name.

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

Some tests still read the real configuration through `Config(ROOT)` and use its values, such as the sandbox's NAT network or the build node. They move to their own test data with step 6 of the repository split.
