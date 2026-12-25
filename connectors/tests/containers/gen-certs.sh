#!/usr/bin/env bash
# Generates a throw-away test CA and a server certificate for the conformance
# containers (TLS tests). Output: tests/containers/.certs (git-ignored).
# These keys protect nothing: they exist only for local/CI test containers.
set -euo pipefail
out="$(cd "$(dirname "$0")" && pwd)/.certs"
if [[ -f "$out/keystore.p12" ]]; then echo "certs exist in $out"; exit 0; fi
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
# Cassandra reads a Java keystore; PKCS12 is one.
openssl pkcs12 -export -in server.pem -inkey server.key -name server \
  -passout pass:test-keystore -out keystore.p12
# CockroachDB wants its own file names, a node certificate usable as server and client,
# and a client certificate for root.
mkdir -p cockroach
cat > node.cnf <<'CNF'
subjectAltName=DNS:localhost,DNS:node,IP:127.0.0.1
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth,clientAuth
CNF
sed 's/serverAuth,clientAuth/clientAuth/' node.cnf > client.cnf
for name in node client.root; do
  cn="${name#client.}"; ext=node.cnf; [[ "$name" == client.* ]] && ext=client.cnf
  openssl req -newkey rsa:2048 -nodes -subj "/O=Cockroach/CN=$cn" \
    -keyout "cockroach/$name.key" -out "$name.csr" 2>/dev/null
  openssl x509 -req -in "$name.csr" -CA ca.pem -CAkey ca.key -CAcreateserial -days 30 \
    -extfile "$ext" -out "cockroach/$name.crt" 2>/dev/null
done
cp ca.pem cockroach/ca.crt
chmod 644 cockroach/*
chmod 644 ./*.pem ./*.key ./*.p12
echo "generated test certificates in $out"
