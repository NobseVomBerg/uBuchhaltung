# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Migration auf 2.18.0 (Schema 2018): Ein Beleg trägt die Zusatzzeilen seiner Anschriften selbst.

``Invoices`` bekommt am Ende ``SellerAddressLine`` (Index 60) und ``BuyerAddressLine`` (Index 61). Geprüft wird:

* Eine frische und eine migrierte Datenbank haben dieselbe Spaltenreihenfolge (die Belege werden positionsbasiert gelesen), dieselben Tabellen und Indizes –
  auch aus jedem älteren Stand bis 1.x.
* Der Bestand bleibt, wie er war: jede Spalte jeder Zeile, alle anderen Tabellen; die neuen Werte sind NULL, und jeder Beleg druckt weiter, was er davor druckte.
* Vor der Umstellung entsteht eine Sicherung (Stand 2017), scheitert sie, bleibt die Datenbank unberührt; bricht die Umstellung ab, rollt sie ganz zurück,
  und ein zweiter Start klappt.

Namen, Anschriften und Nummern sind erfundene Testwerte.
"""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import version
from db import Database, MigrationBackupError, _CoreMixin
from db.invoices import InvoiceCol
from db.schema import ADDRESS_LINE_SCHEMA
from export.pdf_document import letterhead
from tests import installation
from tests.document_helpers import add_contacts, add_document
from tests.entry_form_world import to_state_2016, to_state_2017
from tests.test_lookup_indexes_schema_2017 import OLDER, OLDER_IDS

NEW_COLUMNS = ['SellerAddressLine', 'BuyerAddressLine']


def _reopen(path):
    """Die Datei so öffnen, als wäre das Programm neu gestartet worden."""
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return Database(db_name=path)


def _info(path, table='Invoices'):
    with closing(sqlite3.connect(path)) as con:
        return [row[1:] for row in con.execute(f'PRAGMA table_info({table})')]     # ohne die laufende Nummer


def _names(path):
    return [row[0] for row in _info(path)]


def _backups(path):
    directory = Path(path).parent / 'backup'
    return sorted(directory.iterdir()) if directory.is_dir() else []


def _contents(path):
    with closing(sqlite3.connect(path)) as con:
        tables = [row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY 1")]
        return {table: con.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall() for table in tables}


def _schema_objects(path):
    with closing(sqlite3.connect(path)) as con:
        return con.execute("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()


@pytest.fixture
def stock(tmp_path):
    """Ein Bestand im Stand von 2.17.x: eine versendete Rechnung und ein Angebot, beide Kontakte mit Zusatzzeile."""
    path = str(tmp_path / 'buch.db')
    db = Database(db_name=path)
    own, customer = add_contacts(db)
    with closing(sqlite3.connect(path)) as con:
        con.executemany('UPDATE ContactAddresses SET AddressLine1 = ? WHERE ContactID = ?', [('Gebäude B', own), ('z.Hd. Max Muster', customer)])
        con.commit()
    add_document(db, '26R001', 'invoice', own, customer, status='sent')
    add_document(db, '26A001', 'quote', own, customer)
    to_state_2017(path)
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return path


# ── Frisch = migriert ────────────────────────────────────────────────────────

def test_the_stock_is_a_2_17_x_database_before_the_migration(stock):
    assert installation.user_version(stock) == 2017 and not set(NEW_COLUMNS) & set(_names(stock)) and _names(stock)[-1] == 'SellerWebsite'


def test_this_program_is_a_2_18_x_program():
    assert ADDRESS_LINE_SCHEMA == 2018
    assert version.SCHEMA_VERSION >= 2018 and version.SCHEMA_STEP >= 18


def test_a_fresh_database_has_the_columns_last(tmp_db):
    names = _names(tmp_db.db_name)
    assert names[-2:] == NEW_COLUMNS and [names.index(name) for name in NEW_COLUMNS] == [InvoiceCol.SELLER_ADDRESS_LINE, InvoiceCol.BUYER_ADDRESS_LINE] == [60, 61]
    assert _info(tmp_db.db_name)[-2:] == [(name, 'TEXT', 0, None, 0) for name in NEW_COLUMNS]          # NULL erlaubt, keine Vorgabe: NULL heißt „nicht gespeichert“


@pytest.mark.parametrize('older', [lambda path: None, to_state_2016, *OLDER], ids=['aus-2.17.x', 'aus-2.16.x', *OLDER_IDS])
def test_a_fresh_and_a_migrated_database_are_the_same(stock, tmp_path, older):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    if older is not None:
        older(stock)
    else:
        installation.stamp_user_version(stock, 4)
    assert not set(NEW_COLUMNS) & set(_names(stock))                                                   # auch jeder ältere Stand beginnt ohne sie
    _reopen(stock)

    for table in _contents(fresh):
        assert _info(stock, table) == _info(fresh, table), table                                       # Name, Typ, NOT NULL, Vorgabe, PK
    assert _schema_objects(stock) == _schema_objects(fresh)                                            # Tabellen, Indizes, Trigger, Sichten
    assert installation.user_version(stock) == installation.user_version(fresh) == version.SCHEMA_VERSION


# ── Der Bestand bleibt ───────────────────────────────────────────────────────

def test_existing_rows_stay_untouched_and_the_new_values_are_empty(stock):
    before = _contents(stock)
    assert len(before['Invoices']) == 2

    _reopen(stock)

    after = _contents(stock)
    assert after.pop('Invoices') == [(*row, None, None) for row in before.pop('Invoices')]             # überall NULL – nichts wird umgedeutet
    assert after == before                                                                             # alle anderen Tabellen, Zeile für Zeile


def test_a_stored_document_prints_the_same_address_as_before(stock):
    db = _reopen(stock)
    for document_id in (1, 2):
        head = letterhead(db, db.get_invoice_by_id(document_id))
        assert 'z.Hd. Max Muster' in head.address_lines and 'Gebäude B' in head.footer[0]


# ── Sicherung, Abbruch, Wiederholung ─────────────────────────────────────────

def test_the_migration_makes_a_backup_first_and_a_second_start_does_nothing(stock):
    before = installation.dump(stock)
    _reopen(stock)
    (backup,) = _backups(stock)
    assert backup.name.endswith(f'_vor_{version.APP_VERSION}_buch.db')
    assert installation.user_version(str(backup)) == 2017 and installation.dump(str(backup)) == before
    after = installation.dump(stock)
    _reopen(stock)
    assert installation.dump(stock) == after and _backups(stock) == [backup]


def test_a_failing_backup_leaves_the_stock_at_2017(stock):
    before = installation.dump(stock)
    (Path(stock).parent / 'backup').write_text('ist eine Datei, kein Ordner')
    with pytest.raises(MigrationBackupError):
        _reopen(stock)
    assert installation.user_version(stock) == 2017 and installation.dump(stock) == before


def test_an_aborted_migration_takes_the_columns_back(stock, monkeypatch):
    before = installation.dump(stock)

    def boom(self, cursor):
        assert set(NEW_COLUMNS) <= {row[1] for row in cursor.execute('PRAGMA table_info(Invoices)')}    # die Spalten sind schon angelegt …
        raise RuntimeError('Abbruch mitten in der Umstellung')                                         # … und der Schritt danach scheitert

    with monkeypatch.context() as patch:
        patch.setattr(Database, '_ensure_invoice_version_schema', boom)
        with pytest.raises(RuntimeError, match='Abbruch'):
            _reopen(stock)
    assert installation.user_version(stock) == 2017 and installation.dump(stock) == before
    _reopen(stock)                                                                                     # beim nächsten Start klappt es
    assert installation.user_version(stock) == version.SCHEMA_VERSION and _names(stock)[-2:] == NEW_COLUMNS


@pytest.mark.parametrize('present', [NEW_COLUMNS[:1], NEW_COLUMNS], ids=['eine', 'beide'])
def test_columns_that_are_already_there_do_not_stop_the_migration(stock, present):
    with closing(sqlite3.connect(stock)) as con:
        for column in present:
            con.execute(f'ALTER TABLE Invoices ADD COLUMN {column} TEXT')                              # halb durchgeführt, Zahl noch 2017
        con.commit()
    _reopen(stock)
    assert installation.user_version(stock) == version.SCHEMA_VERSION and _names(stock)[-3:] == ['SellerWebsite', *NEW_COLUMNS]


def test_the_steps_back_can_be_repeated(stock):
    _reopen(stock)
    for _ in range(2):
        to_state_2017(stock)
        assert installation.user_version(stock) == 2017 and _names(stock)[-1] == 'SellerWebsite'
