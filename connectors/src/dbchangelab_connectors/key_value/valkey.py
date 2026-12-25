"""Valkey adapter.

Valkey is a fork of Redis 7.2 and keeps its protocol, so session and discovery are shared.
"""

from __future__ import annotations

from dbchangelab_connectors.key_value.redis import _CAPS as REDIS_CAPS
from dbchangelab_connectors.key_value.redis import RedisConfig, RedisSession
from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import ConfigurationError
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.types import (
    AccessMode,
    AdapterInfo,
    DatabaseFamily,
    DriverInfo,
    ServerInfo,
    parse_version,
)


class ValkeySession(RedisSession):
    def server_info(self) -> ServerInfo:
        info = super().server_info()
        if info.flavour != "valkey":
            raise ConfigurationError("This server is not Valkey: use the Redis connector.")
        version = str(info.details["server_version"])
        return info.model_copy(
            update={
                "engine": "valkey",
                "version": version,
                "version_tuple": parse_version(version),
                "flavour": None,
                "details": {**info.details, "redis_compatibility": info.version},
            }
        )


class ValkeyAdapter(Adapter):
    info = AdapterInfo(
        id="valkey",
        display_name="Valkey",
        family=DatabaseFamily.KEY_VALUE,
        engine="valkey",
        driver=DriverInfo(package="redis", license="MIT"),
        query_languages=["redis-commands"],
        description="Valkey 8.1 (standalone) via redis-py.",
        documentation_url="https://valkey.io/docs/",
    )
    config_model = RedisConfig
    declared_capabilities = REDIS_CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> ValkeySession:
        assert isinstance(config, RedisConfig)
        session = ValkeySession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
