-- 0104_push_tap_waiting_note_source.sql (TEC-2277)
-- The push that carries the owner's note (TEC-2266) lands on
-- /matches?src=wnpush, and the web app posts that tap to POST /push-taps as
-- it does for every other push. push_tap.src allows wnpush beside the rest.
--
-- Additive and idempotent, as the deploy needs. Never edit once shipped; a
-- change is the next number.

-- The constraint swap takes a lock: give up rather than queue sign-ins.
SET lock_timeout = '5s';

ALTER TABLE push_tap
  DROP CONSTRAINT IF EXISTS push_tap_src_check,
  ADD CONSTRAINT push_tap_src_check
    CHECK (src IN ('qpush', 'mpush', 'lpush', 'mmalert', 'mmintro', 'mmtold',
                   'apush', 'lwpush', 'nnpush', 'uspush', 'wnpush'));

RESET lock_timeout;
