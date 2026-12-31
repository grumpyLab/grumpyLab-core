# Pulling work: priority and blocking

**Kind:** specification  
**Audience:** Agents, and people who read the rules  
**Last updated:** 2026-12-26  
**Status:** Accepted  
**Scope:** Pulling work from the tickets: priority levels, claims, blocking and releasing, changing a level, and filing a new ticket  
**Normative:** Yes: the RFC 2119 and RFC 8174 keywords, in capitals, state what is required

One list of open tickets for people and agents: `make work-next`. It reads the GitHub Project named in the private configuration (`work-tracking.yaml`) and never writes to it. Three more commands [claim](#claims), [block](#blocked-tickets) and release a ticket, one [changes its level](#changing-a-level), and one [files a new one](#filing-a-ticket).

## Levels

Each ticket **MUST** have one Priority in the Project. The first level that fits counts, and the operator's word on a ticket beats these rules:

| Level | When |
|---|---|
| 1 Security and guardrails | Something is open now: a known weakness, a gap in a guardrail, an access or a secret. Planned hardening without an open gap is not level 1. |
| 2 Efficiency and unblocking | It makes the daily work faster or more reliable, or at least 3 open tickets of levels 1 to 3 wait for it, directly or through others. |
| 3 Dated deliverables | It has a deadline, or v1 needs it. |
| 4 Low | Everything else. |

The Project's views show a ticket's own level. `make work-next` shows its effective level, after the two rules below.

## Two rules

1. **A blocker counts as much as what waits for it.** It takes the highest level and the earliest deadline among the open tickets waiting for it, directly or through others.
2. **Due within 7 days moves up to level 2**, as does anything overdue. Through rule 1 this passes down to the blockers.

The list shows each raise and why, for example `L1<L4  raised: #7 waits for it (level 1)`, and marks an inherited deadline with `*`.

## Blocking

GitHub's own relation ("blocked by", "blocking"), also across repositories. A closed blocker no longer counts. A blocker you cannot read still counts, and is listed under PROBLEMS.

## Pulling a ticket

1. Run `make work-next WORK_ARGS='--who agent'` (or `operator`; both include tickets for `both`). Agents add `--json`.
2. An agent **MUST** take the first READY row: open, Status Todo, nothing open blocks it, and its question, if it has one, is answered. The order is effective level, then the earliest deadline, then the most tickets waiting for it ("frees 1, 5 waiting": 1 becomes ready at once, 5 wait in all), then the oldest.
3. It **MUST** claim it before any work, even before reading into the task: `make work-claim TICKET=REPO#N`. If another agent has it, the command says so, and you take the next one. Once it is yours, read its comments: an earlier holder may have left a branch, the state and an answer. Work under the [AI-PDLC loop](./ai-pdlc-specification.md). Agents **MUST** take work only from the project's own tickets ([from outside](#from-outside)).
4. Stuck, or finished and waiting for a review or a merge? [Block it](#blocked-tickets) and go back to step 1.
5. Not going on with it for another reason? `make work-release TICKET=REPO#N NOTE_FILE=.ticket-text/note.txt`, with why, and where it stands.

These three commands run on the host, like `make work-next`, and write only to the ticket and its item in the Project. They take your [identity](./ai-pdlc-specification.md#identity) from Git's author, so from the environment or the agent host's configuration. The operator adds `OPERATOR=1`.

An agent host that can't reach the Project yet gets its next ticket from the coordinator, who runs these commands for it under the Coordinator's own identity and says on the ticket which agent does the work.

## Claims

- **A claim is a comment**, "Claimed by: Agent A". Two agents can both set a field at the same moment, but comments have an order: the command writes the claim, waits a few seconds and reads all comments again. The earliest open claim has the ticket; any other is deleted again. Only then do Status (In Progress) and Holder change.
- **Who has a ticket:** `make work-next` shows the holder under IN PROGRESS. An agent **MUST NOT** work on a ticket that another agent holds.
- **A claim ends** when the ticket is blocked, released or closed. For the first two the ticket says which, in a comment that begins "Claim ended".
- **Only the accounts in the configuration count** (`accounts` in `work-tracking.yaml`), for claims and for questions, because anyone can comment on a public ticket.
- **A session that died** leaves its claim behind. A session with the same identity can release it, after it has made sure that the claim isn't another live session's. For another agent's claim that is the coordinator, 4 hours after the holder's last signed comment on the ticket at the earliest, and after a look at the session and its branch. The operator can do it at any time. An agent that works longer than that without a word **SHOULD** comment on the ticket.

## Blocked tickets

| What it waits for | Command |
|---|---|
| The operator: an approval, a decision, a merge, a credential | `make work-block TICKET=REPO#N NEED_FILE=.ticket-text/need.txt`, with the exact question or command in the file |
| The coordinator | the same with `FOR=coordinator` |
| Another ticket | `make work-block TICKET=REPO#N BY=REPO#M`, which sets GitHub's own relation |

Add `BRANCH=` with the pushed branch and `NOTE_FILE=` with the state, for the next agent. The command ends the claim and sets Status to Todo; Who stays as it is.

- **The texts come from files** that **MUST** be written with the editing tool, not with a shell command, into `.ticket-text/` at the top of your checkout. Git ignores the folder. A text can have several lines, up to 1000 characters in all. The command reads only a `.txt` or `.md` file of your own directly in that folder, no link, and refuses a private key, so a wrong path puts no secret on a ticket. It can't recognize other secrets, so a secret **MUST NOT** be written there.
- **`NEED='…'` and `NOTE='…'`** do the same for one line that quotes no gated command. The agent guard reads the command line: it would ask about the quoted command, and an unattended session can't answer.
- **No name with an `@`** in what goes onto a ticket as it is: a note, a branch, a reason, or the text of a new ticket. GitHub would notify that account, so the command refuses it. In backticks it is fine, and so is an e-mail address or an image's digest. The need goes onto the ticket in a fenced block, where GitHub notifies nobody.
- **Nobody is offered it.** `make work-next` lists every ticket that waits for the operator or the coordinator under BLOCKED, WAITING FOR AN ANSWER, most urgent first, with the question or command.
- **Resolved:** the operator [answers on the ticket](#the-operators-answer). Nothing else is needed. `make work-release TICKET=REPO#N NOTE_FILE=.ticket-text/answer.txt`, or with `NOTE='the answer'`, also lifts a block: the coordinator uses it for its own answers, and the operator can, with `OPERATOR=1`. A lifted ticket that nobody holds goes back to Status Todo, so it can be claimed, also when something else (such as GitHub's own Project workflow, on a pull request) changed its Status meanwhile. A ticket that waits for another ticket is ready again when that one is closed.
- **Lab facts:** the need goes into the Project, which is private and shows it on one line with `⏎` between the lines, and onto the ticket only in a `-private` repository. The note and the branch always go onto the ticket, so on any other ticket they follow the [rules for tickets](./ai-pdlc-specification.md#where-a-ticket-lives). An answer with lab facts goes into a ticket in the private repository.
- **A blocker that you find without holding the ticket:** add the relation on GitHub, so the blocker rises in everyone's list. `make work-next WORK_ARGS='--ticket REPO#N'` shows both trees; `(see above)` is a shared blocker, `(cycle: ...)` a loop to break.

## The operator's answer

**An ordinary comment by the operator on a blocked ticket is the answer,** written in the browser or on the phone, without a command or a keyword. `make work-next` then offers the ticket again, marked ANSWERED. `make work-claim` lifts the block, prints the question and the answer, and links the answer in the claim comment.

- **It is binding,** like the operator's word in a session, for decisions, facts and choices. It covers only what the question asked.
- **It is not a grant.** A Tier 3 command or other access that needs a [grant](./access-specification.md#grants) still needs one, whatever the comment says. A question that needs a grant says so.
- **The question MUST be complete.** It names the options and what each answer will lead to, so that a short "B" is enough and nobody has to guess what it allows.
- **The last word counts.** A later answer replaces an earlier one, and only an answer to the newest question counts. If it comes after an agent has claimed the ticket, the agent doesn't see it by itself, so it **MUST** read the comments again before a step that can't be undone.
- **A counter-question** is an answer too: the commands don't interpret text. The next agent reads it and blocks the ticket again with a better question.

What counts as the operator's comment:

- It comes from the operator's account (`operator_account` in `work-tracking.yaml`), after the question. Nobody else's comment counts, whatever it says.
- It has no line that begins with "Written by:", and none of these commands wrote it. A session that writes with the operator's account **MUST** [sign](./ai-pdlc-specification.md#identity) every text it writes. A signature in a quoted line (`>`) doesn't matter, because a quote reply repeats the question's.
- Nobody else edited it last, and neither the question nor the field Blocked changed after it. Otherwise the ticket stays blocked and is listed under PROBLEMS. A new comment by the operator settles it.

## From outside

Two lists of `make work-next` hold what comes from people outside the project ([rules](./ai-pdlc-specification.md#outside-tickets)). They show only when there is something in them, and nothing in them is ever READY or can be claimed.

- **FROM OUTSIDE, WAITING FOR TRIAGE:** open tickets by an account that isn't the project's, oldest first, also those not in the Project. The list names the account and never shows the title, because anyone can write one. A ticket leaves it when it is closed, or while an open project ticket has the line `From outside: REPO#N` for it.
- **FROM OUTSIDE, WAITING FOR APPROVAL:** project tickets with the label `outside`, a line "From outside:" or a link to an outside ticket, most urgent first, and why no approval counts: there is none, the approver's newest comment is something else or was edited, or the title or text changed after it. The operator's steps are in [Approve a ticket from outside](../runbooks/approve-an-outside-ticket.md).

The approvers are the logins under `approvers` in `work-tracking.yaml`. Without that list nothing from outside can be claimed. The commands stop if an App or another account that agents use is on it.

## Filing a ticket

Work that isn't done right away gets a ticket ([new work](./ai-pdlc-specification.md#new-work)). Look first for an open one that covers it. If there is none:

```
make work-file REPO=NAME TITLE='One line' BODY_FILE=.ticket-text/NAME.md PRIORITY=2 WHO=agent [BY=REPO#M,REPO#K]
```

- **It files it complete:** the issue, signed like the other commands' texts, its item in the Project with Status Todo, the [level](#levels) and Who, and GitHub's "blocked by" for each ticket in `BY`.
- **It checks before it writes:** the repository, the level (1 to 4), Who and the tickets in `BY`, which must be open, and in a public repository never private, because links go only from private to public. If a write fails once the issue exists, it says what is left to set.
- **The text** comes from a file in `.ticket-text/`, by the same rules as `NEED_FILE` [above](#blocked-tickets), up to 8000 characters. It says why, "Done when", "Who" and what it depends on.
- **Lab facts:** in a repository whose name doesn't end in `-private`, it scans the title and the text for private tickets and for the lab's values, the way `make publication-check` does, and refuses to file them; of the values it names the kinds it found, never the values themselves. It can't recognize everything, so whoever writes the text still [follows the rules](./ai-pdlc-specification.md#where-a-ticket-lives).
- It runs on the host like the other commands, and needs a login that may write the Project. Deadline is set by hand.

## Changing a level

```
make work-priority TICKET=REPO#N PRIORITY=3 NOTE_FILE=.ticket-text/why.txt
```

- **It sets the ticket's own [level](#levels),** 1 to 4, and writes a comment on the ticket with the old level, the new one and the reason. The reason **MUST** be given, with `NOTE='why'` or in a file, by the same rules as `NEED_FILE` [above](#blocked-tickets).
- **Before that, look whether it is needed:** a blocker already counts as much as what waits for it, and a deadline raises a ticket by itself ([two rules](#two-rules)).
- **It refuses** a closed ticket, one that isn't in the Project, the level that the ticket has already, and in a public repository a reason that names a private ticket or holds one of the lab's values. If the comment fails after the level is set, it says so.
- It needs no claim, and runs on the host like the other commands.

## The Project's fields

`make work-next` and the commands above read these fields; `work-tracking.yaml` has their names. Status, Who and Priority are single-select, Deadline is a date, Holder and Blocked are text. Blocked **MUST NOT** be edited by hand: an answer to the old text would no longer count. Without Holder and Blocked the three commands stop before they write anything.

The options of Status **MUST NOT** be changed through the API: that can replace all of them and empty the Status of every ticket. Holder and Blocked are fields of their own for this reason.

## Problems

PROBLEMS lists, grouped, every ticket without a priority, Who or Status, or missing from the Project; `--json` has each one. They **SHOULD** be fixed first when triaging.
