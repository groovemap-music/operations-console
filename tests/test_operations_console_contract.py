"""Digest and binding tests for the promoted operations-console API contract.

``contracts/catalog-api/operations-console/v1`` is a byte-for-byte promotion of
catalog-api's ``api/contracts/operations-console/v1``. ``source.json`` records the
producer commit it was taken from plus the SHA-256 of both promoted files, and
``scripts/check-contracts.py`` enforces those digests in ``just source-check``.
These tests cover the same digests from the pytest suite and additionally assert
that the operations this console actually calls are present in the promoted
routes and exposed by the generated binding, so a promotion that drops one fails
here rather than at runtime.
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from dashboard import admin_proxy, catalog_admin_contract


ROOT = Path(__file__).parent.parent
CONTRACT_ROOT = ROOT / "contracts/catalog-api/operations-console/v1"
SOURCE = json.loads((CONTRACT_ROOT / "source.json").read_text())
ROUTES = json.loads((CONTRACT_ROOT / "routes.json").read_text())


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


class TestPromotedContractDigests:
    def test_routes_digest_matches_the_recorded_pin(self) -> None:
        assert _digest(CONTRACT_ROOT / "routes.json") == SOURCE["contract_sha256"]

    def test_binding_digest_matches_the_recorded_pin(self) -> None:
        assert _digest(ROOT / SOURCE["binding"]) == SOURCE["binding_sha256"]

    def test_producer_commit_is_a_full_sha(self) -> None:
        producer_commit = SOURCE["producer_commit"]
        assert len(producer_commit) == 40
        assert all(character in "0123456789abcdef" for character in producer_commit)

    def test_contract_identity_and_version_are_pinned(self) -> None:
        assert ROUTES["contract"] == "groovemap.operations-console-api"
        assert ROUTES["version"] == 1
        assert SOURCE["version"] == 1
        assert catalog_admin_contract.CONTRACT_VERSION == 1


class TestPromotedContractOperations:
    def test_unmapped_media_operation_is_promoted(self) -> None:
        """The media-mapping coverage view reads this route for both providers."""
        assert ROUTES["operations"]["admin_unmapped_media"] == {
            "method": "GET",
            "path": "/api/admin/media/unmapped",
        }

    def test_session_operation_is_promoted(self) -> None:
        """The console's session gate validates every bearer against this route."""
        assert ROUTES["operations"]["admin_session"] == {
            "method": "GET",
            "path": "/api/admin/auth/session",
        }
        assert catalog_admin_contract.ADMIN_SESSION_PATH == "/api/admin/auth/session"

    def test_dlq_replay_error_body_is_promoted(self) -> None:
        """The 502 replay body carries the moved and remaining counts; remaining is null when unknown."""
        replay = ROUTES["operations"]["admin_dlq_replay"]
        assert replay["error_fields"] == ["detail", "remaining", "replayed"]
        assert set(replay["error_field_semantics"]) == {"remaining"}
        assert "null" in replay["error_field_semantics"]["remaining"]

    def test_identity_ledger_operations_are_promoted(self) -> None:
        """The Ledger tab reads these three routes, through explicit proxy handlers."""
        operations = ROUTES["operations"]
        assert operations["admin_identity_ledger_works"]["path"] == "/api/admin/identity/ledger/works"
        assert operations["admin_identity_ledger_works"]["query"] == ["event", "page", "page_size", "since", "until"]
        assert operations["admin_identity_ledger_work"]["path"] == "/api/admin/identity/ledger/works/{work_id}"
        assert operations["admin_identity_ledger_work"]["query"] == ["as_of", "edition_limit"]
        assert operations["admin_identity_ledger_density"]["path"] == "/api/admin/identity/ledger/density"
        assert operations["admin_identity_ledger_density"]["query"] == ["kind"]
        for name in ("admin_identity_ledger_work", "admin_identity_ledger_density"):
            assert operations[name]["dated_from"] == ["groovemap", "musicbrainz_fullexport"]

    def test_the_proxy_accepts_exactly_the_promoted_ledger_vocabulary(self) -> None:
        operations = ROUTES["operations"]
        assert list(admin_proxy.LEDGER_EVENTS) == operations["admin_identity_ledger_works"]["events"]
        assert list(admin_proxy.LEDGER_KINDS) == operations["admin_identity_ledger_density"]["kinds"]

    def test_binding_exposes_every_promoted_operation(self) -> None:
        for name, operation in ROUTES["operations"].items():
            assert getattr(catalog_admin_contract, f"{name.upper()}_METHOD") == operation["method"]
            assert getattr(catalog_admin_contract, f"{name.upper()}_PATH") == operation["path"]

    def test_trigger_sources_match_the_promoted_request_body(self) -> None:
        """The proxy validates its route sources against the set the producer requires."""
        body = ROUTES["operations"]["admin_extraction_trigger"]["request_body"]
        assert body["required"] == ["source"]
        assert list(catalog_admin_contract.ADMIN_EXTRACTION_TRIGGER_SOURCES) == body["properties"]["source"]["enum"]


