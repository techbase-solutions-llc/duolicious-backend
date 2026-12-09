"""The admin clean-up of 8 Dec 2026 (TEC-2352): the fields the dashboard
needs, the held note refusal and the action taken outcome. Contract:
docs/superpowers/plans/2026-12-08-admin-cleanup-api-contract.md.

The test database is shared with other tests, so counts are compared before
and after rather than against a fixed figure."""
from __future__ import annotations

import json
import re
from pathlib import Path
from uuid import uuid4

import pytest

from database import api_tx

ROOT = Path(__file__).resolve().parent.parent


def _get(client, headers, path):
    r = client.get(path, headers=headers)
    assert r.status_code == 200, (path, r.status_code, r.get_data(as_text=True)[:300])
    return r.get_json()


def _member(make_person, **kw):
    """An activated member with a mailable, not excluded address."""
    return make_person(email=f'member-{uuid4().hex[:10]}@ahavah-test.invalid', **kw)


# ---------------------------------------------------------------------------
# 1. Photos waiting for a person
# ---------------------------------------------------------------------------

def test_photos_waiting_counts_approved_photos_with_no_face_and_no_confirmation(
        client, admin_headers, make_person, add_photo):
    before = _get(client, admin_headers, '/admin/moderation/text')['photos_waiting']
    p = _member(make_person)
    add_photo(p['id'], position=1, face_count=0)
    add_photo(p['id'], position=2, face_count=0, face_confirmed=True)
    add_photo(p['id'], position=3, face_count=1)
    add_photo(p['id'], position=4, status='pending', face_count=0)
    body = _get(client, admin_headers, '/admin/moderation/text')
    assert body['photos_waiting'] == before + 1
    photos = _get(client, admin_headers, '/admin/moderation/photos?state=approved_no_face')
    assert photos['approved_no_face']['photos'] == body['photos_waiting']


def test_approving_a_waiting_photo_takes_it_off_the_count(client, admin_headers, make_person, add_photo):
    p = _member(make_person)
    uuid = add_photo(p['id'], face_count=0)
    before = _get(client, admin_headers, '/admin/moderation/text')['photos_waiting']
    r = client.post(f'/admin/moderation/photos/{uuid}/approve', headers=admin_headers)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert _get(client, admin_headers, '/admin/moderation/text')['photos_waiting'] == before - 1


# ---------------------------------------------------------------------------
# 2. Send guard state
# ---------------------------------------------------------------------------

@pytest.fixture
def no_halts():
    with api_tx() as tx:
        tx.execute('TRUNCATE send_guard_halt')
    yield
    with api_tx() as tx:
        tx.execute('TRUNCATE send_guard_halt')


def test_no_halt_reads_as_not_halted(client, admin_headers, no_halts):
    for path in ('/admin/growth/push', '/admin/system/health'):
        g = _get(client, admin_headers, path)['send_guard']
        assert g == dict(halted=False, redis='ok',
                         email=dict(halted=False, halts=[]), push=dict(halted=False, halts=[]))


def test_a_halt_in_postgres_or_redis_is_shown_with_since_and_reason(client, admin_headers, no_halts):
    from smtp import guard
    with api_tx() as tx:
        tx.execute("""INSERT INTO send_guard_halt (channel, scope, kind, set_at, reason)
                      VALUES ('email', 'all', NULL, NOW() - interval '1 hour', 'hourly ceiling crossed')""")
    # A fresh halt the cron has not copied to Postgres yet.
    guard.set_halt('push', 'likes_waiting_push', reason='3 people over the limit')
    g = _get(client, admin_headers, '/admin/growth/push')['send_guard']
    assert g['halted'] is True and g['redis'] == 'ok'
    [e] = g['email']['halts']
    assert g['email']['halted'] is True
    assert e['scope'] == 'all' and e['kind'] is None and e['reason'] == 'hourly ceiling crossed'
    assert re.match(r'^\d{4}-\d\d-\d\dT', e['since'])
    [p] = g['push']['halts']
    assert p['scope'] == 'kind' and p['kind'] == 'likes_waiting_push'
    assert p['reason'] == '3 people over the limit' and p['since']
    assert _get(client, admin_headers, '/admin/system/health')['send_guard'] == g


