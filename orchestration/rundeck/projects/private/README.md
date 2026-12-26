# Private Rundeck project scaffold

**Kind:** README  
**Audience:** Operators, agents and contributors working in this folder  
**Last updated:** 2026-12-26

> See [`README.md`](../../../../README.md) for the documentation hub and [`docs/technical-specification.md`](../../../../docs/technical-specification.md#observability-and-operations) for the operations model.

## Purpose

Use this directory for Rundeck jobs that work on **systems reachable only from inside**: hosts and services with the `private` [designation](../../../../docs/data-specification.md#environment-and-designation-model). That is most day-2 work, such as patching, staged reboots and the check that recent backups exist.

## Scope

- Only the job definitions belong here. Hosts, addresses and schedules of a real installation belong in its own configuration, because this repository is [published](../../../../docs/data-specification.md#publication).
- Jobs **MUST** run Ansible playbooks from this repository, and log in as Ansible does ([Ansible's login and Rundeck](../../../../docs/access-specification.md#ansibles-login-and-rundeck)). The older job in [`orchestration/rundeck/jobs/`](../../jobs/) doesn't follow this yet (#496).
- A job that also touches public systems belongs in [`hybrid`](../hybrid/README.md).

## Status

Currently **scaffold-only**. No dedicated private Rundeck project assets are defined here yet.

## Add content here when

- the first private job is written, for example the staged reboots or the backup check
- node sources or shared project configuration for private systems differ from the default project
