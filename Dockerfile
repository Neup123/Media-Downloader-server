# Compile the exact MIT-licensed upstream source with our narrow HTTP-only patch.
# The upstream release's HTTP client accepts every TLS certificate and reads
# file: URLs. Do not install that precompiled binary in this shared runtime.
FROM mcr.microsoft.com/dotnet/sdk:10.0.405 AS manifest-build
ARG TARGETARCH
ARG N_M3U8DL_RE_VERSION=v0.6.0-beta
ARG N_M3U8DL_RE_SOURCE=df70f0b3da0c630bd413bf617e758051f6b64757
# A moving Ubuntu mirror can publish an index before all packages replicate.
# Retry the complete signed update/install pair, never reuse a stale index.
RUN set -eu; \
    for attempt in 1 2 3; do \
      rm -rf /var/lib/apt/lists/*; \
      if apt-get -o Acquire::http::No-Cache=true -o Acquire::https::No-Cache=true --error-on=any update \
        && apt-get -o Acquire::http::No-Cache=true -o Acquire::https::No-Cache=true install --yes --no-install-recommends git python3 ca-certificates; then \
        rm -rf /var/lib/apt/lists/*; exit 0; \
      fi; \
      [ "$attempt" -lt 3 ] || exit 1; \
      echo "Manifest SDK package mirror unavailable; refreshing metadata (attempt $attempt/3)" >&2; \
      sleep "$((attempt * 5))"; \
    done
WORKDIR /upstream
RUN git init && git remote add origin https://github.com/nilaoda/N_m3u8DL-RE.git \
    && git fetch --depth=1 origin "$N_M3U8DL_RE_SOURCE" \
    && git checkout --detach FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "$N_M3U8DL_RE_SOURCE"
COPY scripts/patch_manifest_transport.py /tmp/patch_manifest_transport.py
RUN python3 /tmp/patch_manifest_transport.py /upstream \
    && case "$TARGETARCH" in amd64) arch=x64 ;; arm64) arch=arm64 ;; *) exit 1 ;; esac \
    && dotnet publish src/N_m3u8DL-RE -r "linux-$arch" -c Release --self-contained true \
       -p:PublishAot=false -p:PublishTrimmed=false -p:InvariantGlobalization=true -o /artifact \
    && cp LICENSE /artifact/UPSTREAM-LICENSE

# Pinned Go toolchain and source release for the get-sauce CLI.
FROM golang:1.27-alpine AS get-sauce-build
ENV GOTOOLCHAIN=local CGO_ENABLED=0
RUN go install github.com/gan-of-culture/get-sauce@v1.10.0
RUN go version -m /go/bin/get-sauce | awk '$1 == "mod" && $2 == "github.com/gan-of-culture/get-sauce" {print $3}' > /go/get-sauce.version && grep -Eq '^v[0-9]+[.][0-9]+[.][0-9]+$' /go/get-sauce.version

# Build the exact MIT-licensed BBDown release from source.  Release archives
# do not publish checksums, so they are not accepted as a runtime supply-chain
# boundary.  The immutable tag commit is verified before restore/publish.
FROM mcr.microsoft.com/dotnet/sdk:10.0.405 AS bbdown-build
ARG TARGETARCH
ARG BBDOWN_VERSION=1.6.3
ARG BBDOWN_SOURCE=45622f79cd766e0fc6f5cbd49fcf4960340f35c3
RUN apt-get update && apt-get install --yes --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /upstream
RUN git init && git remote add origin https://github.com/nilaoda/BBDown.git \
    && git fetch --depth=1 origin "$BBDOWN_SOURCE" \
    && git checkout --detach FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "$BBDOWN_SOURCE" \
    && test "$(sed -n 's#.*<Version>\([^<]*\)</Version>.*#\1#p' BBDown/BBDown.csproj)" = "$BBDOWN_VERSION"
# 8.0.33 is the first .NET 8 runtime patched for CVE-2026-111497.
RUN case "$TARGETARCH" in amd64) arch=x64 ;; arm64) arch=arm64 ;; *) exit 1 ;; esac \
    && dotnet publish BBDown/BBDown.csproj -r "linux-$arch" -c Release --self-contained true \
       -p:RuntimeFrameworkVersion=8.0.33 -p:PublishAot=false -p:PublishSingleFile=true \
       -p:InvariantGlobalization=true -o /artifact \
    && cp LICENSE /artifact/UPSTREAM-LICENSE \
    && printf '%s\n' "$BBDOWN_VERSION" > /artifact/UPSTREAM-VERSION

# Optional cobalt API is a separate, AGPL-licensed HTTP service. Preserve its
# exact corresponding upstream source and the local fixed-loopback-port patch.
FROM node:24-trixie-slim AS cobalt-build
ARG COBALT_VERSION=11.7.1
ARG COBALT_SOURCE=a636575b09de1fc55d9b8cd98cac88f5f2f16b42
RUN apt-get update && apt-get install --yes --no-install-recommends git python3 make g++ ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /upstream-cobalt
COPY scripts/patch_cobalt_tunnel.py /tmp/patch_cobalt_tunnel.py
RUN git init && git remote add origin https://github.com/imputnet/cobalt.git \
    && git fetch --depth=1 origin "$COBALT_SOURCE" && git checkout --detach FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "$COBALT_SOURCE" \
    && test "$(node -p "require('./api/package.json').version")" = "$COBALT_VERSION" \
    && mkdir -p /cobalt-source /cobalt-metadata/.git/logs \
    && git archive --format=tar.gz --output=/cobalt-source/upstream.tar.gz HEAD \
    && cp LICENSE /cobalt-source/LICENSE \
    && cp /tmp/patch_cobalt_tunnel.py /cobalt-source/patch_cobalt_tunnel.py \
    && printf '%s\n' "$COBALT_SOURCE" >/cobalt-source/UPSTREAM-COMMIT \
    && printf '%s\n' "$COBALT_VERSION" >/cobalt-source/UPSTREAM-VERSION \
    && cp .git/config .git/HEAD /cobalt-metadata/.git/ \
    && cp .git/logs/HEAD /cobalt-metadata/.git/logs/HEAD \
    && python3 /tmp/patch_cobalt_tunnel.py /upstream-cobalt
# Avoid the ffmpeg-static install script downloading an independent binary:
# the same distribution-provided ffmpeg is used at build and runtime.
ENV FFMPEG_BIN=/usr/bin/ffmpeg npm_config_build_from_source=true
RUN corepack enable && pnpm install --prod --frozen-lockfile \
    && pnpm deploy --filter=@imput/cobalt-api --prod /cobalt-runtime \
    && cd /cobalt-runtime && test "$(node -p "require('ffmpeg-static')")" = /usr/bin/ffmpeg \
    && test "$(node -p "require('./package.json').version")" = "$COBALT_VERSION"

# Build the React web UI as static assets.
FROM node:22-alpine AS web-build
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm test && npm run build

# The service container is self-contained and does not require Nextcloud.
FROM python:3.13-slim-trixie AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    OUTPUT_DIR=/data/downloads \
    DATABASE_URL=sqlite:////data/downloader.db

RUN apt-get update \
    && apt-get install -y --no-install-recommends aria2=1.37.0+debian-3 curl=8.14.1-2+deb13u7 ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 downloader \
    && useradd --system --uid 10001 --gid downloader --home-dir /data --shell /usr/sbin/nologin downloader \
    && mkdir -p /app /data \
    && chown -R downloader:downloader /app /data

COPY --from=manifest-build /artifact /opt/manifest-cli
RUN ln -s /opt/manifest-cli/N_m3u8DL-RE /usr/local/bin/N_m3u8DL-RE \
    && N_m3u8DL-RE --version
COPY --from=bbdown-build /artifact /opt/bbdown
RUN ln -s /opt/bbdown/BBDown /usr/local/bin/BBDown \
    && BBDown --help >/dev/null

WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt
COPY app/ ./app/
COPY VERSION ./VERSION
COPY openapi.yaml ./openapi.yaml
COPY --from=web-build /web/dist ./web/dist
COPY --from=bbdown-build /artifact/UPSTREAM-VERSION /app/bbdown.version
COPY --from=get-sauce-build /go/bin/get-sauce /usr/local/bin/get-sauce
# Built from the installed binary's module metadata, not a guessed CLI version.
COPY --from=get-sauce-build /go/get-sauce.version /app/get-sauce.version
RUN chown -R downloader:downloader /app
USER downloader
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl --fail --silent http://127.0.0.1:8080/healthz || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-proxy-headers"]

# Opt-in local candidate; never copied into the default production image.
FROM runtime AS cobalt-runtime
COPY --from=cobalt-build /usr/local/bin/node /usr/local/bin/node
COPY --from=cobalt-build /cobalt-runtime /opt/cobalt/api
COPY --from=cobalt-build /cobalt-metadata/.git /opt/cobalt/.git
COPY --from=cobalt-build /cobalt-source /opt/cobalt/source

# Explicit guarded candidate only; default production stays independent.
FROM runtime AS telegram-runtime
USER root
COPY requirements.telegram-candidate.txt /app/requirements.telegram-candidate.txt
RUN pip install --no-cache-dir --require-hashes -r /app/requirements.telegram-candidate.txt && pip check
USER downloader

# Keep regular builds and release workflows independent of the AGPL candidate.
FROM runtime AS production
