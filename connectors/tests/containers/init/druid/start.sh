#!/bin/bash
# The image runs one Druid service per container. Tests need them all, so they share one.
cp -r /opt/druid/conf/druid/cluster /tmp/cluster
cd /opt/druid
bin/run-zk conf > /tmp/zk.log 2>&1 &
start() {
  dir=/tmp/cluster/$2
  cat /druid-test/overrides.properties >> "$dir/runtime.properties"
  # Small heaps: the shipped settings are for real servers.
  bin/run-java -Ddruid.node.type="$1" -Xms64m -Xmx400m -XX:MaxDirectMemorySize=400m -Duser.timezone=UTC -Dfile.encoding=UTF-8 \
    -Djava.util.logging.manager=org.apache.logging.log4j.jul.LogManager \
    -cp "/tmp/cluster/_common:$dir:lib/*" org.apache.druid.cli.Main server "$1" \
    > "/tmp/$1.log" 2>&1 &
}
start coordinator master/coordinator-overlord
start broker query/broker
start historical data/historical
start middleManager data/middleManager
# TLS on the router only, for the certificate test.
cat >> /tmp/cluster/query/router/runtime.properties <<'TLS'
druid.enableTlsPort=true
druid.server.https.keyStorePath=/certs/keystore.p12
druid.server.https.keyStoreType=PKCS12
druid.server.https.certAlias=server
druid.server.https.keyStorePassword=test-keystore
TLS
start router query/router
wait
