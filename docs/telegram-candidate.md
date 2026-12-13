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
