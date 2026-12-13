# you-get fallback

### Narrow you-get fallback candidate

Only a recognized missing-signature/URL failure for a single YouTube
video is eligible for one yt-dlp retry. Generic unsupported, authentication,
rate limits, network errors, playlists and nondefault format/proxy settings
do not cause this retry. The alternate must be enabled and available.
The original requested engine remains in history, and verified output
records the actual producer. A secondary failure gives a fixed safe
message. A real provider acceptance remains required before enabling
this candidate in the released path.

The candidate is disabled by default. Only a separate, disposable acceptance
environment may set `YOU_GET_FALLBACK_CANDIDATE=true` after reviewing the
source and network boundary. Production settings, user payloads and presets
cannot implicitly activate this fallback. The real provider acceptance
remains open; a green synthetic test is not a production release decision.
