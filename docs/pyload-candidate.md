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
owner-provisioned profile, actual egress gate, hoster adapter and positive
authorized provider readback, captcha/manual flow, and per-hoster accounts.
This harness is intentionally not referenced by production Compose or the
job-engine registry.
