# Operations

Commands run from `infrastructure/production`.

## Health and monitoring

- `/healthz`: the process runs. `/readyz`: database and Redis answer (503 otherwise).
- `docker compose ps` shows container health; `docker compose logs -f api worker` shows JSON
  logs with secrets redacted and a `request_id` (also returned to clients).
- Metrics: `docker compose --profile monitoring up -d` starts Prometheus on
  `127.0.0.1:9090`. `/metrics` needs the bearer token and is not served by the web server.
  It reports request counts and durations by route, queue length, jobs finished by kind and
  status, and whether the broker answers. Counters restart with their process or with Redis.
- `alerts.yml` holds example rules. **No alert is delivered anywhere** until you connect an
  Alertmanager or another receiver. Host disk, memory and database metrics need your own
  exporters.
- Traces: set `DBCL_OTEL_EXPORTER_OTLP_ENDPOINT` to your collector.

## Scaling workers and limits

`WORKER_REPLICAS=3 docker compose up -d --wait` (or `--scale worker=3`). Each job is claimed
in the database, so it runs once whichever worker receives it. Watch `dbcl_queue_depth`.

Per-organization quotas (`DBCL_QUOTA_*`, see [configuration.md](configuration.md)) bound
organizations per user, projects, connections, repositories and jobs queued or running at
once. Jobs the platform queues itself (graph rebuilds) are not counted against the limit at
creation. There is no storage quota.

## Backups

```bash
./backup.sh                 # writes backups/dbchangelab-<time>.dump, keeps 14
```

Schedule it, for example `0 2 * * * /path/infrastructure/production/backup.sh`, and copy the
files off the host, encrypted: they contain user accounts, audit events, schema metadata and
encrypted connection secrets. The script does not do the off-host copy.

After an upgrade run `init-secrets.sh` again: it adds new secret files and keeps the existing ones.

Back up `secrets/secrets_kek`, `secrets_kek_id`, `secrets_previous_keks` and `passport_signing_key` **separately**. A database backup
without the key loses every stored credential; both together expose them.

Redis is not backed up. Job state is in PostgreSQL, and lost queue messages are sent again.

## Recovery

`./restore.sh backups/<file>.dump --yes` stops the application, **replaces the database**,
restores the dump and starts again. On a new host: copy the repository and the whole
`secrets` directory, start with `docker compose up -d --build --wait`, then restore. (With only
`secrets_kek` and newly generated passwords it should also work, since the dump holds no roles,
but that has not been rehearsed.) Data written after the backup is
lost: with nightly backups, up to a day. There is no point-in-time recovery; use WAL archiving
or a managed database if you need it.

`python3 scripts/production_drill.py` rehearses this on a separate stack (backup, delete the
volumes, restore, sign in, decrypt a stored secret). CI runs it on every push. Rehearse with
your own backups too: the drill's data is tiny, so it says nothing about how long a real
restore takes.

| Incident | What to do |
|---|---|
| API or worker unhealthy | `docker compose logs <service>`, then `docker compose up -d --wait`. |
| Scheduled snapshots stop | The worker runs the scheduler (`-B`): check that a worker is up and its logs show `queue_due_snapshots` every minute. |
| Redis lost or emptied | Restart it. The `scheduler` requeues lost jobs once the queue is empty (within about 5 to 15 minutes). |
| Worker died during a job | Requeued after its heartbeat stops; it fails when its attempts are used up. |
| Database volume lost or corrupted | `restore.sh` with the newest dump. |
| Encryption key lost | Stored credentials cannot be recovered; users must enter them again. |
| Credential or key suspected leaked | Rotate as below, and the affected database passwords at their source. |

## Rotation

**Encryption key.** `./rotate-key.sh` generates a new key, keeps the old one in
`secrets/secrets_previous_keks`, restarts the application and re-wraps every organization's
data key. Back up the new `secrets_kek` and `secrets_kek_id`. The application no longer needs
the old key afterwards, so you may empty `secrets_previous_keks` and recreate the containers,
but old database backups still need it. Rotation does not change the data keys themselves, so
after a leak also replace the stored credentials.

**Database owner password.** `ALTER ROLE dbchangelab_owner PASSWORD ...` in `psql -U postgres`,
update `secrets/db_owner_password` and `secrets/database_url`, then `up -d --force-recreate`.

**Redis password, metrics token.** Replace the files (and `redis_url`) and recreate.

**Images.** Rebuild with `docker compose build --pull` at least monthly; CI fails when a
rebuilt image has a high or critical vulnerability with a published fix.
