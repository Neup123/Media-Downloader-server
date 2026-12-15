# pyLoad candidate acceptance

References Core #159, #154, #153. Upstream pyload-ng 0.5.0b3.dev102 is a
development prerelease. It is not a production dependency of Core. The
upstream project has not yet published a stable pyload-ng release. This
candidate uses the same reviewed version in historical PR #173, but isolates
its interpreter and verifies the official PyPI wheel and source archive
SHA-256 before installation. Independently licensed upstream source is kept
alongside its wheel; no Core license or production configuration changes.

Build and test on a disposable Linux Docker host:

```sh
docker build -f Dockerfile.pyload-candidate -t downloader-pyload-candidate .
docker run --rm --network none downloader-pyload-candidate
```

The smoke generates a new profile and rotates its default password before
starting a listener; it never uses or exports an existing account or API
key. It verifies authenticated and unauthenticated actual API access,
IPv4 loopback-only binding, absence of the ClickNLoad listener, fresh Off,
Always-on and shared On-demand lifecycle via Core's existing manager,
teardown, and a process RSS measurement. It does not submit a hoster job
or contact a paid service.

Remaining promotion requirements: security and license/source-distribution
review of the prerelease and dependencies, production-safe preflight of an
owner-provisioned profile, actual target egress gate, positive authorized hoster readback and per-hoster
accounts, plus production admission. The isolated package adapter and owned
synthetic manual-image flow described below are implemented; they do not
establish these promotion requirements.
This harness is intentionally not referenced by production Compose or the
job-engine registry.

## Isolated package transport candidate

The narrow adapter first creates a unique collector package, reads back its
identity and folder, queues exactly one file, checks numeric upstream link
status, copies only a verified regular file from the owned folder, and removes
only the identified package with queue/collector readback. It rejects missing,
truncated, expanded, substituted and symlinked outputs. No credentials appear
in diagnostic callbacks. A cancelled job attempts bounded owned-package cleanup.
A cleanup failure is not acceptance; an ambiguous collector creation is never
retried or guessed. After verified package deletion, the adapter removes only the copied source
with rechecked directory/file identities and removes its empty owned folder.
Unexpected entries, substitutions or cleanup failures fail closed. For failed and
cancelled transfers, the adapter rechecks the exact package/file identity and
captures only a known regular, singly linked source or empty owned folder.
After confirmed package deletion it reuses the same identity-checked cleanup.
Files that change during deletion, unknown partial names, extra entries or
unconfirmed package cleanup remain for the disposable profile to reclaim;
no recursive or cross-package cleanup.

The second workflow run uses a network-none namespace. Only lo exists, no
default route is available, and a fixture address is assigned to lo by the
short-lived setup process; all capabilities are dropped before the daemon
starts. This allows the unmodified pinned pyLoad transport to fetch generated
bytes while keeping its own private-IP restrictions intact. The fixture
checks real API package creation through the ordinary Core worker scheduler,
verified SHA-256 completion manifest, local delivery and owned-package cleanup.
The internal candidate job is admitted only by a constructor-only test setting,
explicit persisted mode, the loopback-only capability-free namespace, and a
fixed synthetic source. Normal API admission and production engine inventory
remain closed. No external hoster/account, paid service or production dispatch is exercised.

## Isolated real Nextcloud delivery

The same candidate workflow also starts a disposable Nextcloud 35.0.2
container with no external network, then runs the existing worker smoke
in its loopback-only network namespace. The actual pyLoad package
handoff, canonical per-job encrypted delivery writer, owner-bound service
lease, completion manifest and authenticated Nextcloud streaming readback
are exercised together. Only the constructor-only test configuration may
select the disposable Nextcloud owner; a different owner or nonfixture
source is rejected before the daemon is acquired. Neither the fixture owner
nor the test admission flag is read from the deployment environment.
The ownerless local fixture remains separate. The WebDAV fixture uses the
disposable user's Files root, not global WebDAV settings, and verifies
delivered size and SHA-256. It checks that no local destination was used
and that a different owner cannot look up the live package. Only a fixed loopback DAV
destination is enabled in this test, after verifying the namespace and
dropping the candidate's capabilities. The ordinary source restrictions
and production admission are unchanged. The temporary server and its
volume are removed at the end of the run.

This is a candidate acceptance step, not a production deployment or
proof of any third-party hoster, premium account, or real CAPTCHA flow.

State machine: upstream collector (0) -> queue (1) -> terminal success or
failure, through the pinned upstream API; Core does not add any job states or
writers. The adapter reuses the existing BackgroundServices lease and
completion manifest. Its pending/final numeric values mirror the pinned API
contract, exercised by the isolated runtime, not Core's state enum.

## Update review

