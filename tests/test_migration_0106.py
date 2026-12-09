"""Migration 0106: 12 more choice questions, seeded inactive (TEC-2352).

The owner switches each on in Admin > Questions once he has read it, so the
file must add them switched off, follow the bank's rules, and never undo an
edit on a second run.
"""
from __future__ import annotations

from pathlib import Path

from database import api_tx

_DIR = Path(__file__).resolve().parent.parent / 'migrations'
NEW = ['snowy-or-warm', 'letter-or-call', 'garden-or-workshop', 'bread-or-grill',
       'rainy-free-day', 'evening-wind-down', 'feasts-near-or-far', 'scripture-together',
       'raise-a-family', 'pack-light', 'leftovers', 'ask-directions']


def _apply(name: str) -> None:
    with api_tx() as tx:
        tx.execute((_DIR / name).read_text(encoding='utf-8'))


def _rows():
    with api_tx() as tx:
        return {r['key']: r for r in tx.execute(
            """SELECT key AS key, text AS text, format AS format, options AS options,
                      active AS active, sort AS sort
                 FROM prompt_bank WHERE key = ANY(%(k)s)""", dict(k=NEW)).fetchall()}


def setup_function():
    # Only this file: re-running older migrations here, after the suite's
    # later ones, would undo what those changed for the tests after it.
    _apply('0106_quick_questions_more.sql')
    _apply('0106_quick_questions_more.sql')


def test_the_12_questions_arrive_switched_off_in_order():
    rows = _rows()
    assert sorted(rows) == sorted(NEW)
    assert all(r['active'] is False for r in rows.values())
    assert [k for k, _ in sorted(rows.items(), key=lambda kv: kv[1]['sort'])] == NEW
    assert [rows[k]['sort'] for k in NEW] == list(range(141, 153))


def test_each_follows_the_bank_rules():
    for key, r in _rows().items():
        assert len(r['text']) <= 120, key
        assert '—' not in r['text'], key
        n = len(r['options'])
        assert (r['format'], n in (2,)) == ('either_or', True) or (r['format'] == 'pick_one' and 3 <= n <= 4), key
        assert len({o['key'] for o in r['options']}) == n, key
        for o in r['options']:
            words = o['label'].lower().split()
            assert 1 <= len(o['label']) <= 40, o
            assert not {'i', 'my', 'me', 'myself'} & set(words), o
            assert '—' not in o['label'], o


def test_a_second_run_keeps_the_owners_switch():
    with api_tx() as tx:
        tx.execute("UPDATE prompt_bank SET active = TRUE WHERE key = 'leftovers'")
    try:
        _apply('0106_quick_questions_more.sql')
        assert _rows()['leftovers']['active'] is True
    finally:
        with api_tx() as tx:
            tx.execute("UPDATE prompt_bank SET active = FALSE WHERE key = 'leftovers'")
