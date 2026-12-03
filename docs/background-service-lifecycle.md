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

The child environment is allowlisted. Daemon output is drained but not
persisted; Core emits fixed lifecycle diagnostics. pyLoad readiness requires
an owner-provisioned API key. Only IPv4 loopback endpoints are accepted,
matching the planned egress policy. Job progress uses transition_job and
terminal jobs are not mutated by daemon phases.

Remaining work: integrate the current engine admission and authenticated
administration API, install reviewed/pinned daemons, connect worker leases
and hoster/fallback adapters, add native settings, measure real idle RAM and
verify actual downloads in the isolated rig. The historical captcha-waiting
state is deliberately not introduced in this patch.
