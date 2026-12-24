"""Validate the first-party licensing boundary and synchronized package version.

Reads the wheel `just build` writes to dist/ for the version pyproject.toml declares, so run it
through `just license-check` (which builds first). A missing input ends in one line naming what
to run; a licensing defect ends in one ERROR line per failed check. Both exit 1, never with a
traceback.
"""

import hashlib
import json
import re
import sys
import tomllib
import zipfile
from email.parser import Parser
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
DISTRIBUTION = "groovemap_operations_console"
LICENSE = "AGPL-3.0-only"
LEGAL_FILES = {
    "COMMERCIAL-LICENSING.md",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
}
LICENSE_SHA256 = "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0"
JS_LICENSE_OVERRIDES = {
    "@fontsource/jura": "OFL-1.1",
    "@fontsource/material-symbols-outlined": "OFL-1.1",
    "@fontsource-variable/inter": "OFL-1.1",
    "@fontsource-variable/jetbrains-mono": "OFL-1.1",
    "istanbul-lib-coverage": "BSD-3-Clause",
    "istanbul-lib-instrument": "BSD-3-Clause",
    "istanbul-lib-report": "BSD-3-Clause",
    "istanbul-reports": "BSD-3-Clause",
}


class Unbuilt(Exception):
    """The wheel this check reads is missing, stale, or unreadable: a build step, not a licensing defect."""


class Unreadable(Exception):
    """A tracked repository file is missing or does not parse, so its checks cannot run."""


def read_bytes(name: str) -> bytes:
    try:
        return (ROOT / name).read_bytes()
    except OSError as error:
        raise Unreadable(f"cannot read {name}: {error.strerror or error}") from error


def read_text(name: str) -> str:
    try:
        return read_bytes(name).decode()
    except UnicodeDecodeError as error:
        raise Unreadable(f"{name} is not UTF-8 text") from error


def read_toml(name: str) -> dict[str, Any]:
    try:
        return tomllib.loads(read_text(name))
    except tomllib.TOMLDecodeError as error:
        raise Unreadable(f"{name} is not valid TOML: {error}") from error


def read_json(name: str) -> Any:
    try:
        return json.loads(read_text(name))
    except json.JSONDecodeError as error:
        raise Unreadable(f"{name} is not valid JSON: {error}") from error


def shown(path: Path) -> str:
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)


def current_wheel(version: str) -> Path:
    """The one wheel in dist/ for ``version``. Wheels for other versions are stale and never checked."""
    wheels = sorted(DIST.glob(f"{DISTRIBUTION}-*.whl")) if DIST.is_dir() else []
    wheel_version = version.replace("-", "_")
    current = [wheel for wheel in wheels if wheel.name.split("-")[1] == wheel_version]
    if not current:
        if wheels:
            stale = ", ".join(wheel.name for wheel in wheels)
            raise Unbuilt(f"{shown(DIST)}/ holds only a stale wheel ({stale}), not one for version {version}; run `just build` first")
        raise Unbuilt(f"{shown(DIST)}/ has no {DISTRIBUTION}-{version} wheel; run `just build` first")
    if len(current) > 1:
        names = ", ".join(wheel.name for wheel in current)
        raise Unbuilt(f"{shown(DIST)}/ holds {len(current)} wheels for version {version} ({names}); run `just build` first")
    return current[0]


