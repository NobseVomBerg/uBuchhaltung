# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Bestandsprüfung „Zahlenspalten“: Text, wo die App Zahlen erwartet (``Database.non_numeric_values``).

SQLite nimmt in einer Zahlenspalte jeden Wert. Über die Masken der App entsteht dort kein Text, wohl aber über eine zurückgespielte Sicherung oder die
SQL-Konsole; dann rechnet SQL still mit 0, und manche Seiten brechen mit einem allgemeinen Fehler ab. Die Prüfung meldet das und ändert nichts:

* **Die Funktion:** Auf dem unberührten Demo-Bestand (Aufbau und Hilfen wie ``tests/test_output_sweep.py``, dazu der Weg des Demo-Modus selbst) und auf einer frischen
  oder umgestellten Datenbank findet sie nichts. Je Zahlenspalte des Schemas (``NUMBER_COLUMNS``, ein Wächter hält die Liste und die Einteilung in Text- und
  Zahlenspalten gegen das Schema) nennt sie genau diese Spalte mit der richtigen Anzahl, sobald Text darin steht – auch leerer Text (nur Leerzeichen, Tabulator,
  Zeilenumbruch, Wagenrücklauf), der als ``davon_leer`` eigens gezählt wird. NULL zählt nicht.
* **Die Seite *Daten*:** Der Kasten „Werte, die keine Zahlen sind“ steht nur bei Funden (auch im Demo-Modus), nennt Namen und Zahlen und hat keinen Knopf. *Daten*
  und die Seite der SQL-Konsole (*About*) laden mit Text in jeder Zahlenspalte – je Spalte einzeln und in allen zugleich –, sonst käme man nicht zur Berichtigung.
* **Der Fehlerweg:** Bricht eine Seite wegen Text in einer Zahlenspalte ab (``BREAKING_PAGES``: je Spalte eine Seite, gefunden mit einer Probe über alle Seiten von
  ``test_output_sweep.PAGES``; mit Text, leerem Text und Leerzeichen), antwortet der Server mit der festen Seite (500), die Tabelle und Spalte nennt – ohne Wert,
  Traceback und Pfad –, und die Verbindung bleibt benutzbar. Die Prüfung läuft nur auf diesem Fehlerweg; ohne Funde bleibt der allgemeine Fehler, wie er war.
  JSON-Routen bekommen JSON mit allen Schlüsseln, die ihre Seiten lesen – auch aus den inneren allgemeinen Zweigen (SQL-Konsole, Import, Suchen).
* **Beim Öffnen:** Steht in ``Accounts.IsCash`` Text, legt ``ensure_kasse_exists`` keine zweite Kasse an (sonst scheiterte das Öffnen am eindeutigen Namen); eine
  unerwartete Ausnahme beim Öffnen der Datenbank endet als 500 mit festem Satz statt ohne Antwort; ``/receipts/file`` behält seinen eigenen Klartext-Satz.
* **Das Netz (``SimpleWebServer._answer_failures``):** Auch der Türsteher (``auth.db``), das Betreten der Lesesperre, die Anmeldeseiten und die POST-Zweige, die nicht im
  allgemeinen ``try`` von ``_post_routes`` stehen (Dokumente erzeugen, Uploads, Logo, Import der Textexporte), enden bei einer unerwarteten Ausnahme mit der festen
  Antwort. Sind die Köpfe einer Antwort schon hinaus, folgt keine zweite; Köpfe, die nie hinausgingen, werden verworfen. Die Verbindung selbst (Zeitüberschreitung,
  Abbruch, nicht zustellbare Antwort) bleibt Sache von ``handle_one_request``; ein Body, der nie als nächste Anfrage gelten darf, auch.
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
import demo
from demo import seed as demo_seed
import userctx
import version
from db import Database, _CoreMixin
from db.core import NUMBER_TYPES
from server import app as server_app
from server import handlers
from server import pages as server_pages
from server import pages_miscellaneous as misc
from server import receipt_files
from server import upload_handler
from server import wiso_upload
from tests import installation
from tests.document_helpers import post_json
from tests.http_client import KeepAlive, get, own_origin, post, send
from tests.test_output_sweep import PERIOD_ALL, TEXT_TYPES, TODAY, base  # noqa: F401  (base ist eine Fixture: der Demo-Bestand)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRET = 'geheimer-Wert </script><x>'
GENERAL_PAGE = '<h1>Server Fehler</h1><p>Es ist ein interner Fehler aufgetreten. Details stehen im Server-Log.</p>'
GENERAL_TEXT = 'Interner Fehler – Einzelheiten stehen im Server-Log.'
BOOM_TEXT = 'geheimer Interna-Text /home/niemand/buch.db'


