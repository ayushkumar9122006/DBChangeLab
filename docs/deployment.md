# Deployment

Production and staging run from [`infrastructure/production/compose.yml`](../infrastructure/production/compose.yml)
on one Linux host. The development stack is the `docker-compose.yml` in the repository root.
Nothing here creates cloud resources.

## Components

| Component | Service | Scales | State |
|---|---|---|---|
| Web (TLS, SPA, `/api` proxy) | `web` | one (it owns the host ports) | none |
| Backend API | `api` | `API_REPLICAS`, `DBCL_API_WORKERS` | none |
| Background workers | `worker` | `WORKER_REPLICAS`, `WORKER_CONCURRENCY` | none |
| Stalled-job requeue | `scheduler` | one | none |
| Internal PostgreSQL | `postgres` | one | volume `postgres-data` |
| Job broker and rate limits | `redis` | one | volume `redis-data` (append-only file) |
| Monitoring (optional) | `prometheus` | one | volume `prometheus-data` |

The application stores nothing in object storage, so none is deployed. Copy backups there.

## Deploy

Requirements: Docker Engine with a current Compose v2, `openssl`, a DNS name and a certificate.

```bash
cd infrastructure/production
./init-secrets.sh secrets your.host.name   # once
cp env.example .env                        # adjust
# replace secrets/tls_cert.pem and secrets/tls_key.pem with your certificate and key
docker compose up -d --build --wait
docker compose run --rm scheduler python -m app.admin create-user you@your.domain
```

Registration is closed by default; the last command creates the first account. Check
`https://your.host.name/readyz`. Then set up [backups](operations.md#backups), and keep a copy
of `secrets/secrets_kek` and `secrets/secrets_kek_id` away from them.

`init-secrets.sh` writes a self-signed certificate valid for 30 days so the stack can start;
it is not for real use. Certificate issuance and renewal (for example with certbot) are yours
to set up; after renewal run `docker compose exec web nginx -s reload`.

### Staging

Run the same file with its own name, secrets and ports, so staging never shares a database
or a key with production:

```bash
./init-secrets.sh secrets-staging staging.host.name
COMPOSE_PROJECT_NAME=dbcl-staging SECRETS_DIR=./secrets-staging HTTPS_PORT=9443 HTTP_PORT=9080 \
  docker compose up -d --build --wait
```

### Releases, upgrades and rollback

Set `DBCL_IMAGE_TAG` to the commit or version before building, so the previous images stay
available. To upgrade: back up, pull the code, `docker compose up -d --build --wait`. The
`migrate` service applies database migrations before the API starts. To roll back the code,
set the old tag and `up` again; if the release added a migration that the old code cannot use,
restore the backup instead. There is no zero-downtime upgrade: expect a short interruption.

## Configuration and secrets

Settings are environment variables ([configuration.md](configuration.md)); `.env` holds only
non-secret values. Secrets are files under `SECRETS_DIR`, mounted at `/run/secrets` and read
through `DBCL_*_FILE`, so they do not appear in `docker inspect`. The directory is mode 700
and ignored by git. Anyone who can run Docker on the host can read them.

In production the API refuses to start without `DBCL_SECRETS_KEK`, with a key or database
password shipped in this repository, without secure cookies, without the restricted database
role, or with in-memory rate limiting.

Features that need more settings (GitHub App, assistant, SQLite or DuckDB directories): add
the variables to `x-backend` in a Compose override file, with secrets as `_FILE` secrets.

## Resources

Limits set in the compose file, which add up to about 3.5 GB of memory with one API and one
worker: postgres 1 GB, api 768 MB, worker 1 GB, redis 256 MB, scheduler 256 MB, web 128 MB,
prometheus 512 MB (optional). A host with 4 CPUs and 8 GB leaves room for builds and backups.
This is a starting point derived from the limits, not from a capacity test with real users.
Disk: images about 1 GB; the database grows with snapshots, graphs and audit events, which are
not pruned automatically. Workers also need temporary disk for repository archives.

## Cloud platforms

None of these has been deployed or tested by the project. The business logic uses only
PostgreSQL, Redis and HTTP, so two routes are open:

1. **One virtual machine** (EC2, Compute Engine, Azure VM or any provider): install Docker,
   follow "Deploy". Allow inbound 80 and 443 only. This is the tested configuration.
2. **Managed services**: run the two images on a container platform (ECS, Cloud Run with an
   always-on worker, Azure Container Apps, Kubernetes) with a managed PostgreSQL 16 and
   Redis. [Kubernetes manifests](../infrastructure/kubernetes/README.md) run the same processes
   and were tried on a local cluster only.
   - Commands: `alembic upgrade head` once per release; `uvicorn` (the image default); the
     Celery worker; `python -m app.admin reap --every 300`.
   - PostgreSQL: the owner role needs `CREATEROLE` (migrations create `dbchangelab_app`); it
     must not be the application role and need not be a superuser. Backups: use the service's
     own, and check that they can be restored.
   - Redis: use TLS (`rediss://`) and a password; it holds job ids and rate-limit counters.
   - Proxy: terminate TLS in front of the web image (port 8080), which must be the only route
     to the API. The API trusts `X-Forwarded-For`, so the proxy must overwrite it; behind a
     further load balancer configure nginx `real_ip` or all users share one address.

Costs depend on provider, region and time; price the resources above with the provider's
calculator. A single VM is the cheapest of these; managed database and cache add to it.
