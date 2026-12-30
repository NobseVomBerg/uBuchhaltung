# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Migration auf 2.12.0 (Schema 2012): die Angaben der Quelle zu einem Buchungssatz (``BookingSources``) und ihre DB-Schicht.

Neu ist die Tabelle ``BookingSources`` (``Booking_ID`` Primärschlüssel, ``Stamp``, ``SourceRow``, ``StackText``): Ein Import aus einer Datenbank legt hier Zeitpunkt, Satznummer und
Stapeltext der Quelle ab. Keine vorhandene Tabelle ändert sich, ``Bookings`` bleibt bei 24 Spalten. Geprüft wird:

* Eine frische und eine migrierte Datenbank haben dieselbe Tabelle, dieselben Tabellen und Indizes – auch aus 2.11.x bis 2.0.x und 1.x.
* Der Bestand bleibt, wie er war: jede Zeile jeder Tabelle; ``BookingSources`` ist leer – nichts wird umgedeutet.
* Eine Datenbank aus einer neueren Version wird nicht geöffnet.
* Eine Zeile fällt mit ihrem Satz weg (``ON DELETE CASCADE``) und hält weder das Löschen noch den Umzug eines Satzes auf (``BookingSources`` steht nicht in ``BOOKING_REFERENCES``).
* ``Database.get_booking_sources``: nur der Zeitraum, streng gelesen. Das Leeren des Bestands leert die Tabelle.

