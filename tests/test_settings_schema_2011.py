# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Migration auf 2.11.0 (Schema 2011): die Einstellungen eines Benutzers (``Settings``) und ihre DB-Schicht.

Neu ist die Tabelle ``Settings`` (``Name`` TEXT PRIMARY KEY, ``Value`` TEXT NOT NULL): je Name ein Eintrag, der erste ist die gewählte Ansicht des Dashboards. Keine vorhandene Tabelle
ändert sich. Geprüft wird:

* Eine frische und eine migrierte Datenbank haben dieselbe Tabelle, dieselben Tabellen und Indizes – auch aus 2.10.x bis 2.0.x und 1.x.
* Der Bestand bleibt, wie er war: jede Zeile jeder Tabelle; ``Settings`` ist leer – nichts wird umgedeutet.
* Vor der Umstellung entsteht eine Sicherung (Stand 2010), scheitert sie, bleibt die Datenbank unberührt; bricht die Umstellung ab, rollt sie ganz zurück (die Tabelle ist danach wieder
  weg), und ein zweiter Start klappt. Eine Datenbank aus einer neueren Version (2012) wird nicht geöffnet.
* Die Bausteine der Datenbankschicht (``db/settings.py``): ``get_setting`` und ``set_setting`` – Positivliste der Namen, strenges Lesen, Ersetzen statt Doppeln, Löschen mit ``None``,
  abgelehnte Werte schreiben nichts, EINE Transaktion, das Replay-Log nach dem Commit.

