from __future__ import annotations

import pytest

from dashboard.config import DashboardConfig, parse_bool_env


REQUIRED = {
    "NEO4J_HOST": "neo4j",
    "NEO4J_USERNAME": "neo",
    "NEO4J_PASSWORD": "pw",
    "POSTGRES_HOST": "postgres",
    "POSTGRES_USERNAME": "pg",
    "POSTGRES_PASSWORD": "pw",
    "POSTGRES_DATABASE": "db",
}


@pytest.fixture(autouse=True)
def required_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in REQUIRED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("CACHE_WARMING_ENABLED", raising=False)


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", "ON", " True "])
def test_true_spellings_enable_cache_warming(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("CACHE_WARMING_ENABLED", value)

    assert DashboardConfig.from_env().cache_warming_enabled is True


@pytest.mark.parametrize("value", ["false", "0", "no", "off", "OFF", " False "])
def test_false_spellings_disable_cache_warming(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("CACHE_WARMING_ENABLED", value)

    assert DashboardConfig.from_env().cache_warming_enabled is False


@pytest.mark.parametrize("value", [None, "", "  "])
def test_unset_or_blank_keeps_the_default(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is not None:
        monkeypatch.setenv("CACHE_WARMING_ENABLED", value)

    assert DashboardConfig.from_env().cache_warming_enabled is True


@pytest.mark.parametrize("value", ["enabled", "2", "tru", "y", "disable"])
def test_an_unknown_value_stops_start_up_and_names_the_variable(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("CACHE_WARMING_ENABLED", value)

    with pytest.raises(ValueError, match="CACHE_WARMING_ENABLED must be one of"):
        DashboardConfig.from_env()


def test_default_applies_only_when_the_value_is_unset() -> None:
    assert parse_bool_env("X", None, default=False) is False
    assert parse_bool_env("X", "on", default=False) is True
