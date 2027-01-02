# Changelog

All notable changes to this repository will be recorded here by Commitizen from
Conventional Commits.

## v0.8.0 (2027-01-02)

### Release notes

#### Before you upgrade

- **`CACHE_WARMING_ENABLED` is read strictly.** `true`, `1`, `yes`, `on`, `false`, `0`, `no` and `off` are accepted in any case, and unset or blank keeps the default (true). Any other value now stops start-up with an error naming the variable. Before, an unknown value such as a typo read as false without a word, and so did `on`. Check the value your deployment sets.
- The catalog-api version the console needs is unchanged: v0.19.0 or later for admins with two-factor login (see v0.7.0). Nothing else here raises it.
- **`CACHE_WARMING_ENABLED=on` now switches warming on.** It used to read as false, so a deployment that set `on` had warming off. If you set `on` and relied on warming being off, set `off` (or `false`) before you upgrade.
- `HOST` and `PORT` are new and optional; without them the console listens on `0.0.0.0:8003` as before. If you change `PORT`, publish the new port as well: `EXPOSE 8003` in the image is documentation only and does not publish anything. The container healthcheck follows `PORT` but always asks `127.0.0.1`, so a `HOST` set to one other address makes the container read unhealthy although it serves. Leave `HOST` unset (`0.0.0.0`) in a container, or replace the healthcheck.

#### What changed

- **Phones.** The console is readable and tappable on a phone: text is at least 12 px, touch targets are 44 px, the legend folds away, and the Ledger works stack as cards. The attention bar stays one line under its 44 px toggle, and Extraction Analysis card labels break inside a narrow card.
- **A database outage reads steadily.** Datastore failures are classified by SQLSTATE and the known cause stays on screen while a retry is in flight, so the message no longer flickers. Old figures are dated or blanked, and the console says plainly when a datastore or the embeddings record cannot be read. The outage is logged once, with the recovery, and a frozen datastore is logged too.
- **The board keeps polling when the live feed is blocked**, and says when the layout or live feed fails. A polled board ages honestly when the collector is frozen, hung or empty, rather than showing stale figures as current.
- **The live feed recovers from a lost ticket.** A ticket request that nobody answers times out after 10 seconds and retries. A ticket answer without a ticket is retried, a sign-out during a pending ticket is re-asked, and sign-out aborts a pending request.
- **`HOST` and `PORT` set the listen address** (defaults `0.0.0.0` and `8003`), and the container healthcheck follows `PORT`.
- **Admin actions name the cause of a failure**, including the version comparison and the template prompt. A failed load shows an error with a Retry on every tab, the purge message shows the count catalog-api sends in `messages_purged` (it always said 0 before), and a session cookie dropped by the browser after a login over plain HTTP is named as such.
- **Known limit:** when the layout request fails, the live feed is blocked and the collector is frozen all at once, the age shown on the board still restarts, so it can read fresher than the data is.
- `SECURITY.md` documents private vulnerability reporting, and its supported line is now 0.8.x.
- `urllib3` is updated to 2.8.1, which fixes four security problems in 2.8.0 (among them CVE-2026-141414). The expired picomatch audit exception is removed.

### Feat

- **config**: read HOST and PORT for the listen address, with the healthcheck following PORT

### Fix

- **dashboard**: let Extraction Analysis card labels break inside a narrow card
- **dashboard**: time out a ticket request nobody answers, abort it on sign-out, and make the 4503 backoff test two jumps per close
- **dashboard**: retry a ticket answer without a ticket, re-ask after a sign-out during a pending ticket, and stop leaked dashboards between tests
- **dashboard**: keep the phone attention bar one line under a 44 px toggle
- **dashboard**: make the console readable and tappable on a phone, and stack the Ledger works as cards
- **admin**: say why the version comparison and the template prompt failed
- **dashboard**: classify datastore failures by SQLSTATE, keep the known cause while a retry is in flight, and log a frozen datastore
- **dashboard**: date or blank old datastore figures, say plainly when a datastore or the embeddings record cannot be read, and log an outage once
- **dashboard**: keep a polled board honest when the collector is frozen, hung or empty
- **dashboard**: say when the layout or live feed fails, and poll while the socket is blocked
- **ci**: build the stylesheet before the browser recipes
- **config**: read CACHE_WARMING_ENABLED strictly, without a private runtime import
- **deps**: update urllib3 to 2.8.1
- **console**: show a failed load as an error with a retry on every tab
- **console**: report the purged count catalog-api sends in messages_purged
- **console**: say the browser dropped the session cookie after a login over plain HTTP

## v0.7.0 (2026-12-26)

### Release notes

