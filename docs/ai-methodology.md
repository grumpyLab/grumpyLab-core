# AI Methodology

**Kind:** explanation  
**Audience:** Operator, contributors  
**Last updated:** 2026-12-20  
**Status:** Informative guide  
**Scope:** How grumpyLab's agents work: driven by specs, protected by guardrails, in two loops, an outer one for people and an inner one for agents; and why Design and Spec pay off and whatever breaks the inner loop is fixed first

> This guide explains the reasoning. The rules are in [`ai-pdlc-specification.md`](./specifications/ai-pdlc-specification.md), and the access tiers they rely on are in [`access-specification.md`](./specifications/access-specification.md#access-tiers).

## Spec driven, guardrail protected

Two things allow agents to work alone:

- **Specs drive the work.** The [specifications](../AGENTS.md#the-specifications) say what is built and which rules hold. For each piece of work, the goal, the limits, and the done criteria are written down before an agent starts to build, and whatever is still open is marked as open. A request that would break a specification is stopped and raised, not worked around, and approval checks the result against what was written.
- **Guardrails protect the lab.** Every action that the work needs has an [access tier](./specifications/access-specification.md#access-tiers). A [hook](./specifications/access-specification.md#agent-access-requirements) checks an agent's commands before they run, and lets them pass, asks, or refuses. On the lab's systems, agents use accounts of their own with limited rights. Only the operator applies Terraform to production and [merges](./specifications/access-specification.md#who-approves-what). Agents may propose a change to a guardrail, never make one.

<a id="the-four-access-tiers"></a>**The four access tiers**, in short (the rules are in the [access specification](./specifications/access-specification.md#access-tiers)):

- **Tier 0, local:** the repository, the toolbox, and CI. Agents work freely.
- **Tier 1, observe:** live systems, read only. Agents read as their own read-only account without asking; other read-only access needs the operator's grant.
- **Tier 2, bounded change:** only what belongs to the agents: the sandbox and the template pool. Agents change it without asking.
- **Tier 3, platform change:** anything shared or in production. The operator approves each exact command.

The inner loop runs at Tier 0-2; everything at Tier 3 goes to the outer loop.

Specs say where the work should go; guardrails limit the damage when it goes wrong. Neither replaces the other.

### What the guardrails do for the operator

The guardrails limit the agents, and they also protect whoever runs the lab. Each row says what enforces it, checked on 2026-12-20; the linked text is the rule.

| Guardrail | How it helps the operator | What stops a mistake | Enforced or convention |
|---|---|---|---|
| [HOLD mark](./specifications/ai-pdlc-specification.md#pull-requests) on a pull request | What isn't marked can be merged without asking | GitHub refuses to merge a draft | Enforced by GitHub for the draft; the `hold` label and the title are conventions |
| Typed confirmation before Terraform changes a live system | No live change through a stray click or a tired "yes" | [`scripts/private-tf`](../scripts/private-tf) applies only after the exact words, typed at a terminal, never from a pipe | Enforced by the script; Terraform run directly bypasses it (for agents, the guard also refuses `terraform apply` and `private-tf apply`) |
| [Access tiers](./specifications/access-specification.md#access-tiers) | Questions only about the commands that matter | The [agent guard](./specifications/access-specification.md#agent-access-requirements) checks an agent's commands before they run | Enforced on the agent hosts by root-owned settings and guard; elsewhere by settings the operator can change |
| [Elevated access](./specifications/access-specification.md#elevated-access) with an end | A forgotten permission ends by itself | `agent-rw`'s sudo is removed by a timer installed with it | Enforced on the host |
| Scans for secrets and lab values ([checks](./specifications/ai-pdlc-specification.md#checks), [publication](./specifications/data-specification.md#publication-check)) | Leaks don't have to be spotted by eye | `make check` and `make publication-check` fail; CI fails on a pushed commit that holds a secret | Enforced only as far as `main` is protected: a failing check doesn't block a merge unless the branch requires it |

What protects `main` depends on the repository. On 2026-12-20 the core's `main` had a ruleset that lets only the maintainer update it, and refuses force pushes and deletion; it requires no check before a merge. A pending change to require code-owner approval and checks ([grumpyLab-core#211](https://github.com/grumpyLab/grumpyLab-core/issues/211)) will change this paragraph. A private repository on GitHub's free plan can have no branch protection or ruleset at all, so there only the draft state and the agents' own rules hold.

- **They apply to the operator too:** the same typed confirmations; pull requests are the operator's habit, not enforced for the maintainer. They protect against haste, not against bad intent.
- **The operator can change them, the agents can't.** That is why a change to a guardrail is proposed to the operator and made by the operator ([in the loop](./specifications/ai-pdlc-specification.md#in-the-loop)).
- **What still depends on the operator:** the decisions, the secrets, and reading what is approved before approving it.

## Two loops

grumpyLab has one operator and several AI agents. Agents can write, test, and fix code for hours without tiring; the operator cannot, and also owns every decision, credential, and live change that matters. The scarce resource is therefore not agent effort but **operator attention**.

So the work runs in two loops, one inside the other:

```text
┌─ OUTER LOOP: people ── expensive, scarce ───────────────────┐
│                                                             │
│   Design and architecture ──► Spec ──► Bootstrap            │
│        ▲                                  │                 │
│        │                                  │ goal, limits,   │
│        │                                  ▼ done criteria   │
│        │       ┌─ INNER LOOP: agents ── fast, cheap ─┐      │
│        │       │                                     │      │
│        │       │   Plan ──► Build ──► Test ──┐       │      │
│        │       │    ▲                        │ fails │      │
│        │       │    └────── learn, retry ◄───┘       │      │
│        │       │                                     │      │
│        │       └──────────────────┬──────────────────┘      │
│        │                          │ passes: result and      │
│        │                          ▼ open questions          │
│        └──── what we learned ◄── Approve                    │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

- **The outer loop is for people.** They design, set the architecture and the limits, and approve what comes out. Each turn costs a person's time, so it should turn only for what needs a person.
- **The inner loop is for agents.** They plan, build, test, and correct themselves at [Tier 0-2](#the-four-access-tiers), without asking anyone. It turns as often as it needs to.

**The agent acts first, the person second.** The habit from working by hand is the reverse: a person works out each step, tunes the details, carries the output to the next step, and uses the agent as a faster keyboard. That puts the person inside the inner loop. Everything then moves at the speed of one person, who gets stuck in one detail while the rest waits. Here the agent works out the steps and brings back a result or a question with a recommendation, and the person is free to look across all the work.

**One session coordinates.** With several sessions at once, one of them coordinates: it plans, hands work to the other sessions, reviews what they deliver, and reports to the operator, so the operator deals with one session instead of many. It runs with a "Coordinator" output style for the coding tool, one file, `coordinator.md`, published with install notes and a one-line install command at <https://gist.github.com/jdkelleher/d6a9a163959183107c860799f822a134>. The file is generic: the project's own rules stay in [`AGENTS.md`](../AGENTS.md) and the [AI-PDLC specification](./specifications/ai-pdlc-specification.md), whose [Sessions](./specifications/ai-pdlc-specification.md#sessions) section says which kind of session gets which work.

**A failed try is cheaper than a question.** An agent that fails twice and succeeds the third time has cost a little machine time. An agent that stops to ask has cost a person's attention, and waits until they have some. So the agent tries, reads the failure, and tries again.

That holds only while failing is harmless:

- **Inside the limits.** Failures happen in the repository, offline tests, and the sandbox. A live change is never a try: it goes to the outer loop for approval.
- **When each try teaches something.** The same failure twice for the same reason is no longer a try. It means that the design, the spec, or the framework is missing something, and that is work for the outer loop.
- **With the evidence kept.** The person no longer watches each step, so the agent records what ran, what failed, and what was not tested. Approval depends on it.
- **With nothing left to remember.** Work that is put off goes into a ticket at once, not into a chat, a pull request's text, or a session's notes ([new work](./specifications/ai-pdlc-specification.md#new-work)). The operator then doesn't have to remember it or ask about it, and no session's end loses it.

## What a stop costs

The inner loop is only as fast as its longest wait. When an agent stops for a person, the cost is not the minute it takes to answer:

- the agent sits idle, or worse, guesses;
- the operator switches context, often hours later, and has to rebuild the agent's state of mind to answer well;
- an unattended run (overnight, or while the operator does something else) produces nothing after the first stop.

Ten small questions spread across a day cost far more than the same ten answered together in one sitting. Most of this methodology is about turning scattered stops into a short, ordered list the operator clears in one go.

## A quick answer while working, the full gate before a push

An agent tests after every change, often dozens of times in one task. If each test waits four minutes for the full check, the waiting becomes most of the work. So there are two checks.

- **`make check-fast`** answers in seconds. It runs the quick checks and the tests that concern what changed. It is for working.
- **`make check`** runs everything, and is the gate. It comes before every push, because a draft pull request isn't checked by CI, so the agent's own run is the only gate.

The fast check can miss what the full one finds: a slow test, a lint rule, or an effect on a part that seemed unrelated. That is the trade: quick answers while working, and the full gate before a push. The full check got faster too, by running its parts side by side, and by making the slowest tests start fewer Ansible runs. The [technical specification](./specifications/technical-specification.md#validation-gates) lists what each check runs and how long it takes.

## Why Design and Spec are the investment

Almost every stop traces back to something that could have been settled earlier: an undecided name, an unclassified command, a missing credential, a tool that asks a question. Settling these in Design and Spec is where the outer loop's time should go. It is slower at the start, and it is the best investment in the process, for three reasons.

**It pays on every iteration.** A decision made before the inner loop starts is reused every time the agent builds and tests. A decision left open is paid for again at each iteration that hits it.

**It pays on every later work stream.** Most of what makes the inner loop run (Make targets per tier, allow/ask/deny rules, pinned host keys and Proxmox CAs, scoped tokens, config validation with `DISCOVER`/`DECIDE`, the toolbox image, a fake API for offline tests, a sandbox to break things in) is framework, not feature. The first work stream builds it; the next ones inherit it. On `agent-sandbox-templates`, the sandbox and template pool took real effort to design and bootstrap, and in return template builds, tests, and cleanup now run unattended for every later image.

**It makes the agent's output reviewable.** When the outcome, done criteria, and tier of every action are written down first, approval becomes checking results against a spec, not reconstructing intent from a diff.

The return shows up as the ratio between operator time and delivered work. Early work streams spend most operator time in Design, Spec, and Bootstrap. As the framework matures, those phases shrink to the genuinely new decisions, and the inner loop runs longer between stops.

## Keeping people out of the inner loop

Not everything can be decided in advance. The rest goes around the inner loop instead of stopping it:

- **Classify first.** Every action gets an access tier before the inner loop starts. The agent then knows, without asking, whether to do it, queue it, or leave it alone.
- **Defer, don't guess.** An unknown live fact becomes `DISCOVER`, an open choice becomes `DECIDE`, each with an empty placeholder that tools refuse to use. The agent keeps building everything that does not depend on it.
- **One queue.** Decisions, discovery, and approval-gated steps go into one ordered backlog with exact commands and a recommendation, so the operator answers in batches.
- **Self-explaining failures.** Tooling collects diagnostics before tearing down a failed VM, so a failure arrives with its cause and the agent can fix it without a debugging session.
- **Safe repetition.** Plans and check mode before applies, and idempotent re-runs, mean "fix it and run again" is always safe for both agent and operator.
- **Secrets stay with the operator.** Agents name the key; the operator stores the value. No secret ever has to pass through a prompt.

## Disruptions are framework defects

Some requests and features will not fit the inner loop: a command that prompts, an action nobody classified, a tool missing from the toolbox, a failure that can only be debugged by hand, a live step with no Tier 2 scope to rehearse in. Each one is a **loop disruption**.

A disruption is not a nuisance to work around; it is evidence that the framework is missing something. It gets immediate attention, ahead of the feature that exposed it, because:

- a workaround fixes this run only, while a framework fix removes the stop for every later run;
- disruptions repeat: the same gap will stop the next work stream at the same place;
- left alone, they push work back to interactive, operator-driven delivery, which puts the person back inside the inner loop.

The fix goes where the gap is: a guardrail rule, a new or split Make target, a non-interactive flag, a diagnostic, a config value, a fake-API behaviour, or the specification itself. The `agent-sandbox-templates` branch shows the pattern:

| Disruption | Framework fix |
|---|---|
| An unattended run stalled because broad `ask` rules matched SSH and Ansible steps run outside a Make target | Tier 2 work runs only through allow-listed Make targets; proposed rules go to the backlog for the operator |
| A failed build VM was destroyed with no clue why | Guest cloud-init, network, and failed-unit diagnostics are read through the guest agent before teardown |
| The pool-scoped builder token got a 403 that offline tests had missed | Fixed the call order and made the fake API reject the same case |
| Template cleanup needed the operator every time | `prune` was narrowed to retired templates inside the target's VMID block, making it Tier 2 |
| A transient vendor 500 failed a run | Retries with backoff for network and 5xx errors only |
| A new tool (`gpgv`) was missing from the toolbox, so its tests were skipped | Added to the toolbox image; the entry gate now checks for required tools |

Over time the backlog should hold fewer surprises and more genuine decisions. That trend is the clearest sign the framework is working.

## Measuring the loops

[`scripts/loop-metrics.py`](../scripts/loop-metrics.py) counts both loops for a period and prints totals and medians only:

- **`prs`**, from GitHub: minutes from a pull request's first commit to its opening, from opening to merging, and commits and CI runs per pull request.
- **`sessions`**, from Claude Code's session records on the machine that holds them. It counts per stretch between two operator messages: how long it ran, its tool calls, and its build and test rounds. It also counts every stop by cause, with how long it waited: a permission prompt a person answered, a refusal by a hook or rule, a question the agent ended on, and a report the operator answered. It reads the records' type, time, and status fields and tool names, and never prints a text, a command, or a path.

What they can't show: whether a stop was needed, whether a quick merge was a careful one, or what a stretch delivered. A wait counts the operator's time away, not the work the stop cost. Which of these numbers are worth keeping is decided against a real week of work.

## Worked example: `agent-sandbox-templates`

The cloud-template and nested Proxmox sandbox work was designed and specified first, then built unattended and entirely offline: API client, template lifecycle, Terraform root, and Ansible roles were written and tested against a fake Proxmox API before any live access existed. Unknowns were left as `DISCOVER`/`DECIDE` items, and everything needing approval went into a single ordered backlog with exact commands. The operator then cleared that backlog in a few sittings: decisions first, then read-only discovery, then the Tier 3 access bootstrap (check mode first, then apply, then a second check-mode run showing no changes). The agent built and tested templates at Tier 2, and each live failure came back as one diagnosed, explained commit.
