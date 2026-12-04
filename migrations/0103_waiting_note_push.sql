-- 0103_waiting_note_push.sql (TEC-2266)
-- "Write to them" also goes as a push to a member with push on
-- (service/admin/waiting_note.py). The note row records what became of its
-- push, so a held one is sent once and only once.
--
--   push_state  NULL  no push was tried: the note is older than this
--                     change, or the switch was off when it was sent.
--               held  waiting for the member's quiet hours or a rest period
--                     to pass; the waitingnotepush cron sends it.
--               sent  claimed for a push. The claim is written before the
--                     push, so a crash between the two loses one push and
--                     never sends two.
--               none  no device took it, the member has news and
--                     suggestions off, or it was held past 24 hours.
--   push_at     when push_state last changed.
--
-- Additive and idempotent, as the deploy needs. Never edit once shipped; a
-- change is the next number.

SET lock_timeout = '5s';

ALTER TABLE waiting_note
  ADD COLUMN IF NOT EXISTS push_state TEXT
    CHECK (push_state IS NULL OR push_state IN ('held', 'sent', 'none')),
  ADD COLUMN IF NOT EXISTS push_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx__waiting_note__push_held
  ON waiting_note (sent_at) WHERE push_state = 'held';

RESET lock_timeout;
