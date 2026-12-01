# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Jede GET-Seite gibt gespeicherte Werte nur maskiert aus (``docs/regeln/sicherheit.md``, „Ausgabe und Maskierung“).

Je Prozess entsteht EINMAL ein Demo-Bestand (fester Tag 2026-06-15, ``demo_seed``). Danach trägt jede Spalte mit dem deklarierten Typ
TEXT, DATE, DATETIME oder TIME – bis auf die Schlüssel- und Art-Spalten in ``KEPT`` – am Ende eine feste Nutzlast, die ein Skriptende, ein
neues Element und das Ende eines Attributs in einfachen und doppelten Anführungszeichen nachbildet (``PAYLOAD``). Jeder Test kopiert diese
Vorlage in seine eigene Datenwurzel und fragt den echten Server (Port 0) ab:

* ``test_every_page_shows_stored_values_only_escaped``: jede Seite (``PAGES``) ohne Angaben, mit einem Zeitraum über alle Jahre und mit dem
  Zeitraum des Demo-Monats, dazu die Meldungen der Adresse (``error``, ``err``, ``msg``) mit derselben Nutzlast. Die Antwort ist HTML mit
  Status 200; sie enthält das Element der Nutzlast nicht (``<xq…>``), kein Element trägt ein Attribut, das mit ``data-xq`` beginnt (das Ende
  eines Attributs, aus dem ein Wert ausbrach), und kein Ereignis-Attribut (``onclick`` …) trägt das Element der Nutzlast als Text. Die
  Meldung nennt Seite und Spalte. Dazu die Gegenprobe: Was eine Seite zeigen soll (``Page.shows``), steht maskiert auf ihr – sonst prüfte der
  Durchlauf nichts. ``test_the_check_recognises_raw_values_and_accepts_encoded_ones`` prüft die Prüfung selbst.
* ``test_numbers_a_page_prints_stay_escaped``: Zahlen, die eine Seite ohne Umrechnung ausgibt (Kilometerstände, Kunde und Pause einer
  Arbeitszeit, Steuersatz einer Buchung). Die Spalte nimmt in SQLite jeden Wert, etwa nach einer Sicherung oder über die SQL-Konsole.
* ``test_json_answers_carry_the_json_type``: Die Antworten der JSON-Routen sind JSON, mit ``nosniff``.
* ``test_every_get_page_is_in_the_sweep``: Jede GET-Route von ``server/app.py`` steht in ``PAGES`` oder mit Grund in ``NOT_HTML`` – eine neue
  Seite fällt hier auf.

