"""Migration 0108: cleared possible test accounts (TEC-2396).

The deploy runs every migration file on each release, so the file must be
safe to run twice and keep the pairs it already holds.
"""
from __future__ import annotations

from pathlib import Path

import psycopg
import pytest

from database import api_tx

_DIR = Path(__file__).resolve().parent.parent / 'migrations'


def _apply(name: str) -> None:
    with api_tx() as tx:
        tx.execute((_DIR / name).read_text(encoding='utf-8'))


def setup_function():
    # Only this file: re-running older migrations here, after the suite's
    # later ones, would undo what those changed for the tests after it.
    _apply('0108_possible_tester_clear.sql')
    _apply('0108_possible_tester_clear.sql')


def _columns() -> dict:
    with api_tx('read committed') as tx:
        return {r['column_name']: r for r in tx.execute(
            """SELECT column_name, data_type, is_nullable
                 FROM information_schema.columns
                WHERE table_name = 'possible_tester_clear'""").fetchall()}


def test_the_table_has_the_contract_columns():
    cols = _columns()
    assert set(cols) == {'person_id', 'tester_id', 'cleared_by', 'cleared_at'}
    assert cols['cleared_by']['is_nullable'] == 'NO'
    assert cols['cleared_at']['is_nullable'] == 'NO'
    assert cols['cleared_at']['data_type'] == 'timestamp with time zone'


def test_a_second_run_keeps_the_pairs_and_a_pair_is_unique(make_person):
    a, b = make_person(name='Mig0108A'), make_person(name='Mig0108B')
    with api_tx() as tx:
        tx.execute("""INSERT INTO possible_tester_clear (person_id, tester_id, cleared_by)
                      VALUES (%(a)s, %(b)s, 'staff@example.com')""", dict(a=a['id'], b=b['id']))
    _apply('0108_possible_tester_clear.sql')
    with api_tx('read committed') as tx:
        row = tx.execute("""SELECT cleared_by, cleared_at FROM possible_tester_clear
                             WHERE person_id = %(a)s AND tester_id = %(b)s""",
                         dict(a=a['id'], b=b['id'])).fetchone()
    assert row['cleared_by'] == 'staff@example.com' and row['cleared_at'] is not None
    with pytest.raises(psycopg.errors.UniqueViolation):
        with api_tx() as tx:
            tx.execute("""INSERT INTO possible_tester_clear (person_id, tester_id, cleared_by)
                          VALUES (%(a)s, %(b)s, 'other@example.com')""", dict(a=a['id'], b=b['id']))


@pytest.mark.parametrize('side', ['person', 'tester'])
def test_a_pair_goes_with_either_account(make_person, side):
    a, b = make_person(name='Mig0108C'), make_person(name='Mig0108D')
    with api_tx() as tx:
        tx.execute("""INSERT INTO possible_tester_clear (person_id, tester_id, cleared_by)
                      VALUES (%(a)s, %(b)s, 'staff@example.com')""", dict(a=a['id'], b=b['id']))
        tx.execute('DELETE FROM person WHERE id = %(i)s',
                   dict(i=a['id'] if side == 'person' else b['id']))
        n = tx.execute("""SELECT count(*)::int AS n FROM possible_tester_clear
                           WHERE person_id = %(a)s OR tester_id = %(b)s""",
                       dict(a=a['id'], b=b['id'])).fetchone()['n']
    assert n == 0


def test_cleared_by_is_required(make_person):
    a, b = make_person(name='Mig0108E'), make_person(name='Mig0108F')
    with pytest.raises(psycopg.errors.NotNullViolation):
        with api_tx() as tx:
            tx.execute("""INSERT INTO possible_tester_clear (person_id, tester_id, cleared_by)
                          VALUES (%(a)s, %(b)s, NULL)""", dict(a=a['id'], b=b['id']))
