-- 0109_inactivity_retention.sql (TEC-2534)
-- Members who stop using Ahavah: a notice at 351 days away, a pause at 365
-- (hidden, every session kept, any visit or sign-in brings it back), a
-- closure notice at 700 and the account handed to the 7-day deletion grace at
-- 730. Plan: docs/superpowers/plans/2026-12-29-inactive-profile-retention.md.
--
-- inactivity_paused_at   set while the daily job has the profile paused. A
--                        member who hid their own profile (activated FALSE,
--                        this NULL) stays hidden on a visit.
-- inactivity_notice_at   when the pause notice was queued. A notice older than
--                        last_online_time belongs to an earlier spell away and
--                        no longer counts, so a member who came back gets a
--                        fresh notice next time.
-- closure_notice_at      the same for the closure notice.
--
-- Additive and idempotent, as the deploy needs. Never edit once shipped; a
-- change is the next number.

ALTER TABLE person
  ADD COLUMN IF NOT EXISTS inactivity_paused_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS inactivity_notice_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS closure_notice_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx__person__inactivity_paused_at
  ON person (inactivity_paused_at) WHERE inactivity_paused_at IS NOT NULL;
