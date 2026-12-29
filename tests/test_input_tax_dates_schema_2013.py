# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Migration auf 2.13.0 (Schema 2013): das Vorsteuer-Datum eines Buchungssatzes (``BookingTaxDates``) und seine DB-Schicht.

Neu ist die Tabelle ``BookingTaxDates`` (``Booking_ID`` Primärschlüssel, ``InputTaxDate`` NOT NULL): Zu einem Satz, dem jemand ein Vorsteuer-Datum gesetzt hat, gibt es eine Zeile; keine Zeile heißt
„nicht gesetzt“. Keine vorhandene Tabelle ändert sich, ``Bookings`` bleibt bei 24 Spalten. Geprüft wird:

* Eine frische und eine migrierte Datenbank haben dieselbe Tabelle, dieselben Tabellen und Indizes – auch aus 2.12.x bis 2.0.x und 1.x.
* Der Bestand bleibt, wie er war: jede Zeile jeder Tabelle; ``BookingTaxDates`` ist leer – nichts wird umgedeutet.
* Vor der Umstellung entsteht eine Sicherung (Stand 2012), scheitert sie, bleibt die Datenbank unberührt; bricht die Umstellung ab, rollt sie ganz zurück (die Tabelle ist danach wieder weg), und
  ein zweiter Start klappt. Eine Datenbank aus einer neueren Version wird nicht geöffnet.
* Eine Zeile fällt mit ihrem Satz weg (``ON DELETE CASCADE``), steht in ``BOOKING_REFERENCES`` und hält das Löschen eines Satzes nicht auf. Das Leeren des Bestands leert die Tabelle.
* Die Bausteine der Datenbankschicht (``db/input_tax_dates.py``): ``get_input_tax_date``/``get_input_tax_dates`` lesen streng, ``set_input_tax_date`` setzt, ersetzt und setzt zurück – abgelehnte Werte,
  eine Bankbewegung und ein fehlender Satz schreiben nichts, EINE Transaktion, das Replay-Log nach dem Commit und nur bei einer Änderung, nie eine offene Sperre.