def _failure(text):
    """Die JSON-Antwort einer Route auf einen Fehler: alle Schlüssel, die die Seiten lesen (``success``/``error``, ``ok``/``error``, ``errors``)."""
    return {'success': False, 'ok': False, 'error': text, 'errors': [text]}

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
    'Assets.Booking_ID', 'Assets.SalePrice', 'Assets.Parent_ID', 'Assets.DegressiveRateBp',
    'BookingSources.SourceRow',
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
    'YearEndBookings.Year', 'YearEndBookings.ChangedSinceExport',
)

#: Je Spalte eine Seite, die mit Text in dieser Spalte abbricht – gefunden mit einer Probe: Text in die Spalte, danach jede Seite von
#: ``test_output_sweep.PAGES`` abfragen (``{asset}`` … sind Zeilen des Bestands, ``ROW_SQL``). Seiten mit Zeitraum tragen ihn in der Adresse: Der Zeitraum
#: des laufenden Jahres träfe den Demo-Tag nur in diesem Jahr. ``Accounts.IsCash`` steht nicht darunter: Mit Text dort bricht keine Seite mehr ab
#: (``test_text_in_iscash_does_not_break_opening_the_database``). ``NumberRanges.CurrentNumber`` ebenso: Die Seite der Nummernkreise zeigt den Wert, damit er sich
#: dort berichtigen lässt (``test_number_ranges.test_the_page_shows_a_receipt_range_whose_counter_is_no_whole_number``).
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


def _insert_row(con, table):
    """Eine Zeile mit den Vorgaben der Tabelle; Pflichtspalten ohne Vorgabe bekommen leeren Text oder eine fortlaufende Zahl (sie tragen mitunter eine Eindeutigkeit)."""
    count = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    required = [(name, (declared or '').upper()) for _cid, name, declared, notnull, default, primary in con.execute(f'PRAGMA table_info("{table}")')
                if notnull and default is None and not primary]
    if not required:
        con.execute(f'INSERT INTO "{table}" DEFAULT VALUES')
        return
    names = ', '.join(f'"{name}"' for name, _kind in required)
    values = [('' if _is_text(kind) else count + 1) for _name, kind in required]
    con.execute(f'INSERT INTO "{table}" ({names}) VALUES ({", ".join("?" for _ in values)})', values)


def _put_text(path, table, column):
    """Text in jede Zeile der Spalte: ``'<SECRET> <rowid>'``, je Zeile ein anderer Wert (auch eine eindeutige Spalte nimmt ihn). Eine leere Tabelle bekommt
    vorher eine Zeile. Gibt die Zahl der Zeilen der Tabelle zurück – so viele Funde sind zu erwarten. Geschrieben wird am Programm vorbei, wie über die SQL-Konsole."""
    with contextlib.closing(sqlite3.connect(path)) as con:
        if con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] == 0:
            _insert_row(con, table)
        con.execute(f'UPDATE "{table}" SET "{column}" = ? || rowid', (SECRET + ' ',))
        con.commit()
        return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


BLANK_VALUES = ('', ' \t\n\r ')                          # leer nach dem Entfernen von Leerzeichen, Tabulator, Zeilenumbruch und Wagenrücklauf


def _put_blank(path, table, column, nullable):
    """Leeren Text in je eine Zeile (``BLANK_VALUES``: je Zeile ein anderer Wert, eine eindeutige Spalte nimmt sie) und – wo die Spalte NULL nimmt – NULL in
    eine weitere. Gibt die Zahl der leeren Texte zurück."""
    values = [*BLANK_VALUES, *([None] if nullable else [])]
    with contextlib.closing(sqlite3.connect(path)) as con:
        while con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] < len(values):
            _insert_row(con, table)
        rowids = [row[0] for row in con.execute(f'SELECT rowid FROM "{table}" ORDER BY rowid LIMIT {len(values)}')]
        for rowid, value in zip(rowids, values):
            con.execute(f'UPDATE "{table}" SET "{column}" = ? WHERE rowid = ?', (value, rowid))
        con.commit()
    return len(BLANK_VALUES)


def _put_blank_everywhere(path, table, column, value):
    """Dieselbe leere Zeichenkette in jede Zeile der Spalte; trägt die Spalte eine Eindeutigkeit mit (UNIQUE), bekommt jede Zeile eine andere Zahl von
    Leerzeichen dahinter – auch das bleibt leerer Text. Gibt die Zahl der Zeilen zurück."""
    with contextlib.closing(sqlite3.connect(path)) as con:
        try:
            con.execute(f'UPDATE "{table}" SET "{column}" = ?', (value,))
        except sqlite3.IntegrityError:
            con.rollback()
            for number, (rowid,) in enumerate(con.execute(f'SELECT rowid FROM "{table}" ORDER BY rowid').fetchall()):
                con.execute(f'UPDATE "{table}" SET "{column}" = ? WHERE rowid = ?', (value + ' ' * number, rowid))
        con.commit()
        return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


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
    return [html.escape(misc.numbers_line(table, column, count, blank)) for table, column, count, blank in findings]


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


