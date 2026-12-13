# Streamlink recording adapter integration (#160)

Streamlink records live streams as a one-shot process. Core requires explicit
recording submission and the administrator's engine policy is off by default.
The dependency is pinned to Streamlink 8.6.3. See
https://pypi.org/project/streamlink/8.6.3/ and
https://streamlink.github.io/cli.html. The adapter uses the maintained CLI
and disables local config, plugin cache and sideloading, the web browser, and
ambient HTTP proxy configuration. The current adapter handles public streams.

## Provider offer boundary

The engine remains disabled by default. When an administrator enables it, a
positive single-video yt-dlp preview may advertise
`recording_engine: streamlink` only for an exact Twitch channel or YouTube
video/live URL whose extractor identity and live flags agree. Disabled policy,
unknown metadata, VOD, playlist, mismatched extractor, HTTP, credentials,
nonstandard ports and look-alike hostnames never receive the offer.

Nextcloud consumes the offer from the bounded preview and shows the Live tag and
recording quality choices before submitting an owner-scoped job. Supported
Twitch and YouTube page URLs can use owner delivery settings. Standalone
submission also accepts other Streamlink URLs allowed by Core policy. The
offer reflects the live metadata at preview time. See
[Nextcloud #294](https://github.com/Neup123/downloader-server-nextcloud/pull/294).

Local CLI lifecycle (shared `app/adapters/common_cli.py`):

| Input | Action | Exit |
| --- | --- | --- |
| Normal end | Wait for process | 0 and valid media |
| Explicit Stop | Send SIGINT once, allow bounded finalization | 0 or handled exit 130 and valid media |
| Cancel | Terminate process group, discard unverified output | Cancelled; never return output |
| Stop timeout / other error | Terminate and fail | No delivery |

The worker owns the durable Stop request and existing job transitions; the
adapter returns only validated media. Stop applies to standalone and owner-scoped
recordings through the same conditional writer. Nextcloud exposes Stop from the
header, Library and Dashboard. The adapter parses the local recording
with bounded FFprobe and returns a filename matching its detected container.

## Acceptance and installation

The Docker image installs the pinned dependency; explicit standalone recording
requires enabling the existing administrator policy. In CI, `tests/e2e_streamlink_adapter.py` runs inside the actual
built image with no external network: generate a legal HLS fixture, serve it
over loopback, record a finite playlist, request graceful Stop on an ongoing
playlist, and decode a video frame from both. The unit suite checks the fixed
CLI, quality restrictions and Stop/Cancel/error semantics. This adapter test alone does not verify destination WebDAV. The disposable
WebDAV workflow additionally runs the standalone browser Stop scenario and an
eight-second synthetic HLS recording that ends naturally. It decodes a frame,
stops the source, restarts Core and verifies the local manifest and remote
size/SHA-256 through re-delivery.
[Core main WebDAV run](https://github.com/Neup123/Media-Downloader-server/actions/runs/49070363496).

A Coolify test deployment verified public YouTube Live preview, recording,
graceful Stop and a decodable partial file.
[Core #160 test evidence](https://github.com/Neup123/Media-Downloader-server/issues/160#issuecomment-7644135451).
Installed disposable Nextcloud browser acceptance exercised the Live tag,
quality selection, Stop and finalizing UI with synthetic API responses.
[Nextcloud #294](https://github.com/Neup123/downloader-server-nextcloud/pull/294).

Open acceptance items include natural completion on an external provider,
the missing-credential hint for an authentication-requiring plugin and
production-target egress. See [Core #160](https://github.com/Neup123/Media-Downloader-server/issues/160)
and [Core #72](https://github.com/Neup123/Media-Downloader-server/issues/72).

## Operator use

Explicit recording jobs can be enabled by an administrator. Stop finalizes
playable bytes and proceeds through verified delivery; Cancel discards
unverified output. Enable the engine policy before checking for a Nextcloud
recording offer. Use the verified terminal job output to confirm delivery.
