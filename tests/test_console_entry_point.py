"""Regression test for the installed operations-console command target."""

import importlib
import tomllib
from pathlib import Path


def test_console_entry_point_resolves_to_callable_submodule() -> None:
    with (Path(__file__).parent.parent / "pyproject.toml").open("rb") as file:
        target = tomllib.load(file)["project"]["scripts"]["operations-console"]
    assert target == "dashboard.dashboard:main"
    module_name, attribute = target.split(":", 1)
    assert callable(getattr(importlib.import_module(module_name), attribute))


def test_listen_address_defaults_to_every_interface_on_8003() -> None:
    from dashboard.config import listen_address

    assert listen_address({}) == ("0.0.0.0", 8003)  # noqa: S104
    assert listen_address({"HOST": "", "PORT": " "}) == ("0.0.0.0", 8003)  # noqa: S104


def test_listen_address_reads_host_and_port() -> None:
    from dashboard.config import listen_address

    assert listen_address({"HOST": "127.0.0.1", "PORT": "9100"}) == ("127.0.0.1", 9100)


import pytest  # noqa: E402


@pytest.mark.parametrize("port", ["abc", "0", "65536", "-1", "80.5"])
def test_a_bad_port_stops_startup_with_one_plain_line(port: str) -> None:
    from dashboard.config import listen_address

    with pytest.raises(SystemExit) as stopped:
        listen_address({"PORT": port})
    message = str(stopped.value)
    assert message.startswith("PORT must be")
    assert "\n" not in message
    assert port in message


def test_a_host_with_whitespace_inside_stops_startup() -> None:
    from dashboard.config import listen_address

    with pytest.raises(SystemExit) as stopped:
        listen_address({"HOST": "not a host"})
    assert str(stopped.value).startswith("HOST must be")
