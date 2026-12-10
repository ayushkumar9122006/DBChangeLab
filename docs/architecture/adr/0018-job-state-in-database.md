# ADR 0018: Job state in PostgreSQL, Celery as transport only

- **Status:** Accepted (Phase 3, 2026-12-10). Refines [ADR 0002](0002-background-jobs.md).

## Decision

- Every user-visible job is a row in `background_jobs` (tenant-scoped, RLS) holding status
  (`queued`, `running`, `succeeded`, `failed`, `cancelled`), progress and message, attempts and
  maximum attempts, a heartbeat, a cancel flag, a redacted error and a result. Celery messages
  carry only `(job_id, org_id)`.
- The API creates the row in its own transaction and enqueues **after commit**, so a worker never
  receives an id it cannot see. A partial unique index allows one active job per
  `(kind, resource)`: a second capture request returns the running job.
- The worker claims the job with `SELECT … FOR UPDATE`; a `running` job with a fresh heartbeat is
  left alone, a stale one (`DBCL_JOB_STALE_AFTER_S`) is taken over. The external database is
  only contacted while no internal transaction is open; progress and heartbeat are written
  every `DBCL_JOB_HEARTBEAT_INTERVAL_S`.
- Cancellation: a queued job is cancelled immediately; a running job stops at the adapter's next
  `DiscoveryMonitor` checkpoint.
- Retries: errors the adapter marks retryable (connection failures, timeouts, resource
  exhaustion) are re-queued with exponential backoff (`DBCL_SNAPSHOT_RETRY_BASE_S × 2^(n-1)`)
  up to `DBCL_SNAPSHOT_MAX_ATTEMPTS`; others fail at once. Unexpected platform errors mark the
  job failed (`internal_error`) instead of leaving it queued.
- Deadlines: the adapter's own deadline (`DBCL_SNAPSHOT_TIMEOUT_S`), a hard wait limit in the
  worker, and Celery soft/hard time limits above both.

## Consequences

Job history, progress and errors survive broker restarts and are queryable per tenant. The
broker can be replaced without changing the API.
