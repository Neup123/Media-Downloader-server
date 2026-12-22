# Pinned engine update automation

The weekly GitHub Actions workflow `.github/workflows/pinned-engine-updates.yml`
checks the public PyPI JSON API for bundled Python engines and queries the
Debian trixie package index for aria2 and curl inside the matching runtime
base-image family. It never runs in the downloader service at runtime.

## Tracked engines

| CLI engine | Release source | Update mode |
| --- | --- | --- |
| yt-dlp | yt-dlp | Candidate PR + automated gate |
| gallery-dl | gallery-dl | Candidate PR + automated gate |
| you-get | you-get | Candidate PR + automated gate |
| svtplay-dl | svtplay-dl | Detected and recorded as deferred until a real site-specific E2E smoke is added |
| aria2c | Debian trixie package | Exact apt pin + candidate PR, Docker/Nextcloud WebDAV gate |
| generic / curl | Debian trixie package | Initialize an exact curl apt pin, then gated candidate updates |
| get-sauce | Pinned Go source tag | Weekly release detection and smoke-blocked candidate PR; no unattended merge until live site-specific acceptance |

`get-sauce` is compiled from the pinned Go module tag in the multi-stage Docker
build. `.github/workflows/get-sauce-release-watch.yml` checks GitHub's
published stable releases weekly (and manually after it reaches `main`).
`scripts/get_sauce_updates.py` refuses malformed or prerelease versions,
requires exactly one pinned module tag and the upstream release checksum
manifest, and prepares a Dockerfile-only candidate when a newer version
exists. It opens a candidate PR and an `engine-update-blocked` issue.

**This is discovery and candidate preparation only.** Release asset checksums
are not Go module installation hashes, and their presence is not verification
of the compiled binary. The normal Go module checksum database supplies Go
module integrity checks when the toolchain builds, but there is no currently
accepted live get-sauce site-specific smoke fixture. The watcher must never
merge or publish a candidate based solely on the other engines' tests.
Likewise, a GitHub-token-created PR does not reliably trigger separate PR CI.
Full automated get-sauce upgrades remain blocked until that smoke and the
complete candidate gate have been implemented and demonstrated.

Debian candidates use `apt-cache policy` inside the exact trixie runtime
distribution rather than the GitHub runner's Ubuntu apt index. Version
comparisons use `dpkg --compare-versions`, including Debian revisions and
security updates. System candidates receive the same Python, Docker and
real disposable-Nextcloud WebDAV gate as Python candidates. A failed gate
does not merge or release any pin changes. This is not a Debian snapshot
lock or multi-architecture validation.

The detector ignores prerelease and yanked releases and requires an upstream
artifact SHA-256 digest. Python dependency versions are updated as exact
`package==version` pins. The digest is recorded in the report for traceability;
**pip is not yet configured with a complete hash-locked dependency graph**.
Do not describe this as checksum-enforced installation.

The scheduled workflow records newer PyPI pins without verified legal WebDAV
coverage in `deferred_updates` in the downloadable engine report, even when
every candidate is deferred. Eligible pins still run through the independent
candidate gate, Docker build, and disposable Nextcloud delivery tests.

## Required repository Actions setting

The update workflows use the built-in `GITHUB_TOKEN` to open candidate pull
requests. In **Settings > Actions > General > Workflow permissions**, a repository
owner must enable **Allow GitHub Actions to create and approve pull requests**.
Without this repository-level switch (`can_approve_pull_request_reviews=false`),
`gh pr create` fails with the GraphQL `createPullRequest` permission error.
The candidate smoke/provenance, Python, Docker and disposable Nextcloud/WebDAV
acceptance now run **before** the PR-creation step; their actual results remain
in the workflow logs and sanitized artifact even when PR creation is denied.
Only an accepted candidate is committed/pushed as a branch. A failed PR-create
still fails the workflow, opens or refreshes the blocked-update issue, and
never authorizes merge, image publishing or release. Top-level
`permissions: pull-requests: write` is already declared but cannot override
that setting. No PAT, app token, secret or workflow-file workaround is used.
Enabling the setting permits candidate PR creation only; the separate
acceptance, branch-protection and automated-release approval gates remain intact.