def check() -> list[str]:
    """Every licensing defect found, one message each. Raises Unbuilt or Unreadable when an input is missing."""
    problems: list[str] = []

    def expect(condition: bool, message: str) -> None:
        if not condition:
            problems.append(message)

    project = read_toml("pyproject.toml").get("project", {})
    version = project.get("version")
    if not isinstance(version, str):
        raise Unreadable("pyproject.toml has no [project] version")
    wheel = current_wheel(version)

    version_match = re.search(r'^__version__ = "([^"]+)"$', read_text("dashboard/__init__.py"), re.MULTILINE)
    expect(version_match is not None, "dashboard/__init__.py declares no __version__")
    if version_match is not None:
        expect(version_match.group(1) == version, f"dashboard/__init__.py __version__ is {version_match.group(1)}, pyproject.toml is {version}")
    expect(project.get("license") == LICENSE, f"pyproject.toml license is {project.get('license')!r}, not {LICENSE!r}")
    expect(not any("Proprietary" in classifier for classifier in project.get("classifiers", [])), "pyproject.toml has a Proprietary classifier")
    expect(set(project.get("license-files", [])) == LEGAL_FILES, f"pyproject.toml license-files is not exactly {sorted(LEGAL_FILES)}")

    try:
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            metadata_path = next((name for name in names if name.endswith(".dist-info/METADATA")), None)
            if metadata_path is None:
                problems.append(f"{wheel.name} has no .dist-info/METADATA")
            else:
                metadata = Parser().parsestr(archive.read(metadata_path).decode())
                expression = metadata["License-Expression"]
                expect(expression == LICENSE, f"{wheel.name} License-Expression is {expression!r}, not {LICENSE!r}")
                expect(
                    set(metadata.get_all("License-File", [])) == LEGAL_FILES,
                    f"{wheel.name} License-File entries are not exactly {sorted(LEGAL_FILES)}",
                )
            for filename in sorted(LEGAL_FILES):
                packaged = next((name for name in names if name.endswith(f".dist-info/licenses/{filename}")), None)
                if packaged is None:
                    problems.append(f"{wheel.name} does not package {filename}")
                else:
                    expect(archive.read(packaged) == read_bytes(filename), f"{wheel.name} packages a {filename} that differs from the checkout's")
    except (zipfile.BadZipFile, OSError) as error:
        raise Unbuilt(f"{shown(wheel)} is not a readable wheel ({error}); run `just build` first") from error

    package = read_json("package.json")
    expect(package.get("license") == LICENSE, f"package.json license is {package.get('license')!r}, not {LICENSE!r}")
    package_lock = read_json("package-lock.json")
    locked_js = package_lock.get("packages", {})
    root_license = locked_js.get("", {}).get("license")
    expect(root_license == LICENSE, f"package-lock.json root license is {root_license!r}, not {LICENSE!r}")

    expect(hashlib.sha256(read_bytes("LICENSE")).hexdigest() == LICENSE_SHA256, "LICENSE is not the pinned AGPL-3.0 text")

    dockerfile = read_text("Dockerfile")
    for label in (
        'org.opencontainers.image.licenses="AGPL-3.0-only"',
        'org.opencontainers.image.source="https://github.com/groovemap-music/operations-console"',
        'org.opencontainers.image.revision="${VCS_REF}"',
        '[ "${#VCS_REF}" -eq 40 ]',
    ):
        expect(label in dockerfile, f"Dockerfile lacks {label}")

    for name, phrases in (
        ("README.md", ("AGPL permits commercial use", "Outside code contributions are temporarily paused")),
        ("COMMERCIAL-LICENSING.md", ("does not require separate commercial terms", "relicensing-capable contributor license agreement")),
        ("NOTICE", ("MIT License", "PolyForm Noncommercial License 1.0.0", "does not grant trademark rights")),
    ):
        text = read_text(name)
        for phrase in phrases:
            expect(phrase in text, f"{name} lacks {phrase!r}")

    dependency_notices = read_text("THIRD_PARTY_NOTICES.md")
    locked_python = {locked["name"]: locked["version"] for locked in read_toml("uv.lock").get("package", [])}
    for dependency in ("certifi", "meteorjson", "psycopg", "psycopg-binary"):
        locked_version = locked_python.get(dependency)
        if locked_version is None:
            problems.append(f"uv.lock does not lock {dependency}")
        else:
            expect(f"`{dependency}` {locked_version}" in dependency_notices, f"THIRD_PARTY_NOTICES.md lacks `{dependency}` {locked_version}")
    for phrase in (
        "LGPL-3.0-only",
        "LGPL-2.1-or-later",
        "MPL-2.0",
        "Apache-2.0",
        "MIT",
        "BSD-3-Clause",
        "applies only to first-party rights",
        "does not change any third-party license",
        "does not grant trademark rights",
        "`lightningcss` 1.32.0 and 1.33.0",
    ):
        expect(phrase in dependency_notices, f"THIRD_PARTY_NOTICES.md lacks {phrase!r}")

    for dependency, pinned in package.get("devDependencies", {}).items():
        locked = locked_js.get(f"node_modules/{dependency}")
        if locked is None:
            problems.append(f"package-lock.json does not lock devDependency {dependency}")
            continue
        expect(locked.get("version") == pinned, f"package-lock.json locks {dependency} {locked.get('version')}, package.json pins {pinned}")
        expected_license = JS_LICENSE_OVERRIDES.get(dependency, "MIT")
        expect(
            locked.get("license") == expected_license, f"package-lock.json says {dependency} is {locked.get('license')!r}, not {expected_license!r}"
        )
        expect(f"`{dependency}` {pinned}" in dependency_notices, f"THIRD_PARTY_NOTICES.md lacks `{dependency}` {pinned}")

    expect(
        "pip-licenses --format=json | uv run python scripts/check_dependency_licenses.py" in read_text("Justfile"),
        "Justfile no longer pipes pip-licenses into scripts/check_dependency_licenses.py",
    )
    return problems


def main() -> int:
    try:
        problems = check()
    except (Unbuilt, Unreadable) as error:
        print(f"ERROR check-license: {error}", file=sys.stderr)
        return 1
    for problem in problems:
        print(f"ERROR check-license: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
