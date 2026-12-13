# Telegram connection storage

See [transport candidate](telegram-candidate.md) for runtime prerequisites.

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


## Shared account channel boundary

Every future download dispatch must call `select_identity_for_url`,
not the internal generic storage lookup. A personal connection takes
precedence. An instance account may silently cover a public channel
post for another owner, but never a private `t.me/c/...` channel link.
Without a personal connection, private links return no identity even
when a shared account is present. The administrator's explicitly
trusted own scope remains eligible for its private posts. This prevents
administrator provisioning from sharing private channel membership
with unrelated users. Existing transport protection and authorization
checks remain necessary; this is not production admission.
