# Cobalt narrow tunnel transport (#162)

Optional adapter and guarded worker candidate; not an enabled-by-default engine. Reuses Core URL and filename validation and typed failures. Only exact, explicit HTTPS post paths on the first five supported platform families are admitted, never collection/channel/ambiguous links. The caller must own a service lease and deploy with verified egress restrictions. Only a fixed IPv4 loopback instance and its exact /tunnel endpoint are accepted. API and media requests ignore environment proxies and never follow redirects. An oversized/malformed API response, non-media response, empty/incomplete transfer, and cancellation must not publish a file; provider tunnel tokens are omitted from errors/log callbacks.

This intentionally does not implement picker/carousel outputs, credentials, or direct CDN redirect handling yet. The worker path below is deliberately narrower than the full upstream API. Upstream contract: https://github.com/imputnet/cobalt/blob/a636575b09de1fc55d9b8cd98cac88f5f2f16b42/docs/api.md .

## Guarded worker candidate

The worker retains the selected yt-dlp identity and slot, and only attempts a
second download after a typed unsupported/no-output failure for an admitted
single post, with the exact default yt-dlp contract and no cookies. Explicit
selection, collections, authentication/access errors, rate limits and network
failures are not retried. Off or an ordinary (non-candidate) deployment skips
fallback. One lease protects the owned authenticated daemon; its ephemeral
key is used only for the local POST, and the same job deadline and cancellation
apply. The alternate producer is persisted as output_engine before the
completion manifest is published; only verified recovery retains it.

This slice deliberately leaves preview recovery, carousel handling, cookie
translation, external provider acceptance and native UI attribution open.
The candidate is not a generally released engine.
