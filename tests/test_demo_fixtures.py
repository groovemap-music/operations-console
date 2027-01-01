"""``just dev``'s fixtures answer the actions and views the README leads with.

The fake catalog-api copies catalog-api's trigger, purge and extraction-analysis routes (status codes and
response models read from catalog-api's own router and models), and the fixture console answers
Queue Trends and System Health from a small history store. Each test reads a response the way the
console does, so a field renamed on either side fails here rather than in a browser.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi.testclient import TestClient

from dashboard.catalog_contract import CONSUMER_SOURCES, dead_letter_queue_name, entity_types, queue_name
from tests.dashboard_test_app import DEMO_DLQ, MockDashboardApp, create_demo_app, create_test_app, fixture_victoria_metrics
from tests.fake_catalog_api import ANALYSIS_VERSION, DEMO_DLQ_DEPTHS, VALID_DLQ_NAMES, FakeCatalogApi


if TYPE_CHECKING:
    from collections.abc import Iterator

QUEUE = "groovemap-discogs-graphinator-artists.dlq"
OTHER_QUEUE = "groovemap-discogs-tableinator-labels.dlq"

Catalog = tuple[FakeCatalogApi, TestClient]


@pytest.fixture
def catalog() -> Iterator[Catalog]:
    fake = FakeCatalogApi(dlq_depths={QUEUE: 12, OTHER_QUEUE: 5})
    with TestClient(fake.app, headers={"Authorization": f"Bearer {fake.mint()}"}) as client:
        yield fake, client


class TestFakeTrigger:
    @pytest.mark.parametrize("source", ["discogs", "musicbrainz"])
    def test_answers_202_with_the_trigger_response_model(self, catalog: Catalog, source: str) -> None:
        _, client = catalog
        response = client.post("/api/admin/extractions/trigger", json={"source": source})
        assert response.status_code == 202
        body = response.json()
        assert set(body) == {"id", "status", "source"}
        assert (body["status"], body["source"]) == ("running", source)

    def test_the_run_then_appears_in_the_history_the_console_lists(self, catalog: Catalog) -> None:
        _, client = catalog
        run = client.post("/api/admin/extractions/trigger", json={"source": "discogs"}).json()
        listed = client.get("/api/admin/extractions").json()
        assert listed["total"] == 1
        first = listed["extractions"][0]
        assert (first["id"], first["status"], first["source"]) == (run["id"], "running", "discogs")

    def test_a_busy_extractor_answers_409(self, catalog: Catalog) -> None:
        fake, client = catalog
        fake.trigger_mode = "busy"
        response = client.post("/api/admin/extractions/trigger", json={"source": "discogs"})
        assert (response.status_code, response.json()) == (409, {"detail": "Extraction already in progress"})

    def test_a_source_outside_the_contract_is_refused(self, catalog: Catalog) -> None:
        _, client = catalog
        assert client.post("/api/admin/extractions/trigger", json={"source": "lastfm"}).status_code == 422

    def test_needs_a_session(self) -> None:
        assert TestClient(FakeCatalogApi().app).post("/api/admin/extractions/trigger", json={"source": "discogs"}).status_code == 401


class TestFakePurge:
    def test_answers_the_count_under_messages_purged(self, catalog: Catalog) -> None:
        fake, client = catalog
        response = client.post(f"/api/admin/dlq/purge/{QUEUE}")
        assert (response.status_code, response.json()) == (200, {"queue": QUEUE, "messages_purged": 12})
        assert fake.dlq_depths[QUEUE] == 0

    def test_each_queue_keeps_its_own_count(self, catalog: Catalog) -> None:
        fake, client = catalog
        empty = "groovemap-musicbrainz-brainztableinator-labels.dlq"
        assert client.post(f"/api/admin/dlq/purge/{empty}").json() == {"queue": empty, "messages_purged": 0}
        assert fake.dlq_depths[QUEUE] == 12
        client.post(f"/api/admin/dlq/purge/{QUEUE}")
        assert fake.dlq_depths[OTHER_QUEUE] == 5

    @pytest.mark.parametrize("name", ["groovemap-discogs-graphinator-artists", "not-a-queue.dlq", "groovemap-discogs-graphinator-nothing.dlq"])
    def test_only_catalog_apis_dlq_names_are_known(self, catalog: Catalog, name: str) -> None:
        _, client = catalog
        assert client.post(f"/api/admin/dlq/purge/{name}").status_code == 404
        assert client.post(f"/api/admin/dlq/replay/{name}").status_code == 404

    def test_the_known_names_are_every_consumer_and_entity(self) -> None:
        expected = {dead_letter_queue_name(c, e) for c, info in CONSUMER_SOURCES.items() for e in entity_types(info["source"])}
        assert set(VALID_DLQ_NAMES) == expected
        assert len(expected) == 16

    def test_a_broker_failure_is_502(self, catalog: Catalog) -> None:
        fake, client = catalog
        fake.purge_mode = "broker-down"
        response = client.post(f"/api/admin/dlq/purge/{QUEUE}")
        assert (response.status_code, response.json()["detail"]) == (502, "RabbitMQ unreachable or purge failed")
        assert fake.dlq_depths[QUEUE] == 12

    def test_a_replay_moves_the_count_too(self, catalog: Catalog) -> None:
        fake, client = catalog
        response = client.post(f"/api/admin/dlq/replay/{QUEUE}")
        assert response.json() == {"queue": QUEUE, "replayed": 12, "remaining": 0}
        assert client.get("/__fake__/dlq-depths").json()[QUEUE] == 0
        assert fake.dlq_depths[OTHER_QUEUE] == 5


class TestFakeExtractionAnalysis:
    def test_lists_one_version_in_the_scan_shape(self, catalog: Catalog) -> None:
        _, client = catalog
        versions = client.get("/api/admin/extraction-analysis/versions").json()["versions"]
        assert versions == [{"version": ANALYSIS_VERSION, "source": "discogs", "entity_types": ["artists", "releases"]}]

    def test_summary_carries_what_the_report_draws(self, catalog: Catalog) -> None:
        _, client = catalog
        summary = client.get(f"/api/admin/extraction-analysis/{ANALYSIS_VERSION}/summary").json()
        assert {"source", "pipeline_status", "skipped", "by_entity", "by_rule"} <= set(summary)
        assert client.get("/api/admin/extraction-analysis/nope/summary").status_code == 404


class TestDemoConsole:
    @pytest.fixture
    def depths(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
        """The fake's DLQ depths, read in place of an HTTP call to it (the browser test covers the real read)."""
        held = {name: DEMO_DLQ_DEPTHS.get(name, 0) for name in VALID_DLQ_NAMES}

        async def read(self: MockDashboardApp) -> dict[str, int]:
            return dict(held)

        monkeypatch.setattr(MockDashboardApp, "_read_demo_dlq_depths", read)
        return held

    @pytest.fixture
    def console(self, fake_catalog: FakeCatalogApi, depths: dict[str, int]) -> Iterator[TestClient]:
        del depths
        with TestClient(create_demo_app(), headers={"Authorization": f"Bearer {fake_catalog.mint()}"}) as client:
            yield client

    def test_every_queue_the_matrix_lists_has_a_reading_and_every_dlq_a_depth(self, console: TestClient) -> None:
        pipelines = console.get("/api/metrics").json()["pipelines"]
        reported = {q["name"]: q for pipeline in pipelines.values() for q in pipeline["queues"]}
        for consumer, info in CONSUMER_SOURCES.items():
            for entity in entity_types(info["source"]):
                assert queue_name(consumer, entity) in reported, (consumer, entity)
                assert isinstance(reported[dead_letter_queue_name(consumer, entity)]["messages"], int), (consumer, entity)
        assert len(reported) == 32

    @pytest.mark.parametrize("pipeline", ["discogs", "musicbrainz"])
    def test_each_extractor_reports_its_record_total(self, console: TestClient, pipeline: str) -> None:
        services = {s["name"]: s for s in console.get("/api/metrics").json()["pipelines"][pipeline]["services"]}
        progress = services[f"extractor-{pipeline}"]["extraction_progress"]
        assert progress["total"] == sum(v for k, v in progress.items() if k != "total") > 0

    @pytest.mark.parametrize("path", ["/api/history/queues", "/api/history/health"])
    def test_history_answers_instead_of_503(self, console: TestClient, path: str) -> None:
        assert console.get(path).status_code == 200

    def test_queue_trends_draw_every_queue_with_points_and_the_dlq_summary(self, console: TestClient) -> None:
        body = console.get("/api/history/queues?range=1h").json()
        assert body["queues"]
        assert all(queue["data_points"] for queue in body["queues"])
        assert DEMO_DLQ in [d["queue_name"] for d in body["dlq_summary"]]

    def test_system_health_has_services_and_endpoints(self, console: TestClient) -> None:
        body = console.get("/api/history/health?range=1h").json()
        assert {s["service_name"] for s in body["services"]} == {"catalog-api", "neo4j", "postgresql"}
        assert body["response_time_series"]
        assert body["endpoints"][0]["request_count"] == 240

    def test_the_suite_app_keeps_its_plain_readings(self, fake_catalog: FakeCatalogApi) -> None:
        with TestClient(create_test_app(), headers={"Authorization": f"Bearer {fake_catalog.mint()}"}) as client:
            names = [q["name"] for q in client.get("/api/metrics").json()["pipelines"]["discogs"]["queues"]]
        assert DEMO_DLQ not in names


class TestFixtureHistoryIsStrict:
    def test_a_query_no_branch_answers_is_a_400_naming_it(self) -> None:
        request = httpx.Request("GET", "http://vm/api/v1/query_range", params={"query": "some_new_metric", "start": "0", "end": "60", "step": "30s"})
        response = fixture_victoria_metrics(request)
        assert response.status_code == 400
        assert response.json()["query"] == "some_new_metric"

    def test_an_unknown_route_is_a_400(self) -> None:
        assert fixture_victoria_metrics(httpx.Request("GET", "http://vm/api/v1/labels")).status_code == 400

    def test_a_reshaped_queue_query_fails_the_history_route(self, fake_catalog: FakeCatalogApi, monkeypatch: pytest.MonkeyPatch) -> None:
        from dashboard import history

        monkeypatch.setattr(history, "queue_queries", lambda window: {"messages_ready": f"sum by (queue) (renamed_metric[{window}])"})
        with TestClient(create_demo_app(), headers={"Authorization": f"Bearer {fake_catalog.mint()}"}) as client:
            assert client.get("/api/history/queues?range=1h").status_code == 503
