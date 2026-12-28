# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Migration auf 2.16.0 (Schema 2016): der Satz der degressiven AfA an der Anlage.

``Assets`` bekommt am Ende die Spalte ``DegressiveRateBp`` (Basispunkte, NULL = 25 %). Geprüft wird:

* Eine frische und eine migrierte Datenbank haben dieselbe Spaltenreihenfolge (die Anlagen werden positionsbasiert gelesen, der Satz ist dort Index 21),
  dieselben Tabellen und Indizes – auch aus jedem älteren Stand bis 1.x.
* Der Bestand bleibt, wie er war: jede Spalte jeder Zeile, alle anderen Tabellen; der neue Wert ist NULL, und der AfA-Plan jeder Anlage rechnet weiter mit 25 %.
* Vor der Umstellung entsteht eine Sicherung (Stand 2015), scheitert sie, bleibt die Datenbank unberührt; bricht die Umstellung ab, rollt sie ganz zurück,
  und ein zweiter Start klappt.

Namen und Beträge sind erfundene Testwerte.
"""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import version
from db import Database, MigrationBackupError, _CoreMixin
from db.schema import DEGRESSIVE_RATE_SCHEMA
from tests import installation
from tests.entry_form_world import (to_state_2000, to_state_2001, to_state_2002, to_state_2003, to_state_2004, to_state_2005, to_state_2006, to_state_2007, to_state_2008,
                                    to_state_2009, to_state_2010, to_state_2011, to_state_2012, to_state_2013, to_state_2014, to_state_2015)

NEW_COLUMN = 'DegressiveRateBp'
OLD_COLUMNS = ['ID', 'InventoryNumber', 'Name', 'Description', 'AssetCategory_ID', 'COA_ID', 'PurchaseDate', 'PurchasePrice', 'UsefulLifeYears', 'DepreciationMethod',
               'SerialNumber', 'Location', 'Supplier_ID', 'Document_ID', 'Booking_ID', 'SaleDate', 'SalePrice', 'Status', 'Notes', 'Parent_ID', 'CreatedAt']     # bis 2.15.x
OLDER = [to_state_2014, to_state_2013, to_state_2012, to_state_2011, to_state_2010, to_state_2009, to_state_2008, to_state_2007, to_state_2006, to_state_2005, to_state_2004,
         to_state_2003, to_state_2002, to_state_2001, to_state_2000, None]
OLDER_IDS = [f'aus-2.{n}.x' for n in range(14, -1, -1)] + ['aus-1.x']


def _reopen(path):
    """Die Datei so öffnen, als wäre das Programm neu gestartet worden."""
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return Database(db_name=path)


def _info(path, table='Assets'):
    with closing(sqlite3.connect(path)) as con:
        return [row[1:] for row in con.execute(f'PRAGMA table_info({table})')]     # ohne die laufende Nummer


def _names(path):
    return [row[0] for row in _info(path)]


def _backups(path):
    directory = Path(path).parent / 'backup'
    return sorted(directory.iterdir()) if directory.is_dir() else []


def _contents(path):
    with closing(sqlite3.connect(path)) as con:
        tables = sorted(row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))
        return {table: con.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall() for table in tables}


def _schema_objects(path):
    with closing(sqlite3.connect(path)) as con:
        return con.execute("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()


@pytest.fixture
def stock(tmp_path):
    """Ein Bestand im Stand von 2.15.x: eine lineare und eine degressive Anlage, eine Erweiterung, eine verkaufte."""
    path = str(tmp_path / 'buch.db')
    db = Database(db_name=path)
    db.insert_asset('Regal', '2025-03-10', 1500.0, 13)
    press = db.insert_asset('Presse', '2025-09-10', 20000.0, 8, depreciation_method='degressive')
    db.insert_asset('Zubehör', '2026-02-01', 500.0, 8, parent_id=press)
    db.sell_asset(db.insert_asset('Wagen', '2023-03-10', 15000.0, 6), '2026-06-30', 7000.0)
    to_state_2015(path)
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return path


# ── Der Ausgangspunkt ────────────────────────────────────────────────────────

def test_the_stock_is_a_2_15_x_database_before_the_migration(stock):
    assert installation.user_version(stock) == 2015 and _names(stock) == OLD_COLUMNS


def test_the_step_back_to_2015_can_be_repeated(stock):
    to_state_2015(stock)
    to_state_2015(stock)
    assert installation.user_version(stock) == 2015 and _names(stock) == OLD_COLUMNS


def test_this_program_is_a_2_16_x_program():
    assert DEGRESSIVE_RATE_SCHEMA == 2016
    assert version.SCHEMA_VERSION >= 2016 and version.SCHEMA_STEP >= 16
    assert version.APP_VERSION.startswith('2.') and int(version.APP_VERSION.split('.')[1]) >= 16


# ── Frisch = migriert ────────────────────────────────────────────────────────

def test_a_fresh_database_has_the_rate_last(tmp_db):
    assert _names(tmp_db.db_name) == [*OLD_COLUMNS, NEW_COLUMN]
    assert _info(tmp_db.db_name)[-1] == (NEW_COLUMN, 'INTEGER', 0, None, 0)             # NULL erlaubt, keine Vorgabe: NULL heißt 25 %


def test_a_fresh_and_a_migrated_database_have_the_same_columns_tables_and_indexes(stock, tmp_path):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    _reopen(stock)

    assert _info(stock) == _info(fresh)                                                 # Name, Typ, NOT NULL, Vorgabe, PK
    assert _schema_objects(stock) == _schema_objects(fresh)                             # Tabellen, Indizes, Trigger, Sichten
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

    for table in ('Accounts', 'Assets', 'AssetDepreciations', 'Contacts', 'Bookings', 'CompanyDetails', 'Invoices', 'InvoiceItems', 'InvoicePayments'):
        assert _info(stock, table) == _info(fresh, table), table
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_the_older_steps_also_take_the_column_away(stock):
    """Jeder ältere Stand beginnt mit ``to_state_2015``: Er trägt die Spalte nie – sonst wäre er kein Stand von damals."""
    _reopen(stock)
    assert NEW_COLUMN in _names(stock)

    to_state_2014(stock)

    assert NEW_COLUMN not in _names(stock) and installation.user_version(stock) == 2014


# ── Der Bestand bleibt ───────────────────────────────────────────────────────

def test_existing_rows_stay_untouched_and_the_new_value_is_empty(stock):
    before = _contents(stock)
    assert len(before['Assets']) == 4

    _reopen(stock)

    after = _contents(stock)
    assert all(row[-1] is None for row in after['Assets'])                              # überall NULL – nichts wird umgedeutet
    assert [row[:-1] for row in after['Assets']] == before['Assets']                    # jede Spalte jeder Zeile
    for table, rows in before.items():
        if table != 'Assets':
            assert after[table] == rows, table                                          # alle anderen Tabellen, Zeile für Zeile


def test_a_stored_asset_keeps_its_rate_of_25_percent(stock):
    """Die Presse durfte seit Juli 2025 auch 30 % tragen. Sie ist mit 25 % angelegt, und dabei bleibt es: 20.000 € × 25 % × 4/12 im Kaufjahr."""
    db = _reopen(stock)
    press = next(row for row in db.fetch_assets() if row[2] == 'Presse')
    assert press[21] is None
    assert [(entry['year'], entry['depreciation'], entry['method']) for entry in db.depreciation_plan(press[0])][0] == (2025, 1666.67, 'degressiv')


def test_the_column_position_matches_the_schema(stock):
    db = _reopen(stock)
    db.insert_asset('Fräse', '2026-01-10', 9000.0, 8, depreciation_method='degressive', degressive_rate_bp=3000)
    (row,) = [row for row in db.fetch_assets() if row[2] == 'Fräse']
    assert _names(stock).index(NEW_COLUMN) == 21 and row[21] == 3000 and len(row) == 24        # dahinter die Namen von Kategorie und Lieferant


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
    assert installation.user_version(str(backup)) == 2015 and NEW_COLUMN not in _names(str(backup))
    assert installation.dump(str(backup)) == before                                     # Zeile für Zeile der alte Stand
    assert installation.user_version(stock) == version.SCHEMA_VERSION


def test_a_failing_backup_stops_the_opening_and_leaves_the_stock_at_2015(stock):
    before = installation.dump(stock)
    (Path(stock).parent / 'backup').write_text('ist eine Datei, kein Ordner')

    with pytest.raises(MigrationBackupError):
        _reopen(stock)

    assert installation.user_version(stock) == 2015 and installation.dump(stock) == before and NEW_COLUMN not in _names(stock)
    (Path(stock).parent / 'backup').unlink()                                            # Ursache behoben: jetzt klappt es
    _reopen(stock)
    assert installation.user_version(stock) == version.SCHEMA_VERSION and _names(stock)[-1] == NEW_COLUMN


def test_an_aborted_migration_rolls_the_new_column_back(stock, monkeypatch):
    before = installation.dump(stock)

    def boom(self, cursor):
        assert NEW_COLUMN in [row[1] for row in cursor.execute('PRAGMA table_info(Assets)')]      # die Spalte ist schon angelegt …
        raise RuntimeError('Abbruch mitten in der Umstellung')                          # … und der Schritt danach scheitert

    monkeypatch.setattr(Database, '_ensure_invoice_version_schema', boom)
    try:
        with pytest.raises(RuntimeError, match='Abbruch'):
            _reopen(stock)
    finally:
        monkeypatch.undo()

    assert installation.user_version(stock) == 2015 and NEW_COLUMN not in _names(stock)
    assert installation.dump(stock) == before                                           # Spalten, Tabellen, Zeilen wie vorher

    _reopen(stock)                                                                      # und beim nächsten Start klappt es
    assert installation.user_version(stock) == version.SCHEMA_VERSION and _names(stock)[-1] == NEW_COLUMN


def test_a_column_that_is_already_there_does_not_stop_the_migration(stock):
    with closing(sqlite3.connect(stock)) as con:
        con.execute('ALTER TABLE Assets ADD COLUMN DegressiveRateBp INTEGER')            # halb durchgeführt, Zahl noch 2015
        con.commit()

    _reopen(stock)

    assert installation.user_version(stock) == version.SCHEMA_VERSION and _names(stock) == [*OLD_COLUMNS, NEW_COLUMN]      # nicht doppelt
