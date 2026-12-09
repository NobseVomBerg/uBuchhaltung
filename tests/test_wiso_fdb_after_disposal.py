# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Datenbank-Import aus WISO: der Satz einer Anlage nach ihrem Abgangsjahr (``docs/regeln/import.md``, „Vorausgeplante AfA“).

Eine Anlage, verkauft am 30.06.2025, mit gewöhnlicher AfA 2024 und 2025 („AfA-Konto an Anlagekonto“) und einem Satz am 31.12.2026 über
0,01 in umgekehrter Richtung („Anlagekonto an AfA-Konto“) – was WISO für eine abgegangene Anlage weiterplant. Der Satz bleibt weg, solange sein
Datum nach dem Stichtag liegt (``memo_rows_skipped``); ist es erreicht, kommt er wie jeder andere Satz mit
(``WisoBooking.after_disposal_year``) – auch nachgetragen, wenn ein Lauf vor seinem Datum seine Gruppe schon angelegt hat. Eine Planzeile der
Anlage gibt es für das Jahr nicht. Jeder Fall läuft zweimal: mit eigener Gruppe (``ACCOUNTINGID``) je Satz und mit allen Sätzen in EINER Gruppe.
Den Stichtag gibt immer der Parameter ``today`` vor, nie die Uhr. Alle Namen und Beträge sind erfunden.
"""
import sqlite3
from contextlib import closing

import pytest

from importers.wiso_fdb import read_wiso_database
from tests.entry_form_helpers import euer, execute, query
from tests.test_wiso_fdb_subaccounts_afa import _afa_bookings, _afa_records, _asset, _fdb, _on_accounts, _one_group, _plan, _record, coa, run

SOLD = '2025-06-30'
BEFORE, AFTER = '2026-06-30', '2027-01-15'               # Stichtage: vor und nach dem Datum des Satzes (31.12.2026)
ASSET = _asset(number=1, label='Verkauft', sale=SOLD, plan=[('2024-12-31', 1250.0, 1250.0), ('2025-12-31', 900.0, 2150.0)])
GROUPS = pytest.mark.parametrize('one_group', [False, True], ids=['eigene-Gruppen', 'eine-Gruppe'])


def _records(with_memo=True, one_group=False):
    """Die AfA 2024 und 2025 – und (``with_memo``) der Satz 2026 über 0,01 „Anlagekonto an AfA-Konto“."""
    records = _afa_records(ASSET)
    if with_memo:
        records.append(_record(320, 4832, 0.01, 'Afa fuer Inventar Verkauft', date='2026-12-31', INVENTORYID=ASSET['id']))
    return _one_group(records) if one_group else records


def _path(tmp_path, one_group, with_memo=True, name='a.fdb'):
    return _fdb(tmp_path / name, _records(with_memo, one_group), assets=[ASSET])


def _dump(db):
    with closing(sqlite3.connect(db.db_name)) as conn:
        return [line for line in conn.iterdump() if 'sqlite_sequence' not in line]      # der Zähler der Planzeilen läuft bei jedem Lauf weiter


def _memo(db):
    """Der Satz 2026 in der App: (Konto, Gegenkonto, Betrag, Form, Quellgruppe)."""
    return [row for row in _on_accounts(db) if row[2] == 100]


def _bookings(db):
    return query(db, 'SELECT * FROM Bookings ORDER BY ID')


@GROUPS
def test_a_fresh_import_after_the_date_books_the_satz_and_leaves_the_plan_alone(db_with_coa, tmp_path, one_group):
    result = run(db_with_coa, _path(tmp_path, one_group), today=AFTER)

    assert result['memo_rows_skipped'] == 0 and result['imported'] == 3
    reader = [b for b in read_wiso_database(str(_path(tmp_path, one_group, name='b.fdb')), today=AFTER).bookings if b.date == '2026-12-31']
    assert len(reader) == 1 and reader[0].after_disposal_year
    stored = _memo(db_with_coa)
    assert [(row[0], row[1], row[3]) for row in stored] == [(520, 6222, reader[0].form)]          # Anlagekonto an AfA-Konto, Form wie der Leser sie liefert
    assert [row[2] for row in stored] == [100]                                    # 0,01 in Minor Units
    assert [row[0] for row in _afa_bookings(db_with_coa)] == ['2024-12-31', '2025-12-31']       # „6222 an 520“: nur die gewöhnlichen


@GROUPS
def test_the_plan_has_no_row_for_the_year_of_the_satz(db_with_coa, tmp_path, one_group):
    result = run(db_with_coa, _path(tmp_path, one_group), today=AFTER)

    assert [(row[0], row[3]) for row in _plan(db_with_coa)] == [(2024, 'booked'), (2025, 'booked')]
    assert result['depreciation_conflicts'] == 0 and result['future_depreciations_skipped'] == 0


@GROUPS
def test_the_plan_and_the_warnings_are_those_of_an_import_without_the_satz(tmp_path_factory, one_group):
    from db import Database
    outcomes = []
    for with_memo in (True, False):
        folder = tmp_path_factory.mktemp('base')
        db = Database(db_name=str(folder / 'x.db'))
        db.load_test_seed_data()
        result = run(db, _path(folder, one_group, with_memo), today=AFTER)
        keys = ('depreciation_conflicts', 'depreciation_conflict_rows', 'future_depreciations_skipped', 'future_depreciations_kept',
                'depreciation_plan_mismatches', 'depreciation_rest_warnings', 'asset_warnings', 'errors', 'warnings')
        outcomes.append((_plan(db), {key: result.get(key) for key in keys}))
    assert outcomes[0] == outcomes[1]


@GROUPS
def test_a_fresh_import_before_the_date_leaves_the_satz_out_and_counts_it(db_with_coa, tmp_path, one_group):
    result = run(db_with_coa, _path(tmp_path, one_group), today=BEFORE)

    assert result['memo_rows_skipped'] == 1 and result['imported'] == 2
    assert result['future_depreciations_skipped'] == 0                            # keine vorausgeplante AfA, nur Erinnerungswert
    assert _memo(db_with_coa) == []
    assert [row[0] for row in _afa_bookings(db_with_coa)] == ['2024-12-31', '2025-12-31']
    assert [row[3] for row in _plan(db_with_coa)] == ['booked', 'booked']


@GROUPS
def test_a_later_import_adds_the_satz_once_and_changes_nothing_else(db_with_coa, tmp_path, one_group):
    path = _path(tmp_path, one_group)
    run(db_with_coa, path, today=BEFORE)
    before = _bookings(db_with_coa)
    plan = _plan(db_with_coa)

    second = run(db_with_coa, path, today=AFTER)

    assert (second['imported'], second['memo_rows_skipped']) == (1, 0)
    after = _bookings(db_with_coa)
    assert after[:len(before)] == before and len(after) == len(before) + 1          # nur der eine Satz ist neu
    assert len(_memo(db_with_coa)) == 1 and _plan(db_with_coa) == plan

    dump = _dump(db_with_coa)
    third = run(db_with_coa, path, today=AFTER)
    assert third['imported'] == 0 and _dump(db_with_coa) == dump


@GROUPS
def test_the_satz_added_later_equals_that_of_a_fresh_import(db_with_coa, tmp_path, one_group):
    from db import Database
    run(db_with_coa, _path(tmp_path, one_group), today=BEFORE)
    run(db_with_coa, _path(tmp_path, one_group), today=AFTER)

    fresh = Database(db_name=str(tmp_path / 'fresh.db'))
    fresh.load_test_seed_data()
    run(fresh, _path(tmp_path, one_group, name='c.fdb'), today=AFTER)

    assert _on_accounts(db_with_coa) == _on_accounts(fresh) and _plan(db_with_coa) == _plan(fresh)


@GROUPS
def test_a_second_run_right_after_a_fresh_import_after_the_date_changes_nothing(db_with_coa, tmp_path, one_group):
    path = _path(tmp_path, one_group)
    run(db_with_coa, path, today=AFTER)
    dump = _dump(db_with_coa)

    second = run(db_with_coa, path, today=AFTER)

    assert second['imported'] == 0 and _dump(db_with_coa) == dump


def _delete_the_afa_2025_in_the_app(db):
    execute(db, 'UPDATE AssetDepreciations SET Booking_ID = NULL WHERE Year = 2025')
    execute(db, "DELETE FROM Bookings WHERE DateBooking = '2025-12-31' AND COA_ID = ? AND CounterCOA_ID = ?", (coa(db, 6222), coa(db, 520)))


def test_a_deleted_ordinary_afa_booking_that_was_its_whole_group_comes_back(db_with_coa, tmp_path):
    """Festgehalten, wie es ist (weicht von der Erwartung des Auftrags ab): Trägt die Gruppe nur diesen einen Satz, ist sie nach dem Löschen
    unbekannt – der Satz kommt wie jeder neue."""
    path = _path(tmp_path, False)
    run(db_with_coa, path, today=AFTER)
    _delete_the_afa_2025_in_the_app(db_with_coa)

    second = run(db_with_coa, path, today=AFTER)

    assert [row[0] for row in _afa_bookings(db_with_coa)] == ['2024-12-31', '2025-12-31'] and second['imported'] == 1


def test_a_deleted_ordinary_afa_booking_of_a_known_group_is_not_created_again(db_with_coa, tmp_path):
    """Bestehende Regel: Ein gelöschter Satz einer bekannten Gruppe kommt nicht wieder – nur der Satz nach dem Abgangsjahr wird dort nachgetragen."""
    path = _path(tmp_path, True)
    run(db_with_coa, path, today=AFTER)
    _delete_the_afa_2025_in_the_app(db_with_coa)
    stored = _bookings(db_with_coa)

    second = run(db_with_coa, path, today=AFTER)

    assert [row[0] for row in _afa_bookings(db_with_coa)] == ['2024-12-31']
    assert second['imported'] == 0 and _bookings(db_with_coa) == stored


@GROUPS
def test_the_euer_of_2026_carries_the_satz_with_the_sign_the_booking_has(db_with_coa, tmp_path, one_group):
    """Die EÜR zeigt Aufwand negativ: Die gewöhnliche AfA 2025 steht mit −900, der Satz „Anlagekonto an AfA-Konto“ als +0,01 (die AfA sinkt um einen Cent)."""
    run(db_with_coa, _path(tmp_path, one_group), today=AFTER)
    assert str(euer(db_with_coa, '2025-01-01', '2025-12-31')[6222]) == '-900.0'
    with_satz = euer(db_with_coa, '2026-01-01', '2026-12-31')

    assert list(with_satz) == [6222] and str(with_satz[6222]) == '0.01'
    run(db_with_coa, _path(tmp_path, one_group), today=BEFORE)                    # nichts ändert sich, der Satz steht schon
    assert euer(db_with_coa, '2026-01-01', '2026-12-31') == with_satz
