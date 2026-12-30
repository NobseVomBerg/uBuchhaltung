# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Migration auf 2.15.0 (Schema 2015): die Webseite eines Kontakts.

``Contacts`` bekommt am Ende die Spalte ``Website`` (Text, NULL = keine), ``Invoices`` am Ende ``SellerWebsite`` – die Webseite der eigenen Firma als
Momentaufnahme eines Belegs wie E-Mail und Telefon (``InvoiceCol.SELLER_WEBSITE`` = 59). Geprüft wird:

* Eine frische und eine migrierte Datenbank haben dieselbe Spaltenreihenfolge (die Kontakt-Abfrage liest die Zeilen
  positionsbasiert, ``Website`` ist dort Index 35), dieselben Tabellen und Indizes – auch aus jedem älteren Stand bis 1.x.
* Der Bestand bleibt, wie er war: jede Spalte jeder Zeile, alle anderen Tabellen; der neue Wert ist NULL – nichts wird
  umgedeutet, kein Dokument bekommt nachträglich eine Webseite.
* Vor der Umstellung entsteht eine Sicherung (Stand 2014), scheitert sie, bleibt die Datenbank unberührt; bricht die
  Umstellung ab, rollt sie ganz zurück, und ein zweiter Start klappt.

Namen und Nummern sind erfundene Testwerte.
"""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import version
from db import Database, MigrationBackupError, _CoreMixin
from db.invoices import InvoiceCol
from db.schema import WEBSITE_SCHEMA
from tests import installation
from tests.document_helpers import add_contacts, add_document
from tests.entry_form_world import (to_state_2000, to_state_2001, to_state_2002, to_state_2003, to_state_2004, to_state_2005,
                                    to_state_2006, to_state_2007, to_state_2008, to_state_2009, to_state_2010, to_state_2011,
                                    to_state_2012, to_state_2013, to_state_2014)

NEW_COLUMN = 'Website'
LATER_COLUMNS = ['SellerAddressLine', 'BuyerAddressLine']      # an ``Invoices`` seit 2.18.0 (test_address_line_schema_2018.py)
OLD_CONTACT_COLUMNS = ['ID', 'ContactType', 'EntityType', 'DisplayName', 'CustomerNumber', 'Abbreviation', 'Email', 'Phone',
                       'Notes', 'Logo', 'VatMethod']                                # bis 2.14.x
OLDER = [to_state_2013, to_state_2012, to_state_2011, to_state_2010, to_state_2009, to_state_2008, to_state_2007, to_state_2006,
         to_state_2005, to_state_2004, to_state_2003, to_state_2002, to_state_2001, to_state_2000, None]
OLDER_IDS = [f'aus-2.{n}.x' for n in range(13, -1, -1)] + ['aus-1.x']


def _reopen(path):
    """Die Datei so öffnen, als wäre das Programm neu gestartet worden."""
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return Database(db_name=path)


def _info(path, table):
    with closing(sqlite3.connect(path)) as con:
        return [row[1:] for row in con.execute(f'PRAGMA table_info({table})')]     # ohne die laufende Nummer


def _names(path, table='Contacts'):
    return [row[0] for row in _info(path, table)]


def _backups(path):
    directory = Path(path).parent / 'backup'
    return sorted(directory.iterdir()) if directory.is_dir() else []


def _contents(path):
    with closing(sqlite3.connect(path)) as con:
        tables = sorted(r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))
        return {t: con.execute(f'SELECT * FROM "{t}" ORDER BY 1').fetchall() for t in tables}


def _schema_objects(path):
    with closing(sqlite3.connect(path)) as con:
        return [tuple(r) for r in con.execute(
            "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name")]


@pytest.fixture
def stock(tmp_path):
    """Ein Bestand im Stand von 2.14.x: eigene Firma, Kunde, eine eigene Person, eine Rechnung und ein Angebot."""
    path = str(tmp_path / 'buch.db')
    db = Database(db_name=path)
    own, customer = add_contacts(db)
    db.insert_contact(contact_type='own', entity_type='person', display_name='Erika Probe',
                      first_name='Erika', last_name='Probe')
    add_document(db, '26R001', 'invoice', own, customer, status='sent')
    add_document(db, '26A001', 'quote', own, customer)
    to_state_2014(path)
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return path


# ── Der Ausgangspunkt ────────────────────────────────────────────────────────

def test_the_stock_is_a_2_14_x_database_before_the_migration(stock):
    assert installation.user_version(stock) == 2014
    assert _names(stock) == OLD_CONTACT_COLUMNS


def test_the_step_back_to_2014_can_be_repeated(stock):
    to_state_2014(stock)
    to_state_2014(stock)
    assert installation.user_version(stock) == 2014 and _names(stock) == OLD_CONTACT_COLUMNS


def test_this_program_is_a_2_15_x_program():
    assert WEBSITE_SCHEMA == 2015
    assert version.SCHEMA_VERSION >= 2015 and version.SCHEMA_STEP >= 15
    assert version.APP_VERSION.startswith('2.') and int(version.APP_VERSION.split('.')[1]) >= 15


# ── Frisch = migriert ────────────────────────────────────────────────────────

def test_a_fresh_database_has_the_seller_website_behind_the_older_columns_of_invoices(tmp_db):
    names = _names(tmp_db.db_name, 'Invoices')
    assert names.index('SellerWebsite') == InvoiceCol.SELLER_WEBSITE == 59 and names[58:] == ['QuoteStatusBefore', 'SellerWebsite', *LATER_COLUMNS]
    assert _info(tmp_db.db_name, 'Invoices')[59] == ('SellerWebsite', 'TEXT', 0, None, 0)


def test_a_fresh_database_has_the_website_column_last(tmp_db):
    assert _names(tmp_db.db_name) == [*OLD_CONTACT_COLUMNS, NEW_COLUMN]
    assert _info(tmp_db.db_name, 'Contacts')[-1] == (NEW_COLUMN, 'TEXT', 0, None, 0)    # NULL erlaubt, keine Vorgabe: NULL heißt „keine“


def test_a_fresh_and_a_migrated_database_have_the_same_columns_tables_and_indexes(stock, tmp_path):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    _reopen(stock)

    assert _names(stock) == [*OLD_CONTACT_COLUMNS, NEW_COLUMN] == _names(fresh)
    assert _info(stock, 'Contacts') == _info(fresh, 'Contacts')                  # Name, Typ, NOT NULL, Vorgabe, PK
    assert _info(stock, 'Invoices') == _info(fresh, 'Invoices') and _names(stock, 'Invoices')[59:] == ['SellerWebsite', *LATER_COLUMNS]
    assert _schema_objects(stock) == _schema_objects(fresh)                      # Tabellen, Indizes, Trigger, Sichten
    assert installation.user_version(stock) == installation.user_version(fresh) == version.SCHEMA_VERSION


@pytest.mark.parametrize('older', OLDER, ids=OLDER_IDS)
def test_older_stocks_end_with_the_same_column_order_as_a_fresh_database(stock, tmp_path, older):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    if older is not None:
        older(stock)
    else:
        installation.stamp_user_version(stock, 4)
    _reopen(stock)

    for table in ('Accounts', 'Contacts', 'Bookings', 'CompanyDetails', 'Invoices', 'InvoiceItems', 'InvoicePayments'):
        assert _info(stock, table) == _info(fresh, table), table
    assert _names(stock)[-2:] == ['VatMethod', NEW_COLUMN]
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_the_older_steps_also_take_the_column_away(stock):
    """Jeder ältere Stand beginnt mit ``to_state_2014``: Er trägt die Spalte nie – sonst wäre er kein Stand von damals."""
    _reopen(stock)
    assert NEW_COLUMN in _names(stock)

    to_state_2013(stock)

    assert NEW_COLUMN not in _names(stock) and 'SellerWebsite' not in _names(stock, 'Invoices') and installation.user_version(stock) == 2013


def test_the_column_position_of_the_contact_query_matches_the_schema(stock):
    db = _reopen(stock)
    assert _names(stock).index(NEW_COLUMN) == len(OLD_CONTACT_COLUMNS)           # die neue Spalte steht ganz am Ende
    own = next(row for row in db.fetch_contacts(contact_type='own') if row[3] == 'Eigene Firma')
    row = db.get_contact_by_id(own[0])
    assert len(row) == 43 and row[35] is None and row['website'] is None
    assert row[3] == 'Eigene Firma' and row[9] == 'info@example.com' and row[34] is None


# ── Der Bestand bleibt ───────────────────────────────────────────────────────

def test_existing_rows_stay_untouched_and_the_new_value_is_empty(stock):
    before = _contents(stock)
    assert len(before['Contacts']) == 3 and len(before['Invoices']) == 2

    _reopen(stock)

    after = _contents(stock)
    assert all(row[-1] is None for row in after['Contacts'])                      # überall NULL – nichts wird umgedeutet
    assert [row[:-1] for row in after['Contacts']] == before['Contacts']          # jede Spalte jeder Zeile
    assert all(row[59:] == (None,) * 3 for row in after['Invoices'])              # kein Beleg bekommt nachträglich eine Webseite
    assert [row[:59] for row in after['Invoices']] == before['Invoices']
    for table, rows in before.items():
        if table not in ('Contacts', 'Invoices'):
            assert after[table] == rows, table                                    # alle anderen Tabellen, Zeile für Zeile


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
    assert installation.user_version(str(backup)) == 2014
    assert NEW_COLUMN not in _names(str(backup))
    assert installation.dump(str(backup)) == before                             # Zeile für Zeile der alte Stand
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_a_failing_backup_stops_the_opening_and_leaves_the_stock_at_2014(stock):
    before = installation.dump(stock)
    (Path(stock).parent / 'backup').write_text('ist eine Datei, kein Ordner')

    with pytest.raises(MigrationBackupError):
        _reopen(stock)

    assert installation.user_version(stock) == 2014 and installation.dump(stock) == before
    assert NEW_COLUMN not in _names(stock)
    (Path(stock).parent / 'backup').unlink()                                    # Ursache behoben: jetzt klappt es
    _reopen(stock)
    assert installation.user_version(stock) == version.SCHEMA_VERSION and _names(stock)[-1] == NEW_COLUMN


def test_an_aborted_migration_rolls_the_new_column_back(stock, monkeypatch):
    before = installation.dump(stock)

    def boom(self, cursor):
        columns = [row[1] for row in cursor.execute('PRAGMA table_info(Contacts)')]
        assert NEW_COLUMN in columns                                            # die Spalte ist schon angelegt …
        raise RuntimeError('Abbruch mitten in der Umstellung')                  # … und der Schritt danach scheitert

    monkeypatch.setattr(Database, '_ensure_invoice_version_schema', boom)
    try:
        with pytest.raises(RuntimeError, match='Abbruch'):
            _reopen(stock)
    finally:
        monkeypatch.undo()

    assert installation.user_version(stock) == 2014
    assert NEW_COLUMN not in _names(stock)
    assert installation.dump(stock) == before                                   # Spalten, Tabellen, Zeilen wie vorher

    _reopen(stock)                                                              # und beim nächsten Start klappt es
    assert installation.user_version(stock) == version.SCHEMA_VERSION and _names(stock)[-1] == NEW_COLUMN


def test_a_column_that_is_already_there_does_not_stop_the_migration(stock):
    with closing(sqlite3.connect(stock)) as con:
        con.execute('ALTER TABLE Contacts ADD COLUMN Website TEXT')              # halb durchgeführt, Zahl noch 2014
        con.commit()

    _reopen(stock)

    assert installation.user_version(stock) == version.SCHEMA_VERSION
    assert _names(stock) == [*OLD_CONTACT_COLUMNS, NEW_COLUMN]                  # nicht doppelt


def test_the_new_column_takes_no_default_and_no_constraint(stock):
    _reopen(stock)
    (info,) = [row for row in _info(stock, 'Contacts') if row[0] == NEW_COLUMN]
    assert info == (NEW_COLUMN, 'TEXT', 0, None, 0)                            # nicht NOT NULL, ohne Vorgabe, kein PK
