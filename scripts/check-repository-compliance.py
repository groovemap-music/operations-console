"""Validate repository identity, documentation, automation, and exposure policy."""

import json
import re
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_automation_pin


ROOT = Path(__file__).resolve().parents[1]
PYTHON_LIBRARIES_REVISION = "a81314453ac6d72870d415567d0fac330e5a9278"
E2E_PROJECTS = {"chromium", "firefox", "webkit", "iphone", "ipad"}
COVERAGE_FILES = (
    "coverage.xml",
    "coverage/javascript/lcov.info",
    "coverage/e2e/lcov.info",
)
BROWSER_COVERAGE_MAPPING = [
    {
        "project": project,
        "lcov": f"coverage/e2e/{project}/lcov.info",
        "artifacts": [f"test-results/{project}", f"coverage/e2e/raw/{project}"],
    }
    for project in ("chromium", "firefox", "webkit", "iphone", "ipad")
]


def workflow_jobs(text: str) -> set[str]:
    """Return top-level job IDs from a workflow's jobs section."""
    jobs = text.split("\njobs:\n", 1)[1]
    return set(re.findall(r"(?m)^  ([a-zA-Z0-9_-]+):\s*$", jobs))


def workflow_block_input(text: str, name: str) -> tuple[str, ...]:
    """Parse one workflow-call block scalar without accepting implicit path syntax."""
    match = re.search(rf"(?m)^      {re.escape(name)}: [|>][+-]?\n((?:        .*\n)+)", text)
    assert match is not None
    return tuple(line.removeprefix("        ") for line in match.group(1).splitlines())


ci = (ROOT / ".github/workflows/ci.yml").read_text()
assert re.search(r"(?m)^  pull_request:\s*$", ci)
assert 'cron: "0 1 * * 6"' in ci
assert 'cron: "0 4 * * 1"' in ci
assert "github.actor" not in ci
assert "dependabot" not in ci.lower()
assert "fallback-command" not in ci
assert workflow_jobs(ci) == {"automation-pin", "required"}
automation_pins = verify_automation_pin.collect_pins(ROOT / ".github/workflows")
verify_automation_pin.single_release(automation_pins)
assert {pin.workflow for pin in automation_pins} == {"reusable-ci.yml", "reusable-release.yml"}
pin_job = re.search(r"(?m)^  automation-pin:\n((?:    .*\n|\n)+)", ci)
assert pin_job is not None
pin_job_text = pin_job.group(1)
assert "    name: Automation pin\n" in pin_job_text
assert re.search(r"(?m)^    runs-on: ubuntu-24\.04$", pin_job_text)
assert "    permissions:\n      contents: read\n" in pin_job_text
assert "secrets" not in pin_job_text and "check-command" not in pin_job_text and "setup-command" not in pin_job_text
assert re.findall(r"(?m)^      - uses: (\S+)", pin_job_text) == ["actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"]
assert "persist-credentials: false" in pin_job_text
assert "python3 -I -B scripts/verify_automation_pin.py verify" in pin_job_text
coverage_files = workflow_block_input(ci, "coverage-files")
assert coverage_files == COVERAGE_FILES
browser_mapping_lines = workflow_block_input(ci, "browser-coverage-mapping")
browser_mapping = json.loads(" ".join(browser_mapping_lines))
assert browser_mapping == BROWSER_COVERAGE_MAPPING
declared_browser_paths = [path for entry in browser_mapping for path in (entry["lcov"], *entry["artifacts"])]
assert not any(character in path for path in (*coverage_files, *declared_browser_paths) for character in "*?[]{}")
for required_input in (
    "language: mixed",
    "coverage-command: just coverage",
    "secret-scan-command: just secret-scan",
    "e2e-setup-command: just e2e-setup",
    "e2e-instrument-command: just e2e-instrument",
    "e2e-command: just e2e-run",
    "e2e-post-command: just e2e-post",
    "upload-codecov: true",
    "image-command: just image",
    "CODECOV_TOKEN: ${{ secrets.CODECOV_TOKEN }}",
):
    assert required_input in ci
