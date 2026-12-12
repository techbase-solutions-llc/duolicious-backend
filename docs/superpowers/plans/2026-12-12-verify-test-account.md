Linear: TEC-2397

# Verify a test account from the admin, and let verified accounts back into the deck

## Why

A Labs tester plays a man account and a woman account. The man account carries
`person.verification_required = TRUE` (set by a location update and sticky),
so the deck and the map hide him from everyone. She cannot pass his selfie
check herself, because the classifier compares her face with his claimed
gender. Checklist item D22 expects his profile to show a Verified section
listing "Video selfie verified".

## The rule

An account flagged `verification_required` is held out of member-facing lists
only while it is unverified. Verified means what the chat send gate already
uses (`service/chat/verification`: `verification_level_id > 1`) or a tier
above none (`ahavah_verification_tier <> 'none'`, which also covers a Gold
pass, since Stripe Identity sets only the tier). The visitors list already
reads it this way.

One SQL fragment, `held_for_verification_sql(p)` in
`service/search/predicates.py`, replaces `NOT p.verification_required` in:

- the deck (`Q_UNCACHED_SEARCH_2`) and the map (`Q_MAP_MARKERS`) in
  `service/search/sql`
- `deck_base_sql` (the matchmaker's alerts read it)
- the matchmaker introductions' map predicate
- the newcomers push count in `service/notifications/auto_pushes.py`

## What a real Bronze pass writes

`Q_UPDATE_VERIFICATION_STATUS` (service/cron/verificationjobrunner/sql), on
success with at least one matched photo:

- `person.verification_level_id` = 'Photos'
- `person.ahavah_verification_tier` ratchets up to 'bronze' (never down)
- `person.verified_age` = TRUE, `verified_gender` = TRUE,
  `verified_ethnicity` = whether the person claimed an ethnicity
- `photo.verified` = TRUE for the photos the selfie matched, FALSE for the rest
- the `verification_job` row's outcome (a transient row with the selfie,
  deleted after 3 days)

The PWA's Verified section (`ahavah-web/src/lib/verification-badges.ts`)
shows "Video selfie verified" when any of `verified_age`, `verified_gender`
or `verified_ethnicity` is true.

## Route

`POST /admin/users/<uuid>/verify-test-account`, body `{"reason": "..."}`
(`PostLifecycle`, 1 to 512 characters).

- `require_admin`, then `require_uuid`; unknown uuid 404.
- 409 `{"error": "not_a_tester"}` unless `roles` holds 'tester'; 409
  `{"error": "no_photos"}` without an approved photo.
- Writes the person and photo columns above (every approved photo counts as
  matched; there is no selfie, so no `verification_job` row) and clears
  `verification_required`.
- One `admin_audit_log` row, action `verify_test_account`, metadata
  `{reason, before, changed}`.
- Idempotent: a second call writes the same state; `changed` is false.
- 200 `{"ok": true, "changed": bool, "verification_tier": "bronze"}`.

`GET /admin/users/<uuid>` adds `video_selfie_verified` and
`verification_required` to `profile`, so the admin knows when to offer the
button.

## Admin

In the Actions tab, a Verification card with "Verify test account", shown
only when the account is a tester and not `video_selfie_verified`. It uses
`ActionDialog` with a required reason; visible at 390px (it changes nothing a
member sees). Type fields, `useVerifyTestAccount` mutation,
`verifyTestAccountShown` and the 409 message in `src/lib/drawer-actions.ts`,
node tests.

## Tests

API: a flagged unverified account stays out of the deck and map; flagged and
verified (level or tier) is back in; the route succeeds for a tester who then
appears in another tester's deck and shows the Verified signals on their
profile; non-tester 409; non-admin 403; unknown 404; audit row written;
repeat call is a no-op. Admin: tsc, node tests, next build.

## Rulings after review (12 Dec)

Ruling 1, one rule for the hold. What: an account is held while
`verification_required AND verification_level_id < 3` (3 is 'Photos', a
selfie that matched its photos). The tier is not read, so Gold from Stripe
alone does not lift a hold. One helper, `held_for_verification_sql` in
`commonsql`, is read by the deck, the map, `deck_base_sql`, introductions,
the newcomers push, the visitors list and the chat send gate. Why: the
surfaces disagreed (chat and visitors let 'Basics only' through, the deck
let nothing through), and 'Basics only' proves no face match. Cost if
wrong: a flagged account at 'Basics only' or Gold-only stays out of decks,
chat and visitors until it passes a photo-matched selfie; production has 0
flagged accounts above level 1 today, so nobody changes state on release.

Ruling 2, the tester role coming off undoes the route. What: removing
'tester' from an account whose last changing `verify_test_account` has no
`undo_verify_test_account` after it, and no real verification since (a
successful 'Photos' verification_job created after it, or `id_verified_at`
after it), puts back the level, tier, `verified_*` fields and which photos
were verified, as the route's audit row recorded them, in the same
transaction, audited as `undo_verify_test_account`. `verification_required`
is left as it is. Why: a member must never hold a pass they did not earn.
Cost if wrong: job rows are deleted after 3 days, so a real Bronze pass more
than 3 days old at the time of the role change cannot be seen and is undone;
the member then verifies again.

## Fixes after review

- 409 `no_photos` for an account with no approved photo.
- The route deletes the person's failed verification_job rows in the same
  transaction, so /check-verification does not report an old failure.
- Admin: the button also shows for a tester still held
  (`verification_required`); the phone note sits below it and names the
  desktop-only actions; the dialog body is one sentence.
