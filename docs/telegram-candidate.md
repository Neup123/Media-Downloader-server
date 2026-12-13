# Telegram authorized transport candidate

Refs #157, #155 and historical PR #173. This slice adapts the earlier
Telethon transport rather than adding a second engine or public route.
The current production registry, scheduler, and container dependency set
are unchanged.

The candidate accepts one exact HTTPS Telegram channel post. Public
channel names are resolved through the authorized client. A private
channel link is resolved only against at most 200 existing accessible
dialogs; the adapter never joins channels, guesses access hashes, or
fetches collections. Protected messages/channels and ephemeral media
are rejected. Only photos and documents are eligible.

The maintained Telethon 1.45.0 API is the reviewed starting point:
https://pypi.org/project/Telethon/1.45.0/ and
https://docs.telethon.dev/en/stable/modules/client.html.
A newer release exists and is a separate pinned-version review.
StringSession is an account credential, not ordinary configuration:
https://docs.telethon.dev/en/stable/concepts/sessions.html.
The adapter accepts connection material only from its trusted caller,
uses a lazy client, rejects private session endpoints, and writes into
a fresh workspace using a file object instead of a remote filename.
The existing worker must own the outer deadline, egress guard and
verified delivery when this is wired into the engine registry.

## Verification and remaining work

`python -m pytest tests/test_telegram_candidate.py` exercises the mocked
client boundary, public/private link parsing, denied/protected posts,
truncation, cancellation, sanitized failures, and output cleanup.
It does not connect to Telegram or install a production dependency.
A real Telethon runtime check, owner-bound encrypted storage, signed
user/admin provisioning and one-time login, revocation, guarded
production dispatch, native settings, and actual authorized account
delivery are still required. No account is created, logged into, or
charged by this candidate.

No persisted job states or alternative lifecycle writer are introduced.


## Actual pinned library contract

The isolated workflow installs the hash-pinned Telethon 1.45.0 test
dependencies from `requirements.telegram-candidate.txt`. It runs the
constructor and StringSession roundtrip in a Linux network namespace
containing only loopback, with synthetic auth-key bytes. It rejects private
addresses, nonstandard ports and unapproved DC IDs without making an
external connection. The lock is for the test only, not the production
container. PyPI distribution hashes are from the respective official
release pages; the upstream rsa dependency is archived and requires
explicit dependency/security review before production admission.
Telethon 1.46.0 is a separate version review, not an implicit change
to the reviewed 1.45.0 contract.

The smoke does not exercise Telegram authentication, remote media transfer,
the real owner or administrator session, or production network admission.


## Operator-only real account acceptance

The manual `scripts/telegram_owner_live_smoke.py` harness runs locally
in a private interactive terminal, not CI or an agent transcript. It
uses the existing login coordinator, encrypted identity store and
single-post adapter. It requires a personal account owned by the
operator and one small, non-sensitive document that the operator
uploaded as a file to a channel they control. Do not use a protected,
ephemeral, third-party or confidential post.

Obtain the application API ID and hash using Telegram's official
[developer instructions](https://core.telegram.org/api/obtaining_api_id).
Prepare the reviewed checkout in a private virtual environment:

```sh
python -m pip install -r requirements.txt
python -m pip install --require-hashes -r requirements.telegram-candidate.txt
python -m scripts.telegram_owner_live_smoke
```

The operator supplies the post URL and original document SHA-256, then
the application ID/hash, phone, login code and 2FA password only in
the private terminal's non-echoing prompts. No credential belongs in
the command line, environment, GitHub issue, chat or shared logs.
The temporary database is encrypted with a newly generated in-memory
key and the entire local test directory is removed at exit. One
document of at most 16 MiB is the intended fixture; the download has
a two-minute deadline and no automatic retry.

The harness attempts to log out only the newly created temporary
session, including after a failed transfer. If remote logout cannot
be confirmed or the process is forcibly terminated, manually revoke
that session in Telegram Settings > Devices. Only share the fixed
PASS/FAIL lines, never any account information or content.

This checks the actual login, personal encrypted scope, authorized
single document bytes against a separately supplied original SHA-256,
and confirmed temporary session logout. It does not publish an API,
admit the engine to production, install Nextcloud settings, or verify
worker-to-WebDAV delivery. CI exercises only the synthetic harness
outcomes; live acceptance is a separate operator action.