assert "secrets: inherit" not in ci
for marker in (
    "requires-private-library",
    "private-library-client-id",
    "private-library-revision",
    "private_library_private_key",
    "groovemap_ci_app_client_id",
    "groovemap_ci_app_private_key",
):
    assert marker not in ci.lower()

release = (ROOT / ".github/workflows/release.yml").read_text()
assert "attestations: write" in release
for required_input in (
    "repository-name: operations-console",
    "release-command: just release-dry-run",
    "publish-image: true",
    "platforms: linux/amd64,linux/arm64",
    "prepare-image-command: just prepare-image",
):
    assert required_input in release
assert "secrets: inherit" not in release
for marker in (
    "requires-private-library",
    "private-library-client-id",
    "private-library-revision",
    "private_library_private_key",
    "groovemap_ci_app_client_id",
    "groovemap_ci_app_private_key",
):
    assert marker not in release.lower()

pyproject = (ROOT / "pyproject.toml").read_text()
assert "https://github.com/groovemap-music/python-libraries.git" in pyproject
assert PYTHON_LIBRARIES_REVISION in pyproject

release_compliance = (ROOT / "docs/release-compliance.md").read_text()
release_compliance_prose = " ".join(release_compliance.split())
assert "**Public-library cutover: complete.**" in release_compliance
assert "no first-party repository credential is required" in release_compliance_prose
assert "prepare-image-command: just prepare-image" in release_compliance
assert "`GROOVEMAP_RUNTIME_REPO` remains an optional override" in release_compliance
for retired_credential in ("GROOVEMAP_CI_APP_CLIENT_ID", "GROOVEMAP_CI_APP_PRIVATE_KEY"):
    assert retired_credential not in release_compliance

workflow_names = {path.name.lower() for path in (ROOT / ".github/workflows").iterdir()}
assert not any("renovate" in name or "claude" in name for name in workflow_names)
assert not any(path.name.lower().startswith("renovate") for path in ROOT.iterdir())

gitleaks_config = (ROOT / ".gitleaks.toml").read_text()
assert 'description = "Deterministic brand asset digests"' in gitleaks_config
assert "^dashboard/static/brand/source\\.json$" in gitleaks_config
assert '"[0-9a-f]{64}"' in gitleaks_config

matrix = (ROOT / "scripts/run-e2e-matrix.sh").read_text()
justfile = (ROOT / "Justfile").read_text()
assert "uv run playwright install --with-deps chromium firefox webkit" in justfile
assert not re.search(r"(?m)^[ \t]+python\b", justfile), "Justfile recipe invokes bare python; use 'uv run python' instead"
assert re.search(r"(?m)^secret-scan:\s*$", justfile)
assert re.search(r"(?m)^prepare-image: build prepare-runtime-wheel$", justfile)
assert re.search(r"(?m)^image: prepare-image$", justfile)
assert re.search(r"(?m)^check:.*\bsecret-scan\b", justfile)
assert re.search(r"(?m)^check:.*\bjs-test\b", justfile)
assert justfile.count("gitleaks git --redact --no-banner") == 1
assert justfile.count("gitleaks dir . --redact --no-banner") == 1
assert "cz bump --version-files-only" in justfile
assert "cz bump --files-only" not in justfile
projects_match = re.search(r"projects=\(([^)]+)\)", matrix)
assert projects_match is not None
assert set(projects_match.group(1).split()) == E2E_PROJECTS
instrument = (ROOT / "scripts/instrument-e2e-coverage.mjs").read_text()
instrument_guard = (ROOT / "scripts/instrument-e2e-coverage.sh").read_text()
restore = (ROOT / "scripts/e2e-coverage-sources.mjs").read_text()
finalize = (ROOT / "scripts/finalize-e2e-coverage.mjs").read_text()
assert "istanbul-lib-instrument" in instrument
assert instrument_guard.index("trap restore_on_failure EXIT") < instrument_guard.index("node scripts/instrument-e2e-coverage.mjs")
assert "restoreSources();" in instrument
assert "e2e-original" in restore
assert "Missing Istanbul coverage" in finalize
assert set(re.findall(r'"(chromium|firefox|webkit|iphone|ipad)"', finalize)) == E2E_PROJECTS
assert "finally" in finalize and "restoreSources();" in finalize

