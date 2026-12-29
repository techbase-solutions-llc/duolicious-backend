Linear: TEC-2534

# Inactive profiles: pause after 12 months away, close after 2 years

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Status:** approved by the owner on 29 Dec 2026 with the suggested answer to every question below. Building.

**Goal:** A member who stops using Ahavah stays visible for a year, is told before anything changes, is paused (hidden, restored by any visit) at 12 months away, and has their account closed at 2 years away. The privacy page and terms say so.

**Architecture:** One new daily cron, `inactivityretention`, with four steps (pause notice, pause, closure notice, closure), all behind one switch that is off by default and a dry run that is on by default. A pause sets `activated = FALSE` and a new `person.inactivity_paused_at`, and keeps every session. Any authenticated request (`bump_presence`) or a sign-in brings the profile back. Closure hands the account to the existing deletion path (`deletion_requested_at`, 7-day grace, `pendingdeletion` cron). The old `autodeactivate2` module, which signs members out on every device (TEC-1832), is removed.

**Tech stack:** Flask API, Postgres (psycopg), `service/campaigns/outbox.py` for mail, `emails/base.py render()` with `title_image()`, Next.js web app for the privacy and terms pages.

**Spec:** Owner decision 1 Oct 2026 (TEC-1607: inactive profiles stay visible) and the owner's go on 29 Dec 2026 to write this plan, after a member asked support how often inactive profiles are cleared.

## Why these numbers

Read 29 Dec 2026 from official privacy policies:

| Service | Rule |
|---|---|
| Hinge | closes an account automatically after 2 years of inactivity |
| Tinder | closes an account automatically after 2 years of inactivity |
| Bumble | 4 years, from a summary of its policy; the exact wording was not confirmed |
| Feeld | closes an account that has stayed paused for 1 year |

None of them publishes a rule for hiding profiles after a set number of days; they rank active members first and show an activity label, which Ahavah already does (deck order, the crossing card, "Last here in [month]"). The UK ICO's storage limitation principle requires a retention period instead of keeping data forever, and France's CNIL told some online services in 2025 to set one for inactive accounts. Neither names a number of months for dating apps.

## Facts read from production, 29 Dec 2026

| Group | Count |
|---|---|
| Visible profiles (`activated`) | 140 |
| Online in the last 30 days | 90 |
| Away 30 to 90 days | 32 |
| Away 90 to 180 days | 16 |
| Away over 180 days | 2 |
| Longest away, visible | 195 days |
| Away over 11 months, any state | 0 |
| Pending deletion | 4 |
| Self-deactivated (hidden, not deleting) | 0 |

So the first pause notice would go out in about 5 months at the earliest. Nothing in this plan touches a member before then.

## Global constraints

