# Telegram login candidate

Refs #157 and #155. Uses the pinned Telethon 1.45.0
[documented explicit login API](https://docs.telethon.dev/en/stable/modules/client.html)
and the existing encrypted [identity store](telegram-identity.md). A fresh
client requests a code on explicit owner action, saves the temporary
StringSession in memory, and disconnects. The next step reconnects with
that session and the provider-issued challenge hash. If the provider
requires 2FA, only the password step is permitted next. No SMS forcing,
automatic resend, bot login, account creation or provider requests on
installation.

## Candidate state machine

| Current state | Event | Next state | Side effects |
|---|---|---|---|
| No attempt | Explicit start, within limits | code_required | Request one challenge; disconnect; retain owner-bound temporary material |
| code_required | Explicit valid code | password_required or connected | Consume old pending entry; request provider sign-in; either preserve the bounded 2FA attempt or verify the personal account and persist |
| password_required | Explicit password | connected | Consume pending entry, verify account and persist |
| Either pending state | Failure, expiry or cancel | No attempt | Discard pending material; do not overwrite existing saved identity |
| connected | New explicit start after cooldown | code_required | Existing stored connection stays until successful replacement |

`TelegramLoginCoordinator` is the only writer of this process-local
machine. Connected means the existing encrypted store transaction
committed, not that every subsequent download succeeds. Terminal attempt
states are absence of a pending entry or committed connection. Failed
storage or rejected newly authorized accounts trigger best-effort remote
logout of the new session only. A network interruption can prevent
confirmed logout; the account owner can review active sessions in Telegram.

The coordinator serializes explicit transitions in a single process,
allows at most 32 pending/recent starts, applies a 60-second cooldown
per owner and a five-minute deadline, and consumes each submitted code
or password attempt before contacting the provider. Pending secrets are
never persisted or serialized; expiry is enforced and reclaimed on the
next operation or close, not via a second background service. Provider
errors are replaced with fixed explanations. Codes and second-factor
passwords are not retained between operations.

## Acceptance and exclusions

Run `python -m pytest tests/test_telegram_login_candidate.py` for the
synthetic provider contract, including owner isolation, 2FA, expiry,
cancel, cooldown, failed storage and preservation of old identities.
The candidate deliberately registers no HTTP routes and does not
install Telethon in the production image. Production work requires
signed owner/admin authorization, request-body log/validation redaction,
same-origin UI review, actual provider login with an authorized account,
egress and dependency security review, and running-session revocation.
No one-time code or account credential has been requested or used in
this acceptance. The API's process-local scope must be reviewed before
multi-worker deployment.
