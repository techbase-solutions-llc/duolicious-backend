"""Migration 0107: the tester link table (TEC-2355).

The deploy runs every migration file on each release, so the file must be
safe to run twice and keep the links it already holds.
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
    _apply('0107_tester_link.sql')
    _apply('0107_tester_link.sql')


def _columns() -> dict:
    with api_tx('read committed') as tx:
        return {r['column_name']: r for r in tx.execute(
            """SELECT column_name, data_type, is_nullable, column_default
                 FROM information_schema.columns
                WHERE table_name = 'tester_link'""").fetchall()}


def test_the_table_has_the_contract_columns():
    cols = _columns()
    assert set(cols) == {'id', 'code', 'label', 'created_at', 'created_by',
                         'revoked_at', 'claims', 'last_claimed_at'}
    for name in ('code', 'label', 'created_at', 'created_by', 'claims'):
        assert cols[name]['is_nullable'] == 'NO', name
    assert cols['revoked_at']['is_nullable'] == 'YES'
    assert cols['last_claimed_at']['is_nullable'] == 'YES'


def test_a_second_run_keeps_the_links():
    with api_tx() as tx:
        lid = tx.execute(
            """INSERT INTO tester_link (code, label, created_by)
               VALUES ('mig0107-keep-aaaaaaaaaaaa', 'Kept', 'staff@example.com')
               RETURNING id""").fetchone()['id']
    try:
        _apply('0107_tester_link.sql')
        with api_tx('read committed') as tx:
            row = tx.execute('SELECT label, claims FROM tester_link WHERE id = %(i)s',
                             dict(i=lid)).fetchone()
        assert row['label'] == 'Kept' and row['claims'] == 0
    finally:
        with api_tx() as tx:
            tx.execute('DELETE FROM tester_link WHERE id = %(i)s', dict(i=lid))


@pytest.mark.parametrize('label', ['', '   ', 'x' * 81])
def test_a_label_must_have_1_to_80_characters(label):
    with pytest.raises(psycopg.errors.CheckViolation):
        with api_tx() as tx:
            tx.execute(
                """INSERT INTO tester_link (code, label, created_by)
                   VALUES ('mig0107-label-aaaaaaaaaaa', %(l)s, 'staff@example.com')""",
                dict(l=label))


def test_codes_are_unique():
    with api_tx() as tx:
        tx.execute("""INSERT INTO tester_link (code, label, created_by)
                      VALUES ('mig0107-dupe-aaaaaaaaaaaa', 'One', 'staff@example.com')""")
    try:
        with pytest.raises(psycopg.errors.UniqueViolation):
            with api_tx() as tx:
                tx.execute("""INSERT INTO tester_link (code, label, created_by)
                              VALUES ('mig0107-dupe-aaaaaaaaaaaa', 'Two', 'staff@example.com')""")
    finally:
        with api_tx() as tx:
            tx.execute("DELETE FROM tester_link WHERE code = 'mig0107-dupe-aaaaaaaaaaaa'")
