# Tester sign-up link: contract (TEC-2355)

Linear: TEC-2355

## Why

Labs tester Blayne Harper made 4 Ahavah accounts. One never got the `tester`
role, so it was treated as a real member: counted, emailed, pushed and shown
to real members. Ahavah knows a tester only by that role, which staff set by
hand (PATCH /admin/users/<uuid>/roles, service/testers.py). His Labs email
differs from every Ahavah address he used, so matching by email cannot help.
The owner asked on 9 Dec 2026 for a lasting fix and left the choice to us.

## What it does

A tester link is `https://ahavah.app/t/<code>`. Staff make one in the admin,
with a label (for example "Labs Ahavah testers"), and can revoke it.

- Opening the link on a device keeps the code on that device.
- If the account that then **finishes sign-up** on that device carries the
  code, the account gets the `tester` role in the same transaction that
  creates the person, before anything that announces a new member runs.
- If the visitor is **already signed in** with a finished account, the web
  claims the code for that account at once.
- Either way: one audit row per grant, and the same side effects as granting
  the role in the admin.

## API (ahavah-api)

### Migration `0107_tester_link.sql`

```sql
CREATE TABLE IF NOT EXISTS tester_link (
  id            BIGSERIAL    PRIMARY KEY,
  code          TEXT         NOT NULL UNIQUE,     -- 24 chars, url-safe, from secrets.token_urlsafe(18)
  label         TEXT         NOT NULL CHECK (length(btrim(label)) BETWEEN 1 AND 80),
  created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
  created_by    TEXT         NOT NULL,            -- staff email
  revoked_at    TIMESTAMPTZ,
  claims        INT          NOT NULL DEFAULT 0,
  last_claimed_at TIMESTAMPTZ
);
```

Idempotent. Add it to whatever list `scripts/apply-deploy-migrations.sh`
reads, as earlier migrations are. A migration test applies only its own file.

### Granting (one function, `service/testers.py` or a new `service/tester_link.py`)

`grant_by_link(tx, person_id, code) -> 'granted' | 'already' | 'unknown'`

- `unknown` when the code is not a live (unrevoked) link. Compare codes in
  constant time is not needed (lookup by unique key), but never log a code.
- `already` when the person already has `tester`: count nothing.
- `granted`: add `tester` to `person.roles` (keep other roles), bump
  `claims` and `last_claimed_at`, call `cancel_tester_event_posts(tx)` as
  patch_roles does, write an `admin_audit_log` row
  (actor_email `'tester-link'`, action `'patch_roles'`, target email and
  uuid, metadata `{before, after, reason: 'Tester link: <label>', link_id}`),
  and after the transaction call `forget_tester_emails()`.

### Routes

- `POST /tester-link/claim` body `{"code": str}`, needs a signed-in finished
  account (person session, the usual decorator). 200 `{"ok": true,
  "result": "granted" | "already"}`; 404 `{"error": "unknown_link"}`.
  Rate-limited per account and per address like other public writes
  (a handful a minute is plenty).
- `/finish-onboarding` accepts an optional `tester_code` (string, max 64) in
  its body. When present and live, the grant runs inside the
  finish-onboarding transaction right after the person row exists, before
  the sign-up notifications to the owner, Meta's sign-up event, welcome
  emails and referral rewards are queued. An unknown code is ignored: it
  never fails a sign-up. Check every side effect finish-onboarding triggers
  and make sure each one that already skips testers sees the role; list in
  the report any that do not skip testers.
- `GET /admin/tester-links` (admin): `{"links": [{id, label, url, created_at,
  created_by, revoked_at, claims, last_claimed_at}]}`, newest first. `url`
  is `https://ahavah.app/t/<code>` (base from the existing web-origin
  setting the API already uses for links in emails).
- `POST /admin/tester-links` (admin) `{"label": str}` -> 201 the link.
- `POST /admin/tester-links/<id>/revoke` (admin) -> 200 the link. Revoking
  never removes the role from accounts already granted.
- Each admin write is audited with `record_audit` like other admin routes.

## Web (ahavah-web)

- `src/app/t/[code]/route.ts`: like `src/app/i/[code]/route.ts`. Keep the
  code (well formed: `^[A-Za-z0-9_-]{16,64}$`) in a first-party cookie
  `ahavah.tester` (30 days, SameSite=Lax, Secure, path /), then redirect to
  the sign-in / get-started page for a signed-out visitor, or to the app
  home for a signed-in one. A malformed code redirects without a cookie.
- `finish-onboarding`: send `tester_code` from that cookie
  (src/lib/onboarding-attribution.ts is where the body is built). Clear the
  cookie after a 2xx.
- Signed in with a finished account and the cookie present: call
  `POST /tester-link/claim` once, clear the cookie on 200 or 404, and show a
  toast on `granted`: "This account is now a test account. Real members
  will not see it." (no exclamation marks, sentence case). Nothing on
  `already`.
- Tests with the repo's own runner (vitest) for the route and the
  claim-once behaviour.

## Admin (ahavah-admin)

- Users tab, a "Tester links" card (existing `AdminCard` and primitives,
  no new visual language): one row per link with its label, the link,
  Copy, claims, last used, created; Revoke with a confirm dialog that says
  revoking keeps the role on accounts already marked. A small form to make a
  link: label field and "Make link".
- Revoked links show as revoked, with no Copy.
- Copy: sentence case, British spelling, digits, no em dashes, no
  exclamation marks.
- Types in `src/lib/types.ts`, fetchers and mutations beside the existing
  users ones, tests with the repo's runner.

## Labs (done by the orchestrator, not the builders)

Make one link labelled "Labs Ahavah testers" and put it in the Ahavah
checklist's "Before you start", replacing the out-of-date text that says no
tester flag exists.