conftest = (ROOT / "tests/conftest.py").read_text()
assert "def _finalize_e2e_page(" in conftest
assert 'instance.screenshot(path=artifact_root / f"{node_digest}.png"' in conftest
assert "context.tracing.stop" in conftest
assert "context.close()" in conftest
assert "finally:" in conftest

package = json.loads((ROOT / "package.json").read_text())
for dependency in ("istanbul-lib-coverage", "istanbul-lib-instrument", "istanbul-lib-report", "istanbul-reports"):
    assert dependency in package["devDependencies"]

private_planning = (
    ROOT / ".planning",
    ROOT / "docs/superpowers/plans",
    ROOT / "docs/superpowers/specs",
)
assert not any(path.exists() for path in private_planning)
rehearsal = (ROOT / "scripts/rehearse-history-sanitization.sh").read_text()
assert "--mirror --no-local" in rehearsal
assert "filter-repo --force --invert-paths" in rehearsal
assert "remote-cutover-approved=false" in rehearsal
assert "public-visibility-approved=false" in rehearsal
assert 'gitleaks git --config "${gitleaks_config}"' in rehearsal
assert 'cd "${sanitized_worktree}"' in rehearsal
assert not re.search(r"\bgit\s+push\b", rehearsal)

readme = (ROOT / "README.md").read_text()
assert "docs/README.md" in readme
assert not readme.startswith("# GrooveMap operations console\n\nPrivate,")
active_paths = [ROOT / "README.md", *(sorted((ROOT / "docs").glob("*.md")))]
active_text = "\n".join(path.read_text() for path in active_paths)
assert "```mermaid" in (ROOT / "docs/architecture.md").read_text()
assert "`catalog-ingestion`" not in active_text
for producer in ("discogs-ingestion", "musicbrainz-ingestion"):
    assert producer in active_text

architecture = (ROOT / "docs/architecture.md").read_text()
assert "DiscogsIngestion[discogs-ingestion]" in architecture
assert "MusicBrainzIngestion[musicbrainz-ingestion]" in architecture
for source_path in (
    ROOT / "contracts/catalog-api/operations-console/v1/source.json",
    ROOT / "contracts/catalog-events/v1/discogs/source.json",
    ROOT / "contracts/catalog-events/v1/musicbrainz/source.json",
    ROOT / "contracts/persistence/v1/source.json",
    ROOT / "dashboard/static/brand/source.json",
):
    promoted_source = json.loads(source_path.read_text())
    assert promoted_source["producer_commit"] in architecture

admin_guide = (ROOT / "docs/admin-guide.md").read_text()
for route in (
    "/admin/api/extractions/trigger",
    "/admin/api/extractions/trigger-musicbrainz",
    "/admin/api/extraction-analysis/{version}/media-mapping-coverage",
):
    assert route in admin_guide

configuration = (ROOT / "docs/configuration.md").read_text()
for variable in (
    "NEO4J_HOST",
    "POSTGRES_HOST",
    "RABBITMQ_PROMETHEUS_URL",
    "DISCOGS_EXCHANGE_PREFIX",
    "MUSICBRAINZ_EXCHANGE_PREFIX",
    "API_HOST",
    "CORS_ORIGINS",
):
    assert variable in configuration

source = (ROOT / "dashboard/dashboard.py").read_text()
assert "GrooveMap operations-console" in source
assert 'SOURCE_REPOSITORY = "https://github.com/groovemap-music/operations-console"' in source
assert 'logger.info("🚀 Starting GrooveMap operations-console...")' in source

dockerfile = (ROOT / "Dockerfile").read_text()
assert 'org.opencontainers.image.title="operations-console"' in dockerfile
assert 'org.opencontainers.image.source="https://github.com/groovemap-music/operations-console"' in dockerfile
assert 'org.opencontainers.image.revision="${VCS_REF}"' in dockerfile