Namen und Werte sind erfundene Testwerte.
"""
import os
import sqlite3
from contextlib import closing

import pytest

import version
from db import Database, SchemaTooNewError, _CoreMixin
from db.bookings import BOOKING_REFERENCES
from db.schema import BOOKING_SOURCES_SCHEMA
from tests import installation
from tests.entry_form_helpers import bank_account, coa, execute, query
from tests.entry_form_world import (to_state_2000, to_state_2001, to_state_2002, to_state_2003, to_state_2004, to_state_2005, to_state_2006,
                                    to_state_2007, to_state_2008, to_state_2009, to_state_2010, to_state_2011)

NEW_TABLE = 'BookingSources'
COLUMNS = [('Booking_ID', 'INTEGER', 0, None, 1), ('Stamp', 'TEXT', 0, None, 0), ('SourceRow', 'INTEGER', 0, None, 0), ('StackText', 'TEXT', 0, None, 0)]
STAMP = '2026-03-10 08:15:00'


def _reopen(path):
    """Die Datei so öffnen, als wäre das Programm neu gestartet worden."""
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return Database(db_name=path)


def _info(path, table=NEW_TABLE):
    with closing(sqlite3.connect(path)) as con:
        return [row[1:] for row in con.execute(f'PRAGMA table_info({table})')]


def _tables(path):
    with closing(sqlite3.connect(path)) as con:
        return {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}


def _indexes(path):
    with closing(sqlite3.connect(path)) as con:
        return {(row[0], row[1]) for row in con.execute("SELECT name, tbl_name FROM sqlite_master WHERE type = 'index'")}


def _contents(path):
    with closing(sqlite3.connect(path)) as con:
        return {table: con.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall() for table in sorted(_tables(path))}


def _rows(path):
    with closing(sqlite3.connect(path)) as con:
        return con.execute('SELECT * FROM BookingSources ORDER BY Booking_ID').fetchall()


def _book(db, date, amount, doc, text='Porto'):
    return db.insert_booking(date, amount, booking_type='entry', document_number=doc, text=text,
                             coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), entry_form='purpose_first')


@pytest.fixture
def stock(tmp_path):
    """Ein Bestand im Stand von 2.11.x: Buchungssätze, einer mit Quellgruppe und Export-Marke – so, wie 2.11.x sie schrieb (ohne die Tabelle ``BookingSources``)."""
    path = str(tmp_path / 'buch.db')
    db = Database(db_name=path)
    bank_account(db, 'Quellen-Bank', 1800)
    first = _book(db, '2026-03-10', -20.0, 'Q-1')
    _book(db, '2026-03-11', -30.0, 'Q-2')
    with closing(sqlite3.connect(path)) as con:
        con.execute("UPDATE Bookings SET SourceGroup = 'sg-1' WHERE ID = ?", (first,))
        con.execute("INSERT INTO BookingExports (Booking_ID, ExportedAt) VALUES (?, '2026-08-01 10:00:00')", (first,))
        con.commit()
    to_state_2011(path)
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return path


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Quellen-Bank', 1800)
    return tmp_db


def _raw(path, sql, params=()):
    with closing(sqlite3.connect(path)) as con:
        con.execute(sql, params)
        con.commit()


# ── Der Ausgangspunkt ────────────────────────────────────────────────────────

def test_the_stock_is_a_2_11_x_database_before_the_migration(stock):
    assert installation.user_version(stock) == 2011
    assert NEW_TABLE not in _tables(stock) and 'BookingExports' in _tables(stock)
    assert len(_contents(stock)['Bookings']) == 2


def test_the_step_back_to_2011_can_be_repeated(stock):
    to_state_2011(stock)
    to_state_2011(stock)
    assert installation.user_version(stock) == 2011 and NEW_TABLE not in _tables(stock)


def test_the_older_steps_also_take_the_table_away(stock):
    _reopen(stock)
    assert NEW_TABLE in _tables(stock)

    to_state_2010(stock)

    assert NEW_TABLE not in _tables(stock) and 'Settings' not in _tables(stock) and installation.user_version(stock) == 2010


def test_this_program_is_a_2_12_x_program():
    assert BOOKING_SOURCES_SCHEMA == 2012
    assert version.SCHEMA_VERSION >= 2012 and version.SCHEMA_STEP >= 12


# ── Frisch = migriert ────────────────────────────────────────────────────────

def test_a_fresh_database_has_the_empty_table_with_exactly_these_columns(tmp_db):
    assert _info(tmp_db.db_name) == COLUMNS
    assert _rows(tmp_db.db_name) == []
    assert installation.user_version(tmp_db.db_name) == version.SCHEMA_VERSION


def test_a_fresh_and_a_migrated_database_have_the_same_columns_tables_and_indexes(stock, tmp_path):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    _reopen(stock)

    assert _info(stock) == _info(fresh) == COLUMNS
    assert _tables(stock) == _tables(fresh) and NEW_TABLE in _tables(stock)
    assert _indexes(stock) == _indexes(fresh)
    with closing(sqlite3.connect(stock)) as a, closing(sqlite3.connect(fresh)) as b:
        for statement in ("SELECT name FROM sqlite_master WHERE type = 'index' ORDER BY name",
                          "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'BookingSources'"):
            assert [r[0] for r in a.execute(statement)] == [r[0] for r in b.execute(statement)]
    assert installation.user_version(stock) == installation.user_version(fresh) == version.SCHEMA_VERSION


@pytest.mark.parametrize('older', [to_state_2011, to_state_2010, to_state_2009, to_state_2008, to_state_2007, to_state_2006, to_state_2005, to_state_2004, to_state_2003,
                                   to_state_2002, to_state_2001, to_state_2000, None],
                         ids=['aus-2.11.x', 'aus-2.10.x', 'aus-2.9.x', 'aus-2.8.x', 'aus-2.7.x', 'aus-2.6.x', 'aus-2.5.x', 'aus-2.4.x', 'aus-2.3.x', 'aus-2.2.x', 'aus-2.1.x',
                              'aus-2.0.x', 'aus-1.x'])
def test_older_stocks_end_with_the_same_tables_and_columns_as_a_fresh_database(stock, tmp_path, older):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    if older is not None:
        older(stock)
    else:
        installation.stamp_user_version(stock, 4)
    assert NEW_TABLE not in _tables(stock)
    _reopen(stock)

    for table in ('Accounts', 'Contacts', 'Bookings', 'CompanyDetails', 'Invoices', 'InvoiceItems', 'InvoicePayments', 'TaxRates', 'BankTransactionDetails', 'BookingExports',
                  'Settings', NEW_TABLE):
        assert _info(stock, table) == _info(fresh, table), table
    assert _tables(stock) == _tables(fresh) and _indexes(stock) == _indexes(fresh)
    assert _rows(stock) == []
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_no_existing_table_changes_and_bookings_keeps_its_24_columns(stock):
    tables = _tables(stock)
    columns = {table: _info(stock, table) for table in tables}

    _reopen(stock)

    assert _tables(stock) == tables | {NEW_TABLE, 'BookingTaxDates', 'YearEndBookings'}        # die Tabellen von 2.13.0 und 2.14.0 entstehen beim selben Start: test_input_tax_dates_schema_2013.py, test_year_end_schema_2014.py
    after = {table: _info(stock, table) for table in tables}
    for table, *added in (('Contacts', 'Website'), ('Invoices', 'SellerWebsite', 'SellerAddressLine', 'BuyerAddressLine'), ('Assets', 'DegressiveRateBp')):      # 2.15.0, 2.16.0 und 2.18.0 hängen beim selben Start Spalten an: test_website_schema_2015.py, test_degressive_rate_schema_2016.py, test_address_line_schema_2018.py
        assert [name for name, *_ in after[table][-len(added):]] == added and after.pop(table)[:-len(added)] == columns.pop(table), table
    assert after == columns
    assert len(_info(stock, 'Bookings')) == 24


def test_existing_rows_stay_untouched_and_the_new_table_is_empty(stock):
    before = _contents(stock)
    assert len(before['Bookings']) == 2 and len(before['BookingExports']) == 1

    _reopen(stock)

    after = _contents(stock)
    assert after.pop(NEW_TABLE) == [] and after.pop('BookingTaxDates') == [] and after.pop('YearEndBookings') == []      # die neuen Tabellen sind leer (BookingTaxDates seit 2.13.0, YearEndBookings seit 2.14.0)
    assert after == before


def test_a_second_start_changes_nothing(stock):
    _reopen(stock)
    after_first = installation.dump(stock)

    _reopen(stock)
    _reopen(stock)

    assert installation.dump(stock) == after_first


def test_a_database_of_a_newer_version_is_not_opened(stock):
    installation.stamp_user_version(stock, version.SCHEMA_VERSION + 1)
    before = installation.dump(stock)

    with pytest.raises(SchemaTooNewError):
        Database(db_name=stock)

    assert installation.dump(stock) == before and NEW_TABLE not in _tables(stock)


# ── Löschen und Umzug ────────────────────────────────────────────────────────

def test_the_table_is_not_a_reference_the_move_check_knows(db):
    with closing(sqlite3.connect(db.db_name)) as con:
        keys = list(con.execute('PRAGMA foreign_key_list(BookingSources)'))
    assert [(key[2], key[3], key[6]) for key in keys] == [('Bookings', 'Booking_ID', 'CASCADE')]
    assert NEW_TABLE not in {table for table, _column in BOOKING_REFERENCES}


def test_deleting_a_booking_deletes_its_row_and_nobody_else_s(db):
    first, second = _book(db, '2026-03-10', -20.0, 'D-1'), _book(db, '2026-03-11', -30.0, 'D-2')
    for booking in (first, second):
        execute(db, 'INSERT INTO BookingSources (Booking_ID, Stamp, SourceRow, StackText) VALUES (?, ?, ?, ?)', (booking, STAMP, booking, 'Porto '))

    db.delete_transaction(first)

    assert query(db, 'SELECT ID FROM Bookings WHERE ID = ?', (first,)) == []
    assert [row[0] for row in query(db, 'SELECT Booking_ID FROM BookingSources')] == [second]


def test_a_booking_with_a_row_in_the_table_can_be_deleted_by_the_app(db):
    booking = _book(db, '2026-03-10', -20.0, 'D-3')
    execute(db, 'INSERT INTO BookingSources (Booking_ID, Stamp, SourceRow, StackText) VALUES (?, ?, ?, ?)', (booking, STAMP, 1, 'Porto'))

    db.delete_transaction(booking)

    assert query(db, 'SELECT COUNT(*) FROM Bookings WHERE ID = ?', (booking,)) == [(0,)]
    assert query(db, 'SELECT COUNT(*) FROM BookingSources') == [(0,)]


# ── get_booking_sources ──────────────────────────────────────────────────────

def _source(db, booking, stamp=STAMP, row_id=7, text='Porto '):
    execute(db, 'INSERT OR REPLACE INTO BookingSources (Booking_ID, Stamp, SourceRow, StackText) VALUES (?, ?, ?, ?)', (booking, stamp, row_id, text))


def test_only_the_rows_of_the_period_are_read(db):
    inside, before, after = _book(db, '2026-03-10', -1.0, 'P-1'), _book(db, '2026-02-28', -2.0, 'P-2'), _book(db, '2026-04-01', -3.0, 'P-3')
    for booking in (inside, before, after):
        _source(db, booking)

    assert db.get_booking_sources('2026-03-01', '2026-03-31') == {inside: (STAMP, 7, 'Porto ')}
    assert set(db.get_booking_sources('2026-02-28', '2026-04-01')) == {inside, before, after}      # die Grenzen zählen mit


def test_a_booking_without_a_row_is_not_in_the_result(db):
    _book(db, '2026-03-10', -1.0, 'P-4')
    assert db.get_booking_sources('2026-03-01', '2026-03-31') == {}


@pytest.mark.parametrize('stamp', [20260310, 2026.5, '2026-01-02', '02.01.2026 10:00:00', '2026-03-10T08:15:00', '2026-03-10 08:15', '', b'2026-03-10 08:15:00'],
                         ids=['Zahl', 'Kommazahl', 'nur-Datum', 'deutsche-Form', 'mit-T', 'ohne-Sekunden', 'leer', 'BLOB'])
def test_a_stamp_that_is_not_in_the_form_reads_as_none_and_the_rest_stays(db, stamp):
    booking = _book(db, '2026-03-10', -1.0, 'S-1')
    _source(db, booking, stamp=stamp)
    assert db.get_booking_sources('2026-03-01', '2026-03-31') == {booking: (None, 7, 'Porto ')}


@pytest.mark.parametrize('row_id', ['abc', 7.5, b'7'], ids=['Text', 'Kommazahl', 'BLOB'])      # Ziffern als Text wandelt die INTEGER-Spalte beim Speichern in die Zahl
def test_a_row_id_that_is_not_a_whole_number_reads_as_none_and_the_rest_stays(db, row_id):
    booking = _book(db, '2026-03-10', -1.0, 'R-1')
    _source(db, booking, row_id=row_id)
    assert db.get_booking_sources('2026-03-01', '2026-03-31') == {booking: (STAMP, None, 'Porto ')}


@pytest.mark.parametrize('text', [b'Porto', 'x' * 2001], ids=['BLOB', 'zu-lang'])      # eine Zahl wandelt die TEXT-Spalte beim Speichern in Text
def test_a_stack_text_that_is_no_text_or_too_long_reads_as_none_and_the_rest_stays(db, text):
    booking = _book(db, '2026-03-10', -1.0, 'T-1')
    _source(db, booking, text=text)
    assert db.get_booking_sources('2026-03-01', '2026-03-31') == {booking: (STAMP, 7, None)}


def test_a_stack_text_of_exactly_2000_characters_is_read(db):
    booking = _book(db, '2026-03-10', -1.0, 'T-2')
    _source(db, booking, text='x' * 2000)
    assert db.get_booking_sources('2026-03-01', '2026-03-31')[booking][2] == 'x' * 2000


def test_a_null_field_reads_as_none(db):
    booking = _book(db, '2026-03-10', -1.0, 'N-1')
    execute(db, 'INSERT INTO BookingSources (Booking_ID) VALUES (?)', (booking,))
    assert db.get_booking_sources('2026-03-01', '2026-03-31') == {booking: (None, None, None)}


def test_reading_writes_nothing_and_leaves_no_lock(db):
    booking = _book(db, '2026-03-10', -1.0, 'L-1')
    _source(db, booking)
    before = installation.dump(db.db_name)

    db.get_booking_sources('2026-03-01', '2026-03-31')

    assert installation.dump(db.db_name) == before
    con = sqlite3.connect(db.db_name, timeout=0.5)
    try:
        con.execute('BEGIN IMMEDIATE')
        con.rollback()
    finally:
        con.close()


# ── Leeren des Bestands ──────────────────────────────────────────────────────

def test_resetting_the_stock_empties_the_table(db):
    booking = _book(db, '2026-03-10', -1.0, 'Z-1')
    _source(db, booking)
    assert len(_rows(db.db_name)) == 1

    db.reset_stock()

    assert _rows(db.db_name) == [] and query(db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]
