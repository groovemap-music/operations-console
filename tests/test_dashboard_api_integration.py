"""Integration tests for the console's production routes over fixed metrics, signed in as an admin."""

import typing

import pytest
from fastapi.testclient import TestClient

from tests.dashboard_test_app import create_test_app


if typing.TYPE_CHECKING:
    from tests.fake_catalog_api import FakeCatalogApi


class TestDashboardAPIIntegration:
    """Test dashboard API endpoints with mocked dependencies."""

    @pytest.fixture
    def client(self, fake_catalog: FakeCatalogApi) -> typing.Generator[TestClient]:
        """Create a signed-in test client over the mocked app."""
        app = create_test_app()
        with TestClient(app, headers={"Authorization": f"Bearer {fake_catalog.mint()}"}) as test_client:
            # TestClient handles async internally, no need for explicit asyncio.run
            yield test_client

    def test_metrics_endpoint(self, client: TestClient) -> None:
        """Test metrics endpoint returns expected structure."""
        response = client.get("/api/metrics")
        assert response.status_code == 200
        data = response.json()
        assert "pipelines" in data
        assert "databases" in data
        assert "timestamp" in data
        assert "discogs" in data["pipelines"]
        discogs = data["pipelines"]["discogs"]
        assert "services" in discogs
        assert "queues" in discogs

    def test_services_endpoint(self, client: TestClient) -> None:
        """Test services endpoint returns every pipeline's services and down flag."""
        response = client.get("/api/services")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)
        assert set(data) == {"discogs", "musicbrainz"}
        assert data["discogs"]["down"] is False
        assert len(data["discogs"]["services"]) == 3
        service_names = {s["name"] for s in data["discogs"]["services"]}
        assert service_names == {"extractor-discogs", "graphinator", "tableinator"}

    def test_queues_endpoint(self, client: TestClient) -> None:
        """Test queues endpoint returns every pipeline's queues and down flag."""
        response = client.get("/api/queues")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)
        assert set(data) == {"discogs", "musicbrainz"}
        assert data["discogs"]["down"] is False
        assert data["discogs"]["queues_available"] is True
        assert len(data["discogs"]["queues"]) >= 2
        for queue in data["discogs"]["queues"]:
            assert "name" in queue
            assert "messages" in queue
            assert "consumers" in queue

    def test_databases_endpoint(self, client: TestClient) -> None:
        """Test databases endpoint returns database list."""
        response = client.get("/api/databases")
        assert response.status_code == 200
        databases = response.json()
        assert isinstance(databases, list)
        # Should have 2 databases
        assert len(databases) == 2
        db_names = {db["name"] for db in databases}
        assert db_names == {"PostgreSQL", "Neo4j"}

    def test_index_page(self, client: TestClient) -> None:
        """Test that index page is served."""
        response = client.get("/")
        assert response.status_code == 200
        # Should serve HTML file
        assert "text/html" in response.headers["content-type"]

    def test_static_files(self, client: TestClient) -> None:
        """Test that static files are served."""
        # Test JS (CSS is tailwind.css, a build artifact not present in source)
        response = client.get("/dashboard.js")
        assert response.status_code == 200
        assert "javascript" in response.headers["content-type"]

    def test_platform_services_and_jobs_are_reported(self, client: TestClient) -> None:
        """The reading carries the platform services (grouped) and the one-shot jobs."""
        data = client.get("/api/metrics").json()
        # The two connected datastores sit first in the Data group, after the applications.
        assert [(s["name"], s["group"], s["status"], s["source"]) for s in data["platform"]] == [
            ("catalog-api", "applications", "healthy", "probe"),
            ("postgres", "data", "healthy", "datastore"),
            ("neo4j", "data", "healthy", "datastore"),
            ("valkey", "data", "healthy", "probe"),
            ("grafana", "observability", "healthy", "probe"),
        ]
        assert [(j["name"], j["monitored"]) for j in data["jobs"]] == [("schema-init", False)]


class TestDashboardPipelineDown:
    """A pipeline none of whose services answers is down, not missing."""

    @pytest.fixture
    def client_without_musicbrainz(self, fake_catalog: FakeCatalogApi) -> typing.Generator[TestClient]:
        """Create a signed-in test client where no MusicBrainz service answers."""
        from tests.dashboard_test_app import create_test_app_without_musicbrainz

        with TestClient(create_test_app_without_musicbrainz(), headers={"Authorization": f"Bearer {fake_catalog.mint()}"}) as test_client:
            yield test_client

    def test_unreachable_pipeline_stays_visible_and_is_marked_down(self, client_without_musicbrainz: TestClient) -> None:
        """The unreachable MusicBrainz pipeline is reported as down, and Discogs is not."""
        data = client_without_musicbrainz.get("/api/metrics").json()
        musicbrainz = data["pipelines"]["musicbrainz"]
        assert musicbrainz["down"] is True
        assert {s["status"] for s in musicbrainz["services"]} == {"unknown"}
        assert data["pipelines"]["discogs"]["down"] is False

    def test_services_and_queues_list_the_down_pipeline_as_metrics_does(self, client_without_musicbrainz: TestClient) -> None:
        """One pipeline up, one down: both routes list both, each with the down flag /api/metrics reports."""
        _assert_routes_match_metrics(client_without_musicbrainz, {"discogs": False, "musicbrainz": True})

    def test_all_pipelines_up_keeps_every_route_s_fields(self, fake_catalog: FakeCatalogApi) -> None:
        """All pipelines up: nothing is down, and each pipeline keeps its services and queues."""
        with TestClient(create_test_app(), headers={"Authorization": f"Bearer {fake_catalog.mint()}"}) as client:
            _assert_routes_match_metrics(client, {"discogs": False, "musicbrainz": False})
            queues = client.get("/api/queues").json()
            assert [q["name"] for q in queues["discogs"]["queues"]] == [
                "groovemap-discogs-graphinator-artists",
                "groovemap-discogs-tableinator-artists",
            ]


