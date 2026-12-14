# Guarded Telegram connection candidate

Refs #155 and #157. The candidate exposes an authenticated, server-side
connection API, not an engine admission or public browser API. The
existing Core key grants full administrator trust. The Nextcloud
gateway must derive the exact signed user ID itself, require an
administrator for the explicit null scope, never accept caller-supplied
owner IDs, and never expose the Core key. No native gateway or UI is
registered by this slice.

## Run only as an isolated operator candidate

The default production image and normal Compose do not install Telethon
or enable the API. The separate `telegram-runtime` target installs the
existing hash-pinned Telethon candidate lock. Combine
`compose.egress.yaml` and `compose.telegram-candidate.yaml` only in a
separate test project with a unique volume and loopback port. Supply a
new candidate API token and Fernet key privately through the approved
operator configuration; do not reuse production credentials. Example
command (the environment file is private, not committed):

```sh
docker compose --env-file /path/to/private-test.env -p telegram-candidate \
  -f compose.egress.yaml -f compose.telegram-candidate.yaml up --build -d
```

Set `APP_BIND_ADDRESS=127.0.0.1`, a free non-production `APP_PORT` and
unique `TELEGRAM_CANDIDATE_DATA_VOLUME` in that private environment.
The application refuses startup when the opt-in flag is set but the
key, pinned library, unprivileged user, zero effective/permitted/bounding
capabilities or no-new-privileges conditions are absent. All three
private/insecure source and WebDAV exceptions must be off. This is
defense in depth: the operator must also independently verify the
actual shared network namespace and its egress rules before live use.
Do not expose these connection endpoints to the public internet.

## State and credential boundary

The canonical transition table and sole attempt writer remain in
[the login coordinator](telegram-login-candidate.md). The connection
view is derived from the exact stored row and the current pending
attempt, not a second persisted state. `configured` means an own
encrypted row exists, not a live authorization guarantee. The API
returns only that boolean and a pending phase, or a fixed transition
outcome. Shared account coverage is invisible in account-management
responses. Disconnect serializes with the existing coordinator,
discards the pending attempt, commits exact-scope deletion, then
attempts logout of only the removed account session. A false remote
logout result means local removal succeeded but remote revocation is
unconfirmed; the owner must review Telegram Settings > Devices.
Already-running downloads are not covered by this candidate.

All fields containing phone numbers, application hashes, codes and
passwords are write-only. Validation errors are replaced with a fixed
response; no original input is echoed. Do not configure request-body
logging, credential tracing or proxy body capture. Successful
responses are marked no-store. Never send real credentials to a
development mock, CI, an issue, a chat or a shared terminal.

## Verification

The default API contract includes the five connection paths, but
authenticated requests return 404 until explicit candidate opt-in.
The HTTP regression tests use the real FastAPI app and the existing
synthetic provider fixture for authentication, scope isolation,
code/2FA, malformed-input redaction, cancellation and logout.
The actual candidate image smoke runs without external network and
with all capabilities dropped. It verifies the real runtime checks,
default denial and enabled empty-scope status/disconnect API, not
actual account login, external media, the production egress namespace,
signed Nextcloud proxy routes or native UI. No registry publication
or production deployment is part of this workflow.

After the live test, disconnect the new test account, verify its
session was revoked, then remove only the disposable project and its
unique volume.


## Internal download worker candidate

The same explicit guarded-runtime gate also controls the internal
`telegram` worker dispatch. The public engine registry, automatic routing, presets and engine rules
remain unchanged. The trusted Core job submission API accepts one
explicit `engine: telegram` job only when the guarded-runtime gate
passes and an eligible connection exists. Batch submissions, presets
and job overrides are rejected for this candidate. One candidate transfer at a
time uses the existing scheduler, job transition table, timeout,
workspace recovery, completion manifest and delivery writer.

Immediately before a fresh transfer, the worker selects the exact
owner/public-post credential generation from the encrypted store.
The in-memory lease binds the selected scope and ciphertext fingerprint.
A changed or deleted generation, or a new personal connection taking
precedence over a shared account, terminates the current transfer
rather than switching identities mid-download. Progress callbacks and
a one-second bounded-invocation watchdog check the current generation,
including when the provider is idle. No lease, hash or credential is
persisted in the job or returned to the caller. Already completed
verified files may still be redelivered without contacting Telegram.
This is not instantaneous interruption of a provider call already in
flight or rollback of previously completed deliveries.

Synthetic tests exercise missing/private shared scope, replacement,
revocation without progress, cancellation, default gate denial,
manifest creation and verified local delivery. Real provider traffic,
signed Nextcloud job admission, owner-specific live WebDAV and native
settings still require separate acceptance.


The guarded candidate workflow also runs the actual scheduler and
Telegram adapter (with a synthetic client injected at its transport
boundary) against a disposable Nextcloud 35 instance. It uses the
existing encrypted per-job WebDAV configuration, verifies remote
bytes by SHA-256, verifies the completed manifest, and demonstrates
that removing a personal account cannot expose a private channel via
the instance account. Both containers share a loopback-only
namespace. The test substitutes the scheduler admission and source
DNS checks solely in that namespace because the fixture DAV server
uses private loopback HTTP; it explicitly verifies that the real
guarded-runtime gate rejects those configuration exceptions.
No live Telegram connection, production namespace or externally
accessible HTTPS delivery endpoint is tested by this acceptance.


## Explicit operator job submission

The existing authenticated `POST /api/v1/jobs` accepts a single
`engine: telegram` candidate request. It uses the same durable job
factory, idempotency key and encrypted per-owner delivery as other
engines. The strict Telegram post parser and eligible owner connection
are checked before creating the job; the worker independently checks
the current generation again. No raw session or credential is carried
in the job. Default-disabled requests return 422 and no job is created.
Only authorized single-post content is supported.

This is a trusted-server candidate route, not a new browser option.
The normal engine registry, auto detection, preset and rule
definitions do not advertise Telegram. Batch submission is refused.
Signed Nextcloud link-first admission and native UI remain separate.
The owner WebDAV smoke now constructs both test jobs through the same
job factory; the second is validly queued then revoked before its
worker dispatch to verify the execution-time check.


The signed gateway can use `POST /api/v1/telegram/connection/eligibility`
with an exact supported post URL and derived owner ID. A successful response
contains only `required: true/false`. This is a local credential-selection
check, not media detection, remote authorization or proof that a post is
downloadable. It uses the same personal-first, public-only shared-account
policy as admission. No provider request, secret, selected account metadata
or shared-coverage flag is returned. Disabled runtime returns 404; invalid
post returns 422. Submission and worker dispatch still recheck eligibility.
