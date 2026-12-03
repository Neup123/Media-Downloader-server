# Raw manifest transport boundary

The shipped binary must be built from upstream N_m3u8DL-RE
`v0.6.0-beta` (commit `df70f0b3da0c630bd413bf617e758051f6b64757`),
not the upstream precompiled asset. The pinned source's HTTPUtil config
accepts all server certificates; its HTTPUtil, DownloadUtil, StreamExtractor
and DefaultHLSKeyProcessor also accept local file sources. The
`scripts/patch_manifest_transport.py` exact-anchor patch restores platform
certificate validation, rejects local HTTP transport resources and bounds
redirect recursion. The MIT upstream license accompanies the installed
binary. No upstream source release is represented as unmodified.

No raw credentials/headers, decryption keys or custom executable flags are
accepted by the Core manifest adapter. Cookie forwarding is not enabled by
this patch; it requires a per-origin/path-scoped transport and actual
authentication tests. Kernel egress isolation remains mandatory on the target
host (#72); this patch is not a substitute for SSRF protection, and does not
claim a full source parser sandbox. The engine remains disabled by default.

Sources:
- https://github.com/nilaoda/N_m3u8DL-RE/blob/v0.6.0-beta/src/N_m3u8DL-RE.Common/Util/HTTPUtil.cs
- https://github.com/nilaoda/N_m3u8DL-RE/blob/v0.6.0-beta/src/N_m3u8DL-RE/Util/DownloadUtil.cs
- https://github.com/nilaoda/N_m3u8DL-RE/blob/v0.6.0-beta/LICENSE
