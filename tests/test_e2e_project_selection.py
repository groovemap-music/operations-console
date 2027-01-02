"""E2E_PROJECT narrows the run script and the coverage finalizer to one browser project."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).parent.parent
MATRIX_SCRIPT = ROOT / "scripts" / "run-e2e-matrix.sh"
FINALIZE_SCRIPT = ROOT / "scripts" / "finalize-e2e-coverage.mjs"
PROJECTS = ("chromium", "firefox", "webkit", "iphone", "ipad")

FAKE_UV = """#!/usr/bin/env bash
echo "${GROOVEMAP_E2E_PROJECT}" >> "$PROJECT_LOG"
"""

FRAGMENT = {
    "dashboard/static/dashboard.js": {
        "path": "dashboard/static/dashboard.js",
        "statementMap": {"0": {"start": {"line": 1, "column": 0}, "end": {"line": 1, "column": 1}}},
        "fnMap": {},
        "branchMap": {},
        "s": {"0": 1},
        "f": {},
        "b": {},
    }
}


def run_matrix(tmp_path: Path, project: str | None, stylesheet: str | None = "body{}") -> tuple[subprocess.CompletedProcess[str], list[str]]:
    static = tmp_path / "static"
    static.mkdir(exist_ok=True)
    if stylesheet is not None:
        (static / "tailwind.css").write_text(stylesheet)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    uv = bin_dir / "uv"
    uv.write_text(FAKE_UV)
    uv.chmod(0o755)
    log = tmp_path / "projects.log"
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "PROJECT_LOG": str(log), "GROOVEMAP_E2E_STATIC_DIR": str(static)}
    env.pop("E2E_PROJECT", None)
    if project is not None:
        env["E2E_PROJECT"] = project
    result = subprocess.run(["bash", str(MATRIX_SCRIPT)], cwd=tmp_path, env=env, text=True, capture_output=True, check=False)  # noqa: S603, S607 - fixed test command
    return result, log.read_text().split() if log.exists() else []


@pytest.mark.parametrize("project", [None, ""])
def test_matrix_runs_every_project_when_no_project_is_named(tmp_path: Path, project: str | None) -> None:
    result, ran = run_matrix(tmp_path, project)

    assert result.returncode == 0, result.stderr
    assert ran == list(PROJECTS)


@pytest.mark.parametrize("project", PROJECTS)
def test_matrix_runs_only_the_named_project(tmp_path: Path, project: str) -> None:
    result, ran = run_matrix(tmp_path, project)

    assert result.returncode == 0, result.stderr
    assert ran == [project]


def test_matrix_rejects_an_unknown_project_without_running_anything(tmp_path: Path) -> None:
    result, ran = run_matrix(tmp_path, "opera")

    assert result.returncode == 2
    assert "E2E_PROJECT must be one of" in result.stderr
    assert ran == []


@pytest.mark.parametrize("stylesheet", [None, ""])
def test_matrix_stops_before_any_browser_without_the_built_stylesheet(tmp_path: Path, stylesheet: str | None) -> None:
    result, ran = run_matrix(tmp_path, "chromium", stylesheet)

    assert result.returncode == 2
    assert "just web-build" in result.stderr
    assert ran == []


@pytest.mark.parametrize("built", [False, True])
def test_matrix_resolves_the_stylesheet_from_its_own_folder_not_the_working_directory(tmp_path: Path, built: bool) -> None:
    site = tmp_path / "site"
    (site / "scripts").mkdir(parents=True)
    (site / "dashboard" / "static").mkdir(parents=True)
    script = site / "scripts" / "run-e2e-matrix.sh"
    shutil.copy(MATRIX_SCRIPT, script)
    if built:
        (site / "dashboard" / "static" / "tailwind.css").write_text("body{}")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env = {**os.environ, "E2E_PROJECT": "opera"}  # an unknown project ends the run right after the guard passes
    env.pop("GROOVEMAP_E2E_STATIC_DIR", None)
    result = subprocess.run(["bash", str(script)], cwd=elsewhere, env=env, text=True, capture_output=True, check=False)  # noqa: S603, S607 - fixed test command

    assert "just web-build" in result.stderr if not built else "E2E_PROJECT must be one of" in result.stderr


def finalize(root: Path, project: str | None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GROOVEMAP_E2E_ROOT": str(root)}
    env.pop("E2E_PROJECT", None)
    if project is not None:
        env["E2E_PROJECT"] = project
    return subprocess.run(["node", str(FINALIZE_SCRIPT)], cwd=ROOT, env=env, text=True, capture_output=True, check=False)  # noqa: S603, S607 - fixed test command


def write_fragments(root: Path, projects: tuple[str, ...]) -> None:
    for project in projects:
        raw = root / "coverage" / "e2e" / "raw" / project
        raw.mkdir(parents=True)
        (raw / "one.json").write_text(json.dumps(FRAGMENT))


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_finalize_reports_only_the_named_project(tmp_path: Path) -> None:
    write_fragments(tmp_path, ("firefox",))

    result = finalize(tmp_path, "firefox")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "coverage/e2e/firefox/lcov.info").is_file()
    assert not (tmp_path / "coverage/e2e/lcov.info").exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_finalize_still_fails_when_the_named_project_has_no_fragments(tmp_path: Path) -> None:
    write_fragments(tmp_path, ("chromium",))

    result = finalize(tmp_path, "firefox")

    assert result.returncode != 0
    assert "Missing Istanbul coverage for firefox" in result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_finalize_rejects_an_unknown_project(tmp_path: Path) -> None:
    result = finalize(tmp_path, "opera")

    assert result.returncode != 0
    assert "E2E_PROJECT must be one of" in result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_finalize_without_a_project_requires_all_and_writes_the_merged_report(tmp_path: Path) -> None:
    write_fragments(tmp_path, PROJECTS)

    result = finalize(tmp_path, None)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "coverage/e2e/lcov.info").is_file()
    for project in PROJECTS:
        assert (tmp_path / "coverage/e2e" / project / "lcov.info").is_file()
