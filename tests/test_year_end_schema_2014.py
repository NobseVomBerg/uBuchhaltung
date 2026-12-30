# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Migration auf 2.14.0 (Schema 2014): die Jahresbuchungen der App (``YearEndBookings``).

Neu ist die Tabelle ``YearEndBookings`` (``Booking_ID`` Primärschlüssel, ``Kind``, ``Year`` und ``ChangedSinceExport`` NOT NULL, Letzteres mit Vorgabe 0) mit dem eindeutigen Index ``idx_yearendbookings_kind_year`` auf ``Kind`` und ``Year``: Zu
einem Satz, den die App selbst zum Jahresende gebucht hat, gibt es eine Zeile; je Art und Jahr höchstens eine. Keine vorhandene Tabelle ändert sich, ``Bookings`` bleibt bei 24 Spalten. Geprüft wird:

* Eine frische und eine migrierte Datenbank haben dieselbe Tabelle, dieselben Tabellen und Indizes – auch aus 2.13.x bis 2.0.x und 1.x.
* Der Bestand bleibt, wie er war: jede Zeile jeder Tabelle; ``YearEndBookings`` ist leer – kein vorhandener Satz gilt nachträglich als Jahresbuchung.
* Vor der Umstellung entsteht eine Sicherung (Stand 2013), scheitert sie, bleibt die Datenbank unberührt; bricht die Umstellung ab, rollt sie ganz zurück (Tabelle und Index sind danach wieder weg),
  und ein zweiter Start klappt. Eine Datenbank aus einer neueren Version wird nicht geöffnet.
* Eine Zeile fällt mit ihrem Satz weg (``ON DELETE CASCADE``), steht in ``BOOKING_REFERENCES`` und hält das Löschen eines Satzes nicht auf. Das Leeren des Bestands leert die Tabelle.

