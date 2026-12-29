"""The two inactivity notices (TEC-2534) render in the brand shell, name the
right day in Barbados time and carry the house copy rules."""
from __future__ import annotations

from datetime import datetime, timezone

from emails import inactivity_notice as notice
from service.config import WEB_BASE_URL

WHEN = datetime(2027, 12, 15, 2, 0, tzinfo=timezone.utc)   # 14 Dec, 22:00 in Barbados


def test_the_day_is_the_day_in_barbados():
    assert notice.date_words(WHEN) == '14 December 2027'


def test_the_subjects_name_the_day():
    assert notice.pause_subject(WHEN) == 'Your Ahavah profile will be paused on 14 December 2027'
    assert notice.closure_subject(WHEN) == 'Your Ahavah account will close on 14 December 2027'


def test_the_pause_notice():
    html = notice.pause_notice_html('Miriam Levi', WHEN)
    assert 'title-paused-soon.png' in html and 'title-paused-soon-wht.png' in html
    assert 'Shalom Miriam,' in html
    assert '14 December 2027' in html
    assert f'href="{WEB_BASE_URL}/"' in html
    assert 'Open Ahavah' in html


def test_the_closure_notice():
    html = notice.closure_notice_html('Miriam Levi', WHEN)
    assert 'title-closing-soon.png' in html and 'title-closing-soon-wht.png' in html
    assert '7 days later we will delete' in html
    assert '14 December 2027' in html
    assert f'href="{WEB_BASE_URL}/"' in html


def test_a_missing_name_still_greets():
    assert 'Shalom,' in notice.pause_notice_html(None, WHEN)
    assert 'Shalom,' in notice.closure_notice_html('', WHEN)


def test_a_name_is_escaped():
    assert '<script>' not in notice.pause_notice_html('<script>x', WHEN)


def test_no_em_dash_and_no_unsubscribe_link():
    for html in (notice.pause_notice_html('Miriam', WHEN), notice.closure_notice_html('Miriam', WHEN)):
        assert '\u2014' not in html and '&mdash;' not in html
        assert 'unsubscribe' not in html.lower()


def test_they_come_from_support():
    assert notice.FROM_ADDR.startswith('support@')
    assert notice.UNSUB_SCOPE == 'account'
