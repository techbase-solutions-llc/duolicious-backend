Linear: TEC-2396

# Possible test accounts: contract (TEC-2396)

## Why

On 11 Dec 2026 a test account was matching real members. Every account with
the `tester` role is kept apart from members (service/testers.py), but this
one, Sarah (#209), was never marked: it was made on 3 Dec, before tester
links (TEC-2355), and its email is not a Labs address. It shares a network
address with Favour's Daniel account (#208), which is a tester. The owner
approved a warning so staff catch such an account within a day.

## The rule

An account is a **possible test account** when all hold:

- it does not have the `tester` role and is not waiting out a deletion;
- it has a `duo_session` row whose `ip_address` equals the `ip_address` of a
  `duo_session` row of an account that has the `tester` role;
- the pair (account, tester) has not been cleared with "Not a tester".

One row per (account, tester) pair, with `last_seen` = the later of the two
accounts' newest session times on a shared address (use whatever timestamp
column duo_session has for that; read the base schema in database/ to find
it). Staff without the tester role (admin, mod) are included as candidates:
a staff account used for testing needs the tester role too.

Addresses never leave the API: no route returns an address, and none is
logged.

## API (ahavah-api)

- Migration `0108_possible_tester_clear.sql`:
  `possible_tester_clear (person_id INT REFERENCES person(id) ON DELETE CASCADE,
  tester_id INT REFERENCES person(id) ON DELETE CASCADE, cleared_by TEXT NOT NULL,
  cleared_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY (person_id, tester_id))`.
  Idempotent; its test applies only its own file. If an index on
  `duo_session (ip_address)` does not exist and the query needs it, add one
  with `CREATE INDEX IF NOT EXISTS` (the table is small; say in the report how
  many rows the plan expects to scan).
- `service/admin/possible_testers.py`: `list_possible(tx) -> list[dict]` and
  `count_possible(tx) -> int` (count of distinct accounts).
- `GET /admin/possible-testers` (admin): `{"accounts": [{"uuid", "name",
  "email", "joined", "last_seen", "testers": [{"uuid", "name"}]}]}`, one
  entry per account with every tester it shares an address with, newest
  `last_seen` first.
- `POST /admin/possible-testers/<uuid>/clear` (admin): clears every current
  pair for that account; audited with `record_audit` (action
  `possible_tester.clear`). 200 `{"ok": true}`; 404 for an unknown uuid.
- Overview: add `possible_testers` (the count) to the response the Needs you
  block reads (service/api/admin/overview_routes.py), beside
  `motw_never_featured`.
- Marking uses the existing PATCH /admin/users/<uuid>/roles; once marked, the
  account drops out of the list by the rule.
- Tests: the rule (shared address flags, different address does not, a
  marked account drops out, a cleared pair drops out, a new tester on the same
  address flags it again, a leaving account is not listed, no address in any
  response), the routes (admin only, 404), the overview count, the migration.

## Admin (ahavah-admin)

- Overview, Needs you: when `possible_testers` > 0, a line "N accounts share a
  network address with a test account. Check them on the Users tab." that
  links to `/?tab=users&view=possible-testers` (or scrolls to the card); one
  account reads "1 account shares ...". Nothing when 0.
- Users tab: a "Possible test accounts" card above the Tester links card,
  shown only when the list is not empty, using existing primitives. Each row:
  name, email, joined, "Shares an address with Daniel" (names of the testers,
  each opening that tester's panel), last seen (Barbados time), and:
  - Open (opens the account's panel, as the users list does);
  - Mark as tester (opens the existing Grant tester dialog for that account,
    reason prefilled "Shares a network address with <tester names>");
  - Not a tester (confirm dialog: "Clear this account? It stays a member and
    leaves this list. It comes back only if it shares an address with another
    test account." buttons "Clear it" and "Keep it").
- Copy rules: sentence case, British spelling, digits, no serial comma, no em
  dashes, no exclamation marks, never "dating".
- Works at 390px without sideways scrolling, light and dark.
- Types, fetchers, query and mutations beside the tester links ones; tests in
  the repo's style.