def test_the_demo_mode_seeding_leaves_no_finding(monkeypatch):
    """Der Demo-Modus füllt seinen Bestand selbst (``demo.prepare``: Testdaten ohne Rechnungen, dazu das Szenario): Auch danach – mit dem leeren Text als Fund –
    steht in keiner Zahlenspalte etwas, das keine Zahl ist. Der Tag steht fest (der des Sweep-Tests)."""
    real = demo_seed.load_demo_scenario
    monkeypatch.setattr(demo_seed, 'load_demo_scenario', lambda db: real(db, today=TODAY))
    monkeypatch.setenv(demo.ENV_VAR, '1')
    assert demo.prepare(log=lambda *args: None) == demo.SEEDED
    userctx.set_user(demo.USERNAME)
    try:
        assert Database().non_numeric_values() == []
    finally:
        userctx.clear()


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
    assert db.non_numeric_values() == [(table, name, rows, 0)]


@pytest.mark.parametrize('column', NUMBER_COLUMNS)
def test_empty_text_is_a_finding_with_its_own_count_and_null_is_none(base, tmp_path, column):
    """Leerer Text lässt dieselben Seiten scheitern wie anderer Text: Er zählt als Fund und ist zugleich als ``davon_leer`` genannt. NULL zählt nicht."""
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    table, name = column.split('.')
    blanks = _put_blank(path, table, name, nullable=not _schema(path)[(table, name)][1])
    assert db.non_numeric_values() == [(table, name, blanks, blanks)]


@pytest.mark.parametrize('value, blank', [
    pytest.param('', 1, id='leer'), pytest.param(' ', 1, id='Leerzeichen'), pytest.param('\t', 1, id='Tabulator'),
    pytest.param('\n', 1, id='Zeilenumbruch'), pytest.param('\r', 1, id='Wagenruecklauf'), pytest.param(' \t\r\n ', 1, id='gemischt'),
    pytest.param('\u00a0', 0, id='geschuetztes-Leerzeichen'), pytest.param('\x0b', 0, id='vertikaler-Tabulator'), pytest.param('a', 0, id='Buchstabe'),
    pytest.param(b'', 0, id='leerer-Blob'), pytest.param(b' ', 0, id='Blob')])
def test_what_counts_as_empty_text(base, tmp_path, value, blank):
    """Leer ist, was nach dem Entfernen von Leerzeichen, Tabulator, Zeilenumbruch und Wagenrücklauf nichts mehr enthält – jeder andere Wert (auch ein
    geschütztes Leerzeichen oder ein Blob) ist ein Fund ohne den Zusatz."""
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute('UPDATE Bookings SET Amount = ? WHERE rowid = (SELECT MIN(rowid) FROM Bookings)', (value,))
        con.commit()
    assert db.non_numeric_values() == [('Bookings', 'Amount', 1, blank)]


def test_empty_text_is_counted_with_other_text_and_the_line_names_both(base, tmp_path):
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    with contextlib.closing(sqlite3.connect(path)) as con:
        for rowid, value in zip([row[0] for row in con.execute('SELECT rowid FROM Bookings ORDER BY rowid LIMIT 3').fetchall()], ['', ' ', 'Text']):
            con.execute('UPDATE Bookings SET Amount = ? WHERE rowid = ?', (value, rowid))
        con.commit()
    assert db.non_numeric_values() == [('Bookings', 'Amount', 3, 2)]
    assert misc.numbers_line('Bookings', 'Amount', 3, 2) == 'Tabelle Bookings, Spalte Amount: 3 Zeilen, davon 2 mit leerem Text'
    assert misc.numbers_line('Bookings', 'Amount', 1, 1) == 'Tabelle Bookings, Spalte Amount: 1 Zeile, davon 1 mit leerem Text'
    assert misc.numbers_line('Bookings', 'Amount', 3) == 'Tabelle Bookings, Spalte Amount: 3 Zeilen'


def test_a_blob_is_a_finding_and_a_number_stored_as_text_is_not(base, tmp_path):
    """Ein ``blob`` zählt wie Text. Text, der eine Zahl ist (``'12'``, ``'1.5'``), wandelt SQLite beim Speichern in eine Zahl um – davon bleibt nichts übrig."""
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute('UPDATE Bookings SET Amount = x\'00ff\' WHERE rowid IN (SELECT rowid FROM Bookings ORDER BY rowid LIMIT 3)')
        con.execute("UPDATE Articles SET UnitPrice = '12', TaxRate = '1.5'")
        con.commit()
        assert con.execute("SELECT COUNT(*) FROM Articles WHERE typeof(UnitPrice) = 'integer' AND typeof(TaxRate) = 'real'").fetchone()[0] == 50
    assert db.non_numeric_values() == [('Bookings', 'Amount', 3, 0)]