Alle Namen und Werte stammen aus den erfundenen Demodaten; der Tag steht fest.
"""
import contextlib
import datetime
import html
import inspect
import json
import os
import re
import shutil
import sqlite3
import urllib.parse
from types import SimpleNamespace

import pytest

import auth
import demo_seed
import userctx
from receipt_reading import READER_VERSION
from server import app as server_app
from server import pages_mobile
from server.pages import script_json
from tests import installation
from tests.dom_helpers import Dom
from tests.http_client import get, own_origin

TODAY = datetime.date(2026, 6, 15)
PERIOD_ALL = 'from=2020-01-01&to=2027-12-31'
PERIOD_MONTH = 'from=2026-06-01&to=2026-06-30'          # der Monat des Demo-Tags: Monatsansichten zeigen Einträge

#: Die Nutzlast einer Spalte (``n`` = Nummer der Spalte, ``q`` = Meldung der Adresse): ein Skriptende, ein neues Element, dann das Ende
#: eines Attributs in doppelten und in einfachen Anführungszeichen mit je einem neuen Attribut.
PAYLOAD = '</script><xq{n}>" data-xqa{n}="1\' data-xqb{n}=\'1&'
MESSAGES = '&'.join(f'{key}={urllib.parse.quote(PAYLOAD.format(n="q"), safe="")}' for key in ('error', 'err', 'msg'))

#: Spalten, die der Bestand NICHT mit der Nutzlast belegt. Die App vergleicht sie mit festen Werten (``bank``/``entry``, ``invoice``/``quote``,
#: Kontaktart, Adressart); mit angehängter Nutzlast verschwindet die Zeile aus den Listen, statt sich auszugeben – der Durchlauf prüfte
#: dann weniger statt mehr. Jede Ausnahme nennt ihren Grund; was die Seiten nur anzeigen oder als Rohwert vergleichen, bleibt belegt.
KEPT = {
    ('Bookings', 'BookingType'): 'Art der Zeile: bank oder entry – jede Liste und jede Auswertung sortiert danach',
    ('ContactAddresses', 'AddressType'): 'Art der Adresse: Formular und Listen suchen die Hauptadresse nach diesem Wert',
    ('ContactTypeLinks', 'TypeKey'): 'Rollen eines Kontakts (Kunde, Lieferant …): Auswahlen und Filter gehen danach',
    ('Contacts', 'ContactType'): 'Art des Kontakts (eigene Firma, Kunde, Mitarbeiter …): Listen, Auswahlen und Formulare gehen danach',
    ('Contacts', 'EntityType'): 'Firma oder Person: Listen, Auswahlen und Formulare gehen danach',
    ('Invoices', 'DocumentType'): 'Rechnung oder Angebot: eine Zeile mit anderem Wert steht in keiner der beiden Listen',
    ('WorkTimes', 'Date'): 'ein Datum, das kein Kalendertag ist, fehlt in der Monatsansicht und bricht die Ansicht über mehrere Monate ab '
                           '(offene Aufgabe in docs/aufgaben.md)',
}

TEXT_TYPES = ('TEXT', '', 'DATE', 'DATETIME', 'TIME')


# ── Der Bestand ──────────────────────────────────────────────────────────────
def _text_columns(con):
    """(Tabelle, Spalte) jeder Spalte mit dem deklarierten Typ TEXT/DATE/DATETIME/TIME (auch ohne Typ oder VARCHAR), in fester Reihenfolge."""
    tables = [name for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for table in tables:
        for _cid, column, declared, _notnull, _default, primary in con.execute(f'PRAGMA table_info("{table}")').fetchall():
            kind = (declared or '').upper()
            if not primary and (kind in TEXT_TYPES or kind.startswith('VARCHAR')):
                yield table, column


def _taint(db_file):
    """Die Nutzlast an jede Textspalte hängen (``coalesce``: auch eine leere Spalte trägt sie danach). ``{Name des Elements: 'Tabelle.Spalte'}``."""
    tags = {}
    with contextlib.closing(sqlite3.connect(db_file)) as con:
        for table, column in _text_columns(con):
            if (table, column) in KEPT:
                continue
            number = len(tags) + 1
            tags[f'xq{number}'] = f'{table}.{column}'
            con.execute(f'UPDATE "{table}" SET "{column}" = coalesce("{column}", \'\') || ?', (PAYLOAD.format(n=number),))
        con.commit()
    return tags


def _seed_empty_tables(db):
    """Die Demodaten lassen zwei Tabellen leer, die Seiten ausgeben: die Lesung eines Belegs und die abgelegten Fassungen einer Rechnung.
    Je Tabelle ein paar Zeilen, auf dem Weg der App (``save_document_reading``) bzw. als Zeile mit den Spalten der Tabelle."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        documents = con.execute('SELECT ID, Path FROM Documents ORDER BY ID LIMIT 4').fetchall()
        invoices = [row[0] for row in con.execute("SELECT ID FROM Invoices WHERE DocumentType = 'invoice' ORDER BY ID")]
    for document, path in documents:
        assert db.save_document_reading(document, path, {
            'Status': 'ok', 'Source': 'text', 'ReaderVersion': READER_VERSION, 'ReadAt': '2026-06-01 10:00:00', 'DocDate': '2026-06-01',
            'GrossMinor': 1190000, 'NetMinor': 1000000, 'TaxMinor': 190000, 'TaxRate': 0.19, 'Currency': 'EUR', 'SenderName': 'Absender GmbH',
            'SenderVatId': 'DE123456789', 'InvoiceNumber': 'RE-1', 'Kind': 'invoice', 'Raw': '{"notes": []}', 'Text': 'Rechnungstext'})
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        for invoice in (invoices[0], invoices[-1]):
            con.execute('INSERT INTO InvoiceDocumentVersions (InvoiceID, Version, Kind, RelPath, Sha256, ArchivedAt, Reason) '
                        "VALUES (?, 1, 'pdf', ?, 'abc', '2026-06-01 10:00:00', 'corrected')", (invoice, f'2026/Fassungen/{invoice}/a.pdf'))
        con.commit()