def test_a_halt_held_in_both_places_is_listed_once(client, admin_headers, no_halts):
    from smtp import guard
    guard.set_halt('email', 'e2', reason='ceiling')
    with api_tx() as tx:
        tx.execute("""INSERT INTO send_guard_halt (channel, scope, kind, set_at, reason)
                      VALUES ('email', 'kind', 'e2', NOW(), 'ceiling')""")
    g = _get(client, admin_headers, '/admin/growth/push')['send_guard']
    assert [h['kind'] for h in g['email']['halts']] == ['e2']


def test_the_clear_route_ends_the_halt_shown(client, admin_headers, no_halts):
    with api_tx() as tx:
        tx.execute("""INSERT INTO send_guard_halt (channel, scope, kind, set_at, reason)
                      VALUES ('email', 'all', NULL, NOW(), 'ceiling')""")
    assert _get(client, admin_headers, '/admin/growth/push')['send_guard']['email']['halted'] is True
    r = client.post('/admin/system/mail-guard/clear', headers=admin_headers, json=dict(channel='email', all=True))
    assert r.status_code == 200 and r.get_json() == {'cleared': True}
    assert _get(client, admin_headers, '/admin/growth/push')['send_guard']['halted'] is False


def test_redis_down_still_lists_the_postgres_halts(client, admin_headers, no_halts, monkeypatch):
    from smtp import guard

    def _down():
        raise ConnectionError('redis down')
    monkeypatch.setattr(guard, '_redis', _down)
    with api_tx() as tx:
        tx.execute("""INSERT INTO send_guard_halt (channel, scope, kind, set_at, reason)
                      VALUES ('push', 'all', NULL, NOW(), 'ceiling')""")
    g = _get(client, admin_headers, '/admin/growth/push')['send_guard']
    assert g['redis'] == 'unreachable' and g['push']['halted'] is True


# ---------------------------------------------------------------------------
# 3. Every campaign and push
# ---------------------------------------------------------------------------

CONTRACT_KEYS = {
    'email': {'e2', 'welcome', 'referral', 'friend_joined', 'likes_waiting', 'one_photo', 'profile_views',
              'push_nudge', 'match_reminder', 'message_reminder', 'like', 'match', 'message', 'e4', 'e5',
              'photo_removed', 'unfinished_signup', 'questions_launch', 'event_confirm', 'event_reminder',
              'event_change', 'event_cancelled', 'event_digest', 'event_place_cancelled', 'event_manage',
              'event_organiser_note', 'event_host_refused', 'event_join_invite', 'mm_alert', 'mm_intro',
              'mm_visitor_confirm', 'mm_visitor_alert', 'mm_recommend', 'mm_mentor_invite',
              'together_answered', 'together_ready', 'together_summary',
              'e1', 'e1_push_off', 'e3', 'e6', 'spotlight_note'},
    'push': {'question', 'match_question', 'questions_launch', 'match_reminder', 'message_reminder',
             'likes_waiting_push', 'newcomers_push', 'us_game_push', 'gathering_reminder', 'new_guests',
             'match_played', 'card_push', 'like', 'match', 'chat_message', 'profile_view',
             'spotlight_push', 'composer', 'reactivation'},
}
BY_HAND = {('email', k) for k in ('e1', 'e1_push_off', 'e3', 'e6', 'spotlight_note')} | {
    ('push', k) for k in ('spotlight_push', 'composer', 'reactivation')}
NOT_COUNTED = {('push', k) for k in ('like', 'match', 'chat_message', 'profile_view')}


def _senders(client, headers) -> dict:
    rows = _get(client, headers, '/admin/growth/push')['senders']
    return {(r['channel'], r['key']): r for r in rows}


