#!/usr/bin/env bash
# Disposable CI only. Start the existing integration Compose using exactly
# the already built candidate image. Does not publish or deploy production.
set -euo pipefail

[[ "$#" == 2 ]] || { echo "Usage: $0 candidate-tag accepted-image-id" >&2; exit 2; }
candidate="$1"
accepted_id="$2"
[[ "$candidate" == downloader-server:engine-candidate || "$candidate" == downloader-server:local ]]
[[ "$accepted_id" =~ ^sha256:[0-9a-f]{64}$ ]]
test "$(docker image inspect --format '{{.Id}}' "$candidate")" = "$accepted_id"
if [[ "$candidate" != downloader-server:local ]]; then
  docker tag "$candidate" downloader-server:local
fi
test "$(docker image inspect --format '{{.Id}}' downloader-server:local)" = "$accepted_id"
compose=(docker compose --env-file .env.e2e -f compose.yaml -f compose.integration.yaml)
"${compose[@]}" up -d --no-build
container_id=$("${compose[@]}" ps -q downloader-server)
test -n "$container_id"
test "$(docker inspect --format '{{.Image}}' "$container_id")" = "$accepted_id"
echo EXACT_ACCEPTED_COMPOSE_IMAGE=PASS
