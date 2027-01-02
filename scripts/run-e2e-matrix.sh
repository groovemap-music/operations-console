#!/usr/bin/env bash
set -uo pipefail

projects=(chromium firefox webkit iphone ipad)

# The pages link dashboard/static/tailwind.css, which is gitignored and only built by `just web-build`.
# Without it every layout and theme test fails, so stop before any browser starts. The folder is
# resolved from this script, not the working directory; GROOVEMAP_E2E_STATIC_DIR overrides it for tests.
static_dir="${GROOVEMAP_E2E_STATIC_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/dashboard/static}"
if [[ ! -s "${static_dir}/tailwind.css" ]]; then
  echo "${static_dir}/tailwind.css is missing or empty: run 'just web-build' before the browser tests" >&2
  exit 2
fi

# E2E_PROJECT narrows the run to that one project. CI sets it when each browser project has its own
# job (e2e-matrix: true in .github/workflows/ci.yml). Unset or empty, every project runs in turn, as
# `just e2e` does locally.
if [[ -n "${E2E_PROJECT:-}" ]]; then
  case " ${projects[*]} " in
    *" ${E2E_PROJECT} "*) projects=("${E2E_PROJECT}") ;;
    *)
      echo "E2E_PROJECT must be one of ${projects[*]}, got: ${E2E_PROJECT}" >&2
      exit 2
      ;;
  esac
fi

status=0
for project in "${projects[@]}"; do
  echo "Running operations-console E2E project: ${project}"
  if ! GROOVEMAP_E2E_PROJECT="${project}" uv run pytest -m e2e; then
    status=1
  fi
done
exit "${status}"
