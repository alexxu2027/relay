# ADR 0029: Two-step sign-in, password reset, confirmed emails

Date: 2026-12-22. Status: accepted.

**Problem.** A password was the only thing between a stranger and an account, a forgotten one could not be replaced, and nobody checked that an email belonged to the person signing up.

**Decision.**
- **Two-step sign-in** with any authenticator app (RFC 6238), optional per person, on the new account page. It turns on only after a correct code. A code works once. Five wrong codes lock that account's code step for 15 minutes. Ten recovery codes, each good once, stored as hashes.
- The code is asked for on a second page, so nobody learns from the first one whether it is on without knowing the password. Programs send `code` with the login.
- **Password reset** by a one-time link that lasts an hour. It signs out every device and disconnects every AI app, and it does not turn two-step sign-in off. The page answers the same way whether or not the email has an account.
- **Email is a setting** (`RELAY_MAIL`): `off` (default), `file` (a stand-in for development), `smtp`. While it is off, the operator makes the reset link with `relay-admin reset-link`.
- **Confirmed emails** only while email is on: a new account must open a link and press a button before its first sign-in. Opening the link isn't enough, because mail programs open links to scan them. Accounts from before are never asked.
- Someone who lost both phone and recovery codes needs the operator: `relay-admin two-step-off`.
- No new dependencies. The QR code comes from our own small writer (`qr.py`), checked at every size with an independent reader.

**Limits.** The authenticator secret is in the database as it is, so someone with a copy of the database or a backup can make codes. Encrypting it needs a key kept elsewhere; revisit with encrypted backups. Failed-attempt counts live in memory, as in ADR 0022.
