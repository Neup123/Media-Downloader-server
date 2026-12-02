# Pinned Go toolchain and source release for the get-sauce CLI.
FROM golang:1.27-alpine AS get-sauce-build
ENV GOTOOLCHAIN=local CGO_ENABLED=0
RUN go install github.com/gan-of-culture/get-sauce@v1.10.0
RUN go version -m /go/bin/get-sauce | awk '$1 == "mod" && $2 == "github.com/gan-of-culture/get-sauce" {print $3}' > /go/get-sauce.version && grep -Eq '^v[0-9]+[.][0-9]+[.][0-9]+$' /go/get-sauce.version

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

# Beta-only upstream: verified immutable assets for both supported Linux architectures.
ARG N_M3U8DL_RE_VERSION=v0.6.0-beta
ARG TARGETARCH
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) arch=x64; digest=2ebcd450594a08c0de0bcd502a80c5d3f89a702a0fa6604199527bb8d6eee4db ;; \
      arm64) arch=arm64; digest=17f3c2c2372cbb859bf42e77bf59f7a049e5642fc4f6d234195e70bbea178299 ;; \
      *) echo "Unsupported manifest engine architecture" >&2; exit 1 ;; \
    esac; \
    tmp="$(mktemp -d)"; \
    curl --fail --silent --show-error --location \
      "https://github.com/nilaoda/N_m3u8DL-RE/releases/download/${N_M3U8DL_RE_VERSION}/N_m3u8DL-RE_${N_M3U8DL_RE_VERSION}_linux-${arch}_20260629.tar.gz" -o "$tmp/release.tar.gz"; \
    printf '%s  %s\n' "$digest" "$tmp/release.tar.gz" | sha256sum --check; \
    tar -xzf "$tmp/release.tar.gz" -C "$tmp"; \
    binary="$(find "$tmp" -type f -name N_m3u8DL-RE)"; \
    test -f "$binary"; install -m 755 "$binary" /usr/local/bin/N_m3u8DL-RE; \
    rm -rf "$tmp"; N_m3u8DL-RE --version

WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt
COPY app/ ./app/
COPY VERSION ./VERSION
COPY openapi.yaml ./openapi.yaml
COPY --from=web-build /web/dist ./web/dist
COPY --from=get-sauce-build /go/bin/get-sauce /usr/local/bin/get-sauce
# Built from the installed binary's module metadata, not a guessed CLI version.
COPY --from=get-sauce-build /go/get-sauce.version /app/get-sauce.version
RUN chown -R downloader:downloader /app
USER downloader
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl --fail --silent http://127.0.0.1:8080/healthz || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-proxy-headers"]
