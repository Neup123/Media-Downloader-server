# BBDown integration boundary

BBDown is the dedicated one-shot engine for HTTP(S) links on `bilibili.com`
and the `b23.tv` short-link host.  Other hosts are rejected before the process
starts.  Automatic routing selects BBDown for those hosts when the engine is
enabled; explicit selection is subject to the same host check.

The runtime builds upstream BBDown 1.6.3 from the exact source commit
`45622f79cd766e0fc6f5cbd49fcf4960340f35c3`.  The upstream project and package
declare MIT; the release README also asks users to download only content they
are legally authorized to use.  Release archives currently expose no digest,
so this integration does not install those archives.  The image verifies the
immutable source commit and project version, publishes a self-contained Linux
binary and retains the upstream license.

Public Bilibili links need no account.  For account-only quality, the existing
owner cookie selection and exact-host administrator fallback apply.  BBDown
accepts a cookie string, not a Netscape file.  The adapter decrypts the selected
vault export only for the process lifetime, retains only Bilibili cookies,
writes them to a private 0600 BBDown config outside the output workspace and
never places cookie values in argv or job logs.  The config is deleted after
the process exits.

Only reviewed options are accepted: best/1080p/720p/480p quality and bounded
multi-part indices/ranges.  Covers, subtitles and interactive prompts are
disabled so the worker receives media files rather than auxiliary or blocking
output.  BBDown still decides what an anonymous or authenticated account may
access; asking for a label does not manufacture an unavailable member tier.

Unit acceptance runs an actual synthetic subprocess and verifies routing,
option validation, encrypted cookie materialization, argv secrecy, private
config cleanup and media-only output.  Container CI must additionally prove
the source build, a successful `BBDown --help` smoke test and the image's
version provenance file.  (`BBDown --version` cannot be used as a standalone
probe in upstream 1.6.3.)  A lawful public Bilibili download, member-quality
acceptance and multi-part picker remain live-provider gates; synthetic
subprocess tests are not evidence for those provider behaviours.

Primary upstream references:

- https://github.com/nilaoda/BBDown/releases/tag/1.6.3
- https://github.com/nilaoda/BBDown/commit/45622f79cd766e0fc6f5cbd49fcf4960340f35c3
- https://github.com/nilaoda/BBDown/blob/1.6.3/README.md
- https://github.com/nilaoda/BBDown/blob/1.6.3/LICENSE