def test_the_findings_are_sorted_by_table_and_column(base, tmp_path):
    path = _copy_of_the_stock(base, tmp_path)
    db = Database(db_name=path)
    for column in ('Trips.DistanceKm', 'Assets.SalePrice', 'Articles.UnitPrice', 'Assets.PurchasePrice', 'Articles.Active'):
        _put_text(path, *column.split('.'))
    found = db.non_numeric_values()
    assert [(table, column) for table, column, _count, _blank in found] == [
        ('Articles', 'Active'), ('Articles', 'UnitPrice'), ('Assets', 'PurchasePrice'), ('Assets', 'SalePrice'), ('Trips', 'DistanceKm')]


def test_a_table_that_cannot_be_read_is_left_out_and_the_others_are_checked(base, tmp_path, monkeypatch, capsys):
    """Lässt sich eine Tabelle nicht lesen (etwa eine virtuelle Tabelle, deren Modul fehlt), bleibt sie außen vor – die Funde der anderen gehen nicht verloren. Der
    Server-Log nennt sie mit Namen und Art des Fehlers; in einer Antwort steht davon nichts."""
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
    assert db.non_numeric_values() == [('Articles', 'UnitPrice', articles, 0)]
    logged = capsys.readouterr().out
    assert "'Invoices'" in logged and 'OperationalError' in logged and 'WARNUNG' in logged
    box = misc._numbers_box(db)
    assert 'Invoices' not in box and 'OperationalError' not in box and 'fts5' not in box and 'Articles' in box        # nichts davon in einer Antwort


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
    assert db.non_numeric_values() == [('Invoices', 'SumGross', rows, 0)]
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
    assert db.non_numeric_values() == [(name, 'Spalte "x"; DROP TABLE Bookings', 1, 0)]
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
    assert _lines(box) == _expected_lines([('Articles', 'UnitPrice', rows['Articles.UnitPrice'], 0), ('Trips', 'DistanceKm', rows['Trips.DistanceKm'], 0)])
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
    assert findings == [('<b>Tab</b>', "<i onclick='x'>Spalte</i>", 1, 0)]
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
    _loads(server_port, [(table, name, rows, 0)])


def test_data_and_the_sql_console_load_with_text_in_every_column_at_once(server_port, stock):
    for column in NUMBER_COLUMNS:
        _put_text(stock.db_file, *column.split('.'))
    _forget_open(stock.db_file)
    findings = Database(db_name=stock.db_file).non_numeric_values()
    assert [f'{table}.{name}' for table, name, _count, _blank in findings] == sorted(NUMBER_COLUMNS)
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
        _assert_fixed_page(resp.text, [(table, name, rows, 0)], stock.db_file)
        assert 'Traceback' in capsys.readouterr().err                                # der volle Fehler steht im Server-Log
        follow = conn.get('/miscellaneous')                                          # dieselbe Verbindung bleibt benutzbar
        assert follow.status == 200 and _lines(_box(follow.text)) == _expected_lines([(table, name, rows, 0)])


@pytest.mark.parametrize('value', ['', ' '], ids=['leer', 'Leerzeichen'])
@pytest.mark.parametrize('column, pattern', BREAKING_PAGES, ids=[column for column, _pattern in BREAKING_PAGES])
def test_a_page_that_breaks_on_empty_text_answers_with_the_fixed_page(server_port, stock, capsys, column, pattern, value):
    """Leerer Text lässt dieselben Seiten scheitern wie anderer Text. Scheitert die Seite, ist die Antwort die feste Seite mit dieser Spalte – nie der allgemeine
    Fehler –, und die Fundzeile nennt, wie viele Zeilen leer sind. Bricht sie nicht ab, steht die Spalte trotzdem im Kasten."""
    table, name = column.split('.')
    ids = _row_ids(stock.db_file)
    rows = _put_blank_everywhere(stock.db_file, table, name, value)
    finding = [(table, name, rows, rows)]
    with KeepAlive(server_port) as conn:
        resp = conn.get(pattern.format(**ids))
        assert resp.status in (200, 500), resp.status
        if resp.status == 500:
            assert resp.text != GENERAL_PAGE, 'der allgemeine Fehler statt der festen Seite'
            _assert_fixed_page(resp.text, finding, stock.db_file)
            assert f'{rows} {"Zeile" if rows == 1 else "Zeilen"}, davon {rows} mit leerem Text' in resp.text
            assert 'Traceback' in capsys.readouterr().err
        follow = conn.get('/miscellaneous')                                          # dieselbe Verbindung bleibt benutzbar
        assert follow.status == 200 and _lines(_box(follow.text)) == _expected_lines(finding)


