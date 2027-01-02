"""Static regression tests for the repository-owned runtime image."""

import re
import shlex
from pathlib import Path


ROOT = Path(__file__).parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text()
BUILD_SCRIPT = (ROOT / "scripts" / "build-image.sh").read_text()
DOCKERIGNORE = (ROOT / ".dockerignore").read_text()
RUNTIME_WHEEL_SCRIPT = (ROOT / "scripts" / "prepare-runtime-wheel.sh").read_text()
JUSTFILE = (ROOT / "Justfile").read_text()
RELEASE_WORKFLOW = (ROOT / ".github" / "workflows" / "release.yml").read_text()
SENSITIVE_ENV = re.compile(r"(?:PASSWORD|USERNAME|SECRET|TOKEN|CREDENTIAL|PRIVATE_KEY)(?:$|_)")


def _instructions() -> list[str]:
    instructions: list[str] = []
    parts: list[str] = []
    for raw_line in DOCKERFILE.splitlines():
        line = raw_line.strip()
        if not parts and (not line or line.startswith("#")):
            continue
        continued = line.endswith("\\")
        parts.append(line.removesuffix("\\").rstrip())
        if not continued:
            instructions.append(" ".join(parts))
            parts.clear()
    return instructions


def test_image_metadata_uses_repository_name() -> None:
    assert 'org.opencontainers.image.title="operations-console"' in DOCKERFILE
    assert "github.com/groovemap-music/operations-console" in DOCKERFILE


def test_image_metadata_identifies_license_and_exact_source_revision() -> None:
    assert 'org.opencontainers.image.licenses="AGPL-3.0-only"' in DOCKERFILE
    assert 'org.opencontainers.image.revision="${VCS_REF}"' in DOCKERFILE
    assert '[ "${#VCS_REF}" -eq 40 ]' in DOCKERFILE
    assert 'GROOVEMAP_SOURCE_REVISION="${VCS_REF}"' in DOCKERFILE
    assert "rev-parse --verify 'HEAD^{commit}'" in BUILD_SCRIPT
    assert '--build-arg "VCS_REF=${vcs_ref}"' in BUILD_SCRIPT


def test_image_provenance_rejects_tracked_changes_without_rejecting_injected_checkouts() -> None:
    assert 'bash "${repo_root}/scripts/check-image-source.sh" "${repo_root}"' in BUILD_SCRIPT
    assert "status --short" not in BUILD_SCRIPT


def test_runtime_dependencies_come_from_locked_build_artifacts() -> None:
    assert "--require-hashes --requirements /wheels/requirements.txt" in DOCKERFILE
    assert "--no-deps /wheels/*.whl" in DOCKERFILE
    assert "groovemap-runtime==" not in DOCKERFILE
    assert "fastapi==" not in DOCKERFILE
    assert "dist/*" in DOCKERIGNORE
    assert "!dist/*.whl" in DOCKERIGNORE


def test_image_runtime_wheel_follows_the_locked_pin() -> None:
    assert '["tool"]["uv"]["sources"]["groovemap-runtime"]["rev"]' in RUNTIME_WHEEL_SCRIPT
    assert not re.search(r"\b[0-9a-f]{40}\b", RUNTIME_WHEEL_SCRIPT)


def test_runtime_user_is_numeric_and_non_root() -> None:
    users = [line.removeprefix("USER ") for line in _instructions() if line.startswith("USER ")]
    assert users
    assert users[-1] in {"1000:1000", "${UID}:${GID}"}


def test_healthcheck_uses_exec_form() -> None:
    healthchecks = [line for line in _instructions() if line.startswith("HEALTHCHECK ")]
    assert healthchecks
    assert 'CMD ["' in healthchecks[0]


def test_image_does_not_persist_credential_placeholders() -> None:
    for instruction in _instructions():
        if instruction.startswith("ENV "):
            keys = (assignment.split("=", 1)[0] for assignment in shlex.split(instruction.removeprefix("ENV ")))
            assert not [key for key in keys if SENSITIVE_ENV.search(key)]


def test_release_platform_jobs_stage_every_build_context_input() -> None:
    # The reusable release's per-platform jobs run only setup and prepare-image-command before
    # building, so that recipe must produce every file copied from the build context.
    context_sources = {
        source
        for line in _instructions()
        if line.startswith("COPY ") and "--from=" not in line
        for source in [argument for argument in line.split()[1:] if not argument.startswith("--")][:-1]
    }
    # `build` produces the console wheel; `prepare-runtime-wheel` produces both .build inputs.
    assert context_sources == {
        ".build/runtime/*.whl",
        ".build/requirements.txt",
        "dist/groovemap_operations_console-*.whl",
    }
    assert re.search(r"(?m)^prepare-image: build prepare-runtime-wheel$", JUSTFILE)
    assert "prepare-image-command: just prepare-image\n" in RELEASE_WORKFLOW


def test_browser_recipes_build_the_gitignored_stylesheet_first() -> None:
    # A matrix browser job runs e2e-setup but never `just build`; without web-build
    # index.html asks for a tailwind.css that a clean checkout does not have.
    for recipe in ("e2e-setup", "e2e"):
        header = next(line for line in JUSTFILE.splitlines() if line.startswith(f"{recipe}:"))
        assert "web-build" in header.split(":", 1)[1].split()


def test_healthcheck_follows_the_port_setting() -> None:
    healthcheck = next(line for line in _instructions() if line.startswith("HEALTHCHECK "))
    assert "os.environ.get('PORT')" in healthcheck
    assert "'8003'" in healthcheck
