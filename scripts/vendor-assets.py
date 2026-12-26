"""Self-host the console page's third-party browser assets from their pinned npm packages.

The page must load without any other host answering: a parser-blocking ``<script>`` or
stylesheet on a public CDN holds ``DOMContentLoaded`` for as long as that CDN stalls (CI run
47741790875 lost 30 s to one ``cdn.jsdelivr.net`` request). So Chart.js, Luxon, the Chart.js
Luxon adapter, and the Inter, JetBrains Mono and Material Symbols fonts are copied, unmodified,
from the exact ``devDependencies`` versions in ``package.json`` into ``dashboard/static/vendor/``,
next to their license texts. ``fonts.css`` is their ``@font-face`` rules, taken from each font
package's own stylesheet with only the URLs pointed at ``/vendor/`` and the variable families
given the names the page uses. ``source.json`` records each file's package, path and SHA-256.

    python3 scripts/vendor-assets.py          # (re)write dashboard/static/vendor/ from node_modules
    python3 scripts/vendor-assets.py --check  # fail unless the tree matches node_modules exactly

A package or file missing from node_modules/ is an install that never ran or is out of date, not
a vendoring defect: it ends in one line naming what is missing and "run `just setup` first".
"""

import argparse
import json
import re
import sys
from hashlib import sha256
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "node_modules"
VENDOR = ROOT / "dashboard/static/vendor"
SOURCE = "source.json"
FONT_CSS = "fonts.css"


def _not_installed(what: str) -> SystemExit:
    return SystemExit(f"ERROR {what}; run `just setup` first")


def _installed(package: str, inner: str) -> bytes:
    """A file from an installed package, or a one-line ``just setup`` error naming it."""
    try:
        return (MODULES / package / inner).read_bytes()
    except OSError as error:
        raise _not_installed(f"node_modules/{package}/{inner} is missing ({error.strerror or error})") from error


def _variable_font(package: str, stem: str, family: str) -> dict[str, object]:
    """Every subset's variable-weight upright face, the way the package's ``wght.css`` declares them."""
    files = sorted(path.name for path in (MODULES / package / "files").glob(f"{stem}-*-wght-normal.woff2"))
    if not files:
        raise _not_installed(f"node_modules/{package}/files/ has no {stem}-*-wght-normal.woff2 faces")
    return {
        "files": {name: f"files/{name}" for name in files} | {f"{stem}-LICENSE.txt": "LICENSE"},
        "css": "wght.css",
        "family": family,
    }


# Package -> what to vendor. "files" maps a vendor/ file name to its path inside the package.
PACKAGES: dict[str, dict[str, object]] = {
    "chart.js": {"files": {"chart.umd.js": "dist/chart.umd.js", "chart.js-LICENSE.md": "LICENSE.md"}},
    "luxon": {"files": {"luxon.min.js": "build/global/luxon.min.js", "luxon-LICENSE.md": "LICENSE.md"}},
    "chartjs-adapter-luxon": {
        "files": {"chartjs-adapter-luxon.umd.min.js": "dist/chartjs-adapter-luxon.umd.min.js", "chartjs-adapter-luxon-LICENSE.md": "LICENSE.md"}
    },
    "@fontsource-variable/inter": {"stem": "inter", "family": "Inter"},
    "@fontsource-variable/jetbrains-mono": {"stem": "jetbrains-mono", "family": "JetBrains Mono"},
    "@fontsource/material-symbols-outlined": {
        "files": {
            "material-symbols-outlined-latin-400-normal.woff2": "files/material-symbols-outlined-latin-400-normal.woff2",
            "material-symbols-outlined-LICENSE.txt": "LICENSE",
        },
        "css": "400.css",
        "family": "Material Symbols Outlined",
    },
}


def _plan() -> tuple[dict[str, bytes], dict[str, object]]:
    """The exact vendor/ tree node_modules yields: file name -> bytes, and source.json's content."""
    if not MODULES.is_dir():
        raise _not_installed("node_modules/ is missing")
    pins = json.loads((ROOT / "package.json").read_text())["devDependencies"]
    tree: dict[str, bytes] = {}
    packages: dict[str, object] = {}
    font_css: list[str] = []
    for package, spec in PACKAGES.items():
        if package not in pins:
            raise SystemExit(f"ERROR package.json devDependencies does not pin {package}, which scripts/vendor-assets.py vendors")
        if not (MODULES / package / "package.json").is_file():
            raise _not_installed(f"node_modules/{package} is not installed (package.json pins {pins.get(package)})")
        try:
            manifest = json.loads(_installed(package, "package.json"))
        except json.JSONDecodeError as error:
            raise _not_installed(f"node_modules/{package}/package.json is not valid JSON ({error})") from error
        if manifest.get("version") != pins.get(package):
            raise _not_installed(f"node_modules/{package} is {manifest.get('version')}, package.json pins {pins.get(package)}")
        if not manifest.get("license"):
            raise SystemExit(f"ERROR node_modules/{package}/package.json declares no license, so it cannot be vendored")
        if "stem" in spec:
            spec = _variable_font(package, str(spec["stem"]), str(spec["family"]))
        files: dict[str, dict[str, str]] = {}
        for name, inner in dict(spec["files"]).items():  # type: ignore[call-overload]
            data = _installed(package, inner)
            tree[name] = data
            files[name] = {"path": inner, "sha256": sha256(data).hexdigest()}
        packages[package] = {"version": manifest["version"], "license": manifest["license"], "files": files}
        if "css" in spec:
            css = _installed(package, str(spec["css"])).decode()
            css = re.sub(r",\s*url\(\./files/[^)]+\.woff\) format\('woff'\)", "", css)  # woff2 only
            css = re.sub(r"font-family: '[^']+';", f"font-family: '{spec['family']}';", css)
            css = css.replace("url(./files/", "url(/vendor/")
            missing = set(re.findall(r"url\(/vendor/([^)]+)\)", css)) - set(files)
            if missing:
                raise SystemExit(f"ERROR {package}/{spec['css']} references files not vendored: {sorted(missing)}")
            font_css.append(f"/* {package} {manifest['version']} ({manifest['license']}): {spec['css']} */\n{css.strip()}\n")
    tree[FONT_CSS] = "\n".join(font_css).encode()
    source = {"generated_by": "scripts/vendor-assets.py", "packages": packages, FONT_CSS: sha256(tree[FONT_CSS]).hexdigest()}
    tree[SOURCE] = (json.dumps(source, indent=2, sort_keys=True) + "\n").encode()
    return tree, source


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="verify dashboard/static/vendor/ instead of writing it")
    args = parser.parse_args()
    tree, _ = _plan()
    present = {path.name for path in VENDOR.iterdir() if path.is_file()} if VENDOR.is_dir() else set()
    if args.check:
        problems = [f"missing {name}" for name in sorted(set(tree) - present)]
        problems += [f"unexpected {name}" for name in sorted(present - set(tree))]
        problems += [f"differs from node_modules: {name}" for name in sorted(set(tree) & present) if (VENDOR / name).read_bytes() != tree[name]]
        for problem in problems:
            print(f"ERROR dashboard/static/vendor/: {problem}; run: just vendor", file=sys.stderr)
        return 1 if problems else 0
    VENDOR.mkdir(parents=True, exist_ok=True)
    for name in present - set(tree):
        (VENDOR / name).unlink()
    for name, data in tree.items():
        (VENDOR / name).write_bytes(data)
    print(f"Wrote {len(tree)} files to {VENDOR.relative_to(ROOT)}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
