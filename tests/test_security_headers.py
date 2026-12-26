"""Every HTTP response from the console carries the security headers, and the shell fits the CSP."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dashboard.dashboard import CONTENT_SECURITY_POLICY, SECURITY_HEADERS, app


STATIC = Path(__file__).resolve().parents[1] / "dashboard" / "static"

# One path per route class: shell page, redirect, public API, gated API (401), static assets, 404.
ROUTES = [
    "/",
    "/index.html",
    "/admin",
    "/health",
    "/api/ws-ticket",
    "/api/metrics",
    "/dashboard.js",
    "/theme.js",
    "/brand/favicon.svg",
    "/no-such-page",
]


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(app, follow_redirects=False)


@pytest.mark.parametrize("path", ROUTES)
def test_every_route_class_carries_the_security_headers(client: TestClient, path: str) -> None:
    response = client.get(path)

    for name, value in SECURITY_HEADERS.items():
        assert response.headers.get(name) == value, f"{name} missing on {path} ({response.status_code})"


def test_post_and_error_responses_carry_the_headers(client: TestClient) -> None:
    response = client.post("/api/ws-ticket")

    assert response.status_code >= 400
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Content-Security-Policy"] == CONTENT_SECURITY_POLICY


def test_csp_forbids_framing_and_script_escape_hatches() -> None:
    directives = {part.split()[0]: part.split()[1:] for part in CONTENT_SECURITY_POLICY.split("; ")}

    assert directives["frame-ancestors"] == ["'none'"]
    assert "'unsafe-eval'" not in CONTENT_SECURITY_POLICY
    assert "'unsafe-inline'" not in directives["script-src"]
    assert directives["script-src"] == ["'self'"]
    assert directives["object-src"] == ["'none'"]
    assert SECURITY_HEADERS["X-Frame-Options"] == "DENY"
    assert SECURITY_HEADERS["Referrer-Policy"] == "no-referrer"


def test_shell_has_no_inline_script_or_event_handler() -> None:
    markup = (STATIC / "index.html").read_text()

    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", markup), "inline <script> would be blocked by script-src 'self'"
    assert not re.search(r"\son[a-z]+=\"", markup), "inline event handlers would be blocked by script-src 'self'"
    assert not re.search(r"javascript:", markup)
