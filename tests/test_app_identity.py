"""One version and one service name: no stale copy of either may reappear."""

import re
import tomllib
from pathlib import Path

from dashboard import SERVICE_NAME, __version__
from dashboard.dashboard import app


ROOT = Path(__file__).resolve().parents[1]
STALE_VERSION = re.compile(r"""(?:\bversion\s*=\s*|\bBUILD_VERSION=)["']?\d+\.\d+\.\d+""")


def test_app_metadata_comes_from_the_package_version_and_service_name() -> None:
    assert app.version == __version__
    assert app.title == "GrooveMap Operations Console"
    assert SERVICE_NAME == "operations-console"


def test_package_version_is_the_distribution_version() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["version"] == __version__


def test_no_hard_coded_version_in_app_code_or_dockerfile() -> None:
    offenders = [
        f"{path.relative_to(ROOT)}: {match.group(0)}"
        for path in [*(ROOT / "dashboard").glob("*.py"), ROOT / "Dockerfile", ROOT / "tests" / "dashboard_test_app.py"]
        for match in STALE_VERSION.finditer(path.read_text())
    ]
    assert offenders == []


# The build args groovemap-music/automation's reusable-release.yml passes (pinned in
# .github/workflows/release.yml): BUILD_DATE, VCS_REF and VERSION (the tag, e.g. v0.5.1).
RELEASE_BUILD_ARGS = {"BUILD_DATE", "VCS_REF", "VERSION"}


def test_dockerfile_requires_no_build_arg_the_release_workflow_does_not_pass() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    declared = re.findall(r"^ARG (\w+)(=.*)?$", dockerfile, re.MULTILINE)
    assert {name for name, _ in declared if name not in {"PYTHON_IMAGE"}} <= RELEASE_BUILD_ARGS
    for name, default in declared:
        if name == "VERSION":
            assert default, "VERSION must default so local builds work without it"
    assert "BUILD_VERSION" not in dockerfile
    assert "BUILD_VERSION" not in (ROOT / "scripts" / "build-image.sh").read_text()