# Console routes the standalone fake catalog-api (tests/fake_catalog_api.py) does not serve yet.
# This set may only shrink: a route the console starts calling must be served by the fake, or be
# added here on purpose, so the fake cannot drift silently (the 404s behind gm-operations-console-svre).
FAKE_DOES_NOT_SERVE = {
    "ADMIN_DLQ_PURGE_PATH",
    "ADMIN_EXTRACTION_ANALYSIS_COMPARE_PATH",
    "ADMIN_EXTRACTION_ANALYSIS_GENERATE_AI_PROMPT_PATH",
    "ADMIN_EXTRACTION_ANALYSIS_PARSING_ERRORS_PATH",
    "ADMIN_EXTRACTION_ANALYSIS_PROMPT_CONTEXT_PATH",
    "ADMIN_EXTRACTION_ANALYSIS_SKIPPED_PATH",
    "ADMIN_EXTRACTION_ANALYSIS_SUMMARY_PATH",
    "ADMIN_EXTRACTION_ANALYSIS_VERSIONS_PATH",
    "ADMIN_EXTRACTION_ANALYSIS_VIOLATION_PATH",
    "ADMIN_EXTRACTION_ANALYSIS_VIOLATIONS_PATH",
    "ADMIN_EXTRACTION_PATH",
    "ADMIN_EXTRACTION_TRIGGER_PATH",
    "ADMIN_UNMAPPED_MEDIA_PATH",
}


class TestConsoleRoutesAgainstContractAndFake:
    @staticmethod
    def _called() -> dict[str, str]:
        """Every promoted path the console's proxy sends upstream, by binding name."""
        import re

        source = "".join(p.read_text() for p in (ROOT / "dashboard").glob("*.py") if p.name != "catalog_admin_contract.py")
        names = set(re.findall(r"catalog_admin_contract\.(ADMIN_[A-Z_]+_PATH)\b", source))
        return {name: getattr(catalog_admin_contract, name) for name in names}

    def test_every_called_route_is_promoted(self) -> None:
        promoted = {op["path"] for op in ROUTES["operations"].values()}
        assert self._called()
        assert {name for name, path in self._called().items() if path not in promoted} == set()

    def test_the_fake_serves_every_called_route_but_the_listed_gaps(self) -> None:
        from tests.fake_catalog_api import FakeCatalogApi

        served = {route.path for route in FakeCatalogApi().app.routes if hasattr(route, "path")}  # type: ignore[attr-defined]
        unserved = {name for name, path in self._called().items() if path not in served}
        assert unserved == FAKE_DOES_NOT_SERVE & set(self._called()), unserved ^ FAKE_DOES_NOT_SERVE

    @pytest.mark.parametrize("name", ["ADMIN_USER_STATS_PATH", "ADMIN_SYNC_ACTIVITY_PATH", "ADMIN_STORAGE_PATH"])
    def test_user_activity_and_storage_reads_are_served_by_the_fake(self, name: str) -> None:
        from tests.fake_catalog_api import FakeCatalogApi

        served = {route.path for route in FakeCatalogApi().app.routes if hasattr(route, "path")}  # type: ignore[attr-defined]
        assert getattr(catalog_admin_contract, name) in served