Namen und Werte sind erfundene Testwerte.
"""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import userctx
import version
from db import Database, MigrationBackupError, SchemaTooNewError, _CoreMixin
from db.schema import SETTINGS_SCHEMA
from db.settings import (SETTING_DASHBOARD_VIEW, SETTING_NAME_UNKNOWN, SETTING_NAMES, SETTING_VALUE_INVALID, SETTING_VALUE_MAX,
                         SettingsMixin)
from tests import installation
from tests.document_helpers import add_contacts, add_document
from tests.entry_form_world import (INDEXES_2017, to_state_2000, to_state_2001, to_state_2002, to_state_2003, to_state_2004, to_state_2005, to_state_2006,
                                    to_state_2007, to_state_2008, to_state_2009, to_state_2010)
from tests.shortcuts import link_payment

NEW_TABLE = 'Settings'
COLUMNS = [('Name', 'TEXT', 0, None, 1), ('Value', 'TEXT', 1, None, 0)]       # Name, Typ, NOT NULL, Vorgabe, PK (ohne die laufende Nummer)
NAME = SETTING_DASHBOARD_VIEW
DETAILS = {'value_date': '2026-07-03', 'end_to_end_id': 'E2E-4711', 'mandate_ref': 'MANDAT-1', 'creditor_id': 'DE98ZZZ09999999999', 'bank_ref': 'BANK-0815'}


def _reopen(path):
    """Die Datei so öffnen, als wäre das Programm neu gestartet worden."""
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return Database(db_name=path)


def _info(path, table=NEW_TABLE):
    with closing(sqlite3.connect(path)) as con:
        return [row[1:] for row in con.execute(f'PRAGMA table_info({table})')]     # ohne die laufende Nummer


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
        tables = sorted(r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))
        return {t: con.execute(f'SELECT * FROM "{t}" ORDER BY 1').fetchall() for t in tables}


def _stored(path):
    """Die Zeilen von ``Settings`` (Name, Wert), nach Namen."""
    with closing(sqlite3.connect(path)) as con:
        return con.execute('SELECT Name, Value FROM Settings ORDER BY Name').fetchall()


def _raw(db, query, params=()):
    """Eine Anweisung an der Anwendung vorbei (wie die SQL-Konsole): sie wird festgeschrieben, die Zeilen kommen zurück."""
    with closing(sqlite3.connect(db.db_name)) as con:
        rows = con.execute(query, params).fetchall()
        con.commit()
        return rows


@pytest.fixture
def stock(tmp_path):
    """Ein Bestand im Stand von 2.10.x: Rechnungen in mehreren Status, eine bezahlte mit Bankbewegung samt Zusatzfeldern, ein Satz mit Quellklammer und Export-Marke – so, wie 2.10.x sie
    schrieb (ohne die Tabelle ``Settings``)."""
    path = str(tmp_path / 'buch.db')
    db = Database(db_name=path)
    own, customer = add_contacts(db)
    add_document(db, '26R001', 'invoice', own, customer, status='sent')
    add_document(db, '26R002', 'invoice', own, customer, status='draft')
    paid = add_document(db, '26R003', 'invoice', own, customer, status='paid')
    add_document(db, '26R004', 'invoice', own, customer, status='cancelled')
    bank = db.insert_booking('2026-07-01', 119.0, booking_type='bank', bank_details=DETAILS)
    link_payment(db, paid, bank, 119.0)
    entry = db.insert_booking('2026-07-02', -20.0, booking_type='entry', document_number='ER-1', text='Porto')
    with closing(sqlite3.connect(path)) as con:
        con.execute("UPDATE Bookings SET SourceGroup = 'sg-1' WHERE ID IN (?, ?)", (bank, entry))
        con.execute("INSERT INTO BookingExports (Booking_ID, ExportedAt) VALUES (?, '2026-08-01 10:00:00')", (entry,))
        con.commit()
    to_state_2010(path)
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return path


@pytest.fixture
def logged(monkeypatch):
    """Die Einträge, die ins Replay-Log gehen (``Database._log_sql``): ``(SQL, Parameter, Beschreibung, festgeschriebener Stand der Tabelle im Augenblick des Eintrags)``. Der Stand kommt
    über eine eigene Verbindung – sie sieht nur, was schon festgeschrieben ist."""
    entries = []

    def record(self, sql, params, description):
        entries.append((sql, params, description, _stored(self.db_name)))

    monkeypatch.setattr(Database, '_log_sql', record)
    return entries


def _assert_not_locked(db):
    """Nach einer Ablehnung oder einem Fehler hält keine Verbindung mehr die Schreibsperre: Ein anderer Schreiber kommt sofort durch."""
    con = sqlite3.connect(db.db_name, timeout=0.5)
    try:
        con.execute('BEGIN IMMEDIATE')
        con.rollback()
    finally:
        con.close()


# ── Der Ausgangspunkt ────────────────────────────────────────────────────────

def test_the_stock_is_a_2_10_x_database_before_the_migration(stock):
    assert installation.user_version(stock) == 2010
    assert NEW_TABLE not in _tables(stock)
    assert {'BankTransactionDetails', 'BookingExports'} <= _tables(stock)                  # die Stufe davor ist da, mit Zeilen
    contents = _contents(stock)
    assert len(contents['BankTransactionDetails']) == 1 and len(contents['BookingExports']) == 1 and len(contents['Invoices']) == 4


def test_the_step_back_to_2010_can_be_repeated(stock):
    to_state_2010(stock)
    to_state_2010(stock)
    assert installation.user_version(stock) == 2010 and NEW_TABLE not in _tables(stock)


def test_this_program_is_a_2_11_x_program():
    assert SETTINGS_SCHEMA == 2011
    assert version.SCHEMA_VERSION >= 2011 and version.SCHEMA_STEP >= 11
    assert version.APP_VERSION.startswith('2.') and int(version.APP_VERSION.split('.')[1]) >= 11


# ── Frisch = migriert ────────────────────────────────────────────────────────

def test_a_fresh_database_has_the_empty_settings_table(tmp_db):
    assert _info(tmp_db.db_name) == COLUMNS                                                  # Wert NOT NULL, keine Vorgabe
    assert _stored(tmp_db.db_name) == []
    assert installation.user_version(tmp_db.db_name) == version.SCHEMA_VERSION


def test_the_name_is_the_primary_key_and_the_value_is_never_null(tmp_db):
    with closing(sqlite3.connect(tmp_db.db_name)) as con:
        con.execute("INSERT INTO Settings (Name, Value) VALUES ('a', 'x')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO Settings (Name, Value) VALUES ('a', 'y')")           # je Name eine Zeile
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO Settings (Name, Value) VALUES ('b', NULL)")


def test_a_fresh_and_a_migrated_database_have_the_same_columns_tables_and_indexes(stock, tmp_path):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    _reopen(stock)

    assert _info(stock) == _info(fresh) == COLUMNS
    assert _tables(stock) == _tables(fresh) and NEW_TABLE in _tables(stock)
    assert _indexes(stock) == _indexes(fresh)
    with closing(sqlite3.connect(stock)) as a, closing(sqlite3.connect(fresh)) as b:
        for query in ("SELECT name FROM sqlite_master WHERE type = 'index' ORDER BY name",
                      "SELECT sql FROM sqlite_master WHERE name LIKE 'ux_%' OR name LIKE 'idx_%' ORDER BY name",
                      "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'Settings'"):
            assert [r[0] for r in a.execute(query)] == [r[0] for r in b.execute(query)]
    assert installation.user_version(stock) == installation.user_version(fresh) == version.SCHEMA_VERSION


@pytest.mark.parametrize('older', [to_state_2010, to_state_2009, to_state_2008, to_state_2007, to_state_2006, to_state_2005, to_state_2004, to_state_2003, to_state_2002,
                                   to_state_2001, to_state_2000, None],
                         ids=['aus-2.10.x', 'aus-2.9.x', 'aus-2.8.x', 'aus-2.7.x', 'aus-2.6.x', 'aus-2.5.x', 'aus-2.4.x', 'aus-2.3.x', 'aus-2.2.x', 'aus-2.1.x', 'aus-2.0.x',
                              'aus-1.x'])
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
                  NEW_TABLE):
        assert _info(stock, table) == _info(fresh, table), table
    assert _tables(stock) == _tables(fresh) and _indexes(stock) == _indexes(fresh)
    assert _stored(stock) == []
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_the_older_steps_also_take_the_table_away(stock):
    """Jeder ältere Stand beginnt mit ``to_state_2010``: Er trägt die Tabelle nie – sonst wäre er kein Stand von damals."""
    _reopen(stock)
    assert NEW_TABLE in _tables(stock)

    to_state_2009(stock)

    assert NEW_TABLE not in _tables(stock) and installation.user_version(stock) == 2009


def test_no_existing_table_and_no_existing_index_changes(stock):
    """Es kommt nur die Tabelle dazu (und der Index ihres Primärschlüssels): Jede Spalte jeder vorhandenen Tabelle steht, wo sie stand – die Leser lesen ``Invoices``, ``Bookings`` und
    ``Accounts`` positionsbasiert."""
    tables, indexes = _tables(stock), _indexes(stock)
    columns = {table: _info(stock, table) for table in tables}

    _reopen(stock)

    assert _tables(stock) == tables | {NEW_TABLE, 'BookingSources', 'BookingTaxDates', 'YearEndBookings'}        # die Tabellen von 2.12.0, 2.13.0 und 2.14.0 entstehen beim selben Start: test_booking_sources_schema_2012.py, test_input_tax_dates_schema_2013.py, test_year_end_schema_2014.py
    after = {table: _info(stock, table) for table in tables}
    for table, *added in (('Contacts', 'Website'), ('Invoices', 'SellerWebsite', 'SellerAddressLine', 'BuyerAddressLine'), ('Assets', 'DegressiveRateBp')):      # 2.15.0, 2.16.0 und 2.18.0 hängen beim selben Start Spalten an: test_website_schema_2015.py, test_degressive_rate_schema_2016.py, test_address_line_schema_2018.py
        assert [name for name, *_ in after[table][-len(added):]] == added and after.pop(table)[:-len(added)] == columns.pop(table), table
    assert after == columns
    assert indexes <= _indexes(stock) and {table for _, table in _indexes(stock) - indexes - INDEXES_2017} == {NEW_TABLE, 'YearEndBookings'}      # YearEndBookings bringt den Index auf Art und Jahr mit


# ── Der Bestand bleibt ───────────────────────────────────────────────────────

def test_existing_rows_stay_untouched_and_the_new_table_is_empty(stock):
    before = _contents(stock)
    assert len(before['Invoices']) == 4 and len(before['Bookings']) >= 2 and len(before['BankTransactionDetails']) == 1

    _reopen(stock)

    after = _contents(stock)
    assert after.pop(NEW_TABLE) == [] and after.pop('BookingSources') == [] and after.pop('BookingTaxDates') == [] and after.pop('YearEndBookings') == []      # die neuen Tabellen sind leer (BookingSources seit 2.12.0, BookingTaxDates seit 2.13.0, YearEndBookings seit 2.14.0)
    assert all(row[-1] is None for row in after['Contacts'])                       # seit 2.15.0 eine Spalte am Ende, leer (test_website_schema_2015.py)
    after['Contacts'] = [row[:-1] for row in after['Contacts']]
    assert all(row[-3:] == (None,) * 3 for row in after['Invoices'])               # ebenso ``Invoices.SellerWebsite`` und seit 2.18.0 die zwei Zusatzzeilen
    after['Invoices'] = [row[:-3] for row in after['Invoices']]
    assert after == before                                                                    # jede Zeile jeder Tabelle, auch die Zusatzfelder und die Export-Marke von 2.10.x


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
    assert installation.user_version(str(backup)) == 2010
    assert NEW_TABLE not in _tables(str(backup))
    assert installation.dump(str(backup)) == before                                          # Zeile für Zeile der alte Stand
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_a_failing_backup_stops_the_opening_and_leaves_the_stock_at_2010(stock):
    before = installation.dump(stock)
    (Path(stock).parent / 'backup').write_text('ist eine Datei, kein Ordner')

    with pytest.raises(MigrationBackupError):
        _reopen(stock)

    assert installation.user_version(stock) == 2010 and installation.dump(stock) == before
    assert NEW_TABLE not in _tables(stock)
    (Path(stock).parent / 'backup').unlink()                                                 # Ursache behoben: jetzt klappt es
    _reopen(stock)
    assert installation.user_version(stock) == version.SCHEMA_VERSION and NEW_TABLE in _tables(stock)


def test_an_aborted_migration_rolls_the_table_back(stock, monkeypatch):
    before = installation.dump(stock)
    original = Database._ensure_settings_schema

    def boom(self, cursor):
        original(self, cursor)
        assert cursor.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'Settings'").fetchone()      # die Tabelle ist schon angelegt …
        raise RuntimeError('Abbruch mitten in der Umstellung')                               # … und dann scheitert die Umstellung

    monkeypatch.setattr(Database, '_ensure_settings_schema', boom)
    try:
        with pytest.raises(RuntimeError, match='Abbruch'):
            _reopen(stock)
    finally:
        monkeypatch.undo()

    assert installation.user_version(stock) == 2010
    assert NEW_TABLE not in _tables(stock)
    assert installation.dump(stock) == before                                                # Tabellen, Index, Zeilen wie vorher

    _reopen(stock)                                                                           # und beim nächsten Start klappt es
    assert installation.user_version(stock) == version.SCHEMA_VERSION and NEW_TABLE in _tables(stock)
    assert _stored(stock) == []


def test_a_table_that_is_already_there_does_not_stop_the_migration_and_keeps_its_row(stock):
    with closing(sqlite3.connect(stock)) as con:
        con.execute('CREATE TABLE Settings (Name  TEXT PRIMARY KEY, Value TEXT NOT NULL)')    # halb durchgeführt
        con.execute("INSERT INTO Settings (Name, Value) VALUES ('dashboard_view', '2')")
        con.commit()

    db = _reopen(stock)

    assert installation.user_version(stock) == version.SCHEMA_VERSION
    assert _stored(stock) == [('dashboard_view', '2')]                                       # nicht neu angelegt, nicht geleert
    assert db.get_setting(NAME) == '2'


def test_a_database_of_a_newer_version_is_not_opened(stock):
    installation.stamp_user_version(stock, max(2012, version.SCHEMA_VERSION + 1))
    before = installation.dump(stock)

    with pytest.raises(SchemaTooNewError):
        Database(db_name=stock)

    assert installation.dump(stock) == before and NEW_TABLE not in _tables(stock)            # nichts angefasst, nichts zurückgestempelt


# ── Die Namen ────────────────────────────────────────────────────────────────

def test_there_are_four_settings_and_the_database_class_carries_the_mixin():
    assert SETTING_NAMES == frozenset({'dashboard_view', 'dashboard_basis', 'datev_exported_by', 'gwg_year_end'}) and SETTING_DASHBOARD_VIEW == 'dashboard_view' and SETTING_VALUE_MAX == 200
    assert issubclass(Database, SettingsMixin)
    assert SETTING_NAME_UNKNOWN == 'Unbekannte Einstellung.' and SETTING_VALUE_INVALID == 'Ungültiger Wert für die Einstellung.'


UNKNOWN_NAMES = [pytest.param('', id='leer'), pytest.param('unbekannt', id='unbekannt'), pytest.param('Dashboard_View', id='Schreibweise'),
                 pytest.param(' dashboard_view', id='Leerraum-davor'), pytest.param('dashboard_view ', id='Leerraum-dahinter'),
                 pytest.param('dashboard_view\n', id='Zeilenumbruch'), pytest.param("dashboard_view' OR '1'='1", id='SQL-Text'),
                 pytest.param(None, id='None'), pytest.param(1, id='Zahl'), pytest.param(b'dashboard_view', id='Bytes'),
                 pytest.param(['dashboard_view'], id='Liste'), pytest.param(('dashboard_view',), id='Tupel'), pytest.param('x' * 1000, id='sehr-lang')]


@pytest.mark.parametrize('name', UNKNOWN_NAMES)
def test_an_unknown_name_is_refused_when_reading_and_when_writing(tmp_db, logged, name):
    tmp_db.set_setting(NAME, '3')
    logged.clear()
    before = installation.dump(tmp_db.db_name)

    with pytest.raises(ValueError) as read:
        tmp_db.get_setting(name)
    with pytest.raises(ValueError) as written:
        tmp_db.set_setting(name, '1')
    with pytest.raises(ValueError) as deleted:
        tmp_db.set_setting(name, None)

    assert {str(read.value), str(written.value), str(deleted.value)} == {SETTING_NAME_UNKNOWN}      # ein fester Satz, nie der Name darin
    assert installation.dump(tmp_db.db_name) == before and logged == []


# ── Lesen ────────────────────────────────────────────────────────────────────

def test_without_an_entry_the_setting_is_not_set(tmp_db, logged):
    before = installation.dump(tmp_db.db_name)

    assert tmp_db.get_setting(NAME) is None

    assert installation.dump(tmp_db.db_name) == before and logged == []                      # Lesen schreibt nichts


@pytest.mark.parametrize('stored, read', [
    pytest.param('2', '2', id='Text'),
    pytest.param('x', 'x', id='ein-Zeichen'),
    pytest.param('x' * SETTING_VALUE_MAX, 'x' * SETTING_VALUE_MAX, id='genau-die-Grenze'),
    pytest.param('ä' * SETTING_VALUE_MAX, 'ä' * SETTING_VALUE_MAX, id='die-Grenze-zählt-Zeichen-nicht-Bytes'),
    pytest.param('', None, id='leer'),
    pytest.param('x' * (SETTING_VALUE_MAX + 1), None, id='ein-Zeichen-zu-lang'),
    pytest.param('ä' * (SETTING_VALUE_MAX + 1), None, id='zu-lang-in-Zeichen'),
    pytest.param(b'2', None, id='BLOB'),
    pytest.param(b'', None, id='leerer-BLOB'),
    pytest.param(3, '3', id='eine-Zahl-steht-als-Text-da'),                                  # Textspalte: SQLite wandelt die Zahl beim Speichern in Text
    pytest.param(2.5, '2.5', id='eine-Kommazahl-steht-als-Text-da')])
def test_the_value_is_read_strictly(tmp_db, stored, read):
    _raw(tmp_db, 'INSERT INTO Settings (Name, Value) VALUES (?, ?)', (NAME, stored))

    assert tmp_db.get_setting(NAME) == read


def test_a_text_that_is_not_utf8_reads_as_not_set_and_never_raises(tmp_db):
    _raw(tmp_db, 'INSERT INTO Settings (Name, Value) VALUES (?, CAST(? AS TEXT))', (NAME, b'\xff\xfe2'))
    assert _raw(tmp_db, 'SELECT typeof(Value) FROM Settings') == [('text',)]                # für SQLite ein Text …
    with pytest.raises(sqlite3.OperationalError):
        _raw(tmp_db, 'SELECT Value FROM Settings')                                           # … den ein einfaches Lesen nicht decodieren kann

    assert tmp_db.get_setting(NAME) is None


def test_only_the_entry_of_the_asked_name_is_read(tmp_db):
    _raw(tmp_db, "INSERT INTO Settings (Name, Value) VALUES ('andere', '9')")                # ein Name, den es nicht gibt, steht von Hand in der Tabelle

    assert tmp_db.get_setting(NAME) is None

    tmp_db.set_setting(NAME, '2')
    assert tmp_db.get_setting(NAME) == '2'


# ── Schreiben ────────────────────────────────────────────────────────────────

VALID_VALUES = ['1', '4', 'a', 'a b', 'ä', 'Ünïcödé-Wert', '𝔘', "it's? ok", 'x' * SETTING_VALUE_MAX, 'ä' * SETTING_VALUE_MAX]


@pytest.mark.parametrize('value', VALID_VALUES)
def test_a_value_is_stored_and_read_back_as_it_is(tmp_db, value):
    assert tmp_db.set_setting(NAME, value) is None

    assert tmp_db.get_setting(NAME) == value
    assert _stored(tmp_db.db_name) == [(NAME, value)]


def test_a_new_value_replaces_the_old_one_there_is_one_row_per_name(tmp_db):
    for value in ('1', '2', '2', '3'):
        tmp_db.set_setting(NAME, value)
        assert _stored(tmp_db.db_name) == [(NAME, value)]
    assert tmp_db.get_setting(NAME) == '3'


def test_none_deletes_the_entry_and_only_that_one(tmp_db):
    _raw(tmp_db, "INSERT INTO Settings (Name, Value) VALUES ('andere', '9')")
    tmp_db.set_setting(NAME, '2')
    assert _stored(tmp_db.db_name) == [('andere', '9'), (NAME, '2')]

    tmp_db.set_setting(NAME, None)

    assert tmp_db.get_setting(NAME) is None and _stored(tmp_db.db_name) == [('andere', '9')]


REFUSED_VALUES = [
    pytest.param('', id='leer'),
    pytest.param('x' * (SETTING_VALUE_MAX + 1), id='ein-Zeichen-zu-lang'),
    pytest.param('ä' * (SETTING_VALUE_MAX + 1), id='zu-lang-in-Zeichen'),
    pytest.param('a\nb', id='Zeilenumbruch'), pytest.param('\n', id='nur-ein-Zeilenumbruch'), pytest.param('a\rb', id='Wagenrücklauf'), pytest.param('a\tb', id='Tabulator'),
    pytest.param('a\x00b', id='NUL'), pytest.param('a\x7fb', id='DEL'), pytest.param('a\x85b', id='C1-Steuerzeichen'),
    pytest.param('a‮b', id='Schreibrichtung-umkehren'), pytest.param('a​b', id='Zeichen-ohne-Breite'), pytest.param('a b', id='Zeilentrenner'),
    pytest.param('a\ud800b', id='Ersatzzeichen'),
    pytest.param(2, id='int'), pytest.param(2.0, id='float'), pytest.param(True, id='bool'), pytest.param(False, id='bool-falsch'), pytest.param(b'2', id='bytes'),
    pytest.param(['2'], id='Liste'), pytest.param(('2',), id='Tupel'), pytest.param({'2': 2}, id='dict')]


@pytest.mark.parametrize('value', REFUSED_VALUES)
def test_a_refused_value_writes_nothing_and_keeps_the_old_one(tmp_db, logged, value):
    tmp_db.set_setting(NAME, '3')
    logged.clear()
    before = installation.dump(tmp_db.db_name)

    with pytest.raises(ValueError) as refused:
        tmp_db.set_setting(NAME, value)

    assert str(refused.value) == SETTING_VALUE_INVALID                                       # ein fester Satz, nie der Wert darin
    assert installation.dump(tmp_db.db_name) == before and tmp_db.get_setting(NAME) == '3' and logged == []
    _assert_not_locked(tmp_db)


@pytest.mark.parametrize('value', REFUSED_VALUES)
def test_a_refused_value_does_not_create_an_entry_either(tmp_db, value):
    with pytest.raises(ValueError):
        tmp_db.set_setting(NAME, value)

    assert _stored(tmp_db.db_name) == [] and tmp_db.get_setting(NAME) is None


# ── Transaktion und Replay-Log ───────────────────────────────────────────────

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


def test_a_write_is_one_immediate_transaction(tmp_db, statements):
    tmp_db.set_setting(NAME, '3')

    assert len(statements) == 3 and statements[0] == 'BEGIN IMMEDIATE' and statements[2] == 'COMMIT'
    assert statements[1].startswith('INSERT INTO Settings')


def test_a_delete_is_one_immediate_transaction(tmp_db, statements):
    tmp_db.set_setting(NAME, '3')
    statements.clear()

    tmp_db.set_setting(NAME, None)

    assert len(statements) == 3 and statements[0] == 'BEGIN IMMEDIATE' and statements[2] == 'COMMIT'
    assert statements[1].startswith('DELETE FROM Settings')


def test_reading_is_one_select_and_opens_no_transaction(tmp_db, statements):
    tmp_db.get_setting(NAME)

    assert len(statements) == 1 and statements[0].startswith('SELECT')


def test_the_replay_log_gets_the_entry_after_the_commit(tmp_db, logged):
    tmp_db.set_setting(NAME, '3')

    ((sql, params, description, committed),) = logged
    assert sql.startswith('INSERT INTO Settings') and params == (NAME, '3') and description == 'Set setting'
    assert committed == [(NAME, '3')]                                                        # beim Eintrag war die Zeile schon festgeschrieben


def test_a_replacement_and_a_delete_are_logged_too_in_their_order(tmp_db, logged):
    tmp_db.set_setting(NAME, '3')
    tmp_db.set_setting(NAME, '2')
    tmp_db.set_setting(NAME, None)

    assert [(entry[1], entry[2]) for entry in logged] == [((NAME, '3'), 'Set setting'), ((NAME, '2'), 'Set setting'), ((NAME,), 'Delete setting')]
    assert [entry[3] for entry in logged] == [[(NAME, '3')], [(NAME, '2')], []]               # jedes Mal nach dem Commit
    assert logged[2][0].startswith('DELETE FROM Settings')


def test_deleting_what_is_not_there_changes_nothing_and_logs_nothing(tmp_db, logged):
    before = installation.dump(tmp_db.db_name)

    tmp_db.set_setting(NAME, None)

    assert installation.dump(tmp_db.db_name) == before and logged == []


def test_a_failing_write_logs_nothing_and_holds_no_lock(tmp_db, logged):
    _raw(tmp_db, 'DROP TABLE Settings')                                                      # das Schreiben scheitert in der Transaktion

    with pytest.raises(sqlite3.OperationalError):
        tmp_db.set_setting(NAME, '2')

    assert logged == []
    _assert_not_locked(tmp_db)


def _log_lines():
    path = os.path.join(userctx.user_data_dir(), 'sql_operations.sql')
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8') as handle:
        return [line for line in handle.read().splitlines() if 'Settings' in line]


def test_the_logged_lines_replay_to_the_same_table(tmp_db, tmp_path):
    """Das Replay-Log (``sql_operations.sql``) ist einzeilig und gültiges SQL: Spielt man es in eine frische Datenbank ein, steht dort dasselbe wie in der Quelle – auch bei einem Text mit
    Anführungszeichen und Fragezeichen."""
    for value in ('3', "it's? ok", '2', None, '4'):
        tmp_db.set_setting(NAME, value)
    lines = _log_lines()
    assert len(lines) == 5 and all(line.endswith(';') for line in lines)
    assert "'it''s? ok'" in lines[1] and lines[3] == "DELETE FROM Settings WHERE Name = 'dashboard_view';"

    other = Database(db_name=str(tmp_path / 'replay.db'))
    with closing(sqlite3.connect(other.db_name)) as con:
        for line in lines:
            con.execute(line)
        con.commit()

    assert _stored(other.db_name) == _stored(tmp_db.db_name) == [(NAME, '4')]


# ── Übersicht und Export ─────────────────────────────────────────────────────

def test_the_table_is_listed_in_the_overview_of_the_about_page_and_in_the_export(tmp_db, tmp_path):
    assert dict(tmp_db.get_table_statistics())[NEW_TABLE] == 0
    tmp_db.set_setting(NAME, '3')
    assert dict(tmp_db.get_table_statistics())[NEW_TABLE] == 1

    target = tmp_path / 'export' / 'db.sql'
    tmp_db.export_to_sql(str(target))

    assert 'INSERT INTO "Settings" ("Name", "Value") VALUES\n(\'dashboard_view\', \'3\');' in target.read_text(encoding='utf-8')
