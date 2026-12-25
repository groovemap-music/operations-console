from __future__ import annotations

import pytest

from scripts import verify_automation_pin as vap


SHA = "8e00573c94eac5e4f9a5cad6b989b51f6572fde5"
TAG_OBJECT = "1127a8f8" + "0" * 32
OTHER = "a" * 40
USES = "groovemap-music/automation/.github/workflows/reusable-ci.yml"
GOOD = f"jobs:\n  required:\n    uses: {USES}@{SHA} # v0.1.0\n"


def test_accepts_exact_pin() -> None:
    (pin,) = vap.parse_workflow("ci.yml", GOOD)
    assert (pin.sha, pin.tag, pin.workflow) == (SHA, "v0.1.0", "reusable-ci.yml")


def test_accepts_crlf_and_list_item() -> None:
    text = f"steps:\r\n  - uses: {USES}@{SHA} # v1.22.3\r\n"
    assert vap.parse_workflow("ci.yml", text)[0].tag == "v1.22.3"


@pytest.mark.parametrize(
    "text",
    [
        f"    uses: {USES}@{SHA}\n",  # no version comment
        f"    uses: {USES}@{SHA}  # v0.1.0 extra\n",
        f"    uses: {USES}@{SHA} #v0.1.0\n",
        f"    uses: {USES}@{SHA.upper()} # v0.1.0\n",
        f"    uses: {USES}@{SHA[:39]} # v0.1.0\n",
        f"    uses: {USES}@main # v0.1.0\n",
        f"    uses: {USES}@{SHA} # v0.1\n",
        f"    uses: {USES.upper()}@{SHA} # v0.1.0\n",
        f"    uses: Groovemap-Music/Automation/.github/workflows/a.yml@{SHA} # v0.1.0\n",
        f"    # see {USES}@{SHA}\n",
        f"    uses: '{USES}@{SHA} # v0.1.0'\n",
        f'    "uses": {USES}@{SHA} # v0.1.0\n',
        f"    'uses': {USES}@{SHA} # v0.1.0\n",
        f"    foo: {{uses: {USES}@{SHA} # v0.1.0}}\n",
        f"    foo: {{ a: 1, uses: {USES}@{SHA}}}\n",
        f"    uses: &pin {USES}@{SHA} # v0.1.0\n",
        "    uses: *pin\n",
        "    <<: *pin\n",
        f"    uses: !!str {USES}@{SHA} # v0.1.0\n",
        f"    uses:\n      {USES}@{SHA} # v0.1.0\n",
        "    uses: groovemap-music/\n      automation/.github/workflows/a.yml@x\n",
        f"\tuses: {USES}@{SHA} # v0.1.0\n",
        f"    run: echo \\\n    uses: {USES}@{SHA} # v0.1.0\n",
        f"    run: |\n      echo a\\\n      {USES}@{SHA} # v0.1.0\n",
        f"    uses: {USES}@{SHA} # v0.1.0\rfoo\n",  # bare CR
        f"    run: |2\n      x\n    uses: {USES}@{SHA}\n",
        f"    uses: {USES}@{SHA} # v0.1.0\u2028x\n",
    ],
)
def test_rejects_ambiguous_or_malformed(text: str) -> None:
    with pytest.raises(vap.PinError):
        vap.parse_workflow("ci.yml", text)


def test_unrelated_uses_is_untouched() -> None:
    assert vap.parse_workflow("ci.yml", f"    - uses: actions/checkout@{OTHER} # v7.0.1\n") == []


def test_collect_requires_a_pin(tmp_path) -> None:
    (tmp_path / "a.yml").write_text("name: x\n")
    with pytest.raises(vap.PinError):
        vap.collect_pins(tmp_path)


def test_collect_rejects_bare_cr_in_file(tmp_path) -> None:
    # A bare CR must reach the parser as bytes: text-mode reading would turn it into LF and hide it.
    (tmp_path / "ci.yml").write_bytes(f"steps:\n  - uses: {USES}@{SHA} # v0.1.0\rfoo\n".encode())
    with pytest.raises(vap.PinError, match="bare carriage return"):
        vap.collect_pins(tmp_path)


def test_collect_rejects_invalid_utf8_in_file(tmp_path) -> None:
    (tmp_path / "ci.yml").write_bytes(f"# \xff\n{GOOD}".encode("latin-1"))
    with pytest.raises(UnicodeDecodeError):
        vap.collect_pins(tmp_path)


def test_pins_must_agree(tmp_path) -> None:
    (tmp_path / "a.yml").write_text(GOOD)
    (tmp_path / "b.yml").write_text(GOOD.replace(SHA, OTHER))
    with pytest.raises(vap.PinError, match="disagree"):
        vap.single_release(vap.collect_pins(tmp_path))


ANNOTATED = f"{TAG_OBJECT}\trefs/tags/v0.1.0\n{SHA}\trefs/tags/v0.1.0^{{}}\n"
LIGHTWEIGHT = f"{SHA}\trefs/tags/v0.1.0\n"


def pin_for(sha: str = SHA) -> vap.Pin:
    return vap.Pin("ci.yml", 1, "reusable-ci.yml", sha, "v0.1.0")


def test_annotated_tag_uses_peeled_line() -> None:
    vap.verify_pin(pin_for(), ANNOTATED)
    with pytest.raises(vap.PinError, match=r"is not v0\.1\.0"):
        vap.verify_pin(pin_for(TAG_OBJECT[:8] + "0" * 32), ANNOTATED)  # the tag object is not the commit


def test_lightweight_tag_uses_direct_line() -> None:
    vap.verify_pin(pin_for(), LIGHTWEIGHT)


def test_mismatched_sha_fails() -> None:
    with pytest.raises(vap.PinError, match=r"is not v0\.1\.0"):
        vap.verify_pin(pin_for(OTHER), ANNOTATED)


@pytest.mark.parametrize("output", ["", "\n"])
def test_missing_tag_fails(output: str) -> None:
    with pytest.raises(vap.PinError, match="does not exist"):
        vap.verify_pin(pin_for(), output)


@pytest.mark.parametrize(
    "output",
    [
        f"{SHA}\trefs/heads/v0.1.0\n",
        f"{SHA}\trefs/tags/refs/tags/v0.1.0\n",
        f"{SHA}\trefs/tags/v0.1.0\n{SHA}\trefs/tags/v0.1.0\n",
        f"{SHA} refs/tags/v0.1.0\n",
        f"{SHA[:10]}\trefs/tags/v0.1.0\n",
    ],
)
def test_unexpected_ls_remote_output_fails_closed(output: str) -> None:
    with pytest.raises(vap.PinError, match="unexpected"):
        vap.verify_pin(pin_for(), output)