Admins with two-factor login on need this release with catalog-api v0.19.0 or later. From catalog-api v0.19.0, an admin with two-factor login on could not sign in to console v0.6.0, because that console never sent the code. v0.7.0 asks for the 6-digit code from the authenticator app once the password is accepted, then resends the credentials with it. A wrong or already-used code, and a lockout, each show a message. Recovery codes are not accepted at the admin login, so the form does not offer one. Admins without two-factor login see no change.

### Feat

- **login**: ask for the admin two-factor code when catalog-api requires it

## v0.6.0 (2026-12-25)

### Release notes

#### Breaking changes

These changes need action from existing deployments and callers. Each item says what to do.

- **`/api/services` and `/api/queues` change shape.** Each pipeline is now an object, not a bare list: `/api/services` returns `{"down", "services"}` and `/api/queues` returns `{"down", "queues_available", "queues"}`. Every configured pipeline is listed, down or not, so the routes agree with `/api/metrics`. When the broker scrape fails, `queues` is `null` and `queues_available` is `false`. Update any script or dashboard that reads these routes to take the list from `services` or `queues`, and to handle `null`.
- **Unmeasured values are `null` or `unknown`, not `0`, `1` or `idle`.** A failed PostgreSQL or Neo4j read reports `connection_count: null` (Neo4j no longer reports a fixed `1`), a query with no row is `null` (not 0 MB), a 200 health answer without a status is `unknown` (not healthy), and a pipeline is down only when no service answered. The cards show "—" and the Extraction Control badge reads Unknown until the run history answers. Treat `null` as "no reading" in alerts and queries, or a missing value will read as a number or as healthy.
- **The live feed refuses a WebSocket whose `Origin` is not the `Host`.** The handshake is refused (close code 1008) before the ticket is redeemed when `Origin` is missing, or when its host and port differ from the request's `Host` header. The refused origin is logged at warning level, and the scheme is not compared. A reverse proxy must forward the browser's own `Host` header unchanged: the console compares `Origin` with `Host` and does not read `X-Forwarded-Host`. In nginx set `proxy_set_header Host $http_host;` (the default sends the upstream name), and in Traefik and Caddy leave Host rewriting off. A proxy that rewrites `Host`, or a client that sends no `Origin`, gets no live feed.
- **Every HTTP response carries a strict Content-Security-Policy and other security headers.** The console sends `Content-Security-Policy` (`default-src 'self'`, `script-src 'self'`, `frame-ancestors 'none'`, `object-src 'none'`, `base-uri 'none'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`, on pages, API, static files and errors. Framing the console in a frame or iframe stops working. So does any script injected into its pages (a proxy or analytics snippet that adds inline or third-party script) and any asset loaded from another origin. Styles may stay inline. Do not embed the console or inject scripts at the proxy, and make sure a proxy that sets its own security headers does not replace these with a weaker set.
- **The console reports a different version and service name.** The app title, `/health` and the telemetry version now come from the package version (0.6.0), not the stale `0.1.0`, and `/health` also returns `version`. The service name is `operations-console`, not `dashboard`, in the app title, `/health` `service`, log fields and the default OpenTelemetry resource name (the title was "GrooveMap Dashboard"). Update dashboards, alerts and log filters that match `service="dashboard"` or `service.name=dashboard`. A deployment that sets `OTEL_SERVICE_NAME=dashboard` keeps that name for telemetry. The image version label is read from the `VERSION` build argument, which the release workflow passes.

#### Other changes

- **The console stays open, read-only, through a catalog-api outage.** A session that catalog-api confirmed within `SESSION_GRACE_SECONDS` (default 300, at most 900, never past the session's expiry) keeps its reads and the live feed while catalog-api is down (no answer, or 502, 503 or 504). Every state-changing request is refused with 503 `read-only`, and `/api/session` answers `verified: false` with `grace_until`. The console shows a read-only banner and disables actions, and lifts both when catalog-api confirms again. A login form shown for an unreachable console retries every 10 seconds. Set `SESSION_GRACE_SECONDS=0` to turn the grace off.
- **The live feed badge says what it knows.** It reads "Live feed", shows the age of the last message, and turns amber with "stale" after 10 seconds (five missed two-second readings) without one. The console now publishes a reading every two seconds whatever its datastores do.
- **Phones.** Every console tab fits a 320 px and 390 px screen without sideways scrolling, and the DLQ Replay and Purge buttons are 44 px touch targets. The tab bar marks its clipped edges and keeps the chosen tab in view.
- **Clearer failures and prompts.** Errors name the failure in plain words and keep the raw upstream text as a tooltip. User Activity, Storage and Extraction Analysis show what failed, with a Retry where one applies, and triggering an extraction asks first, naming the source. Each dead-letter queue shows its depth, and queue totals without a reading show no data, not 0.
- `just dev` serves the console over fixture readings and a fake catalog-api, with a fixture sign-in, so no GrooveMap stack is needed.

### Feat

- **dev**: add just dev, a signed-in console without a GrooveMap stack

### Fix

- **test**: keep E2E coverage instrumentation inside the console's CSP
- **ui**: keep the chosen tab in view as the tab bar resizes
- **security**: reject bare CR in workflow files read by pin check
- **docker**: take the image version from the release workflow's VERSION arg
- **metadata**: one version and one service name for the console
- **ui**: say what failed when User Activity or Storage cannot load
- **security**: refuse a WebSocket handshake whose Origin is not the Host
- **ui**: mark the tab bar's clipped edges and start the attention bar collapsed on phones
- **checks**: build before license-check and name missing inputs instead of a traceback
- **api**: list every pipeline, down or not, in /api/services and /api/queues
- **security**: send CSP, frame, nosniff and referrer headers on every response
- **extractions**: ask before triggering an extraction, naming the source
- **ui**: label the feed badge Live feed, show the last message's age and go amber when stale
- **errors**: name the failure in plain words and keep the raw upstream text as a tooltip
- **startup**: log client created at startup and connected on the first successful read
- **readings**: report unmeasured values as null and unknown, not 0, 1 or idle
- **session**: keep the console open read-only through a catalog-api outage
- **ui**: fit every console tab to a phone and make DLQ actions touch targets
- **ui**: show a failed Extraction Analysis load as an inline error with Retry
- **ui**: show each dead-letter queue's depth and count it in Purge and Replay
- **ui**: show no data, not 0, for queue totals without a reading
- **ui**: show the reading's age and mark the board stale
- **dashboard**: publish the live snapshot every two seconds whatever the datastores do
- **security**: apply Dependabot version cooldown consistently (#42)
- **security**: apply Dependabot version cooldown consistently
- **security**: integrate patched runtime metadata and contract overlay
- **security**: merge Python security baseline into npm dependency update
- **deps**: synchronize vendored browser assets and provenance
- **packaging**: promote patched runtime and verify exact wheel dependencies
- **security**: use patched JSON codec and retain dependency contracts

## v0.5.1 (2026-12-07)

### Release notes

The console now serves its chart libraries and fonts from its own image instead of loading them from third-party CDNs, so the pages work without outside requests for those assets. No configuration change is needed. Build tooling moves to uv 0.13.7, and this release includes dependency updates. This release publishes `ghcr.io/groovemap-music/operations-console` as one multi-platform image index covering linux/amd64 and linux/arm64. Operators should pin the index digest rather than a per-platform digest, so both architectures resolve from a single reference.

### Fix

- **console**: serve chart libraries and fonts from the console, not CDNs

## v0.5.0 (2026-12-01)

### Release notes

This release publishes `ghcr.io/groovemap-music/operations-console` as one multi-platform image index covering linux/amd64 and linux/arm64. Operators should pin the index digest rather than a per-platform digest, so both architectures resolve from a single reference.

### Fix

- **build**: keep buildx discoverable in the isolated docker config
- **telemetry**: give the poll duration histogram seconds-scale buckets
- **image**: build the runtime wheel from the pinned revision
- **ci**: bound the unpatched frontend tooling advisory exception (#33)
- **ci**: bound the unpatched frontend tooling advisory exception

## v0.4.0 (2026-11-09)

### Release notes

Needs catalog-api v0.13.0 (the dead-letter replay route and its structured failure body); with an older API the Replay action gets 404.

- **Dead-letter replay** (gm-operations-console-7g18, -se5t): a Replay action beside Purge on each dead-letter queue, proxied to `POST /api/admin/dlq/replay/{queue}`, with the audit row rendered. On a partial failure it shows the exact counts from the structured 502 body (`replayed`, `remaining`), says "remaining depth unknown" when the API reports it as unknown, and keeps parsing the older prose message only as a fallback.
- **Identity Ledger alias evidence** (gm-operations-console-bg46, operator-authorized for release 2026-11-09): the ledger view shows administrator alias evidence and event references.

### Feat

- **dlq**: show exact replay counts from the structured 502 body
- **dlq**: add a replay action beside purge
- **ledger**: show alias evidence and event refs

### Fix

- **release**: keep breaking changes below 1.0 with major_version_zero

## v0.3.1 (2026-11-06)

### Release notes

No schema change. A parked extraction_complete shows as an expected wait, not NO CONSUMER, and turns critical again after 60 s or when a service doesn't report the field. Console tabs share one card spacing, and idle polling load is lower.

### Fix

- **dashboard**: show a parked extraction_complete as an expected wait, not NO CONSUMER
- **dashboard**: treat a finished cell as done in the pipeline finish estimate
- **dashboard**: use one card spacing on every console tab

### Perf

- **dashboard**: cut the console's idle polling load

## v0.3.0 (2026-10-31)

### Feat

- **platform-health**: configurable probe targets with shared, disabled and unconfigured states

### Fix

- **platform-health**: reject ambiguous userinfo in targets and fail closed on split disagreement
- **platform-health**: scrub the probe's own target from errors and validate the Valkey address
- **platform-health**: redact probe URLs in spans and join probe paths before the query
- **platform-health**: strip userinfo and query from surfaced probe endpoints

## v0.2.0 (2026-10-31)

### Feat

- **ui**: adopt the Label web brand with warm surfaces, wordmark, light/dark toggle and brand charts
- **brand**: self-host Jura from @fontsource/jura with its OFL license recorded
- **dashboard**: move the console from Lagoon to brass and oxblood
- **dashboard**: show the ledger's refreshed_at and its being-built state
- **contracts**: promote catalog-api c31703b with refreshed_at on the ledger payloads
- **dashboard**: add the Ledger tab for the Identity Ledger
- **proxy**: proxy the three Identity Ledger routes
- **contracts**: promote catalog-api e4423d4 with the Identity Ledger routes
- **dashboard**: keep the admin session in an HttpOnly cookie
- **dashboard**: detect stalled and no-consumer queues on the server
- **brand**: promote Design 7abe13ad (Degrees mark, Lagoon palette)
- **dashboard**: poll and show health for every long-running service
- **console**: send source on both trigger paths, promote catalog-api 9066cb7, show run source
- **console**: add a desktop-only pipeline topology drill-down
- **console**: add a run ETA headline and a Run progress view
- **console**: serve run progress from VictoriaMetrics
- **console**: stream a server-side event feed to the System Event Log
- **console**: deep-link services, queues, and datastores to Grafana and traces
- **console**: add an attention bar and derive the header status from it
- **console**: serve firing Grafana alerts through a session-gated route
- **dashboard**: make the entity x consumer matrix the Overview's primary view
- **dashboard**: draw the Overview pipelines from /api/topology
- **console**: serve queue and system history from VictoriaMetrics with one range control
- **dashboard**: report uncomputable queue rates as null, not zero
- **console**: serve one authenticated shell at / and gate every data route and the WebSocket
- **dashboard**: read live queue metrics from the RabbitMQ Prometheus endpoint
- **telemetry**: emit the Neo4j store, transaction, and count gauges
- **telemetry**: adopt the wave-2 runtime and trace each console poll
- **dashboard**: read media mapping coverage for both providers from catalog-api
- **dashboard**: show media mapping coverage in the data-quality view
- **telemetry**: adopt common.telemetry and remove prometheus_client

### Fix

- **logging**: rely on the runtime's console fallback when /logs is unwritable
- **deps**: upgrade msgpack past CVE-2026-114613
- **ui**: give the ledger minted event its own colour, clear of every Strata state
- **console**: keep the sign-out reason when an in-flight read is refused
- **tests**: write e2e server output to a log file, not an unread pipe
- **test**: expect the Degrees text tokens in the topology theme test
- **dashboard**: derive pipeline health ports from service role
- **dashboard**: treat a Valkey NOAUTH reply as alive and wrap the System Health cards
- **dashboard**: report a broken Grafana token file as unavailable, not unconfigured
- **dashboard**: add GRAFANA_API_URL as the server-side Grafana base
- **console**: wait for the run's own file-progress checkpoint
- **console**: say the System Event Log is empty instead of collapsing it
- **e2e**: freeze the live feed only once its socket is open
- **console**: label unscraped publish and ack rates as no rate data
- **console**: drop the address throttle, keep logout ungated, back off on 4503
- **console**: close the session gaps found in security review
- **dashboard**: show unavailable queue metrics, serve /api/queues from the live snapshot, drop AMQP deps
- **deps**: upgrade filelock to 4.2.1 past CVE-2026-112940
- **deps**: upgrade certifi and opentelemetry-api past PYSEC-2026-4320 and CVE-2026-114603
- **admin**: drop legacy data.redis storage payload fallback
- **deps**: synchronize npm and Python dependency notices
- **deps**: resolve audit findings that fail CI on main and every Dependabot PR (#10)
- **admin**: label storage as Valkey and drop unused Redis config
- **justfile**: run brand recipe with uv and guard against bare python
- **validation**: use pinned Python for scripts
- **telemetry**: keep the Neo4j count queries on the count store
- **ci**: accept commitizen's no-eligible-commits bump-preview state
- **ci**: use public python libraries

### Refactor

- **contracts**: promote catalog-api without the metrics-history routes
- **ci**: normalize console validation recipes
- **admin**: split dashboard responsibilities
- **admin**: consolidate proxy transport handling
- **dashboard**: clarify runtime lifecycle ownership

## v0.1.1 (2026-08-31)

### Fix

- **ci**: harden release-boundary validation and synchronize dashboard package versions

## v0.1.0 (2026-08-31)

The v0.1.0 workflow failed before publishing artifacts or images. The tag is
retained as an immutable record of that release attempt.
