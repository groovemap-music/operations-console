# Release compliance

No migration or validation command publishes a package, image, tag, release, or deployment. Publication requires an approved annotated version tag and the separately controlled hosted release workflow.

## Validation surfaces

`just check` is the authoritative local gate. It composes `source-check`, `secret-scan`,
Python type checking and coverage, `js-test`, the deterministic web and Python builds, wheel
installation, legal and dependency policy, release artifacts, and the non-mutating version
preview. `source-check` is limited to formatting, linting, promoted contracts, brand assets,
repository policy, and documentation links and Mermaid fences. `secret-scan` is the narrow Git-history and working-tree scan used by
the hosted secret-scanning job. The internal `web-dependencies` prerequisite installs locked Node
dependencies once when JavaScript tests and the web build run in the same invocation.

`just coverage` emits both `coverage.xml` and `coverage/javascript/lcov.info`. `just image`
builds and inspects the local OCI image for the host's native platform. `just audit` performs the network-backed Python and
JavaScript vulnerability audits.

`just e2e` instruments browser JavaScript with Istanbul, runs Chromium, Firefox, WebKit, iPhone 15, and iPad generation 11 projects, captures per-project raw coverage and LCOV, and always restores the original JavaScript. A restoration guard is active before the first source is changed, including when a later source is unavailable. Failed or crashed pages independently attempt coverage, screenshot, trace, and video finalization; one diagnostic failure cannot skip the remaining cleanup. The shared workflow retains both coverage and failure evidence even when validation fails.

CI runs with `e2e-matrix: true`, so each browser project has its own "Browser E2E (<project>)" job instead of
sharing one job's 45-minute limit with the other four. That job sets `E2E_PROJECT` to its project, runs
`just setup`, `e2e-setup`, `e2e-instrument`, `e2e-run` and `e2e-post`. `e2e-setup` depends on `web-build`, because
`dashboard/static/tailwind.css` is gitignored and a matrix job runs no other build step: without it the pages
load unstyled and every layout and theme test fails. `scripts/run-e2e-matrix.sh` also stops with status 2,
before any browser starts, when that file is missing or empty. Both commands honour `E2E_PROJECT`:

- `scripts/run-e2e-matrix.sh` runs exactly that project, and exits with status 2 for any name that is not one
  of the five. Unset or empty, it runs all five in turn, as `just e2e` does locally.
- `scripts/finalize-e2e-coverage.mjs` reads only that project's fragments and writes only
  `coverage/e2e/<project>/lcov.info`. It still fails when the project has no fragments. Unset, it requires all
  five and also writes the merged `coverage/e2e/lcov.info`.

The merged report is a local convenience only. No CI job holds every project's coverage, so `coverage-files`
does not name it, and each project reaches Codecov through its own `e2e-<project>` flag.

## Automation

The thin CI and release callers pin `groovemap-music/automation` to one release, written
`@<40 lowercase hex> # vX.Y.Z` so Dependabot can move it (currently `v0.1.0`). Repository checks validate
the pin's shape, not a fixed SHA. `scripts/verify_automation_pin.py` proves the SHA is the commit its tag
peels to, using `git ls-remote` against that repository's own refs (never by resolving the SHA, which would
also resolve fork commits); it fails closed on any reference it cannot parse, including backslashes, bare
carriage returns, and quoted, flow, or anchored `uses:` syntax. `just hygiene --fetch` runs it before
fetching any automation code, and the caller-owned `Automation pin` job in `ci.yml` runs it for every pin
in `.github/workflows/`. `just check` stays offline and tests the verifier against recorded `ls-remote`
output. The `Automation pin` job must be a required check in the repository ruleset (a repository-settings
change the operator makes). The checkout in that job uses `actions/checkout` at the SHA that automation
v0.1.0 uses. CI runs for pushes to `main`, ordinary and
Dependabot-authored pull requests, manual dispatches, and two weekly full/security schedules.
There is one required job graph for every pull request; no actor-specific skip or reduced
fallback exists. The hosted E2E lifecycle remains split into `e2e-setup`, `e2e-instrument`,
`e2e-run`, and `e2e-post` so setup, browser-specific evidence, and source restoration remain
visible to the reusable workflow.

**Public-library cutover: complete.** Full validation resolves `python-libraries` from its public
repository at the immutable revision recorded in `pyproject.toml`; no first-party repository
credential is required. `CODECOV_TOKEN` remains explicitly mapped and uploads fail closed, while
the release caller passes no inherited secrets. Dependabot-authored pull requests use the same
complete required graph as every other pull request.

The release caller publishes `ghcr.io/groovemap-music/operations-console` as a multi-platform
index with `platforms: linux/amd64,linux/arm64`; each platform builds on a native runner. Those
platform jobs run only `just setup` and the image preparation command, never `release-dry-run`, so
`prepare-image-command: just prepare-image` must stage every input the Dockerfile copies from the
build context: the console wheel with its generated stylesheet, the pinned public runtime wheel,
and the hash-locked requirements. `just image` depends on the same recipe. For local builds,
`GROOVEMAP_RUNTIME_REPO` remains an optional override for an explicit clean checkout at
that revision; without it, the preparation script uses a matching adjacent checkout or creates a
temporary checkout from the public source.

## Package and image evidence

The wheel carries `AGPL-3.0-only` and every legal file. The image carries the repository URL, exact source revision, version, creation time, and license annotation. The local release dry-run emits checksums, an SBOM, a complete locked runtime dependency notice inventory, and provenance containing the exact commit without uploading an artifact.

## Historical planning privacy

Historical implementation plans are preserved in the private `planning-archive` before removal from this public-intent repository. Deleting them from the current tree is not sufficient: before publication, a backed-up separate mirror clone must remove `.planning/**`, `docs/superpowers/plans/**`, and `docs/superpowers/specs/**` from every ref. The rehearsal retains an old-to-new commit map and runs complete reachable-object and secret scans.

The filtered clone is the only permissible rewrite target. Replacing the private remote from that clone and making the repository public are distinct operator-approved actions; neither is performed by repository validation.
