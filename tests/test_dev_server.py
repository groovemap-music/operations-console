"""``just dev`` gives a new developer a console they can sign in to, from the README alone.

The launcher runs as its own process here, as ``just dev`` runs it, and the test signs in with the
credentials it prints, through the console, the way the login form does.
"""

import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import IO, TYPE_CHECKING

import httpx
import pytest

from tests.fake_catalog_api import ADMIN_EMAIL, ADMIN_PASSWORD


if TYPE_CHECKING:
    from collections.abc import Iterator


ROOT = Path(__file__).resolve().parents[1]
CONSOLE = {"X-GrooveMap-Console": "1"}
SIGN_IN = re.compile(r"^\s*Sign in\s+(\S+) / (\S+)\s*$")
OPEN = re.compile(r"^\s*Open\s+(http://\S+)\s*$")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _lines(stream: IO[str]) -> queue.Queue[str | None]:
    lines: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:
        for line in stream:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    return lines


class Launcher:
    """One ``tests.dev_server`` process and what it printed."""

    def __init__(self, tmp_path: Path, *args: str) -> None:
        self.log = tmp_path / "servers.log"
        env = {key: value for key, value in os.environ.items() if key != "SESSION_COOKIE_SECURE"}
        self.process = subprocess.Popen(  # noqa: S603  # The repository's own launcher.
            [sys.executable, "-m", "tests.dev_server", *args],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=self.log.open("w"),
            text=True,
            start_new_session=True,
        )
        assert self.process.stdout is not None
        self.lines = _lines(self.process.stdout)
        self.printed: list[str] = []

    def read_until(self, pattern: re.Pattern[str], timeout: float = 45) -> re.Match[str]:
        """The first printed line matching ``pattern``; fails with everything printed if none does."""
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                break
            if line is None:
                break
            self.printed.append(line)
            if match := pattern.match(line):
                return match
        pytest.fail(f"launcher printed no line matching {pattern.pattern!r}:\n{''.join(self.printed)}\n{self.log.read_text()}")

    def stop(self) -> None:
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGKILL)  # Its own session, so its group id is its pid.
            self.process.wait(timeout=10)


@pytest.fixture
def launcher(tmp_path: Path) -> Iterator[Launcher]:
    port = _free_port()
    started = Launcher(tmp_path, "--port", str(port))
    yield started
    started.stop()


def test_the_printed_sign_in_opens_the_console_and_its_fixture_readings(launcher: Launcher) -> None:
    url = launcher.read_until(OPEN).group(1)
    email, password = launcher.read_until(SIGN_IN).groups()

    with httpx.Client(base_url=url, timeout=10) as client:
        assert client.get("/api/queues").status_code == 401, "the console still gates its data on a session"
        login = client.post("/admin/api/login", json={"email": email, "password": password}, headers=CONSOLE)
        assert login.status_code == 200, login.text
        session = client.get("/api/session")
        assert session.status_code == 200
        assert session.json()["email"] == ADMIN_EMAIL
        queues = client.get("/api/queues").json()
        assert any(entry["name"].endswith("-graphinator-artists") and entry["messages"] == 10 for entry in queues["discogs"]["queues"])
        databases = {entry["name"]: entry["status"] for entry in client.get("/api/databases").json()}
        assert databases == {"PostgreSQL": "healthy", "Neo4j": "healthy"}


def test_ctrl_c_stops_both_servers(tmp_path: Path) -> None:
    port, catalog_port = _free_port(), _free_port()
    started = Launcher(tmp_path, "--port", str(port), "--catalog-port", str(catalog_port))
    try:
        started.read_until(SIGN_IN)
        assert _listening(port) and _listening(catalog_port)
        started.process.send_signal(signal.SIGINT)
        assert started.process.wait(timeout=20) == 0
        assert not _listening(port), "the console outlived the launcher"
        assert not _listening(catalog_port), "the fake catalog-api outlived the launcher"
    finally:
        started.stop()


def test_a_killed_launcher_leaves_no_server_behind(tmp_path: Path) -> None:
    port, catalog_port = _free_port(), _free_port()
    started = Launcher(tmp_path, "--port", str(port), "--catalog-port", str(catalog_port))
    try:
        started.read_until(SIGN_IN)
        started.process.kill()  # Only the launcher: the servers are in their own process groups.
        started.process.wait(timeout=10)
        deadline = time.monotonic() + 10
        while (_listening(port) or _listening(catalog_port)) and time.monotonic() < deadline:
            time.sleep(0.25)
        assert not _listening(port) and not _listening(catalog_port)
    finally:
        started.stop()


def test_a_taken_console_port_is_refused_with_the_way_out(tmp_path: Path) -> None:
    with socket.socket() as squatter:
        squatter.bind(("127.0.0.1", 0))
        squatter.listen()
        port = squatter.getsockname()[1]
        started = Launcher(tmp_path, "--port", str(port))
        try:
            assert started.process.wait(timeout=30) == 1
        finally:
            started.stop()
    message = started.log.read_text()
    assert f"Port {port} already has a listener" in message
    assert "--port" in message


def test_just_dev_runs_the_launcher() -> None:
    just = shutil.which("just")
    assert just is not None
    dry_run = subprocess.run([just, "--dry-run", "dev"], cwd=ROOT, check=True, capture_output=True, text=True)  # noqa: S603
    assert "uv run python -m tests.dev_server" in f"{dry_run.stdout}\n{dry_run.stderr}"


def test_the_readme_development_section_starts_with_just_dev_and_its_real_sign_in() -> None:
    readme = (ROOT / "README.md").read_text()
    development = readme.split("\n## Development\n", 1)[1].split("\n## ", 1)[0]
    first_command = re.search(r"```bash\n(.*?)```", development, flags=re.DOTALL)
    assert first_command is not None
    assert first_command.group(1).strip() == "just dev"
    assert f"`{ADMIN_EMAIL}` / `{ADMIN_PASSWORD}`" in development
    interface = [line for line in development.splitlines() if line.startswith("- `just ")]
    assert interface[0].startswith("- `just dev`")
    quick_start = readme.split("\n## Quick start\n", 1)[1].split("\n## ", 1)[0]
    assert "`just dev`" in quick_start
