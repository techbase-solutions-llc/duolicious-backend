-- 0107_tester_link.sql (TEC-2355)
-- Tester sign-up links. Staff make a link in the admin (ahavah.app/t/<code>)
-- and send it to testers; an account that finishes sign-up carrying the code,
-- or claims it while signed in, gets the 'tester' role in the same
-- transaction, so it is never counted, emailed or shown as a member.
-- Contract: docs/superpowers/plans/2026-12-09-tester-link-contract.md.
--
-- code is secrets.token_urlsafe(18), 24 url-safe characters. It is a bearer
-- secret: only the admin's list shows it, inside the link.
-- Revoking a link stops it granting; accounts it already marked keep the role.
--
-- Additive and idempotent, as the deploy needs. Never edit once shipped; a
-- change is the next number.

CREATE TABLE IF NOT EXISTS tester_link (
  id              BIGSERIAL    PRIMARY KEY,
  code            TEXT         NOT NULL UNIQUE,
  label           TEXT         NOT NULL CHECK (length(btrim(label)) BETWEEN 1 AND 80),
  created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
  created_by      TEXT         NOT NULL,
  revoked_at      TIMESTAMPTZ,
  claims          INT          NOT NULL DEFAULT 0,
  last_claimed_at TIMESTAMPTZ
);
