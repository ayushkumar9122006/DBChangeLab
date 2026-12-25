# syntax=docker/dockerfile:1.7
# DBChangeLab web image: static SPA served by nginx, which also reverse-proxies /api.
# Build context: repository root.

FROM node:22-alpine AS build
WORKDIR /src/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml ./
# Optional corporate-proxy CA: docker build --secret id=extra_ca,src=/path/to/ca.pem ...
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca; fi; \
    npm install -g pnpm@10 && pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

FROM nginxinc/nginx-unprivileged:1.31-alpine-slim AS runtime
# Take the security fixes published since the base image was built.
USER root
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then cat /run/secrets/extra_ca >> /etc/ssl/certs/ca-certificates.crt; fi; \
    apk upgrade --no-cache
USER 101
COPY infrastructure/docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/frontend/dist /usr/share/nginx/html
EXPOSE 8080
