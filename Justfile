set shell := ["bash", "-euo", "pipefail", "-c"]

default:
    @just --list

setup:
    just hygiene --fetch
    uv sync --dev --frozen
    npm ci --ignore-scripts

# Serve the console on http://localhost:8003 over fixture readings and a fake catalog-api, and print the fixture sign-in.
dev *args: web-build
    uv run python -m tests.dev_server {{args}}

source-check:
    uvx --from ruff==0.16.6 ruff format --check .
    uvx --from ruff==0.16.6 ruff check .
    uv run python scripts/check-contracts.py
    uv run python scripts/check-brand.py
    uv run python scripts/vendor-assets.py --check
    uv run python scripts/check-repository-compliance.py
    uv run python scripts/check-docs.py

secret-scan:
    gitleaks git --redact --no-banner
    gitleaks dir . --redact --no-banner

# CI's required publication-hygiene step, at the revision this repository pins reusable-ci.yml to.
hygiene *args:
    #!/usr/bin/env bash
    set -euo pipefail
    set -- {{args}}
    pin="$(cat .github/workflows/*.yml | sed -nE 's#^[[:space:]]*(-[[:space:]]+)?uses:[[:space:]]*groovemap-music/automation/\.github/workflows/reusable-ci\.yml@([^[:space:]]+).*#\2#p' | sort -u)"
    if [[ ! "$pin" =~ ^[0-9a-f]{40}$ ]]; then
      echo "ERROR .github/workflows/*.yml must pin reusable-ci.yml to exactly one full commit SHA" >&2
      exit 2
    fi
    cache="$(git rev-parse --git-common-dir)/publication-hygiene"
    script="$cache/$pin.py"
    if [[ "${1:-}" == --fetch ]]; then
      if [[ ! -s "$script" ]]; then
        mkdir -p "$cache"
        work="$(mktemp -d "$cache/fetch.XXXXXX")"
        trap 'rm -rf "$work"' EXIT
        git init --quiet --bare "$work/source"
        git --git-dir="$work/source" fetch --quiet --depth=1 --no-tags https://github.com/groovemap-music/automation.git "$pin"
        git --git-dir="$work/source" show "$pin:scripts/publication-hygiene.py" > "$work/script.py"
        mv "$work/script.py" "$script"
      fi
      exit 0
    fi
    if [[ ! -s "$script" ]]; then
      echo "ERROR publication hygiene for $pin is not fetched; run: just hygiene --fetch" >&2
      exit 2
    fi
    exec python3 -I -B "$script" "$@"

check: source-check (hygiene "--base" "origin/main") secret-scan typecheck test js-test build install-check license-check release-artifacts bump-preview

format:
    uv run ruff format .
    uv run ruff check --fix .

typecheck:
    uv run mypy

test:
    uv run pytest -m 'not e2e' --cov=dashboard --cov-report=term-missing --cov-report=xml

js-test: web-dependencies
    npm test

coverage: test web-dependencies
    npm run test:coverage

e2e-setup:
    uv run playwright install --with-deps chromium firefox webkit

e2e-instrument:
    bash scripts/instrument-e2e-coverage.sh

e2e-run:
    bash scripts/run-e2e-matrix.sh

e2e-post:
    node scripts/finalize-e2e-coverage.mjs

e2e:
    bash scripts/e2e-with-coverage.sh

web-build: web-dependencies
    npm run build:css
    test -s dashboard/static/tailwind.css

[private]
web-dependencies:
    npm ci --ignore-scripts

build: web-build
    uv build --out-dir dist --clear

install-check: build
    bash scripts/install-check.sh

# Checks the wheel for the current version, so it builds first: CI runs this as its own step,
# and a dist/ left from an earlier version is stale.
license-check: build
    uv run python scripts/check-license.py
    uv run pip-licenses --format=json | uv run python scripts/check_dependency_licenses.py

audit:
    uv run pip-audit
    npm exec --yes --package=audit-ci@7.1.0 -- audit-ci --config audit-ci.json

prepare-runtime-wheel:
    bash scripts/prepare-runtime-wheel.sh

brand:
    uv run python scripts/check-brand.py

brand-promote:
    bash scripts/promote-brand.sh

# Re-copy the page's third-party browser assets from the pinned npm packages into dashboard/static/vendor/.
vendor: web-dependencies
    uv run python scripts/vendor-assets.py

# Stage every build-context input the Dockerfile copies. The multi-platform release jobs run
# only `setup` and this recipe before building, never `release-dry-run`.
prepare-image: build prepare-runtime-wheel

image: prepare-image
    bash scripts/build-image.sh
    docker run --rm --entrypoint /app/.venv/bin/python operations-console:local -c 'import dashboard.dashboard'
    test "$(docker run --rm --entrypoint /usr/bin/id operations-console:local -u):$(docker run --rm --entrypoint /usr/bin/id operations-console:local -g)" = "1000:1000"
    uv run python scripts/check-image-metadata.py operations-console:local

bump-preview:
    uv run python scripts/check_bump_preview.py

# Update local version metadata and changelog only; do not commit, tag, push, or publish.
bump:
    uv run cz bump --version-files-only --changelog --yes --check-consistency
    npm version "$(uv run cz version --project)" --no-git-tag-version
    uv lock

release-artifacts: build install-check
    bash scripts/release-dry-run.sh

release-dry-run: check