- No em dashes. Sentence case. British spelling. Digits. No serial comma. Torah-observant believers, never Jewish framing.
- Every email renders through `emails/base.py render()` with a `title_image()` brand asset. No hand-rolled display type (CI guard `tests/test_email_templates_use_the_brand_shell.py`). The two new title images are rendered with the existing title script (see Rulings).
- The owner reads a proof of each email before the switch goes on. The switch and the dry run ship off and on respectively.
- No email during a rest period (`service/spotlight/restdays.py`): the cron holds and sends after.
- Never nest `api_tx`. No literal `%` in psycopg SQL.
- Staff, testers, admins, bots, banned members, admin-deactivated members and members with a paid entitlement that has not expired are never paused or closed.
- Logs carry ids, never addresses (the 23 Nov 2026 lesson in `autodeactivate2`).
- Commits by explicit path, `Refs: TEC-2534`, then `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## The rule, step by step

| Day away (from `last_online_time`) | What happens | Email |
|---|---|---|
| 351 | pause notice queued | "Your Ahavah profile will be paused on [date]" with one button, Open Ahavah |
| 365 | profile paused: `activated = FALSE`, `inactivity_paused_at = NOW()`, club counts down, sessions kept | none |
| any visit or sign-in while paused | profile back: `activated = TRUE`, `inactivity_paused_at = NULL`, club counts up | none |
| 700 | closure notice queued | "Your Ahavah account will close on [date]" with Open Ahavah to keep it |
| 730 | `deletion_requested_at = NOW()`; the existing 7-day grace applies; a sign-in in that week keeps the account (the TEC-2056 keep-account ask) | none |
| 737 | `pendingdeletion` removes the account as it does for a member who deleted | none |

A notice is sent once per away spell: `person.inactivity_notice_at` records it, and coming back clears it.

---

### Task 1: Migration and the pause and restore

**Files:**
- Create: `migrations/0109_inactivity_retention.sql`
- Modify: `service/person/__init__.py` (`bump_presence`)
- Modify: `service/person/sql/__init__.py` (the /check-otp person update)
- Test: `tests/test_inactivity_pause_restore.py`

**Interfaces:**
- Produces: columns `person.inactivity_paused_at TIMESTAMPTZ`, `person.inactivity_notice_at TIMESTAMPTZ`, `person.closure_notice_at TIMESTAMPTZ`; partial index on `inactivity_paused_at IS NOT NULL`.
- Produces: `restore_if_paused(tx, person_id) -> bool` in `service/person/__init__.py`.

- [ ] **Step 1: Failing tests**

```python
# tests/test_inactivity_pause_restore.py
from database import api_tx
from service.person import bump_presence


def _pause(pid):
    with api_tx() as tx:
        tx.execute("""UPDATE person SET activated = FALSE, inactivity_paused_at = NOW(),
                      last_online_time = NOW() - INTERVAL '400 days' WHERE id = %(i)s""", dict(i=pid))


def _row(pid):
    with api_tx('read committed') as tx:
        return tx.execute("SELECT activated, inactivity_paused_at, inactivity_notice_at FROM person WHERE id = %(i)s",
                          dict(i=pid)).fetchone()


def test_a_visit_brings_a_paused_profile_back(make_person):
    p = make_person(name='Paused')
    _pause(p['id'])
    bump_presence(p['id'])
    r = _row(p['id'])
    assert r['activated'] is True and r['inactivity_paused_at'] is None and r['inactivity_notice_at'] is None


def test_a_visit_leaves_a_member_who_hid_themselves_hidden(make_person):
    p = make_person(name='Hid')
    with api_tx() as tx:
        tx.execute("UPDATE person SET activated = FALSE WHERE id = %(i)s", dict(i=p['id']))
    bump_presence(p['id'])
    assert _row(p['id'])['activated'] is False


def test_a_visit_leaves_an_admin_deactivation_alone(make_person):
    p = make_person(name='Admin off')
    with api_tx() as tx:
        tx.execute("""UPDATE person SET activated = FALSE, admin_deactivated_at = NOW(),
                      inactivity_paused_at = NOW() WHERE id = %(i)s""", dict(i=p['id']))
    bump_presence(p['id'])
    assert _row(p['id'])['activated'] is False
```

A fourth test signs in a paused member through `/check-otp` and checks the same three columns, using the sign-in helper the existing `tests/test_presence_and_reactivation.py` uses.

- [ ] **Step 2: Run, expect failure** (`column "inactivity_paused_at" does not exist`)
- [ ] **Step 3: Migration**

```sql
-- migrations/0109_inactivity_retention.sql (TEC-2534)
ALTER TABLE person
  ADD COLUMN IF NOT EXISTS inactivity_paused_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS inactivity_notice_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS closure_notice_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx__person__inactivity_paused_at
  ON person (inactivity_paused_at) WHERE inactivity_paused_at IS NOT NULL;