def test_empty_text_in_an_amount_breaks_the_page_and_the_fixed_page_names_it(server_port, stock):
    """Der Fall, der ohne den leeren Text unbemerkt blieb: ``''`` in einem Betrag lässt die Liste der Rechnungen abbrechen – mit der festen Seite statt des
    allgemeinen Fehlers."""
    rows = _put_blank_everywhere(stock.db_file, 'Invoices', 'SumNet', '')
    resp = get(server_port, '/invoice?' + PERIOD_ALL)
    assert resp.status == 500 and resp.text != GENERAL_PAGE
    _assert_fixed_page(resp.text, [('Invoices', 'SumNet', rows, rows)], stock.db_file)
    assert f'Tabelle Invoices, Spalte SumNet: {rows} Zeilen, davon {rows} mit leerem Text' in resp.text


def test_a_mobile_page_that_breaks_gets_the_same_page_without_a_stylesheet(server_port, stock):
    """Die feste Seite gilt für jede Adresse: Unter ``/m`` laden die Seiten nur ``mobil.css``, die feste Seite lädt keines."""
    rows = _put_text(stock.db_file, 'Bookings', 'Amount')
    resp = get(server_port, '/m')
    assert resp.status == 500
    _assert_fixed_page(resp.text, [('Bookings', 'Amount', rows, 0)], stock.db_file)


def test_text_in_iscash_does_not_break_opening_the_database(server_port, stock):
    """``Accounts.IsCash``: Mit Text dort fand die Zählung der Kassen keine, das Anlegen einer neuen scheiterte am eindeutigen Namen, und die Datenbank ließ
    sich nicht mehr öffnen (jede Anfrage endete ohne Antwort). Jetzt öffnet sie, und keine Seite bricht ab – der Kasten nennt die Spalte."""
    rows = _put_text(stock.db_file, 'Accounts', 'IsCash')
    _forget_open(stock.db_file)                                                     # wie nach einem Neustart des Servers
    with KeepAlive(server_port) as conn:
        resp = conn.get('/miscellaneous')
        assert resp.status == 200 and _lines(_box(resp.text)) == _expected_lines([('Accounts', 'IsCash', rows, 0)])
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
    assert json_route.status == 500 and json.loads(json_route.text) == _failure(GENERAL_TEXT)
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


@pytest.mark.parametrize('with_findings', [False, True], ids=['ohne-Funde', 'mit-Funden'])
@pytest.mark.parametrize('method, route, target', [
    pytest.param('POST', '/execute_sql', (handlers, 'handle_execute_sql'), id='SQL-Konsole'),
    pytest.param('POST', '/confirm_transactions', (handlers, 'handle_confirm_import'), id='Import-bestaetigen'),
    pytest.param('GET', '/receipts/search?q=x', (handlers, 'handle_receipt_search'), id='Suche-Belege'),
    pytest.param('GET', '/transactions/search?q=x', (handlers, 'handle_booking_search'), id='Suche-Buchungen')])
def test_the_general_branches_answer_a_json_route_with_json(server_port, stock, monkeypatch, method, route, target, with_findings):
    """Die inneren allgemeinen Zweige von GET und Formular-POST antworten auf Routen, deren Seiten JSON lesen, mit JSON und allen Schlüsseln, die die Seiten
    lesen (die SQL-Konsole liest ``errors``, der Import ``ok``/``error``) – ohne Funde mit dem allgemeinen Satz, mit Funden mit dem der Bestandsprüfung."""
    if with_findings:
        _put_text(stock.db_file, 'Invoices', 'SumGross')
    monkeypatch.setattr(*target, _boom)
    if method == 'GET':
        resp = get(server_port, route)
    else:
        resp = post(server_port, route, form={'sql_commands': 'SELECT 1'}, csrf=stock.csrf)
    assert resp.status == 500 and resp.headers['Content-Type'].startswith('application/json'), route
    assert json.loads(resp.text) == _failure(misc.NUMBERS_ERROR_JSON if with_findings else GENERAL_TEXT)
    assert 'geheimer' not in resp.text and 'niemand' not in resp.text


def test_a_form_route_that_fails_answers_with_the_fixed_page(server_port, stock, monkeypatch):
    rows = _put_text(stock.db_file, 'Articles', 'UnitPrice')
    monkeypatch.setattr(handlers, 'handle_add_article', _boom)
    resp = post(server_port, '/masterdata/articles/add', form={'name': 'x'}, csrf=stock.csrf)
    assert resp.status == 500
    _assert_fixed_page(resp.text, [('Articles', 'UnitPrice', rows, 0)], stock.db_file)


