-- 0105_report_outcome_action_taken.sql (TEC-2352)
-- The admin's Resolve dialog offers outcomes that are true: Dismiss and
-- Action taken (admin clean-up plan, 8 Dec 2026). Warned and Deactivated
-- recorded a word and did nothing, so the dialog stops offering them; they
-- stay allowed here so the reports already resolved with them keep their
-- outcome. person_report.outcome allows action_taken beside the rest.
--
-- Additive and idempotent, as the deploy needs. Never edit once shipped; a
-- change is the next number.

-- The constraint swap takes a lock: give up rather than queue reports.
SET lock_timeout = '5s';

ALTER TABLE person_report
  DROP CONSTRAINT IF EXISTS person_report_outcome_check,
  ADD CONSTRAINT person_report_outcome_check
    CHECK (outcome IN ('dismissed', 'warned', 'deactivated', 'action_taken'));

RESET lock_timeout;
