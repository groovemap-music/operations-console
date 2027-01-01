"""Run the console locally over fixture readings and a fake catalog-api: ``just dev``.

Started from the README alone, the console shows a login form that nothing can pass: signing in
needs catalog-api and an admin account, and the views need Neo4j, PostgreSQL, and RabbitMQ.
This launcher serves the browser suite's two servers instead, on localhost: the console's real
routes over fixed readings (``tests.dashboard_test_app:create_test_app``) and the in-memory
catalog-api (``tests.fake_catalog_api:create_app``) the console validates every session against.
It prints the URL and the fixture sign-in, then runs until Ctrl-C.

Each server runs through ``tests.serve_test_app``, so it answers with this run's token and exits
when the launcher is gone, even when the launcher is killed outright. A port that already has a
listener is refused rather than trusted. The session cookie is plain (``SESSION_COOKIE_SECURE``
defaults to ``false`` here) so every browser keeps it over ``http://localhost``; Safari drops a
Secure one there. Both servers bind ``127.0.0.1`` only.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from tests.fake_catalog_api import ADMIN_EMAIL, ADMIN_PASSWORD


if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import FrameType


ROOT = Path(__file__).resolve().parents[1]
CONSOLE_APP = "tests.dashboard_test_app:create_demo_app"
CATALOG_APP = "tests.fake_catalog_api:create_demo_app"
DEFAULT_PORT = 8003
READY_SECONDS = 30.0


class LaunchError(RuntimeError):
    """A server could not be started; the message says why and what to do."""


@dataclass
class DevServers:
    """The two running servers and where they listen."""

    console_url: str
    catalog_url: str
    console: subprocess.Popen[bytes]
    catalog: subprocess.Popen[bytes]

    def exited(self) -> str | None:
        """The name of a server that has stopped, or None while both run."""
        for name, process in (("console", self.console), ("fake catalog-api", self.catalog)):
            if process.poll() is not None:
                return name
        return None


def banner(servers: DevServers) -> str:
    """What the launcher prints once both servers answer."""
    return "\n".join(
        (
            "",
            "GrooveMap operations console: development fixtures",
            f"  Open      {servers.console_url}",
            f"  Sign in   {ADMIN_EMAIL} / {ADMIN_PASSWORD}",
            f"  catalog   {servers.catalog_url} (fake; test controls under /__fake__/)",
            "Readings are fixed fixtures, not a live stack. Press Ctrl-C to stop.",
            "",
        )
    )


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _refuse_taken(port: int, flag: str) -> None:
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise LaunchError(f"Port {port} already has a listener. Stop it, or choose another port with {flag} <port>.")


def _start(app: str, port: int, env: dict[str, str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # noqa: S603  # Fixed fixture-server modules, never external input.
        [sys.executable, "-m", "tests.serve_test_app", app, str(port)],
        env=env,
        cwd=ROOT,
        start_new_session=True,  # Its own process group: Ctrl-C reaches the launcher, which stops it.
    )


def _stop(process: subprocess.Popen[bytes]) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, sig)
        try:
            process.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            continue


def _wait_ready(name: str, process: subprocess.Popen[bytes], url: str, token: str) -> None:
    """Wait until ``url`` answers 200 with this run's token, or fail with why."""
    deadline = time.monotonic() + READY_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise LaunchError(f"The {name} exited with status {process.returncode} before it answered {url}; its output is above.")
        with contextlib.suppress(httpx.HTTPError):
            response = httpx.get(url, timeout=1.0)
            if response.status_code == 200 and response.headers.get("x-e2e-run") == token:
                return
        time.sleep(0.25)
    raise LaunchError(f"The {name} did not answer {url} within {READY_SECONDS:.0f} seconds.")


@contextlib.contextmanager
def serve(port: int = DEFAULT_PORT, catalog_port: int = 0) -> Iterator[DevServers]:
    """Start the fake catalog-api and the console wired to it; stop both on exit.

    ``catalog_port`` 0 takes any free port. Yields once both answer their health routes.
    """
    catalog_port = catalog_port or _free_port()
    _refuse_taken(port, "--port")
    _refuse_taken(catalog_port, "--catalog-port")
    token = uuid.uuid4().hex
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, (str(ROOT), os.environ.get("PYTHONPATH")))),
        "PYTHONUNBUFFERED": "1",
        "E2E_RUN_TOKEN": token,
        "API_HOST": "127.0.0.1",
        "API_PORT": str(catalog_port),
    }
    env.setdefault("SESSION_COOKIE_SECURE", "false")
    catalog_url = f"http://127.0.0.1:{catalog_port}"
    console_url = f"http://localhost:{port}"
    catalog = _start(CATALOG_APP, catalog_port, env)
    try:
        _wait_ready("fake catalog-api", catalog, f"{catalog_url}/__fake__/health", token)
        console = _start(CONSOLE_APP, port, env)
        try:
            _wait_ready("console", console, f"http://127.0.0.1:{port}/health", token)
            yield DevServers(console_url=console_url, catalog_url=catalog_url, console=console, catalog=catalog)
        finally:
            _stop(console)
    finally:
        _stop(catalog)


def _stop_on_sigterm(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt  # The same clean stop as Ctrl-C.


def main(argv: list[str] | None = None) -> int:
    """Serve until Ctrl-C (or SIGTERM); 1 when a server could not start or stopped by itself."""
    parser = argparse.ArgumentParser(prog="just dev", description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"console port (default {DEFAULT_PORT})")
    parser.add_argument("--catalog-port", type=int, default=0, help="fake catalog-api port (default: any free port)")
    args = parser.parse_args(argv)
    # Explicit, so Ctrl-C stops the servers even when the launcher inherited SIGINT ignored (a background job).
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, _stop_on_sigterm)
    try:
        with serve(args.port, args.catalog_port) as servers:
            print(banner(servers), flush=True)
            while (stopped := servers.exited()) is None:
                time.sleep(0.5)
            print(f"The {stopped} stopped; shutting down.", file=sys.stderr, flush=True)
            return 1
    except LaunchError as error:
        print(f"just dev: {error}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