The existing weekly new-engine release review reads the actual hash-verified
pyLoad candidate version from the installer module. The report distinguishes
`candidate_only` from `production` and `not_integrated`; a stable newer
artifact creates the existing deduplicated review issue, never automatic
promotion. The same scope identifies the optional cobalt Docker target once
present. A future stable production pyLoad pin takes precedence over an old
local candidate. Missing or changed installer wiring fails closed rather than
silently dropping the component from the watch.

## Manual verification ownership candidate

The existing global CAPTCHA API is not an owner-scoped API. The candidate
hook captures the originating upstream file and package identity at the
actual BaseCaptcha factory call, using a context-local binding and task
object identity. An unbound global task, wrong file, wrong package, expired
or removed task never qualifies as an owned waiting task. The isolated test
runs actual image, interactive and invisible factory entry points using
synthetic local fixtures, including simultaneous files with the same URL.
No external challenge or solver, answer route, user account, UI, or
production activation is included. The next integration must bind these
upstream identities to Core's authenticated job owner, retain exclusive
service control, and enforce expiry and revocation before exposing any
manual challenge. The hook is not installed by the production build.

The Core worker now registers the exact collector-verified package, file and
random label before queue admission, through the existing service lease.
Binding state is absent -> bound -> absent; only the service manager writes
it under its lock, revoking before handoff/cleanup, lease release and process
stop. Lookups recheck the authenticated owner against the canonical Job,
current process, live mode/lease, and active non-cancelled state. Ownerless
fixture jobs cannot resolve a binding. No database or public response gains
these upstream identifiers, and the registry remains closed. The actual
isolated package smoke asserts registration and revocation. The subsequent
private manual-task API, signed Nextcloud answer route and candidate
notification boundary are implemented in later slices; actual provider and
production UI acceptance remain open.

## Private candidate manual-image boundary

The disposable launcher now installs the exact package/file/label binding
hook and a private, authenticated loopback-only human image-response API.
Only a canonical upstream administrator API key (not a browser session)
can access it. Each call checks the current queued package and its single
file before reading a bounded textual raster-image task or accepting a
single manual response. No URL, file path, token, or interactive challenge
is returned. API responses are not cached. Actual Flask and native API-key
authentication run against a generated disposable profile; two dummy tasks
with identical source URLs test denial, separate responses and replay.
The real isolated daemon smoke also confirms the private listener rejects
unauthenticated requests. These routes are not installed in production,
not exposed directly to Nextcloud, and do not implement any solver.

## Trusted Core and signed Nextcloud gateway

Core #338 and #340 implement the candidate transport and trusted-server
HTTP boundary; Nextcloud #357 implements the signed-user forwarding boundary.
The private daemon routes remain loopback-only. Core exposes
`POST /api/v1/pyload/manual/waiting`, `POST /api/v1/pyload/manual/task` and
`POST /api/v1/pyload/manual/answer` only when the existing isolated-worker
predicate passes. Waiting discovery accepts only the trusted owner identity
and returns a live snapshot of owned job IDs and remaining seconds, without
image data or verification tokens. It uses the same canonical live lease,
expiry and consumed-response checks as the task route; there is no new
persistent waiting-state writer. Re-read the task before showing an image or
forwarding a response, since a lease may expire between requests. The trusted server
must authenticate with the Core API key and derive `owner_id` from signed
identity; a browser must never receive the Core key. Nextcloud's
`/user/api/pyload/manual/{action}` derives the owner server-side. The
task response contains an opaque verification ID, PNG/JPEG data and
remaining seconds, not native package/file/task IDs. A successful answer
acknowledges forwarding only, not provider acceptance or download completion.
Expiry, revocation and one-use semantics stay in the existing service manager.

Operators: there is no production control or supported public pyLoad
download flow yet. Do not enable the isolated test configuration in a
normal deployment or expose the daemon's private listener.

Acceptance: the `pyLoad prerelease candidate` workflow covers the pinned
actual daemon, private synthetic image-task contract, process lifecycle,
local file and disposable WebDAV readback; its pull-request path filter
includes both the trusted gateway and its transport tests. The main Test
workflow covers the gateway HTTP schema and redacted failures using
controlled manager fixtures. Nextcloud's gateway tests and disposable
AppAPI checks cover signed forwarding and general installation; they do
not demonstrate an actual provider challenge through the native UI.
The actual owned synthetic manual-answer resume and verified disposable
WebDAV transfer are exercised together in the Core candidate workflow. The
separate signed Nextcloud gateway and notification fixture do not prove a
combined live provider challenge through the native browser. External
authorized hoster and premium-account acceptance, native UI acceptance,
and production admission remain outstanding.

### Worker verification state (candidate only)