## Promotion to the default branch

The workflows can run from `main` for candidate discovery and acceptance, but **green
update PRs are not merged and releases are not published by default**. The merge
and release steps additionally require the repository Actions variable
`DOWNLOADER_AUTOMATED_RELEASES_APPROVED` to equal the literal `true`. An absent
variable fails closed. Do not set this approval flag until the red-gate/green-gate
release scenarios, necessary real-site engine acceptance and deployment-security
review have been demonstrated. A green candidate may still be reviewed and merged
manually after independent approval. This makes source promotion to `main` a
*development milestone*, not a production-release declaration.

An approved release candidate reserves its intended version in VERSION,
OpenAPI and the web package metadata before the build and WebDAV checks.
Publication uses that tested version and compares the candidate image's
VERSION file to the accepted source before applying OCI metadata.

## Safe GitHub Actions red/green rehearsal

The weekly `pinned-engine-updates.yml` workflow also exposes a **manual-only**
`rehearsal_only` checkbox. When enabled, it reuses the complete candidate
eligibility, Python/CLI tests, production Docker build and real disposable
Nextcloud/WebDAV SHA-256 acceptance, while explicitly **skipping** candidate
PR creation, production merge, release creation and blocked-issue creation.

Its synthetic update reports represent a deliberately older placeholder
version being replaced by the **already pinned current** yt-dlp and aria2
versions. The yt-dlp artifact digest is retrieved from the exact official
PyPI release metadata, and the aria2 version comes from the checked-in
Dockerfile. There is no package bump. The green path checks that the
PyPI/Debian combined candidate passes policy; the red paths prove that
an unsupported svtplay-dl update and a duplicate candidate are rejected.

The ordinary `live-nextcloud-e2e.yml` workflow now runs this candidate
rehearsal before starting the downloader/Nextcloud containers and archives
its non-secret JSON evidence. Its subsequent real download, restart,
re-delivery and browser checks still exercise only currently pinned engines.

**Interpretation:** A green rehearsal shows the policy and existing
known-good engine binaries pass the actual GitHub Actions acceptance
pipeline; it is *not* a green real-version-upgrade candidate, an
end-to-end P2 site test or a production release demonstration. The
repository variable `DOWNLOADER_AUTOMATED_RELEASES_APPROVED` remains
untouched and the real target Nextcloud remains unverified.

## Observed branch-only demonstrations (2026-11-09)

The approved issue #20 task checked official PyPI metadata for the three
smoke-covered engines. All were already newest stable, non-yanked releases:
`yt-dlp==2026.10.26`, `gallery-dl==1.32.19`, `you-get==0.4.1743`.
Accordingly, this run used the explicitly requested newest-published fallback;
**it was not an actual engine version bump** and invented no previous version.

