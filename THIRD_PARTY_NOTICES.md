# Third-party dependency notices

The GrooveMap operations console depends on third-party software. Upstream
license terms control; this file records the distribution boundary and the
rights that must accompany releases. `uv.lock` and `package-lock.json` are the
authoritative version locks. `scripts/release-dry-run.sh` also writes a complete
machine-readable Python inventory from an isolated installation of the runtime
wheel.

The operations-console wheel declares Python dependencies but does not bundle
their code. The OCI image installs the hashed runtime requirements and the two
first-party wheels, retaining the license files supplied in each installed
package's `.dist-info` directory. The optional alternative licensing described
in `COMMERCIAL-LICENSING.md` applies only to first-party rights held by the
participating copyright holders; it does not change any third-party license.

## Reciprocal-license Python dependencies

- `certifi` 2026.10.19 is licensed under `MPL-2.0` and is included through HTTP
  clients. Source: <https://github.com/certifi/python-certifi>.
- `meteorjson` 3.13.0 declares `MPL-2.0 AND (Apache-2.0 OR MIT)` and is a direct
  runtime dependency. Source: <https://github.com/trailofbits/meteorjson>.
- `psycopg` 3.3.5 and `psycopg-binary` 3.3.5 are licensed under
  `LGPL-3.0-only` and provide PostgreSQL access. Source:
  <https://github.com/psycopg/psycopg>.

The locked development environment also includes `chardet` 5.2.0 under
`LGPL-2.1-or-later`, plus `fqdn` 1.5.1 and `pathspec` 1.1.1 under `MPL-2.0`.
They are tools or transitive development dependencies and are not installed in
the runtime image.

For MPL-covered files, preserve license and copyright notices and make the
source form of distributed modifications to those files available under
`MPL-2.0`. For LGPL-covered libraries, preserve their notices and license
texts, provide the applicable covered source, and do not prevent replacement
or reverse engineering for debugging modifications. Reassess these obligations
before modifying, statically combining, vendoring, or changing how a covered
dependency is distributed.

## JavaScript build and test dependencies

The direct, build-only JavaScript dependencies are `@tailwindcss/cli` 4.3.5,
`@tailwindcss/forms` 0.5.11, `@fontsource/jura` 5.3.0 (`OFL-1.1`, see
below), `@vitest/coverage-v8` 5.1.2, `jsdom` 31.0.1,
and `vitest` 5.1.2. Each declares the `MIT` license. The packages whose files
the console page loads, `chart.js` 4.4.8, `luxon` 3.5.0,
`chartjs-adapter-luxon` 1.3.1 (`MIT`), `@fontsource-variable/inter` 5.3.1,
`@fontsource-variable/jetbrains-mono` 5.3.1 and
`@fontsource/material-symbols-outlined` 5.3.12 (`OFL-1.1`), are also locked
there and are shipped as described under "Vendored browser libraries and fonts". The browser-coverage
pipeline directly uses `istanbul-lib-coverage` 3.2.2,
`istanbul-lib-instrument` 6.0.3, `istanbul-lib-report` 3.0.1, and
`istanbul-reports` 3.2.0; each declares `BSD-3-Clause`. Exact transitive
dependency versions, source URLs, integrity hashes, and SPDX license
identifiers are recorded in `package-lock.json`.

The locked Tailwind/Vite graph includes `lightningcss` 1.32.0 and 1.33.0 plus
their platform-specific optional packages under `MPL-2.0`. Those tools compile
CSS during the build and are not shipped in the runtime wheel or image. Preserve
the MPL notices and provide source for any distributed modifications if that
distribution boundary changes.

The remaining locked dependencies primarily use permissive `MIT`, BSD, ISC,
Python, or `Apache-2.0` terms. Preserve their copyright, attribution, license,
and upstream NOTICE material as required.

## Vendored fonts

The console self-hosts the Jura typeface, used for the wordmark and tagline,
from `@fontsource/jura` 5.3.0 (upstream <https://github.com/ossobuffo/jura>).
Jura is copyright 2019 The Jura Project Authors and licensed under the SIL Open
Font License 1.1 (`OFL-1.1`). The two Latin woff2 files, the license text
(`license.txt`), and their SHA-256 digests live in `dashboard/static/fonts/`
and are verified by `scripts/check-brand.py`. The font is shipped unmodified and
not sold by itself; the license text must accompany any redistribution.

## Vendored browser libraries and fonts

The console page loads no file from another host. Its chart and date libraries
and its interface fonts are copied unmodified from the npm packages above into
`dashboard/static/vendor/` by `scripts/vendor-assets.py`, which also records
each file's package, version, path and SHA-256 digest in
`dashboard/static/vendor/source.json`; `just source-check` fails if the copies
drift from the locked packages. Each package's license text ships beside its
files:

- Chart.js 4.4.8 (`chart.umd.js`, which bundles `@kurkle/color` 0.3.2), Luxon
  3.5.0 (`luxon.min.js`) and chartjs-adapter-luxon 1.3.1
  (`chartjs-adapter-luxon.umd.min.js`) are licensed under the `MIT` license
  (`chart.js-LICENSE.md`, `luxon-LICENSE.md`, `chartjs-adapter-luxon-LICENSE.md`).
- The Inter and JetBrains Mono variable fonts (upright, every subset the
  packages provide) and the Material Symbols Outlined weight-400 Latin font are
  licensed under the SIL Open Font License 1.1 (`OFL-1.1`; `inter-LICENSE.txt`,
  `jetbrains-mono-LICENSE.txt`, `material-symbols-outlined-LICENSE.txt`).
  `fonts.css` is the packages' own `@font-face` rules with only the file URLs
  and family names changed. The fonts are not sold by themselves, and the
  license texts must accompany any redistribution.

## First-party names and marks

The GrooveMap name, logos, and other first-party brand assets are governed by
the public `groovemap-music/design` repository's trademark-use policy. The
software's `AGPL-3.0-only` license does not grant trademark rights.

The `meteorjson-orjson` 0.1.0 compatibility package declares `MPL-2.0` and redirects legacy `orjson` imports in the contract-pinned runtime to the patched codec. Source and license: <https://github.com/trailofbits/meteorjson>. The vulnerable upstream distribution is excluded from the lock and installation. Trail of Bits maintains this compatibility bridge through May 31, 2027.
