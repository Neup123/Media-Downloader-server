# Streamlink recording adapter integration (#160)

Current implementation is a one-shot recording adapter with explicit standalone
API admission controlled by the existing engine policy (disabled by default).
Native Nextcloud submission remains separate work. The dependency is pinned to Streamlink 8.6.3; see
https://pypi.org/project/streamlink/8.6.3/ and
https://streamlink.github.io/cli.html. Uses the maintained CLI, not a custom
HLS extractor. The adapter disables local config, plugin cache/sideloading,
web browser and ambient HTTP proxy configuration. No credentials are accepted
in this slice. For later vault integration prefer the documented domain-scoped
Netscape cookie-file option rather than transmitting every cookie to every host.

## Provider offer boundary

The engine remains disabled by default. When an administrator enables it, a
positive single-video yt-dlp preview may advertise
`recording_engine: streamlink` only for an exact Twitch channel or YouTube
video/live URL whose extractor identity and live flags agree. Disabled policy,
unknown metadata, VOD, playlist, mismatched extractor, HTTP, credentials,
nonstandard ports and look-alike hostnames never receive the offer.

This is a presentation hint after the existing bounded preview, not a second
network probe and not a promise that the source will still be live when a job
starts. The explicit engine selection and graceful Stop path are unchanged.
Exact Twitch/YouTube page shapes may be submitted with an owner and normal
delivery settings; arbitrary URLs remain standalone-only. Provider
authentication and native Nextcloud controls remain separate acceptance gates.

Local CLI lifecycle (shared `app/adapters/common_cli.py`):

| Input | Action | Exit |
| --- | --- | --- |
| Normal end | Wait for process | 0 and valid media |
| Explicit Stop | Send SIGINT once, allow bounded finalization | 0 or handled exit 130 and valid media |
| Cancel | Terminate process group, discard unverified output | Cancelled; never return output |
| Stop timeout / other error | Terminate and fail | No delivery |

The worker owns the durable Stop request and existing job transitions; the
adapter does not write job state. Stop applies to standalone and owner-scoped
recordings through the same conditional writer. Native Nextcloud controls and
provider requirements remain gated. The adapter parses the local recording
with bounded FFprobe and returns a filename matching its detected container.

## Acceptance and installation

The Docker image installs the pinned dependency; explicit standalone recording
requires enabling the existing administrator policy. In CI, `tests/e2e_streamlink_adapter.py` runs inside the actual
built image with no external network: generate a legal HLS fixture, serve it
over loopback, record a finite playlist, request graceful Stop on an ongoing
playlist, and decode a video frame from both. The unit suite checks the fixed
CLI, quality restrictions and Stop/Cancel/error semantics. This adapter test alone does not verify destination WebDAV. The disposable
WebDAV workflow additionally runs the real standalone browser Stop scenario
and a finite HLS recording that must end without Stop, decode a frame, cover
the eight-second synthetic fixture, and match the durable local manifest to
streaming remote size/SHA-256. It restores the prior engine policy. No external
provider, credentials, native Nextcloud UI or target egress is tested. Those are separate release criteria under #160/#155/#156/#72.

## Operator use

Explicit recording jobs can be enabled by an administrator. Stop finalizes
playable bytes and proceeds through verified delivery; Cancel discards
unverified output. The installed binary alone is not evidence that an engine
is enabled or a public provider recording succeeds. Native controls still must
consume the bounded preview offer without duplicating the engine.
