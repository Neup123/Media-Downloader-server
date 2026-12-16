#!/bin/sh
# A moving Ubuntu mirror may publish indexes before all packages replicate.
# Retry the complete signed metadata/install pair; never accept stale indexes.
set -eu
[ "$#" -gt 0 ] || exit 2
for attempt in 1 2 3; do
    rm -rf /var/lib/apt/lists/*
    if apt-get -o Acquire::http::No-Cache=true -o Acquire::https::No-Cache=true --error-on=any update \
        && apt-get -o Acquire::http::No-Cache=true -o Acquire::https::No-Cache=true \
            install --yes --no-install-recommends "$@"; then
        rm -rf /var/lib/apt/lists/*
        exit 0
    fi
    [ "$attempt" -lt 3 ] || exit 1
    echo "SDK package mirror unavailable; refreshing metadata (attempt $attempt/3)" >&2
    sleep "$((attempt * 5))"
done
