"""check-license.py and vendor-assets.py name a missing or stale input in one line, never a traceback.

Each script resolves the repository from its own path, so every test runs a copy in a disposable
tree that holds only what that case needs.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
LEGAL_FILES = ("COMMERCIAL-LICENSING.md", "LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md")
# Every tracked file check-license.py reads.
LICENSE_INPUTS = (*LEGAL_FILES, "pyproject.toml", "dashboard", "package.json", "package-lock.json", "Dockerfile", "README.md", "uv.lock", "Justfile")


def run(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, check=False)  # noqa: S603 - fixed test command


def assert_one_line_error(result: subprocess.CompletedProcess[str], *fragments: str) -> str:
    assert result.returncode == 1, result
    assert "Traceback" not in result.stderr
    lines = result.stderr.strip().splitlines()
    assert len(lines) == 1, result.stderr
    for fragment in fragments:
        assert fragment in lines[0]
    return lines[0]


def license_tree(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/check-license.py", tmp_path / "scripts/check-license.py")
    for name in LICENSE_INPUTS:
        (tmp_path / name).symlink_to(ROOT / name)
    return tmp_path / "scripts/check-license.py"


def write_wheel(dist: Path, version: str, *, license_expression: str = "AGPL-3.0-only") -> Path:
    """A wheel carrying exactly the license metadata `uv build` writes for this project."""
    dist.mkdir(exist_ok=True)
    wheel = dist / f"groovemap_operations_console-{version}-py3-none-any.whl"
    info = f"groovemap_operations_console-{version}.dist-info"
    metadata = ["Metadata-Version: 2.4", "Name: groovemap-operations-console", f"Version: {version}", f"License-Expression: {license_expression}"]
    metadata += [f"License-File: {name}" for name in LEGAL_FILES]
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(f"{info}/METADATA", "\n".join(metadata) + "\n\n")
        for name in LEGAL_FILES:
            archive.writestr(f"{info}/licenses/{name}", (ROOT / name).read_bytes())
    return wheel


def test_license_check_without_dist_says_to_build(tmp_path: Path) -> None:
    script = license_tree(tmp_path)

    assert_one_line_error(run(script), "run `just build` first", f"groovemap_operations_console-{VERSION}")


def test_license_check_calls_a_wheel_for_another_version_stale(tmp_path: Path) -> None:
    script = license_tree(tmp_path)
    write_wheel(tmp_path / "dist", "0.4.0")

    line = assert_one_line_error(
        run(script), "stale", "groovemap_operations_console-0.4.0-py3-none-any.whl", f"version {VERSION}", "run `just build` first"
    )
    assert "License" not in line


def test_license_check_checks_the_current_wheel_and_ignores_a_stale_one(tmp_path: Path) -> None:
    script = license_tree(tmp_path)
    write_wheel(tmp_path / "dist", "0.4.0", license_expression="Proprietary")
    write_wheel(tmp_path / "dist", VERSION)

    result = run(script)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_license_check_reports_a_licensing_defect_not_a_build_step(tmp_path: Path) -> None:
    script = license_tree(tmp_path)
    write_wheel(tmp_path / "dist", VERSION, license_expression="MIT")

    line = assert_one_line_error(run(script), "License-Expression is 'MIT'", "AGPL-3.0-only")
    assert "just build" not in line


def test_license_check_says_to_rebuild_an_unreadable_wheel(tmp_path: Path) -> None:
    script = license_tree(tmp_path)
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / f"groovemap_operations_console-{VERSION}-py3-none-any.whl").write_text("not a zip")

    assert_one_line_error(run(script), "not a readable wheel", "run `just build` first")


def vendor_tree(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/vendor-assets.py", tmp_path / "scripts/vendor-assets.py")
    shutil.copy(ROOT / "package.json", tmp_path / "package.json")
    return tmp_path / "scripts/vendor-assets.py"


def install_manifest(tmp_path: Path, package: str, version: str) -> Path:
    root = tmp_path / "node_modules" / package
    root.mkdir(parents=True)
    (root / "package.json").write_text(json.dumps({"name": package, "version": version, "license": "MIT"}))
    return root


def chart_js_pin() -> str:
    return str(json.loads((ROOT / "package.json").read_text())["devDependencies"]["chart.js"])


def test_vendor_check_without_node_modules_says_to_set_up(tmp_path: Path) -> None:
    script = vendor_tree(tmp_path)

    assert_one_line_error(run(script, "--check"), "node_modules/ is missing", "run `just setup` first")


def test_vendor_check_names_the_package_that_is_not_installed(tmp_path: Path) -> None:
    script = vendor_tree(tmp_path)
    (tmp_path / "node_modules").mkdir()

    assert_one_line_error(run(script, "--check"), "node_modules/chart.js is not installed", chart_js_pin(), "run `just setup` first")


def test_vendor_check_names_a_file_missing_from_an_installed_package(tmp_path: Path) -> None:
    script = vendor_tree(tmp_path)
    install_manifest(tmp_path, "chart.js", chart_js_pin())

    assert_one_line_error(run(script, "--check"), "node_modules/chart.js/dist/chart.umd.js is missing", "run `just setup` first")


def test_vendor_check_names_an_installed_version_that_is_not_the_pin(tmp_path: Path) -> None:
    script = vendor_tree(tmp_path)
    install_manifest(tmp_path, "chart.js", "0.0.1")

    assert_one_line_error(run(script, "--check"), "node_modules/chart.js is 0.0.1", f"pins {chart_js_pin()}", "run `just setup` first")