def test_every_sender_in_the_contract_is_listed_once(client, admin_headers):
    rows = _get(client, admin_headers, '/admin/growth/push')['senders']
    pairs = [(r['channel'], r['key']) for r in rows]
    assert len(pairs) == len(set(pairs))
    for channel, keys in CONTRACT_KEYS.items():
        assert {k for c, k in pairs if c == channel} == keys, channel
    for r in rows:
        assert set(r) == {'key', 'label', 'channel', 'trigger', 'switch', 'on', 'sends_30d', 'last_sent_at'}
        assert r['trigger'] == ('by_hand' if (r['channel'], r['key']) in BY_HAND else 'automatic')
        assert isinstance(r['on'], bool)
        if (r['channel'], r['key']) in NOT_COUNTED:
            assert r['sends_30d'] is None and r['last_sent_at'] is None
        else:
            assert isinstance(r['sends_30d'], int)


def test_labels_follow_the_copy_rules(client, admin_headers):
    for r in _senders(client, admin_headers).values():
        label = r['label']
        assert label and label[0].isupper(), label
        assert '—' not in label and '–' not in label and '!' not in label, label
        # Sentence case: no capital after the first word, except names.
        for word in label.split()[1:]:
            if word[0].isupper():
                assert word.strip(',:') in {'Spotlight', 'Sundays', 'Thursdays', 'Us', 'Growth', 'Together:'}, label
        for us in ('organization', 'color', 'canceled'):
            assert us not in label.lower(), label


def test_every_switch_named_is_a_real_switch():
    from service.admin.dashboard import SENDERS
    from service.campaigns.switches import SWITCHES
    for key, channel, _t, _l, switch, _on, _c in SENDERS:
        assert switch is None or switch in SWITCHES or switch == 'community_weekly', (channel, key, switch)


def test_on_follows_the_switch_and_its_feature(client, admin_headers, monkeypatch):
    monkeypatch.setenv('AHAVAH_ONE_PHOTO_NUDGE_ENABLED', '1')
    monkeypatch.setenv('AHAVAH_QUESTION_PUSH_ENABLED', '1')
    monkeypatch.delenv('AHAVAH_QUESTIONS_LIVE_ENABLED', raising=False)
    s = _senders(client, admin_headers)
    assert s[('email', 'one_photo')]['on'] is True and s[('email', 'one_photo')]['switch'] == 'one_photo'
    # Its own switch is on, but questions are not live.
    assert s[('push', 'question')]['on'] is False
    monkeypatch.setenv('AHAVAH_QUESTIONS_LIVE_ENABLED', '1')
    monkeypatch.delenv('AHAVAH_ONE_PHOTO_NUDGE_ENABLED')
    s = _senders(client, admin_headers)
    assert s[('push', 'question')]['on'] is True
    assert s[('email', 'one_photo')]['on'] is False
    # No switch: always on.
    assert s[('email', 'welcome')]['switch'] is None and s[('email', 'welcome')]['on'] is True


def _outbox(person, campaign, days_ago, state='accepted'):
    with api_tx() as tx:
        tx.execute(
            """INSERT INTO email_outbox (campaign, campaign_id, person_id, email, payload, unsub_scope,
                                         state, sent_at, created_at)
               VALUES (%(c)s, %(cid)s, %(p)s, %(e)s, '{}'::jsonb, 'all', %(s)s,
                       CASE WHEN %(s)s = 'accepted' THEN NOW() - make_interval(days => %(d)s) END,
                       NOW() - make_interval(days => %(d)s))""",
            dict(c=campaign, cid=f'test-{uuid4().hex[:8]}', p=person['id'], e=f"x{person['id']}@ahavah-test.invalid",
                 s=state, d=days_ago))


def _push_log(person, campaign, campaign_id, days_ago):
    with api_tx() as tx:
        tx.execute("""INSERT INTO push_send_log (person_id, campaign, campaign_id, sent_at)
                      VALUES (%(p)s, %(c)s, %(cid)s, NOW() - make_interval(days => %(d)s))""",
                   dict(p=person['id'], c=campaign, cid=campaign_id, d=days_ago))