```

- [ ] **Step 4: Restore on a visit.** `bump_presence` keeps its 10-minute throttle for the presence write. Before it, a second statement runs only for paused members and is a no-op read for everyone else:

```python
RESTORE_IF_PAUSED = """
    WITH restored AS (
        UPDATE person
           SET activated = TRUE, inactivity_paused_at = NULL,
               inactivity_notice_at = NULL, closure_notice_at = NULL
         WHERE id = %(id)s AND inactivity_paused_at IS NOT NULL
           AND admin_deactivated_at IS NULL AND deletion_requested_at IS NULL
        RETURNING id
    )
    UPDATE club SET count_members = count_members + 1
      FROM person_club
     WHERE person_club.club_name = club.name
       AND person_club.person_id IN (SELECT id FROM restored)
"""
```

The presence write also clears `inactivity_notice_at` and `closure_notice_at`, so a member who came back after a notice gets a fresh notice on a later spell.

- [ ] **Step 5: Restore on sign-in.** The /check-otp person update already sets `activated = TRUE` (outside a kept pending deletion). Add `inactivity_paused_at = NULL, inactivity_notice_at = NULL, closure_notice_at = NULL` to the same statement, and the club increment for a row that had `inactivity_paused_at` set.
- [ ] **Step 6: Run the new tests and `tests/test_presence_and_reactivation.py`; both pass.**
- [ ] **Step 7: Commit** `feat(retention): a paused profile comes back on any visit or sign-in`

### Task 2: The cron, dark

**Files:**
- Create: `service/cron/inactivityretention/__init__.py`, `service/cron/inactivityretention/sql.py`
- Modify: `service/cron/__init__.py` (register it), `service/campaigns/switches.py` (`inactivity_retention`: `AHAVAH_INACTIVITY_RETENTION_ENABLED`), `docker-compose.production.yml` (pass the switch through, default `0`; `DUO_CRON_INACTIVITY_RETENTION_DRY_RUN` default `true`), `service/cron/send_registry.py` (the two campaigns)
- Test: `tests/test_inactivity_retention_cron.py`

**Interfaces:**
- Consumes: Task 1 columns.
- Produces: `retention_once(tx, now) -> dict` returning `{notice: [ids], paused: [ids], closure_notice: [ids], closing: [ids]}`, so the dry run and the tests read the same thing.

**Who is eligible** (one SQL fragment shared by all four steps):

```sql
    p.admin_deactivated_at IS NULL
AND p.deletion_requested_at IS NULL
AND NOT ('bot' = ANY(p.roles)) AND NOT ('admin' = ANY(p.roles))
AND NOT {staff_or_tester}            -- the counted_member_sql helper the admin uses
AND NOT EXISTS (SELECT 1 FROM entitlement e
                 WHERE e.person_id = p.id AND (e.expires_at IS NULL OR e.expires_at > NOW()))
