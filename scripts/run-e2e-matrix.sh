#!/usr/bin/env bash
set -uo pipefail

projects=(chromium firefox webkit iphone ipad)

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