def test_sends_30d_counts_accepted_mail_and_delivered_pushes(client, admin_headers, make_person):
    before = _senders(client, admin_headers)
    p = _member(make_person)
    _outbox(p, 'one_photo', 2)
    _outbox(p, 'one_photo', 40)              # too old for the count
    _outbox(p, 'one_photo', 1, state='failed')  # never reached anyone
    _push_log(p, 'question', 'w1', 3)
    _push_log(p, 'question', 'w2:pending', 1)  # claimed, not sent
    _push_log(p, 'likes_waiting_push:missed', 'w3', 1)  # bookkeeping
    after = _senders(client, admin_headers)
    assert after[('email', 'one_photo')]['sends_30d'] == before[('email', 'one_photo')]['sends_30d'] + 1
    assert after[('push', 'question')]['sends_30d'] == before[('push', 'question')]['sends_30d'] + 1
    assert after[('push', 'likes_waiting_push')]['sends_30d'] == before[('push', 'likes_waiting_push')]['sends_30d']
    assert after[('email', 'one_photo')]['last_sent_at'] is not None
    # The email key does not leak into the push row of the same name.
    assert after[('push', 'match_reminder')]['sends_30d'] == before[('push', 'match_reminder')]['sends_30d']


# ---------------------------------------------------------------------------
# 4. Live payments
# ---------------------------------------------------------------------------

def _live_payments_now() -> bool:
    from service.admin.dashboard import live_payments
    with api_tx('read committed') as tx:
        return live_payments(tx)


def _event(event_id, livemode):
    with api_tx() as tx:
        tx.execute("""INSERT INTO entitlement_event (event_id, event_type, app_user_id, payload)
                      VALUES (%(i)s, 'checkout.session.completed', '0', %(p)s::jsonb)""",
                   dict(i=event_id, p=json.dumps(dict(livemode=livemode))))


@pytest.fixture
def events_made():
    made: list[str] = []
    yield made
    with api_tx() as tx:
        tx.execute('DELETE FROM entitlement_event WHERE event_id = ANY(%(i)s)', dict(i=made))


def test_test_mode_events_are_not_live_payments(events_made):
    already = _live_payments_now()
    eid = f'evt_test_{uuid4().hex}'
    events_made.append(eid)
    _event(eid, False)
    assert _live_payments_now() is already
    if not already:
        eid = f'evt_live_{uuid4().hex}'
        events_made.append(eid)
        _event(eid, True)
        assert _live_payments_now() is True


def test_live_payments_is_on_overview_and_every_economy_route(client, admin_headers):
    expected = _live_payments_now()
    for path in ('/admin/overview', '/admin/economy/ledger', '/admin/economy/entitlements',
                 '/admin/economy/subscriptions'):
        assert _get(client, admin_headers, path)['live_payments'] is expected, path


# ---------------------------------------------------------------------------
# 5. Opted-in members never featured
# ---------------------------------------------------------------------------

def _never_featured(client, headers) -> int:
    o = _get(client, headers, '/admin/overview')['motw_never_featured']
    assert _get(client, headers, '/admin/growth/stats')['motw_never_featured'] == o
    return o


def _card(person, kind, status):
    with api_tx() as tx:
        tx.execute("""INSERT INTO publishing_queue (request_key, kind, subject_person_id, platform, status)
                      VALUES (%(rk)s, %(k)s, %(p)s, 'facebook', %(s)s)""",
                   dict(rk=f'test-{uuid4().hex}', k=kind, p=person['id'], s=status))


def _opt_in(person):
    with api_tx() as tx:
        tx.execute('UPDATE person SET spotlight_opt_in = TRUE WHERE id = %(i)s', dict(i=person['id']))


def test_never_featured_counts_opted_in_members_with_no_published_or_open_card(client, admin_headers, make_person):
    before = _never_featured(client, admin_headers)
    plain, published, open_, welcome, lapsed, not_opted = (_member(make_person) for _ in range(6))
    for p in (plain, published, open_, welcome, lapsed):
        _opt_in(p)
    _card(published, 'member_of_week', 'published')
    _card(open_, 'member_of_week', 'awaiting_member')
    _card(welcome, 'welcome', 'review')          # an open welcome does not count
    _card(lapsed, 'member_of_week', 'cancelled')  # lapsed: still never featured
    # plain, welcome and lapsed count; published, open_ and not_opted do not.
    assert _never_featured(client, admin_headers) == before + 3


