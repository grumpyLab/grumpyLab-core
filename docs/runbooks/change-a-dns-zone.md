# Change a DNS Zone

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2027-01-01  
**Status:** Active runbook  
**Scope:** Changing records, undoing a change, and bringing a zone in from an existing BIND server

How the zones are kept, which provider serves which, and what each command does: [technical specification, DNS](../specifications/technical-specification.md#dns). Names here are examples. Applying is Tier 3.

## Change records

1. Edit the zone's file under `services/dns/zones/` in the configuration, on a branch. Validate it with `make config-validate` and `make dns-validate`.
2. Merge it through a pull request, and update your checkout of `main`.
3. Plan it from `main`: `make dns-plan`. The plan shows your change and nothing else. Its last line is the command that applies it. Without that line there is nothing to apply, or the configuration lacks `enable_checksum: true`; the plan then says so.
4. Apply it with that command, `make dns-apply DNS_CHECKSUM=<64 characters>`. If it says that the checksum doesn't match, something changed since the plan: go back to step 3.
5. Check that the changed names resolve: from a public resolver for the public zone, or from a client of the private servers for the private one, for example `scripts/toolbox dig +short www.example.net @192.0.2.53`.

**If the plan shows more than your change,** someone changed the provider in between: stop, and settle that first. If the plan deletes a record that another tool keeps, put the record into the zone file with `octodns: ignored: true`; octoDNS then leaves it alone.

## Undo a change

A change is undone the way it was made, through Git and a plan, never by editing the provider by hand.

1. Restore the zone file as it was, in a new commit on a branch: `git revert <commit>`, or `git checkout <commit>~1 -- services/dns/zones/example.net.yaml`.
2. Go through steps 1 to 5 above. The plan must show exactly the reverse of the change.

If the private DNS server itself has to go back, see [Converge the private DNS server](./converge-dns-server.md#10-roll-back).

## Bring in a zone from an existing BIND server

Until the new servers are live, the old one is the reference, and the file here is a copy of its zone that may drift. Work on a branch.

1. Export the old server's zone files, for example `primary/db.lab.example.net`.
2. Convert the zone: `scripts/import-bind-zone.py <zone file> services/dns/zones/lab.example.net.yaml --origin lab.example.net`.
3. For the public zone, `make dns-migrate` writes the records that the provider serves now into `services/dns/zones/`. It changes nothing at the provider.
4. Read the difference in Git, then go through steps 1 to 5 above.