```

(The entitlement table and column names are checked against the schema in Step 1; the rule is the one in Global constraints.)

**Steps of one run, in this order, each its own transaction:**

1. Pause notice: eligible, `activated`, `last_online_time <= now - 351 days`, `inactivity_notice_at IS NULL`. Queue `inactivity_pause_notice` (exempt, see question 2) with the pause date in the payload; stamp `inactivity_notice_at` in the same transaction.
2. Pause: eligible, `activated`, `last_online_time <= now - 365 days`, `inactivity_notice_at <= now - 14 days`. A member whose notice went late (rest period, bounce) is paused 14 days after the notice, never sooner.
3. Closure notice: eligible, `last_online_time <= now - 700 days`, `closure_notice_at IS NULL`. Queue `inactivity_closure_notice`; stamp `closure_notice_at`.
4. Closure: eligible, `last_online_time <= now - 730 days`, `closure_notice_at <= now - 30 days`. Set `activated = FALSE, deletion_requested_at = NOW()` and withdraw Spotlight as the self-delete route does (`withdraw_member(tx, id, 'inactivity')`).

Dry run: computes the four lists, logs counts and ids, writes nothing and queues nothing (the send guard's `dry_run()` wraps it, as in `autodeactivate2`). Switch off: the cron logs that it is off and returns.

- [ ] **Step 1: Failing tests**, one per row of the rule table plus: a paid member is never touched; a tester is never touched; an admin-deactivated member is never touched; a second run the same day changes nothing; the dry run writes nothing; with the switch off nothing runs; no step runs inside a rest period window for mail (steps 1 and 3 hold, steps 2 and 4 wait for their notice).
- [ ] **Step 2: Run, expect import failure**
- [ ] **Step 3: Implement** the module on the `autodeactivate2` pattern (`print_stacktrace`, random start delay), polling once a day (`DUO_CRON_INACTIVITY_RETENTION_POLL_SECONDS`, default 86400).
- [ ] **Step 4: Tests pass; the full suite's failure list matches the base commit's** (257 fail locally on unchanged code; compare lists as on TEC-2510).
- [ ] **Step 5: Commit** `feat(retention): the daily inactivity job, off and in dry run`

### Task 3: The two emails

**Files:**
- Create: `emails/inactivity_notice.py` (both emails, one module), `emails/assets/title-paused-soon(.png|-wht.png)`, `emails/assets/title-closing-soon(.png|-wht.png)`
- Modify: `scripts/send_proofs.py` (both proofs)
- Test: `tests/test_inactivity_notice_email.py`

**Title images:** a Claude Design brief for two title images in the existing title set ("Your profile is resting soon" style; final words below), then /handoff. No hand-drawn type.

**Copy (draft; `/copy-pass` before the proof):**

Pause notice, subject: `Your Ahavah profile will be paused on [date]`

> Shalom [first name],
>
> You have not opened Ahavah for almost a year. On [date] we will pause your profile, so members will stop seeing it in Discover and on the map.
>
> Opening Ahavah before then keeps your profile up. If it is paused, opening Ahavah at any time brings it back, with your photos, matches and messages as you left them.
>
> [Open Ahavah]

Closure notice, subject: `Your Ahavah account will close on [date]`

> Shalom [first name],
>
> You have not opened Ahavah for almost 2 years. On [date] we will close your account and delete your profile, photos and messages.
>
> If you would like to keep it, open Ahavah before then.
>
> [Open Ahavah]

- [ ] **Step 1: Failing tests:** each renders through `render()` with its title image; the date is in the member's words (`3 March 2028`, no time); the button opens `https://ahavah.app/`; no em dash; the brand-shell guard passes.
- [ ] **Step 2: Implement; tests pass.**
- [ ] **Step 3: Commit** `feat(retention): the pause and closure notices, behind the switch`

### Task 4: Retire `autodeactivate2`

**Files:**
- Delete: `service/cron/autodeactivate2/` (module, sql, template)
- Modify: `service/cron/__init__.py`, `docker-compose.production.yml` (drop its two variables and the comment that names it), `service/person/__init__.py` and `service/api/decorators.py` comments that name it
- Test: existing suite; a grep test that nothing imports `autodeactivate2`

Reason: it is the only code that signs a member out on every device and needs an email code to come back (TEC-1832). It has run in dry run since 1 Oct. Keeping it means one wrong environment value re-hides members at 30 days, against the 1 Oct decision.

- [ ] **Step 1: Remove; suite failure list unchanged.**
- [ ] **Step 2: Commit** `chore(retention): remove the 30-day dormancy job; the yearly pause replaces it`

### Task 5: Privacy page and terms (ahavah-web)

**Files:**
- Modify: `src/app/privacy/page.tsx` (the `retention` section)
- Modify: `src/app/terms/page.tsx` (a short clause where account termination is covered; if no such section exists, under the account section)

