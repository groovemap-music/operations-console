"""In-memory stand-in for catalog-api's admin auth surface, for console tests.

It answers the promoted operations the console's session gate and login flow call
(``admin_login``, ``admin_session``, ``admin_logout``, ``admin_extractions``) with
catalog-api's documented statuses: 401 for missing, unknown, expired, or revoked tokens and
403 for an authenticated non-admin. It answers the extraction trigger (202 ``{id, status, source}``, 409 while busy), the DLQ purge
(``{queue, messages_purged}``) and one extraction-analysis version, each in the shape of catalog-api's own
router and models; ``/__fake__/actions`` resets and steers them and reports what the upstream received.
It also serves the audit log and the three Identity Ledger
operations (``admin_identity_ledger_works``, ``admin_identity_ledger_work``,
``admin_identity_ledger_density``) from fixtures a test can replace. Each ledger payload carries
``refreshed_at``; ``/__fake__/ledger-building`` makes the list and the strip answer catalog-api's
``503`` "identity ledger not yet refreshed" with ``Retry-After``, as before the first refresh, and
``refreshed_at`` null on one work. Unit tests mount it in-process through
``httpx.ASGITransport``; the browser suite runs it as its own server (``create_app``) and drives
it through the ``/__fake__`` control routes, so the console reaches it over a real socket.
"""

from __future__ import annotations

import copy
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from dashboard import catalog_admin_contract
from dashboard.catalog_contract import CONSUMER_SOURCES, dead_letter_queue_name, entity_types


ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "correct-horse-battery"  # Test-only credential for the in-memory fake.
# Logging in as this account issues a session that expires a few seconds later, so the browser
# suite can watch a session expire mid-use without waiting out a real lifetime.
SHORT_LIVED_EMAIL = "short-lived@example.com"
SHORT_LIVED_SECONDS = 6
# An admin with TOTP 2FA on: catalog-api v0.20.0 answers 401 ``requires_2fa`` until the login carries a
# six-digit ``totp_code``. A code is good once; ``LOCKED_TOTP_EMAIL`` is answered 429, as after too many failures.
TOTP_EMAIL = "totp-admin@example.com"
TOTP_CODE = "123456"  # Test-only.
LOCKED_TOTP_EMAIL = "locked-totp@example.com"
THROTTLED_EMAIL = "throttled@example.com"
THROTTLE_RETRY_AFTER = 45


USER_STATS: dict[str, Any] = {
    "total_users": 1280,
    "active_7d": 214,
    "active_30d": 611,
    "oauth_rate": 72.5,
    "daily_registrations": [
        {"date": "2026-12-22", "new_users": 9, "oauth_users": 7},
        {"date": "2026-12-23", "new_users": 12, "oauth_users": 8},
    ],
}
SYNC_ACTIVITY: dict[str, Any] = {
    "7d": {"syncs_per_day": 41.2, "avg_items_synced": 530, "failure_rate": 1.4},
    "30d": {"syncs_per_day": 38.9, "avg_items_synced": 498, "failure_rate": 2.1},
}
STORAGE: dict[str, Any] = {
    "neo4j": {
        "status": "ok",
        "nodes": [{"label": "Artist", "count": 1200}, {"label": "Release", "count": 5400}],
        "relationships": [{"type": "BY", "count": 5400}, {"type": "IS", "count": 900}],
    },
    "postgresql": {
        "status": "ok",
        "total_size": "412 MB",
        "tables": [{"name": "artists", "row_count": 1200, "size": "40 MB", "index_size": "9 MB"}],
    },
    "valkey": {"status": "ok", "memory_used": "12 MB", "memory_peak": "20 MB", "total_keys": 300, "keys_by_prefix": {"session:": 120}},
}

# The dead-letter queues catalog-api knows (its ``_VALID_DLQ_NAMES``): one per registered consumer and entity.
# Any other name, whatever its suffix, is answered 404 by purge and replay.
VALID_DLQ_NAMES: tuple[str, ...] = tuple(
    dead_letter_queue_name(consumer, entity) for consumer, info in CONSUMER_SOURCES.items() for entity in entity_types(info["source"])
)

