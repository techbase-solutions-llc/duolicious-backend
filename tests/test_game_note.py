"""One email to members about the two-person game (TEC-2217):
emails/game_note.py and its sender.

It goes to every activated member, never staff, who is not pending
deletion, has not left campaigns and is not a suppressed address, once. It
is an ordinary campaign email, so the gap after another campaign email
holds it back. The button is a counted link to the game. No mail leaves the
test: the drain hands it to a stub with the Smtp.send signature.
"""
from __future__ import annotations

import re

import pytest

from database import api_tx
from emails import send_game_note as sg


class _StubSmtp:
    def __init__(self):
        self.sent: list[dict] = []

    def send(self, **kw):
        self.sent.append(kw)
        return f'mid-{len(self.sent)}'


def _member(make_person, name='Member'):
    p = make_person(name=name)
    with api_tx() as tx:
        tx.execute("""UPDATE person SET email = %(e)s, normalized_email = %(e)s,
                             deletion_requested_at = NULL WHERE id = %(id)s""",
                   dict(id=p['id'], e=f"{name.split()[0].lower()}-{p['id']}@ahavah-test.invalid"))
    return p


def _ids():
    return {r['person_id'] for r in sg.recipients()}


def _email(pid):
    with api_tx('read committed') as tx:
        return tx.execute("SELECT email FROM person WHERE id = %(p)s", dict(p=pid)).fetchone()['email']


def _links(pid) -> int:
    with api_tx('read committed') as tx:
        return tx.execute("SELECT count(*) AS n FROM campaign_link WHERE kind = 'game_note' AND subject_person_id = %(p)s",
                          dict(p=pid)).fetchone()['n']


@pytest.fixture
def clean_outbox():
    made: list[int] = []
    yield made
    with api_tx() as tx:
        tx.execute("DELETE FROM email_outbox WHERE campaign = %(c)s AND person_id = ANY(%(p)s)",
                   dict(c=sg.CAMPAIGN, p=made))
        tx.execute("DELETE FROM email_send_log WHERE person_id = ANY(%(p)s)", dict(p=made))


@pytest.fixture
def together_on(monkeypatch):
    monkeypatch.setenv('AHAVAH_TOGETHER_LIVE_ENABLED', '1')


# --- who gets it -----------------------------------------------------------

def test_a_member_is_a_recipient(make_person):
    p = _member(make_person, 'Plain')
    assert p['id'] in _ids()


@pytest.mark.parametrize('sql, why', [
    ("UPDATE person SET roles = ARRAY['admin'] WHERE id = %(id)s", 'staff'),
    ("UPDATE person SET activated = FALSE WHERE id = %(id)s", 'not activated'),
    ("UPDATE person SET deletion_requested_at = NOW() WHERE id = %(id)s", 'pending deletion'),
    ("UPDATE person SET campaigns_unsubscribed_at = NOW() WHERE id = %(id)s", 'left campaigns'),
    ("UPDATE person SET email = 'game-' || %(id)s || '@example.com' WHERE id = %(id)s",
     'suppressed address'),
    ("INSERT INTO email_send_log (person_id, campaign, campaign_id) "
     "VALUES (%(id)s, 'game_note', 'game-note-2026-11')", 'already had it'),
])
def test_who_is_left_out(make_person, sql, why):
    p = _member(make_person, 'LeftOut')
    with api_tx() as tx:
        tx.execute(sql, dict(id=p['id']))
    assert p['id'] not in _ids(), why


def test_the_count_matches_the_list(make_person):
    _member(make_person, 'Counted')
    assert sg.recipient_count() == len(sg.recipients())


# --- the email itself ------------------------------------------------------

_PARAGRAPHS = (
    "Ahavah has a short game called How well do we fit? It has about 15 questions on the "
    "Sabbath, the feasts, family, home and where you would live, and it takes about 2 minutes.",
    "You answer first. Then you send a link to one person, and they answer the same questions. "
    "Neither of you sees the other’s answers. You both see one score, where you agree most "
    "and what is worth talking about.",
    "You can play with a match from your chat: tap More, then Play the game together. You can "
    "also send the link to anyone you choose, and they do not need an account.",
)
_PLAY = 'https://x/s/key'
_UNSUB = 'https://x/u/t'


def test_the_email_carries_the_wording():
    from emails.game_note import BUTTON, SUBJECT, note_html, note_text
    assert SUBJECT == 'A 2 minute game to play with someone'
    assert BUTTON == 'Play the game'
    for body in (note_html('Ruth', _PLAY, _UNSUB), note_text('Ruth', _PLAY, _UNSUB)):
        flat = ' '.join(body.replace('&rsquo;', '’').replace('&#x27;', "'").split())
        assert 'Shalom Ruth,' in flat
        for paragraph in _PARAGRAPHS:
            assert paragraph in flat
        assert 'Play the game' in flat
        assert '—' not in body, 'no em dash'
        assert '!' not in body.replace('<!', '').replace('!important', ''), 'no exclamation mark'
        assert 'dating' not in body.lower()


def test_the_greeting_falls_back_and_a_name_is_escaped():
    from emails.game_note import note_html, note_text
    assert 'Shalom,' in note_text(None, _PLAY, _UNSUB) and 'Shalom ,' not in note_text(None, _PLAY, _UNSUB)
    html = note_html('<b>Eve</b>', _PLAY, _UNSUB)
    assert '<b>Eve</b>' not in html and '&lt;b&gt;Eve&lt;/b&gt;' in html


def test_the_email_has_one_button_inside_the_brand_shell():
    from emails.base import LIME, LOGO_WHITE_URL
    from emails.game_note import note_html, note_text
    html = note_html('Ruth', _PLAY, _UNSUB)
    assert LOGO_WHITE_URL in html and html.count('<img') == 1
    assert html.count(f'bgcolor="{LIME}"') == 1 and html.count(f'href="{_PLAY}"') == 1
    assert 'e-chip' not in html
    assert f'Play the game: {_PLAY}' in note_text('Ruth', _PLAY, _UNSUB)


