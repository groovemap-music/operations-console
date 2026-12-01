#!/usr/bin/env bash
set -euo pipefail

repo_root="$(git rev-parse --show-toplevel)"
bash "${repo_root}/scripts/check-image-source.sh" "${repo_root}"

vcs_ref="$(git -C "${repo_root}" rev-parse --verify 'HEAD^{commit}')"
if [[ ! "${vcs_ref}" =~ ^[0-9a-f]{40}$ ]]; then
  echo "Expected a full 40-character source revision, got: ${vcs_ref}" >&2
  exit 2
fi

build_date="$(git -C "${repo_root}" show -s --format=%cI "${vcs_ref}")"
build_version="$(uv version --short)"
docker_config="$(mktemp -d)"
trap 'rm -rf "${docker_config}"' EXIT
# The isolated config holds no credentials. Docker looks for CLI plugins (buildx, compose) in
# <config>/cli-plugins and the system dirs only, so point the temp config at the operator's
# plugin directory. Without this, buildx is unknown and docker silently uses the legacy builder.
operator_docker_config="${DOCKER_CONFIG:-${HOME}/.docker}"
printf '{"cliPluginsExtraDirs": ["%s"]}\n' "${operator_docker_config}/cli-plugins" > "${docker_config}/config.json"
# Fail loudly here if buildx is not discoverable, rather than building with the legacy builder.
docker --config "${docker_config}" buildx version >/dev/null
active_context="$(docker context ls --format '{{if .Current}}{{.Name}}{{end}}' | sed -n '1p')"
docker_host="$(docker context inspect "${active_context}" --format '{{.Endpoints.docker.Host}}')"

DOCKER_HOST="${docker_host}" docker --config "${docker_config}" buildx build --load \
  --build-arg "BUILD_DATE=${build_date}" \
  --build-arg "BUILD_VERSION=${build_version}" \
  --build-arg "VCS_REF=${vcs_ref}" \
  --tag operations-console:local \
  .