The existing owned package/task lease is authoritative. The worker polls it during an owned candidate transfer. A live manual task publishes `captcha-waiting` with `progress.verification_expires_at` (Unix seconds), not image bytes, native IDs or response tokens. The existing transition helper clears the deadline on resume, cancel, failure, delivery or recovery. A previously observed, still-owned, unconsumed expired challenge fails with `captcha_timeout`; successful completion wins over a stale wait. A waiting pyLoad transfer retains its engine lease, but releases one global scheduling slot for other engines. On resume there may temporarily be one extra transfer; no additional transfer is admitted until below the cap. This does not activate pyLoad in production or implement notifications or automatic solving.

## Optional verification service credential storage

The isolated candidate's trusted server API exposes POST
`/api/v1/verification/connection/status`, `/store` and `/disconnect`.
The server authenticates with the Core API key and must derive owner scope
from signed identity; null is reserved for the instance administrator.
The store accepts an opaque bounded API key, persists it in a scope- and
credential-kind-bound Fernet envelope, and returns only own-scope configured
presence. No provider endpoint, network request, automatic solving, key
validation, payment or billing action is implemented here. A stored key is
not a verified provider connection. Removing a personal key permits the
internal selection helper to select a configured administrator key; a corrupt
personal envelope fails closed instead. No user UI or external service is
enabled; ordinary production Core still rejects these routes.

### Administrative lifecycle acceptance

The existing isolated native smoke now changes modes through the authenticated
Core administrative HTTP contract (ASGI transport, same app-owned manager),
not via direct calls to the mode writer. It verifies anonymous reads/writes
are denied, a fresh configuration is Off, invalid modes are rejected, every
saved mode reads back, and the other daemon remains Off without a process.
The existing native listener, package handoff, WebDAV and teardown checks
remain. This is not a production availability claim; the pyLoad candidate
still reports production activation unavailable.

### Synthetic owned manual-answer resume acceptance

The disposable WebDAV smoke now installs a fixture-only upstream downloader plugin into its newly generated pyLoad profile. It matches only the fixed network-none local fixture, asserts zero capabilities and no external network, uses the actual upstream manual image task factory and requires a fixed synthetic test response before the ordinary file transfer. The existing worker must persist the owned waiting state and free the global slot; the real authenticated Core HTTP boundary must deny anonymous and cross-owner reads and responses, expose the bounded owned image, accept one response, reject replay, clear waiting metadata and complete the existing verified WebDAV delivery. The local no-owner smoke remains unchanged. This is not a real provider challenge, automatic solving, native Nextcloud UI or production admission. The fixture is never installed by the production build.

The owned manual-response path attaches its authenticated trusted client while the exact single-file package is still in the collector, before queue admission. This uses the pinned upstream presence marker and returns only a strict acknowledgement; collector attachment does not expose a task or start a transfer. The ordinary image and answer routes continue requiring the exact queued package. A denied or ambiguous attachment fails the job and cleans up the owned collector without queueing it. The isolated fixture now presents its synthetic challenge immediately, without a test-only delay.

## Local-only text recognition (owner decision, Core #165)

The disposable candidate worker now tries the existing hash-qualified
ddddocr 1.6.1 model in process, on demand, only for the canonical live
owner-bound textual PNG/JPEG task. No image, inferred text or key is sent to
an external solver. The candidate runs with no external network; no paid
provider connection is selected or contacted. The previously added
candidate credential-store contract is not an OCR provider and is not
called by this flow. The owner has superseded the earlier paid-solver
proposal; no stored credentials are deleted.

A conservative minimum per-character model score of 0.95 and agreement
with ordinary decoding are required; this is a heuristic, not a calibrated
accuracy guarantee. Only 2–32 ASCII letters/digits, bounded single-frame
raster images and a live owner lease are eligible. Missing dependency,
malformed or unsupported image, uncertain recognition and an inference
timeout leave the existing manual-verification UI/notification path
available. There is at most one attempted local recognition per live
package/lease; later challenges are manual, not repeated automatic guesses.
A manual answer or cancellation can win while inference runs. The existing
single-use response path alone submits an answer; ambiguous results are not
retried. No token, interactive or slider challenges are automatically solved.

State table: an owned task starts unattempted; the worker's service manager
claims attempted once under its lock; subsequent tasks in the same live
binding inherit attempted; revoking the binding clears the ephemeral task
record. Manual submission remains governed by the unchanged
unconsumed-to-consumed one-use transition. No image or OCR text is persisted.

The offline candidate workflow tests actual installed-model recognition
and the confidence gate on generated benign text. Unit tests cover
confidence rejection, actual owner/task checks, single attempt and manual
fallback. The existing network-none real pyLoad/WebDAV smoke exercises its
tiny unsupported-image manual fallback, then a separate fresh profile with
generated benign high-confidence text that must resume automatically and
verify actual WebDAV delivery without a human response. The production registry remains
closed: actual authorized hoster acceptance and production-safe pyLoad
admission/egress are separate requirements. No external challenge,
provider payment, production deployment or external OCR service is tested.