Namen und Werte sind erfundene Testwerte.
"""
import datetime
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import userctx
import version
from db import Database, MigrationBackupError, SchemaTooNewError, _CoreMixin
from db.bookings import BOOKING_REFERENCES
from db.input_tax_dates import (INPUT_TAX_DATE_ENTRY_ONLY, INPUT_TAX_DATE_GONE, INPUT_TAX_DATE_INVALID, InputTaxDateRefused,
                                InputTaxDatesMixin)
from db.reset import TABLES
from db.schema import INPUT_TAX_DATES_SCHEMA
from tests import installation
from tests.entry_form_helpers import bank_account, coa, execute, query
from tests.entry_form_world import (INDEXES_2017, to_state_2000, to_state_2001, to_state_2002, to_state_2003, to_state_2004, to_state_2005, to_state_2006,
                                    to_state_2007, to_state_2008, to_state_2009, to_state_2010, to_state_2011, to_state_2012)

NEW_TABLE = 'BookingTaxDates'
COLUMNS = [('Booking_ID', 'INTEGER', 0, None, 1), ('InputTaxDate', 'DATE', 1, None, 0)]      # Name, Typ, NOT NULL, Vorgabe, PK (ohne die laufende Nummer)
DATE = '2026-03-05'
OTHER = '2026-04-20'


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


def _backups(path):
    directory = Path(path).parent / 'backup'
    return sorted(directory.iterdir()) if directory.is_dir() else []


def _contents(path):
    with closing(sqlite3.connect(path)) as con:
        tables = sorted(r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))
        return {table: con.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall() for table in tables}


def _stored(path):
    """Die Zeilen von ``BookingTaxDates`` (Satz, Datum), nach Satz."""
    with closing(sqlite3.connect(path)) as con:
        return con.execute('SELECT Booking_ID, InputTaxDate FROM BookingTaxDates ORDER BY Booking_ID').fetchall()


def _raw(db, sql, params=()):
    """Eine Anweisung an der Anwendung vorbei (wie die SQL-Konsole): sie wird festgeschrieben, die Zeilen kommen zurück."""
    with closing(sqlite3.connect(db.db_name)) as con:
        rows = con.execute(sql, params).fetchall()
        con.commit()
        return rows


def _book(db, date, amount, doc, text='Porto', parent=None):
    return db.insert_booking(date, amount, booking_type='entry', document_number=doc, text=text, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800),
                             entry_form='purpose_first', parent_booking_id=parent)


def _assert_not_locked(db):
    """Nach einer Ablehnung oder einem Fehler hält keine Verbindung mehr die Schreibsperre: Ein anderer Schreiber kommt sofort durch."""
    con = sqlite3.connect(db.db_name, timeout=0.5)
    try:
        con.execute('BEGIN IMMEDIATE')
        con.rollback()
    finally:
        con.close()


@pytest.fixture
def stock(tmp_path):
    """Ein Bestand im Stand von 2.12.x: Buchungssätze, einer mit Quellgruppe, Export-Marke und Angaben der Quelle – so, wie 2.12.x sie schrieb (ohne die Tabelle ``BookingTaxDates``)."""
    path = str(tmp_path / 'buch.db')
    db = Database(db_name=path)
    bank_account(db, 'Vorsteuer-Bank', 1800)
    first = _book(db, '2026-03-10', -20.0, 'V-1')
    _book(db, '2026-03-11', -30.0, 'V-2')
    with closing(sqlite3.connect(path)) as con:
        con.execute("UPDATE Bookings SET SourceGroup = 'sg-1' WHERE ID = ?", (first,))
        con.execute("INSERT INTO BookingExports (Booking_ID, ExportedAt) VALUES (?, '2026-08-01 10:00:00')", (first,))
        con.execute("INSERT INTO BookingSources (Booking_ID, Stamp, SourceRow, StackText) VALUES (?, '2026-03-10 08:15:00', 7, 'Porto ')", (first,))
        con.commit()
    to_state_2012(path)
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return path


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Vorsteuer-Bank', 1800)
    return tmp_db


@pytest.fixture
def logged(monkeypatch):
    """Die Einträge, die ins Replay-Log gehen (``Database._log_sql``): ``(SQL, Parameter, Beschreibung, festgeschriebener Stand der Tabelle im Augenblick des Eintrags)``. Der Stand kommt über
    eine eigene Verbindung – sie sieht nur, was schon festgeschrieben ist."""
    entries = []

    def record(self, sql, params, description):
        entries.append((sql, params, description, _stored(self.db_name)))

    monkeypatch.setattr(Database, '_log_sql', record)
    return entries


@pytest.fixture
def statements(monkeypatch):
    """Alle Anweisungen, die die Datenbankschicht über ihre Verbindungen schickt, in ihrer Reihenfolge."""
    seen = []
    original = Database._get_connection

    def traced(self):
        conn = original(self)
        conn.set_trace_callback(seen.append)
        return conn

    monkeypatch.setattr(Database, '_get_connection', traced)
    return seen


# ── Der Ausgangspunkt ────────────────────────────────────────────────────────

def test_the_stock_is_a_2_12_x_database_before_the_migration(stock):
    assert installation.user_version(stock) == 2012
    assert NEW_TABLE not in _tables(stock) and {'BookingExports', 'BookingSources'} <= _tables(stock)         # die Stufen davor sind da, mit Zeilen
    contents = _contents(stock)
    assert len(contents['Bookings']) == 2 and len(contents['BookingExports']) == 1 and len(contents['BookingSources']) == 1


def test_the_step_back_to_2012_can_be_repeated(stock):
    to_state_2012(stock)
    to_state_2012(stock)
    assert installation.user_version(stock) == 2012 and NEW_TABLE not in _tables(stock)


def test_the_older_steps_also_take_the_table_away(stock):
    """Jeder ältere Stand beginnt mit ``to_state_2012``: Er trägt die Tabelle nie – sonst wäre er kein Stand von damals."""
    _reopen(stock)
    assert NEW_TABLE in _tables(stock)

    to_state_2011(stock)

    assert NEW_TABLE not in _tables(stock) and 'BookingSources' not in _tables(stock) and installation.user_version(stock) == 2011


def test_this_program_is_a_2_13_x_program():
    assert INPUT_TAX_DATES_SCHEMA == 2013
    assert version.SCHEMA_VERSION >= 2013 and version.SCHEMA_STEP >= 13


# ── Frisch = migriert ────────────────────────────────────────────────────────

def test_a_fresh_database_has_the_empty_table_with_exactly_these_columns(tmp_db):
    assert _info(tmp_db.db_name) == COLUMNS                                                  # Datum NOT NULL, keine Vorgabe
    assert _stored(tmp_db.db_name) == []
    assert installation.user_version(tmp_db.db_name) == version.SCHEMA_VERSION


def test_the_booking_is_the_primary_key_and_the_date_is_never_null(db):
    first, second = _book(db, '2026-03-10', -20.0, 'K-1'), _book(db, '2026-03-11', -30.0, 'K-2')
    with closing(db._get_connection()) as con:
        con.execute('INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, ?)', (first, DATE))
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, ?)', (first, OTHER))      # je Satz eine Zeile
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, NULL)', (second,))
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, ?)', (second + 1000, DATE))      # ein Satz, den es nicht gibt


def test_a_fresh_and_a_migrated_database_have_the_same_columns_tables_and_indexes(stock, tmp_path):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    _reopen(stock)

    assert _info(stock) == _info(fresh) == COLUMNS
    assert _tables(stock) == _tables(fresh) and NEW_TABLE in _tables(stock)
    assert _indexes(stock) == _indexes(fresh)
    with closing(sqlite3.connect(stock)) as a, closing(sqlite3.connect(fresh)) as b:
        for statement in ("SELECT name FROM sqlite_master WHERE type = 'index' ORDER BY name",
                          "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'BookingTaxDates'"):
            assert [r[0] for r in a.execute(statement)] == [r[0] for r in b.execute(statement)]
    assert installation.user_version(stock) == installation.user_version(fresh) == version.SCHEMA_VERSION


@pytest.mark.parametrize('older', [to_state_2012, to_state_2011, to_state_2010, to_state_2009, to_state_2008, to_state_2007, to_state_2006, to_state_2005, to_state_2004,
                                   to_state_2003, to_state_2002, to_state_2001, to_state_2000, None],
                         ids=['aus-2.12.x', 'aus-2.11.x', 'aus-2.10.x', 'aus-2.9.x', 'aus-2.8.x', 'aus-2.7.x', 'aus-2.6.x', 'aus-2.5.x', 'aus-2.4.x', 'aus-2.3.x', 'aus-2.2.x',
                              'aus-2.1.x', 'aus-2.0.x', 'aus-1.x'])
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
                  'Settings', 'BookingSources', NEW_TABLE):
        assert _info(stock, table) == _info(fresh, table), table
    assert _tables(stock) == _tables(fresh) and _indexes(stock) == _indexes(fresh)
    assert _stored(stock) == []
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_no_existing_table_changes_and_bookings_keeps_its_24_columns(stock):
    tables = _tables(stock)
    columns = {table: _info(stock, table) for table in tables}
    indexes = _indexes(stock)

    _reopen(stock)

    assert _tables(stock) == tables | {NEW_TABLE, 'YearEndBookings'}                          # die Tabelle von 2.14.0 entsteht beim selben Start: test_year_end_schema_2014.py
    after = {table: _info(stock, table) for table in tables}
    for table, column in (('Contacts', 'Website'), ('Invoices', 'SellerWebsite'), ('Assets', 'DegressiveRateBp')):      # 2.15.0 und 2.16.0 hängen beim selben Start je eine Spalte an: test_website_schema_2015.py, test_degressive_rate_schema_2016.py
        assert after[table][-1][0] == column and after.pop(table)[:-1] == columns.pop(table), table
    assert after == columns
    assert len(_info(stock, 'Bookings')) == 24
    assert _indexes(stock) - indexes == {('idx_yearendbookings_kind_year', 'YearEndBookings')} | INDEXES_2017      # die Tabelle bringt keinen Index mit (der Schlüssel ist der Primärschlüssel); neu sind nur die von 2.14.0 und 2.17.0


# ── Der Bestand bleibt ───────────────────────────────────────────────────────

def test_existing_rows_stay_untouched_and_the_new_table_is_empty(stock):
    before = _contents(stock)
    assert len(before['Bookings']) == 2 and len(before['BookingExports']) == 1 and len(before['BookingSources']) == 1

    _reopen(stock)

    after = _contents(stock)
    assert after.pop(NEW_TABLE) == [] and after.pop('YearEndBookings') == []                  # die Tabelle von 2.14.0 kommt leer dazu
    assert after == before                                                                    # jede Zeile jeder Tabelle, auch die Quellklammer, die Export-Marke und die Angaben der Quelle


def test_a_second_start_changes_nothing_and_makes_no_second_backup(stock):
    _reopen(stock)
    after_first, backups = installation.dump(stock), _backups(stock)

    _reopen(stock)
    _reopen(stock)

    assert installation.dump(stock) == after_first and _backups(stock) == backups


# ── Sicherung, Abbruch, Wiederholung ─────────────────────────────────────────

def test_the_migration_makes_a_backup_of_the_old_state_first(stock):
    before = installation.dump(stock)

    _reopen(stock)

    (backup,) = _backups(stock)
    assert backup.name.endswith(f'_vor_{version.APP_VERSION}_buch.db') and backup.name[:8].isdigit()
    assert installation.user_version(str(backup)) == 2012
    assert NEW_TABLE not in _tables(str(backup))
    assert installation.dump(str(backup)) == before                                          # Zeile für Zeile der alte Stand
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_a_failing_backup_stops_the_opening_and_leaves_the_stock_at_2012(stock):
    before = installation.dump(stock)
    (Path(stock).parent / 'backup').write_text('ist eine Datei, kein Ordner')

    with pytest.raises(MigrationBackupError):
        _reopen(stock)

    assert installation.user_version(stock) == 2012 and installation.dump(stock) == before
    assert NEW_TABLE not in _tables(stock)
    (Path(stock).parent / 'backup').unlink()                                                 # Ursache behoben: jetzt klappt es
    _reopen(stock)
    assert installation.user_version(stock) == version.SCHEMA_VERSION and NEW_TABLE in _tables(stock)


def test_an_aborted_migration_rolls_the_table_back(stock, monkeypatch):
    before = installation.dump(stock)
    original = Database._ensure_input_tax_dates_schema

    def boom(self, cursor):
        original(self, cursor)
        assert cursor.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'BookingTaxDates'").fetchone()      # die Tabelle ist schon angelegt …
        raise RuntimeError('Abbruch mitten in der Umstellung')                               # … und dann scheitert die Umstellung

    monkeypatch.setattr(Database, '_ensure_input_tax_dates_schema', boom)
    try:
        with pytest.raises(RuntimeError, match='Abbruch'):
            _reopen(stock)
    finally:
        monkeypatch.undo()

    assert installation.user_version(stock) == 2012
    assert NEW_TABLE not in _tables(stock)
    assert installation.dump(stock) == before                                                # Tabellen, Indizes, Zeilen wie vorher

    _reopen(stock)                                                                           # und beim nächsten Start klappt es
    assert installation.user_version(stock) == version.SCHEMA_VERSION and NEW_TABLE in _tables(stock)
    assert _stored(stock) == []


def test_a_table_that_is_already_there_does_not_stop_the_migration_and_keeps_its_row(stock):
    with closing(sqlite3.connect(stock)) as con:
        first = con.execute('SELECT MIN(ID) FROM Bookings').fetchone()[0]
        con.execute('CREATE TABLE BookingTaxDates (Booking_ID INTEGER PRIMARY KEY, InputTaxDate DATE NOT NULL, FOREIGN KEY (Booking_ID) REFERENCES Bookings(ID) ON DELETE CASCADE)')    # halb durchgeführt
        con.execute('INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, ?)', (first, DATE))
        con.commit()

    db = _reopen(stock)

    assert installation.user_version(stock) == version.SCHEMA_VERSION
    assert _stored(stock) == [(first, DATE)]                                                 # nicht neu angelegt, nicht geleert
    assert db.get_input_tax_date(first) == DATE


def test_a_database_of_a_newer_version_is_not_opened(stock):
    installation.stamp_user_version(stock, max(2013, version.SCHEMA_VERSION + 1))
    before = installation.dump(stock)

    with pytest.raises(SchemaTooNewError):
        Database(db_name=stock)

    assert installation.dump(stock) == before and NEW_TABLE not in _tables(stock)            # nichts angefasst, nichts zurückgestempelt


# ── Löschen, Verweise, Leeren ────────────────────────────────────────────────

def test_the_table_hangs_on_the_booking_with_a_cascade_and_is_a_reference_the_move_check_knows(db):
    with closing(sqlite3.connect(db.db_name)) as con:
        keys = list(con.execute('PRAGMA foreign_key_list(BookingTaxDates)'))
    assert [(key[2], key[3], key[6]) for key in keys] == [('Bookings', 'Booking_ID', 'CASCADE')]
    assert (NEW_TABLE, 'Booking_ID') in BOOKING_REFERENCES                                   # test_invoice_reissue.py hält die Liste gegen das Schema


def test_a_booking_with_a_date_counts_as_one_that_has_something_attached(db):
    booking, other = _book(db, '2026-03-10', -20.0, 'A-1'), _book(db, '2026-03-11', -30.0, 'A-2')

    def attached(*ids):
        with closing(db._get_connection()) as conn:
            return Database._booking_attachments_exist(conn, list(ids))

    assert attached(booking, other) is False
    db.set_input_tax_date(booking, DATE)
    assert attached(booking) is True and attached(booking, other) is True and attached(other) is False


def test_deleting_a_booking_deletes_its_row_and_nobody_else_s(db):
    first, second = _book(db, '2026-03-10', -20.0, 'D-1'), _book(db, '2026-03-11', -30.0, 'D-2')
    db.set_input_tax_date(first, DATE)
    db.set_input_tax_date(second, OTHER)

    db.delete_transaction(first)

    assert query(db, 'SELECT ID FROM Bookings WHERE ID = ?', (first,)) == []
    assert _stored(db.db_name) == [(second, OTHER)]


def test_a_booking_with_a_date_can_be_deleted_by_the_app(db):
    booking = _book(db, '2026-03-10', -20.0, 'D-3')
    db.set_input_tax_date(booking, DATE)

    db.delete_transaction(booking)

    assert query(db, 'SELECT COUNT(*) FROM Bookings WHERE ID = ?', (booking,)) == [(0,)]
    assert _stored(db.db_name) == []


def test_deleting_a_bank_movement_takes_its_children_s_dates_with_it(db):
    bank = db.insert_booking('2026-03-10', -20.0, booking_type='bank', account_id=bank_account(db, 'Zweite Bank', 1810))
    child, loose = _book(db, '2026-03-10', -20.0, 'D-4', parent=bank), _book(db, '2026-03-12', -5.0, 'D-5')
    db.set_input_tax_date(child, DATE)
    db.set_input_tax_date(loose, OTHER)

    db.delete_transaction(bank)

    assert query(db, 'SELECT ID FROM Bookings WHERE ID IN (?, ?)', (bank, child)) == []
    assert _stored(db.db_name) == [(loose, OTHER)]


def test_resetting_the_stock_empties_the_table(db):
    assert TABLES[NEW_TABLE] == 'empty'
    booking = _book(db, '2026-03-10', -20.0, 'Z-1')
    db.set_input_tax_date(booking, DATE)
    assert len(_stored(db.db_name)) == 1

    db.reset_stock()

    assert _stored(db.db_name) == [] and query(db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]


def test_the_table_is_listed_in_the_overview_of_the_about_page_and_in_the_export(db, tmp_path):
    booking = _book(db, '2026-03-10', -20.0, 'E-1')
    assert dict(db.get_table_statistics())[NEW_TABLE] == 0
    db.set_input_tax_date(booking, DATE)
    assert dict(db.get_table_statistics())[NEW_TABLE] == 1

    target = tmp_path / 'export' / 'db.sql'
    db.export_to_sql(str(target))

    assert f'INSERT INTO "BookingTaxDates" ("Booking_ID", "InputTaxDate") VALUES\n({booking}, \'{DATE}\');' in target.read_text(encoding='utf-8')


# ── Setzen, ersetzen, zurücksetzen ───────────────────────────────────────────

def test_the_database_class_carries_the_mixin_and_the_fixed_sentences():
    assert issubclass(Database, InputTaxDatesMixin) and issubclass(InputTaxDateRefused, ValueError)
    assert INPUT_TAX_DATE_INVALID == 'Ungültiges Datum.'
    assert INPUT_TAX_DATE_ENTRY_ONLY == 'Ein Vorsteuer-Datum gibt es nur an einem Buchungssatz.'
    assert INPUT_TAX_DATE_GONE == 'Diesen Buchungssatz gibt es nicht (mehr).'
    assert InputTaxDateRefused(INPUT_TAX_DATE_GONE).gone is True and InputTaxDateRefused(INPUT_TAX_DATE_ENTRY_ONLY).gone is False      # der Satz allein genügt


def test_a_date_is_stored_read_back_and_one_row_exists_per_booking(db):
    booking = _book(db, '2026-03-10', -20.0, 'S-1')
    assert db.get_input_tax_date(booking) is None

    assert db.set_input_tax_date(booking, DATE) is True

    assert db.get_input_tax_date(booking) == DATE and _stored(db.db_name) == [(booking, DATE)]


def test_a_new_date_replaces_the_old_one_and_the_same_date_changes_nothing(db, logged):
    booking = _book(db, '2026-03-10', -20.0, 'S-2')
    logged.clear()

    assert [db.set_input_tax_date(booking, value) for value in (DATE, DATE, OTHER, OTHER, DATE)] == [True, False, True, False, True]

    assert _stored(db.db_name) == [(booking, DATE)] and db.get_input_tax_date(booking) == DATE
    assert [entry[1] for entry in logged] == [(booking, DATE), (booking, OTHER), (booking, DATE)]      # nur die drei Änderungen


def test_none_resets_the_date_and_only_that_one(db, logged):
    first, second = _book(db, '2026-03-10', -20.0, 'S-3'), _book(db, '2026-03-11', -30.0, 'S-4')
    db.set_input_tax_date(first, DATE)
    db.set_input_tax_date(second, OTHER)
    logged.clear()

    assert db.set_input_tax_date(first, None) is True

    assert db.get_input_tax_date(first) is None and db.get_input_tax_date(second) == OTHER and _stored(db.db_name) == [(second, OTHER)]
    assert [entry[1:3] for entry in logged] == [((first,), 'Delete input tax date')]


def test_resetting_what_is_not_set_changes_nothing_and_logs_nothing(db, logged):
    booking = _book(db, '2026-03-10', -20.0, 'S-5')
    logged.clear()
    before = installation.dump(db.db_name)

    assert db.set_input_tax_date(booking, None) is False

    assert installation.dump(db.db_name) == before and logged == []
    _assert_not_locked(db)


@pytest.mark.parametrize('date', ['1900-01-01', '2200-12-31', '2024-02-29', '2026-12-31'])
def test_the_limits_of_the_range_and_a_leap_day_are_valid(db, date):
    booking = _book(db, '2026-03-10', -20.0, 'S-6')

    assert db.set_input_tax_date(booking, date) is True
    assert db.get_input_tax_date(booking) == date


def test_a_child_entry_of_a_bank_movement_takes_a_date(db):
    bank = db.insert_booking('2026-03-10', -20.0, booking_type='bank', account_id=bank_account(db, 'Zweite Bank', 1810))
    child = _book(db, '2026-03-10', -20.0, 'S-7', parent=bank)

    assert db.set_input_tax_date(child, DATE) is True
    assert db.get_input_tax_date(child) == DATE


INVALID_DATES = [
    pytest.param('2026-02-30', id='Tag-gibt-es-nicht'), pytest.param('2026-02-29', id='kein-Schaltjahr'), pytest.param('2026-13-01', id='Monat-gibt-es-nicht'),
    pytest.param(' 2026-01-01', id='Leerraum-davor'), pytest.param('2026-01-01 ', id='Leerraum-dahinter'), pytest.param('2026-01-01\n', id='Zeilenumbruch'),
    pytest.param('1899-12-31', id='vor-1900'), pytest.param('2201-01-01', id='nach-2200'),
    pytest.param('2026-1-1', id='ohne-führende-Nullen'), pytest.param('01.01.2026', id='deutsche-Schreibweise'), pytest.param('20260101', id='ohne-Striche'),
    pytest.param('2026-01-01T00:00:00', id='mit-Uhrzeit'), pytest.param('', id='leer'), pytest.param('morgen', id='Text'),
    pytest.param('２０２６-０１-０１', id='Ziffern-anderer-Breite'),
    pytest.param(20260101, id='Zahl'), pytest.param(2026.0, id='Kommazahl'), pytest.param(True, id='Wahrheitswert'), pytest.param(b'2026-01-01', id='Bytes'),
    pytest.param(['2026-01-01'], id='Liste'), pytest.param(datetime.date(2026, 1, 1), id='Datumsobjekt')]


@pytest.mark.parametrize('date', INVALID_DATES)
def test_an_invalid_date_writes_nothing_and_keeps_the_old_one(db, logged, statements, date):
    booking = _book(db, '2026-03-10', -20.0, 'I-1')
    db.set_input_tax_date(booking, DATE)
    logged.clear()
    statements.clear()
    before = installation.dump(db.db_name)

    with pytest.raises(ValueError) as refused:
        db.set_input_tax_date(booking, date)

    assert str(refused.value) == INPUT_TAX_DATE_INVALID and not isinstance(refused.value, InputTaxDateRefused)      # ein fester Satz, nie der Wert darin
    assert statements == []                                                                  # nicht einmal eine Verbindung wurde gebraucht
    assert installation.dump(db.db_name) == before and db.get_input_tax_date(booking) == DATE and logged == []
    _assert_not_locked(db)


@pytest.mark.parametrize('date', INVALID_DATES)
def test_an_invalid_date_does_not_create_a_row_either(db, date):
    booking = _book(db, '2026-03-10', -20.0, 'I-2')

    with pytest.raises(ValueError):
        db.set_input_tax_date(booking, date)

    assert _stored(db.db_name) == [] and db.get_input_tax_date(booking) is None


def test_an_invalid_date_is_refused_before_the_booking_is_looked_at(db):
    with pytest.raises(ValueError) as refused:
        db.set_input_tax_date(987654, '2026-02-30')

    assert str(refused.value) == INPUT_TAX_DATE_INVALID and not isinstance(refused.value, InputTaxDateRefused)


def test_a_bank_movement_is_refused_and_nothing_is_written(db, logged):
    bank = db.insert_booking('2026-03-10', -20.0, booking_type='bank', account_id=bank_account(db, 'Zweite Bank', 1810))
    logged.clear()
    before = installation.dump(db.db_name)

    for date in (DATE, None):                                                                # auch das Zurücksetzen: Es gibt das Datum an einer Bewegung nicht
        with pytest.raises(InputTaxDateRefused) as refused:
            db.set_input_tax_date(bank, date)

        assert str(refused.value) == INPUT_TAX_DATE_ENTRY_ONLY and refused.value.gone is False
        assert isinstance(refused.value, ValueError)

    assert installation.dump(db.db_name) == before and logged == []
    _assert_not_locked(db)


def test_a_booking_without_a_type_is_no_entry_either(db):
    booking = _book(db, '2026-03-10', -20.0, 'T-1')
    execute(db, 'UPDATE Bookings SET BookingType = NULL WHERE ID = ?', (booking,))

    with pytest.raises(InputTaxDateRefused) as refused:
        db.set_input_tax_date(booking, DATE)

    assert str(refused.value) == INPUT_TAX_DATE_ENTRY_ONLY and refused.value.gone is False and _stored(db.db_name) == []


@pytest.mark.parametrize('booking_id', [987654, 0, -1], ids=['unbekannt', 'null', 'negativ'])
def test_a_missing_booking_is_refused_and_nothing_is_written(db, logged, booking_id):
    _book(db, '2026-03-10', -20.0, 'M-1')
    logged.clear()
    before = installation.dump(db.db_name)

    for date in (DATE, None):
        with pytest.raises(InputTaxDateRefused) as refused:
            db.set_input_tax_date(booking_id, date)

        assert str(refused.value) == INPUT_TAX_DATE_GONE and refused.value.gone is True

    assert installation.dump(db.db_name) == before and logged == []
    _assert_not_locked(db)


# ── Lesen ────────────────────────────────────────────────────────────────────

def test_without_a_row_the_date_is_not_set_and_reading_writes_nothing(db, logged):
    booking = _book(db, '2026-03-10', -20.0, 'R-1')
    logged.clear()
    before = installation.dump(db.db_name)

    assert db.get_input_tax_date(booking) is None
    assert db.get_input_tax_dates([booking]) == {} and db.get_input_tax_dates([]) == {} and db.get_input_tax_date(987654) is None

    assert installation.dump(db.db_name) == before and logged == []
    _assert_not_locked(db)


def test_the_dates_of_several_bookings_come_in_one_dictionary_without_the_unset_ones(db):
    first, second, third = (_book(db, '2026-03-10', -1.0, 'R-2'), _book(db, '2026-03-11', -2.0, 'R-3'), _book(db, '2026-03-12', -3.0, 'R-4'))
    db.set_input_tax_date(first, DATE)
    db.set_input_tax_date(third, OTHER)

    assert db.get_input_tax_dates([first, second, third, 987654]) == {first: DATE, third: OTHER}
    assert db.get_input_tax_dates(iter([third])) == {third: OTHER}                          # jede Folge von IDs, nicht nur eine Liste


def test_many_ids_are_read_in_blocks_and_none_at_a_boundary_is_lost(db):
    ids = (1, 499, 500, 501, 999, 1000, 1001, 1499, 1500, 1501)
    with closing(db._get_connection()) as conn:
        conn.executemany("INSERT INTO Bookings (ID, DateBooking, Amount, BookingType) VALUES (?, '2026-03-10', 0, 'entry')", [(number,) for number in ids])
        conn.executemany('INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, ?)', [(number, DATE) for number in ids])
        conn.commit()

    assert db.get_input_tax_dates(range(1, 1600)) == {number: DATE for number in ids}
    assert db.get_input_tax_dates(list(range(1, 1600)) + list(ids)) == {number: DATE for number in ids}      # doppelte IDs stören nicht


def test_reading_many_ids_is_one_select_per_block_and_opens_no_transaction(db, statements):
    statements.clear()

    db.get_input_tax_dates(range(1, 1202))

    assert len(statements) == 3 and all(statement.startswith('SELECT') for statement in statements)      # 500 + 500 + 201
    statements.clear()
    db.get_input_tax_date(1)
    assert len(statements) == 1 and statements[0].startswith('SELECT')


STORED_NONSENSE = [
    pytest.param('2026-02-30', id='Tag-gibt-es-nicht'), pytest.param(' 2026-03-05', id='Leerraum-davor'), pytest.param('2026-03-05 ', id='Leerraum-dahinter'),
    pytest.param('2026-03-05\n', id='Zeilenumbruch'), pytest.param('1899-12-31', id='vor-1900'), pytest.param('2201-01-01', id='nach-2200'),
    pytest.param('abc', id='Text'), pytest.param('', id='leer'), pytest.param('05.03.2026', id='deutsche-Schreibweise'), pytest.param('2026-03-05T10:00:00', id='mit-Uhrzeit'),
    pytest.param(20260305, id='Zahl'), pytest.param('20260305', id='Ziffern-als-Text'),      # eine Datumsspalte wandelt Ziffern beim Speichern in die Zahl
    pytest.param(2026.5, id='Kommazahl'), pytest.param(1, id='eins'), pytest.param(b'2026-03-05', id='BLOB'), pytest.param(b'', id='leerer-BLOB')]


@pytest.mark.parametrize('stored', STORED_NONSENSE)
def test_a_value_that_is_no_date_reads_as_not_set_and_never_raises(db, stored):
    booking, fine = _book(db, '2026-03-10', -20.0, 'N-1'), _book(db, '2026-03-11', -30.0, 'N-2')
    _raw(db, 'INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, ?)', (booking, stored))
    db.set_input_tax_date(fine, DATE)

    assert db.get_input_tax_date(booking) is None
    assert db.get_input_tax_dates([booking, fine]) == {fine: DATE}                           # die anderen Zeilen derselben Abfrage bleiben lesbar


def test_a_text_that_is_not_utf8_reads_as_not_set_and_never_raises(db):
    booking, fine = _book(db, '2026-03-10', -20.0, 'N-3'), _book(db, '2026-03-11', -30.0, 'N-4')
    _raw(db, 'INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, CAST(? AS TEXT))', (booking, b'2026-03-\xff\xfe'))
    db.set_input_tax_date(fine, DATE)
    assert _raw(db, 'SELECT typeof(InputTaxDate) FROM BookingTaxDates WHERE Booking_ID = ?', (booking,)) == [('text',)]      # für SQLite ein Text …
    with pytest.raises(sqlite3.OperationalError):
        _raw(db, 'SELECT InputTaxDate FROM BookingTaxDates WHERE Booking_ID = ?', (booking,))                                  # … den ein einfaches Lesen nicht decodieren kann

    assert db.get_input_tax_date(booking) is None and db.get_input_tax_dates([booking, fine]) == {fine: DATE}


@pytest.mark.parametrize('stored', STORED_NONSENSE + [pytest.param(b'\xff', id='kein-UTF-8')])
def test_a_valid_date_replaces_a_value_that_is_no_date_and_a_reset_removes_it(db, logged, stored):
    booking = _book(db, '2026-03-10', -20.0, 'N-5')
    logged.clear()
    marker = 'CAST(? AS TEXT)' if stored == b'\xff' else '?'
    _raw(db, f'INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, {marker})', (booking, stored))

    assert db.set_input_tax_date(booking, DATE) is True                                      # der Wert zählt nie als dasselbe Datum
    assert _stored(db.db_name) == [(booking, DATE)]

    _raw(db, f'UPDATE BookingTaxDates SET InputTaxDate = {marker} WHERE Booking_ID = ?', (stored, booking))
    assert db.set_input_tax_date(booking, None) is True                                      # eine Zeile gab es, sie entfällt
    assert _stored(db.db_name) == [] and [entry[2] for entry in logged] == ['Set input tax date', 'Delete input tax date']


def test_only_the_row_of_the_asked_booking_is_read(db):
    first, second = _book(db, '2026-03-10', -20.0, 'O-1'), _book(db, '2026-03-11', -30.0, 'O-2')
    db.set_input_tax_date(second, DATE)

    assert db.get_input_tax_date(first) is None and db.get_input_tax_date(second) == DATE


# ── Transaktion und Replay-Log ───────────────────────────────────────────────

def test_a_write_is_one_immediate_transaction(db, statements):
    booking = _book(db, '2026-03-10', -20.0, 'X-1')
    statements.clear()

    db.set_input_tax_date(booking, DATE)

    assert statements[0] == 'BEGIN IMMEDIATE' and statements[-1] == 'COMMIT'
    assert [statement for statement in statements if statement.startswith(('INSERT', 'DELETE', 'UPDATE'))] == [
        f"INSERT OR REPLACE INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES ({booking}, '{DATE}')"]


def test_a_reset_is_one_immediate_transaction(db, statements):
    booking = _book(db, '2026-03-10', -20.0, 'X-2')
    db.set_input_tax_date(booking, DATE)
    statements.clear()

    db.set_input_tax_date(booking, None)

    assert statements[0] == 'BEGIN IMMEDIATE' and statements[-1] == 'COMMIT'
    assert [statement for statement in statements if statement.startswith(('INSERT', 'DELETE', 'UPDATE'))] == [f'DELETE FROM BookingTaxDates WHERE Booking_ID = {booking}']


def test_a_refusal_rolls_back_without_a_write(db, statements):
    bank = db.insert_booking('2026-03-10', -20.0, booking_type='bank', account_id=bank_account(db, 'Zweite Bank', 1810))
    statements.clear()

    with pytest.raises(InputTaxDateRefused):
        db.set_input_tax_date(bank, DATE)

    assert statements[0] == 'BEGIN IMMEDIATE' and statements[-1] == 'ROLLBACK'
    assert not [statement for statement in statements if statement.startswith(('INSERT', 'DELETE', 'UPDATE'))]


def test_the_replay_log_gets_the_entry_after_the_commit(db, logged):
    booking = _book(db, '2026-03-10', -20.0, 'L-1')
    logged.clear()

    db.set_input_tax_date(booking, DATE)

    ((sql, params, description, committed),) = logged
    assert sql == 'INSERT OR REPLACE INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, ?)' and params == (booking, DATE) and description == 'Set input tax date'
    assert committed == [(booking, DATE)]                                                    # beim Eintrag war die Zeile schon festgeschrieben


def test_a_replacement_and_a_reset_are_logged_in_their_order_each_after_its_commit(db, logged):
    booking = _book(db, '2026-03-10', -20.0, 'L-2')
    logged.clear()

    db.set_input_tax_date(booking, DATE)
    db.set_input_tax_date(booking, OTHER)
    db.set_input_tax_date(booking, None)

    assert [(entry[1], entry[2]) for entry in logged] == [((booking, DATE), 'Set input tax date'), ((booking, OTHER), 'Set input tax date'),
                                                          ((booking,), 'Delete input tax date')]
    assert [entry[3] for entry in logged] == [[(booking, DATE)], [(booking, OTHER)], []]      # jedes Mal nach dem Commit
    assert logged[2][0] == 'DELETE FROM BookingTaxDates WHERE Booking_ID = ?'


def test_a_failing_write_logs_nothing_and_holds_no_lock(db, logged):
    booking = _book(db, '2026-03-10', -20.0, 'L-3')
    logged.clear()
    _raw(db, 'DROP TABLE BookingTaxDates')                                                   # das Schreiben scheitert in der Transaktion

    with pytest.raises(sqlite3.OperationalError):
        db.set_input_tax_date(booking, DATE)

    assert logged == []
    _assert_not_locked(db)


def test_no_lock_stays_after_any_outcome(db):
    booking = _book(db, '2026-03-10', -20.0, 'L-4')
    bank = db.insert_booking('2026-03-10', -20.0, booking_type='bank', account_id=bank_account(db, 'Zweite Bank', 1810))

    db.set_input_tax_date(booking, DATE)
    _assert_not_locked(db)
    db.set_input_tax_date(booking, DATE)
    _assert_not_locked(db)
    db.set_input_tax_date(booking, None)
    _assert_not_locked(db)
    for refused in ((bank, DATE), (987654, DATE), (booking, '2026-02-30')):
        with pytest.raises(ValueError):
            db.set_input_tax_date(*refused)
        _assert_not_locked(db)


def _log_lines():
    path = os.path.join(userctx.user_data_dir(), 'sql_operations.sql')
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8') as handle:
        return [line for line in handle.read().splitlines() if 'BookingTaxDates' in line]


def test_the_logged_lines_are_single_lines_of_valid_sql_and_replay_to_the_same_table(db):
    booking = _book(db, '2026-03-10', -20.0, 'L-5')
    for date in (DATE, OTHER, None, DATE, DATE):
        db.set_input_tax_date(booking, date)
    lines = _log_lines()

    assert lines == [f"INSERT OR REPLACE INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES ({booking}, '{DATE}');",
                     f"INSERT OR REPLACE INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES ({booking}, '{OTHER}');",
                     f'DELETE FROM BookingTaxDates WHERE Booking_ID = {booking};',
                     f"INSERT OR REPLACE INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES ({booking}, '{DATE}');"]       # das zweite DATE am Ende ändert nichts
    expected = _stored(db.db_name)
    _raw(db, 'DELETE FROM BookingTaxDates')
    with closing(sqlite3.connect(db.db_name)) as con:
        con.execute('PRAGMA foreign_keys = ON')
        for line in lines:
            con.execute(line)
        con.commit()
    assert _stored(db.db_name) == expected == [(booking, DATE)]
