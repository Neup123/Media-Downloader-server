# Standalone downloader: daily operator guide

This describes the Core web dashboard only. The Nextcloud Files/Dashboard/Library plugin is a **separate interface** in the [Nextcloud adaptation](https://github.com/Neup123/downloader-server-nextcloud).

## Start a download

1. Sign in to the standalone Core web dashboard using the administrator credential stored outside browser assets. The service is administrative; only trusted operators should use this surface.
2. Paste a public source link into the download field. Inspect the result of the metadata preview before starting. A successfully queued job **does not mean** its files have been delivered.
3. Choose a supported download engine or let automatic routing select it. yt-dlp handles supported media sites, aria2 handles magnets and compatible direct links, gallery-dl handles supported galleries, and the generic engine handles HTTP(S) files.
4. For a playlist, select only the required entries. Flat metadata may omit thumbnail, duration or byte size; unknown values are not a reason to invent an estimate.
5. When supported, select a preset or reviewed quality/format options, then submit. The service snapshots the chosen engine and settings into each queued job.
6. Follow the job in Library until delivery is verified. A completed transfer must be checked at the configured local/WebDAV destination, not inferred from the disappearance of the progress bar.

The interface is being simplified through a separate interactive [link-first prototype PR](https://github.com/Neup123/Media-Downloader-server/pull/200). That prototype is **not** a deployed replacement or verified production UI.

## Where files go

The administrator configures the delivery destination under Delivery. Local output defaults to the persistent `/data/downloads/<job-id>/` path. A configured WebDAV destination uses authenticated upload and readback verification. The supported standalone one-off subfolder is a single safe child name, not an arbitrary remote path or URL.

A destination failure does not prove a media engine failure. Check that the target folder exists, is writable, has quota, and that the WebDAV host and credentials are valid. Use the built-in destination verification procedure to prove write, readback and cleanup before trusting the destination.

The Nextcloud plugin supplies owner-scoped server-side WebDAV credentials; do not enter a user's app password into the Core browser or log it.

## Library: understand and recover

| Status | Meaning | Next action |
| --- | --- | --- |
| Queued/starting | Accepted, not yet transferred | Monitor or cancel if no longer wanted |
| Downloading or processing | Engine is running | Wait, or pause only when the advertised engine capability permits |
| Delivering | Engine finished; destination verification is still pending | Inspect delivery failures before retrying |
| Completed | Output and delivery verified according to the configured mode | Open/read the real destination file |
| Failed | Engine or delivery stopped with an error | Read the specific failure; use Retry only after resolving its cause |
| Cancelled | An operator deliberately stopped the job | Do not bulk-retry; start a new action only intentionally |

A failed job may be retried; the service uses the canonical lifecycle transition rather than rewriting its status directly. A completed job can be **re-delivered without fetching the source again** only while the completion manifest and original bytes remain verifiable. If Core reports that the workspace is missing or changed, submit a new download rather than treating the stale manifest as valid.

Use status, error detail, and verified output together. Logs can contain sensitive source details; never paste unredacted content into public issues.

## Presets, engine settings and automatic routing

Presets hold reviewed, validated engine options. Per-job choices override preset values only within the permitted option catalog. Automatic routing selects an engine using saved hostname suffix/path-prefix rules and a documented priority/specificity order. Disabling or changing a rule affects **future** jobs, not already queued ones.

The ordinary workflow is link → preview → selection → submit → Library. Keep experimental engine flags, site-specific extractor settings and routing rules out of the primary path.

## Cookies and accounts

Use the private cookie-upload mechanism only when an authorized source requires it. Do not paste cookies, proxy credentials, session tokens or app passwords into issue descriptions, terminal command history, screenshot annotations or diagnostic logs. A cookie file is an authentication artifact; invalidate and replace it if exposed.

For yt-dlp, gallery-dl and you-get, a recognized authentication failure
includes guidance to check the source account and update your own cookie
file in cookie settings. A selected per-job or owner-matched personal cookie
gets a replacement instruction. When no personal file was selected, the
message is identical whether or not an administrator-provided fallback was
used. Explicit unauthenticated gallery selections and non-authentication
errors do not get this cookie guidance. The message does not establish that
a stored cookie expired, and it does not change or revoke any stored file.

### Test saved site cookies

Select a saved site in Nextcloud's Advanced settings and submit a protected
HTTPS media link for that site. Core first checks whether the selected link
requires authentication, then performs a bounded yt-dlp metadata check with
the selected encrypted cookie generation. A public link cannot prove cookie
validity. **Valid** means the tested link worked, not that every link on the
site will work. An inconclusive result does not certify the cookie. A typed
authentication rejection takes precedence over earlier positive evidence
for that upload. Replacing the file resets the evidence; a test in flight
cannot certify the replacement.

Only use links and account access for which you have permission. The API
returns a result category, not private preview metadata or cookie values.
Synthetic fixtures exercise the result and generation boundary without a
real provider account; they do not prove external account access.

## When the service looks healthy but downloads do not move

The HTTP `/healthz` endpoint checks process liveness only. A queue can still be unhealthy if the database, scheduler or transfer engine cannot work. Once deployed, the separately proposed `/readyz` endpoint checks database and scheduler readiness, not remote sites, host egress, or final WebDAV delivery.

For a reproducible diagnosis: record the affected job's **redacted** ID and status, inspect whether the queue/scheduler is advancing, run a disposable fixture download into a test destination, and verify actual bytes by readback. Escalate unresolved failures with sanitized steps and an exact commit identifier.

Do not expose the downloader to arbitrary untrusted source URLs while the host-level egress safety and real-site acceptance gates remain open. See [installation/acceptance](installation-acceptance.md).

## Direct HTTP file metadata

The authenticated `POST /api/v1/direct-metadata` endpoint inspects a public
HTTP(S) URL with a bounded HTTP HEAD request before any download. It uses the
generic curl engine's validated, pinned first-hop DNS, disables proxies and
redirects, and never requests the response body or sends browser cookies.
`filename` (from safe Content-Disposition), `mime`, and `size` are
explicitly nullable; a missing or failed HEAD check does not prove an item
does not exist. The visible filename can otherwise be taken from the link,
but must not be labelled as server-verified. HTML responses are not direct
files. A redirect requires a separately reviewed source and cannot be
trusted solely because the first host was public.

This check **does not prove final download success**, identify every file
type, validate a remote HTTPS certificate beyond curl's configured trust,
or replace real target-host IPv4/IPv6 egress rules. Do not treat a green
unit/CI fixture as a target-machine acceptance receipt.

## Selected flat gallery files (API only)

For a reviewed, public, unauthenticated flat gallery, the authenticated job
API accepts `engine: gallery-dl` with `overrides: {gallery_items: "1,3-5"}`.
Indexes are one-based and sorted in source order. This is a per-job option,
not an engine setting or preset. Cookie files, proxies and extractor options
that may change the selection are rejected. If the number of output files
changes, the job fails before delivery; the source must be checked again.
This count check does not establish immutable file identity for changing
remote galleries. Native gallery preview and selection UI are not yet enabled.

### Explicit gallery preview

The same authenticated `POST /api/v1/preview` endpoint now accepts
`engine: "gallery-dl"` for public, unauthenticated flat galleries.
The default remains yt-dlp. Request up to 100 entries per page; gallery
offsets above 1000 are rejected, even when a source has more items.
The response identifies `extractor: "gallery-dl"` and uses the existing
list contract (`kind: "playlist"`), with source-order indices, real nullable
sizes/thumbnails and no source media URLs. Do not assume chronological
ordering or immutable identity across repeated extraction. Nested chapter
listings are not supported. Native Nextcloud users are not yet wired to
this path.

### Download failure messages

The job card gives a short fixed explanation for a recognized source access,
rate limit, missing media, network, certificate, storage or engine failure.
Unrecognized diagnostics remain generic. Technical details stay in the
existing redacted log; the public message never repeats an engine's stdout,
source URL or arbitrary error text. A failed recording/transfer is not marked
complete because the message is more helpful.

### Engine admission policy (administrator API)

The authenticated Core administrator may read or set
`GET/PUT /api/v1/engines/{engine_name}/policy` with `{"enabled": false}`.
The seven existing engines default to enabled. Turning one off blocks new
jobs for that engine and leaves previously queued jobs waiting; active
transfers are not cancelled. Re-enable it to resume queued work, or cancel
individual queued jobs. This is not a background-service mode or a
credential connection. No new engine or native UI control is activated.

### Explicit Streamlink recording API (opt-in)

Streamlink remains disabled by default. A Core administrator can enable it
with `PUT /api/v1/engines/streamlink/policy` and `{"enabled":true}`, then
submit a standalone job with `{"url":"https://example.org/live","engine":"streamlink","overrides":{"quality":"best"}}` (replace the example with a public stream you may record).
Use `POST /api/v1/jobs/{id}/stop` when `can_stop` is true to finalize the
existing file; `stop_requested` means the request was accepted, not that
delivery succeeded. Wait for verified terminal output. Cancel discards the
current recording instead. An interruption after Stop never silently
restarts a new recording; only verified completed manifests can be delivered.
The existing timeout still applies. An explicit retry starts a new recording.
When policy is enabled, the preview endpoint adds
`recording_engine: streamlink` only after a Twitch/YouTube page shape,
extractor identity and positive live metadata all agree. This is a client hint,
not proof that the provider will accept the eventual recording. VODs,
playlists, disabled policy and look-alike hosts do not receive the offer.

An authenticated gateway may submit that exact Twitch/YouTube page shape with
an `owner_id` and normal owner delivery settings. The job still requires
explicit `engine: streamlink`; automatic engine routing remains disabled.
Owner-scoped and standalone recordings use the same Stop request and verified
delivery lifecycle. Arbitrary Streamlink URLs remain standalone-only.
Nextcloud uses the positive preview offer to show the Live tag and recording
quality selection. Use **Stop recording** in its job controls to keep the
recorded portion. Recording currently supports public sources. See the
[recording integration and acceptance notes](streamlink-integration.md).


### Wikimedia Commons gallery selection

For exact Commons URLs, the gallery-dl integration identifies itself with
a descriptive project User-Agent in accordance with
[Wikimedia's User-Agent policy](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy).
The flat preview and selected-file download both exclude subcategories;
an ordinary whole-gallery download retains its existing recursion setting.
Explicit operator options remain available for unselected jobs.

Use a complete file page title (including the extension) or an existing
category. A rate-limited request is not evidence that a source is absent;
do not retry repeatedly or circumvent a provider limit. The bounded
Commons diagnostic checks actual file delivery and remote SHA-256 but
does not certify every category or the production QA rig.

The opt-in Commons diagnostic additionally verifies an exact public-domain
file selected by its opaque identity from a real category. The fixture is
[Beispiel.jpg](https://commons.wikimedia.org/wiki/File:Beispiel.jpg), listed
in [German-language image placeholders](https://commons.wikimedia.org/wiki/Category:German-language_image_placeholders).
It checks the publisher's documented size and SHA-1, the completed JPEG
signature and independent Nextcloud SHA-256 readback. A changed fixture or
provider refusal fails the diagnostic; no repeated provider requests are
triggered by ordinary CI. The original target QA environment is separate.