def test_a_json_route_that_fails_answers_with_the_fixed_sentence(server_port, stock, monkeypatch):
    _put_text(stock.db_file, 'Invoices', 'SumGross')
    monkeypatch.setattr(handlers, 'handle_update_invoice_status', _boom)
    resp = post_json(server_port, '/invoice/status', {'invoice_id': 1, 'status': 'sent'}, stock.csrf)
    assert resp.status == 500 and resp.headers['Content-Type'].startswith('application/json')
    assert json.loads(resp.text) == _failure(misc.NUMBERS_ERROR_JSON)
    _assert_nothing_leaks(resp.text, stock.db_file)


def test_the_upload_route_that_fails_answers_with_the_fixed_sentence(server_port, stock, monkeypatch):
    monkeypatch.setattr(upload_handler, 'handle_receipt_upload', _boom)
    headers = {'X-CSRF-Token': stock.csrf, 'Content-Type': 'multipart/form-data; boundary=x'}
    without = send(server_port, 'POST', '/receipts/upload', headers, b'--x--')
    assert without.status == 500 and json.loads(without.text) == _failure(GENERAL_TEXT)
    _put_text(stock.db_file, 'Invoices', 'SumGross')
    with_findings = send(server_port, 'POST', '/receipts/upload', headers, b'--x--')
    assert with_findings.status == 500 and json.loads(with_findings.text) == _failure(misc.NUMBERS_ERROR_JSON)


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
            assert json.loads(resp.text) == _failure(GENERAL_TEXT)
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
        assert json.loads(resp.text) == _failure(misc.NUMBERS_ERROR_JSON)
        _assert_nothing_leaks(resp.text, stock.db_file)
        follow = conn.get('/miscellaneous')                                          # dieselbe Verbindung bleibt benutzbar
        assert follow.status == 200 and _lines(_box(follow.text)) == _expected_lines([('Invoices', 'SumGross', rows, 0)])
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
    """Eine rohe Anfrage senden und alles lesen, bis der Server die Verbindung schließt (ein Server, der sie offen hält, lässt den Test scheitern). Schließt er
    mit ungelesenen Bytes der Anfrage, setzt das Betriebssystem die Verbindung zurück: Das ist auch ein Ende."""
    chunks = []
    with socket.create_connection(('127.0.0.1', port), timeout=10) as sock:
        sock.sendall(request)
        while True:
            try:
                data = sock.recv(65536)
            except ConnectionResetError:
                return b''.join(chunks)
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
    assert json.loads(data.rsplit(b'\r\n\r\n', 1)[1]) == _failure(GENERAL_TEXT)


def _raw_post(port, path, csrf, body, content_type='multipart/form-data; boundary=x', close=True):
    """Eine rohe POST-Anfrage (Köpfe und Body als Bytes); ``close``: ``Connection: close`` mitschicken."""
    return (f'POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-CSRF-Token: {csrf}\r\nContent-Type: {content_type}\r\n'
            f'Content-Length: {len(body)}\r\n{"Connection: close" + chr(13) + chr(10) if close else ""}\r\n').encode() + body


def test_a_failure_between_two_answers_does_not_inherit_the_state_of_the_first(server_port, stock, monkeypatch):
    """``_head_sent`` und ``_interim`` gelten für EINE Anfrage (``handle_one_request`` setzt sie zurück): Auf einer Keep-Alive-Verbindung folgt auf eine 200 eine
    scheiternde Anfrage – sie bekommt ihre 500 und nicht Schweigen – und danach wieder eine 200."""
    monkeypatch.setattr(upload_handler, 'handle_file_upload', _boom)
    with KeepAlive(server_port) as conn:
        assert conn.get('/about').status == 200
        failed = conn.request('POST', '/upload_receipts', {**MULTIPART, 'X-CSRF-Token': stock.csrf}, body=b'--x--')
        assert failed.status == 500 and json.loads(failed.text) == _failure(GENERAL_TEXT)
        assert conn.get('/about').status == 200


@pytest.mark.parametrize('error', [TimeoutError, ConnectionResetError], ids=['Zeitueberschreitung', 'Verbindung-zurueckgesetzt'])
def test_a_timeout_or_a_reset_in_a_post_branch_is_not_answered(server_port, stock, monkeypatch, error):
    """Was die Verbindung selbst betrifft, beantwortet das Netz nie: ``handle_one_request`` schließt sie (``tests/test_connection_timeout.py`` hält dasselbe für
    den echten Zeitablauf fest). Der Server antwortet danach weiter."""
    def lost_connection(*args, **kwargs):
        raise error('Verbindung')
    monkeypatch.setattr(upload_handler, 'handle_file_upload', lost_connection)
    assert _read_to_the_end(server_port, _raw_post(server_port, '/upload_receipts', stock.csrf, b'--x--')) == b''
    assert get(server_port, '/about').status == 200


