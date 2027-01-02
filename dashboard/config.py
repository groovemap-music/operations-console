"""Operations console configuration owned by the dashboard service."""

from __future__ import annotations

from dataclasses import dataclass, field
from os import getenv
from typing import TYPE_CHECKING, cast

from common.config import (
    _build_neo4j_uri,
    _build_postgres_connstr,
    get_secret,
)


if TYPE_CHECKING:
    from collections.abc import Mapping

_TRUE_VALUES = frozenset({"true", "1", "yes", "on"})
_FALSE_VALUES = frozenset({"false", "0", "no", "off"})


def parse_bool_env(name: str, raw: str | None, *, default: bool) -> bool:
    """Read a boolean setting strictly: an unset or blank value is ``default``, anything unknown is an error.

    ``true``/``1``/``yes``/``on`` and ``false``/``0``/``no``/``off`` are accepted in any case. A typo
    stops start-up and names the variable instead of silently reading as false.
    """
    value = (raw or "").strip().lower()
    if not value:
        return default
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ValueError(f"{name} must be one of true, 1, yes, on, false, 0, no or off, got {raw!r}")


@dataclass(frozen=True)
class DashboardConfig:
    """Configuration for the privileged operations console."""

    neo4j_host: str
    neo4j_username: str
    neo4j_password: str = field(repr=False)
    postgres_host: str
    postgres_username: str
    postgres_password: str = field(repr=False)
    postgres_database: str
    rabbitmq_prometheus_url: str = "http://rabbitmq:15692"
    cors_origins: list[str] | None = None
    cache_warming_enabled: bool = True
    cache_webhook_secret: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls) -> DashboardConfig:
        """Create configuration without depending on another service's config class."""
        neo4j_username = get_secret("NEO4J_USERNAME")
        neo4j_password = get_secret("NEO4J_PASSWORD")
        postgres_username = get_secret("POSTGRES_USERNAME")
        postgres_password = get_secret("POSTGRES_PASSWORD")
        postgres_database = getenv("POSTGRES_DATABASE")
        missing_vars = [
            name
            for name, value in (
                ("NEO4J_HOST", getenv("NEO4J_HOST")),
                ("NEO4J_USERNAME", neo4j_username),
                ("NEO4J_PASSWORD", neo4j_password),
                ("POSTGRES_HOST", getenv("POSTGRES_HOST")),
                ("POSTGRES_USERNAME", postgres_username),
                ("POSTGRES_PASSWORD", postgres_password),
                ("POSTGRES_DATABASE", postgres_database),
            )
            if not value
        ]
        if missing_vars:
            raise ValueError(f"Missing required environment variables: {', '.join(missing_vars)}")

        cors_origins_raw = getenv("CORS_ORIGINS")
        cors_origins = [origin.strip() for origin in cors_origins_raw.split(",") if origin.strip()] if cors_origins_raw else None
        return cls(
            neo4j_host=_build_neo4j_uri(),
            neo4j_username=cast("str", neo4j_username),
            neo4j_password=cast("str", neo4j_password),
            postgres_host=_build_postgres_connstr(),
            postgres_username=cast("str", postgres_username),
            postgres_password=cast("str", postgres_password),
            postgres_database=cast("str", postgres_database),
            rabbitmq_prometheus_url=getenv("RABBITMQ_PROMETHEUS_URL", "http://rabbitmq:15692").rstrip("/"),
            cors_origins=cors_origins,
            cache_warming_enabled=parse_bool_env("CACHE_WARMING_ENABLED", getenv("CACHE_WARMING_ENABLED"), default=True),
            cache_webhook_secret=get_secret("CACHE_WEBHOOK_SECRET"),
        )


def get_config() -> DashboardConfig:
    """Load operations-console configuration."""
    return DashboardConfig.from_env()


DEFAULT_HOST = "0.0.0.0"  # noqa: S104  # nosec B104
DEFAULT_PORT = 8003


def listen_address(env: Mapping[str, str]) -> tuple[str, int]:
    """Where the console listens: ``HOST`` and ``PORT``, defaulting to every interface on 8003.

    A value that cannot be used stops startup with one plain line, not a traceback.
    """
    host = (env.get("HOST") or "").strip() or DEFAULT_HOST
    if any(ch.isspace() for ch in host):
        raise SystemExit(f"HOST must be an address or hostname without spaces, got {host!r}")
    raw = (env.get("PORT") or "").strip()
    if not raw:
        return host, DEFAULT_PORT
    if not (raw.isascii() and raw.isdigit() and 1 <= int(raw) <= 65535):
        raise SystemExit(f"PORT must be a whole number from 1 to 65535, got {raw!r}")
    return host, int(raw)
