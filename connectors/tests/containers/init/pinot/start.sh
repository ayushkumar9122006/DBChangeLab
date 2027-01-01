#!/bin/sh
# ZooKeeper, controller, broker and server in one disposable container.
export JAVA_OPTS="-Xms256M -Xmx768M"
/opt/pinot/bin/pinot-admin.sh StartZookeeper -zkPort 2181 &
sleep 5
exec /opt/pinot/bin/pinot-admin.sh StartServiceManager -zkAddress localhost:2181 \
  -clusterName PinotCluster -port -1 -bootstrapConfigPaths \
  /init/controller.conf /init/broker.conf /init/server.conf
