-- 0108_possible_tester_clear.sql (TEC-2396)
-- Possible test accounts. An account that is not a tester and shares a
-- duo_session address with one that is shows on Admin > Users, so staff can
-- mark it a tester or clear it. A row here is one pair staff cleared with
-- "Not a tester": that account is not listed for that tester again. Another
-- tester on the same address is a new pair and lists it again.
-- Contract: docs/superpowers/plans/2026-12-11-possible-testers-contract.md.
--
-- No index on duo_session (ip_address): the list reads the testers'
-- sessions by person_id and hashes every other session once. On 20,000
-- sessions over 2,000 accounts the count took under 5 ms, and the planner
-- chose that sequential scan with an address index in place too.
--
-- Additive and idempotent, as the deploy needs. Never edit once shipped; a
-- change is the next number.

CREATE TABLE IF NOT EXISTS possible_tester_clear (
  person_id   INT          REFERENCES person(id) ON DELETE CASCADE,
  tester_id   INT          REFERENCES person(id) ON DELETE CASCADE,
  cleared_by  TEXT         NOT NULL,
  cleared_at  TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
  PRIMARY KEY (person_id, tester_id)
);
