# Why grumpyLab Exists

**Kind:** explanation  
**Audience:** Anyone deciding whether to read further, use parts of it, or run one  
**Last updated:** 2026-12-15  
**Status:** Accepted  
**Scope:** The problem grumpyLab answers, what it is and isn't for, the choices that shape it, why agents work and a person decides, and what it asks of whoever runs it

## The problem

A home lab grows the way most infrastructure grows: one host at a time, each set up by hand, each a little different. After a while nobody can say exactly how a host came to be as it is. Hosts drift from what was intended. Keeping every one patched and secure takes more time with each host added. Changing the design gets harder, because every change touches hosts that were set up differently. And the hardest question goes unanswered: if this broke tonight, could it be built again, and how long would that take?

grumpyLab is one answer to that. The aim is that every host, network rule, name, and secret reference is described in Git. Tools build and converge the hosts from that description, and the same tools check that what runs still matches it.

## What it is for, and what it isn't

It is a working platform first: it runs real services for the person who owns it. It is also built to be shared. The rules and the code are public, while everything that describes one installation (its names, addresses, state, and open weaknesses) stays in a private configuration. Both readers are served on purpose: whoever runs an installation gets security and privacy, and whoever wants to learn from it gets the whole method without anyone's private details. The names in the public documents belong to an invented [example lab](./example-lab.yaml).

It is also a place to learn. Running it sharpens the way its owner thinks through a design, solves problems, and keeps skills current. The time it takes is spent on purpose, as an investment, not as a cost to cut.

It is not meant to put every workload into Kubernetes, treat containers as the answer to every service, make one-off manual changes normal, make public services depend on private identity, or prefer novelty to clarity. Those are its [non-goals](./specifications/architecture-specification.md#non-goals).

## The choices that shape it

**Git is the source of truth.** If something is not in the repository, it is not part of the platform. Changes go through reviewed pull requests, and the live state is checked against the repository rather than the other way round. That is what keeps drift visible: a difference is either a change waiting to be written down, or a defect.

**Small blast radius.** The network is divided into trust zones, foundational services such as DNS and the directory run on plain VMs close to the recovery path, and every machine and agent identity can do only what its job needs. A mistake or a compromise should reach as little as possible, and the parts needed to recover should depend on as little as possible.

**Rebuild from nothing.** The goal is that the whole platform can be built again from bare hardware, a Git repository, and a few secrets kept offline. It comes from experience of building and running critical platform for decades, and from wanting automation first, from end to end. Every layer is built so that it can be rebuilt, and only data that cannot be recreated is restored. The [bootstrap order](./specifications/bootstrap-order-specification.md) writes down the order of that rebuild, and the full test of the platform is doing it.

**Tradeoffs it accepts.** Clarity comes before novelty, recoverability before abstraction, written boundaries before habit, and tools that each do one job before one tool for everything. NFSv3 has shaped a network of several segments: storage traffic stays on its own segment, so the storage appliance and the hypervisors have a leg in more than one, which costs complexity and keeps isolation. Foundational services stay close to the recovery path, not deep inside other orchestration. Git-reviewed, repeatable work wins over a quicker manual change, and architecture, implementation, and data models are kept in separate specifications so that they drift less.

## Agents work, a person decides

Agents write, build, and test most of the changes. A person decides what is built, approves what reaches anything shared or in production, and merges. The aim is to learn how to work this way well: to let one person's time reach further by handing the steps to agents and keeping the decisions. The agents work from written specifications, inside guardrails and access tiers that limit what each one can touch, and they bring back a result or a question with a recommendation. How that works, and what stays with people, is in the [AI methodology](./ai-methodology.md) and the [AI-PDLC specification](./specifications/ai-pdlc-specification.md).

## What it asks of whoever runs it

It asks for time and attention up front. Designing and specifying before building is slower at first; it pays back on every later change, and every later piece of work inherits the framework the first one built. It asks for discipline: no quick fix by hand that is not written down afterwards. And it asks the person in charge to stay in charge: to read what the agents bring back, decide, and accept the consequences.

For its owner, that is the point. For anyone else, the rules and the code are there to read, to borrow from, or to start an installation of their own from the example configuration.
