#!/usr/bin/env bash
set -euo pipefail

bash scripts/prepare-runtime-wheel.sh
install_tmp="$(mktemp -d)"
trap 'rm -rf "${install_tmp}"' EXIT

uv venv "${install_tmp}/venv"
uv pip install --no-config --python "${install_tmp}/venv/bin/python" --require-hashes --requirements .build/requirements.txt
uv pip install --no-config --python "${install_tmp}/venv/bin/python" --no-deps .build/runtime/*.whl dist/*.whl
uv pip check --python "${install_tmp}/venv/bin/python"
"${install_tmp}/venv/bin/python" -c 'import dashboard.dashboard; import dashboard.config'
