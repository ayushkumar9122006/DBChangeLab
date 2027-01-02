# Kubernetes

The processes of the production Compose stack, as plain manifests with kustomize: one
PostgreSQL, one Redis, a migration job, the API, one worker (it also runs the scheduler), the
job reaper and the web server, which ends TLS itself. Every pod runs without root, with no
added capabilities, and the `restricted` pod security level is enforced on the namespace.

## Deploy

```bash
docker build -f infrastructure/docker/backend.Dockerfile -t REGISTRY/backend:VERSION .
```

```bash
docker build -f infrastructure/docker/web.Dockerfile -t REGISTRY/web:VERSION .
```

Push both, set `newName` and `newTag` under `images` in `kustomization.yaml`, and set
`DBCL_PUBLIC_URL` and other settings in `config.env`. Then, from this directory:

```bash
../production/init-secrets.sh ./secrets your.host.name
```

```bash
./create-secrets.sh ./secrets
```

```bash
kubectl apply -k .
```

```bash
kubectl -n dbchangelab wait --for=condition=complete job/migrate --timeout=300s
```

Keep `secrets/` out of Git and back up `secrets_kek`. The certificate it writes is self-signed:
replace it with yours. The `web` Service is internal; expose it with your load balancer or a
TLS-passthrough ingress.

For an upgrade, remove the finished migration job first, because a job cannot be changed:

```bash
kubectl -n dbchangelab delete job migrate --ignore-not-found
```

## What this does not do

- No high availability: one PostgreSQL, one Redis and one worker. Use a managed database and
  cache for those, and point `database_url` and `redis_url` at them.
- No backups. `infrastructure/production/backup.sh` works with Compose only.
- No Helm chart, autoscaling, ingress or monitoring.
- Tried by hand on a single-node k3s cluster (a fresh deploy, `scripts/smoke-test.sh` over HTTPS
  and the network policies), not on a cloud provider, and not checked in CI. Network policies need a
  network plugin that enforces them.