Namen und Werte sind erfundene Testwerte.
"""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import version
from db import Database, MigrationBackupError, SchemaTooNewError, _CoreMixin
from db.bookings import BOOKING_REFERENCES
from db.reset import TABLES
from db.schema import YEAR_END_SCHEMA
from tests import installation
from tests.entry_form_helpers import bank_account, coa, query
from tests.entry_form_world import (INDEXES_2017, to_state_2000, to_state_2001, to_state_2002, to_state_2003, to_state_2004, to_state_2005, to_state_2006,
                                    to_state_2007, to_state_2008, to_state_2009, to_state_2010, to_state_2011, to_state_2012, to_state_2013)

NEW_TABLE = 'YearEndBookings'
NEW_INDEX = 'idx_yearendbookings_kind_year'
COLUMNS = [('Booking_ID', 'INTEGER', 0, None, 1), ('Kind', 'TEXT', 1, None, 0), ('Year', 'INTEGER', 1, None, 0), ('ChangedSinceExport', 'INTEGER', 1, '0', 0)]      # Name, Typ, NOT NULL, Vorgabe, PK (ohne die laufende Nummer)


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
    """Die Zeilen von ``YearEndBookings`` (Satz, Art, Jahr), nach Satz."""
    with closing(sqlite3.connect(path)) as con:
        return con.execute('SELECT Booking_ID, Kind, Year FROM YearEndBookings ORDER BY Booking_ID').fetchall()


def _book(db, date, amount, doc, text='Porto'):
    return db.insert_booking(date, amount, booking_type='entry', document_number=doc, text=text, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800),
                             entry_form='purpose_first')


def _link(db, booking, kind='gwg', year=2021):
    with closing(db._get_connection()) as con:
        con.execute('INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, ?, ?)', (booking, kind, year))
        con.commit()


@pytest.fixture
def stock(tmp_path):
    """Ein Bestand im Stand von 2.13.x: Buchungssätze, einer mit Quellgruppe und Export-Marke – so, wie 2.13.x sie schrieb (ohne die Tabelle ``YearEndBookings``)."""
    path = str(tmp_path / 'buch.db')
    db = Database(db_name=path)
    bank_account(db, 'Jahres-Bank', 1800)
    first = _book(db, '2026-03-10', -20.0, 'J-1')
    _book(db, '2026-03-11', -30.0, 'J-2')
    with closing(sqlite3.connect(path)) as con:
        con.execute("UPDATE Bookings SET SourceGroup = 'sg-1' WHERE ID = ?", (first,))
        con.execute("INSERT INTO BookingExports (Booking_ID, ExportedAt) VALUES (?, '2026-08-01 10:00:00')", (first,))
        con.execute("INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, '2026-03-12')", (first,))
        con.commit()
    to_state_2013(path)
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return path


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Jahres-Bank', 1800)
    return tmp_db


# ── Der Ausgangspunkt ────────────────────────────────────────────────────────

def test_the_stock_is_a_2_13_x_database_before_the_migration(stock):
    assert installation.user_version(stock) == 2013
    assert NEW_TABLE not in _tables(stock) and (NEW_INDEX, NEW_TABLE) not in _indexes(stock)
    assert {'BookingExports', 'BookingSources', 'BookingTaxDates'} <= _tables(stock)             # die Stufen davor sind da
    contents = _contents(stock)
    assert len(contents['Bookings']) == 2 and len(contents['BookingExports']) == 1 and len(contents['BookingTaxDates']) == 1


def test_the_step_back_to_2013_can_be_repeated(stock):
    to_state_2013(stock)
    to_state_2013(stock)
    assert installation.user_version(stock) == 2013 and NEW_TABLE not in _tables(stock)


def test_the_older_steps_also_take_the_table_and_the_index_away(stock):
    """Jeder ältere Stand beginnt mit ``to_state_2013``: Er trägt Tabelle und Index nie – sonst wäre er kein Stand von damals."""
    _reopen(stock)
    assert NEW_TABLE in _tables(stock) and (NEW_INDEX, NEW_TABLE) in _indexes(stock)

    to_state_2012(stock)

    assert NEW_TABLE not in _tables(stock) and (NEW_INDEX, NEW_TABLE) not in _indexes(stock)
    assert 'BookingTaxDates' not in _tables(stock) and installation.user_version(stock) == 2012


def test_this_program_is_a_2_14_x_program():
    assert YEAR_END_SCHEMA == 2014
    assert version.SCHEMA_VERSION >= 2014 and version.SCHEMA_STEP >= 14


# ── Frisch = migriert ────────────────────────────────────────────────────────

def test_a_fresh_database_has_the_empty_table_with_exactly_these_columns_and_the_index(tmp_db):
    assert _info(tmp_db.db_name) == COLUMNS                                                  # Art und Jahr NOT NULL, keine Vorgabe
    assert _stored(tmp_db.db_name) == []
    assert (NEW_INDEX, NEW_TABLE) in _indexes(tmp_db.db_name)
    assert installation.user_version(tmp_db.db_name) == version.SCHEMA_VERSION


def test_the_index_is_unique_on_kind_and_year(tmp_db):
    with closing(sqlite3.connect(tmp_db.db_name)) as con:
        (listing,) = [row for row in con.execute(f'PRAGMA index_list({NEW_TABLE})') if row[1] == NEW_INDEX]
        columns = [row[2] for row in con.execute(f'PRAGMA index_info({NEW_INDEX})')]
    assert listing[2] == 1 and columns == ['Kind', 'Year']


def test_the_booking_is_the_primary_key_and_kind_and_year_are_unique_and_never_null(db):
    first, second = _book(db, '2026-03-10', -20.0, 'K-1'), _book(db, '2026-03-11', -30.0, 'K-2')
    with closing(db._get_connection()) as con:
        con.execute('INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, ?, ?)', (first, 'gwg', 2021))
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, ?, ?)', (first, 'gwg', 2022))      # je Satz eine Zeile
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, ?, ?)', (second, 'gwg', 2021))     # je Art und Jahr eine Zeile
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, NULL, 2022)', (second,))
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, ?, NULL)', (second, 'gwg'))
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO YearEndBookings (Booking_ID, Kind, Year, ChangedSinceExport) VALUES (?, ?, 2022, NULL)', (second, 'gwg'))
        with pytest.raises(sqlite3.IntegrityError):
            con.execute('INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, ?, ?)', (second + 1000, 'gwg', 2022))   # ein Satz, den es nicht gibt
        con.execute('INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, ?, ?)', (second, 'andere', 2021))           # eine andere Art im selben Jahr geht


def test_a_fresh_and_a_migrated_database_have_the_same_columns_tables_and_indexes(stock, tmp_path):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    _reopen(stock)

    assert _info(stock) == _info(fresh) == COLUMNS
    assert _tables(stock) == _tables(fresh) and NEW_TABLE in _tables(stock)
    assert _indexes(stock) == _indexes(fresh) and (NEW_INDEX, NEW_TABLE) in _indexes(stock)
    with closing(sqlite3.connect(stock)) as a, closing(sqlite3.connect(fresh)) as b:
        for statement in ("SELECT name FROM sqlite_master WHERE type = 'index' ORDER BY name",
                          "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'YearEndBookings'",
                          "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_yearendbookings_kind_year'"):
            assert [r[0] for r in a.execute(statement)] == [r[0] for r in b.execute(statement)]
    assert installation.user_version(stock) == installation.user_version(fresh) == version.SCHEMA_VERSION


@pytest.mark.parametrize('older', [to_state_2013, to_state_2012, to_state_2011, to_state_2010, to_state_2009, to_state_2008, to_state_2007, to_state_2006, to_state_2005, to_state_2004,
                                   to_state_2003, to_state_2002, to_state_2001, to_state_2000, None],
                         ids=['aus-2.13.x', 'aus-2.12.x', 'aus-2.11.x', 'aus-2.10.x', 'aus-2.9.x', 'aus-2.8.x', 'aus-2.7.x', 'aus-2.6.x', 'aus-2.5.x', 'aus-2.4.x', 'aus-2.3.x', 'aus-2.2.x',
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
                  'Settings', 'BookingSources', 'BookingTaxDates', NEW_TABLE):
        assert _info(stock, table) == _info(fresh, table), table
    assert _tables(stock) == _tables(fresh) and _indexes(stock) == _indexes(fresh)
    assert _stored(stock) == []
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_no_existing_table_changes_and_bookings_keeps_its_24_columns(stock):
    tables = _tables(stock)
    columns = {table: _info(stock, table) for table in tables}
    indexes = _indexes(stock)

    _reopen(stock)

    assert _tables(stock) == tables | {NEW_TABLE}
    after = {table: _info(stock, table) for table in tables}
    for table, *added in (('Contacts', 'Website'), ('Invoices', 'SellerWebsite', 'SellerAddressLine', 'BuyerAddressLine'), ('Assets', 'DegressiveRateBp')):      # 2.15.0, 2.16.0 und 2.18.0 hängen beim selben Start Spalten an: test_website_schema_2015.py, test_degressive_rate_schema_2016.py, test_address_line_schema_2018.py
        assert [name for name, *_ in after[table][-len(added):]] == added and after.pop(table)[:-len(added)] == columns.pop(table), table
    assert after == columns
    assert len(_info(stock, 'Bookings')) == 24
    assert _indexes(stock) == indexes | {(NEW_INDEX, NEW_TABLE)} | INDEXES_2017                # neu ist nur der Index der neuen Tabelle, dazu die von 2.17.0


# ── Der Bestand bleibt ───────────────────────────────────────────────────────

def test_existing_rows_stay_untouched_and_the_new_table_is_empty(stock):
    before = _contents(stock)
    assert len(before['Bookings']) == 2 and len(before['BookingExports']) == 1 and len(before['BookingTaxDates']) == 1

    _reopen(stock)

    after = _contents(stock)
    assert after.pop(NEW_TABLE) == []                                                         # kein vorhandener Satz gilt nachträglich als Jahresbuchung
    assert after == before                                                                    # jede Zeile jeder Tabelle, auch die Quellklammer, die Export-Marke und das Vorsteuer-Datum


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
    assert installation.user_version(str(backup)) == 2013
    assert NEW_TABLE not in _tables(str(backup))
    assert installation.dump(str(backup)) == before                                          # Zeile für Zeile der alte Stand
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_a_failing_backup_stops_the_opening_and_leaves_the_stock_at_2013(stock):
    before = installation.dump(stock)
    (Path(stock).parent / 'backup').write_text('ist eine Datei, kein Ordner')

    with pytest.raises(MigrationBackupError):
        _reopen(stock)

    assert installation.user_version(stock) == 2013 and installation.dump(stock) == before
    assert NEW_TABLE not in _tables(stock)
    (Path(stock).parent / 'backup').unlink()                                                 # Ursache behoben: jetzt klappt es
    _reopen(stock)
    assert installation.user_version(stock) == version.SCHEMA_VERSION and NEW_TABLE in _tables(stock)


def test_an_aborted_migration_rolls_the_table_and_the_index_back(stock, monkeypatch):
    before = installation.dump(stock)
    original = Database._ensure_year_end_schema

    def boom(self, cursor):
        original(self, cursor)
        assert cursor.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'YearEndBookings'").fetchone()      # die Tabelle ist schon angelegt …
        assert cursor.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_yearendbookings_kind_year'").fetchone()
        raise RuntimeError('Abbruch mitten in der Umstellung')                               # … und dann scheitert die Umstellung

    monkeypatch.setattr(Database, '_ensure_year_end_schema', boom)
    try:
        with pytest.raises(RuntimeError, match='Abbruch'):
            _reopen(stock)
    finally:
        monkeypatch.undo()

    assert installation.user_version(stock) == 2013
    assert NEW_TABLE not in _tables(stock) and (NEW_INDEX, NEW_TABLE) not in _indexes(stock)
    assert installation.dump(stock) == before                                                # Tabellen, Indizes, Zeilen wie vorher

    _reopen(stock)                                                                           # und beim nächsten Start klappt es
    assert installation.user_version(stock) == version.SCHEMA_VERSION and NEW_TABLE in _tables(stock)
    assert _stored(stock) == []


def test_a_table_that_is_already_there_does_not_stop_the_migration_and_keeps_its_row(stock):
    with closing(sqlite3.connect(stock)) as con:
        first = con.execute('SELECT MIN(ID) FROM Bookings').fetchone()[0]
        con.execute('CREATE TABLE YearEndBookings (Booking_ID INTEGER PRIMARY KEY, Kind TEXT NOT NULL, Year INTEGER NOT NULL, ChangedSinceExport INTEGER NOT NULL DEFAULT 0, FOREIGN KEY (Booking_ID) REFERENCES Bookings(ID) ON DELETE CASCADE)')    # halb durchgeführt
        con.execute("INSERT INTO YearEndBookings (Booking_ID, Kind, Year) VALUES (?, 'gwg', 2021)", (first,))
        con.commit()

    _reopen(stock)

    assert installation.user_version(stock) == version.SCHEMA_VERSION
    assert _stored(stock) == [(first, 'gwg', 2021)]                                          # nicht neu angelegt, nicht geleert
    assert (NEW_INDEX, NEW_TABLE) in _indexes(stock)                                         # der fehlende Index kommt nach


def test_a_database_of_a_newer_version_is_not_opened(stock):
    installation.stamp_user_version(stock, max(2014, version.SCHEMA_VERSION + 1))
    before = installation.dump(stock)

    with pytest.raises(SchemaTooNewError):
        Database(db_name=stock)

    assert installation.dump(stock) == before and NEW_TABLE not in _tables(stock)            # nichts angefasst, nichts zurückgestempelt


# ── Löschen, Verweise, Leeren ────────────────────────────────────────────────

def test_the_table_hangs_on_the_booking_with_a_cascade_and_is_a_reference_the_move_check_knows(db):
    with closing(sqlite3.connect(db.db_name)) as con:
        keys = list(con.execute(f'PRAGMA foreign_key_list({NEW_TABLE})'))
    assert [(key[2], key[3], key[6]) for key in keys] == [('Bookings', 'Booking_ID', 'CASCADE')]
    assert (NEW_TABLE, 'Booking_ID') in BOOKING_REFERENCES                                   # test_invoice_reissue.py hält die Liste gegen das Schema


def test_deleting_a_booking_deletes_its_row_and_nobody_else_s(db):
    first, second = _book(db, '2021-12-31', -20.0, 'D-1'), _book(db, '2022-12-31', -30.0, 'D-2')
    _link(db, first, year=2021)
    _link(db, second, year=2022)

    with closing(db._get_connection()) as con:                                               # die Verbindung der Anwendung schaltet die Fremdschlüssel ein
        con.execute('DELETE FROM Bookings WHERE ID = ?', (first,))
        con.commit()

    assert query(db, 'SELECT ID FROM Bookings WHERE ID = ?', (first,)) == []
    assert _stored(db.db_name) == [(second, 'gwg', 2022)]


def test_a_booking_with_a_row_can_be_deleted_by_the_app(db):
    booking = _book(db, '2021-12-31', -20.0, 'D-3')
    _link(db, booking)

    db.delete_transaction(booking)

    assert query(db, 'SELECT COUNT(*) FROM Bookings WHERE ID = ?', (booking,)) == [(0,)]
    assert _stored(db.db_name) == []


def test_a_booking_with_a_row_counts_as_one_that_has_something_attached(db):
    booking, other = _book(db, '2021-12-31', -20.0, 'A-1'), _book(db, '2022-12-31', -30.0, 'A-2')

    def attached(*ids):
        with closing(db._get_connection()) as conn:
            return Database._booking_attachments_exist(conn, list(ids))

    assert attached(booking, other) is False
    _link(db, booking)
    assert attached(booking) is True and attached(booking, other) is True and attached(other) is False


def test_resetting_the_stock_empties_the_table(db):
    assert TABLES[NEW_TABLE] == 'empty'
    _link(db, _book(db, '2021-12-31', -20.0, 'Z-1'))
    assert len(_stored(db.db_name)) == 1

    db.reset_stock()

    assert _stored(db.db_name) == [] and query(db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]


def test_the_table_is_listed_in_the_overview_of_the_about_page_and_in_the_export(db, tmp_path):
    booking = _book(db, '2021-12-31', -20.0, 'E-1')
    assert dict(db.get_table_statistics())[NEW_TABLE] == 0
    _link(db, booking)
    assert dict(db.get_table_statistics())[NEW_TABLE] == 1

    target = tmp_path / 'export' / 'db.sql'
    db.export_to_sql(str(target))

    assert f'INSERT INTO "YearEndBookings" ("Booking_ID", "Kind", "Year", "ChangedSinceExport") VALUES\n({booking}, \'gwg\', 2021, 0);' in target.read_text(encoding='utf-8')