# What ``just dev`` starts with: the Discogs artists DLQ holds 12 messages and one MusicBrainz DLQ holds 3.
DEMO_DLQ_DEPTHS = {
    dead_letter_queue_name("graphinator", "artists"): 12,
    dead_letter_queue_name("brainzgraphinator", "releases"): 3,
}

# One extraction-analysis version, in the shapes catalog-api's extraction_analysis router answers
# (``_scan_versions``, ``_build_violation_summary``, ``_build_skipped_summary``, ``_pipeline_status``).
ANALYSIS_VERSION = "20261201"
ANALYSIS_VERSIONS: dict[str, Any] = {
    "versions": [{"version": ANALYSIS_VERSION, "source": "discogs", "entity_types": ["artists", "releases"]}],
}
ANALYSIS_SUMMARY: dict[str, Any] = {
    "version": ANALYSIS_VERSION,
    "source": "discogs",
    "pipeline_status": {"download_phase": "completed", "processing_phase": "completed"},
    "skipped": {"releases": {"count": 2, "reasons": ["Missing title"]}},
    "total": 5,
    "by_severity": {"error": 2, "warning": 3},
    "by_entity": {"artists": {"total": 2, "errors": 1, "warnings": 1}, "releases": {"total": 3, "errors": 1, "warnings": 2}},
    "by_rule": [
        {"rule": "missing-name", "entity_type": "artists", "severity": "error", "count": 1},
        {"rule": "odd-year", "entity_type": "releases", "severity": "warning", "count": 2},
    ],
}
ANALYSIS_PARSING_ERRORS: dict[str, Any] = {"total": 0, "by_entity": {}}

LEDGER_WORK = "00000000-0000-4000-8000-000000000101"
LEDGER_OTHER_WORK = "00000000-0000-4000-8000-000000000102"
LEDGER_EDITION = "00000000-0000-4000-8000-000000000001"
LEDGER_SPLIT_EDITION = "00000000-0000-4000-8000-000000000002"
LEDGER_FORMER_ITEM = "00000000-0000-4000-8000-000000000009"
LEDGER_MBID = "00000000-9000-4000-8000-000000000001"
_RULE = "fake rule"
LEDGER_REFRESHED_AT = "2026-10-25T21:05:00.123456Z"
LEDGER_NOT_REFRESHED_DETAIL = "identity ledger not yet refreshed"


def _event(at: str, event_type: str, dated_from: str = "groovemap", **fields: Any) -> dict[str, Any]:
    return {"at": at, "type": event_type, **fields, "dated_from": dated_from, "rule": _RULE}


