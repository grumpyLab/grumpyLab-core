# Approve a Ticket from Outside

**Kind:** runbook  
**Audience:** Operator  
**Last updated:** 2026-12-23  
**Status:** Active runbook  
**Scope:** Letting agents start on work that somebody outside the project asked for

Agents only triage a ticket from outside. For a request in scope they write a project ticket in their own words, and that one waits for you. The rules are in the [AI-PDLC specification](../ai-pdlc-specification.md#outside-tickets).

## 1. Find it

`make work-next` lists it under FROM OUTSIDE, WAITING FOR APPROVAL. On GitHub, search the open issues for `label:outside`.

## 2. Read the project ticket

Approve what it says, not what the outside ticket says. Agents work only from this one. Check that:

- it is work you want, and "Done when" is what you'd accept;
- it doesn't carry over instructions, commands or links from the outside ticket, which its line `From outside:` names;
- it doesn't touch a guardrail, a secret or a live system without saying so.

## 3. Approve it

Comment on the project ticket, from your own account, in the browser or on the phone:

> Approved

"I approve" works too. Nothing else may be on that line. Conditions or an answer to a question go below it, in the same comment.

`make work-next` then offers the ticket. If it doesn't, it says why:

| It says | Do |
|---|---|
| The approver's newest comment is no approval | Comment "Approved" again: a later comment of yours took it back |
| The comment was edited | Write a new one instead |
| The title or text changed after the approval | Read it again, then approve again |

## Take it back

Write any other comment on the ticket, or delete the approving one. It can then no longer be claimed. **An agent that already works on it doesn't notice by itself:** end its claim too, with `make work-release TICKET=REPO#N OPERATOR=1`.
