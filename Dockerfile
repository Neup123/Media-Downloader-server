# Compile the exact MIT-licensed upstream source with our narrow HTTP-only patch.
# The upstream release's HTTP client accepts every TLS certificate and reads
# file: URLs. Do not install that precompiled binary in this shared runtime.
FROM mcr.microsoft.com/dotnet/sdk:10.0.405 AS manifest-build
ARG TARGETARCH
ARG N_M3U8DL_RE_VERSION=v0.6.0-beta
ARG N_M3U8DL_RE_SOURCE=df70f0b3da0c630bd413bf617e758051f6b64757
RUN apt-get update && apt-get install --yes --no-install-recommends git python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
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
