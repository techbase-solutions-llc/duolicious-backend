Linear: TEC-2352

Changed 8 Dec, during the build: item 3's `switch` has one name outside `switches.py`, `community_weekly`; `referral_intro_cron` was dropped (the referral row names `referral_member`). Nothing else changed.

# Admin clean-up: what the API sends (contract)

The API side of `ahavah-admin/docs/superpowers/plans/2026-12-08-admin-cleanup.md`, on branch `admin-cleanup-tec-2352` of the API. Every route below already exists and keeps its current fields; this adds fields and one refusal. No route is removed and no route is new.

All routes are admin only (403 otherwise). Timestamps are ISO 8601 strings with an offset, or null. Counts are integers.

Until the API is released, the live API sends none of the new fields. Read each one as optional and treat a missing field as "not known yet": show nothing, never a 0.

## 1. Photos waiting for a person (sidebar badge)

`GET /admin/moderation/text` (the sidebar already loads it for the held notes badge) gains:

| Field | Type | Meaning |
|---|---|---|
| `photos_waiting` | int | Approved photos the detector saw no face in and no person has confirmed (`moderation_status = 'approved'`, `face_count = 0`, `face_confirmed_at IS NULL`). Staff photos count, as on the Moderation tab. |

It is the same number as `approved_no_face.photos` on `GET /admin/moderation/photos`, which the Moderation tab already reads. The badge opens Moderation, Photos, filter `approved_no_face`. Approve (`POST /admin/moderation/photos/<photo_uuid>/approve`) sets `face_confirmed_at`, so the count falls by one.

## 2. Send guard state

`GET /admin/growth/push` and `GET /admin/system/health` both gain `send_guard`:

```json
"send_guard": {
  "halted": true,
  "email": { "halted": true,  "halts": [ { "scope": "all", "kind": null, "since": "2026-12-08T14:02:11+00:00", "reason": "..." } ] },
  "push":  { "halted": false, "halts": [] },
  "redis": "ok"
}
```

| Field | Type | Meaning |
|---|---|---|
| `halted` | bool | Email or push has any halt open. |
| `email.halted`, `push.halted` | bool | That channel has any halt open. |
| `*.halts[]` | list | One per open halt, oldest first. |
| `*.halts[].scope` | `"all"` or `"kind"` | `all`: every non-essential send on the channel stops (sign-in codes still go). `kind`: one campaign or push stops. |
| `*.halts[].kind` | string or null | The stopped campaign or push key when `scope` is `kind`; it matches a `senders[].key` in item 3 where one exists. |
| `*.halts[].since` | ISO string | When the halt was set. |
| `*.halts[].reason` | string | Why, as the guard wrote it (for example a ceiling crossed). Show as given. |
| `redis` | `"ok"` or `"unreachable"` | Halts come from Postgres and from Redis. With Redis unreachable only the halts Postgres holds are listed (the guard cron copies each halt there within a minute). |

The clear route exists and stays as it is: `POST /admin/system/mail-guard/clear` with body `{"channel": "email" | "push", "kind": "<key>"}` to clear one kind, or `{"channel": "email" | "push", "all": true}` to clear the channel-wide halt. Give exactly one of `kind` and `all`; otherwise 400. Answer `{"cleared": true}` when there was a halt to clear, `{"cleared": false}` when there was none. Audited as `mail_guard.clear`. A halt never clears itself.

## 3. Every campaign and push

`GET /admin/growth/push` gains `senders`, one row per member email and automatic push the API can send, in a fixed order (emails first, then pushes; within each, automatic before by hand):

```json
"senders": [
  { "key": "e2", "label": "Weekly community email", "channel": "email", "trigger": "automatic",
    "switch": "community_weekly", "on": true, "sends_30d": 404, "last_sent_at": "2026-12-07T12:00:03+00:00" }
]
```

