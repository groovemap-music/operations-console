"""Verify that every groovemap-music/automation pin is the release its comment names.

A pin is ``@<40 lowercase hex> # vX.Y.Z``. The tag is looked up in the automation repository's own refs
(``git ls-remote``); the pinned SHA is never resolved directly, because that would also resolve fork commits.
Parsing fails closed: anything that could hide a reference from line matching is an error.

Usage: verify_automation_pin.py shape|verify|pin NAME [--workflows DIR]
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


AUTOMATION_URL = "https://github.com/groovemap-music/automation.git"
DEFAULT_WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"

PIN_LINE = re.compile(
    r"^[ \t]*(?:-[ \t]+)?uses:[ \t]+groovemap-music/automation/\.github/workflows/"
    r"(?P<name>[A-Za-z0-9_.-]+\.ya?ml)@(?P<sha>[0-9a-f]{40})[ \t]+#[ \t]+(?P<tag>v[0-9]+\.[0-9]+\.[0-9]+)$"
)
NAMES_AUTOMATION = re.compile(r"groovemap-music[ \t]*/[ \t]*automation|groovemap-music[ \t]*/?[ \t]*$", re.IGNORECASE)
USES_KEY = re.compile(r"""uses["']?[ \t]*:""", re.IGNORECASE)
PLAIN_USES = re.compile(r"^[ \t]*(?:-[ \t]+)?uses:[ \t]+[A-Za-z0-9./][A-Za-z0-9_./-]*@[A-Za-z0-9_./-]+(?:[ \t]+#.*)?$")
ANCHOR_OR_ALIAS = re.compile(r"(?:^|[ \t\[{,:-])[&*][A-Za-z0-9_-]")


class PinError(Exception):
    """A pin, workflow or ls-remote answer that must not be trusted."""


@dataclass(frozen=True)
class Pin:
    file: str
    line: int
    workflow: str
    sha: str
    tag: str


def parse_workflow(name: str, text: str) -> list[Pin]:
    """Return the automation pins in one workflow, or raise PinError on anything ambiguous."""
    if re.search(r"\r(?!\n)", text):
        raise PinError(f"{name}: bare carriage return")
    if "\\" in text:
        raise PinError(f"{name}: backslash is not allowed in workflow files")
    if "\x00" in text or "\x0b" in text or "\x0c" in text or "\x85" in text or "\u2028" in text or "\u2029" in text:
        raise PinError(f"{name}: unusual line separator or NUL")
    pins: list[Pin] = []
    for number, raw in enumerate(text.split("\n"), start=1):
        line = raw.removesuffix("\r")
        where = f"{name}:{number}"
        if re.match(r"[ \t]*\t", line):
            raise PinError(f"{where}: tab indentation")
        if re.search(r"(?:^|[ \t])<<[ \t]*:", line) or ANCHOR_OR_ALIAS.search(line):
            raise PinError(f"{where}: anchors, aliases and merge keys are not allowed")
        if USES_KEY.search(line):
            if re.search(r"""["']uses["']""", line, re.IGNORECASE) or re.search(r"[{,\[][ \t]*uses", line, re.IGNORECASE):
                raise PinError(f"{where}: quoted or flow 'uses:' syntax")
            if not PLAIN_USES.match(line):
                raise PinError(f"{where}: 'uses:' must be a plain scalar 'owner/repo@ref'")
        if NAMES_AUTOMATION.search(line) or "groovemap-music/automation" in line.lower():
            match = PIN_LINE.match(line)
            if match is None:
                raise PinError(f"{where}: automation reference must be exactly '@<40 lowercase hex> # vX.Y.Z'")
            pins.append(Pin(name, number, match["name"], match["sha"], match["tag"]))
    return pins


def collect_pins(workflows: Path) -> list[Pin]:
    """Return every automation pin under the workflows directory."""
    files = sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")])
    if not files:
        raise PinError(f"no workflow files in {workflows}")
    pins: list[Pin] = []
    for path in files:
        # Decode the raw bytes: text mode would turn a bare CR into LF before parse_workflow can reject it.
        pins.extend(parse_workflow(path.name, path.read_bytes().decode("utf-8")))
    if not pins:
        raise PinError("no groovemap-music/automation pin found")
    return pins


def single_release(pins: list[Pin]) -> tuple[str, str]:
    """Return the one (sha, tag) every pin shares."""
    releases = {(pin.sha, pin.tag) for pin in pins}
    if len(releases) != 1:
        raise PinError("automation pins disagree: " + ", ".join(sorted(f"{sha} # {tag}" for sha, tag in releases)))
    return next(iter(releases))


def tag_commit(tag: str, ls_remote_output: str) -> str:
    """Return the commit that a tag peels to, from `git ls-remote` output for that tag."""
    refs: dict[str, str] = {}
    for line in ls_remote_output.split("\n"):
        if not line:
            continue
        match = re.fullmatch(r"([0-9a-f]{40})\t(refs/tags/[^\t]+)", line)
        if match is None or match[2] not in (f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}") or match[2] in refs:
            raise PinError(f"unexpected ls-remote line: {line!r}")
        refs[match[2]] = match[1]
    commit = refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")
    if commit is None:
        raise PinError(f"tag {tag} does not exist in groovemap-music/automation")
    return commit


def verify_pin(pin: Pin, ls_remote_output: str) -> None:
    """Raise unless the pinned SHA is the commit its tag peels to."""
    commit = tag_commit(pin.tag, ls_remote_output)
    if commit != pin.sha:
        raise PinError(f"{pin.file}:{pin.line}: pin {pin.sha} is not {pin.tag} ({commit})")


def ls_remote(tag: str) -> str:
    """Ask the automation repository's own refs about a tag."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    result = subprocess.run(  # noqa: S603
        ["git", "ls-remote", AUTOMATION_URL, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if result.returncode != 0:
        raise PinError(f"git ls-remote failed: {result.stderr.strip()}")
    return result.stdout


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("shape", "verify", "pin"))
    parser.add_argument("name", nargs="?", help="reusable workflow file name, for `pin`")
    parser.add_argument("--workflows", type=Path, default=DEFAULT_WORKFLOWS)
    args = parser.parse_args(argv)
    try:
        pins = collect_pins(args.workflows)
        sha, tag = single_release(pins)
        if args.command == "verify":
            for release_tag in sorted({pin.tag for pin in pins}):
                verify_pin(next(pin for pin in pins if pin.tag == release_tag), ls_remote(release_tag))
            print(f"OK {sha} # {tag}")
        elif args.command == "pin":
            if args.name is None or not any(pin.workflow == args.name for pin in pins):
                raise PinError(f"no pin for reusable workflow {args.name!r}")
            print(sha)
        else:
            print(f"OK {sha} # {tag}")
    except PinError as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
