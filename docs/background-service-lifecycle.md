# Background-service lifecycle reconciliation

Source: the previously developed lifecycle manager in PR #175, adapted to the
current integration branch and canonical job state vocabulary. This draft
is a lifecycle foundation, not a finished engine integration. It does not
register either engine, install a daemon, or add an API that enables one.

Mode is read from the persisted EngineSetting row; absent/invalid mode is
off. An explicitly enabled service may be started in always or on-demand
mode. Concurrent leases share one foreground child. Readiness is bounded;
occupied loopback ports are never adopted or killed. Last release in
on-demand mode schedules idle shutdown; stopping targets only the owned child.

The manager owns service state transitions:

| State | Allowed next states | Trigger |
| --- | --- | --- |
| stopped | stopped, starting, stopping | idle, start, or cleanup of retained handle |
| starting | running, stopping, stopped | readiness, cleanup, or startup failure |
| running | starting, stopping, stopped | restart after exit, stop, or cleanup |
| stopping | stopped, running | stop completed, or process could not be stopped |

The persisted mode remains the single authorization input and defaults to off.
Closing the manager is terminal for that manager instance and reaps owned children.

The child environment is allowlisted. Daemon output is drained but not
persisted; Core emits fixed lifecycle diagnostics. pyLoad readiness requires
an owner-provisioned API key. Only IPv4 loopback endpoints are accepted,
matching the planned egress policy. Job progress uses transition_job and
terminal jobs are not mutated by daemon phases.

## Authenticated control plane

The existing engine settings GET/PUT routes accept pyload and cobalt as
service identities, not job engines. PUT accepts only settings.mode, validates
the enum, serializes saving and applying under the same service lock, and
returns persisted mode, observed state, and a nullable fixed diagnostic.
The previous boolean policy route cannot grant service permission. Missing or
legacy invalid mode remains off. The queue's engine registry and allowed
job overrides do not include either daemon yet. The worker's separate
maintenance task reconciles persisted always-on services and is cancelled
before worker shutdown; the same manager reaps children on exit.

Remaining work: install reviewed/pinned daemons, connect engine admission,
worker leases and hoster/fallback adapters, add native settings, measure real
idle RAM and verify actual downloads in the isolated rig. The historical
captcha-waiting state is deliberately not introduced in this patch.

## Cobalt packaging candidate

The candidate uses upstream cobalt 11.7.1 at an immutable source commit, the
upstream pnpm lockfile, a separate Node process, and the same distro ffmpeg as
Core. The runtime keeps the upstream source archive, AGPL license, immutable
commit/version record and exact narrow tunnel-port patch at /opt/cobalt/source.
Rebuild using the cobalt-build stage of Dockerfile; applying the included
patch to the archived source produces the source used by the build. No Core
license change is made. Do not publish this candidate until third-party
source/notice distribution and guard integration have been reviewed.

The smoke runs the actual installed daemon under the runtime UID, with no
external network or provider URL. It verifies both loopback listeners, API
version/commit, no fresh-install listener, explicit Always-on, shared
On-demand leases, idle teardown, and reports a measured process RSS (not
whole-container RAM). It does not certify external extraction, user cookies,
provider fallback, source distribution of all dependencies, or the real
kernel egress gate. The default job registry remains unchanged. The production
egress guard remains unchanged in this slice; do not activate this candidate
in a guarded production deployment until that integration passes separately.

### Local API authentication

The default bundled daemon uses cobalt's native API_KEY_URL=file and
API_AUTH_REQUIRED=1 contract. Core generates an ephemeral UUID key in a
private temporary directory for each owned child; readiness verifies that an
empty authenticated POST reaches link validation while an anonymous POST is
rejected, without contacting any provider. Only an active lease obtains the
key. The adapter sends it solely to POST /, never to the media tunnel or
provider. Stop cleans the file; restart rotates the key. Test-only custom
command overrides retain the old health contract and are not an authenticated
production fallback. This does not substitute for kernel network isolation.

### Optional local candidate image and firewall

The default Dockerfile target is `production` and does not include cobalt's
Node runtime or source. Build the optional `cobalt-runtime` target locally;
no distribution of this candidate is authorized by this change. The candidate
Compose overlay (`compose.egress.yaml` plus `compose.cobalt-candidate.yaml`)
keeps the existing private-network and IPv6 reject policy and allows only the
two required IPv4 loopback TCP ports (9000 and 9001). Neither is published.
The deployment-only `COBALT_GUARDED_RUNTIME=true` setting is a trusted
operator assertion, not a detection of the host firewall. Core also requires
public-source-only policy and the fixed endpoint. The default is false and
ordinary deployments cannot start the native candidate merely by changing
persisted service mode. A custom command is for controlled fixtures, not a
provider fallback. The candidate acceptance runs the real daemon in the
network-none guard namespace without process capabilities. Production host
acceptance and provider fixtures still need separate evidence.

## Administrator activation availability

The background-service GET/PUT settings response includes `activation_available`,
a read-only installation capability independent of persisted mode and live state.
It is true for the guarded native cobalt candidate only when its launcher and
entry point are installed. pyLoad remains false until its worker admission is
integrated. A custom test command is not an available download engine. This
field does not attest production egress, provider success or readiness. Older
clients can ignore it; new settings controls must fail closed on missing values
and always allow an administrator to select Off.
