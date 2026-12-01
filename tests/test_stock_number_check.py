# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Bestandsprüfung „Zahlenspalten“: Text, wo die App Zahlen erwartet (``Database.non_numeric_values``).

SQLite nimmt in einer Zahlenspalte jeden Wert. Über die Masken der App entsteht dort kein Text, wohl aber über eine zurückgespielte Sicherung oder die
SQL-Konsole; dann rechnet SQL still mit 0, und manche Seiten brechen mit einem allgemeinen Fehler ab. Die Prüfung meldet das und ändert nichts:

* **Die Funktion:** Auf dem unberührten Demo-Bestand (Aufbau und Hilfen wie ``tests/test_output_sweep.py``) und auf einer frischen oder umgestellten
  Datenbank findet sie nichts. Je Zahlenspalte des Schemas (``NUMBER_COLUMNS``, ein Wächter hält die Liste und die Einteilung in Text- und
  Zahlenspalten gegen das Schema) nennt sie genau diese Spalte mit der richtigen Anzahl, sobald Text darin steht; leerer Text, Leerzeichen und NULL zählen nicht.
* **Die Seite *Daten*:** Der Kasten „Werte, die keine Zahlen sind“ steht nur bei Funden (auch im Demo-Modus), nennt Namen und Zahlen und hat keinen Knopf. *Daten*
  und die Seite der SQL-Konsole (*About*) laden mit Text in jeder Zahlenspalte – je Spalte einzeln und in allen zugleich –, sonst käme man nicht zur Berichtigung.
* **Der Fehlerweg:** Bricht eine Seite wegen Text in einer Zahlenspalte ab (``BREAKING_PAGES``: je Spalte eine Seite, gefunden mit einer Probe über alle Seiten von
  ``test_output_sweep.PAGES``), antwortet der Server mit der festen Seite (500), die Tabelle und Spalte nennt – ohne Wert, Traceback und Pfad –, und die Verbindung
  bleibt benutzbar. Die Prüfung läuft nur auf diesem Fehlerweg; ohne Funde bleibt der allgemeine Fehler, wie er war. JSON-Routen bekommen den festen Satz.
* **Beim Öffnen:** Steht in ``Accounts.IsCash`` Text, legt ``ensure_kasse_exists`` keine zweite Kasse an (sonst scheiterte das Öffnen am eindeutigen Namen); eine
  unerwartete Ausnahme beim Öffnen der Datenbank endet als 500 mit festem Satz statt ohne Antwort.
* **Zweige vor dem allgemeinen ``try``:** Auch die POST-Zweige, die nicht im allgemeinen ``try`` von ``_post_routes`` stehen (Dokumente erzeugen, Uploads, Logo, Import
  der Textexporte, Anmeldung), enden bei einer unerwarteten Ausnahme mit der festen Antwort (``SimpleWebServer._answer_failures``): JSON, wo die Seite JSON liest, sonst
  die Seite; mit Text in einem Betrag der feste Satz der Bestandsprüfung. Sind die Köpfe einer Antwort schon hinaus, folgt keine zweite; die Verbindung selbst
  (Zeitüberschreitung, Abbruch) bleibt Sache von ``handle_one_request``.
* ``GET /``, ``/setup``, ``/invoice/reminders`` und ``/skr`` nehmen eine Query an; ein Wächter hält fest, dass kein Zweig von ``_dispatch_get`` die ganze Adresse allein vergleicht.

