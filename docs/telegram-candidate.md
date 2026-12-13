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


## Scoped encrypted identity storage

The additive `telegram_credentials` table stores a Fernet-encrypted
connection envelope, bound inside the ciphertext to its exact owner scope.
The existing database initialization creates the table without rewriting
existing jobs. The user scope is separate from the instance administrator
scope; a personal connection takes precedence and an absent personal
connection may use the administrator connection. An invalid personal
envelope fails closed rather than silently switching accounts. No
plaintext compatibility path is provided.

The internal writer replaces or deletes only its selected scope within
the caller's transaction. No credential fields are serialized to users.
Presence of a row is not a verified login. A future trusted login/import
endpoint must verify authorization before invoking the writer; no such
endpoint is registered in this slice. Removal revokes future selections
but cannot terminate an already obtained session or revoke it at Telegram.

`python -m pytest tests/test_telegram_identity.py` checks persistence,
scope substitution, encryption, personal precedence, replacement and
revocation with synthetic credentials only. This does not certify external
account login or production engine admission.