class TestBothPipelinesDown:
    """Regression (gm-operations-console-nkzj): with both pipelines down, /api/services answered 200 {}."""

    def test_both_pipelines_are_listed_down_in_every_route(self, fake_catalog: FakeCatalogApi) -> None:
        from tests.dashboard_test_app import create_test_app_with_both_pipelines_down

        with TestClient(create_test_app_with_both_pipelines_down(), headers={"Authorization": f"Bearer {fake_catalog.mint()}"}) as client:
            _assert_routes_match_metrics(client, {"discogs": True, "musicbrainz": True})
            services = client.get("/api/services").json()
            for pipeline in services.values():
                assert {s["status"] for s in pipeline["services"]} == {"unknown"}
                assert {s["last_seen"] for s in pipeline["services"]} == {None}
                assert all(s["error"] for s in pipeline["services"]), "each service carries the reason it is not answering"


def _assert_routes_match_metrics(client: TestClient, down: dict[str, bool]) -> None:
    """Every configured pipeline is in all three routes, with the same down flag and the same readings."""
    metrics = client.get("/api/metrics").json()["pipelines"]
    services = client.get("/api/services").json()
    queues = client.get("/api/queues").json()
    assert {name: pipeline["down"] for name, pipeline in metrics.items()} == down
    assert {name: pipeline["down"] for name, pipeline in services.items()} == down
    assert {name: pipeline["down"] for name, pipeline in queues.items()} == down
    for name, pipeline in metrics.items():
        assert services[name]["services"] == pipeline["services"]
        assert queues[name]["queues_available"] == pipeline["queues_available"]
        assert queues[name]["queues"] == (pipeline["queues"] if pipeline["queues_available"] else None)


class TestDashboardPipelineDetection:
    """Test pipeline auto-detection with MusicBrainz enabled."""

    @pytest.fixture
    def client_with_musicbrainz(self, fake_catalog: FakeCatalogApi) -> typing.Generator[TestClient]:
        """Create a signed-in test client with the MusicBrainz pipeline included."""
        from tests.dashboard_test_app import create_test_app_with_musicbrainz

        app = create_test_app_with_musicbrainz()
        with TestClient(app, headers={"Authorization": f"Bearer {fake_catalog.mint()}"}) as test_client:
            yield test_client

    def test_both_pipelines_present(self, client_with_musicbrainz: TestClient) -> None:
        """Test that both Discogs and MusicBrainz pipelines are present."""
        response = client_with_musicbrainz.get("/api/metrics")
        assert response.status_code == 200
        data = response.json()
        assert "discogs" in data["pipelines"]
        assert "musicbrainz" in data["pipelines"]
        mb = data["pipelines"]["musicbrainz"]
        service_names = {s["name"] for s in mb["services"]}
        assert service_names == {"extractor-musicbrainz", "brainzgraphinator", "brainztableinator"}

    def test_musicbrainz_services_endpoint(self, client_with_musicbrainz: TestClient) -> None:
        """Test services endpoint includes MusicBrainz pipeline."""
        response = client_with_musicbrainz.get("/api/services")
        assert response.status_code == 200
        data = response.json()
        assert "discogs" in data
        assert "musicbrainz" in data
        assert data["musicbrainz"]["down"] is False
        mb_names = {s["name"] for s in data["musicbrainz"]["services"]}
        assert mb_names == {"extractor-musicbrainz", "brainzgraphinator", "brainztableinator"}

    def test_musicbrainz_queues_endpoint(self, client_with_musicbrainz: TestClient) -> None:
        """Test queues endpoint includes MusicBrainz pipeline."""
        response = client_with_musicbrainz.get("/api/queues")
        assert response.status_code == 200
        data = response.json()
        assert "discogs" in data
        assert "musicbrainz" in data
        assert len(data["musicbrainz"]["queues"]) >= 1
        assert data["musicbrainz"]["queues"][0]["name"] == "groovemap-musicbrainz-brainzgraphinator-artists"
