# Cobalt narrow tunnel transport (#162)

Optional adapter and guarded worker candidate; not an enabled-by-default engine. Reuses Core URL and filename validation and typed failures. Only exact, explicit HTTPS post paths on the first five supported platform families are admitted, never collection/channel/ambiguous links. The caller must own a service lease and deploy with verified egress restrictions. Only a fixed IPv4 loopback instance and its exact /tunnel endpoint are accepted. API and media requests ignore environment proxies and never follow redirects. An oversized/malformed API response, non-media response, empty/incomplete transfer, and cancellation must not publish a file; provider tunnel tokens are omitted from errors/log callbacks.

The initial transport was limited to a single anonymous tunnel; later candidate slices add Instagram carousel output and owner-scoped credentials as described below. Direct CDN redirect handling remains excluded. The worker path is deliberately narrower than the full upstream API. Upstream contract: https://github.com/imputnet/cobalt/blob/a636575b09de1fc55d9b8cd98cac88f5f2f16b42/docs/api.md .

## Guarded worker candidate

The worker retains the selected yt-dlp identity and slot, and only attempts a
second download after a typed unsupported/no-output failure for an admitted
single post, with the exact default yt-dlp contract. Vault credentials are supported only in the exclusive candidate generation below. Explicit
selection, collections, authentication/access errors, rate limits and network
failures are not retried. Off or an ordinary (non-candidate) deployment skips
fallback. One lease protects the owned authenticated daemon; its ephemeral
key is used only for the local POST, and the same job deadline and cancellation
apply. The alternate producer is persisted as output_engine before the
completion manifest is published; only verified recovery retains it.

The initial slice excluded preview recovery, carousel handling, credential
translation and native UI attribution; subsequent candidate slices address
those separately. External provider acceptance remains open. The candidate
is not a generally released engine.


## Owner-scoped credential candidate

Only a default single-post yt-dlp job with a verified per-owner or exact-host
administrator-provisioned vault selection may translate cookies. The adapter
uses only secure, unexpired, domain-wide root-path cookies for the supported
Instagram and YouTube families; ambiguous, unrelated, invalid or otherwise
unrepresentable exports fail closed. No retry on an explicit authentication,
access-denied or rate-limit failure. No credentials in standalone global
settings or the shared anonymous resolver process. A separately reserved
private preview uses an ephemeral inspection token, not a fake Job.

Under the existing service lock, the lease moves from absent to exclusive
reserved/active, then to absent only after the dedicated child exits, its
output is drained and its temporary HOME/cookie files are removed. A failed
stop remains quarantined. Other jobs cannot use its API key, share its process
or restart it. The native loader finishes before the local API listens.
Credentialed provider requests restrict origins and refuse redirects; the
upstream flattened response-cookie updates are disabled. The original vault
file is never changed. Only synthetic tests and the guarded native daemon
smoke are in scope; live provider and production host acceptance are not established. The signed
Nextcloud gateway now forwards the explicit original-preview opt-in for eligible default settings, including a selected owner-scoped cookie (Nextcloud #356). The exact-head installed AppAPI/Chromium fixture passed; no actual authorized external provider was contacted. The standard image still excludes cobalt.

The isolated native lifecycle smoke exercises mode changes through the real
Core administrator API using its app-owned service manager, rejects
unauthenticated changes, verifies readback and confirms that the other
daemon remains Off. No external provider or production deployment is tested.
