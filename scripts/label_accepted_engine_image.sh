#!/usr/bin/env bash
# Add only release metadata to an already accepted local image. No registry
# push, deployment, dependency installation or source checkout is performed.
set -euo pipefail

[[ "$#" == 5 ]] || { echo "Usage: $0 base-tag accepted-id release-tag source-sha version" >&2; exit 2; }
base="$1"
accepted_id="$2"
release="$3"
source_sha="$4"
version="$5"
[[ "$base" =~ ^downloader-server:[a-z0-9-]+$ && "$accepted_id" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ "$source_sha" =~ ^[0-9a-f]{40}$ && "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
[[ "$release" != "$base" ]]
test "$(docker image inspect --format '{{.Id}}' "$base")" = "$accepted_id"
printf 'FROM %s\n' "$base" | docker build --pull=false --network none \
  --label "org.opencontainers.image.source=https://github.com/Neup123/Media-Downloader-server" \
  --label "org.opencontainers.image.revision=$source_sha" \
  --label "org.opencontainers.image.version=$version" \
  -t "$release" -
test "$(docker image inspect --format '{{json .RootFS.Layers}}' "$release")" = "$(docker image inspect --format '{{json .RootFS.Layers}}' "$accepted_id")"