| Field | Type | Meaning |
|---|---|---|
| `key` | string | The campaign key in the send logs. Unique within a channel; a few keys exist on both channels (`match_reminder`, `message_reminder`, `questions_launch`, `like`, `match`), so key on `channel` + `key`. |
| `label` | string | Plain name, sentence case, British spelling. Show as given. |
| `channel` | `"email"` or `"push"` | |
| `trigger` | `"automatic"` or `"by_hand"` | `automatic`: a cron or a member's action sends it. `by_hand`: it goes only when an admin presses Send or a script is run. |
| `switch` | string or null | The code name of its own switch in `service/campaigns/switches.py` (or `community_weekly` for the weekly email's cron switch, which is outside it). Null when it has no switch. |
| `on` | bool | Whether it can send now: its own switch and any feature switch it also needs (questions, gatherings, Together, matchmaker) are all on. True when it has no switch. For a by-hand row, true means a press would send. |
| `sends_30d` | int or null | Sends in the last 30 days. Email: messages accepted by the mail provider (`email_outbox.state = 'accepted'`, `sent_at` in 30 days), members and non-members alike. Push: members logged in `push_send_log`. Null for the 4 real-time pushes (new like, match, chat message, profile view), which no log counts. |
| `last_sent_at` | ISO string or null | The latest such send, all time; null when never, or not counted. |

The list covers every key in the send logs except bookkeeping rows (`:missed`, `:failed`, `:pending`) and leaves out sign-in codes, receipts, owner alerts and the owner's own one-off notes. The keys, as built (labels come from the response, not this file):

- Email, automatic: `e2`, `welcome`, `referral`, `friend_joined`, `likes_waiting`, `one_photo`, `profile_views`, `push_nudge`, `match_reminder`, `message_reminder`, `like`, `match`, `message`, `e4`, `e5`, `photo_removed`, `unfinished_signup`, `questions_launch`, `event_confirm`, `event_reminder`, `event_change`, `event_cancelled`, `event_digest`, `event_place_cancelled`, `event_manage`, `event_organiser_note`, `event_host_refused`, `event_join_invite`, `mm_alert`, `mm_intro`, `mm_visitor_confirm`, `mm_visitor_alert`, `mm_recommend`, `mm_mentor_invite`, `together_answered`, `together_ready`, `together_summary`.
- Email, by hand: `e1`, `e1_push_off`, `e3`, `e6`, `spotlight_note`.
- Push, automatic: `question`, `match_question`, `questions_launch`, `match_reminder`, `message_reminder`, `likes_waiting_push`, `newcomers_push`, `us_game_push`, `gathering_reminder`, `new_guests`, `match_played`, `card_push`, `like`, `match`, `chat_message`, `profile_view`.
- Push, by hand: `spotlight_push`, `composer`, `reactivation`.

`auto_pushes` on the same response stays as it is.

## 4. Live payments present

`live_payments` (bool): true when any Stripe event on file is live mode (`livemode` true), the rule Paying members already uses. False while every event is a test-mode one. Hide Paying members, Premium adds and Subscriptions while it is false.

Sent top level on `GET /admin/overview`, `GET /admin/economy/ledger`, `GET /admin/economy/entitlements` and `GET /admin/economy/subscriptions`, so the Economy tab knows on whichever sub-tab it opens.

## 5. Opted-in members never featured

`motw_never_featured` (int) on `GET /admin/overview` (top level) and `GET /admin/growth/stats` (top level): members (the item 6 rule) with Spotlight on who have never had a published member of the week card and who have no member of the week card open now (awaiting the member, awaiting artwork, in review, scheduled or posting). An open welcome card does not count, as on the suggestions list. It counts consent only; the suggestions list (`GET /admin/growth/spotlight/suggest`) still applies the other rules (verified, 18 or over, approved photo, not reported, not featured in 30 days), so it may offer fewer.

## 6. One member count

The field is `member_total` (int). Use it wherever a tab says "members".

The rule: activated, not staff or a tester (roles admin, mod, tester), not deactivated by an admin, not a staff or test address, and not leaving (no deletion requested). Until now the rule did not leave out members who had asked to be deleted; it now does, so `member_total` falls by those (4 on 8 Dec). The same rule now governs every figure built on it: Overview's Members card and sparkline, Growth's members by gender and opted in, the push tile's `members`, verification tiers and Users, Waiting on a reply.

Sent on:

| Route | Where |
|---|---|
| `GET /admin/overview` | `kpis.member_total` (already read) |
| `GET /admin/growth/stats` | top level `member_total`; `members_by_gender[].members` (one row per gender on file) sum to it |
| `GET /admin/growth/push` | top level `member_total` (equal to `members` there) |
| `GET /admin/users` | top level `member_total` |
| `GET /admin/economy/entitlements` | top level `member_total` |

Other people counts keep their own names and meanings: `person_total` (every non-admin account), `premium_holders`, the Users list `total` (rows on the list, waitlist and beta included). Do not label them "members".

## 7. Held notes

`POST /admin/moderation/text/<kind>/<id>/approve` now answers **409 `{"error": "introductions_off"}`** unless the matchmaker and its introductions are both on (`matchmaker_live` and `matchmaker_introductions`), the same rule as `canApprove` in the admin (`GET /matchmaker/status` `live` and `introductions`). Nothing is sent, nothing changes and no audit row is written. Reject is unchanged and works either way.

## 8. Audit lists

Already sent, no change: `GET /admin/audit-log` returns `actors` (string list, every actor address on file, sorted, up to 500) and `actions` (string list, every action code, sorted, up to 500), all time and independent of the filters. Send the chosen actor back as `actor=` (whole address, any case) and the action as `action=` (exact code).

## 9. Report outcomes

`POST /admin/reports/<report_key>/resolve` accepts `outcome` `"dismissed"` or `"action_taken"` (new), with `note` (string, up to 1,000 characters, optional). `"warned"` and `"deactivated"` stay accepted, so the live admin keeps working and old reports keep their outcome. A database migration (0105) widens the check on `person_report.outcome`. `GET /admin/reports` already returns each report's `outcome`, `note`, `resolved_at` and `resolved_by_name`.
