# How We Got Here

**Status:** Finished record  
**Intended path:** `docs/journey/how-we-got-here.md`  
**Last updated:** 2026-12-13  
**Audience:** Anyone who finds the repository; new agent sessions; the operator, later  
**Scope:** How grumpyLab got here, from April to December 2026: turning points, mistakes and what they taught

This chapter is a record, not a changelog. It ends on 2026-12-13 and stays as it is; [Journey So Far](../journey.md) lists it with any chapter that follows. The repositories that carry grumpyLab from now on start with a fresh history, so this chapter stands in for the history they lack.

## 1. The lab before April 2026

grumpyLab did not start from an empty rack. The lab began in the 2010s as a hypervisor and NFS server, and moved halfway across the country in 2021. After the move it expanded to several hypervisors, and storage was added as it grew. When the first commit was made on 2026-04-04, it was three Proxmox VE hypervisors, a pair of OPNsense firewalls in high availability, a Synology NAS serving NFS, and the VMs on them. The VMs did not use cloud-init: somewhat tarnished gold images were cloned and then changed by scripts. Upkeep was a combination of SaltStack, cron and laziness. The private DNS was managed with a Makefile, helped along by scripts, and the public DNS zone was kept in a small repository of its own, applied with OctoDNS.

The first commit, about a hundred files, described that lab rather than changing it: hosts, network segments, service defaults, inventory, a Terraform root, and two notes, one on moving the public DNS zone's repository in and one on moving from SaltStack to Ansible. On the same day the project got its Apache 2.0 license.

## 2. Foundations in April, then a long pause

Most of April went into structure and documents. The repository was reorganised around three scopes, private, public and hybrid, which say who can reach a service. A bootstrap toolbox, a container with the tools every later step needs, was added along with its quick start. The secrets design leaned toward Bitwarden, and on 2026-04-24 the first leak protection came in: `gitleaks`, before a commit and in CI.

The architecture specification arrived on 2026-04-06, two days after the first code, though it should have come first. That became a rule: from December, every change has to comply with the specifications, and a request that would break one is stopped and raised rather than worked around.

A cloud coding agent did some of the early work. Not all of it stuck: on 2026-04-05 it removed Rundeck from the toolbox and, in a second task the same day, put it back.

Then almost nothing happened. After 2026-04-25 the history holds one commit until December. The repository described the lab; the first live runs it records are from December.

## 3. From SaltStack to Ansible

The April migration note mapped the SaltStack states to Ansible: baseline packages, users, firewall, mounts and updates became roles, and the shell scripts that rebooted hosts in order became orchestration playbooks. The note kept one rule above the rest: no host is renamed on the way.

The starter roles from April met real hosts only in December, and the first meeting found a clash. An emergency account carried over from the old SaltStack defaults had user ID 1000, which cloud images give to their own first user, so the baseline failed on every new cloud VM. The fix was a rule rather than a patch: accounts the framework manages get IDs from a block of their own, from 65536 upward. Existing hosts and the directory were renumbered the same day.

On 2026-12-12 the Ansible side got its present shape: one base for every Linux host, with platform and service layers on top, so that a new host type adds a layer instead of copying the base.

## 4. Agents: the loop, the guard, the sandbox

Work restarted on 2026-12-07, and from then on one operator decided while several AI agents did most of the writing and testing. In the seven days to 2026-12-13 the history gained 360 commits and 94 merged pull requests, 83 of them in the three days from 10 to 12 December.

The first day rebuilt the toolbox and added `make check`, which runs the unit tests, Terraform validation, Ansible syntax and lint, YAML lint and the secret scan, the same in CI as on a laptop. It also added the first permission rules for agents and the access tiers: what an agent may read, change or run, from the repository alone up to live production.

**The loop.** On 2026-12-09 the way of working became a specification: people decide and approve at the two ends, and in the middle an agent builds and tests as often as it needs to without asking anyone. Unknown facts and open choices are marked in the files and collected in backlogs, so the operator answers them in batches. Anything that stops the loop, such as an unclassified command or a tool that prompts, counts as a defect of the framework and is fixed first. The rules are in a specification of their own.