def test_nothing_is_answered_after_a_failed_send_and_the_check_does_not_run(server_port, stock, monkeypatch):
    """Ließ sich eine Antwort nicht zustellen (``wfile.failed``), gibt es nichts mehr zu senden: keine 500, und auch die Bestandsprüfung läuft nicht (sie
    diente nur der Antwort)."""
    calls = []
    real = Database.non_numeric_values
    monkeypatch.setattr(Database, 'non_numeric_values', lambda self: calls.append(1) or real(self))

    def fails_after_a_lost_write(request_handler, db):
        request_handler.wfile.failed = True                                           # der Client ist weg: ein Schreibversuch scheiterte
        raise RuntimeError(BOOM_TEXT)
    monkeypatch.setattr(upload_handler, 'handle_file_upload', fails_after_a_lost_write)
    assert _read_to_the_end(server_port, _raw_post(server_port, '/upload_receipts', stock.csrf, b'--x--')) == b''
    assert calls == []
    assert get(server_port, '/about').status == 200


def test_a_head_that_never_went_out_is_dropped_before_the_error_answer(server_port, stock, monkeypatch):
    """Köpfe im Puffer, die nie hinausgingen (eine Ausnahme zwischen ``send_response`` und ``end_headers``), gehören nicht vor die 500: Auf der Leitung steht
    genau eine Antwort mit genau einem Cache-Control."""
    def half_an_answer(self, invoice_id, kind, content_type, disposition='attachment', doc_type='invoice'):
        self.send_response(200)
        self.send_header('X-Halb', '1')
        self.send_header('Cache-Control', 'public, max-age=3600')
        raise RuntimeError(BOOM_TEXT)

    monkeypatch.setattr(server_app.SimpleWebServer, '_send_invoice_document', half_an_answer)
    invoice = _row_ids(stock.db_file)['invoice']
    request = f'GET /invoice/pdf_download?id={invoice} HTTP/1.1\r\nHost: 127.0.0.1:{server_port}\r\nConnection: close\r\n\r\n'.encode()
    data = _read_to_the_end(server_port, request)
    head, body = data.split(b'\r\n\r\n', 1)
    assert data.count(b'HTTP/1.1 ') == 1 and head.startswith(b'HTTP/1.1 500 ')
    assert b'X-Halb' not in head
    assert [value.strip() for value in re.findall(rb'(?im)^cache-control: (.*)$', head)] == [b'no-cache']
    assert body.decode() == GENERAL_PAGE


# ── Türsteher und Sperre im Netz ─────────────────────────────────────────────
def _unreadable_auth(*args, **kwargs):
    raise sqlite3.OperationalError('unable to open database file')


@pytest.mark.parametrize('method, route', [('GET', '/about'), ('POST', '/masterdata/articles/add'), ('POST', '/invoice/status'), ('GET', '/receipts/search?q=x')],
                         ids=['GET-Seite', 'POST-Formular', 'POST-JSON', 'GET-JSON'])
def test_a_failing_auth_database_in_the_gate_answers_with_the_fixed_sentence(server_port, stock, monkeypatch, capsys, method, route):
    """Der Türsteher liest ``auth.db`` (Administrator, Sitzung). Scheitert das, endet die Anfrage – GET wie POST, Seite wie JSON-Route – mit der festen Antwort
    statt ohne; die Verbindung bleibt benutzbar."""
    headers = {'X-CSRF-Token': stock.csrf, 'Origin': own_origin(server_port)}
    with KeepAlive(server_port) as conn:
        with monkeypatch.context() as patch:
            patch.setattr(auth, 'admin_exists', _unreadable_auth)
            resp = conn.get(route, headers) if method == 'GET' else conn.request('POST', route, headers, body=b'name=x')
        assert resp.status == 500
        if route.split('?')[0] in server_app._JSON_ANSWER_ROUTES:
            assert resp.headers['Content-Type'].startswith('application/json') and json.loads(resp.text) == _failure(GENERAL_TEXT)
        else:
            assert resp.headers['Content-Type'].startswith('text/html') and resp.text == GENERAL_PAGE
        assert 'unable to open' not in resp.text and 'Traceback' not in resp.text
        assert conn.get('/about').status == 200                                       # dieselbe Verbindung bleibt benutzbar
    assert 'unable to open database file' in capsys.readouterr().err                  # der volle Fehler steht im Server-Log


def test_a_failure_when_the_lock_of_the_data_folder_is_entered_answers_with_the_fixed_sentence(server_port, stock, monkeypatch, capsys):
    """Das Betreten der Lesesperre (``_run_locked``) braucht den Ordner des Benutzers: Scheitert das, endet die Anfrage mit der festen Antwort statt ohne – die
    503 während einer Wiederherstellung bleibt, wie sie ist (``tests/test_dirlock.py``)."""
    with KeepAlive(server_port) as conn:
        with monkeypatch.context() as patch:
            patch.setattr(userctx, 'user_data_dir', _boom)
            page = conn.get('/about')
            form = conn.request('POST', '/masterdata/articles/add', {'X-CSRF-Token': stock.csrf}, body=b'name=x')
        assert page.status == 500 and page.text == GENERAL_PAGE
        assert form.status == 500 and form.text == GENERAL_PAGE
        assert conn.get('/about').status == 200
    assert capsys.readouterr().err.count(BOOM_TEXT) >= 2


