# ADR 0036: Production on one host with Compose; operator tasks without superuser

Status: accepted (Phase 17)

## Context

The project needs a documented production deployment that can be started, operated and
recovered, without paid infrastructure and without tying the code to a cloud provider.

## Decision

- A standalone production Compose file, verified by a destructive drill on a separate stack.
  Cloud guidance is documentation only; no provider-specific code or manifests.
- Secrets are files (`DBCL_*_FILE`). The database owner is not a superuser, as on managed
  services; only `pg_dump` and restore use the superuser, because forced row-level security
  would otherwise hide rows from a backup.
- Operator commands run with the application's restricted role and reach organizations
  through their members, instead of adding a bypass of row-level security.
- Lost jobs are requeued from the database by a small loop, not by Celery beat. Claiming is
  atomic, so duplicate messages are harmless.
- Job metrics go through Redis because workers are separate processes.

## Consequences

One host is a single point of failure, and upgrades interrupt service briefly. High
availability needs managed database and cache services and a container platform. An
organization with no members is invisible to operator commands.