**The guard.** Permission rules that match the text of a command were not enough, so on 2026-12-10 a hook started checking every command an agent runs before it runs. Its first version missed cases. Fixes for its command parsing followed the same day and the next, and so did a fix for a deny rule that refused harmless commit messages because they named a script and a word side by side. Each fix came with tests. By 2026-12-12 the guard decided by what a command does, not by how it is spelled. Applying Terraform to production never became an agent's job: it waits for the operator to confirm at a real terminal. That confirmation did not work on real terminals at first and was fixed the next day.

**The sandbox.** Agents needed somewhere to break things. From 2026-12-08 they got a nested Proxmox VE host inside the lab, which they may use freely: create guests, converge them, run commands and destroy them. Building it meant building VM templates first. Debian 13, Rocky 9 and Ubuntu 24.04 templates came quickly. The nested Proxmox template took several rounds: the boot loader, the network configuration and name resolution each failed in turn, and each failure added a diagnostic or a test so that the next one arrived with its cause. By 2026-12-12 the sandbox had a lifetime, an idle shutdown, one command to rebuild it, and a weekly test of Proxmox updates.

By 2026-12-12 the agents themselves ran on two VMs of their own, built and converged by the repository.

## 5. The first services

**Templates.** The lab before April used no templates. A tested tool builds, tests, promotes and prunes templates and copies them between nodes. In December it replaced template scripts from April 2026. Those started from a script found online, whose source was not written down at the time, and were not the scripts that changed the old gold images. Downloaded images are verified before use, signatures included where the vendor signs, and a test proves that a tampered checksum stops the build.

**Terraform.** VMs on the production pool are created from a private root with a narrow Proxmox role, a protection flag on by default, and an explicit list of the VMs allowed to exist.

**DNS.** Two new foundation VMs run BIND, converged from the private zone data that the Makefile managed before. The old server keeps answering until the cut-over.

**Directory.** A decision record weighed FreeIPA against OpenLDAP and recommended FreeIPA. The operator chose OpenLDAP on the two foundation VMs, keeping a later migration open. Its role and migration plan followed on 2026-12-11.

**Firewalls.** The OPNsense pair is not configured from the repository yet. For now it is validated read-only, and its configuration is backed up and restored by runbook.

## 6. The split

The repository mixes two things: code another lab could use, and the facts of this one. In December the operator decided to separate them into three new repositories: a public core, a public example configuration with invented data, and a private configuration. Today's repository is archived, not transferred, so its history and its links stay where they are. The first plan had moved it; the archive was chosen within the hour.

Publishing is checked, not assumed. On 2026-12-13 every file got a side, and a scan that builds its list from the private configuration counts lab names and addresses in every file meant for publication. The counts may only fall. A session that wrote none of it will read every public file before anything is published, and the operator decides, because a scan finds names, not habits.

## 7. What didn't work

- **Writing before deciding.** Code came before the specification in April, and small tasks given without a design were done and undone. Since December the specifications come first and decide every change.
- **Months without a live run.** The April structure records no live run before December. What changed that was a way to test against real systems without risk: the sandbox, templates and check mode.
- **Defaults carried over unexamined.** The account from the old SaltStack defaults broke every new cloud VM. A package's recommended dependencies put a mail server on a new host that nobody had asked for. The first fix removed it, and was taken back out the same day because the lab's mail design wasn't settled yet.
- **Access that locks itself out.** Agents get administrator rights on a host only for a limited time. When grants that expire together include the one the renewal tool needs, nothing can renew them, and a person has to step in by hand. Renewal is now a committed command, and a report shows what expires when.
- **Records that weren't true.** A backlog item was ticked as done although its rule had never been applied. A copy of live data kept in the repository, such as a DNS zone, drifts from the system it copies unless the two are compared until the repository becomes the source. Commits now have to say what was not verified live.
- **Parallel work landing twice.** With several sessions at once, the same change sometimes reached the main branch twice, from two branches. Sessions now rebase before every pull request, and one session at a time changes each shared file.
- **Guardrails written in a hurry.** The first guard missed commands hidden in wrappers, and a deny rule refused harmless ones. Each gap became a test.

## 8. What is next

The goal for 2026-12-20 is smaller than the whole split: the new private repository with the old one archived, the final names, the tickets, the scan, and code that accepts a separate configuration. Publishing the core and the example comes after the review, with no date promised; January is a guess.

Beside the split: personal logins through the directory, the DNS cut-over, a decision on where Terraform state lives, and Vault as a later home for secrets.
