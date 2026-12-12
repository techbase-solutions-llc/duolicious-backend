"""Possible test accounts (TEC-2396; contract
docs/superpowers/plans/2026-12-11-possible-testers-contract.md).

An account is a possible test account when all hold:

- it does not have the tester role and is not waiting out a deletion
  (staff without the tester role are included: a staff account used for
  testing needs the role too);
- it has a signed-in duo_session row whose ip_address equals that of a
  signed-in duo_session row of an account with the tester role (an
  unfinished sign-in counts on neither side: anyone can ask for a code for
  any address, from any network);
- staff have not cleared that pair with "Not a tester"
  (possible_tester_clear, migration 0108).

Each takes the caller's transaction: the api connection lock is not
reentrant, so none opens its own.

  list_possible   one entry per account, with every tester it shares an
                  address with, newest last_seen first
  count_possible  how many accounts the list holds (the Overview's Needs
                  you line)
  clear           "Not a tester": clears every current pair of one account

Addresses never leave this module: they are compared in SQL and no query
here selects one, so no response, log line or audit row can carry one.

duo_session has no start or last-used column. A row's session_expiry is
set once, by its default, to the moment it was made plus 6 months, and
nothing moves it, so a session's time is session_expiry less 6 months
(naive UTC, as the column is). Where the day of the month does not exist 6
months on (31 Aug to 28 Feb), the time reads up to 3 days early.
"""
from __future__ import annotations

from service.admin.jsonrow import iso
from service.admin.queries.members import not_leaving_sql
from service.testers import tester_sql

# Every (account, tester) pair by the rule, with last_seen: the later of the
# two accounts' newest signed-in sessions on an address they share. `{only}` narrows
# the candidate side to one account.
_PAIRS = """
    tester_address AS (
        SELECT s.ip_address, s.person_id AS tester_id, max(s.session_expiry) AS expiry
          FROM duo_session s
          JOIN person t ON t.id = s.person_id
         WHERE {is_tester} AND s.signed_in AND s.ip_address IS NOT NULL
         GROUP BY s.ip_address, s.person_id
    ),
    pair AS (
        SELECT s.person_id, ta.tester_id,
               GREATEST(max(s.session_expiry), max(ta.expiry)) - INTERVAL '6 months' AS last_seen
          FROM tester_address ta
          JOIN duo_session s ON s.ip_address = ta.ip_address
          JOIN person p ON p.id = s.person_id
         WHERE s.signed_in
           AND NOT {is_candidate_tester}
           AND {not_leaving}
           {only}
           AND NOT EXISTS (SELECT 1 FROM possible_tester_clear c
                            WHERE c.person_id = s.person_id AND c.tester_id = ta.tester_id)
         GROUP BY s.person_id, ta.tester_id
    )
"""


def _pairs(only: str = '') -> str:
    return _PAIRS.format(is_tester=tester_sql('t'), is_candidate_tester=tester_sql('p'),
                         not_leaving=not_leaving_sql('p'), only=only)


_Q_LIST = f"""
    WITH {_pairs()}
    SELECT p.uuid::text AS uuid, p.name, p.email, p.sign_up_time AS joined,
           max(pr.last_seen) AS last_seen,
           json_agg(json_build_object('uuid', t.uuid::text, 'name', t.name)
                    ORDER BY t.name, t.id) AS testers
      FROM pair pr
      JOIN person p ON p.id = pr.person_id
      JOIN person t ON t.id = pr.tester_id
     GROUP BY p.id
     ORDER BY max(pr.last_seen) DESC, p.id
"""

_Q_COUNT = f"""
    WITH {_pairs()}
    SELECT count(DISTINCT person_id)::int AS n FROM pair
"""

_Q_CLEAR = f"""
    WITH {_pairs('AND s.person_id = %(p)s')},
    cleared AS (
        INSERT INTO possible_tester_clear (person_id, tester_id, cleared_by)
        SELECT person_id, tester_id, %(by)s FROM pair
        ON CONFLICT (person_id, tester_id) DO NOTHING
        RETURNING tester_id
    )
    SELECT t.uuid::text AS uuid
      FROM cleared c JOIN person t ON t.id = c.tester_id
     ORDER BY t.id
"""


def list_possible(tx) -> list[dict]:
    """Every possible test account, newest last_seen first."""
    return [dict(uuid=r['uuid'], name=r['name'], email=r['email'], joined=iso(r['joined']),
                 last_seen=iso(r['last_seen']), testers=list(r['testers']))
            for r in tx.execute(_Q_LIST).fetchall()]


def count_possible(tx) -> int:
    """How many distinct accounts list_possible holds."""
    return int(tx.execute(_Q_COUNT).fetchone()['n'])


def clear(tx, person_id: int, cleared_by: str) -> list[str]:
    """Clear every current pair of the account: it leaves the list until it
    shares an address with another tester. Returns the uuids of the testers
    whose pairs this cleared (none when nothing was listed)."""
    return [r['uuid'] for r in tx.execute(_Q_CLEAR, dict(p=person_id, by=cleared_by)).fetchall()]
