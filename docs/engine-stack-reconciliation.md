# Reconcile original new-engine stack (#173, #175, #177)

Original #173 head 7b24b5dc, common ancestor eb6a28b8, main b42d0a53
(55 commits ahead of the common ancestor). Fourteen files changed on both
sides. Do not merge the obsolete registry, worker or request contracts over
the current main. Keep the original branches as source references until
all their useful changes have replacement PRs.

| Slice | Integration decision |
| --- | --- |
| Shared engine admission | This PR extracts the persistent switch from #173 and uses current canonical registry; current job transitions untouched. |
| aria2 metadata | Current main already follows payload GIDs and distinguishes metadata. Compare existing tests before porting; don't reintroduce the old unbounded retry loop. |
| you-get fallback | Separate reviewed patch, only if explicit YouTube extractor failure, isolated fresh output and supported settings; preserve engine provenance and don't conflate source/auth failure with transport failure. |
| Telegram | Separate owner-scoped credential and revocation contract; original instance-only secret table is insufficient for #157 user-first precedence. Real authorized test account required before activation. |
| pyLoad and cobalt | Port #175 lifecycle into one explicit state machine, off by default. Verify real pinned service API, cancellation ownership and isolated output before enabling; do not blindly copy legacy polling/captcha flow. |
| musicdl | Hold runtime installation pending upstream PolyForm Noncommercial eligibility or separate optional package decision. |
| ddddocr and paid solver | Local component, not a persistent background service. Separate consent, credential and manual challenge ownership requirements; no automatic purchase. |
| #177 failure messages | Reconcile with current app/user_failures.py, preserve current structured reasons; no second error mapper. |
| #182 Nextcloud UI | Rebase after accepted Core contracts; preserve localization and owner-reviewed design. |

The admission switch is not a new job status. Its transition table:
missing/enabled -> disabled (administrator PUT); disabled -> enabled
(administrator PUT); repeat writes are idempotent. Registry and new job
admission read the same policy; scheduler excludes disabled engines before
LIMIT and rechecks before STARTING; already active jobs finish with the
existing transition_job path. Queued jobs remain cancellable. This is a
start-admission switch, not a promise to revoke active credentials or
stop a daemon. Future new-engine requirement policy must extend this
single admission path, not duplicate it.

Do not claim the original stack or any umbrella issue complete until
all linked acceptance criteria and exact-head checks pass. Existing
#227 watch and #230 Streamlink adapter are already on main.

## #155 remaining provider and preview boundary

Administrative disable also blocks explicitly selected yt-dlp/gallery-dl
preview and aria2 manifest inspection before starting a subprocess or RPC
request (HTTP 409, fixed detail, no missing-user-requirement hint). Uses
`engine_permitted`; no new stored state or policy writer. The existing
bounded direct-file HEAD is a separate metadata operation, not an engine
activation. Tests exercise actual authenticated API routes with mocked
extractor/DNS/RPC boundaries and policy disable/re-enable; they do not prove
provider recognition or live credential acceptance.

Provider-specific recognition and linked settings hints are separate from
this administrative disable check. The tests use mock inspection boundaries
and do not establish credential validity or support for a real provider.

## Narrow you-get fallback candidate

Only an explicit unsupported-extractor failure for a single exact-host
YouTube video can retry through yt-dlp. Authentication, access, network,
rate-limit and unknown failures, playlists, custom format/proxy settings,
disabled or saturated yt-dlp, missing binaries and nondefault target settings
never trigger the fallback. The worker transfers the existing dispatcher
reservation synchronously, keeps the original timeout/cancellation scope and
discards the primary workspace before the secondary attempt.

This creates no job state. The requested engine remains immutable. The
nullable `output_engine` provenance field is written before the durable
completion manifest; failure or recovery without that verified manifest
clears it, while verified re-delivery retains it. Tests use deterministic
subprocess fixtures and do not prove a live YouTube provider incident,
authentication or production exposure.
