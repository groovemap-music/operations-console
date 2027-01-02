"""Platform service health: the checks, their concurrency, the jobs, and what a down service raises."""

import asyncio
import logging
import socket
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx
import pytest

from dashboard import dashboard as console
from dashboard import platform_health as ph
from dashboard.events import EventDetector


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _client_over(handler: Any) -> Any:
    """A stand-in for ``httpx.AsyncClient`` answering from ``handler`` with the caller's timeout."""

    def factory(*_args: Any, **kwargs: Any) -> httpx.AsyncClient:
        return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), timeout=kwargs.get("timeout"))

    return factory


def _probe(name: str) -> ph.Probe:
    return next(p for p in ph.build_probes("http://rabbitmq:15692") if p.name == name)


async def _check(probe: ph.Probe, handler: Any) -> ph.PlatformService:
    async with _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler)) as client:
        return await ph.check_probe(client, probe)


class TestProbes:
    def test_every_long_running_service_is_covered_by_group(self) -> None:
        by_group: dict[str, list[str]] = {}
        for probe in ph.build_probes("http://rabbitmq:15692"):
            by_group.setdefault(probe.group, []).append(probe.name)
        assert by_group == {
            "applications": ["catalog-api", "explore", "insights"],
            "data": ["valkey", "rabbitmq"],
            "observability": [
                "victoria-metrics",
                "victoria-traces",
                "otel-collector",
                "grafana",
                "postgres-exporter",
                "valkey-exporter",
                "cadvisor",
                "node-exporter",
            ],
        }

    def test_urls_are_the_ones_verified_against_the_deployment(self) -> None:
        urls = {p.name: p.target for p in ph.build_probes("http://rabbitmq:15692")}
        assert urls["catalog-api"] == "http://api:8005/health"  # the health port, not the API port 8004
        assert urls["explore"] == "http://explore:8007/health"
        assert urls["insights"] == "http://insights:8009/health"
        assert urls["valkey"] == "valkey:6379"
        assert urls["rabbitmq"] == "http://rabbitmq:15692/metrics/detailed?family=node_coarse_metrics"
        assert urls["victoria-metrics"] == "http://victoria-metrics:8428/health"
        assert urls["victoria-traces"] == "http://victoria-traces:10428/health"
        assert urls["otel-collector"] == "http://otel-collector:13133"
        assert urls["grafana"] == "http://grafana:3000/api/health"
        assert urls["postgres-exporter"] == "http://postgres-exporter:9187/"
        assert urls["valkey-exporter"] == "http://valkey-exporter:9121/metrics"
        assert urls["cadvisor"] == "http://cadvisor:8080/healthz"
        assert urls["node-exporter"] == "http://node-exporter:9100/"

    def test_the_consoles_own_settings_are_honoured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VICTORIA_METRICS_URL", "http://vm.internal:9000/")
        monkeypatch.setenv("GRAFANA_API_URL", "http://grafana.internal:3001")
        urls = {p.name: p.target for p in ph.build_probes("http://broker:15692")}
        assert urls["victoria-metrics"] == "http://vm.internal:9000/health"
        assert urls["grafana"] == "http://grafana.internal:3001/api/health"
        assert urls["rabbitmq"].startswith("http://broker:15692/")

    def test_the_browser_facing_grafana_url_is_not_used_for_the_server_side_check(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GRAFANA_API_URL", raising=False)
        monkeypatch.setenv("GRAFANA_URL", "https://grafana.example.com")
        assert _probe("grafana").target == "http://grafana:3000/api/health"


_ALL_PROBES = (
    "catalog-api",
    "explore",
    "insights",
    "valkey",
    "rabbitmq",
    "victoria-metrics",
    "victoria-traces",
    "otel-collector",
    "grafana",
    "postgres-exporter",
    "valkey-exporter",
    "cadvisor",
    "node-exporter",
)


class TestTargets:
    """Every probe's URL and mode come from the environment; the defaults are today's targets."""

    def test_the_defaults_are_local_and_probe_the_compose_addresses(self) -> None:
        probes = {p.name: p for p in ph.build_probes("http://rabbitmq:15692")}
        assert {p.mode for p in probes.values()} == {"local"}
        assert {p.skipped for p in probes.values()} == {None}
        assert probes["postgres-exporter"].target == "http://postgres-exporter:9187/"
        assert probes["valkey-exporter"].target == "http://valkey-exporter:9121/metrics"

    @pytest.mark.parametrize("name", _ALL_PROBES)
    def test_every_probe_can_be_disabled_and_is_then_not_probed(self, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(f"{name.upper().replace('-', '_')}_MODE", "disabled")
        probe = _probe(name)
        assert (probe.mode, probe.skipped, probe.target) == ("disabled", "disabled", "")

    @pytest.mark.parametrize("name", _ALL_PROBES)
    def test_a_shared_probe_with_no_endpoint_is_unconfigured(self, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(f"{name.upper().replace('-', '_')}_MODE", "shared")
        probe = _probe(name)
        assert (probe.mode, probe.skipped, probe.target) == ("shared", "unconfigured", "")

    def test_a_shared_probe_uses_the_given_endpoint_and_the_probes_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("POSTGRES_EXPORTER_MODE", "shared")
        monkeypatch.setenv("POSTGRES_EXPORTER_URL", "http://pg-shared.lan:9187/")
        monkeypatch.setenv("CADVISOR_URL", "http://cadvisor.lan:8081")
        probes = {p.name: p for p in ph.build_probes("http://rabbitmq:15692")}
        assert (probes["postgres-exporter"].mode, probes["postgres-exporter"].target) == ("shared", "http://pg-shared.lan:9187/")
        assert (probes["cadvisor"].mode, probes["cadvisor"].target) == ("local", "http://cadvisor.lan:8081/healthz")

    def test_shared_grafana_falls_back_to_the_browser_facing_url_as_the_alerts_do(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GRAFANA_MODE", "shared")
        monkeypatch.delenv("GRAFANA_API_URL", raising=False)
        monkeypatch.setenv("GRAFANA_URL", "https://grafana.example.net")
        assert _probe("grafana").target == "https://grafana.example.net/api/health"
        monkeypatch.setenv("GRAFANA_API_URL", "http://grafana.lan:3000")
        assert _probe("grafana").target == "http://grafana.lan:3000/api/health"

    def test_a_mode_that_is_not_one_is_unconfigured_and_says_so(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CADVISOR_MODE", "remote")
        probe = _probe("cadvisor")
        assert probe.skipped == "unconfigured"
        assert probe.note is not None
        assert "CADVISOR_MODE" in probe.note

    @pytest.mark.asyncio
    async def test_a_disabled_probe_reads_disabled_without_a_request(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("POSTGRES_EXPORTER_MODE", "disabled")

        def refuse(_r: httpx.Request) -> httpx.Response:
            raise AssertionError("a disabled probe must not be requested")

        reading = await _check(_probe("postgres-exporter"), refuse)
        assert (reading.status, reading.state, reading.mode, reading.endpoint) == ("disabled", "disabled", "disabled", None)
        assert reading.error == "disabled by POSTGRES_EXPORTER_MODE"

    @pytest.mark.asyncio
    async def test_an_unconfigured_probe_is_not_unreachable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("NODE_EXPORTER_MODE", "shared")
        reading = await _check(_probe("node-exporter"), lambda _r: httpx.Response(200))
        assert (reading.status, reading.state, reading.endpoint) == ("unconfigured", "unconfigured", None)
        assert reading.error == "shared, but no endpoint: set NODE_EXPORTER_URL"

    @pytest.mark.asyncio
    async def test_a_healthy_shared_probe_shows_the_endpoint_it_probed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("POSTGRES_EXPORTER_MODE", "shared")
        monkeypatch.setenv("POSTGRES_EXPORTER_URL", "http://pg-shared.lan:9187")
        reading = await _check(_probe("postgres-exporter"), lambda _r: httpx.Response(200))
        assert (reading.status, reading.state, reading.mode, reading.endpoint) == ("healthy", "shared", "shared", "http://pg-shared.lan:9187/")

    @pytest.mark.asyncio
    async def test_a_shared_probe_that_does_not_answer_has_failed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("POSTGRES_EXPORTER_MODE", "shared")
        monkeypatch.setenv("POSTGRES_EXPORTER_URL", "http://pg-shared.lan:9187")

        def down(_r: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        reading = await _check(_probe("postgres-exporter"), down)
        assert (reading.status, reading.state, reading.mode) == ("unreachable", "failed", "shared")

    @pytest.mark.asyncio
    async def test_a_local_probe_is_healthy_or_failed(self) -> None:
        ok = await _check(_probe("grafana"), lambda _r: httpx.Response(200))
        bad = await _check(_probe("grafana"), lambda _r: httpx.Response(503))
        assert (ok.state, ok.endpoint) == ("healthy", "http://grafana:3000/api/health")
        assert (bad.state, bad.status) == ("failed", "unhealthy")

    def test_a_disabled_or_unconfigured_service_raises_no_event(self) -> None:
        detector = EventDetector()
        detector.observe(_platform_reading(("cadvisor", "observability", "healthy"), at=0))
        assert detector.observe(_platform_reading(("cadvisor", "observability", "disabled"), at=2)) == []
        assert detector.observe(_platform_reading(("cadvisor", "observability", "unconfigured"), at=4)) == []
        assert detector.observe(_platform_reading(("cadvisor", "observability", "healthy"), at=6)) == []


class TestEndpointRedaction:
    SECRET_URL = "http://user:s3cret@pg.lan:9187/metrics?token=abc123#frag"

    @pytest.mark.parametrize(
        ("target", "shown"),
        [
            ("http://user:s3cret@pg.lan:9187/metrics?token=abc123#frag", "http://pg.lan:9187/metrics"),
            ("https://pg.lan/?apikey=x", "https://pg.lan/"),
            ("http://[::1]:9100/", "http://[::1]:9100/"),
            ("user:pw@valkey.lan:6379", "valkey.lan:6379"),
            # Plain targets are unchanged.
            ("http://grafana:3000/api/health", "http://grafana:3000/api/health"),
            ("http://postgres-exporter:9187/", "http://postgres-exporter:9187/"),
            ("valkey:6379", "valkey:6379"),
        ],
    )
    def test_redact_url(self, target: str, shown: str) -> None:
        assert ph.redact_url(target) == shown

    def test_the_defaults_are_unchanged_by_redaction(self) -> None:
        for probe in ph.build_probes("http://rabbitmq:15692"):
            if probe.kind != ph.KIND_VALKEY_PING and "?" not in probe.target:
                assert ph.redact_url(probe.target) == probe.target

    @pytest.mark.asyncio
    async def test_the_api_reading_hides_credentials_but_the_probe_uses_the_full_url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("POSTGRES_EXPORTER_MODE", "shared")
        monkeypatch.setenv("POSTGRES_EXPORTER_URL", "http://user:s3cret@pg.lan:9187/base?token=abc123")
        requested: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            requested.append(str(request.url))
            return httpx.Response(200)

        reading = await _check(_probe("postgres-exporter"), answer)
        assert reading.endpoint == "http://pg.lan:9187/base/"
        assert "s3cret" in requested[0]
        assert "abc123" in requested[0]
        assert "s3cret" not in reading.model_dump_json()
        assert "abc123" not in reading.model_dump_json()

    @pytest.mark.asyncio
    async def test_error_text_and_logs_do_not_carry_the_secret(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        monkeypatch.setenv("POSTGRES_EXPORTER_MODE", "shared")
        monkeypatch.setenv("POSTGRES_EXPORTER_URL", "http://user:s3cret@pg.lan:9187/base?token=abc123")

        def down(_r: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("cannot connect to http://user:s3cret@pg.lan:9187/?token=abc123 (refused)")

        with caplog.at_level(logging.DEBUG):
            reading = await _check(_probe("postgres-exporter"), down)
        assert reading.state == "failed"
        assert reading.error == "connection refused"
        assert reading.error_detail == "cannot connect to http://pg.lan:9187/ (refused)"
        assert "s3cret" not in reading.model_dump_json()
        assert "s3cret" not in caplog.text
        assert "abc123" not in caplog.text


class TestSecretsNeverSurface:
    """The probe's own target is scrubbed in every form, whatever the URL looks like."""

    @staticmethod
    def _error_text(secret_target: str, message: str) -> str:
        probe = ph.Probe("x", "observability", secret_target)
        return ph._reading(probe, "unreachable", message).model_dump_json()

    def test_odd_characters_in_the_password(self) -> None:
        target = "http://admin:p@ss'w\"o)rd<1>@pg.lan:9187/m?token=t0k3n"
        out = self._error_text(target, f"boom connecting to {target} failed; password p@ss'w\"o)rd<1> rejected, query token=t0k3n")
        for secret in ("p@ss", 'w\\"o', "rd<1>", "t0k3n", "admin"):
            assert secret not in out

    def test_percent_encoded_forms_are_scrubbed_too(self) -> None:
        out = self._error_text("http://u:p%40ss%27@h.lan:1/", "saw u:p%40ss%27 and u:p@ss'")
        assert "p%40ss" not in out
        assert "p@ss" not in out

    def test_a_scheme_less_target_with_userinfo_and_query(self) -> None:
        out = self._error_text("user:pw123@valkey.lan:6379?auth=zz9", "connect user:pw123@valkey.lan:6379?auth=zz9 refused; pw123")
        assert "pw123" not in out
        assert "zz9" not in out
        assert "user:" not in out

    def test_an_unparseable_url_is_replaced_whole(self) -> None:
        target = "http://u:sEcr3t@[::1:9187/x?k=v4lue"  # unbalanced bracket: urlsplit rejects it
        assert ph.redact_url(target) == "<redacted url>"
        out = self._error_text(target, f"bad url {target}")
        assert "sEcr3t" not in out
        assert "v4lue" not in out

    def test_the_text_net_takes_the_whole_token_of_a_url_it_was_not_told_about(self) -> None:
        text = "failed: https://a:b'c@h.lan/p?x=1'2 (retrying), see http://[bad/?q=9."
        shown = ph.redact_text(text)
        assert "b'c" not in shown
        assert "x=1" not in shown
        assert "q=9" not in shown
        assert shown.startswith("failed: https://h.lan/p")


_AMBIGUOUS = [
    ("http://user:p/ss@h:1", "p/ss"),
    ("http://u:p?x@h:1", "x@h"),
    ("http://u:p#x@h:1", "x@h"),
    ("http://u@x:p@h:1", "x:p"),
    ("http://u:pa\\ss@h:1", "pa\\ss"),
    ("http://u:pa\tss@h:1", "pass"),
]
_ENCODED = [
    ("http://user:p%2Fss@h.lan:1/m", "http://h.lan:1/m", "p%2Fss"),
    ("http://u:p%3Fx@h.lan:1", "http://h.lan:1", "p%3Fx"),
    ("http://u:p%23x@h.lan:1", "http://h.lan:1", "p%23x"),
    ("http://u%40x:p@h.lan:1", "http://h.lan:1", "u%40x"),
]


class TestAmbiguousTargets:
    @pytest.mark.parametrize(("target", "secret"), _AMBIGUOUS)
    def test_redaction_fails_closed(self, target: str, secret: str) -> None:
        assert ph.is_ambiguous(target)
        assert ph.redact_url(target) == "<redacted url>"
        assert ph.scrub(f"cannot reach {target} ({secret})", target) == "<redacted url>"
        assert secret not in ph.redact_text(f"error: {target}.")

    @pytest.mark.parametrize("target", ["user:p/ss@h:1", "u:p?x@h:1", "u:p#x@h:1", "u@x:p@h:1"])
    def test_scheme_less_ambiguous_targets_fail_closed(self, target: str) -> None:
        assert ph.redact_url(target) == "<redacted url>"

    @pytest.mark.parametrize(("target", "shown", "secret"), _ENCODED)
    def test_percent_encoded_userinfo_is_unambiguous_and_redacts(self, target: str, shown: str, secret: str) -> None:
        assert not ph.is_ambiguous(target)
        assert ph.redact_url(target) == shown
        assert secret not in ph.scrub(f"failed {target} with {secret}", target)

    @pytest.mark.parametrize(("target", "_secret"), _AMBIGUOUS)
    @pytest.mark.asyncio
    async def test_an_ambiguous_configured_target_is_unconfigured_and_never_echoed(
        self, target: str, _secret: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("POSTGRES_EXPORTER_MODE", "shared")
        monkeypatch.setenv("POSTGRES_EXPORTER_URL", target)

        def refuse(_r: httpx.Request) -> httpx.Response:
            raise AssertionError("an ambiguous target must not be probed")

        reading = await _check(_probe("postgres-exporter"), refuse)
        assert (reading.state, reading.endpoint) == ("unconfigured", None)
        assert reading.error == "POSTGRES_EXPORTER_URL is not an unambiguous http(s) URL (percent-encode credentials)"
        assert target not in reading.model_dump_json()

    @pytest.mark.asyncio
    async def test_an_encoded_credentialed_target_is_probed_and_redacted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("POSTGRES_EXPORTER_MODE", "shared")
        monkeypatch.setenv("POSTGRES_EXPORTER_URL", "http://user:p%2Fss@pg.lan:9187")
        reading = await _check(_probe("postgres-exporter"), lambda _r: httpx.Response(200))
        assert (reading.state, reading.endpoint) == ("shared", "http://pg.lan:9187/")
        assert "p%2Fss" not in reading.model_dump_json()

    def test_a_target_without_an_http_scheme_is_unconfigured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CADVISOR_URL", "cadvisor.lan:8080")
        assert _probe("cadvisor").skipped == "unconfigured"

    def test_the_defaults_and_plain_targets_are_not_ambiguous(self) -> None:
        for probe in ph.build_probes("http://rabbitmq:15692"):
            if probe.kind != ph.KIND_VALKEY_PING:
                assert not ph.is_ambiguous(probe.target)


class TestValkeyAddress:
    @pytest.mark.parametrize("address", ["valkey:6379", "valkey.lan:6379", "10.0.0.5:6380", "[::1]:6379"])
    def test_a_valid_address_is_probed(self, address: str, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VALKEY_HEALTH_ADDRESS", address)
        probe = _probe("valkey")
        assert (probe.skipped, probe.target) == (None, address)

    @pytest.mark.parametrize(
        "address", ["user:pw@valkey:6379", "valkey", "valkey:99999", "valkey:0", "valkey:6379?auth=s3", "redis://valkey:6379", "val key:1", ":6379"]
    )
    def test_a_malformed_address_is_unconfigured_with_a_fixed_message(self, address: str, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VALKEY_HEALTH_ADDRESS", address)
        probe = _probe("valkey")
        assert (probe.skipped, probe.target) == ("unconfigured", "")
        assert probe.note == "VALKEY_HEALTH_ADDRESS is not a valid host:port"

    @pytest.mark.asyncio
    async def test_a_malformed_shared_address_never_reaches_the_api(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VALKEY_MODE", "shared")
        monkeypatch.setenv("VALKEY_HEALTH_ADDRESS", "user:hunter2@valkey:6379")
        reading = await ph.check_probe(None, _probe("valkey"))  # type: ignore[arg-type]
        assert (reading.state, reading.endpoint) == ("unconfigured", None)
        assert "hunter2" not in reading.model_dump_json()


class TestPathJoining:
    def test_the_path_joins_before_the_query_and_the_query_is_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CADVISOR_URL", "http://user:pw@cadvisor.lan:8081/prefix/?token=abc")
        assert _probe("cadvisor").target == "http://user:pw@cadvisor.lan:8081/prefix/healthz?token=abc"

    def test_a_query_in_the_probe_path_is_merged_with_the_targets(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RABBITMQ_PROMETHEUS_URL", "http://broker:15692?auth=1")
        assert _probe("rabbitmq").target == "http://broker:15692/metrics/detailed?auth=1&family=node_coarse_metrics"

    def test_a_trailing_slash_or_no_path_is_handled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("VICTORIA_METRICS_URL", "http://vm.lan:8428/")
        assert _probe("victoria-metrics").target == "http://vm.lan:8428/health"
        monkeypatch.setenv("OTEL_COLLECTOR_HEALTH_URL", "http://otel.lan:13133/health?x=1")
        assert _probe("otel-collector").target == "http://otel.lan:13133/health?x=1"


class TestChecks:
    @pytest.mark.asyncio
    async def test_a_200_is_healthy(self) -> None:
        reading = await _check(_probe("catalog-api"), lambda _r: httpx.Response(200, json={"status": "healthy"}))
        assert (reading.status, reading.error, reading.group) == ("healthy", None, "applications")
        assert reading.last_seen is not None

    @pytest.mark.asyncio
    async def test_an_answer_that_is_not_a_200_is_unhealthy_with_the_code(self) -> None:
        reading = await _check(_probe("grafana"), lambda _r: httpx.Response(503))
        assert (reading.status, reading.error) == ("unhealthy", "HTTP 503")

    @pytest.mark.asyncio
    async def test_no_answer_is_unreachable(self) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        reading = await _check(_probe("explore"), refuse)
        assert (reading.status, reading.error, reading.last_seen) == ("unreachable", "connection refused", None)

    @pytest.mark.asyncio
    async def test_a_resolver_failure_reads_as_host_name_not_found_with_the_raw_text_kept(self) -> None:
        def unresolvable(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known", request=request)

        reading = await _check(_probe("explore"), unresolvable)
        assert (reading.status, reading.error) == ("unreachable", "host name not found")
        assert reading.error_detail == "[Errno 8] nodename nor servname provided, or not known"

    @pytest.mark.asyncio
    async def test_the_resolver_error_type_is_recognised_through_the_wrapper(self) -> None:
        def unresolvable(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("lookup failed", request=request) from socket.gaierror(8, "no such host")

        assert (await _check(_probe("explore"), unresolvable)).error == "host name not found"

    @pytest.mark.asyncio
    async def test_a_refused_connection_and_a_timeout_are_named_in_plain_words(self) -> None:
        def refused(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("[Errno 61] Connection refused", request=request) from ConnectionRefusedError(61, "Connection refused")

        def slow(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("handshake", request=request)

        refused_reading = await _check(_probe("explore"), refused)
        assert (refused_reading.error, refused_reading.error_detail) == ("connection refused", "[Errno 61] Connection refused")
        assert (await _check(_probe("explore"), slow)).error == "timed out"

    def test_text_that_names_no_known_cause_is_left_alone(self) -> None:
        assert ph.plain_cause(RuntimeError("boom")) is None

    @pytest.mark.asyncio
    async def test_the_valkey_exporter_is_healthy_only_while_it_sees_valkey(self) -> None:
        probe = _probe("valkey-exporter")
        up = await _check(probe, lambda _r: httpx.Response(200, text="# HELP\nredis_up 1\nredis_uptime_in_seconds 59\n"))
        down = await _check(probe, lambda _r: httpx.Response(200, text="redis_up 0\n"))
        missing = await _check(probe, lambda _r: httpx.Response(200, text="process_cpu_seconds_total 1\n"))
        assert up.status == "healthy"
        assert (down.status, down.error) == ("unhealthy", "exporter cannot reach Valkey (redis_up 0)")
        assert (missing.status, missing.error) == ("unhealthy", "redis_up not reported")


async def _serve(reply: bytes) -> tuple[asyncio.Server, str]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()
        writer.write(reply)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, f"127.0.0.1:{server.sockets[0].getsockname()[1]}"


class TestValkeyPing:
    @staticmethod
    async def _ping(reply: bytes) -> ph.PlatformService:
        server, address = await _serve(reply)
        async with server:
            return await ph.check_probe(MagicMock(), ph.Probe("valkey", "data", address, ph.KIND_VALKEY_PING))

    @pytest.mark.asyncio
    async def test_pong_is_healthy(self) -> None:
        assert (await self._ping(b"+PONG\r\n")).status == "healthy"

    @pytest.mark.asyncio
    async def test_noauth_is_healthy_because_a_password_protected_server_is_still_up(self) -> None:
        reading = await self._ping(b"-NOAUTH Authentication required.\r\n")
        assert (reading.status, reading.error) == ("healthy", None)

    @pytest.mark.asyncio
    async def test_loading_is_unhealthy(self) -> None:
        reading = await self._ping(b"-LOADING Valkey is loading the dataset in memory\r\n")
        assert (reading.status, reading.error) == ("unhealthy", "unexpected reply to PING: -LOADING Valkey is loading the dataset i")

    @pytest.mark.asyncio
    async def test_any_other_error_is_unhealthy(self) -> None:
        reading = await self._ping(b"-ERR unknown command\r\n")
        assert (reading.status, reading.error) == ("unhealthy", "unexpected reply to PING: -ERR unknown command")

    @pytest.mark.asyncio
    async def test_a_closed_port_is_unreachable(self) -> None:
        server, address = await _serve(b"+PONG\r\n")
        server.close()
        await server.wait_closed()
        reading = await ph.check_probe(MagicMock(), ph.Probe("valkey", "data", address, ph.KIND_VALKEY_PING))
        assert reading.status == "unreachable"


class TestConcurrency:
    @pytest.mark.asyncio
    async def test_one_slow_target_delays_the_poll_by_no_more_than_the_timeout(self) -> None:
        probes = [p for p in ph.build_probes("http://rabbitmq:15692") if p.kind != ph.KIND_VALKEY_PING]
        slow = "http://api:8005/health"

        async def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == slow:
                await asyncio.sleep(30)
            await asyncio.sleep(0.05)
            return httpx.Response(200, text="redis_up 1\n")

        with patch("httpx.AsyncClient", side_effect=_client_over(handler)):
            started = time.monotonic()
            readings = await ph.poll_platform(probes, timeout=0.5)
            elapsed = time.monotonic() - started

        assert elapsed < 1.5  # the timeout plus slack; sequential polling would take many multiples of it
        by_name = {r.name: r for r in readings}
        assert by_name["catalog-api"].status == "unreachable"
        assert by_name["catalog-api"].error == "no answer within 0.5s"
        assert [r.name for r in readings] == [p.name for p in probes]
        assert {r.status for name, r in by_name.items() if name != "catalog-api"} == {"healthy"}

    @pytest.mark.asyncio
    async def test_pipeline_services_are_polled_at_once_and_keep_their_order(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "graphinator":
                await asyncio.sleep(0.4)
            return httpx.Response(200, json={"status": "healthy"})

        with patch("dashboard.dashboard.get_config", return_value=Mock()):
            app = console.DashboardApp()
        targets = [
            ("extractor-discogs", "http://extractor-discogs:8000/health"),
            ("graphinator", "http://graphinator:8001/health"),
            ("tableinator", "http://tableinator:8002/health"),
        ]
        with patch("httpx.AsyncClient", side_effect=_client_over(handler)):
            started = time.monotonic()
            statuses = await app.get_service_statuses(targets)
            elapsed = time.monotonic() - started
        assert [s.name for s in statuses] == [name for name, _ in targets]
        assert elapsed < 0.4 * 2


def _postgres_up() -> console.DatabaseInfo:
    return console.DatabaseInfo(name="PostgreSQL", status="healthy", connection_count=1, size=None, error=None)


class TestPipelineDown:
    @pytest.mark.asyncio
    async def test_a_pipeline_whose_services_are_all_unreachable_is_reported_as_down(self) -> None:
        """Regression: it used to be dropped from the reading, so an outage looked like an absent pipeline."""
        with patch("dashboard.dashboard.get_config", return_value=Mock()):
            app = console.DashboardApp()

        async def statuses(configs: list[tuple[str, str]]) -> list[console.ServiceStatus]:
            reachable = configs[0][0] == "extractor-discogs"
            return [
                console.ServiceStatus(
                    name=name, status="healthy" if reachable else "unknown", last_seen=None, current_task=None, progress=None, error=None
                )
                for name, _ in configs
            ]

        with (
            patch.object(app, "get_service_statuses", side_effect=statuses),
            patch.object(app, "get_queue_info", new_callable=AsyncMock, return_value=None),
            patch.object(app, "get_platform_health", new_callable=AsyncMock, return_value=[]),
            patch.object(app, "read_postgres", new_callable=AsyncMock, return_value=_postgres_up()),
            patch.object(app, "read_neo4j", new_callable=AsyncMock, return_value=None),
            patch.object(app, "get_job_status", new_callable=AsyncMock, return_value=[]),
        ):
            metrics = await app.collect_all_metrics()

        assert set(metrics.pipelines) == {"discogs", "musicbrainz"}
        assert metrics.pipelines["musicbrainz"].down is True
        assert {s.status for s in metrics.pipelines["musicbrainz"].services} == {"unknown"}
        assert metrics.pipelines["discogs"].down is False

    @pytest.mark.asyncio
    async def test_the_reading_carries_the_platform_with_the_datastores_in_the_data_group(self) -> None:
        with patch("dashboard.dashboard.get_config", return_value=Mock()):
            app = console.DashboardApp()
        seen = datetime.now(UTC)
        probed = [
            ph.PlatformService(name=n, group=g, status="healthy", last_seen=seen, error=None)
            for n, g in (("catalog-api", "applications"), ("valkey", "data"), ("grafana", "observability"))
        ]
        databases = [
            console.DatabaseInfo(name="PostgreSQL", status="healthy", connection_count=1, size=None, error=None),
            console.DatabaseInfo(name="Neo4j", status="unhealthy", connection_count=0, size=None, error="refused"),
        ]
        with (
            patch.object(app, "get_service_statuses", new_callable=AsyncMock, return_value=[]),
            patch.object(app, "get_queue_info", new_callable=AsyncMock, return_value=[]),
            patch.object(app, "get_platform_health", new_callable=AsyncMock, return_value=probed),
            patch.object(app, "read_postgres", new_callable=AsyncMock, return_value=databases[0]),
            patch.object(app, "read_neo4j", new_callable=AsyncMock, return_value=databases[1]),
            patch.object(app, "get_job_status", new_callable=AsyncMock, return_value=[]),
        ):
            metrics = await app.collect_all_metrics()
        assert [(s.name, s.status, s.source) for s in metrics.platform] == [
            ("catalog-api", "healthy", "probe"),
            ("postgres", "healthy", "datastore"),
            ("neo4j", "unhealthy", "datastore"),
            ("valkey", "healthy", "probe"),
            ("grafana", "healthy", "probe"),
        ]
        assert metrics.platform[2].error == "refused"


def _platform_reading(*services: tuple[str, str, str], at: int = 0) -> console.SystemMetrics:
    seen = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=at)
    return console.SystemMetrics(
        pipelines={"discogs": console.PipelineMetrics(services=[], queues=[])},
        databases=[],
        timestamp=seen,
        platform=[ph.PlatformService(name=n, group=g, status=s, last_seen=seen, error=None) for n, g, s in services],
    )


class TestPlatformEvents:
    def test_a_service_going_down_and_recovering_is_in_the_feed(self) -> None:
        detector = EventDetector()
        detector.observe(_platform_reading(("catalog-api", "applications", "healthy"), at=0))
        down = detector.observe(_platform_reading(("catalog-api", "applications", "unreachable"), at=2))
        up = detector.observe(_platform_reading(("catalog-api", "applications", "healthy"), at=4))
        assert [(e["kind"], e["level"], e["subject"], e["message"]) for e in down] == [
            ("service-down", "error", "catalog-api", "catalog-api is unreachable")
        ]
        assert [(e["kind"], e["level"], e["message"]) for e in up] == [("service-recovered", "info", "catalog-api is healthy")]
        assert [e["kind"] for e in detector.backlog()] == ["service-down", "service-recovered"]

    def test_unhealthy_to_unreachable_is_not_a_new_event(self) -> None:
        detector = EventDetector()
        detector.observe(_platform_reading(("valkey", "data", "healthy"), at=0))
        assert len(detector.observe(_platform_reading(("valkey", "data", "unhealthy"), at=2))) == 1
        assert detector.observe(_platform_reading(("valkey", "data", "unreachable"), at=4)) == []

    def test_an_observability_outage_is_a_warning(self) -> None:
        detector = EventDetector()
        detector.observe(_platform_reading(("grafana", "observability", "healthy"), at=0))
        [event] = detector.observe(_platform_reading(("grafana", "observability", "unhealthy"), at=2))
        assert event["level"] == "warning"

    def test_the_first_reading_is_a_baseline(self) -> None:
        detector = EventDetector()
        assert detector.observe(_platform_reading(("explore", "applications", "unreachable"))) == []

    def test_a_datastore_row_is_left_to_the_datastore_events(self) -> None:
        detector = EventDetector()
        row = ph.PlatformService(name="neo4j", group="data", status="healthy", last_seen=None, error=None, source="datastore")
        down = row.model_copy(update={"status": "unhealthy"})
        first = _platform_reading()
        first.platform = [row]
        second = _platform_reading(at=2)
        second.platform = [down]
        detector.observe(first)
        assert detector.observe(second) == []


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None, error: Exception | None) -> None:
        self.row, self.error, self.sql = row, error, None

    async def __aenter__(self) -> _Cursor:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def execute(self, sql: str) -> None:
        self.sql = sql
        if self.error:
            raise self.error

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.row


def _app_reading(row: tuple[Any, ...] | None = None, error: Exception | None = None) -> tuple[console.DashboardApp, _Cursor]:
    with patch("dashboard.dashboard.get_config", return_value=Mock()):
        app = console.DashboardApp()
    cursor = _Cursor(row, error)
    connection = MagicMock()
    connection.cursor = lambda: cursor
    app.postgres_conn = MagicMock()
    app.postgres_conn.get_connection = AsyncMock(return_value=connection)
    return app, cursor


class TestJobs:
    @pytest.mark.asyncio
    async def test_the_embeddings_job_shows_its_last_load_from_the_durable_record(self) -> None:
        loaded = datetime(2026, 9, 2, 3, 0, tzinfo=UTC)
        app, cursor = _app_reading((("discogs-2026-09"), date(2026, 9, 1), loaded))
        jobs = {job.name: job for job in await app.get_job_status()}
        assert cursor.sql == ph.LAST_EMBEDDINGS_LOAD_SQL
        assert jobs["embeddings"].model_dump(include={"monitored", "outcome", "last_run", "dump_id"}) == {
            "monitored": True,
            "outcome": "loaded",
            "last_run": loaded,
            "dump_id": "discogs-2026-09",
        }
        assert "discogs-2026-09 (2026-09-01)" in jobs["embeddings"].detail

    @pytest.mark.asyncio
    async def test_jobs_the_console_does_not_monitor_say_so(self) -> None:
        app, _ = _app_reading(None)
        jobs = {job.name: job for job in await app.get_job_status()}
        for name in ("schema-init", "rabbitmq-dlq-policy-init"):
            assert (jobs[name].monitored, jobs[name].detail) == (False, "not monitored here")

    @pytest.mark.asyncio
    async def test_a_record_refused_by_the_role_says_so_not_not_monitored(self) -> None:
        class NoGrant(RuntimeError):
            sqlstate = "42501"

        app, _ = _app_reading(error=NoGrant('permission denied for table "artist_embeddings"'))
        embeddings = next(job for job in await app.get_job_status() if job.name == "embeddings")
        assert (embeddings.monitored, embeddings.unreadable) == (True, True)
        assert embeddings.detail == "record unreadable: the console's database role cannot read the embeddings table"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("sqlstate", "detail"),
        [
            ("57P01", "record unreadable: PostgreSQL refused the connection"),
            ("53300", "record unreadable: PostgreSQL has no free connections"),
            ("57014", "record unreadable: PostgreSQL did not answer in time"),
            ("22012", "record unreadable: PostgreSQL answered with an error; see the log"),
        ],
    )
    async def test_the_job_gives_the_cause_the_card_gives_never_a_missing_grant_by_default(self, sqlstate: str, detail: str) -> None:
        class Sql(RuntimeError):
            pass

        error = Sql("driver text")
        error.sqlstate = sqlstate  # type: ignore[attr-defined]
        app, _ = _app_reading(error=error)
        embeddings = next(job for job in await app.get_job_status() if job.name == "embeddings")
        assert embeddings.detail == detail

    @pytest.mark.asyncio
    async def test_postgresql_not_answering_says_the_record_is_unreadable_not_not_monitored(self) -> None:
        app, _ = _app_reading(error=ConnectionError("Connection unavailable: reconnecting"))
        embeddings = next(job for job in await app.get_job_status() if job.name == "embeddings")
        assert (embeddings.monitored, embeddings.unreadable) == (True, True)
        assert embeddings.detail == "record unreadable: PostgreSQL refused the connection"
        assert "not monitored" not in embeddings.detail

    @pytest.mark.asyncio
    async def test_an_empty_table_is_monitored_but_has_no_run(self) -> None:
        app, _ = _app_reading(None)
        embeddings = next(job for job in await app.get_job_status() if job.name == "embeddings")
        assert (embeddings.monitored, embeddings.outcome, embeddings.last_run) == (True, None, None)

    @pytest.mark.asyncio
    async def test_the_record_is_not_read_again_within_the_cache_window(self) -> None:
        app, _ = _app_reading(None)
        await app.get_job_status()
        await app.get_job_status()
        assert app.postgres_conn.get_connection.await_count == 1  # type: ignore[union-attr]

    @pytest.mark.asyncio
    async def test_without_a_database_connection_the_embeddings_record_is_unreadable(self) -> None:
        with patch("dashboard.dashboard.get_config", return_value=Mock()):
            app = console.DashboardApp()
        embeddings = next(job for job in await app.get_job_status() if job.name == "embeddings")
        assert (embeddings.monitored, embeddings.unreadable) == (True, True)
