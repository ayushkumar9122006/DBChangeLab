# After release 0.1.0, round 9: drift detection and the project page

The owner asked for this as the last round. The original plan is **not** completely built: see
"Not implemented". Roughly 80 to 85% of it is (an estimate, not a measurement).

## Implemented

- **Scheduled snapshots with drift detection.** A connection can be snapshotted every 1 to 720
  hours. A new version is stored only when the schema differs, marked
  `changed_from_previous`, and audited as `schema.drift_detected`. No alert is sent.
- **`DBCL_GITHUB_PUBLIC_TOKEN`** (optional) for reading public repositories, so that CI no longer
  depends on GitHub's anonymous limit.
- README with diagrams and screenshots; a fuller contributing guide.

## Important files

`backend/app/snapshots/scheduler.py`, `backend/alembic/versions/0021_snapshot_schedules.py`,
`backend/app/snapshots/router.py`, `backend/app/source/`, the worker command in both Compose files,
`frontend/src/features/schemas/`, `docs/images/`.

## Decisions

- The worker runs Celery's scheduler (`-B`). Schedules are claimed with `SKIP LOCKED`, so several
  workers do not queue the same one twice.
- The scheduler reads schedules across organizations through a transaction-local setting that
  only the `snapshot_schedules` policy honours; each job is then created inside its organization.
- With the server's GitHub token a private repository could be readable, so public access is
  refused for a private one both when it is added and before each scan.

## Tests

Backend: ruff, mypy and import contracts clean; 264 passed, 47 skipped. Migration 0021 upgraded,
downgraded, upgraded and `alembic check` clean. Frontend: 72 passed, types, lint and build clean.
Compose smoke test and production drill passed (the drill does not check that the scheduler
fires in the production stack). CI results are on GitHub Actions for each pushed commit.

## Real integrations verified

PostgreSQL 16: in the Compose stack the scheduler took a first snapshot and, after a column and an
index were added, a second one marked as changed. The live GitHub scan passed in CI.

## Not implemented

Drift alerts; rename detection; snapshot export and retention; SSH tunnels, mTLS, cloud IAM and
KMS; GitHub webhooks, GitLab and Bitbucket; contracts and workload for document and key-value
databases; MySQL experiments; data and workload generation; disk and server failure injection;
PDF export and signing; further ML; single sign-on; Kubernetes, high availability and
point-in-time recovery; 14 of the 48 planned databases (several need a licence or a paid account).
Never run against the real thing: the Claude provider, a GitHub App, a mail provider, a cloud
deployment. There has been no independent security review.

## Limitations

The shortest interval is an hour. A change made and undone between two snapshots is not seen.
Incomplete snapshots are not compared. The production stack does not pass
`DBCL_GITHUB_PUBLIC_TOKEN` through; add it to its environment if wanted.

## Security

Setting a schedule needs the same permission as taking a snapshot; tenancy is enforced by
row-level security and a same-organization trigger. The public token should have no access to
private repositories.

## Next

Nothing is planned. [CONTRIBUTING.md](../../CONTRIBUTING.md) lists where someone could start.