# Welche Zeilen eine Seite mit einer ID ansteuert: Name -> (SQL, Schlüssel der Zeile). Gewählt werden die erste, eine mittlere und die letzte.
ROW_QUERIES = {
    'invoice': ("SELECT ID FROM Invoices WHERE DocumentType = 'invoice' ORDER BY ID", ('id',)),
    'quote': ("SELECT ID FROM Invoices WHERE DocumentType = 'quote' ORDER BY ID", ('id',)),
    'article': ('SELECT ID FROM Articles ORDER BY ID', ('id',)),
    'contact': ('SELECT MIN(ID) FROM Contacts GROUP BY ContactType, EntityType ORDER BY 1', ('id',)),
    'receipt': ('SELECT ID FROM Documents ORDER BY ID', ('id',)),
    'bank_with_rows': ("SELECT b.ID FROM Bookings b WHERE b.BookingType = 'bank' "
                       'AND EXISTS (SELECT 1 FROM Bookings c WHERE c.ParentBooking_ID = b.ID) ORDER BY b.ID', ('id',)),
    'bank_alone': ("SELECT b.ID FROM Bookings b WHERE b.BookingType = 'bank' "
                   'AND NOT EXISTS (SELECT 1 FROM Bookings c WHERE c.ParentBooking_ID = b.ID) ORDER BY b.ID', ('id',)),
    'entry': ("SELECT ID FROM Bookings WHERE BookingType = 'entry' AND ParentBooking_ID IS NULL ORDER BY ID", ('id',)),
    'child': ("SELECT ID FROM Bookings WHERE BookingType = 'entry' AND ParentBooking_ID IS NOT NULL ORDER BY ID", ('id',)),
    'range': ('SELECT ID FROM NumberRanges ORDER BY ID', ('id',)),
    'rate': ('SELECT ID FROM TaxRates ORDER BY ID', ('id',)),
    'asset': ('SELECT ID FROM Assets ORDER BY ID', ('id',)),
    'category': ('SELECT ID FROM AssetCategories ORDER BY ID', ('id',)),
    'worktime': ('SELECT ID, PersonID FROM WorkTimes ORDER BY ID', ('id', 'person')),
    'trip': ('SELECT ID, DriverID FROM Trips ORDER BY ID', ('id', 'person')),
    'account': ('SELECT ID FROM ChartOfAccounts ORDER BY ID', ('id',)),
    'bank_account': ('SELECT ID FROM Accounts ORDER BY ID', ('id',)),
}


ALL_ROWS = ('contact',)                 # eine Zeile je Art: alle Zeilen der Abfrage, nicht nur drei