def default_ledger() -> dict[str, Any]:
    """A small Identity Ledger in catalog-api's payload shapes, with both provenances.

    ``refreshed_at`` is when the precomputed views were last refreshed. ``density`` is keyed by catalog kind, ``works`` is the whole works list (paged on read), and
    ``work`` maps a work id to its payload read now. A work read ``as_of`` drops the events and
    former items recorded after it.
    """
    link_added = _event(
        "2025-11-14T00:00:00Z",
        "link_added",
        "musicbrainz_fullexport",
        provider="musicbrainz",
        external_id=LEDGER_MBID,
        discogs_id_before=None,
        discogs_id_after="900001",
        source_ref="20261024-001001",
        decision_ref="backfill-1",
    )
    return {
        "refreshed_at": LEDGER_REFRESHED_AT,
        "density": {
            "release": [
                {"month": "2025-11", "type": "link_added", "dated_from": "musicbrainz_fullexport", "events": 40},
                {"month": "2025-12", "type": "link_added", "dated_from": "musicbrainz_fullexport", "events": 25},
                {"month": "2026-02", "type": "link_changed", "dated_from": "musicbrainz_fullexport", "events": 3},
                {"month": "2026-08", "type": "linked_at_ingest", "dated_from": "groovemap", "events": 60},
                {"month": "2026-08", "type": "minted", "dated_from": "groovemap", "events": 120},
                {"month": "2026-09", "type": "link_changed", "dated_from": "groovemap", "events": 2},
                {"month": "2026-09", "type": "reattached", "dated_from": "groovemap", "events": 4},
            ],
        },
        "works": [
            {
                "gm_id": LEDGER_WORK,
                "providers": [{"provider": "discogs", "external_id": "900101"}],
                "editions": 2,
                "evented_editions": 2,
                "repaired_editions": 1,
                "work_disagreements": 1,
                "first_event": "2025-11-14T00:00:00Z",
                "last_event": "2026-09-03T12:00:00Z",
            },
            {
                "gm_id": LEDGER_OTHER_WORK,
                "providers": [{"provider": "musicbrainz", "external_id": "00000000-9000-4000-8000-000000000102"}],
                "editions": 1,
                "evented_editions": 1,
                "repaired_editions": 0,
                "work_disagreements": 0,
                "first_event": "2026-08-01T02:00:00Z",
                "last_event": "2026-08-01T02:00:00Z",
            },
        ],
        "work": {
            LEDGER_WORK: {
                "work": {
                    "gm_id": LEDGER_WORK,
                    "state": "linked",
                    "providers": [{"provider": "discogs", "external_id": "900101", "valid_from": "2026-08-01T02:00:00Z", "valid_to": None}],
                    "events": [_event("2026-08-01T02:00:00Z", "minted", item=LEDGER_WORK, providers=["discogs"])],
                },
                "as_of": None,
                "editions": [
                    {
                        "gm_id": LEDGER_EDITION,
                        "state": "linked",
                        "primary_work": LEDGER_WORK,
                        "works": [LEDGER_WORK],
                        "work_disagreement": False,
                        "provider_rows": [
                            {"provider": "discogs", "external_id": "900001"},
                            {"provider": "musicbrainz", "external_id": LEDGER_MBID, "names_discogs_release": "900001"},
                        ],
                        "former_items": [
                            {
                                "gm_id": LEDGER_FORMER_ITEM,
                                "superseded_at": "2026-09-03T12:00:00Z",
                                "cause": "catalog_reattachment",
                                "decision_ref": "audit-7",
                            }
                        ],
                        "evidence": [
                            {
                                "provider": "discogs",
                                "external_id": "900001",
                                "source": "synthetic fixture import with deliberately long descriptive text for phone-width scrolling",
                                "held_by": "synthetic-alias-holder",
                                "valid_from": "2026-08-01T02:00:00Z",
                                "valid_to": None,
                                "opened_by": "fixture-loader",
                                "closed_by": None,
                            },
                            {
                                "provider": "musicbrainz",
                                "external_id": LEDGER_MBID,
                                "source": "synthetic fixture review",
                                "held_by": None,
                                "valid_from": "2026-08-02T02:00:00Z",
                                "valid_to": "2026-09-03T12:00:00Z",
                                "opened_by": "fixture-reviewer",
                                "closed_by": "fixture-closer",
                            },
                        ],
                        "events": [
                            link_added,
                            _event("2026-08-01T02:00:00Z", "minted", item=LEDGER_EDITION, providers=["discogs"]),
                            _event(
                                "2026-09-03T12:00:00Z",
                                "reattached",
                                superseded=LEDGER_FORMER_ITEM,
                                survivor=LEDGER_EDITION,
                                decision_ref="audit-7",
                                compressed=False,
                                moves={"collection_items": 2},
                            ),
                        ],
                    },
                    {
                        "gm_id": LEDGER_SPLIT_EDITION,
                        "state": "split",
                        "primary_work": LEDGER_WORK,
                        "works": [LEDGER_WORK, LEDGER_OTHER_WORK],
                        "work_disagreement": True,
                        "provider_rows": [{"provider": "discogs", "external_id": "900002"}],
                        "former_items": [],
                        "evidence": [],
                        "events": [_event("2026-08-01T02:00:00Z", "minted", item=LEDGER_SPLIT_EDITION, providers=["discogs"])],
                    },
                ],
                "edition_count": 2,
                "truncated": False,
            },
        },
    }


