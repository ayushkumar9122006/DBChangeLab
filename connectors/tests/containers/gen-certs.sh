#!/usr/bin/env bash
# Generates a throw-away test CA and a server certificate for the conformance
# containers (TLS tests). Output: tests/containers/.certs (git-ignored).
# These keys protect nothing: they exist only for local/CI test containers.
set -euo pipefail
out="$(cd "$(dirname "$0")" && pwd)/.certs"
if [[ -f "$out/server.pem" ]]; then echo "certs exist in $out"; exit 0; fi
mkdir -p "$out" && cd "$out"
ca_ext=(-addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"
        -addext "subjectKeyIdentifier=hash")
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=DBChangeLab Test CA" \
  "${ca_ext[@]}" -keyout ca.key -out ca.pem 2>/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=Unrelated Test CA" \
  "${ca_ext[@]}" -keyout other-ca.key -out other-ca.pem 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=localhost" \
  -keyout server.key -out server.csr 2>/dev/null
cat > ext.cnf <<'CNF'
subjectAltName=DNS:localhost,IP:127.0.0.1
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
authorityKeyIdentifier=keyid
subjectKeyIdentifier=hash
CNF
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 30 \
  -extfile ext.cnf -out server.pem 2>/dev/null
cat server.pem server.key > server-combined.pem
chmod 644 ./*.pem ./*.key
echo "generated test certificates in $out"