**Retention, new text (draft; `/copy-pass` and the owner's read before release):**

> Account data stays while you use Ahavah. If you do not open Ahavah for 12 months, we email you, then pause your profile so members stop seeing it; opening Ahavah brings it back. If you do not open Ahavah for 2 years, we email you 30 days ahead, then close your account and delete it within 7 days. When you delete your account yourself, deletion is permanent within 30 days. Anonymised aggregate analytics may be retained beyond that.

**Terms clause (draft):**

> We may pause a profile after 12 months without use and close an account after 2 years without use. We email you before either happens.

- [ ] **Step 1: Edit both pages; the web app's checks and build pass; read both at 390 and 1440.**
- [ ] **Step 2: Commit** in ahavah-web: `docs(privacy): the retention rule for accounts not used for a year or more` with `Refs: TEC-2534`

### Task 6: Release, dark

- [ ] Merge the API branch to `ahavah/main` (`--ff-only` or `--no-ff`), push; `deploy-ahavah.yml` applies migration 0109 and rebuilds.
- [ ] Check `https://api.ahavah.app/health` and the cron log: `inactivityretention` logs that the switch is off.
- [ ] Turn on the dry run only (switch on, dry run on) for one day with the owner's go; read the log: expected four empty lists while nobody is past 351 days.
- [ ] Send both proofs to the owner (`scripts/send_proofs.py`).
- [ ] After the owner's read and go: dry run off. With today's figures, the first notice is months away.
- [ ] Release the privacy and terms change on the web app at the same time as the dry run goes off, so the policy is published before the job can act.
- [ ] Close TEC-2534 with the commits; record the switch state in the Ahavah state memory.

## Questions for the owner (answered 29 Dec 2026: every suggestion approved)

1. **Numbers.** 12 months to pause and 2 years to close, with notices 14 and 30 days ahead. Different numbers change only constants.
2. **Who gets the notices.** We suggest every eligible member, including those who unsubscribed from news, because it is about their account (sent as exempt mail, as the deletion email is). Bounced or suppressed addresses still get nothing.
3. **Paid members.** We suggest never pausing or closing a member whose paid access has not expired. A lapsed subscriber is treated like everyone else.
4. **Existing conversations.** While paused, the member is hidden from Discover, the map and introductions. We suggest their existing matches keep the conversation, as with any member who is away; Task 1 checks what the chat code does today for an `activated = FALSE` peer and keeps it that way unless you say otherwise.
5. **Removing `autodeactivate2`.** We suggest removing it (Task 4). Say if you would rather keep it switched off.
6. **A welcome back note.** Not in this plan. A paused member who returns sees the app as normal. A note would be a new screen and needs a design first.

## Rulings made during the build (29 Dec 2026)

- **Title images.** Rendered with `ahavah-web/scripts/render-title-png.mjs` (the Ultra face, headless Chrome), the way every title in the set is made, in place of a Claude Design round trip. Width 528, as the other titles. Cost if wrong: two PNGs to replace.
- **The date a notice names.** `act_date()`: the anniversary (day 365 or 730), or 14 or 30 days after the notice if that is later. The pause and closure queries hold to the same two rules, so the date in the email is the date it happens.
- **Stamps compared with last_online_time.** A notice counts only if it was stamped since the member was last here, so a member who comes back (by the web or the chat socket) starts a fresh cycle with no stamp to clear.
- **last_online_time is stored without a zone, in UTC.** The notice query returns it `AT TIME ZONE 'UTC'`. The comparisons in SQL rely on the database's zone being UTC, as it is in the production image.
- **Question 4, conversations.** Today a hidden member's threads are hidden from their matches' inboxes (`INBOX_THREAD_HIDDEN_SQL`, `NOT peer.activated`) and every message is kept; they reappear when the member returns. Kept as it is, as the plan said. Showing them to matches while a member is paused is a one-line change to that query, if the owner wants it.

## Not in this plan

- An away marker on map pins (raised 28 Dec; a separate design item).
- Any change to the 30-day ordering, the crossing card or the "Last here in [month]" label.