def test_never_featured_leaves_out_staff_and_leaving_members(client, admin_headers, make_person):
    before = _never_featured(client, admin_headers)
    staff, leaving = _member(make_person), _member(make_person)
    for p in (staff, leaving):
        _opt_in(p)
    with api_tx() as tx:
        tx.execute("UPDATE person SET roles = ARRAY['tester']::TEXT[] WHERE id = %(i)s", dict(i=staff['id']))
        tx.execute('UPDATE person SET deletion_requested_at = NOW() WHERE id = %(i)s', dict(i=leaving['id']))
    assert _never_featured(client, admin_headers) == before


# ---------------------------------------------------------------------------
# 6. One member count
# ---------------------------------------------------------------------------

def _member_totals(client, headers) -> set[int]:
    figures = {
        _get(client, headers, '/admin/overview')['kpis']['member_total'],
        _get(client, headers, '/admin/growth/stats')['member_total'],
        _get(client, headers, '/admin/growth/push')['member_total'],
        _get(client, headers, '/admin/users')['member_total'],
        _get(client, headers, '/admin/economy/entitlements')['member_total'],
    }
    return figures


def test_every_route_gives_the_same_member_total(client, admin_headers):
    totals = _member_totals(client, admin_headers)
    assert len(totals) == 1
    push = _get(client, admin_headers, '/admin/growth/push')
    assert push['member_total'] == push['members']
    stats = _get(client, admin_headers, '/admin/growth/stats')
    assert sum(r['members'] for r in stats['members_by_gender']) == stats['member_total']


def test_a_member_who_asked_to_be_deleted_is_not_counted(client, admin_headers, make_person):
    [before] = _member_totals(client, admin_headers)
    p = _member(make_person)
    [joined] = _member_totals(client, admin_headers)
    assert joined == before + 1
    with api_tx() as tx:
        tx.execute('UPDATE person SET deletion_requested_at = NOW() WHERE id = %(i)s', dict(i=p['id']))
    [after] = _member_totals(client, admin_headers)
    assert after == before


def test_staff_testers_and_the_unactivated_are_not_counted(client, admin_headers, make_person):
    [before] = _member_totals(client, admin_headers)
    mod, tester, off, blocked = (_member(make_person) for _ in range(4))
    with api_tx() as tx:
        tx.execute("UPDATE person SET roles = ARRAY['mod']::TEXT[] WHERE id = %(i)s", dict(i=mod['id']))
        tx.execute("UPDATE person SET roles = ARRAY['tester']::TEXT[] WHERE id = %(i)s", dict(i=tester['id']))
        tx.execute('UPDATE person SET activated = FALSE WHERE id = %(i)s', dict(i=off['id']))
        tx.execute('UPDATE person SET admin_deactivated_at = NOW() WHERE id = %(i)s', dict(i=blocked['id']))
    [after] = _member_totals(client, admin_headers)
    assert after == before


# ---------------------------------------------------------------------------
# 7. Held notes: approving waits for introductions
# ---------------------------------------------------------------------------

@pytest.mark.usefixtures('matchmaker_schema', 'matchmaker_live', 'mail_allowed', 'no_limits')
def test_approving_a_held_note_is_refused_while_introductions_are_off(
        client, admin_headers, introducer_with_two, monkeypatch):
    h, miriam, daniel, hannah = introducer_with_two()
    client.post('/introductions', headers=h,
                json=dict(a_uuid=miriam['uuid'], b_uuid=daniel['uuid'], note='Text him on 246 555 0123'))
    [item] = [x for x in _get(client, admin_headers, '/admin/moderation/text')['held']
              if x['kind'] == 'introduction' and x['author_person_id'] == hannah['id']]
    path = f"/admin/moderation/text/introduction/{item['id']}/approve"

    def _state():
        with api_tx('read committed') as tx:
            status = tx.execute('SELECT status FROM introduction WHERE id = %(i)s',
                                dict(i=item['id'])).fetchone()['status']
            audits = tx.execute(
                """SELECT count(*) AS n FROM admin_audit_log WHERE action = 'matchmaker.note.approve'
                     AND metadata->>'id' = %(i)s""", dict(i=str(item['id']))).fetchone()['n']
        return status, audits

    for off in ('AHAVAH_MATCHMAKER_INTRODUCTIONS_ENABLED', 'AHAVAH_MATCHMAKER_LIVE_ENABLED'):
        monkeypatch.delenv(off)
        r = client.post(path, headers=admin_headers)
        assert r.status_code == 409 and r.get_json() == {'error': 'introductions_off'}, off
        assert _state() == ('held', 0), off
        monkeypatch.setenv(off, '1')

    r = client.post(path, headers=admin_headers)
    assert r.status_code == 200
    assert _state() == ('open', 1)


