# Hybrid Rundeck project scaffold

**Kind:** README  
**Audience:** Operators, agents, and contributors working in this folder  
**Last updated:** 2026-12-26

> See [`README.md`](../../../../README.md) for the documentation hub and [`docs/specifications/technical-specification.md`](../../../../docs/specifications/technical-specification.md#observability-and-operations) for the operations model.

## Purpose

Use this directory for Rundeck jobs that coordinate **hybrid public/private operational workflows**.

A job's definition belongs in the folder of its project, and the job runs an Ansible playbook ([rules](../../../../docs/specifications/access-specification.md#ansibles-login-and-rundeck)).

## Status

Currently **scaffold-only**. No dedicated hybrid Rundeck project assets are defined here yet.

## Add content here when

- hybrid day-2 operations need their own Rundeck project structure
- jobs coordinate work spanning public and private systems
- node sources or shared project configuration differ from the default project
