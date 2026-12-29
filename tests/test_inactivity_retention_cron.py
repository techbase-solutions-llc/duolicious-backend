"""The inactivity rule (TEC-2534): notice at day 351, pause at 365, closure
notice at 700, closure at 730, counted from last_online_time.

The test database is shared, so every assertion is about the test's own
people: membership in the run's lists, never equality with them."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from database import api_tx
from service.cron import inactivityretention as job
from smtp import guard

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture(autouse=True)
def _switch_on_and_no_caps(monkeypatch):
    monkeypatch.setenv('AHAVAH_INACTIVITY_RETENTION_ENABLED', '1')
    monkeypatch.setattr(job, 'MAX_NOTICES', 100_000)
    monkeypatch.setattr(job, 'MAX_PAUSES', 100_000)
    monkeypatch.setattr(job, 'MAX_CLOSURES', 100_000)


def _mailable(make_person, name: str, *, away_days: float, **cols) -> int:
    from uuid import uuid4
    p = make_person(name=name, email=f'inactive-{uuid4()}@ahavah-test.invalid')
    sets = dict(last_online_time=NOW - timedelta(days=away_days), **cols)
    assignments = ', '.join(f'{k} = %({k})s' for k in sets)
    with api_tx() as tx:
        tx.execute(f'UPDATE person SET {assignments} WHERE id = %(id)s', dict(sets, id=p['id']))
    return p['id']


def _person(pid: int) -> dict:
    with api_tx('read committed') as tx:
        return tx.execute("""SELECT activated, inactivity_paused_at, inactivity_notice_at,
                                    closure_notice_at, deletion_requested_at
                               FROM person WHERE id = %(i)s""", dict(i=pid)).fetchone()


def _outbox(pid: int) -> list[dict]:
    with api_tx('read committed') as tx:
        return tx.execute("""SELECT campaign, campaign_id, exempt, unsub_scope, payload
                               FROM email_outbox WHERE person_id = %(i)s ORDER BY id""",
                          dict(i=pid)).fetchall()


def _sessions(pid: int) -> int:
    with api_tx('read committed') as tx:
        return tx.execute('SELECT count(*) AS n FROM duo_session WHERE person_id = %(i)s',
                          dict(i=pid)).fetchone()['n']


def _run(now=NOW):
    return job.run_once(now, dry=False)


# --- the pause --------------------------------------------------------------

def test_nothing_happens_at_day_350(make_person):
    pid = _mailable(make_person, 'Day350', away_days=350)
    out = _run()
    assert all(pid not in ids for ids in out.values())
    assert _outbox(pid) == []


def test_day_351_queues_the_pause_notice_and_stamps_it(make_person):
    pid = _mailable(make_person, 'Day351', away_days=351.1)
    out = _run()
    assert pid in out['pause_notice'] and pid not in out['pause']
    rows = _outbox(pid)
    assert [r['campaign'] for r in rows] == ['inactivity_pause_notice']
    assert rows[0]['exempt'] is True and rows[0]['unsub_scope'] == 'account'
    assert _person(pid)['inactivity_notice_at'] is not None
    assert _person(pid)['activated'] is True


def test_a_second_run_the_same_day_adds_nothing(make_person):
    pid = _mailable(make_person, 'Twice', away_days=351.1)
    _run()
    out = _run()
    assert pid not in out['pause_notice']
    assert len(_outbox(pid)) == 1


def test_the_pause_waits_14_days_after_the_notice(make_person, sign_in):
    pid = _mailable(make_person, 'Late', away_days=380,
                    inactivity_notice_at=NOW - timedelta(days=10))
    sign_in({'id': pid})
    assert pid not in _run()['pause']

    with api_tx() as tx:
        tx.execute("UPDATE person SET inactivity_notice_at = %(t)s WHERE id = %(i)s",
                   dict(t=NOW - timedelta(days=14, hours=1), i=pid))
    assert pid in _run()['pause']
    row = _person(pid)
    assert row['activated'] is False and row['inactivity_paused_at'] is not None
    assert _sessions(pid) == 1, 'a pause keeps every session'


def test_a_notice_from_an_earlier_spell_does_not_count(make_person):
    pid = _mailable(make_person, 'Returned', away_days=366,
                    inactivity_notice_at=NOW - timedelta(days=400))
    out = _run()
    assert pid not in out['pause']
    assert pid in out['pause_notice']


def test_the_pause_does_not_happen_without_a_notice(make_person):
    pid = _mailable(make_person, 'NoNotice', away_days=366)
    out = _run()
    assert pid in out['pause_notice'] and pid not in out['pause']
    assert _person(pid)['activated'] is True


# --- the closure ------------------------------------------------------------

def test_day_700_queues_the_closure_notice(make_person):
    pid = _mailable(make_person, 'Day700', away_days=700.1, activated=False,
                    inactivity_paused_at=NOW - timedelta(days=335))
    out = _run()
    assert pid in out['closure_notice'] and pid not in out['closure']
    assert [r['campaign'] for r in _outbox(pid)] == ['inactivity_closure_notice']
    assert _person(pid)['closure_notice_at'] is not None


def test_day_730_closes_after_a_30_day_old_notice(make_person):
    pid = _mailable(make_person, 'Day730', away_days=731, activated=False,
                    inactivity_paused_at=NOW - timedelta(days=366),
                    closure_notice_at=NOW - timedelta(days=31))
    out = _run()
    assert pid in out['closure']
    row = _person(pid)
    assert row['deletion_requested_at'] is not None and row['activated'] is False


def test_the_closure_waits_30_days_after_its_notice(make_person):
    pid = _mailable(make_person, 'Day730Early', away_days=740, activated=False,
                    closure_notice_at=NOW - timedelta(days=20))
    assert pid not in _run()['closure']
    assert _person(pid)['deletion_requested_at'] is None


def test_a_member_who_hid_themselves_still_closes_at_two_years(make_person):
    pid = _mailable(make_person, 'SelfHidden', away_days=700.1, activated=False)
    assert pid in _run()['closure_notice']


# --- never touched ----------------------------------------------------------

def test_unexpired_paid_access_is_never_touched(make_person):
    pid = _mailable(make_person, 'Paid', away_days=740,
                    entitlements=['premium'], subscription_expires_at=NOW + timedelta(days=30),
                    inactivity_notice_at=NOW - timedelta(days=30))
    out = _run()
    assert all(pid not in ids for ids in out.values())


def test_paid_access_with_no_end_is_never_touched(make_person):
    pid = _mailable(make_person, 'Lifetime', away_days=400, entitlements=['premium'])
    assert all(pid not in ids for ids in _run().values())


def test_lapsed_paid_access_is_treated_as_any_member(make_person):
    pid = _mailable(make_person, 'Lapsed', away_days=352,
                    entitlements=['premium'], subscription_expires_at=NOW - timedelta(days=30))
    assert pid in _run()['pause_notice']


@pytest.mark.parametrize('role', ['tester', 'admin', 'mod', 'bot'])
def test_staff_testers_and_bots_are_never_touched(make_person, role):
    pid = _mailable(make_person, f'Role{role}', away_days=400)
    with api_tx() as tx:
        tx.execute("UPDATE person SET roles = ARRAY[%(r)s]::TEXT[] WHERE id = %(i)s",
                   dict(r=role, i=pid))
    assert all(pid not in ids for ids in _run().values())


def test_an_admin_deactivation_is_never_touched(make_person):
    pid = _mailable(make_person, 'AdminOff', away_days=740, activated=False,
                    admin_deactivated_at=NOW - timedelta(days=500))
    assert all(pid not in ids for ids in _run().values())


def test_a_member_already_leaving_is_never_touched(make_person):
    pid = _mailable(make_person, 'Leaving', away_days=400,
                    deletion_requested_at=NOW - timedelta(days=1))
    assert all(pid not in ids for ids in _run().values())


def test_an_excluded_address_is_never_touched(make_person, monkeypatch):
    pid = _mailable(make_person, 'Excluded', away_days=400)
    with api_tx('read committed') as tx:
        email = tx.execute('SELECT email FROM person WHERE id = %(i)s', dict(i=pid)).fetchone()['email']
    monkeypatch.setattr(job, '_excluded', lambda: [email.lower()])
    assert all(pid not in ids for ids in _run().values())


# --- the locks --------------------------------------------------------------

def test_switch_off_does_nothing(make_person, monkeypatch):
    monkeypatch.setenv('AHAVAH_INACTIVITY_RETENTION_ENABLED', '0')
    pid = _mailable(make_person, 'SwitchOff', away_days=400)
    out = _run()
    assert all(ids == [] for ids in out.values())
    assert _outbox(pid) == [] and _person(pid)['inactivity_notice_at'] is None


def test_the_dry_run_reports_and_writes_nothing(make_person):
    pid = _mailable(make_person, 'Dry', away_days=352)
    with guard.dry_run(True):
        assert guard.in_no_send()
        out = job.run_once(NOW, dry=True)
    assert pid in out['pause_notice']
    assert _outbox(pid) == [] and _person(pid)['inactivity_notice_at'] is None


def test_a_rest_period_holds_the_notices_and_so_the_pause(make_person, monkeypatch):
    monkeypatch.setattr(job, 'is_rest_period', lambda now: True)
    pid = _mailable(make_person, 'Sabbath', away_days=366)
    out = _run()
    assert pid not in out['pause_notice'] and pid not in out['pause']
    assert _outbox(pid) == []


def test_past_the_rest_calendar_the_notices_hold(make_person, monkeypatch):
    monkeypatch.setattr(job, 'is_beyond_known', lambda now: True)
    pid = _mailable(make_person, 'Unknown', away_days=352)
    assert pid not in _run()['pause_notice']


# --- the date a notice names -----------------------------------------------

def test_the_named_date_is_the_anniversary_when_that_is_far_enough():
    last = datetime(2027, 1, 1, tzinfo=timezone.utc)
    now = last + timedelta(days=351)
    assert job.act_date(last, now, day=365, lead_days=14) == last + timedelta(days=365)


def test_a_late_notice_names_a_date_14_days_on():
    last = datetime(2027, 1, 1, tzinfo=timezone.utc)
    now = last + timedelta(days=400)
    assert job.act_date(last, now, day=365, lead_days=14) == now + timedelta(days=14)


def test_the_notice_names_the_date_in_its_subject(make_person):
    pid = _mailable(make_person, 'Subject', away_days=351.5)
    _run()
    payload = _outbox(pid)[0]['payload']
    expected = job.notice.date_words(
        job.act_date(NOW - timedelta(days=351.5), NOW, day=365, lead_days=14))
    assert expected in payload['subject']


# --- club counts and sessions (review findings, 29 Dec 2026) -----------------

def _club_with(*pids: int) -> str:
    import secrets
    name = f'inact-cron-club-{secrets.token_hex(4)}'
    with api_tx() as tx:
        tx.execute("INSERT INTO club (name, count_members) VALUES (%(n)s, %(c)s)",
                   dict(n=name, c=len(pids)))
        for pid in pids:
            tx.execute("""INSERT INTO person_club (person_id, club_name, activated, coordinates, gender_id)
                          SELECT id, %(n)s, activated, coordinates, gender_id FROM person WHERE id = %(p)s""",
                       dict(p=pid, n=name))
    return name


def _club_count(name: str) -> int:
    with api_tx('read committed') as tx:
        return tx.execute("SELECT count_members FROM club WHERE name = %(n)s",
                          dict(n=name)).fetchone()['count_members']


@pytest.fixture
def clubs():
    names: list[str] = []
    yield names
    with api_tx() as tx:
        tx.execute("DELETE FROM club WHERE name = ANY(%(n)s)", dict(n=names))


def test_two_members_of_one_club_paused_together_count_down_by_two(make_person, clubs):
    noticed = dict(inactivity_notice_at=NOW - timedelta(days=15))
    a = _mailable(make_person, 'ClubA', away_days=370, **noticed)
    b = _mailable(make_person, 'ClubB', away_days=370, **noticed)
    clubs.append(_club_with(a, b))
    out = _run()
    assert a in out['pause'] and b in out['pause']
    assert _club_count(clubs[0]) == 0


def test_two_shown_members_closed_together_count_down_by_two(make_person, clubs):
    noticed = dict(closure_notice_at=NOW - timedelta(days=31))
    a = _mailable(make_person, 'CloseA', away_days=735, **noticed)
    b = _mailable(make_person, 'CloseB', away_days=735, **noticed)
    clubs.append(_club_with(a, b))
    out = _run()
    assert a in out['closure'] and b in out['closure']
    assert _club_count(clubs[0]) == 0


def test_a_paused_member_closed_is_not_counted_down_twice(make_person, clubs):
    pid = _mailable(make_person, 'PausedClose', away_days=735, activated=False,
                    inactivity_paused_at=NOW - timedelta(days=370),
                    closure_notice_at=NOW - timedelta(days=31))
    clubs.append(_club_with(pid))
    with api_tx() as tx:     # the pause already counted them out
        tx.execute("UPDATE club SET count_members = 0 WHERE name = %(n)s", dict(n=clubs[0]))
    assert pid in _run()['closure']
    assert _club_count(clubs[0]) == 0


def test_the_closure_ends_every_session(make_person, sign_in):
    pid = _mailable(make_person, 'CloseSessions', away_days=735,
                    closure_notice_at=NOW - timedelta(days=31))
    sign_in({'id': pid})
    assert _sessions(pid) == 1
    assert pid in _run()['closure']
    assert _sessions(pid) == 0
    assert _person(pid)['inactivity_paused_at'] is not None


@pytest.mark.parametrize('paused_first', [False, True])
def test_keeping_a_closed_account_counts_the_clubs_back(client, make_person, sign_in, clubs,
                                                       paused_first):
    cols = dict(closure_notice_at=NOW - timedelta(days=31))
    if paused_first:
        cols.update(activated=False, inactivity_paused_at=NOW - timedelta(days=370))
    pid = _mailable(make_person, 'Keeper', away_days=735, **cols)
    clubs.append(_club_with(pid))
    if paused_first:
        with api_tx() as tx:
            tx.execute("UPDATE club SET count_members = 0 WHERE name = %(n)s", dict(n=clubs[0]))
    assert pid in _run()['closure']
    assert _club_count(clubs[0]) == 0
    r = client.post('/account/cancel-deletion', headers=sign_in({'id': pid}))
    assert r.status_code == 200, r.get_data(as_text=True)
    assert _club_count(clubs[0]) == 1
    assert _person(pid)['activated'] is True


def test_keeping_an_own_deletion_adds_nothing_to_the_clubs(client, make_person, sign_in, clubs):
    pid = _mailable(make_person, 'OwnDelete', away_days=1, activated=False,
                    deletion_requested_at=NOW - timedelta(days=1))
    clubs.append(_club_with(pid))
    r = client.post('/account/cancel-deletion', headers=sign_in({'id': pid}))
    assert r.status_code == 200, r.get_data(as_text=True)
    assert _club_count(clubs[0]) == 1


def test_the_legacy_gold_flag_counts_as_paid(make_person):
    pid = _mailable(make_person, 'Gold', away_days=400, has_gold=True)
    assert all(pid not in ids for ids in _run().values())