def test_a_failing_login_page_answers_with_the_general_page(server_port, monkeypatch, capsys):
    """Die Anmeldeseite (``_auth_routes_get``) läuft wie die POST-Anmeldung im Netz."""
    installation.set_up(auto_login=False)
    with monkeypatch.context() as patch:
        patch.setattr(server_app, 'PageLogin', _boom)
        resp = get(server_port, '/login')
    assert resp.status == 500 and resp.text == GENERAL_PAGE
    assert BOOM_TEXT in capsys.readouterr().err
    assert get(server_port, '/login').status == 200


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
    assert reopened.non_numeric_values() == [('Accounts', 'IsCash', 1, 0)]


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


def test_the_body_of_a_request_whose_database_cannot_be_opened_is_never_read_as_the_next_request(server_port, stock, cannot_open):
    """Eine Anfrage, die an der Datenbank scheitert, hat ihren Body nicht gelesen: Er darf nie als nächste Anfrage gelten. Das trägt ``_settle_body`` nach der
    Antwort – es liest den Rest weg (bis ``MAX_DRAIN_BODY``) oder schließt die Verbindung; ``_drain_body`` in ``_open_db`` ändert daran nichts, es liest den
    Body nur schon vor der Antwort weg. Hier steckt eine ganze Anfrage im Body."""
    embedded = b'GET /eingebettete-anfrage HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n'
    first = _raw_post(server_port, '/masterdata/articles/add', stock.csrf, embedded + b'x' * 300, 'application/x-www-form-urlencoded', close=False)
    second = f'GET /about HTTP/1.1\r\nHost: 127.0.0.1:{server_port}\r\nConnection: close\r\n\r\n'.encode()
    data = _read_to_the_end(server_port, first + second)
    assert re.findall(rb'HTTP/1\.1 (\d{3})', data) == [b'500', b'500']                  # die Anfrage selbst und das GET danach – die eingebettete Anfrage lief nie


def test_the_answer_to_an_oversized_body_of_a_failed_open_already_says_close(server_port, stock, cannot_open):
    """Was ``_drain_body`` in ``_open_db`` bewirkt: Ein Body über ``MAX_DRAIN_BODY`` wird nicht weggelesen, und die Antwort trägt schon ``Connection: close`` –
    ohne den Aufruf schlösse der Server die Verbindung erst danach (``_settle_body``), ohne es zu sagen."""
    head = (f'POST /masterdata/articles/add HTTP/1.1\r\nHost: 127.0.0.1:{server_port}\r\nContent-Type: application/x-www-form-urlencoded\r\n'
            f'Content-Length: {3 * server_app.MAX_DRAIN_BODY}\r\n\r\n').encode()
    data = _read_to_the_end(server_port, head)                                       # der Body wird nie gesendet: Der Server darf nicht auf ihn warten
    answer_head, body = data.split(b'\r\n\r\n', 1)
    assert answer_head.startswith(b'HTTP/1.1 500 ') and b'connection: close' in answer_head.lower()
    assert body.decode() == server_app.OPEN_FAILED_PAGE


def test_the_file_of_a_receipt_keeps_its_own_sentence_when_the_database_cannot_be_opened(server_port, stock, cannot_open):
    """``/receipts/file`` hat seinen eigenen Fehlerweg (Klartext, ``receipt_files.OPEN_FAILED``): Die allgemeine Antwort von ``_open_db`` gilt dort nicht."""
    resp = get(server_port, '/receipts/file?id=1')
    assert resp.status == 500 and resp.headers['Content-Type'].startswith('text/plain') and resp.text == receipt_files.OPEN_FAILED


@pytest.mark.parametrize('method, route', [('POST', '/invoice/status'), ('POST', '/execute_sql'), ('POST', '/receipts/upload'), ('GET', '/receipts/search?q=x')])
def test_a_json_route_gets_json_when_the_database_cannot_be_opened(server_port, stock, cannot_open, method, route):
    headers = {'X-CSRF-Token': stock.csrf, 'Origin': own_origin(server_port), 'Content-Type': 'application/json'}
    resp = send(server_port, method, route, headers, b'{}' if method == 'POST' else None)
    assert resp.status == 500 and resp.headers['Content-Type'].startswith('application/json'), route
    text = server_app.OPEN_FAILED_TEXT
    assert json.loads(resp.text) == _failure(text)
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