- [Published candidate acceptance, successful](https://github.com/Neup123/Media-Downloader-server/actions/runs/42636595881),
  source `1423f4c9d5eb3ad81222d1deb22db631fee5e791`: real upstream artifact
  metadata, 496 Python tests, production image build, and actual five-engine
  disposable Nextcloud SHA-256 delivery, Compose restart and re-delivery passed.
- [Deliberately broken candidate, rejected](https://github.com/Neup123/Media-Downloader-server/actions/runs/42636356980),
  source `53fcd2435bd638907a3c8d3dcfeb84180bc5e7fe`: bogus yt-dlp
  `2026.10.26 -> 9999.0.0` lacked required artifact provenance. The policy gate
  failed before installation/build, retained the exception in diagnostics and
  created [blocked-update record #150](https://github.com/Neup123/Media-Downloader-server/issues/150).
  No demonstration candidate PR was created; this work is reviewed in PR #151.
- The [initial published attempt](https://github.com/Neup123/Media-Downloader-server/actions/runs/42636351613)
  exposed the existing host-test `/data` permission error and produced
  [blocked record #149](https://github.com/Neup123/Media-Downloader-server/issues/149).
  The candidate unit step now uses a writable runner temporary data directory,
  covered by an offline regression test. The successful run above includes it.

Durable copies of reports, source SHAs, candidate patches and sanitized logs
are in [evidence/issue20](evidence/issue20/README.md); workflow artifacts also
retain the originals for 30 days. PyPI digests provide traceability, not a
complete pip installation hash lock.

To repeat without promotion, dispatch `pinned-engine-updates.yml` on a reviewed
**non-main branch** with `demonstration=published` or `demonstration=broken`.
The published mode applies newer exact pins when available; otherwise it
explicitly revalidates the current published pins using `--revalidate-current`.
Ordinary candidate policy continues rejecting unchanged pins. Both demonstration
modes skip candidate PR creation, merging and publishing regardless of the
repository approval variable. A red demonstration deliberately creates or
refreshes a blocked-update issue. These are manual-only modes; weekly discovery
and the current-pin synthetic rehearsal retain their separate behavior.

The existing aria2 Debian track was audited and needed no implementation
change: runtime trixie apt-policy discovery, `dpkg --compare-versions`, exact
Dockerfile candidate pin replacement, fixture tests and the combined WebDAV
gate already exist. This demonstration did not propose an aria2 version bump.
The [8 December 2026 candidate run](https://github.com/Neup123/Media-Downloader-server/actions/runs/48137231091)
accepted real upgrades of yt-dlp from `2026.11.23` to `2026.12.6` and gallery-dl
from `1.32.21` to `1.32.22`. The successful gate checked version provenance,
ran Python tests, built the runtime image, and verified WebDAV delivery by
SHA-256, restart persistence and re-delivery on disposable Nextcloud. The
workflow created [PR #263](https://github.com/Neup123/Media-Downloader-server/pull/263)
from the accepted pins. That PR was merged manually. The merged commit passed
[Test](https://github.com/Neup123/Media-Downloader-server/actions/runs/48407202874)
and [Live Nextcloud WebDAV E2E](https://github.com/Neup123/Media-Downloader-server/actions/runs/48407202980).
The candidate's automated merge and release steps were skipped. Automated
promotion, GHCR publication and patch release remain undemonstrated.

`DOWNLOADER_AUTOMATED_RELEASES_APPROVED` remains untouched and
unset. Core #9/#72 target-host egress and #63 P2 legal-site acceptance remain
outstanding; svtplay-dl and get-sauce stay excluded from unattended promotion.
Issue #20 stays open.

## Combined candidate eligibility and exact release provenance

The pinned PyPI and Debian tracks now use
`python -m scripts.engine_candidate_gate` after detecting their changes
but **before** installing, building or launching candidate containers.
The validator fails closed on unknown/duplicated engines, missing PyPI
artifact digests, unexpected Debian package mappings, unchanged/invalid
pins, and engines without their own legal WebDAV fixture coverage.
The resulting `engine-promotion-report.json` is retained in the
candidate diagnostics artifact. This is an **eligibility record**, not a
claim that the PyPI artifact hash was enforced during installation.

The automated promotion step is still disabled unless the repository
variable `DOWNLOADER_AUTOMATED_RELEASES_APPROVED` is set to `true`
after the remaining production gates are explicitly approved. When
enabled, the workflow additionally:

1. Verifies the candidate PR head is the exact commit whose Python,
   Docker and real disposable-Nextcloud SHA-256 tests passed.
2. Squash-merges only that candidate, requiring the resulting immutable
   merge SHA to equal the current remote `main` tip.
3. Rechecks the remote `main` immediately before publication and
   checks out the **exact merged commit SHA**; the built production image
   is labelled with that commit and the derived immutable release version.
4. Publishes a **pullable** versioned GHCR core image, refuses to overwrite
   an existing version tag, pulls it back by tag and digest, and verifies the
   source revision label. The GitHub patch release is created **only after**
   these registry readbacks, recording the exact image digest and merged
   source SHA rather than the mutable name `main`. A race or incomplete
   merge fails closed without publishing a release for a different commit.

These steps have static/CI contract coverage, but the **real automatic
engine version bump -> GHCR publication -> GitHub release success path remains
undemonstrated** because the explicit approval variable is still unset.
A candidate that fails after pushing the image but before creating the
release leaves a reserved GHCR tag and a blocked-update issue for operator
reconciliation; the job intentionally refuses to mutate that tag on retry.

`tests/test_engine_candidate_gate.py` exercises deterministic red and
green PyPI/Debian cases, missing or malformed provenance, duplicates,
unverified P2 updates and a CLI run that produces no acceptance artifact
on a red candidate. A **real live GitHub Actions production release red/green
demonstration remains open**; the observed branch-only published-version
acceptance and policy-red rejection above do not publish anything. No automated release has been enabled by
these offline simulations, and real P2 source acceptance and host-level
network security require separate approval.

## Workflow behavior

1. Runs weekly and can be dispatched manually after the workflow reaches the default branch.
2. Checks PyPI with a bounded network timeout, writes `engine-update-report.json`,
   then queries Debian's aria2/curl candidates in `python:3.13-slim-trixie` and
   records `debian-engine-update-report.json`. The new candidate changes exact
   `requirements.txt` and/or `Dockerfile` pins only if an engine changed.
3. Fails closed if a changed engine lacks a real smoke fixture in the
   disposable Nextcloud test gate. Currently yt-dlp, gallery-dl and you-get
   are covered by the disposable Nextcloud E2E loop with remote SHA-256 verification;
   updates involving svtplay-dl remain blocked until that engine has equivalent
   live acceptance. The allowlist is kept in `scripts/engine_smoke_coverage.py`
   and checked against the E2E test by CI.
4. On the candidate commit, runs Python compilation and unit/fixture tests,
   builds the production Docker image, then uses the production Compose
   downloader alongside disposable Nextcloud and a generated legal media fixture.
5. The E2E test verifies yt-dlp, aria2c, gallery-dl, generic/curl, and
   you-get downloads and fetches WebDAV files back to compare SHA-256 and size.
   Only **after** this green acceptance does the workflow commit and attempt
   creation of a candidate PR. A repository-level PR permission denial is
   reported separately from candidate functionality and retains diagnostics.
6. On a green gate **with a successfully created candidate PR and explicit
   release approval**, attempts a normal squash merge and patch release. Before merge, explicitly dispatches the existing Test and Live Nextcloud WebDAV E2E workflows on the unique candidate branch, waits up to 45 minutes for exact-head success, and still requires all four ordinary PR checks. The normal
   GitHub branch protection, permissions, and merge rules still apply.
7. On any failed gate, leaves the candidate PR unmerged and opens/updates a
   labelled `engine-update-blocked` issue with versions, workflow link, and
   a diagnostic excerpt. Artifacts are retained for 30 days.

All work in a run is serialized by a workflow-level concurrency group. Candidate
PRs created with GitHub's built-in `GITHUB_TOKEN` do not provide a reliable
automatic secondary CI trigger; acceptance runs **inside the same workflow**
against the candidate checkout before merging.

The workflow needs repository Actions permission to write contents, PRs, and
issues. Where an organization restricts these permissions or requires manual
PR approval, GitHub is allowed to block the merge; the candidate remains
unmerged and an issue records the blocker.

## Manual P2 site acceptance (not automatic upgrade approval)

`.github/workflows/manual-p2-site-webdav.yml` is an opt-in workflow with a
choice of `svtplay-dl` or `get-sauce` and one **public, authorized, non-secret**
source URL. It rejects URLs with queries, fragments or credentials, and runs
only when manually dispatched on the default branch. GitHub workflow inputs
are visible in the run configuration; do not supply session tokens, cookies,
private downloads or copyrighted material without permission.

The workflow starts the production downloader Compose image beside a
disposable Nextcloud instance. After the engine finishes, it loads the
durable completed-download manifest inside the downloader container,
checks each local output SHA-256, validates recognized media signatures/
archive contents or uses ffprobe for common audio/video formats, and reads
each delivered file back from Nextcloud in bounded chunks. Every remote
file must have the same relative path, size and SHA-256 as the corresponding
completed local file. A partial or missing download is a failure. Neither
the production Nextcloud instance nor its credentials are used.

After remote integrity is proved, the manual acceptance now restarts the
actual downloader Docker Compose service without deleting its volume.
It verifies that the same P2 job, local SHA-256 manifest, execution record
and encrypted WebDAV connection remain available, then re-delivers the job
from its existing workspace and performs full remote streaming SHA-256
readback again. Source media is not re-downloaded during the re-delivery.

Only when **all** checks pass, the manual job publishes a 30-day
`legal-p2-site-acceptance` evidence artifact. Its JSON includes the exact
core commit SHA, selected P2 engine, number of verified files, total byte
count and a deterministic SHA-256 digest of the completed file manifest,
plus restart/re-delivery pass flags. It intentionally excludes the source
URL, downloaded filenames, credentials and extractor logs. The artifact
does not certify a production Nextcloud target, approve P2 auto-upgrades or
make the source content itself publicly available.

A green manual test is evidence only for the chosen engine, source, pinned
version and CI environment. **Neither P2 engine is automatically approved**
for unattended version updates until stable, legal, repeatable site-specific
fixtures have been selected and incorporated into a required candidate gate.
Creating this workflow does not by itself close those acceptance requirements.

## Testing and current limitations

- `python -m pytest -q tests/test_engine_updates.py` validates offline
  version selection, yanked-release filtering, pin updates, and workflow structure.
- Both scheduled engine-update workflows require installation on the default branch before they can run. The get-sauce watcher has only offline parser and workflow tests while in the core review branch.
- Branch-only published-version acceptance and policy-red rejection were
  dispatched successfully as recorded above. A real newer-version transition
  and production merge/release still require their separate acceptance and
  approval. A YAML parse test is not a substitute for that evidence.
- The Debian candidate track is wired into the existing test/merge gate but its
  scheduled red-issue/green-release paths have not been demonstrated on main.
  The base image tag, OS dependencies and transitive Python dependencies are not
  fully digest/hash-locked. The trixie apt policy is checked on CI's architecture;
  this does not validate every architecture or guarantee that a package remains
  available forever. `ffmpeg` is still not pinned and is outside the engine list.
- A release is **not** ready until Go smoke/automation, full hash locking,
  and the red-issue/green-merge demonstrations are completed.
- The disposable WebDAV fixture is not a guarantee that every upstream
  extractor website still works; site-specific smoke targets must be added
  for full engine parity.

## Documentation

- PyPI JSON API: https://docs.pypi.org/api/json/
- GitHub Actions token behavior: https://docs.github.com/en/actions/concepts/security/github_token
- GitHub CLI pull-request merge: https://cli.github.com/manual/gh_pr_merge


## New engines and local solver: review-only enrollment

Core #153: `new-engine-release-review.yml` uses the actual checked-in Python
pins for pyLoad, Streamlink, musicdl, Telegram (Telethon) and ddddocr. For N_m3u8DL-RE, cobalt and
BBDown, the installer must use the corresponding Dockerfile ARG
`N_M3U8DL_RE_VERSION`, `COBALT_VERSION`, or `BBDOWN_VERSION` as its actual
version source, with independently verified immutable artifacts. There is no
separate watch-only version. A missing pin is reported as not integrated.
The weekly/manual main-only job records stable upstream candidates and one
review issue per engine/version across open and closed issues. No runtime
activation, pin changes, candidate PR creation or promotion is performed.
A review must establish licensing/activation/CLI/API compatibility, then
prepare the engine-specific candidate and run its legal site/fixture and
existing full acceptance gate. GitHub latest-release semantics are documented
at https://docs.github.com/en/rest/releases/releases#get-the-latest-release.
The current integration stack must still wire real binary/image pins; this
watch alone does not complete #153.

When integrating #173, keep these review-only packages out of the legacy P0
combined candidate detector until their independent smoke coverage exists;
otherwise one unaccepted optional-engine update can block unrelated P0 updates.
Do not maintain two candidate detectors for the same package.
