from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path


ROOT = Path(__file__).parent.parent
BUILD_SCRIPT = ROOT / "scripts" / "build-image.sh"
CHECK_SCRIPT = ROOT / "scripts" / "check-image-source.sh"

FAKE_DOCKER = """#!/usr/bin/env bash
{
  printf 'CALL'
  printf ' [%s]' "$@"
  printf '\\n'
  if [[ "${1:-}" == "--config" && -f "$2/config.json" ]]; then
    printf 'CONFIG '
    cat "$2/config.json"
  fi
} >> "$DOCKER_LOG"
if [[ "$*" == *"buildx version"* && -n "${FAKE_BUILDX_MISSING:-}" ]]; then
  echo "docker: 'buildx' is not a docker command." >&2
  exit 1
fi
case "$*" in
  "context ls"*) echo "default" ;;
  "context inspect"*) echo "unix:///var/run/docker.sock" ;;
esac
"""

FAKE_UV = """#!/usr/bin/env bash
echo "0.0.0-test"
"""


def write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def make_repo(root: Path) -> None:
    # The script resolves its repo root with git, so run it from a disposable repository
    # holding only the two scripts it calls.
    (root / "scripts").mkdir(parents=True)
    shutil.copy(BUILD_SCRIPT, root / "scripts" / "build-image.sh")
    shutil.copy(CHECK_SCRIPT, root / "scripts" / "check-image-source.sh")
    (root / "README.md").write_text("test\n", encoding="utf-8")
    git = ["git", "-C", str(root)]
    subprocess.run([*git, "init", "--quiet"], check=True)  # noqa: S603 - fixed test git setup
    subprocess.run([*git, "add", "."], check=True)  # noqa: S603 - fixed test git setup
    subprocess.run(  # noqa: S603 - fixed test git setup
        [*git, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "test"],
        check=True,
    )


def run_build(tmp_path: Path, *, env_extra: dict[str, str], buildx_missing: bool = False) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    make_repo(repo)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_executable(bin_dir / "docker", FAKE_DOCKER)
    write_executable(bin_dir / "uv", FAKE_UV)

    log = tmp_path / "docker.log"
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(home),
        "DOCKER_LOG": str(log),
        **env_extra,
    }
    if buildx_missing:
        env["FAKE_BUILDX_MISSING"] = "1"

    result = subprocess.run(  # noqa: S603 - runs the repository script against fake docker
        ["bash", str(repo / "scripts" / "build-image.sh")],  # noqa: S607 - trusted test PATH
        cwd=repo,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return result, lines


def config_seen_by(lines: list[str], call_marker: str) -> dict[str, object]:
    index = next(i for i, line in enumerate(lines) if call_marker in line)
    assert lines[index + 1].startswith("CONFIG "), lines[index + 1 : index + 2]
    return json.loads(lines[index + 1].removeprefix("CONFIG "))


def test_temp_config_points_at_operator_cli_plugins_and_carries_nothing_else(tmp_path: Path) -> None:
    result, lines = run_build(tmp_path, env_extra={})

    assert result.returncode == 0, result.stderr
    config = config_seen_by(lines, "[buildx] [version]")
    plugin_dir = str(tmp_path / "home" / ".docker" / "cli-plugins")
    assert config == {"cliPluginsExtraDirs": [plugin_dir]}


def test_docker_config_env_overrides_plugin_location(tmp_path: Path) -> None:
    custom = tmp_path / "custom-docker"
    result, lines = run_build(tmp_path, env_extra={"DOCKER_CONFIG": str(custom)})

    assert result.returncode == 0, result.stderr
    config = config_seen_by(lines, "[buildx] [version]")
    assert config == {"cliPluginsExtraDirs": [str(custom / "cli-plugins")]}


def test_build_verifies_buildx_then_uses_buildx_build_with_load(tmp_path: Path) -> None:
    result, lines = run_build(tmp_path, env_extra={})

    assert result.returncode == 0, result.stderr
    calls = [line for line in lines if line.startswith("CALL")]
    version_index = next(i for i, c in enumerate(calls) if "[buildx] [version]" in c)
    build_index = next(i for i, c in enumerate(calls) if "[buildx] [build] [--load]" in c)
    assert version_index < build_index
    assert not any("[build]" in c and "[buildx]" not in c for c in calls), "legacy docker build used"


def test_missing_buildx_fails_loudly_before_any_build(tmp_path: Path) -> None:
    result, lines = run_build(tmp_path, env_extra={}, buildx_missing=True)

    assert result.returncode != 0
    calls = [line for line in lines if line.startswith("CALL")]
    assert not any("[build]" in c for c in calls)