def _ledger_work_as_of(payload: dict[str, Any], as_of: str | None) -> dict[str, Any]:
    """One work's payload with what was recorded after ``as_of`` dropped, as catalog-api reads it."""
    work = copy.deepcopy(payload)
    work["as_of"] = as_of
    if as_of is None:
        return work
    cutoff = datetime.fromisoformat(as_of)

    def recorded(at: str | None) -> bool:
        return at is not None and datetime.fromisoformat(at) <= cutoff

    work["work"]["events"] = [event for event in work["work"]["events"] if recorded(event["at"])]
    for edition in work["editions"]:
        edition["events"] = [event for event in edition["events"] if recorded(event["at"])]
        edition["former_items"] = [item for item in edition["former_items"] if recorded(item["superseded_at"])]
    return work


@dataclass
class FakeToken:
    """One issued bearer and the catalog-api state behind it."""

    admin_id: str
    email: str
    expires_at: datetime
    is_admin: bool = True
    revoked: bool = False


class FakeCatalogApi:
    """catalog-api's admin auth contract, held in memory."""

    def __init__(self, dlq_depths: dict[str, int] | None = None) -> None:
        """Start with no sessions and catalog-api reachable; ``dlq_depths`` is how many messages each named DLQ holds (default none)."""
        self.tokens: dict[str, FakeToken] = {}
        self.outage = False
        self.session_calls = 0
        self.audit_entries: list[dict[str, Any]] = []
        self.ledger = default_ledger()
        self.ledger_building = False
        # When set, the user-statistics, sync-activity and storage reads answer this status instead of data.
        self.stats_failure: int | None = None
        self.ledger_retry_after = 60
        # DLQ scenario: messages parked per queue, and how the replay ends ("ok", "work-queue-missing", "partial").
        self.dlq_depths: dict[str, int] = {name: (dlq_depths or {}).get(name, 0) for name in VALID_DLQ_NAMES}
        self.last_dlq: str | None = None  # the queue a purge or replay last acted on
        self.dlq_mode = "ok"
        self.dlq_replay_calls: list[dict[str, Any]] = []
        # Extraction runs started through the trigger route, newest first, as the history lists them.
        self.extractions: list[dict[str, Any]] = []
        self.trigger_calls: list[dict[str, Any]] = []
        self.trigger_mode = "ok"
        self.purge_calls: list[dict[str, Any]] = []
        self.purge_mode = "ok"
        self.used_totp_codes: set[str] = set()
        self.login_bodies: list[dict[str, Any]] = []
        self.app = self._build_app()

    def mint(self, email: str = ADMIN_EMAIL, *, lifetime_seconds: float = 3600, is_admin: bool = True) -> str:
        """Issue a bearer directly, as a successful login would."""
        token = secrets.token_urlsafe(24)
        self.tokens[token] = FakeToken(
            admin_id=f"admin-{len(self.tokens) + 1}",
            email=email,
            expires_at=datetime.now(UTC) + timedelta(seconds=lifetime_seconds),
            is_admin=is_admin,
        )
        return token

    def revoke(self, token: str) -> None:
        """Revoke a bearer, as a logout or password change elsewhere would."""
        self.tokens[token].revoked = True

    def _parked(self) -> int:
        """Messages in the DLQ last acted on, or the fullest one before any action (one-queue scenarios read this)."""
        if self.last_dlq is not None:
            return self.dlq_depths[self.last_dlq]
        return max(self.dlq_depths.values(), default=0)

    def _live(self, request: Request) -> FakeToken | JSONResponse:
        if self.outage:
            return JSONResponse({"detail": "Admin endpoints not configured"}, status_code=503)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        record = self.tokens.get(token) if scheme.lower() == "bearer" else None
        if record is None or record.revoked or record.expires_at <= datetime.now(UTC):
            return JSONResponse({"detail": "Invalid or expired token"}, status_code=401)
        if not record.is_admin:
            return JSONResponse({"detail": "Admin access required"}, status_code=403)
        return record

    def _ledger_not_refreshed(self) -> JSONResponse:
        """catalog-api's answer from the list and the strip before the ledger's first refresh."""
        return JSONResponse(
            {"detail": LEDGER_NOT_REFRESHED_DETAIL},
            status_code=503,
            headers={"Retry-After": str(self.ledger_retry_after)},
        )

    def _build_app(self) -> FastAPI:
        app = FastAPI()

        @app.post(catalog_admin_contract.ADMIN_LOGIN_PATH)
        async def login(request: Request) -> JSONResponse:
            if self.outage:
                return JSONResponse({"detail": "Service not ready"}, status_code=503)
            body: dict[str, Any] = await request.json()
            email = str(body.get("email", "")).strip().lower()
            self.login_bodies.append(body)
            if email == THROTTLED_EMAIL:
                return JSONResponse(
                    {"detail": "Too many failed sign-in attempts; try again later"},
                    status_code=429,
                    headers={"Retry-After": str(THROTTLE_RETRY_AFTER)},
                )
            if body.get("password") != ADMIN_PASSWORD or email not in {ADMIN_EMAIL, SHORT_LIVED_EMAIL, TOTP_EMAIL, LOCKED_TOTP_EMAIL}:
                return JSONResponse({"detail": "Incorrect email or password"}, status_code=401)
            if email in {TOTP_EMAIL, LOCKED_TOTP_EMAIL}:
                code = body.get("totp_code")
                if code is None:
                    return JSONResponse({"detail": "Two-factor code required", "requires_2fa": True}, status_code=401)
                if email == LOCKED_TOTP_EMAIL:
                    return JSONResponse({"detail": "Account temporarily locked due to failed 2FA attempts"}, status_code=429)
                if code != TOTP_CODE or code in self.used_totp_codes:
                    return JSONResponse({"detail": "Invalid TOTP code"}, status_code=401)
                self.used_totp_codes.add(code)
            lifetime = SHORT_LIVED_SECONDS if email == SHORT_LIVED_EMAIL else 3600
            return JSONResponse({"access_token": self.mint(email, lifetime_seconds=lifetime), "token_type": "bearer", "expires_in": lifetime})

        @app.get(catalog_admin_contract.ADMIN_SESSION_PATH)
        async def session(request: Request) -> JSONResponse:
            self.session_calls += 1
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            return JSONResponse({"admin_id": record.admin_id, "email": record.email, "expires_at": record.expires_at.isoformat()})

        @app.post(catalog_admin_contract.ADMIN_LOGOUT_PATH)
        async def logout(request: Request) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            record.revoked = True
            return JSONResponse({"logged_out": True})

        @app.get(catalog_admin_contract.ADMIN_EXTRACTIONS_PATH)
        async def extractions(request: Request) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            runs = copy.deepcopy(self.extractions)
            return JSONResponse({"extractions": runs, "total": len(runs), "offset": 0, "limit": 50})

        @app.post(catalog_admin_contract.ADMIN_EXTRACTION_TRIGGER_PATH, status_code=202)
        async def trigger(request: Request) -> JSONResponse:
            """Start a run as catalog-api does: 202 ``{id, status, source}``, 409 while that source's extractor is busy."""
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            body: dict[str, Any] = await request.json()
            source = body.get("source")
            if source not in catalog_admin_contract.ADMIN_EXTRACTION_TRIGGER_SOURCES:
                return JSONResponse({"detail": "Unsupported extraction source"}, status_code=422)
            self.trigger_calls.append({"source": source, "admin": record.email})
            if self.trigger_mode == "busy":
                return JSONResponse({"detail": "Extraction already in progress"}, status_code=409)
            if self.trigger_mode == "refused":
                return JSONResponse({"detail": f"The {source} extractor refused the trigger"}, status_code=502)
            run_id = str(uuid.uuid4())
            now = datetime.now(UTC).isoformat()
            self.extractions.insert(
                0,
                {
                    "id": run_id,
                    "triggered_by": record.admin_id,
                    "status": "running",
                    "started_at": now,
                    "completed_at": None,
                    "duration_seconds": None,
                    "record_counts": None,
                    "error_message": None,
                    "extractor_version": None,
                    "source": source,
                    "created_at": now,
                },
            )
            return JSONResponse({"id": run_id, "status": "running", "source": source}, status_code=202)

        @app.post(catalog_admin_contract.ADMIN_DLQ_PURGE_PATH)
        async def dlq_purge(queue: str, request: Request) -> JSONResponse:
            """Purge a DLQ as catalog-api does: ``{queue, messages_purged}``, 404 for a name that is not one of its DLQs, 502 when RabbitMQ fails."""
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            if queue not in self.dlq_depths:
                return JSONResponse({"detail": f"Unknown DLQ: {queue}"}, status_code=404)
            self.purge_calls.append({"queue": queue, "admin": record.email})
            self.last_dlq = queue
            if self.purge_mode == "broker-down":
                return JSONResponse({"detail": "RabbitMQ unreachable or purge failed"}, status_code=502)
            purged = self.dlq_depths[queue]
            self.dlq_depths[queue] = 0
            return JSONResponse({"queue": queue, "messages_purged": purged})

        @app.get(catalog_admin_contract.ADMIN_EXTRACTION_ANALYSIS_VERSIONS_PATH)
        async def analysis_versions(request: Request) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            return JSONResponse(copy.deepcopy(ANALYSIS_VERSIONS))

        def analysis_read(version: str, request: Request, body: dict[str, Any]) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            if version != ANALYSIS_VERSION:
                return JSONResponse({"detail": f"Unknown extraction version: {version}"}, status_code=404)
            return JSONResponse(copy.deepcopy(body))

        @app.get(catalog_admin_contract.ADMIN_EXTRACTION_ANALYSIS_SUMMARY_PATH)
        async def analysis_summary(version: str, request: Request) -> JSONResponse:
            return analysis_read(version, request, ANALYSIS_SUMMARY)

        @app.get(catalog_admin_contract.ADMIN_EXTRACTION_ANALYSIS_PARSING_ERRORS_PATH)
        async def analysis_parsing_errors(version: str, request: Request) -> JSONResponse:
            return analysis_read(version, request, ANALYSIS_PARSING_ERRORS)

        def stats_read(request: Request, body: dict[str, Any]) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            if self.stats_failure is not None:
                # A body the console must never show: only the status and the service name reach the page.
                return JSONResponse({"detail": "internal upstream detail: do-not-show"}, status_code=self.stats_failure)
            return JSONResponse(copy.deepcopy(body))

        @app.get(catalog_admin_contract.ADMIN_USER_STATS_PATH)
        async def user_stats(request: Request) -> JSONResponse:
            return stats_read(request, USER_STATS)

        @app.get(catalog_admin_contract.ADMIN_SYNC_ACTIVITY_PATH)
        async def sync_activity(request: Request) -> JSONResponse:
            return stats_read(request, SYNC_ACTIVITY)

        @app.get(catalog_admin_contract.ADMIN_STORAGE_PATH)
        async def storage(request: Request) -> JSONResponse:
            return stats_read(request, STORAGE)

        @app.post("/__fake__/totp-reset")
        async def reset_totp(request: Request) -> JSONResponse:
            """Forget which codes were used, so each browser test starts with a fresh code."""
            self.used_totp_codes.clear()
            self.login_bodies.clear()
            return JSONResponse({"used": 0})

        @app.post("/__fake__/stats-failure")
        async def set_stats_failure(request: Request) -> JSONResponse:
            status = (await request.json()).get("status")
            self.stats_failure = int(status) if status else None
            return JSONResponse({"status": self.stats_failure})

        @app.get(catalog_admin_contract.ADMIN_AUDIT_LOG_PATH)
        async def audit_log(request: Request) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            action = request.query_params.get("action")
            entries = [entry for entry in self.audit_entries if action in (None, entry["action"])]
            return JSONResponse({"entries": entries, "total": len(entries), "page": 1, "page_size": 50})

        @app.get(catalog_admin_contract.ADMIN_IDENTITY_LEDGER_WORKS_PATH)
        async def ledger_works(request: Request) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            if self.ledger_building:
                return self._ledger_not_refreshed()
            page = max(int(request.query_params.get("page", "1")), 1)
            page_size = min(max(int(request.query_params.get("page_size", "50")), 1), 100)
            works = self.ledger["works"]
            listed = works[(page - 1) * page_size : page * page_size]
            return JSONResponse(
                {"works": listed, "total": len(works), "page": page, "page_size": page_size, "refreshed_at": self.ledger["refreshed_at"]}
            )

        @app.get(catalog_admin_contract.ADMIN_IDENTITY_LEDGER_WORK_PATH)
        async def ledger_work(work_id: str, request: Request) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            payload = self.ledger["work"].get(work_id)
            if payload is None:
                return JSONResponse({"detail": "Work not found"}, status_code=404)
            work = _ledger_work_as_of(payload, request.query_params.get("as_of"))
            work["refreshed_at"] = None if self.ledger_building else self.ledger["refreshed_at"]
            return JSONResponse(work)

        @app.get(catalog_admin_contract.ADMIN_IDENTITY_LEDGER_DENSITY_PATH)
        async def ledger_density(request: Request) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            if self.ledger_building:
                return self._ledger_not_refreshed()
            kind = request.query_params.get("kind", "release")
            return JSONResponse({"kind": kind, "buckets": self.ledger["density"].get(kind, []), "refreshed_at": self.ledger["refreshed_at"]})

        @app.post("/__fake__/ledger")
        async def set_ledger(request: Request) -> JSONResponse:
            """Replace the ledger fixtures; an empty body restores the defaults."""
            body: dict[str, Any] = await request.json()
            self.ledger = {**default_ledger(), **body}
            return JSONResponse({"works": len(self.ledger["works"])})

        @app.post("/__fake__/ledger-building")
        async def set_ledger_building(request: Request) -> JSONResponse:
            """Answer the list and the strip 503 until turned off, as before the first refresh."""
            body: dict[str, Any] = await request.json()
            self.ledger_building = bool(body["enabled"])
            self.ledger_retry_after = int(body.get("retry_after", 60))
            return JSONResponse({"building": self.ledger_building, "retry_after": self.ledger_retry_after})

        @app.post(catalog_admin_contract.ADMIN_DLQ_REPLAY_PATH)
        async def dlq_replay(queue: str, request: Request) -> JSONResponse:
            record = self._live(request)
            if isinstance(record, JSONResponse):
                return record
            limit = int(request.query_params.get("limit", 5000))
            self.dlq_replay_calls.append({"queue": queue, "limit": limit})
            if queue not in self.dlq_depths:
                return JSONResponse({"detail": f"Unknown DLQ: {queue}"}, status_code=404)
            self.last_dlq = queue
            if self.dlq_mode == "work-queue-missing":
                return JSONResponse({"detail": "Work queue does not exist: work"}, status_code=409)
            if self.dlq_mode in {"partial", "partial-unknown", "partial-legacy"}:
                moved = min(self.dlq_depths[queue], 2)
                self.dlq_depths[queue] -= moved
                detail = f"RabbitMQ unreachable or replay failed after {moved} replayed; unreplayed messages remain in the DLQ"
                if self.dlq_mode == "partial-legacy":
                    # catalog-api before the structured 502: the counts live only in the detail prose.
                    return JSONResponse({"detail": detail}, status_code=502)
                # The current shape. remaining is null when the broker failed before the depth was read.
                remaining = None if self.dlq_mode == "partial-unknown" else self.dlq_depths[queue]
                return JSONResponse({"detail": detail, "replayed": moved, "remaining": remaining}, status_code=502)
            replayed = min(self.dlq_depths[queue], limit)
            self.dlq_depths[queue] -= replayed
            return JSONResponse({"queue": queue, "replayed": replayed, "remaining": self.dlq_depths[queue]})

        @app.post("/__fake__/dlq")
        async def set_dlq(request: Request) -> JSONResponse:
            body: dict[str, Any] = await request.json()
            parked = int(body.get("parked", 0))
            # Every DLQ holds ``parked`` messages, or only ``queue`` does when a test names one.
            named = body.get("queue")
            self.dlq_depths = {name: (parked if named in (None, name) else 0) for name in VALID_DLQ_NAMES}
            self.last_dlq = None
            self.dlq_mode = str(body.get("mode", "ok"))
            self.dlq_replay_calls = []
            return JSONResponse({"parked": parked, "mode": self.dlq_mode})

        @app.post("/__fake__/actions")
        async def set_actions(request: Request) -> JSONResponse:
            """Reset the recorded triggers, purges and runs, and choose how each ends (trigger ``ok|busy|refused``, purge ``ok|broker-down``)."""
            body: dict[str, Any] = await request.json()
            self.extractions = []
            self.trigger_calls = []
            self.purge_calls = []
            self.trigger_mode = str(body.get("trigger_mode", "ok"))
            self.purge_mode = str(body.get("purge_mode", "ok"))
            return JSONResponse({"trigger_mode": self.trigger_mode, "purge_mode": self.purge_mode})

        @app.get("/__fake__/actions")
        async def actions() -> JSONResponse:
            return JSONResponse({"triggers": self.trigger_calls, "purges": self.purge_calls, "parked": self._parked()})

        @app.get("/__fake__/dlq-replays")
        async def dlq_replays() -> JSONResponse:
            return JSONResponse({"calls": self.dlq_replay_calls, "parked": self._parked()})

        @app.get("/__fake__/dlq-depths")
        async def dlq_depths() -> JSONResponse:
            """How many messages each DLQ holds now: what the demo console reads in place of a broker."""
            return JSONResponse(dict(self.dlq_depths))

        @app.post("/__fake__/audit")
        async def set_audit(request: Request) -> JSONResponse:
            self.audit_entries = (await request.json())["entries"]
            return JSONResponse({"entries": len(self.audit_entries)})

        @app.post("/__fake__/outage")
        async def set_outage(request: Request) -> JSONResponse:
            self.outage = bool((await request.json())["enabled"])
            return JSONResponse({"outage": self.outage})

        @app.post("/__fake__/revoke-all")
        async def revoke_all() -> JSONResponse:
            for record in self.tokens.values():
                record.revoked = True
            return JSONResponse({"revoked": len(self.tokens)})

        @app.post("/__fake__/mint")
        async def mint(request: Request) -> JSONResponse:
            body: dict[str, Any] = await request.json()
            token = self.mint(
                body.get("email", ADMIN_EMAIL),
                lifetime_seconds=float(body.get("lifetime_seconds", 3600)),
                is_admin=bool(body.get("is_admin", True)),
            )
            return JSONResponse({"token": token})

        @app.get("/__fake__/health")
        async def health() -> JSONResponse:
            return JSONResponse({"status": "ok"})

        return app


def create_app() -> FastAPI:
    """Uvicorn factory for the browser suite's standalone fake catalog-api."""
    return FakeCatalogApi().app


def create_demo_app() -> FastAPI:
    """Uvicorn factory for ``just dev``: the fake holding the dead-letter messages the demo console reports."""
    return FakeCatalogApi(dlq_depths=DEMO_DLQ_DEPTHS).app
