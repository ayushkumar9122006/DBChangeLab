# syntax=docker/dockerfile:1.7
# DBChangeLab backend image. One image, several process roles (api, worker, migrate),
# selected by the container command. Build context: repository root.

FROM python:3.12-slim AS build
# Optional: behind a TLS-intercepting corporate proxy, provide its CA bundle with
#   docker build --secret id=extra_ca,src=/path/to/ca.pem ...
# The certificate is only mounted during these RUN steps and never stored in a layer.
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export PIP_CERT=/run/secrets/extra_ca; fi; \
    pip install --no-cache-dir "uv>=0.11,<0.12"
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never
WORKDIR /src
# Dependencies first (cached layer), then the application itself.
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/README.md backend/
COPY connectors/pyproject.toml connectors/README.md connectors/
COPY analysis/pyproject.toml analysis/README.md analysis/
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv sync --frozen --no-dev --package dbchangelab-backend --no-install-workspace
COPY backend/ backend/
COPY connectors/src connectors/src
COPY analysis/src analysis/src
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv sync --frozen --no-dev --package dbchangelab-backend --no-editable

FROM python:3.12-slim AS runtime
RUN groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid app --no-create-home app
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY --chown=app:app backend/alembic.ini ./
COPY --chown=app:app backend/alembic ./alembic
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"
# Proxy headers are trusted from any address because the API is only reachable
# through the reverse proxy on the internal network. Tighten DBCL_FORWARDED_ALLOW_IPS
# in deployments where that is not true.
ENV DBCL_API_WORKERS=2 DBCL_FORWARDED_ALLOW_IPS="*"
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000 --workers ${DBCL_API_WORKERS} --proxy-headers --forwarded-allow-ips=\"${DBCL_FORWARDED_ALLOW_IPS}\" --no-server-header"]