Alle Namen und Werte sind erfunden (Demodaten).
"""
import ast
import contextlib
import html
import inspect
import json
import os
import re
import shutil
import socket
import sqlite3
import textwrap
from types import SimpleNamespace

import pytest

import auth
import userctx
import version
from db import Database, _CoreMixin
from db.core import NUMBER_TYPES
from server import app as server_app
from server import handlers
from server import pages as server_pages
from server import pages_miscellaneous as misc
from server import upload_handler
from server import wiso_upload
from tests import installation
from tests.document_helpers import post_json
from tests.http_client import KeepAlive, get, own_origin, post, send
from tests.test_output_sweep import PERIOD_ALL, TEXT_TYPES, base  # noqa: F401  (base ist eine Fixture: der Demo-Bestand)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRET = 'geheimer-Wert </script><x>'
GENERAL_PAGE = '<h1>Server Fehler</h1><p>Es ist ein interner Fehler aufgetreten. Details stehen im Server-Log.</p>'
GENERAL_TEXT = 'Interner Fehler – Einzelheiten stehen im Server-Log.'
BOOM_TEXT = 'geheimer Interna-Text /home/niemand/buch.db'

#: Die Zahlenspalten des Schemas (deklarierter Typ INTEGER oder REAL) ohne die Primärschlüssel ``INTEGER PRIMARY KEY``: Das ist der Zeilenschlüssel von SQLite und
#: nimmt keinen Text (``test_a_primary_key_column_takes_no_text``). Ein Wächter (``test_the_list_of_number_columns_is_the_schema``) hält die Liste gegen das
#: Schema: Eine neue Zahlenspalte gehört hierher.
NUMBER_COLUMNS = (
    'Accounts.IsCash', 'Accounts.SKRAccount', 'Accounts.BusinessOnly',
    'Articles.UnitPrice', 'Articles.TaxRate', 'Articles.Active',
    'AssetCategories.UsefulLifeYears', 'AssetCategories.COA_ID',
    'AssetDepreciations.Asset_ID', 'AssetDepreciations.Year', 'AssetDepreciations.DepreciationAmount', 'AssetDepreciations.BookValue',
    'AssetDepreciations.Booking_ID',
    'Assets.AssetCategory_ID', 'Assets.COA_ID', 'Assets.PurchasePrice', 'Assets.UsefulLifeYears', 'Assets.Supplier_ID', 'Assets.Document_ID',
    'Assets.Booking_ID', 'Assets.SalePrice', 'Assets.Parent_ID',
    'BookingDocuments.Booking_ID', 'BookingDocuments.Document_ID',
    'Bookings.BookingGroup_ID', 'Bookings.Account_ID', 'Bookings.Contact_ID', 'Bookings.COA_ID', 'Bookings.CounterCOA_ID', 'Bookings.Category_ID',
    'Bookings.Amount', 'Bookings.TaxRate', 'Bookings.TaxAmount', 'Bookings.ParentBooking_ID', 'Bookings.AutoMirror', 'Bookings.DatevKey',
    'Categories.Parent_ID',
    'ChartOfAccounts.Framework', 'ChartOfAccounts.AccountNumber', 'ChartOfAccounts.IsStandard', 'ChartOfAccounts.PrivateSharePercent',
    'ChartOfAccounts.ShowInMenu',
    'ContactAddresses.ContactID', 'ContactTypeLinks.ContactID',
    'DocumentReadings.Document_ID', 'DocumentReadings.ReaderVersion', 'DocumentReadings.GrossMinor', 'DocumentReadings.NetMinor',
    'DocumentReadings.TaxMinor', 'DocumentReadings.TaxRate',
    'InvoiceCorrections.InvoiceID', 'InvoiceCorrections.Version',
    'InvoiceDocumentVersions.InvoiceID', 'InvoiceDocumentVersions.Version',
    'InvoiceItems.InvoiceId', 'InvoiceItems.Position', 'InvoiceItems.ArticleId', 'InvoiceItems.Quantity', 'InvoiceItems.PricePerUnit',
    'InvoiceItems.TotalNet', 'InvoiceItems.TaxRate', 'InvoiceItems.TaxRateBp', 'InvoiceItems.RevenueCoaId',
    'InvoicePayments.InvoiceID', 'InvoicePayments.BookingID', 'InvoicePayments.Amount', 'InvoicePayments.SkontoAmount',
    'Invoices.OwnCompanyId', 'Invoices.CustomerId', 'Invoices.SkontoDays', 'Invoices.SkontoPercent', 'Invoices.BankAccountId', 'Invoices.TaxRate',
    'Invoices.SumNet', 'Invoices.TaxAmount', 'Invoices.SumGross', 'Invoices.AmountDue', 'Invoices.SourceQuoteId', 'Invoices.CancelsInvoiceId',
    'Invoices.ReplacesInvoiceId', 'Invoices.DocumentVersion', 'Invoices.MixedTaxRates',
    'NumberRanges.Year', 'NumberRanges.CurrentNumber',
    'PersonDetails.CompanyContactID', 'PersonDetails.IsPrimaryContact', 'PersonRoles.ContactID',
    'TaxKeys.TaxRate',
    'TaxRates.RateBp', 'TaxRates.RevenueCoaId', 'TaxRates.VatCoaId', 'TaxRates.InputTaxCoaId', 'TaxRates.Active', 'TaxRates.SortOrder',
    'Trips.DriverID', 'Trips.DistanceKm', 'Trips.StartKm', 'Trips.EndKm', 'Trips.DocumentID',
    'WorkTimes.PersonID', 'WorkTimes.CustomerID', 'WorkTimes.PauseMinutes',
)

#: Je Spalte eine Seite, die mit Text in dieser Spalte abbricht – gefunden mit einer Probe: Text in die Spalte, danach jede Seite von
#: ``test_output_sweep.PAGES`` abfragen (``{asset}`` … sind Zeilen des Bestands, ``ROW_SQL``). Seiten mit Zeitraum tragen ihn in der Adresse: Der Zeitraum
#: des laufenden Jahres träfe den Demo-Tag nur in diesem Jahr. ``Accounts.IsCash`` steht nicht darunter: Mit Text dort bricht keine Seite mehr ab
#: (``test_text_in_iscash_does_not_break_opening_the_database``).
BREAKING_PAGES = (
    ('Articles.TaxRate', '/masterdata/articles'),
    ('Articles.UnitPrice', '/masterdata/articles'),
    ('AssetDepreciations.BookValue', '/assets/view?id={asset}'),
    ('AssetDepreciations.DepreciationAmount', '/assets/view?id={asset}'),
    ('AssetDepreciations.Year', '/assets'),
    ('Assets.PurchasePrice', '/assets'),
    ('Assets.SalePrice', '/assets'),
    ('Assets.UsefulLifeYears', '/assets'),
    ('Bookings.Amount', '/dashboard?' + PERIOD_ALL),
    ('Bookings.TaxAmount', '/dashboard?' + PERIOD_ALL),
    ('Bookings.TaxRate', '/dashboard?' + PERIOD_ALL),
    ('ChartOfAccounts.AccountNumber', '/dashboard?' + PERIOD_ALL),
    ('ChartOfAccounts.Framework', '/masterdata/skr/edit?id={account}'),
    ('InvoiceItems.PricePerUnit', '/invoice/view?id={invoice}'),
    ('InvoiceItems.TotalNet', '/invoice/view?id={invoice}'),
    ('InvoicePayments.Amount', '/invoice/view?id={paid}'),
    ('Invoices.AmountDue', '/invoice?' + PERIOD_ALL),
    ('Invoices.SumGross', '/invoice?' + PERIOD_ALL),
    ('Invoices.SumNet', '/invoice?' + PERIOD_ALL),
    ('Invoices.TaxAmount', '/invoice?' + PERIOD_ALL),
    ('Invoices.TaxRate', '/invoice/view?id={invoice}'),
    ('NumberRanges.CurrentNumber', '/masterdata/numberranges'),
    ('Trips.DistanceKm', '/trips?' + PERIOD_ALL),
)

ROW_SQL = {
    'asset': 'SELECT MIN(Asset_ID) FROM AssetDepreciations',
    'account': 'SELECT MIN(ID) FROM ChartOfAccounts',
    'invoice': "SELECT MIN(ID) FROM Invoices WHERE DocumentType = 'invoice'",
    'quote': "SELECT MIN(ID) FROM Invoices WHERE DocumentType = 'quote'",
    'paid': 'SELECT MIN(InvoiceID) FROM InvoicePayments',
}


# ── Hilfen ───────────────────────────────────────────────────────────────────
def _schema(path):
    """``{(Tabelle, Spalte): (deklarierter Typ in Großbuchstaben, NOT NULL, ist ``INTEGER PRIMARY KEY``)}`` jeder Spalte außer in den internen Tabellen."""
    columns = {}
    with contextlib.closing(sqlite3.connect(path)) as con:
        tables = [name for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for table in tables:
            info = con.execute(f'PRAGMA table_info("{table}")').fetchall()
            keys = [row for row in info if row[5]]
            for _cid, column, declared, notnull, _default, primary in info:
                kind = (declared or '').upper()
                alias = bool(primary) and len(keys) == 1 and kind == 'INTEGER'
                columns[(table, column)] = (kind, bool(notnull), alias)
    return columns


def _is_text(kind):
    """Dieselbe Einteilung wie ``test_output_sweep._text_columns``."""
    return kind in TEXT_TYPES or kind.startswith('VARCHAR')


def _number_columns(path):
    return sorted(key for key, (kind, _notnull, alias) in _schema(path).items() if kind in NUMBER_TYPES and not alias)


def _copy_of_the_stock(base, tmp_path):
    """Die Datenbank des Demo-Bestands als eigene Datei dieses Tests (ohne die Dateien des Datenordners)."""
    path = str(tmp_path / 'stock.db')
    shutil.copyfile(os.path.join(base.root, base.db_file), path)
    return path


def _put_text(path, table, column):
    """Text in jede Zeile der Spalte: ``'<SECRET> <rowid>'``, je Zeile ein anderer Wert (auch eine eindeutige Spalte nimmt ihn). Eine leere Tabelle bekommt
    vorher eine Zeile. Gibt die Zahl der Zeilen der Tabelle zurück – so viele Funde sind zu erwarten. Geschrieben wird am Programm vorbei, wie über die SQL-Konsole."""
    with contextlib.closing(sqlite3.connect(path)) as con:
        if con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] == 0:
            con.execute(f'INSERT INTO "{table}" DEFAULT VALUES')
        con.execute(f'UPDATE "{table}" SET "{column}" = ? || rowid', (SECRET + ' ',))
        con.commit()
        return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


def _put_blank(path, table, column, nullable):
    """Leeren Text, Leerzeichen und – wo die Spalte NULL nimmt – NULL in je eine Zeile (je Zeile ein anderer Wert: eine eindeutige Spalte nimmt sie)."""
    values = ['', '   '] + ([None] if nullable else [])
    with contextlib.closing(sqlite3.connect(path)) as con:
        while con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] < len(values):
            con.execute(f'INSERT INTO "{table}" DEFAULT VALUES')
        rowids = [row[0] for row in con.execute(f'SELECT rowid FROM "{table}" ORDER BY rowid LIMIT {len(values)}')]
        for rowid, value in zip(rowids, values):
            con.execute(f'UPDATE "{table}" SET "{column}" = ? WHERE rowid = ?', (value, rowid))
        con.commit()


def _row_ids(path):
    with contextlib.closing(sqlite3.connect(path)) as con:
        return {name: con.execute(sql).fetchone()[0] for name, sql in ROW_SQL.items()}


def _forget_open(path):
    """Die Datenbank gilt für diesen Prozess als noch nicht geöffnet (wie nach einem Neustart des Servers): Das nächste ``Database(...)`` richtet sie wieder ein."""
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))


def _boom(*args, **kwargs):
    raise RuntimeError(BOOM_TEXT)


@pytest.fixture
def stock(base):
    """Der Demo-Bestand (``test_output_sweep.base``) in der eigenen Datenwurzel dieses Tests; die Installation meldet den Administrator selbst an."""
    shutil.copytree(base.root, userctx.DATA_ROOT)
    installation.forget_config_cache()
    return SimpleNamespace(db_file=os.path.join(userctx.DATA_ROOT, base.db_file), csrf=auth.csrf_for(f'auto-login:{installation.ADMIN}'))


def _lines(text):
    """Die Fundzeilen einer Seite (Listeneinträge), wie sie im HTML stehen."""
    return re.findall(r'<li>(.*?)</li>', text)


def _expected_lines(findings):
    return [html.escape(misc.numbers_line(table, column, count)) for table, column, count in findings]


def _assert_nothing_leaks(text, db_file):
    """Weder der Wert aus dem Bestand noch ein Ausnahmetext, ein Traceback oder ein Pfad steht in der Antwort."""
    assert 'geheimer' not in text and SECRET not in text and html.escape(SECRET) not in text
    assert 'Traceback' not in text and 'File "' not in text and '.py' not in text and 'site-packages' not in text
    for path in (userctx.DATA_ROOT, os.path.dirname(db_file), PROJECT_ROOT, os.path.basename(db_file)):
        assert path not in text


def _assert_fixed_page(text, findings, db_file):
    """Die feste Fehlerseite: Überschrift, Satz, die Fundzeilen, der Hinweis und der Verweis auf *Daten*; ohne Gerüst und Stylesheet (sie gilt auch unter ``/m``)."""
    assert f'<h1>{html.escape(misc.NUMBERS_ERROR_TITLE)}</h1>' in text and html.escape(misc.NUMBERS_ERROR_SENTENCE) in text
    assert _lines(text) == _expected_lines(findings)
    assert html.escape(misc.NUMBERS_HINT) in text
    assert '<a href="/miscellaneous">' in text
    assert '.css' not in text and 'class=' not in text and '<script' not in text
    _assert_nothing_leaks(text, db_file)


# ── Die Einteilung des Schemas ───────────────────────────────────────────────
def test_every_column_of_the_schema_is_a_text_or_a_number_column(tmp_path):
    """Eine Spalte mit einem anderen deklarierten Typ (``NUMERIC``, ``BLOB`` …) liefe an der Prüfung vorbei: Sie fällt hier auf, bis jemand entscheidet, was sie ist."""
    path = str(tmp_path / 'fresh.db')
    Database(db_name=path)
    assert not set(NUMBER_TYPES) & set(TEXT_TYPES)
    unclassified = {key: kind for key, (kind, _notnull, _alias) in _schema(path).items() if not _is_text(kind) and kind not in NUMBER_TYPES}
    assert not unclassified, f'weder Text- noch Zahlenspalte: {unclassified}'


def test_the_list_of_number_columns_is_the_schema(tmp_path):
    path = str(tmp_path / 'fresh.db')
    Database(db_name=path)
    actual = [f'{table}.{column}' for table, column in _number_columns(path)]
    assert sorted(NUMBER_COLUMNS) == actual, (f'neu im Schema: {sorted(set(actual) - set(NUMBER_COLUMNS))}, '
                                               f'nicht mehr im Schema: {sorted(set(NUMBER_COLUMNS) - set(actual))}')
    assert len(set(NUMBER_COLUMNS)) == len(NUMBER_COLUMNS)


def test_a_primary_key_column_takes_no_text(tmp_path):
    """Warum ``INTEGER PRIMARY KEY`` in ``NUMBER_COLUMNS`` fehlt: Die Spalte ist der Zeilenschlüssel von SQLite, dort steht nur eine ganze Zahl."""
    path = str(tmp_path / 'fresh.db')
    Database(db_name=path)
    aliases = [key for key, (_kind, _notnull, alias) in _schema(path).items() if alias]
    assert len(aliases) > 20
    with contextlib.closing(sqlite3.connect(path)) as con:
        for table, column in aliases:
            with pytest.raises(sqlite3.IntegrityError, match='datatype mismatch'):
                con.execute(f'INSERT INTO "{table}" ("{column}") VALUES (?)', ('Text',))


# ── Die Funktion ─────────────────────────────────────────────────────────────
def test_the_untouched_demo_stock_has_no_findings(base, tmp_path):
    assert Database(db_name=_copy_of_the_stock(base, tmp_path)).non_numeric_values() == []


def test_a_fresh_and_a_migrated_database_have_no_findings(tmp_path):
    path = str(tmp_path / 'user' / 'buch.db')
    db = Database(db_name=path)
    assert db.non_numeric_values() == []
    _forget_open(path)
    assert Database(db_name=path).non_numeric_values() == []                      # das Schema wird noch einmal eingerichtet
    installation.stamp_user_version(path, version.SCHEMA_VERSION - 1)
    migrated = Database(db_name=path)                                             # die Umstellung des letzten Schritts
    assert installation.user_version(path) == version.SCHEMA_VERSION
    assert migrated.non_numeric_values() == []


@pytest.mark.parametrize('column', NUMBER_COLUMNS)
def test_text_in_a_number_column_is_found_with_the_right_count(base, tmp_path, column):
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    table, name = column.split('.')
    rows = _put_text(path, table, name)
    assert rows > 0
    assert db.non_numeric_values() == [(table, name, rows)]


@pytest.mark.parametrize('column', NUMBER_COLUMNS)
def test_empty_text_spaces_and_null_are_no_findings(base, tmp_path, column):
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    table, name = column.split('.')
    _put_blank(path, table, name, nullable=not _schema(path)[(table, name)][1])
    assert db.non_numeric_values() == []


def test_a_blob_is_a_finding_and_a_number_stored_as_text_is_not(base, tmp_path):
    """Ein ``blob`` zählt wie Text. Text, der eine Zahl ist (``'12'``, ``'1.5'``), wandelt SQLite beim Speichern in eine Zahl um – davon bleibt nichts übrig."""
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute('UPDATE Bookings SET Amount = x\'00ff\' WHERE rowid IN (SELECT rowid FROM Bookings ORDER BY rowid LIMIT 3)')
        con.execute("UPDATE Articles SET UnitPrice = '12', TaxRate = '1.5'")
        con.commit()
        assert con.execute("SELECT COUNT(*) FROM Articles WHERE typeof(UnitPrice) = 'integer' AND typeof(TaxRate) = 'real'").fetchone()[0] == 50
    assert db.non_numeric_values() == [('Bookings', 'Amount', 3)]


def test_the_findings_are_sorted_by_table_and_column(base, tmp_path):
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    for column in ('Trips.DistanceKm', 'Assets.SalePrice', 'Articles.UnitPrice', 'Assets.PurchasePrice', 'Articles.Active'):
        _put_text(path, *column.split('.'))
    found = db.non_numeric_values()
    assert [(table, column) for table, column, _count in found] == [
        ('Articles', 'Active'), ('Articles', 'UnitPrice'), ('Assets', 'PurchasePrice'), ('Assets', 'SalePrice'), ('Trips', 'DistanceKm')]


def test_a_table_that_cannot_be_read_is_left_out_and_the_others_are_checked(base, tmp_path, monkeypatch):
    """Lässt sich eine Tabelle nicht lesen (etwa eine virtuelle Tabelle, deren Modul fehlt), bleibt sie außen vor – die Funde der anderen gehen nicht verloren."""
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    articles = _put_text(path, 'Articles', 'UnitPrice')
    _put_text(path, 'Invoices', 'SumGross')

    class Unreadable:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args):
            if 'FROM "Invoices"' in sql:
                raise sqlite3.OperationalError('no such module: fts5')
            return self._conn.execute(sql, *args)

        def close(self):
            self._conn.close()

    monkeypatch.setattr(Database, '_get_connection', lambda self: Unreadable(sqlite3.connect(self.db_name)))
    assert db.non_numeric_values() == [('Articles', 'UnitPrice', articles)]


def test_text_in_a_text_column_is_no_finding(base, tmp_path):
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    with contextlib.closing(sqlite3.connect(path)) as con:
        for (table, column), (kind, _notnull, _alias) in _schema(path).items():
            if _is_text(kind):
                con.execute(f'UPDATE "{table}" SET "{column}" = ? || rowid WHERE "{column}" IS NOT NULL', (SECRET,))
        con.commit()
    assert db.non_numeric_values() == []


def test_the_check_reads_only_and_changes_nothing(base, tmp_path):
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    rows = _put_text(path, 'Invoices', 'SumGross')
    before = installation.file_digest(path)
    assert db.non_numeric_values() == [('Invoices', 'SumGross', rows)]
    assert installation.file_digest(path) == before


def test_names_are_quoted_and_a_name_never_becomes_a_command(base, tmp_path):
    """Eine über die SQL-Konsole angelegte Tabelle trägt Sonderzeichen im Namen; er steht als Bezeichner in der Abfrage, nie als eigener Befehl."""
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    name = 'Tab"; DROP TABLE Accounts; --'
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE "Tab""; DROP TABLE Accounts; --" ("Spalte ""x""; DROP TABLE Bookings" INTEGER, Beschreibung TEXT)')
        con.execute('INSERT INTO "Tab""; DROP TABLE Accounts; --" VALUES (?, ?)', ('Text', 'Text'))
        con.execute('INSERT INTO "Tab""; DROP TABLE Accounts; --" VALUES (?, ?)', (5, 'Text'))
        con.commit()
    assert db.non_numeric_values() == [(name, 'Spalte "x"; DROP TABLE Bookings', 1)]
    with contextlib.closing(sqlite3.connect(path)) as con:
        assert con.execute('SELECT COUNT(*) FROM Accounts').fetchone()[0] == 4 and con.execute('SELECT COUNT(*) FROM Bookings').fetchone()[0] > 0


def test_the_texts_of_the_check():
    assert misc.NUMBERS_TITLE == 'Werte, die keine Zahlen sind'
    assert misc.numbers_line('Invoices', 'SumGross', 1) == 'Tabelle Invoices, Spalte SumGross: 1 Zeile'
    assert misc.numbers_line('Invoices', 'SumGross', 2) == 'Tabelle Invoices, Spalte SumGross: 2 Zeilen'
    assert misc.numbers_line('Invoices', 'SumGross', 330) == 'Tabelle Invoices, Spalte SumGross: 330 Zeilen'
    assert misc.NUMBERS_HINT == ('In diesen Spalten steht Text, wo die App Zahlen erwartet. Auswertungen können dadurch falsch sein. Solche Werte entstehen nicht '
                                 'über die Masken, sondern etwa über die SQL-Konsole oder eine zurückgespielte Sicherung. Berichtigen lässt sich das über die '
                                 'SQL-Konsole (Administrator) oder durch Zurückspielen einer früheren Sicherung.')
    assert misc.NUMBERS_ERROR_TITLE == 'Der Bestand enthält Werte, die keine Zahlen sind'
    assert misc.NUMBERS_ERROR_SENTENCE == 'Diese Seite lässt sich deshalb nicht anzeigen.'
    assert misc.NUMBERS_ERROR_JSON == 'Der Bestand enthält Werte, die keine Zahlen sind – Einzelheiten zeigt die Seite Daten.'


# ── Der Kasten auf der Seite Daten ───────────────────────────────────────────
def _box(text):
    """Der Kasten „Werte, die keine Zahlen sind“ aus dem Text der Seite Daten (bis zum Ende seines ``div``), oder ``''``."""
    found = re.search(r'<div class="rectRounded">\s*<h2>' + re.escape(html.escape(misc.NUMBERS_TITLE)) + r'</h2>.*?</div>', text, re.S)
    return found.group(0) if found else ''


def test_there_is_no_box_without_findings(server_port, stock):
    resp = get(server_port, '/miscellaneous')
    assert resp.status == 200 and misc.NUMBERS_TITLE not in resp.text


def test_the_box_names_tables_columns_and_numbers_and_has_no_button(server_port, stock):
    rows = {column: _put_text(stock.db_file, *column.split('.')) for column in ('Articles.UnitPrice', 'Trips.DistanceKm')}
    resp = get(server_port, '/miscellaneous')
    assert resp.status == 200
    box = _box(resp.text)
    assert box, 'kein Kasten'
    assert _lines(box) == _expected_lines([('Articles', 'UnitPrice', rows['Articles.UnitPrice']), ('Trips', 'DistanceKm', rows['Trips.DistanceKm'])])
    assert f'Tabelle Articles, Spalte UnitPrice: {rows["Articles.UnitPrice"]} Zeilen' in box and html.escape(misc.NUMBERS_HINT) in box
    assert '<form' not in box and '<button' not in box and '<input' not in box and '<a ' not in box and '<script' not in box
    assert SECRET not in resp.text and html.escape(SECRET) not in resp.text and 'geheimer' not in resp.text


def test_the_box_is_shown_in_the_demo_mode_too(base, tmp_path, monkeypatch):
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    rows = _put_text(path, 'Articles', 'UnitPrice')
    monkeypatch.setattr(misc._demo, 'is_active', lambda: True)
    page = misc.PageMiscellaneous(db)
    assert f'Tabelle Articles, Spalte UnitPrice: {rows} Zeilen' in _box(page)


def test_names_from_the_sql_console_are_masked(base, tmp_path):
    """Tabellen- und Spaltennamen können aus der SQL-Konsole stammen: Sie stehen maskiert im Kasten und auf der festen Seite."""
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE "<b>Tab</b>" ("<i onclick=\'x\'>Spalte</i>" INTEGER)')
        con.execute('INSERT INTO "<b>Tab</b>" VALUES (?)', ('Text',))
        con.commit()
    findings = db.non_numeric_values()
    assert findings == [('<b>Tab</b>', "<i onclick='x'>Spalte</i>", 1)]
    for page in (misc.PageMiscellaneous(db), misc.PageNonNumeric(findings)):
        assert '<b>Tab' not in page and '<i onclick' not in page
        assert '&lt;b&gt;Tab&lt;/b&gt;' in page and '&lt;i onclick=&#x27;x&#x27;&gt;Spalte&lt;/i&gt;' in page


# ── Daten und die SQL-Konsole laden mit Text in jeder Zahlenspalte ───────────
LOADING = ('/miscellaneous', '/miscellaneous?check_payments=1', '/about')


def _loads(port, findings):
    """*Daten* (auch mit der Prüfung der Zahlungszuordnungen) und *About* mit der SQL-Konsole laden (200); *Daten* nennt jede Spalte in ihrem Kasten."""
    with KeepAlive(port) as conn:
        for address in LOADING:
            resp = conn.get(address)
            assert resp.status == 200, f'{address}: {resp.status}'
            if address.startswith('/miscellaneous'):
                assert _lines(_box(resp.text)) == _expected_lines(findings), address
            else:
                assert 'id="sql_input"' in resp.text and 'Datenbank-Übersicht' in resp.text
            assert 'geheimer' not in resp.text and 'Traceback' not in resp.text


@pytest.mark.parametrize('column', NUMBER_COLUMNS)
def test_data_and_the_sql_console_load_with_text_in_one_column(server_port, stock, column):
    table, name = column.split('.')
    rows = _put_text(stock.db_file, table, name)
    _forget_open(stock.db_file)
    _loads(server_port, [(table, name, rows)])


def test_data_and_the_sql_console_load_with_text_in_every_column_at_once(server_port, stock):
    for column in NUMBER_COLUMNS:
        _put_text(stock.db_file, *column.split('.'))
    _forget_open(stock.db_file)
    findings = Database(db_name=stock.db_file).non_numeric_values()
    assert [f'{table}.{name}' for table, name, _count in findings] == sorted(NUMBER_COLUMNS)
    _forget_open(stock.db_file)
    _loads(server_port, findings)


def test_the_sql_console_corrects_the_values_and_the_box_goes(server_port, stock):
    """Der Weg der Berichtigung, den die Seiten offen halten: Die SQL-Konsole läuft mit Text in einer Zahlenspalte, und nach dem Berichtigen verschwindet der Kasten."""
    rows = _put_text(stock.db_file, 'Invoices', 'SumGross')
    assert misc.NUMBERS_TITLE in get(server_port, '/miscellaneous').text
    read = post(server_port, '/execute_sql', csrf=stock.csrf, form={'sql_commands': "SELECT COUNT(*) FROM Invoices WHERE typeof(SumGross) = 'text'"})
    assert read.status == 200 and str(rows) in json.loads(read.text)['output']
    fix = post(server_port, '/execute_sql', csrf=stock.csrf, form={'sql_commands': "UPDATE Invoices SET SumGross = 0 WHERE typeof(SumGross) = 'text'", 'write': '1'})
    answer = json.loads(fix.text)
    assert fix.status == 200 and answer['success_count'] == 1 and not answer['errors'], answer
    assert Database(db_name=stock.db_file).non_numeric_values() == []
    assert misc.NUMBERS_TITLE not in get(server_port, '/miscellaneous').text


def test_the_check_of_the_payment_assignments_says_so_when_it_cannot_run(server_port, stock, capsys):
    """Mit Text in einem Betrag rechnet die Prüfung der Zahlungszuordnungen nicht mehr: Die Seite bleibt, mit einem festen Satz und dem Kasten daneben."""
    rows = _put_text(stock.db_file, 'Invoices', 'SumGross')
    resp = get(server_port, '/miscellaneous?check_payments=1')
    assert resp.status == 200
    assert html.escape(misc.PAYMENT_CHECK_FAILED) in resp.text and f'Tabelle Invoices, Spalte SumGross: {rows} Zeilen' in resp.text
    assert 'Traceback' in capsys.readouterr().err and 'Traceback' not in resp.text and 'geheimer' not in resp.text


# ── Der Fehlerweg ────────────────────────────────────────────────────────────
@pytest.mark.parametrize('column, pattern', BREAKING_PAGES, ids=[column for column, _pattern in BREAKING_PAGES])
def test_a_page_that_breaks_on_text_answers_with_the_fixed_page(server_port, stock, capsys, column, pattern):
    table, name = column.split('.')
    ids = _row_ids(stock.db_file)
    rows = _put_text(stock.db_file, table, name)
    address = pattern.format(**ids)
    with KeepAlive(server_port) as conn:
        resp = conn.get(address)
        assert resp.status == 500 and resp.headers['Content-Type'].startswith('text/html'), address
        assert resp.text != GENERAL_PAGE, 'der allgemeine Fehler statt der festen Seite'
        _assert_fixed_page(resp.text, [(table, name, rows)], stock.db_file)
        assert 'Traceback' in capsys.readouterr().err                                # der volle Fehler steht im Server-Log
        follow = conn.get('/miscellaneous')                                          # dieselbe Verbindung bleibt benutzbar
        assert follow.status == 200 and _lines(_box(follow.text)) == _expected_lines([(table, name, rows)])


def test_a_mobile_page_that_breaks_gets_the_same_page_without_a_stylesheet(server_port, stock):
    """Die feste Seite gilt für jede Adresse: Unter ``/m`` laden die Seiten nur ``mobil.css``, die feste Seite lädt keines."""
    rows = _put_text(stock.db_file, 'Bookings', 'Amount')
    resp = get(server_port, '/m')
    assert resp.status == 500
    _assert_fixed_page(resp.text, [('Bookings', 'Amount', rows)], stock.db_file)


def test_text_in_iscash_does_not_break_opening_the_database(server_port, stock):
    """``Accounts.IsCash``: Mit Text dort fand die Zählung der Kassen keine, das Anlegen einer neuen scheiterte am eindeutigen Namen, und die Datenbank ließ
    sich nicht mehr öffnen (jede Anfrage endete ohne Antwort). Jetzt öffnet sie, und keine Seite bricht ab – der Kasten nennt die Spalte."""
    rows = _put_text(stock.db_file, 'Accounts', 'IsCash')
    _forget_open(stock.db_file)                                                     # wie nach einem Neustart des Servers
    with KeepAlive(server_port) as conn:
        resp = conn.get('/miscellaneous')
        assert resp.status == 200 and _lines(_box(resp.text)) == _expected_lines([('Accounts', 'IsCash', rows)])
        for address in ('/masterdata/bankaccounts', '/transactions?' + PERIOD_ALL, '/dashboard?' + PERIOD_ALL, '/about'):
            assert conn.get(address).status == 200, address
    with contextlib.closing(sqlite3.connect(stock.db_file)) as con:
        assert con.execute("SELECT COUNT(*) FROM Accounts WHERE Name = 'Kasse'").fetchone()[0] == 1
        assert con.execute('SELECT COUNT(*) FROM Accounts').fetchone()[0] == rows


def test_without_findings_an_unexpected_error_stays_the_general_error(server_port, stock, monkeypatch, capsys):
    monkeypatch.setattr(server_pages, 'PageAbout', _boom)
    monkeypatch.setattr(handlers, 'handle_add_article', _boom)
    monkeypatch.setattr(handlers, 'handle_update_invoice_status', _boom)
    page = get(server_port, '/about')
    assert page.status == 500 and page.text == GENERAL_PAGE
    form = post(server_port, '/masterdata/articles/add', form={'name': 'x'}, csrf=stock.csrf)
    assert form.status == 500 and form.text == GENERAL_PAGE
    json_route = post_json(server_port, '/invoice/status', {'invoice_id': 1, 'status': 'sent'}, stock.csrf)
    assert json_route.status == 500 and json.loads(json_route.text) == {'success': False, 'error': GENERAL_TEXT}
    for resp in (page, form, json_route):
        assert 'geheimer' not in resp.text and 'niemand' not in resp.text
    assert capsys.readouterr().err.count(BOOM_TEXT) >= 3                            # der volle Fehler steht im Server-Log


def test_the_check_runs_on_the_error_path_only(server_port, stock, monkeypatch):
    calls = []
    real = Database.non_numeric_values
    monkeypatch.setattr(Database, 'non_numeric_values', lambda self: calls.append(1) or real(self))
    for address in ('/about', '/masterdata/articles', '/dashboard?' + PERIOD_ALL, '/invoice?' + PERIOD_ALL, '/gibt-es-nicht'):
        get(server_port, address)
    post(server_port, '/masterdata/articles/delete?id=999999', csrf=stock.csrf)
    assert calls == []                                                               # gelungene Anfragen und ein 404 prüfen nichts
    get(server_port, '/miscellaneous')
    assert calls == [1]                                                              # der Kasten
    monkeypatch.setattr(server_pages, 'PageAbout', _boom)
    assert get(server_port, '/about').status == 500
    assert calls == [1, 1]


def test_a_failing_check_leaves_the_general_error(server_port, stock, monkeypatch, capsys):
    """Scheitert die Prüfung selbst, bleibt alles wie ohne sie."""
    _put_text(stock.db_file, 'Articles', 'UnitPrice')
    monkeypatch.setattr(Database, 'non_numeric_values', _boom)
    resp = get(server_port, '/masterdata/articles')
    assert resp.status == 500 and resp.text == GENERAL_PAGE
    assert capsys.readouterr().err.count(BOOM_TEXT) >= 1


def test_a_form_route_that_fails_answers_with_the_fixed_page(server_port, stock, monkeypatch):
    rows = _put_text(stock.db_file, 'Articles', 'UnitPrice')
    monkeypatch.setattr(handlers, 'handle_add_article', _boom)
    resp = post(server_port, '/masterdata/articles/add', form={'name': 'x'}, csrf=stock.csrf)
    assert resp.status == 500
    _assert_fixed_page(resp.text, [('Articles', 'UnitPrice', rows)], stock.db_file)


def test_a_json_route_that_fails_answers_with_the_fixed_sentence(server_port, stock, monkeypatch):
    _put_text(stock.db_file, 'Invoices', 'SumGross')
    monkeypatch.setattr(handlers, 'handle_update_invoice_status', _boom)
    resp = post_json(server_port, '/invoice/status', {'invoice_id': 1, 'status': 'sent'}, stock.csrf)
    assert resp.status == 500 and resp.headers['Content-Type'].startswith('application/json')
    assert json.loads(resp.text) == {'success': False, 'error': misc.NUMBERS_ERROR_JSON}
    _assert_nothing_leaks(resp.text, stock.db_file)


def test_the_upload_route_that_fails_answers_with_the_fixed_sentence(server_port, stock, monkeypatch):
    monkeypatch.setattr(upload_handler, 'handle_receipt_upload', _boom)
    headers = {'X-CSRF-Token': stock.csrf, 'Content-Type': 'multipart/form-data; boundary=x'}
    without = send(server_port, 'POST', '/receipts/upload', headers, b'--x--')
    assert without.status == 500 and json.loads(without.text) == {'success': False, 'error': GENERAL_TEXT}
    _put_text(stock.db_file, 'Invoices', 'SumGross')
    with_findings = send(server_port, 'POST', '/receipts/upload', headers, b'--x--')
    assert with_findings.status == 500 and json.loads(with_findings.text) == {'success': False, 'error': misc.NUMBERS_ERROR_JSON}


# ── Zweige vor dem allgemeinen try: kein Ende ohne Antwort ────────────────────
MULTIPART = {'Content-Type': 'multipart/form-data; boundary=x'}
RAW = {'Content-Type': 'application/octet-stream'}

#: Die POST-Zweige, die nicht im allgemeinen ``try`` von ``_post_routes`` stehen: Adresse, Kopfzeilen, Body, die Stelle, an der die Ausnahme erzwungen wird
#: (der Handler des Zweigs), und ob die Seite JSON liest (``/wiso/import`` ist ein Formular: eine Seite).
POST_BRANCHES = (
    pytest.param('/invoice/pdf_generate?id={invoice}', {}, b'', (handlers, 'handle_invoice_pdf_generate'), True, id='invoice-pdf-generate'),
    pytest.param('/quote/pdf_generate?id={quote}', {}, b'', (handlers, 'handle_quote_pdf_generate'), True, id='quote-pdf-generate'),
    pytest.param('/upload_receipts', MULTIPART, b'--x--', (upload_handler, 'handle_file_upload'), True, id='upload-receipts'),
    pytest.param('/wiso/import', MULTIPART, b'--x--', (handlers, 'handle_wiso_import'), False, id='wiso-import'),
    pytest.param('/masterdata/contacts/upload-logo', MULTIPART, b'--x--', (handlers, 'handle_logo_upload'), True, id='upload-logo'),
    pytest.param('/wiso/fdb-upload?slot=client', RAW, b'0123456789', (wiso_upload, 'store'), True, id='fdb-upload'),
)


@pytest.mark.parametrize('pattern, headers, body, target, as_json', POST_BRANCHES)
def test_a_post_branch_before_the_general_try_answers_an_unexpected_error(server_port, stock, monkeypatch, capsys, pattern, headers, body, target, as_json):
    address = pattern.format(**_row_ids(stock.db_file))
    monkeypatch.setattr(*target, _boom)
    with KeepAlive(server_port) as conn:
        resp = conn.request('POST', address, {**headers, 'X-CSRF-Token': stock.csrf}, body=body)
        assert resp.status == 500
        if as_json:
            assert resp.headers['Content-Type'].startswith('application/json')
            assert json.loads(resp.text) == {'success': False, 'error': GENERAL_TEXT}
        else:
            assert resp.headers['Content-Type'].startswith('text/html') and resp.text == GENERAL_PAGE
        assert 'geheimer' not in resp.text and 'niemand' not in resp.text and 'Traceback' not in resp.text
        assert conn.get('/about').status == 200                                      # dieselbe Verbindung bleibt benutzbar
    assert BOOM_TEXT in capsys.readouterr().err                                      # der volle Fehler steht im Server-Log


def test_generating_a_document_with_text_in_an_amount_answers_with_the_fixed_sentence(server_port, stock, capsys):
    """Das war der Fall ohne Antwort: ``POST /invoice/pdf_generate`` liest die Rechnung mit Text im Betrag. Jetzt kommt der feste Satz der Bestandsprüfung."""
    invoice = _row_ids(stock.db_file)['invoice']
    rows = _put_text(stock.db_file, 'Invoices', 'SumGross')
    with KeepAlive(server_port) as conn:
        resp = conn.request('POST', f'/invoice/pdf_generate?id={invoice}', {'X-CSRF-Token': stock.csrf}, body=b'')
        assert resp.status == 500 and resp.headers['Content-Type'].startswith('application/json')
        assert json.loads(resp.text) == {'success': False, 'error': misc.NUMBERS_ERROR_JSON}
        _assert_nothing_leaks(resp.text, stock.db_file)
        follow = conn.get('/miscellaneous')                                          # dieselbe Verbindung bleibt benutzbar
        assert follow.status == 200 and _lines(_box(follow.text)) == _expected_lines([('Invoices', 'SumGross', rows)])
    assert 'Traceback' in capsys.readouterr().err                                    # der volle Fehler steht im Server-Log


def test_a_failing_login_answers_with_the_general_page(server_port, monkeypatch, capsys):
    """Die Anmeldung läuft vor dem Öffnen der Datenbank (kein Benutzer, keine Bestandsprüfung): Sie endet bei einer unerwarteten Ausnahme mit der allgemeinen Seite."""
    installation.set_up(auto_login=False)
    monkeypatch.setattr(handlers, 'handle_login', _boom)
    resp = post(server_port, '/login', form={'username': installation.ADMIN, 'password': installation.PASSWORD})
    assert resp.status == 500 and resp.text == GENERAL_PAGE
    assert BOOM_TEXT in capsys.readouterr().err
    assert get(server_port, '/login').status == 200


def _read_to_the_end(port, request):
    """Eine rohe Anfrage senden und alles lesen, bis der Server die Verbindung schließt (ein Server, der sie offen hält, lässt den Test scheitern)."""
    chunks = []
    with socket.create_connection(('127.0.0.1', port), timeout=10) as sock:
        sock.sendall(request)
        while True:
            data = sock.recv(65536)
            if not data:
                return b''.join(chunks)
            chunks.append(data)


def test_after_the_head_of_a_response_is_out_no_second_answer_follows(server_port, stock, monkeypatch, capsys):
    """Wie bei ``_send_backup_download``: Stehen die Köpfe schon draußen, schriebe eine zweite Antwort in den laufenden Body – dann geht nur die Verbindung zu."""
    def answers_and_then_fails(self, db, route):
        self.respond(200, json.dumps({'success': True}), content_type='application/json')
        raise RuntimeError(BOOM_TEXT)

    monkeypatch.setattr(server_app.SimpleWebServer, '_post_generate_document', answers_and_then_fails)
    request = (f'POST /invoice/pdf_generate?id=1 HTTP/1.1\r\nHost: 127.0.0.1:{server_port}\r\nX-CSRF-Token: {stock.csrf}\r\nContent-Length: 0\r\n\r\n').encode()
    data = _read_to_the_end(server_port, request)
    assert data.count(b'HTTP/1.1 ') == 1 and data.startswith(b'HTTP/1.1 200 ') and data.endswith(b'{"success": true}')
    assert BOOM_TEXT in capsys.readouterr().err
    assert get(server_port, '/about').status == 200                                  # der Server antwortet weiter


def test_a_continue_is_not_the_answer_so_a_failure_after_it_still_gets_one(server_port, stock, monkeypatch):
    """``Expect: 100-continue`` (große Uploads mit curl): Der Zwischenstand ``100 Continue`` zählt nicht als Antwort, die 500 danach geht hinaus."""
    monkeypatch.setattr(handlers, 'handle_invoice_pdf_generate', _boom)
    invoice = _row_ids(stock.db_file)['invoice']
    request = (f'POST /invoice/pdf_generate?id={invoice} HTTP/1.1\r\nHost: 127.0.0.1:{server_port}\r\nX-CSRF-Token: {stock.csrf}\r\n'
               'Expect: 100-continue\r\nContent-Length: 0\r\nConnection: close\r\n\r\n').encode()
    data = _read_to_the_end(server_port, request)
    assert data.startswith(b'HTTP/1.1 100 ') and b'HTTP/1.1 500 ' in data
    assert json.loads(data.rsplit(b'\r\n\r\n', 1)[1]) == {'success': False, 'error': GENERAL_TEXT}


# ── Beim Öffnen der Datenbank ────────────────────────────────────────────────
def _accounts(path):
    with contextlib.closing(sqlite3.connect(path)) as con:
        return con.execute('SELECT * FROM Accounts ORDER BY ID').fetchall()


def test_ensure_kasse_exists_leaves_a_cash_account_with_text_alone(tmp_path):
    path = str(tmp_path / 'kasse.db')
    db = Database(db_name=path)
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute("UPDATE Accounts SET IsCash = 'ja' WHERE IsCash = 1")
        con.commit()
    before = _accounts(path)
    assert len(before) == 1 and before[0][1] == 'Kasse' and before[0][6] == 'ja'
    _forget_open(path)
    reopened = Database(db_name=path)                                               # vorher: UNIQUE constraint failed: Accounts.Name
    reopened.ensure_kasse_exists()
    db.ensure_kasse_exists()
    assert _accounts(path) == before                                                # kein zweites Konto, nichts geändert
    assert reopened.non_numeric_values() == [('Accounts', 'IsCash', 1)]


def test_ensure_kasse_exists_leaves_an_account_named_kasse_alone(tmp_path):
    path = str(tmp_path / 'kasse.db')
    db = Database(db_name=path)
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute('UPDATE Accounts SET IsCash = 0 WHERE IsCash = 1')
        con.commit()
    before = _accounts(path)
    _forget_open(path)
    Database(db_name=path)
    db.ensure_kasse_exists()
    assert _accounts(path) == before and len(before) == 1


def test_ensure_kasse_exists_still_creates_the_cash_account_without_one_and_without_the_name(tmp_path):
    path = str(tmp_path / 'kasse.db')
    db = Database(db_name=path)
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute('DELETE FROM Accounts WHERE IsCash = 1')
        con.commit()
    db.ensure_kasse_exists()
    with contextlib.closing(sqlite3.connect(path)) as con:
        assert con.execute('SELECT Name, IsCash, SKRAccount FROM Accounts').fetchall() == [('Kasse', 1, 1600)]


@pytest.fixture
def cannot_open(monkeypatch):
    monkeypatch.setattr(server_app, 'Database', _boom)


def test_an_unexpected_error_when_opening_the_database_is_a_500_with_a_fixed_sentence(server_port, stock, cannot_open, capsys):
    """Der Aufruf von ``_open_db`` steht vor dem ``try`` der Zweige, und ``handle_one_request`` der Standardbibliothek fängt nur ``TimeoutError``: Die Ausnahme
    erreichte ``socketserver``, das den Fehler ins Log schreibt und die Verbindung ohne Antwort schließt."""
    with KeepAlive(server_port) as conn:
        resp = conn.get('/about')
        assert resp.status == 500 and resp.text == server_app.OPEN_FAILED_PAGE and resp.headers['Content-Type'].startswith('text/html')
        assert 'geheimer' not in resp.text and 'niemand' not in resp.text and 'Traceback' not in resp.text
        form = conn.post('/masterdata/articles/add', form={'name': 'x' * 300}, csrf=stock.csrf)
        assert form.status == 500 and form.text == server_app.OPEN_FAILED_PAGE
        assert conn.get('/about').status == 500                                       # der Body war weggelesen: dieselbe Verbindung geht weiter
    err = capsys.readouterr().err
    assert BOOM_TEXT in err and 'Traceback' in err                                    # der volle Fehler steht im Server-Log


@pytest.mark.parametrize('method, route', [('POST', '/invoice/status'), ('POST', '/execute_sql'), ('POST', '/receipts/upload'), ('GET', '/receipts/search?q=x')])
def test_a_json_route_gets_json_when_the_database_cannot_be_opened(server_port, stock, cannot_open, method, route):
    headers = {'X-CSRF-Token': stock.csrf, 'Origin': own_origin(server_port), 'Content-Type': 'application/json'}
    resp = send(server_port, method, route, headers, b'{}' if method == 'POST' else None)
    assert resp.status == 500 and resp.headers['Content-Type'].startswith('application/json'), route
    text = server_app.OPEN_FAILED_TEXT
    assert json.loads(resp.text) == {'success': False, 'ok': False, 'error': text, 'errors': [text]}
    assert 'geheimer' not in resp.text and 'niemand' not in resp.text


# ── Adressen mit einer Query ─────────────────────────────────────────────────
@pytest.mark.parametrize('route, status', [('/', 200), ('/setup', 200), ('/invoice/reminders', 200), ('/skr', 301)])
@pytest.mark.parametrize('query', ['?x=1', '?'])
def test_the_routes_that_compared_the_whole_address_take_a_query(server_port, stock, route, status, query):
    plain = get(server_port, route)
    assert plain.status == status
    with_query = get(server_port, route + query)
    assert with_query.status == status and with_query.body == plain.body
    assert with_query.headers.get('Location') == plain.headers.get('Location')


def test_no_get_branch_compares_the_whole_address_alone():
    """Ein Zweig von ``_dispatch_get``, der ``self.path == '/x'`` ohne ``self.path.startswith('/x?')`` vergliche, antwortete mit einer Query 404 – er vergleicht
    ``route`` (die Adresse ohne Query). Wer die ganze Adresse vergleicht, nimmt ``startswith('/x?')`` dazu."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(server_app.SimpleWebServer._dispatch_get)))
    alone = []
    for branch in (node for node in ast.walk(tree) if isinstance(node, ast.If)):
        exact, prefixes = set(), set()
        for node in ast.walk(branch.test):
            if (isinstance(node, ast.Compare) and ast.unparse(node.left) == 'self.path' and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq)
                    and isinstance(node.comparators[0], ast.Constant)):
                exact.add(node.comparators[0].value)
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'startswith'
                    and ast.unparse(node.func.value) == 'self.path' and node.args and isinstance(node.args[0], ast.Constant)):
                prefixes.add(node.args[0].value)
        alone += sorted(address for address in exact if address + '?' not in prefixes)
    assert alone == [], f'vergleicht die ganze Adresse allein (mit einer Query 404): {alone}'