def _pick(con, name, sql, keys):
    rows = [dict(zip(keys, row)) for row in con.execute(sql).fetchall()]
    assert rows, sql
    return rows if name in ALL_ROWS or len(rows) <= 3 else [rows[0], rows[len(rows) // 2], rows[-1]]


@pytest.fixture(scope='module')
def template(tmp_path_factory):
    """Die Vorlage: der Bestand mit der Nutzlast, einmal je Prozess. ``tags`` ordnet jedes Element der Nutzlast seiner Spalte zu."""
    root = str(tmp_path_factory.mktemp('sweep') / 'data')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(userctx, 'DATA_ROOT', root)
        patch.setattr(auth, 'AUTH_DB', os.path.join(root, 'auth.db'))
        installation.set_up()
        db = installation.open_db(installation.ADMIN)
        db.load_test_seed_data(include_invoices=False, include_dated=False)
        demo_seed.load_demo_scenario(db, today=TODAY)
        _seed_empty_tables(db)
        db_file = os.path.relpath(db.db_name, root)
        tags = _taint(db.db_name)
        with contextlib.closing(sqlite3.connect(db.db_name)) as con:
            rows = {name: _pick(con, name, sql, keys) for name, (sql, keys) in ROW_QUERIES.items()}
    return SimpleNamespace(root=root, db_file=db_file, tags=tags, rows=rows)


@pytest.fixture
def world(template):
    """Die Vorlage in der eigenen Datenwurzel dieses Tests (``_isolated_data_root``); die Installation meldet den Administrator selbst an."""
    shutil.copytree(template.root, userctx.DATA_ROOT)
    installation.forget_config_cache()
    return SimpleNamespace(tags=dict(template.tags), rows=template.rows, db_file=os.path.join(userctx.DATA_ROOT, template.db_file))


# ── Die Seiten ───────────────────────────────────────────────────────────────
class Page(SimpleNamespace):
    """``pattern``: Adresse, ``{id}``/``{person}`` aus den Zeilen ``rows`` (``ROW_QUERIES``); ``plain``: nimmt keine Angaben in der Adresse;
    ``shows``: Spalten, deren Wert die Seite maskiert zeigen muss (die Gegenprobe)."""

    def __init__(self, pattern, rows=None, plain=False, shows=()):
        super().__init__(pattern=pattern, rows=rows, plain=plain, shows=tuple(shows))

    def route(self):
        return self.pattern.split('?', 1)[0]

    def paths(self, world):
        return [self.pattern.format(**row) for row in world.rows[self.rows]] if self.rows else [self.pattern]

    def variants(self):
        if self.plain:
            return ['']
        join = '&' if '?' in self.pattern else '?'
        return ['', f'{join}{PERIOD_ALL}&{MESSAGES}', f'{join}{PERIOD_MONTH}&{MESSAGES}']

    def label(self):
        return self.pattern + (f'[{self.rows}]' if self.rows else '')


PAGES = [
    Page('/', plain=True, shows=('Accounts.Name',)),
    Page('/dashboard', shows=('Accounts.Name',)),
    Page('/m'),
    Page('/m/worktime', shows=('Contacts.DisplayName',)),
    Page('/m/trip', shows=('Trips.Destination', 'Trips.Vehicle')),
    Page('/m/receipt'),
    Page('/bwa', shows=('ChartOfAccounts.Name',)),
    Page('/euer', shows=('ChartOfAccounts.Name',)),
    Page('/susa', shows=('Accounts.Name',)),
    Page('/liquiditaet', shows=('ChartOfAccounts.Name',)),
    Page('/ustva'),
    Page('/about'),
    Page('/users'),
    Page('/setup', plain=True),
    Page('/masterdata'),
    Page('/miscellaneous'),
    Page('/invoice', shows=('Invoices.BuyerName', 'Invoices.InvoiceNumber')),
    Page('/invoice/edit?id={id}', 'invoice', shows=('Invoices.BuyerName', 'InvoiceItems.Description', 'InvoiceCorrections.NewValue')),
    Page('/invoice/view?id={id}', 'invoice', shows=('Invoices.BuyerName', 'InvoiceItems.Description')),
    Page('/invoice/reminders', plain=True),
    Page('/quote', shows=('Invoices.BuyerName', 'Invoices.InvoiceNumber')),
    Page('/quote/edit?id={id}', 'quote', shows=('Invoices.BuyerName', 'InvoiceItems.Description')),
    Page('/masterdata/articles', shows=('Articles.Name', 'Articles.Description')),
    Page('/masterdata/articles/edit?id={id}', 'article', shows=('Articles.Name', 'Articles.Description')),
    Page('/masterdata/contacts', shows=('Contacts.DisplayName', 'Contacts.Email')),
    Page('/masterdata/contacts/new', shows=('Contacts.DisplayName',)),
    Page('/masterdata/contacts/edit?id={id}', 'contact', shows=('Contacts.DisplayName', 'Contacts.Notes', 'ContactAddresses.Street')),
    Page('/masterdata/skr', shows=('ChartOfAccounts.Name', 'ChartOfAccounts.Description')),
    Page('/masterdata/skr/edit?id={id}', 'account', shows=('ChartOfAccounts.Name', 'ChartOfAccounts.Description')),
    Page('/masterdata/skr/copy?id={id}', 'account', shows=('ChartOfAccounts.Name',)),
    Page('/masterdata/bankaccounts', shows=('Accounts.Name', 'Accounts.Owner')),
    Page('/masterdata/bankaccounts/edit?id={id}', 'bank_account', shows=('Accounts.Name', 'Accounts.Owner')),
    Page('/masterdata/numberranges'),
    Page('/masterdata/numberranges/edit?id={id}', 'range', shows=('NumberRanges.Description', 'NumberRanges.Prefix')),
    Page('/masterdata/taxrates', shows=('TaxRates.Label',)),
    Page('/masterdata/taxrates/edit?id={id}', 'rate', shows=('TaxRates.Label',)),
    Page('/receipts', shows=('Documents.Filename', 'Documents.Info')),
    Page('/receipts/edit?id={id}', 'receipt', shows=('Documents.Filename', 'Documents.Info', 'DocumentReadings.SenderName')),
    Page('/transactions', shows=('Bookings.RecipientClient', 'Bookings.Text')),
    Page('/transactions/edit?id={id}', 'bank_with_rows', shows=('Bookings.RecipientClient', 'Bookings.Text')),
    Page('/transactions/edit?id={id}', 'bank_alone', shows=('Bookings.RecipientClient', 'Bookings.Text')),
    Page('/transactions/edit?id={id}', 'entry', shows=('Bookings.RecipientClient', 'Bookings.Text')),
    Page('/transactions/edit?id={id}', 'child', shows=('Bookings.RecipientClient', 'Bookings.Text')),
    Page('/assets', shows=('Assets.Name',)),
    Page('/assets/new'),
    Page('/assets/edit?id={id}', 'asset', shows=('Assets.Name', 'Assets.Notes')),
    Page('/assets/view?id={id}', 'asset', shows=('Assets.Name', 'Assets.Notes')),
    Page('/asset_categories', shows=('AssetCategories.Name',)),
    Page('/asset_categories/edit?id={id}', 'category', shows=('AssetCategories.Name', 'AssetCategories.Notes')),
    Page('/worktime', shows=('WorkTimes.Note', 'WorkTimes.LocationCity')),
    Page('/worktime/edit?id={id}&person={person}', 'worktime', shows=('WorkTimes.Note', 'WorkTimes.PauseText')),
    Page('/trips', shows=('Trips.Destination', 'Trips.Vehicle', 'Trips.Reason')),
    Page('/trips/edit?id={id}&person={person}', 'trip', shows=('Trips.Destination', 'Trips.Vehicle', 'Trips.Reason')),
]

#: Jede GET-Route, die keine HTML-Seite mit gespeicherten Werten ist, mit dem Grund
NOT_HTML = {
    '/backup/download': 'Download einer Sicherung (Datei)',
    '/receipts/file': 'die Datei eines Belegs',
    '/bwa/pdf': 'PDF', '/bwa/csv': 'CSV', '/euer/pdf': 'PDF', '/susa/pdf': 'PDF', '/susa/csv': 'CSV', '/liquiditaet/pdf': 'PDF',
    '/ustva/pdf': 'PDF', '/worktime/pdf': 'PDF',
    '/invoice/xml_download': 'XML-Datei', '/invoice/version_download': 'abgelegte Fassung (Datei)', '/invoice/pdf_download': 'PDF',
    '/quote/pdf_download': 'PDF',
    '/data/logos/': 'Bilddatei', '/seed_data/private/': 'Bilddatei',
    '/buch.css': 'feste Datei', '/mobil.css': 'feste Datei', '/favicon.ico': 'feste Datei',
    '/manifest.webmanifest': 'feste Datei', '/icon-192.png': 'feste Datei', '/icon-512.png': 'feste Datei',
    '/apple-touch-icon.png': 'feste Datei',
    '/login': 'Anmeldung: feste Seite ohne gespeicherte Werte', '/logout': 'nur POST (405)', '/setup-admin': 'Weiterleitung',
    '/m/': 'Weiterleitung', '/articles': 'Weiterleitung', '/articles/': 'Weiterleitung', '/contacts': 'Weiterleitung',
    '/contacts/': 'Weiterleitung', '/skr': 'Weiterleitung', '/edit_skr': 'Weiterleitung',
}

#: Die GET-Routen, die JSON antworten (Suchen, Vorschläge, Prüfung eines Kürzels): Adresse mit den Angaben, die eine Antwort mit Treffern
#: ergeben; ``{receipt}`` und ``{bank}`` sind Zeilen der Vorlage
JSON_GET = {
    '/receipts/search': '?q=xq',
    '/transactions/search': '?q=xq',
    '/receipts/suggestions': '?id={receipt}',
    '/transactions/receipt-proposal': '?id={bank}&document={receipt}',
    '/transactions/suggest': '?id=0&recipient=xq',
    '/masterdata/contacts/check-abbreviation': '?value=xq',
}


# ── Was eine Seite roh ausgibt ───────────────────────────────────────────────
RAW_ELEMENT = re.compile(r'<xq([0-9]+|q)[ />]')
SHOWN = re.compile(r'(?:&lt;|\\u003c)xq([0-9]+)(?:&gt;|\\u003e)')


def _column(tags, number):
    return tags.get(f'xq{number}', 'Adresse (error, err, msg)' if number == 'q' else f'xq{number}')


def _raw_findings(text, tags):
    """Was die Seite aus der Nutzlast roh übernommen hat – ``{Spalte: {Art, …}}``: ein Element der Nutzlast im Text oder im Skript (``im Text``,
    ``als Element``), ein Attribut, das aus dem Wert ausbrach (``als Attribut``), oder ein Element der Nutzlast im Wert eines Ereignis-Attributs
    (``im Skript von onclick``): Der Browser löst dort ein maskiertes Zeichen wieder auf, ein Wert gehört in Adressen und JSON, nicht als Text hinein."""
    found = {}
    for number in RAW_ELEMENT.findall(text):
        found.setdefault(_column(tags, number), set()).add('im Text')
    for tag, attributes in Dom(text).tags:
        if re.fullmatch(r'xq[0-9]+|xqq', tag):
            found.setdefault(_column(tags, tag[2:]), set()).add('als Element')
        for name, value in attributes.items():
            broken = re.fullmatch(r'data-xq[ab]([0-9]+|q)', name)
            if broken:
                found.setdefault(_column(tags, broken.group(1)), set()).add(f'als Attribut von <{tag}>')
            handler = re.search(r'<xq([0-9]+|q)>', value or '') if name.startswith('on') else None
            if handler:
                found.setdefault(_column(tags, handler.group(1)), set()).add(f'im Skript von {name} an <{tag}>')
    return found


def _shown_columns(text, tags):
    """Die Spalten, deren Nutzlast die Seite maskiert zeigt (als Text oder als JSON im Skript)."""
    return {_column(tags, number) for number in SHOWN.findall(text)}


def _check(port, world, path):
    """Eine Anfrage: ({Funde als Text}, gezeigte Spalten). Die Adresse in den Funden endet vor den Meldungen (``error``, ``err``, ``msg``)."""
    response = get(port, path)
    shown_path = path.split('&' + MESSAGES.split('&')[0].split('=')[0] + '=')[0]
    if response.status != 200 or not response.headers['Content-Type'].startswith('text/html'):
        return {f'{shown_path}: Status {response.status}, Typ {response.headers["Content-Type"]}'}, set()
    found = {f'{shown_path}: roh – Spalte {column}: {", ".join(sorted(kinds))}'
             for column, kinds in _raw_findings(response.text, world.tags).items()}
    return found, _shown_columns(response.text, world.tags)


def test_the_check_recognises_raw_values_and_accepts_encoded_ones():
    """Die Prüfung selbst: Sie findet jede Art von Ausbruch und lässt die Kodierungen der App durch (HTML-Maskierung, ``script_json``, Adresse)."""
    tags = {'xq1': 'T.A'}
    raw = PAYLOAD.format(n=1)
    broken = {
        'Text': f'<p>{raw}</p>',
        'Skript': f'<script>var a = "{raw}";</script>',
        'Attribut': '<td title="x" data-xqa1="1\' data-xqb1=\'1&">',
        'Ereignis': f'<a onclick="f(\'{html.escape(raw)}\')">x</a>',
    }
    for name, document in broken.items():
        assert _raw_findings(document, tags).keys() == {'T.A'}, name
    clean = [
        f'<p>{html.escape(raw)}</p>', f'<td title="{html.escape(raw)}" data-x=\'{html.escape(raw)}\'>x</td>',
        f'<script>var a = {script_json(raw)};</script>',
        f'<a onclick="{html.escape("go(" + script_json("/x?v=" + urllib.parse.quote(raw, safe="")) + ")")}">x</a>',
        f'<a onclick="{html.escape("appDownload(" + script_json(raw) + ")")}">x</a>',
    ]
    for document in clean:
        assert _raw_findings(document, tags) == {}, document
    assert _shown_columns(clean[0] + clean[2], tags) == {'T.A'}


@pytest.mark.parametrize('page', PAGES, ids=[page.label() for page in PAGES])
def test_every_page_shows_stored_values_only_escaped(world, server_port, page):
    problems, shown = set(), set()
    for path in page.paths(world):
        for variant in page.variants():
            found, columns = _check(server_port, world, path + variant)
            problems |= found
            shown |= columns
    assert not problems, 'Die Seite gibt gespeicherte Werte roh aus:\n' + '\n'.join(sorted(problems))
    absent = [column for column in page.shows if column not in shown]
    assert not absent, f'{page.label()} zeigt {absent} nicht mehr – der Durchlauf prüft sie dann nicht'


# ── Zahlen, die eine Seite ohne Umrechnung ausgibt ───────────────────────────
#: (Name, [(Tabelle, Spalte, Bedingung der Zeilen)], [(Adresse, Zeilen)]). Die Spalte der Zahl trägt in SQLite jeden Wert; die Seite gibt ihn aus.
#: Nicht darunter, weil die Seite vorher mit einem Fehler abbricht, statt den Wert auszugeben: Kilometer einer Fahrt (Summe), Betrag und Steuerbetrag.
NUMBER_CASES = [
    ('trips', [('Trips', 'StartKm', ''), ('Trips', 'EndKm', ''), ('Trips', 'DocumentID', '')],
     [('/trips?person={person}&' + PERIOD_MONTH, 'trip'), ('/trips?person={person}', 'trip'),
      ('/trips/edit?id={id}&person={person}&' + PERIOD_MONTH, 'trip')]),
    ('worktime', [('WorkTimes', 'CustomerID', ''), ('WorkTimes', 'PauseMinutes', "WHERE Kind <> 'work'")],
     [('/worktime?person={person}&' + PERIOD_MONTH, 'worktime'), ('/worktime?person={person}&' + PERIOD_ALL, 'worktime'),
      ('/worktime/edit?id={id}&person={person}&' + PERIOD_MONTH, 'worktime')]),
    ('transactions', [('Bookings', 'TaxRate', "WHERE BookingType = 'entry' AND ParentBooking_ID IS NULL")],
     [('/transactions/edit?id={id}', 'entry')]),
]


@pytest.mark.parametrize('case', NUMBER_CASES, ids=[case[0] for case in NUMBER_CASES])
def test_numbers_a_page_prints_stay_escaped(world, server_port, case):
    _name, columns, pages = case
    tags = dict(world.tags)
    with contextlib.closing(sqlite3.connect(world.db_file)) as con:
        for number, (table, column, where) in enumerate(columns, start=1000):
            tags[f'xq{number}'] = f'{table}.{column}'
            con.execute(f'UPDATE "{table}" SET "{column}" = ? {where}', (PAYLOAD.format(n=number),))
        con.commit()
    world.tags = tags
    problems = set()
    for pattern, rows in pages:
        for row in world.rows[rows]:
            found, _shown = _check(server_port, world, pattern.format(**row))
            problems |= found
    assert not problems, 'Die Seite gibt Zahlen roh aus:\n' + '\n'.join(sorted(problems))


# ── JSON ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('route', sorted(JSON_GET))
def test_json_answers_carry_the_json_type(world, server_port, route):
    query = JSON_GET[route].format(receipt=world.rows['receipt'][0]['id'], bank=world.rows['bank_alone'][0]['id'])
    response = get(server_port, route + query, {'Origin': own_origin(server_port)})
    assert response.headers['Content-Type'].startswith('application/json'), (route, response.status, response.headers['Content-Type'])
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    json.loads(response.text)                                        # eine JSON-Antwort, auch wenn Werte mit der Nutzlast darin stehen
    if route in ('/receipts/search', '/transactions/search'):
        assert response.status == 200 and '<xq' in response.text, 'die Suche fand keine Zeile mit der Nutzlast'


# ── Jede Seite ist im Durchlauf ──────────────────────────────────────────────
def _get_routes():
    """Die GET-Routen aus dem Quelltext von ``server/app.py`` (``_dispatch_get``, ``_auth_routes_get``): jede Adresse, mit der ein Zweig
    verglichen wird oder beginnt, dazu die Adressen der mobilen Seiten und die Mengen ``_SEARCH_PATHS`` und ``_HOME_SCREEN_FILES``."""
    source = (inspect.getsource(server_app.SimpleWebServer._dispatch_get)
              + inspect.getsource(server_app.SimpleWebServer._auth_routes_get))
    quoted = r'''["'](/[^"']*)["']'''
    found = set(re.findall(r'(?:self\.path|route|path)(?:\.split\(\'\?\', 1\)\[0\])?\s*==\s*' + quoted, source))
    found |= set(re.findall(r'self\.path(?:\.split\(\'\?\', 1\)\[0\])?\.startswith\(' + quoted + r'\)', source))
    for name, slash in re.findall(r'route == pages_mobile\.([A-Z]+)( \+ "/")?', source):
        found.add(getattr(pages_mobile, name) + ('/' if slash else ''))
    assert 'route in _SEARCH_PATHS' in source and 'in _HOME_SCREEN_FILES' in source
    found |= set(server_app._SEARCH_PATHS) | set(server_app._HOME_SCREEN_FILES)
    return {route.rstrip('?') for route in found}


def test_every_get_page_is_in_the_sweep():
    found = _get_routes()
    assert len(found) > 60, 'die Routen ließen sich nicht aus server/app.py lesen'
    swept = {page.route() for page in PAGES} | set(NOT_HTML) | set(JSON_GET)
    assert not found - swept, f'Neue GET-Route: gehört in PAGES (HTML mit gespeicherten Werten) oder mit Grund in NOT_HTML: {sorted(found - swept)}'
    assert not swept - found, f'Eintrag ohne GET-Route in server/app.py: {sorted(swept - found)}'
    assert not {page.route() for page in PAGES} & set(NOT_HTML)