# --- send ------------------------------------------------------------------

def test_send_queues_each_member_once_with_a_counted_link_to_the_game(
        make_person, clean_outbox, outbox_drain, together_on):
    p = _member(make_person, 'Leah')
    clean_outbox.append(p['id'])
    assert sg.run(send=True, only_ids=[p['id']])['queued'] == 1
    assert sg.run(send=True, only_ids=[p['id']])['queued'] == 0, 'a second --send queues nobody twice'
    assert _links(p['id']) == 1

    with api_tx('read committed') as tx:
        row = tx.execute("""SELECT campaign_id, unsub_scope, exempt FROM email_outbox
                             WHERE person_id = %(p)s AND campaign = 'game_note'""", dict(p=p['id'])).fetchone()
        target = tx.execute("SELECT target_url FROM campaign_link WHERE kind = 'game_note' AND subject_person_id = %(p)s",
                            dict(p=p['id'])).fetchone()['target_url']
    assert dict(row) == dict(campaign_id='game-note-2026-11', unsub_scope='campaigns', exempt=False)
    assert target.endswith('/together/game')

    sent = [s for s in outbox_drain(p['id']) if s['to_addr'] == _email(p['id'])]
    assert len(sent) == 1
    s = sent[0]
    assert s['subject'] == 'A 2 minute game to play with someone'
    assert 'Shalom Leah,' in s['body'] and 'Shalom Leah,' in s['text_body']
    assert s['from_addr'] == 'support@ahavah.app'
    assert s['list_unsubscribe'] and '/u/' in s['list_unsubscribe']
    assert len(re.findall(r'href="[^"]*/s/[^"]+"', s['body'])) == 1
    assert p['id'] not in _ids(), 'sent once'


def test_the_gap_after_another_campaign_email_holds_it_back(make_person, clean_outbox, together_on):
    from service.campaigns import log_send
    p = _member(make_person, 'JustMailed')
    clean_outbox.append(p['id'])
    with api_tx() as tx:
        log_send(tx, p['id'], 'e2', 'e2-game-note-test', None)
    res = sg.run(send=True, only_ids=[p['id']])
    assert res['queued'] == 0 and res['skipped_cap'] == 1
    assert p['id'] in _ids(), 'a later run still reaches them'


def test_a_send_is_refused_while_together_is_off(make_person, clean_outbox, monkeypatch):
    p = _member(make_person, 'Dark')
    clean_outbox.append(p['id'])
    monkeypatch.setenv('AHAVAH_TOGETHER_LIVE_ENABLED', '0')
    assert sg.run(send=True, only_ids=[p['id']]) == dict(refused='together_off', cohort=1, queued=0)
    assert _links(p['id']) == 0


def test_a_send_is_refused_in_a_rest_period_and_over_the_cap(make_person, clean_outbox, monkeypatch, together_on):
    import service.spotlight.restdays as rd
    from datetime import datetime
    p = _member(make_person, 'Held')
    clean_outbox.append(p['id'])
    monkeypatch.setattr(sg, 'MAX_RECIPIENTS', 0)
    assert sg.run(send=True, only_ids=[p['id']])['refused'] == 'too_many'
    monkeypatch.setattr(sg, 'MAX_RECIPIENTS', 200)
    monkeypatch.setattr(rd, 'REST_DAYS', (datetime.now(rd.BARBADOS).date(),))
    assert sg.run(send=True, only_ids=[p['id']])['refused'] == 'rest_day'
    assert p['id'] in _ids() and _links(p['id']) == 0


def test_a_dry_run_writes_nothing_and_prints_no_address(make_person, capsys, monkeypatch):
    p = _member(make_person, 'DryRun')
    monkeypatch.setattr(sg, '_mailer', lambda: (_ for _ in ()).throw(AssertionError('no mail in a dry run')))
    sg.main([])
    out = capsys.readouterr().out
    assert 'DRY RUN' in out
    assert '@' not in out.replace('support@ahavah.app', '')
    assert _links(p['id']) == 0
    with api_tx('read committed') as tx:
        assert tx.execute("SELECT count(*) AS n FROM email_outbox WHERE person_id = %(p)s",
                          dict(p=p['id'])).fetchone()['n'] == 0


def test_a_preview_sends_one_proof_and_records_nothing(make_person, monkeypatch):
    p = _member(make_person, 'NotThePreview')
    smtp = _StubSmtp()
    monkeypatch.setattr(sg, '_mailer', lambda: smtp)
    with api_tx('read committed') as tx:
        before = tx.execute("""SELECT (SELECT count(*) FROM email_outbox) + (SELECT count(*) FROM email_send_log)
                                    + (SELECT count(*) FROM campaign_link) AS n""").fetchone()['n']
    sg.main(['--preview', 'admin@techbaseltd.com'])
    with api_tx('read committed') as tx:
        after = tx.execute("""SELECT (SELECT count(*) FROM email_outbox) + (SELECT count(*) FROM email_send_log)
                                   + (SELECT count(*) FROM campaign_link) AS n""").fetchone()['n']
    assert after == before
    assert [s['to_addr'] for s in smtp.sent] == ['admin@techbaseltd.com']
    s = smtp.sent[0]
    assert f'Shalom {sg.SAMPLE_FIRST_NAME},' in s['body'] and s['text_body']
    assert sg.PLAY_URL in s['body'] and '/s/' not in s['body']
    assert '/u/' not in s['body'] and sg.PROOF_LINK_DISABLED in s['body']
    assert p['id'] in _ids()
