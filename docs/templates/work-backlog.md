# <Work stream>: Backlog

**Status:** Working backlog for branch `<branch>`  
**Intended path:** `docs/<work-stream>-backlog.md`  
**Last updated:** YYYY-MM-DD  
**Audience:** Operator, agents  
**Scope:** Everything `<work stream>` needs that requires a decision, live discovery, or approval. Retire this file once every item is done or moved to tickets.

> **Not for new work since 2026-12-13:** open work goes into [tickets](../ai-pdlc-specification.md#tickets). The template stays for its content rules.
>
> Template for the work backlog required by [`ai-pdlc-specification.md`](../ai-pdlc-specification.md#work-backlog). Copy it to the intended path, replace the `<…>` placeholders, and delete sections that do not apply. Remove this note.

State what was built and what has not run live yet. Items are in dependency order; later items depend on earlier ones.

## 1. Review

- [ ] Review the commits on `<branch>` and the [validation record](#validation-at-hand-off).
- [ ] Delivery shape: <one PR or several, and why>.

## 2. Decisions (`DECIDE`)

- [ ] **<Decision>:** <options and evidence>. Recommendation: <option and why>.

## 3. Discovery (`DISCOVER`, Tier 1)

- [ ] **<Live fact>:** <what is unknown, why it matters, and the read-only command or check that settles it>.

## 4. Access window

- <Grants this work needs ([Tier 1 catalog](../access-specification.md#tier-1-catalog) entries that do not run as `agent-ro`, [elevated access](../access-specification.md#elevated-access) of at most 72 hours), with the operator's quoted words, and when each expires.>

## 5. Tier <2 or 3>: <step> on <target>

Preconditions: <earlier items, access>.

```bash
<plan or check-mode command>
<apply command>
```

- Expected result: <what changes and how to verify it>.
- Record afterwards: <decision date, secret to store under which key, key or CA to pin>.
- [ ] <Done YYYY-MM-DD: result.>

## 6. PRs

- [ ] Push and open the PR(s) once the operator confirms the result.

## Follow-ups (not blocking)

- [ ] <Item, and where it will be tracked.>

## Proposed `.claude/settings.json` changes

Not applied; the operator applies them.

```json
{
  "allow": [],
  "ask": [],
  "deny": []
}
```

## Validation at hand-off

- `make check`: <result, test counts, skips and why>.
- `make config-validate`: <result and pending `DISCOVER` / `DECIDE` items>.
- Not exercised live: <everything that has not run against real infrastructure>.