@pytest.mark.usefixtures('matchmaker_schema')
def test_a_member_still_gets_403_not_409(client, make_person, sign_in, monkeypatch):
    monkeypatch.delenv('AHAVAH_MATCHMAKER_INTRODUCTIONS_ENABLED', raising=False)
    headers = sign_in(make_person(name='Member'))
    assert client.post('/admin/moderation/text/introduction/1/approve', headers=headers).status_code == 403


# ---------------------------------------------------------------------------
# 8. Audit lists
# ---------------------------------------------------------------------------

def test_the_audit_route_sends_actor_and_action_lists(client, admin_headers):
    # A row to be sure the lists are not empty.
    with api_tx() as tx:
        tx.execute("""INSERT INTO admin_audit_log (actor_email, actor_uuid, action, metadata)
                      VALUES ('cron', '00000000-0000-0000-0000-000000000000', 'test.tec2352', '{}'::jsonb)""")
    body = _get(client, admin_headers, '/admin/audit-log?action=nothing-matches-this')
    assert body['rows'] == []
    assert 'cron' in body['actors'] and 'test.tec2352' in body['actions']
    assert body['actors'] == sorted(body['actors']) and body['actions'] == sorted(body['actions'])


# ---------------------------------------------------------------------------
# 9. Report outcomes: action taken
# ---------------------------------------------------------------------------

@pytest.fixture
def migration_0105():
    with api_tx() as tx:
        tx.execute((ROOT / 'migrations' / '0105_report_outcome_action_taken.sql').read_text(encoding='utf-8'))


def _report(a, b):
    from antiabuse.sql import Q_INSERT_SKIPPED
    with api_tx() as tx:
        tx.execute(Q_INSERT_SKIPPED, dict(subject_uuid=a['uuid'], object_uuid=b['uuid'], reported=True,
                                          report_reason='spam', is_bot_report=False))


@pytest.mark.usefixtures('migration_0105')
def test_a_report_resolves_as_action_taken_with_its_note(client, admin_bearer, make_person):
    a, b = make_person(name='RepActA'), make_person(name='RepActB')
    _report(a, b)
    reports = client.get('/admin/reports', headers=admin_bearer).get_json()['reports']
    key = next(r for r in reports if r['reporter_uuid'] == a['uuid'])['report_key']
    r = client.post(f'/admin/reports/{key}/resolve', headers=admin_bearer,
                    json=dict(outcome='action_taken', note='Deactivated from the drawer'))
    assert r.status_code == 200, r.get_data(as_text=True)
    reports = client.get('/admin/reports', headers=admin_bearer).get_json()['reports']
    row = next(r for r in reports if r['reporter_uuid'] == a['uuid'])
    assert row['outcome'] == 'action_taken' and row['note'] == 'Deactivated from the drawer'


@pytest.mark.usefixtures('migration_0105')
def test_an_unknown_outcome_is_still_refused(client, admin_bearer, make_person):
    a, b = make_person(name='RepActC'), make_person(name='RepActD')
    _report(a, b)
    reports = client.get('/admin/reports', headers=admin_bearer).get_json()['reports']
    key = next(r for r in reports if r['reporter_uuid'] == a['uuid'])['report_key']
    assert client.post(f'/admin/reports/{key}/resolve', headers=admin_bearer,
                       json=dict(outcome='banned')).status_code == 400


def test_migration_0105_runs_twice(migration_0105):
    with api_tx() as tx:
        tx.execute((ROOT / 'migrations' / '0105_report_outcome_action_taken.sql').read_text(encoding='utf-8'))
