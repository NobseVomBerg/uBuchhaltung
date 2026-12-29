# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Jede GET-Seite gibt gespeicherte Werte nur maskiert aus (``docs/regeln/sicherheit.md``, „Ausgabe und Maskierung“).

Je Prozess entsteht EINMAL ein Demo-Bestand (fester Tag 2026-06-15, ``demo_seed``; die eigene Firma versteuert nach der Ist-Versteuerung). Daraus werden
zwei Bestände (``DATASETS``): In beiden trägt jede Spalte mit dem deklarierten Typ TEXT, DATE, DATETIME oder TIME am Ende eine feste Nutzlast, die ein
Skriptende, ein neues Element und das Ende eines Attributs in einfachen und doppelten Anführungszeichen nachbildet (``PAYLOAD``) – bis auf die Spalten in
``KEPT`` (die App vergleicht sie mit festen Werten, mit Nutzlast fiele die Zeile aus den Listen). Im zweiten Bestand (``branches``) bleiben zusätzlich die
Spalten in ``BRANCHES`` unberührt, nach denen eine Seite filtert oder verzweigt (Art, Status, Typ, Modus): Mit Nutzlast in so einer Spalte lässt die Seite
einen Zweig weg, und seine gespeicherten Werte blieben ungeprüft. Jeder Test kopiert die Vorlage seines Bestands in eine eigene Datenwurzel und fragt den
echten Server (Port 0) ab:

* ``test_every_page_shows_stored_values_only_escaped``: jede Seite (``PAGES``) ohne Angaben, mit einem Zeitraum über alle Jahre und mit dem Zeitraum des
  Demo-Monats, dazu die Meldungen der Adresse (``error``, ``err``, ``msg``) mit derselben Nutzlast. Die Antwort ist HTML mit Status 200; sie enthält das
  Element der Nutzlast nicht (``<xq…>``), kein Element trägt ein Attribut, das mit ``data-xq`` beginnt (das Ende eines Attributs, aus dem ein Wert
  ausbrach). Die Meldung nennt Seite und Spalte. Der Aufbau ist heil, und kein Skript steht im Quelltext oder in einem Attribut (``markup_problems``). Dazu die Gegenprobe:
  Was eine Seite zeigen soll (``Page.shows``, je Bestand auch ``Page.shows_all`` und ``Page.shows_branches``), steht maskiert auf ihr – sonst prüfte der
  Durchlauf nichts; eine Seite, die keinen gespeicherten Wert zeigt, sagt warum (``Page.static``) und zeigt wirklich keinen.
  Auf derselben Antwort: Jedes Formular beginnt und endet im selben Element (``torn_forms``) – sonst verliert es seine Felder, sobald ein Skript die Seite
  einsetzt (der Stift in den Stammdaten, ``openEditForm``) –, kein Endtag steht ohne Anfang da, keine ``id`` kommt zweimal vor, und kein Skript steht im
  Quelltext, sondern in einer Datei der App (``markup_problems``).
  ``test_the_check_recognises_raw_values_and_accepts_encoded_ones`` prüft die Prüfung selbst.
* ``test_numbers_a_page_prints_stay_escaped``: Zahlen, die eine Seite ohne Umrechnung ausgibt (Kilometerstände, Kunde und Pause einer Arbeitszeit, Konten
  und Kontakte einer Buchung, Steuersatz, Kontenrahmen, Privatanteil, Artikel). Die Spalte nimmt in SQLite jeden Wert, etwa nach einer Sicherung oder über
  die SQL-Konsole.
* Drei Stellen erreicht der Durchlauf nicht: ``data-date`` der Zeile einer Arbeitszeit (ein Datum mit Nutzlast fände die Seite nie), die Tabelle der
  Lücken im Ergebnis der Lückenprüfung (der Demo-Bestand hat keine Lücke) und der Kasten „Trigger und Sichten, die nicht von der App stammen“ auf *Daten* (das
  Schema legt keinen Trigger und keine Sicht an, der Demo-Bestand also auch keine) – dafür gibt es je einen Test mit einer Nutzlast.
* ``test_json_answers_carry_the_json_type``: Die Antworten der JSON-Routen sind JSON, mit ``nosniff``.
* ``test_every_get_page_is_in_the_sweep``: Jede GET-Route von ``server/app.py`` steht in ``PAGES`` oder mit Grund in ``NOT_HTML`` – eine neue Seite fällt
  hier auf. Der Wächter liest jeden Zweig von ``_dispatch_get`` (``ast``: ``==``, ``in``, ``startswith``); ein Zweig, dessen Adresse er nicht erkennt, macht
  ihn rot (``test_the_route_guard_reads_every_kind_of_branch`` prüft ihn selbst).

Alle Namen und Werte stammen aus den erfundenen Demodaten; der Tag steht fest.
"""
import ast
import contextlib
import datetime
import html
import inspect
import json
import os
import re
import shutil
import sqlite3
import textwrap
import urllib.parse
from types import SimpleNamespace

import pytest

import auth
from demo import seed as demo_seed
import userctx
from receipt_reading import READER_VERSION
from server import app as server_app
from server import pages_trips, pages_worktime
from server.pages import on, script, script_json
from server.pages_login import PageLogin
from server.pages_mobile import PageMobileLogin
from server.pages_setup import PageSetupStart
from tests import installation
from tests.dom_helpers import Dom, markup_problems, torn_forms
from tests.http_client import get, own_origin

TODAY = datetime.date(2026, 6, 15)
PERIOD_ALL = 'from=2020-01-01&to=2027-12-31'
PERIOD_MONTH = 'from=2026-06-01&to=2026-06-30'          # der Monat des Demo-Tags: Monatsansichten zeigen Einträge

#: Die Nutzlast einer Spalte (``n`` = Nummer der Spalte, ``q`` = Meldung der Adresse): ein Skriptende, ein neues Element, dann das Ende
#: eines Attributs in doppelten und in einfachen Anführungszeichen mit je einem neuen Attribut.
PAYLOAD = '</script><xq{n}>" data-xqa{n}="1\' data-xqb{n}=\'1&'
MESSAGES = '&'.join(f'{key}={urllib.parse.quote(PAYLOAD.format(n="q"), safe="")}' for key in ('error', 'err', 'msg'))

#: Spalten, die KEIN Bestand mit der Nutzlast belegt. Die App vergleicht sie mit festen Werten (``bank``/``entry``, ``invoice``/``quote``,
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
    ('BookingTaxDates', 'InputTaxDate'): 'Vorsteuer-Datum: ein Wert, der kein Kalendertag ist, gilt als nicht gesetzt – die Zeile stünde mit Nutzlast in keiner Liste (``input_tax_dates``)',
}

#: Spalten, die nur der Bestand ``branches`` unberührt lässt: Eine Seite filtert oder verzweigt nach ihnen (Art, Status, Typ, Modus …). Mit Nutzlast in
#: so einer Spalte lässt die Seite den Zweig weg – er bliebe ungeprüft, obwohl er gespeicherte Werte ausgibt. Eine Spalte gehört hierher, wenn eine Seite mit
#: ihr unberührt mehr gespeicherte Werte zeigt als mit Nutzlast. Gefunden wird sie, indem man je Spalte einen Bestand baut, in dem nur diese Spalte (und
#: ``KEPT``) unberührt bleibt, und die Gegenprobe jeder Seite vergleicht; dasselbe je Tabelle, damit keine Spalte fehlt, die erst zusammen mit einer anderen
#: wirkt. Jeder Eintrag nennt Seite und Zweig; im Bestand ``all`` tragen diese Spalten die Nutzlast wie jede andere.
BRANCHES = {
    ('Assets', 'DepreciationMethod'): 'Abschreibungsart (linear, degressiv): Das Formular einer Anlage (/assets/edit, /assets/view) wählt sie vor, der Plan richtet sich danach',
    ('Assets', 'Status'): 'Status der Anlage (aktiv, verkauft): Die Anlagenseiten (/assets/edit, /assets/view) teilen die Liste und wählen den Status vor',
    ('Bookings', 'DateBooking'): 'Buchungsdatum: Die Summen- und Saldenliste (/susa) zählt nur Buchungen mit einem echten Kalendertag (``_SUSA_DATE_OK``)',
    ('Bookings', 'SourceGroup'): 'Quellklammer eines Imports: Die Prüfung der Zahlungszuordnungen (/miscellaneous?check_payments=1) behandelt Sätze mit Klammer anders und '
                                 'meldet mit Nutzlast Befunde, die der Bestand nicht hat',
    ('Bookings', 'Status'): 'Marke einer Rechnungszahlung (``invoice_payment``): Der Buchungssatz-Editor (/transactions/edit) zeigt die Sätze einer Zahlung schreibgeschützt',
    ('Contacts', 'VatMethod'): 'Besteuerungsart der eigenen Firma: Die Umsatzsteuer-Voranmeldung (/ustva) zeigt ihre Zahlen nur bei „ist“ (``vat_method``)',
    ('DocumentReadings', 'DocDate'): 'Gelesenes Datum: Die Belegseite (/receipts/edit) zeigt die Zeile „Belegdatum“ nur bei einem gültigen Datum',
    ('DocumentReadings', 'Kind'): 'Gelesene Art des Belegs: Die Belegseite (/receipts/edit) zeigt die Zeile „Art“ nur bei einer bekannten Art',
    ('DocumentReadings', 'Status'): 'Stand der Lesung: Die Belege-Seite (/receipts) zeigt Absender und Währung nur einer Lesung mit Status „ok“',
    ('Invoices', 'Status'): 'Status der Rechnung: Das Mahnwesen (/invoice/reminders), die offenen Rechnungen der Buchungsmaske (/transactions), die Zahlungen in der '
                            'Ansicht einer Rechnung und die Rechnungen eines Kontakts wählen nach dem Status',
    ('NumberRanges', 'Type'): 'Art des Nummernkreises: Die Seite der Nummernkreise (/masterdata/numberranges) gruppiert danach, die Rechnungsliste (/invoice) '
                              'schlägt die nächste Nummer aus dem Kreis der Art „invoice“ vor',
    ('TaxRates', 'Kind'): 'Art des Steuersatzes (Standard, steuerfrei): Die Auswahl der Sätze in Rechnung und Angebot zeigt ihre Bezeichnung, die Seite der '
                          'Steuersätze (/masterdata/taxrates) den Befreiungsgrund nach der Art',
    ('WorkTimes', 'Kind'): 'Art des Eintrags (Arbeit, Urlaub …): Die Handy-Seite (/m/worktime) zeigt Beginn und Ende nur bei „Arbeit“',
}

DATASETS = ('all', 'branches')

#: Spalten der Benutzer-Datenbank (``auth.db``), die ebenfalls die Nutzlast tragen: Die Seite Benutzer zeigt sie. Der Name eines Benutzers bleibt, wie er ist –
#: er ist der Schlüssel und der Ordner seiner Daten.
AUTH_COLUMNS = (('Users', 'CreatedAt'),)

TEXT_TYPES = ('TEXT', '', 'DATE', 'DATETIME', 'TIME')


def _unchanged(dataset):
    """Die Spalten, die der Bestand ``dataset`` ohne Nutzlast lässt."""
    return set(KEPT) | (set(BRANCHES) if dataset == 'branches' else set())


# ── Der Bestand ──────────────────────────────────────────────────────────────
def _text_columns(con):
    """(Tabelle, Spalte) jeder Spalte mit dem deklarierten Typ TEXT/DATE/DATETIME/TIME (auch ohne Typ oder VARCHAR), in fester Reihenfolge."""
    tables = [name for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for table in tables:
        for _cid, column, declared, _notnull, _default, primary in con.execute(f'PRAGMA table_info("{table}")').fetchall():
            kind = (declared or '').upper()
            if not primary and (kind in TEXT_TYPES or kind.startswith('VARCHAR')):
                yield table, column


def _taint(db_file, unchanged):
    """Die Nutzlast an jede Textspalte hängen, die nicht in ``unchanged`` steht (``coalesce``: auch eine leere Spalte trägt sie danach).
    ``{Name des Elements: 'Tabelle.Spalte'}``."""
    tags = {}
    with contextlib.closing(sqlite3.connect(db_file)) as con:
        for table, column in _text_columns(con):
            if (table, column) in unchanged:
                continue
            number = len(tags) + 1
            tags[f'xq{number}'] = f'{table}.{column}'
            con.execute(f'UPDATE "{table}" SET "{column}" = coalesce("{column}", \'\') || ?', (PAYLOAD.format(n=number),))
        con.commit()
    return tags


def _taint_users(auth_file, first_number):
    """Die Nutzlast an die Spalten von ``AUTH_COLUMNS`` hängen; ``{Name des Elements: 'Tabelle.Spalte'}``, ab der Nummer ``first_number``."""
    tags = {}
    with contextlib.closing(sqlite3.connect(auth_file)) as con:
        for table, column in AUTH_COLUMNS:
            number = first_number + len(tags)
            tags[f'xq{number}'] = f'{table}.{column}'
            con.execute(f'UPDATE "{table}" SET "{column}" = coalesce("{column}", \'\') || ?', (PAYLOAD.format(n=number),))
        con.commit()
    return tags


def _seed_empty_tables(db):
    """Die Demodaten lassen drei Tabellen leer, die Seiten ausgeben: die Lesung eines Belegs, die abgelegten Fassungen einer Rechnung und das Vorsteuer-Datum eines Satzes.
    Je Tabelle ein paar Zeilen, auf dem Weg der App (``save_document_reading``) bzw. als Zeile mit den Spalten der Tabelle; das Vorsteuer-Datum bekommen Sätze ohne Steuer (die Seite
    ``/ustva/input-tax`` nennt sie im Abschnitt „Gesetztes Datum an einem Satz, der nicht als Vorsteuer zählt“)."""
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
        untaxed = [row[0] for row in con.execute("SELECT ID FROM Bookings WHERE BookingType = 'entry' AND COALESCE(TaxAmount, 0) = 0 ORDER BY ID LIMIT 3")]
        assert len(untaxed) == 3
        for booking in untaxed:
            con.execute("INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, '2026-06-01')", (booking,))
        con.commit()


def _seed_own_company(db):
    """Die eigene Firma versteuert nach der Ist-Versteuerung: Nur dann zeigt die Umsatzsteuer-Voranmeldung ihre Zahlen (``Database.get_vat_method``)."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        con.execute("UPDATE Contacts SET VatMethod = 'ist' WHERE ContactType = 'own'")
        con.commit()


# Welche Zeilen eine Seite mit einer ID ansteuert: Name -> (SQL, Schlüssel der Zeile). Gewählt werden die erste, eine mittlere und die letzte.
# Gelesen wird im Bestand OHNE Nutzlast (``base``): Die Auswahl darf nach einem Status oder einer Art gehen.
ROW_QUERIES = {
    'invoice': ("SELECT ID FROM Invoices WHERE DocumentType = 'invoice' ORDER BY ID", ('id',)),
    'open_invoice': ("SELECT ID FROM Invoices WHERE DocumentType = 'invoice' AND Status = 'sent' AND AmountDue > 0 ORDER BY ID", ('id',)),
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

# Zeilen, deren Wert selbst in der Adresse steht und deshalb mit der Nutzlast gelesen wird (``template``): das Fahrzeug der Lückenprüfung. Das Jahr
# nimmt die ersten vier Zeichen des Datums – die Nutzlast hängt hinten an.
TAINTED_ROW_QUERIES = {
    'trip_check': ('SELECT DriverID, Vehicle, substr(StartDate, 1, 4) FROM Trips GROUP BY DriverID, Vehicle, substr(StartDate, 1, 4) ORDER BY 1, 3',
                   ('person', 'vehicle', 'year')),
}


ALL_ROWS = ('contact',)                 # eine Zeile je Art: alle Zeilen der Abfrage, nicht nur drei


def _pick(con, name, sql, keys):
    """Die Zeilen der Abfrage als ``{Schlüssel: Wert}``; die Werte stehen in einer Adresse und sind deshalb prozentkodiert."""
    rows = [{key: urllib.parse.quote(str(value), safe='') for key, value in zip(keys, row)} for row in con.execute(sql).fetchall()]
    assert rows, sql
    return rows if name in ALL_ROWS or len(rows) <= 3 else [rows[0], rows[len(rows) // 2], rows[-1]]


@pytest.fixture(scope='module')
def base(tmp_path_factory):
    """Der Bestand ohne Nutzlast, einmal je Prozess. ``rows``: die Zeilen, die die Seiten mit einer ID ansteuern (``ROW_QUERIES``)."""
    root = str(tmp_path_factory.mktemp('sweep') / 'data')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(userctx, 'DATA_ROOT', root)
        patch.setattr(auth, 'AUTH_DB', os.path.join(root, 'auth.db'))
        installation.set_up()
        db = installation.open_db(installation.ADMIN)
        db.load_test_seed_data(include_invoices=False, include_dated=False)
        demo_seed.load_demo_scenario(db, today=TODAY)
        _seed_empty_tables(db)
        _seed_own_company(db)
        db_file = os.path.relpath(db.db_name, root)
        with contextlib.closing(sqlite3.connect(db.db_name)) as con:
            rows = {name: _pick(con, name, sql, keys) for name, (sql, keys) in ROW_QUERIES.items()}
    return SimpleNamespace(root=root, db_file=db_file, rows=rows)


@pytest.fixture(scope='module', params=DATASETS)
def template(request, base, tmp_path_factory):
    """Die Vorlage eines Bestands (``DATASETS``): der Bestand ohne Nutzlast, die Nutzlast in jeder Spalte außer den unberührten. ``tags`` ordnet jedes
    Element der Nutzlast seiner Spalte zu."""
    root = str(tmp_path_factory.mktemp(f'sweep-{request.param}') / 'data')
    shutil.copytree(base.root, root)
    db_file = os.path.join(root, base.db_file)
    tags = _taint(db_file, _unchanged(request.param))
    tags.update(_taint_users(os.path.join(root, 'auth.db'), len(tags) + 1))
    with contextlib.closing(sqlite3.connect(db_file)) as con:
        rows = {**base.rows, **{name: _pick(con, name, sql, keys) for name, (sql, keys) in TAINTED_ROW_QUERIES.items()}}
    return SimpleNamespace(root=root, db_file=base.db_file, tags=tags, rows=rows, dataset=request.param)


@pytest.fixture
def world(template):
    """Die Vorlage in der eigenen Datenwurzel dieses Tests (``_isolated_data_root``); die Installation meldet den Administrator selbst an."""
    shutil.copytree(template.root, userctx.DATA_ROOT)
    installation.forget_config_cache()
    return SimpleNamespace(tags=dict(template.tags), rows=template.rows, db_file=os.path.join(userctx.DATA_ROOT, template.db_file),
                           dataset=template.dataset)


# ── Die Seiten ───────────────────────────────────────────────────────────────
class Page(SimpleNamespace):
    """``pattern``: Adresse, ``{id}``/``{person}`` … aus den Zeilen ``rows`` (``ROW_QUERIES``, ``TAINTED_ROW_QUERIES``). Jede Seite wird ohne Angaben, mit
    beiden Zeiträumen und mit den Meldungen der Adresse abgefragt (``variants``). Die Gegenprobe – ohne sie liefe ein Durchlauf leer: ``shows`` sind die
    Spalten, deren Nutzlast die Seite in beiden Beständen maskiert zeigen muss; ``shows_branches`` die, die sie nur im Bestand ``branches`` zeigt (im anderen
    schaltet die Nutzlast in einer Art- oder Statusspalte den Zweig aus), ``shows_all`` die, die sie nur im Bestand ``all`` zeigt (im anderen fällt der
    Befund weg, der sie nennt); ``static`` der Grund, wenn die Seite keinen gespeicherten Wert zeigt."""

    def __init__(self, pattern, rows=None, shows=(), shows_branches=(), shows_all=(), static=''):
        super().__init__(pattern=pattern, rows=rows, shows=tuple(shows), shows_branches=tuple(shows_branches), shows_all=tuple(shows_all), static=static)

    def route(self):
        return self.pattern.split('?', 1)[0]

    def paths(self, world):
        return [self.pattern.format(**row) for row in world.rows[self.rows]] if self.rows else [self.pattern]

    def variants(self):
        join = '&' if '?' in self.pattern else '?'
        return ['', f'{join}{PERIOD_ALL}&{MESSAGES}', f'{join}{PERIOD_MONTH}&{MESSAGES}']

    def label(self):
        return self.pattern + (f'[{self.rows}]' if self.rows else '')


PAGES = [
    Page('/', shows=('Accounts.Name',)),
    Page('/dashboard', shows=('Accounts.Name',)),
    Page('/m', static='nur Zahlen: Beträge, Prozente und Zähler der Kennzahlen'),
    Page('/m/worktime', shows=('Contacts.DisplayName',), shows_branches=('WorkTimes.StartTime', 'WorkTimes.EndTime')),
    Page('/m/trip', shows=('Trips.Destination', 'Trips.Vehicle')),
    Page('/m/receipt', static='feste Seite: zwei Dateifelder und feste Sätze'),
    Page('/bwa', shows=('ChartOfAccounts.Name',)),
    Page('/euer', shows=('ChartOfAccounts.Name',)),
    Page('/susa', shows=('Accounts.Name',), shows_branches=('ChartOfAccounts.Name',)),
    Page('/liquiditaet', shows=('ChartOfAccounts.Name',)),
    Page('/ustva', shows_branches=('ChartOfAccounts.Name',)),
    Page('/ustva/input-tax?year=2026&month=6&art=monat&alle=1', shows_branches=('ChartOfAccounts.Name', 'Bookings.Text', 'Bookings.DocumentNumber')),
    Page('/about', static='Version, feste Texte, die Tabellennamen des Schemas und Zahlen'),
    Page('/users', shows=('Users.CreatedAt',)),
    Page('/setup', static='das leere Formular der Einrichtung'),
    Page('/masterdata', static='Verweise und die gewählte Ansicht des Dashboards (eine Zahl, die nur eine Option vorwählt)'),
    Page('/miscellaneous', static='ohne die Prüfung der Zahlungszuordnungen nur feste Texte und die Vorgabe des laufenden Jahres'),
    Page('/miscellaneous?check_payments=1', shows_all=('Invoices.InvoiceNumber',), shows_branches=('Bookings.DocumentNumber',)),
    Page('/invoice', shows=('Invoices.BuyerName', 'Invoices.InvoiceNumber'), shows_branches=('NumberRanges.NumberFormat', 'NumberRanges.Prefix', 'TaxRates.Label')),
    Page('/invoice/edit?id={id}', 'invoice', shows=('Invoices.BuyerName', 'InvoiceItems.Description', 'InvoiceCorrections.NewValue'),
         shows_branches=('Bookings.RecipientClient', 'TaxRates.Label')),
    Page('/invoice/view?id={id}', 'invoice', shows=('Invoices.BuyerName', 'InvoiceItems.Description'),
         shows_branches=('Bookings.RecipientClient', 'TaxRates.Label')),
    Page('/invoice/reminders', shows_branches=('Invoices.InvoiceNumber', 'Invoices.InvoiceDate', 'Invoices.PaymentDueDate')),
    Page('/quote', shows=('Invoices.BuyerName', 'Invoices.InvoiceNumber'), shows_branches=('TaxRates.Label',)),
    Page('/quote/edit?id={id}', 'quote', shows=('Invoices.BuyerName', 'InvoiceItems.Description'), shows_branches=('TaxRates.Label',)),
    Page('/masterdata/articles', shows=('Articles.Name', 'Articles.Description')),
    Page('/masterdata/articles/edit?id={id}', 'article', shows=('Articles.Name', 'Articles.Description')),
    Page('/masterdata/contacts', shows=('Contacts.DisplayName', 'Contacts.Email')),
    Page('/masterdata/contacts/new', shows=('Contacts.DisplayName',)),
    Page('/masterdata/contacts/edit?id={id}', 'contact', shows=('Contacts.DisplayName', 'Contacts.Notes', 'ContactAddresses.Street'),
         shows_branches=('Invoices.InvoiceNumber', 'Invoices.InvoiceDate')),
    Page('/masterdata/skr', shows=('ChartOfAccounts.Name', 'ChartOfAccounts.Description')),
    Page('/masterdata/skr/edit?id={id}', 'account', shows=('ChartOfAccounts.Name', 'ChartOfAccounts.Description')),
    Page('/masterdata/skr/copy?id={id}', 'account', shows=('ChartOfAccounts.Name',)),
    Page('/masterdata/bankaccounts', shows=('Accounts.Name', 'Accounts.Owner')),
    Page('/masterdata/bankaccounts/edit?id={id}', 'bank_account', shows=('Accounts.Name', 'Accounts.Owner')),
    Page('/masterdata/numberranges', shows_branches=('NumberRanges.Description', 'NumberRanges.Letter', 'NumberRanges.NumberFormat', 'NumberRanges.Prefix')),
    Page('/masterdata/numberranges/edit?id={id}', 'range', shows=('NumberRanges.Description', 'NumberRanges.Prefix')),
    Page('/masterdata/taxrates', shows=('TaxRates.Label',), shows_branches=('TaxRates.ExemptReason',)),
    Page('/masterdata/taxrates/edit?id={id}', 'rate', shows=('TaxRates.Label',), shows_branches=('TaxRates.ExemptReason',)),
    Page('/receipts', shows=('Documents.Filename', 'Documents.Info'), shows_branches=('DocumentReadings.Currency', 'DocumentReadings.SenderName')),
    Page('/receipts/edit?id={id}', 'receipt', shows=('Documents.Filename', 'Documents.Info', 'DocumentReadings.SenderName')),
    Page('/transactions', shows=('Bookings.RecipientClient', 'Bookings.Text'), shows_branches=('Invoices.InvoiceNumber', 'Invoices.BuyerCompany')),
    Page('/transactions?from_invoice={id}', 'open_invoice', shows=('Bookings.RecipientClient', 'Bookings.Text'),
         shows_branches=('Invoices.InvoiceNumber', 'Invoices.BuyerCompany')),
    Page('/transactions/edit?id={id}', 'bank_with_rows', shows=('Bookings.RecipientClient', 'Bookings.Text')),
    Page('/transactions/edit?id={id}', 'bank_alone', shows=('Bookings.RecipientClient', 'Bookings.Text'),
         shows_branches=('Invoices.InvoiceNumber', 'Invoices.BuyerCompany')),
    Page('/transactions/edit?id={id}', 'entry', shows=('Bookings.RecipientClient', 'Bookings.Text')),
    Page('/transactions/edit?id={id}', 'child', shows=('Bookings.RecipientClient', 'Bookings.Text')),
    Page('/assets', shows=('Assets.Name',)),
    Page('/assets/new', shows=('Assets.Name', 'AssetCategories.Name', 'Contacts.DisplayName', 'Documents.Number')),
    Page('/assets/edit?id={id}', 'asset', shows=('Assets.Name', 'Assets.Notes')),
    Page('/assets/view?id={id}', 'asset', shows=('Assets.Name', 'Assets.Notes')),
    Page('/asset_categories', shows=('AssetCategories.Name',)),
    Page('/asset_categories/edit?id={id}', 'category', shows=('AssetCategories.Name', 'AssetCategories.Notes')),
    Page('/worktime', shows=('WorkTimes.Note', 'WorkTimes.LocationCity')),
    Page('/worktime/edit?id={id}&person={person}', 'worktime', shows=('WorkTimes.Note', 'WorkTimes.PauseText')),
    Page('/trips', shows=('Trips.Destination', 'Trips.Vehicle', 'Trips.Reason')),
    Page('/trips/edit?id={id}&person={person}', 'trip', shows=('Trips.Destination', 'Trips.Vehicle', 'Trips.Reason')),
    Page('/trips?person={person}&check_vehicle={vehicle}&check_year={year}', 'trip_check', shows=('Trips.Vehicle',)),
]

#: Jede GET-Route, die keine HTML-Seite mit gespeicherten Werten ist, mit dem Grund
NOT_HTML = {
    '/backup/download': 'Download einer Sicherung (Datei)',
    '/receipts/file': 'die Datei eines Belegs',
    '/bwa/pdf': 'PDF', '/bwa/csv': 'CSV', '/euer/pdf': 'PDF', '/susa/pdf': 'PDF', '/susa/csv': 'CSV', '/liquiditaet/pdf': 'PDF',
    '/ustva/pdf': 'PDF', '/worktime/pdf': 'PDF', '/worktime/zip': 'ZIP mit PDF',
    '/invoice/xml_download': 'XML-Datei', '/invoice/version_download': 'abgelegte Fassung (Datei)', '/invoice/pdf_download': 'PDF',
    '/quote/pdf_download': 'PDF',
    '/data/logos/': 'Bilddatei', '/seed_data/private/': 'Bilddatei',
    '/buch.css': 'feste Datei', '/mobil.css': 'feste Datei', '/favicon.ico': 'feste Datei', **dict.fromkeys(server_app._SCRIPT_FILES, 'feste Datei'),
    '/manifest.webmanifest': 'feste Datei', '/icon-192.png': 'feste Datei', '/icon-512.png': 'feste Datei',
    '/apple-touch-icon.png': 'feste Datei',
    '/login': 'Anmeldung: feste Seite ohne gespeicherte Werte', '/logout': 'nur POST (405)', '/setup-admin': 'Weiterleitung',
    '/m/': 'Weiterleitung', '/articles': 'Weiterleitung', '/articles/': 'Weiterleitung', '/contacts': 'Weiterleitung',
    '/contacts/': 'Weiterleitung', '/skr': 'Weiterleitung', '/edit_skr': 'Weiterleitung',
}

#: Die GET-Routen, die JSON antworten (Suchen, Vorschläge, AfA-Vorschau, Prüfung eines Kürzels): Adresse mit den Angaben, die eine Antwort mit Treffern
#: ergeben; ``{receipt}``, ``{bank}`` und ``{asset}`` sind Zeilen der Vorlage
JSON_GET = {
    '/receipts/search': '?q=xq',
    '/transactions/search': '?q=xq',
    '/receipts/suggestions': '?id={receipt}',
    '/transactions/receipt-proposal': '?id={bank}&document={receipt}',
    '/transactions/suggest': '?id=0&recipient=xq',
    '/assets/plan': '?asset={asset}&price=20000&date=2026-02-10&years=5&method=degressive&rate=xq',
    '/masterdata/contacts/check-abbreviation': '?value=xq',
}


# ── Was eine Seite roh ausgibt ───────────────────────────────────────────────
RAW_ELEMENT = re.compile(r'<xq([0-9]+|q)[ />]')
SHOWN = re.compile(r'(?:&lt;|\\u003c)xq([0-9]+)(?:&gt;|\\u003e)')


def _column(tags, number):
    return tags.get(f'xq{number}', 'Adresse (error, err, msg)' if number == 'q' else f'xq{number}')


def _raw_findings(text, tags):
    """Was die Seite aus der Nutzlast roh übernommen hat – ``{Spalte: {Art, …}}``: ein Element der Nutzlast im Text oder im Skript (``im Text``,
    ``als Element``) oder ein Attribut, das aus dem Wert ausbrach (``als Attribut``)."""
    found = {}
    for number in RAW_ELEMENT.findall(text):
        found.setdefault(_column(tags, number), set()).add('im Text')
    for tag, attributes in Dom(text).tags:
        if re.fullmatch(r'xq[0-9]+|xqq', tag):
            found.setdefault(_column(tags, tag[2:]), set()).add('als Element')
        for name in attributes:
            broken = re.fullmatch(r'data-xq[ab]([0-9]+|q)', name)
            if broken:
                found.setdefault(_column(tags, broken.group(1)), set()).add(f'als Attribut von <{tag}>')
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
    if MESSAGES not in path:                                                             # der Zeitraum ändert am Aufbau nichts
        found |= {f'{shown_path}: Das Formular {action} endet in einem anderen Element, als es beginnt' for action in torn_forms(response.text)}
        found |= {f'{shown_path}: {problem}' for problem in markup_problems(response.text)}
    return found, _shown_columns(response.text, world.tags)


def test_the_check_recognises_raw_values_and_accepts_encoded_ones():
    """Die Prüfung selbst: Sie findet jede Art von Ausbruch und lässt die Kodierungen der App durch (HTML-Maskierung, ``script_json``, Adresse)."""
    tags = {'xq1': 'T.A'}
    raw = PAYLOAD.format(n=1)
    broken = {
        'Text': f'<p>{raw}</p>',
        'Skript': f'<script>var a = "{raw}";</script>',
        'Attribut': '<td title="x" data-xqa1="1\' data-xqb1=\'1&">',
        'Ereignis': f"""<a data-click='["f", {json.dumps(raw)}]'>x</a>""",
    }
    for name, document in broken.items():
        assert _raw_findings(document, tags).keys() == {'T.A'}, name
    clean = [
        f'<p>{html.escape(raw)}</p>', f'<td title="{html.escape(raw)}" data-x=\'{html.escape(raw)}\'>x</td>',
        f'<script>var a = {script_json(raw)};</script>',
        f'<a {on("click", "appGo", "/x?v=" + urllib.parse.quote(raw, safe=""))}>x</a>', f'<a {on("click", "appDownload", raw)}>x</a>',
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
    assert not problems, 'Die Seite gibt gespeicherte Werte roh aus oder zerreißt ein Formular:\n' + '\n'.join(sorted(problems))
    if page.static:
        assert not shown, f'{page.label()} zeigt gespeicherte Werte ({sorted(shown)}) – statt „static“ gehören sie in „shows“'
    expected = set(page.shows) | set(page.shows_branches if world.dataset == 'branches' else page.shows_all)
    expected &= set(world.tags.values())
    absent = sorted(expected - shown)
    assert not absent, f'{page.label()} zeigt {absent} nicht mehr – der Durchlauf prüft sie dann nicht'


@pytest.mark.parametrize('page', [PageLogin, PageMobileLogin, PageSetupStart], ids=['Anmeldung', 'mobile Anmeldung', 'Ersteinrichtung'])
def test_the_pages_before_the_login_are_built_correctly_too(page):
    assert markup_problems(page()) == [] and torn_forms(page()) == []


@pytest.mark.parametrize('page, problems', [
    ('<div><p>eins<p>zwei</div><ul><li>a<li>b</ul><br><img src="x"><input name="a"/>', []),          # freigestellte Endtags und leere Elemente
    ('<div id="a"></div><script type="application/json" id="b">["</b>", "<i>"]</script>', []),         # in Daten steht kein Aufbau
    ('<b>eins</b></span>', ['</span> ohne Anfang']),
    ('<div><form></div></form>', ['</div> schließt <form> mit', '</form> ohne Anfang']),
    ('<div><b>eins</div>', ['</div> schließt <b> mit']),
    ('<div><p>eins', ['<div> bleibt offen']),
    ('<i id="a"></i><b id="a"></b><input id="a"><hr id="b"/><hr id="b"/>', ['id a steht zweimal da', 'id b steht zweimal da']),
    ('<script src="/js/app.js?v=1.2.3"></script>', []),
    ('<script>var a = 1;</script><script type="module">let b;</script>', ['Skript im Quelltext']),
    ('<script src="/js/gibt_es_nicht.js?v=1.2.3"></script><script src="/receipts/a.js"></script>',
     ['Skript /js/gibt_es_nicht.js?v=1.2.3 gehört nicht zur App', 'Skript /receipts/a.js gehört nicht zur App']),
    ('<b onclick="f()">x</b><a href=" JavaScript:f()">x</a>', ['Skript im Attribut onclick', 'Skript im Attribut href']),
    (f'<b {on("click", "eval", "1")}>x</b>', ['eval steht nicht in events.js']),
    (f'{script("events")}<b {on("click", "reportFile", "pdf")}>x</b><b {on("change", "appGo", "/")}>x</b>{script("app")}', ['reportFile fehlt in den Skripten der Seite']),
    (f'<form {on("submit", "appAsk", "Weg?")}><input name="csrf"></form><form><input name="csrf"></form>', ['Formular mit Rückfrage trägt sein Token selbst']),
], ids=['wohlgeformt', 'Daten', 'Ende-ohne-Anfang', 'Formular-über-Kästen', 'mitgeschlossen', 'offen', 'doppelte-id', 'Datei', 'Skript', 'fremde-Datei',
        'Ereignis-Attribut', 'unbekannte-Funktion', 'fehlende-Funktion', 'eigenes-Token'])
def test_the_check_of_the_markup_finds_what_is_wrong(page, problems):
    assert markup_problems(page) == problems


def test_every_page_has_a_counter_check():
    """Jede Seite nennt, was sie zeigt (``shows``, ``shows_branches``, ``shows_all``) oder warum sie nichts zeigt (``static``) – sonst liefe ihr Durchlauf leer."""
    bare = [page.label() for page in PAGES if not (page.shows or page.shows_branches or page.shows_all or page.static)]
    assert not bare, f'Seiten ohne Gegenprobe: {bare}'


def test_the_columns_the_pages_and_the_datasets_name_exist(base):
    """Jede Spalte in ``KEPT`` und ``BRANCHES`` gibt es im Schema, jede Spalte einer Gegenprobe ist eine Textspalte, die die Nutzlast trägt (nicht in ``KEPT``
    oder ``BRANCHES``) – ein Tippfehler oder eine umbenannte Spalte ließe sonst eine Ausnahme oder eine Gegenprobe ins Leere laufen."""
    with contextlib.closing(sqlite3.connect(os.path.join(base.root, base.db_file))) as con:
        text_columns = set(_text_columns(con))
        tables = [name for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        all_columns = {(table, row[1]) for table in tables for row in con.execute(f'PRAGMA table_info("{table}")')}
    assert not (set(KEPT) | set(BRANCHES)) - all_columns
    assert not set(KEPT) & set(BRANCHES)
    named = {tuple(column.split('.')) for page in PAGES for column in page.shows + page.shows_branches + page.shows_all}
    assert not named - (text_columns | set(AUTH_COLUMNS)), f'keine Textspalte: {sorted(named - text_columns - set(AUTH_COLUMNS))}'
    assert not named & (set(KEPT) | set(BRANCHES)), f'trägt keine Nutzlast: {sorted(named & (set(KEPT) | set(BRANCHES)))}'


# ── Zahlen, die eine Seite ohne Umrechnung ausgibt ───────────────────────────
#: (Name, [(Tabelle, Spalte, Bedingung der Zeilen)], [(Adresse, Zeilen)]). Die Spalte der Zahl trägt in SQLite jeden Wert; die Seite gibt ihn aus. Gefunden mit
#: einer einmaligen Probe: Text in jeder Zahlenspalte, eine nach der anderen, auf jeder Seite von ``PAGES``.
#: Nicht darunter, weil die Seite vorher mit einem Fehler abbricht, statt den Wert auszugeben (die Seite bleibt unberührt): Beträge, Preise, Steuersätze, Kilometer und
#: Zähler, mit denen die Seiten rechnen; der Kontenrahmen auf der Seite eines Kontos und seine Nummer auf der Kopierseite.
NUMBER_CASES = [
    ('trips', [('Trips', 'StartKm', ''), ('Trips', 'EndKm', ''), ('Trips', 'DocumentID', '')],
     [('/trips?person={person}&' + PERIOD_MONTH, 'trip'), ('/trips?person={person}', 'trip'),
      ('/trips/edit?id={id}&person={person}&' + PERIOD_MONTH, 'trip')]),
    ('worktime', [('WorkTimes', 'CustomerID', ''), ('WorkTimes', 'PauseMinutes', "WHERE Kind <> 'work'")],
     [('/worktime?person={person}&' + PERIOD_MONTH, 'worktime'), ('/worktime?person={person}&' + PERIOD_ALL, 'worktime'),
      ('/worktime/edit?id={id}&person={person}&' + PERIOD_MONTH, 'worktime')]),
    ('transactions', [('Bookings', 'TaxRate', "WHERE BookingType = 'entry' AND ParentBooking_ID IS NULL")],
     [('/transactions/edit?id={id}', 'entry')]),
    ('booking links', [('Bookings', 'Account_ID', ''), ('Bookings', 'Contact_ID', '')],
     [('/transactions?' + PERIOD_ALL, None)]),
    ('booking accounts', [('Bookings', 'COA_ID', ''), ('Bookings', 'CounterCOA_ID', '')],
     [('/transactions/edit?id={id}', 'bank_with_rows'), ('/transactions/edit?id={id}', 'bank_alone')]),
    ('chart of accounts', [('ChartOfAccounts', 'Framework', ''), ('ChartOfAccounts', 'PrivateSharePercent', '')],
     [('/masterdata/skr', None), ('/masterdata/skr/copy?id={id}', 'account')]),
    ('chart of accounts, one account', [('ChartOfAccounts', 'PrivateSharePercent', ''), ('ChartOfAccounts', 'AccountNumber', '')],
     [('/masterdata/skr', None), ('/masterdata/skr/edit?id={id}', 'account')]),
    ('articles', [('Articles', 'Active', '')],
     [('/masterdata/articles', None), ('/masterdata/articles/edit?id={id}', 'article')]),
    ('invoice payments', [('InvoicePayments', 'BookingID', '')],
     [('/invoice/edit?id={id}', 'invoice'), ('/invoice/view?id={id}', 'invoice')]),
]


@pytest.mark.parametrize('case', NUMBER_CASES, ids=[case[0] for case in NUMBER_CASES])
def test_numbers_a_page_prints_stay_escaped(world, server_port, case):
    _name, columns, pages = case
    tags = dict(world.tags)
    with contextlib.closing(sqlite3.connect(world.db_file)) as con:
        for number, (table, column, where) in enumerate(columns, start=1000):
            tags[f'xq{number}'] = f'{table}.{column}'
            try:
                con.execute(f'UPDATE "{table}" SET "{column}" = ? {where}', (PAYLOAD.format(n=number),))
            except sqlite3.IntegrityError:                       # die Spalte gehört zu einem eindeutigen Paar: je Zeile eine eigene Nutzlast
                con.rollback()
                con.execute(f'UPDATE "{table}" SET "{column}" = ? || rowid {where}', (PAYLOAD.format(n=number),))
            con.commit()
    world.tags = tags
    problems = set()
    for pattern, rows in pages:
        for row in (world.rows[rows] if rows else [{}]):
            found, _shown = _check(server_port, world, pattern.format(**row))
            problems |= found
    assert not problems, 'Die Seite gibt Zahlen roh aus:\n' + '\n'.join(sorted(problems))


# ── Stellen, die der Durchlauf nicht erreicht ────────────────────────────────
class _LenientDate(datetime.date):
    """Ein Datum, das ``fromisoformat`` an den ersten zehn Zeichen liest: Die Zeile unten trägt hinter dem Kalendertag die Nutzlast."""

    @classmethod
    def fromisoformat(cls, text):
        return super().fromisoformat(text[:10])


def test_the_date_of_a_worktime_row_is_escaped(tmp_db, monkeypatch):
    """``data-date`` der Zeile einer Arbeitszeit. Ein Datum mit Nutzlast erreicht die Zeile über die Datenbank nie: Die Monatsansicht findet einen Eintrag nur
    unter einem Kalendertag, die Ansicht über mehrere Monate liest das Datum als solches. Der Test legt der Ansicht über mehrere Monate die Zeile selbst vor."""
    person = tmp_db.insert_contact(contact_type='employee', entity_type='person', display_name='Erika Probe', first_name='Erika', last_name='Probe')
    entry = tmp_db.insert_worktime(person, '2026-06-10', start_time='08:00', end_time='09:00')
    payload = '2026-06-10' + PAYLOAD.format(n=1)
    rows = [(row[0], row[1], payload, *tuple(row)[3:]) for row in tmp_db.fetch_worktimes(person, '2026-06-01', '2026-07-31')]
    assert len(rows) == 1
    monkeypatch.setattr(tmp_db, 'fetch_worktimes', lambda *args: rows)
    monkeypatch.setattr(pages_worktime, 'datetime', SimpleNamespace(date=_LenientDate))
    page = pages_worktime.PageWorkTimes(tmp_db, person_id=person, date_from='2026-06-01', date_to='2026-07-31')
    (row,) = [attributes for attributes in Dom(page).all('tr') if attributes.get('data-id') == str(entry)]
    assert row['data-date'] == payload                                           # der Wert steht ganz im Attribut
    assert _raw_findings(page, {'xq1': 'WorkTimes.Date'}) == {}


LOGBOOK_VALUES = ('vehicle', 'year', 'date_from', 'date_to', 'prev_date', 'prev_end_km', 'next_date', 'next_start_km', 'next_id', 'next_driver')


def test_the_result_of_the_logbook_check_escapes_every_value():
    """Das Ergebnis der Lückenprüfung, mit einer Nutzlast in jedem Wert, den die Funktion einsetzt. Die Tachostände rechnet die Prüfung aus ganzen Zahlen, der Test
    gibt sie als Text vor: Die Funktion maskiert, was sie bekommt. Der Demo-Bestand hat keine Lücke – der Durchlauf erreicht die Tabelle der Lücken nicht."""
    values = {name: PAYLOAD.format(n=number) for number, name in enumerate(LOGBOOK_VALUES, start=1)}
    tags = {f'xq{number}': name for number, name in enumerate(LOGBOOK_VALUES, start=1)}
    gap = {'prev_date': values['prev_date'], 'prev_end_km': values['prev_end_km'], 'next_date': values['next_date'],
           'next_start_km': values['next_start_km'], 'next_id': values['next_id'], 'next_driver': values['next_driver'], 'diff': 7, 'between': 1}
    check = {'trips': 3, 'total_km': 120, 'without_odometer': 1, 'first_start_km': 10, 'last_end_km': 130, 'gaps_count': 1, 'gaps': [gap]}
    page = pages_trips._logbook_check_result(check, values['vehicle'], values['year'], values['date_from'], values['date_to'], str)
    assert _raw_findings(page, tags) == {}
    assert _shown_columns(page, tags) == {'vehicle', 'year', 'prev_date', 'prev_end_km', 'next_date', 'next_start_km'}      # der Rest steht prozentkodiert in der Adresse
    (link,) = [attributes for attributes in Dom(page).all('a') if attributes.get('href', '').startswith('/trips/edit?')]
    assert '<' not in link['href'] and '"' not in link['href'] and "'" not in link['href']


def test_the_names_of_foreign_triggers_and_views_are_escaped(world, server_port):
    """Der Kasten „Trigger und Sichten, die nicht von der App stammen“ (``/miscellaneous``) nennt Namen, die frei wählbar sind – über die SQL-Konsole oder eine Sicherung:
    Trigger, Sicht und die Tabelle des Triggers tragen hier die Nutzlast (direkt per ``sqlite3`` angelegt). Der Kasten zeigt sie maskiert, und die Prüfung findet nichts Rohes."""
    tags = dict(world.tags)
    quoted = {}
    for number, kind in ((9001, 'trigger'), (9002, 'view'), (9003, 'table')):
        tags[f'xq{number}'] = f'sqlite_master.{kind}'
        quoted[kind] = '"' + PAYLOAD.format(n=number).replace('"', '""') + '"'
    with contextlib.closing(sqlite3.connect(world.db_file)) as con:
        con.execute(f'CREATE TABLE {quoted["table"]} (a)')
        con.execute(f'CREATE TRIGGER {quoted["trigger"]} AFTER INSERT ON {quoted["table"]} BEGIN SELECT 1; END')
        con.execute(f'CREATE VIEW {quoted["view"]} AS SELECT 1 AS x')
        con.commit()
    world.tags = tags
    problems, shown = set(), set()
    for variant in ('', f'?{PERIOD_ALL}&{MESSAGES}', '?check_payments=1'):
        found, columns = _check(server_port, world, '/miscellaneous' + variant)
        problems |= found
        shown |= columns
    assert not problems, 'Die Seite gibt Namen roh aus:\n' + '\n'.join(sorted(problems))
    assert {'sqlite_master.trigger', 'sqlite_master.view', 'sqlite_master.table'} <= shown, f'der Kasten zeigt die Namen nicht: {sorted(shown)}'


# ── JSON ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('route', sorted(JSON_GET))
def test_json_answers_carry_the_json_type(world, server_port, route):
    query = JSON_GET[route].format(receipt=world.rows['receipt'][0]['id'], bank=world.rows['bank_alone'][0]['id'], asset=world.rows['asset'][0]['id'])
    response = get(server_port, route + query, {'Origin': own_origin(server_port)})
    assert response.headers['Content-Type'].startswith('application/json'), (route, response.status, response.headers['Content-Type'])
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    json.loads(response.text)                                        # eine JSON-Antwort, auch wenn Werte mit der Nutzlast darin stehen
    if route in ('/receipts/search', '/transactions/search'):
        assert response.status == 200 and '<xq' in response.text, 'die Suche fand keine Zeile mit der Nutzlast'


# ── Jede Seite ist im Durchlauf ──────────────────────────────────────────────
def _is_address(node):
    """Der Ausdruck ist die angefragte Adresse: ``route``, ``path``, ``self.path`` – auch ohne Angaben (``….split('?', 1)[0]``)."""
    if isinstance(node, ast.Name):
        return node.id in ('route', 'path')
    if isinstance(node, ast.Attribute):
        return node.attr == 'path' and isinstance(node.value, ast.Name) and node.value.id == 'self'
    if isinstance(node, ast.Subscript):
        call = node.value
        return (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == 'split'
                and _is_address(call.func.value))
    return False


def _fixed_strings(node):
    """Die Zeichenketten, die ein Ausdruck aus festen Werten ergibt: eine Zeichenkette, eine Aufzählung (Tuple, Liste, Menge), ein Name oder
    Attribut aus ``server/app.py`` (``_SEARCH_PATHS``, ``pages_mobile.HOME``), eine Summe daraus. Alles andere: ``None``."""
    allowed = (ast.Constant, ast.Tuple, ast.List, ast.Set, ast.Name, ast.Attribute, ast.BinOp, ast.Add, ast.Load)
    if not all(isinstance(child, allowed) for child in ast.walk(node)):
        return None
    try:
        value = eval(compile(ast.Expression(node), '<adresse>', 'eval'), dict(vars(server_app)))
    except Exception:
        return None
    if isinstance(value, str):
        return {value}
    if isinstance(value, (tuple, list, set, frozenset, dict)) and all(isinstance(item, str) for item in value):
        return set(value)
    return None


#: Die Mengen der Aktionen nur per POST (``docs/regeln/sicherheit.md``): Eine GET-Anfrage auf eine dieser Adressen antwortet 405 – das ist keine Seite
POST_ONLY_SETS = ('_ACTION_PATHS', '_GENERATE_PATHS', '_POST_ONLY_JSON_PATHS', '_UPLOAD_PATHS')


def _addresses(test):
    """Die Adressen, mit denen die Bedingung ``test`` die Adresse der Anfrage vergleicht: ``== '/x'``, ``in ('/x', '/y')``, ``in _MENGE``,
    ``.startswith('/x')`` (nicht: ``in`` eine Menge von ``POST_ONLY_SETS``). ``(Adressen, nicht lesbare Vergleiche)``: ein Vergleich, dessen andere
    Seite sich nicht auf feste Werte zurückführen lässt."""
    found, unread = set(), []
    for node in ast.walk(test):
        if isinstance(node, ast.Compare) and _is_address(node.left) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.In)):
            if isinstance(node.comparators[0], ast.Name) and node.comparators[0].id in POST_ONLY_SETS:
                continue
            values = _fixed_strings(node.comparators[0])
            (found.update(values) if values is not None else unread.append(ast.unparse(node)))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'startswith' and _is_address(node.func.value):
            values = _fixed_strings(node.args[0]) if node.args else None
            (found.update(values) if values is not None else unread.append(ast.unparse(node)))
    return found, unread


def _chain(first):
    """Die Zweige einer if/elif-Kette ab ``first`` (ohne das abschließende ``else``)."""
    branches = [first]
    while len(branches[-1].orelse) == 1 and isinstance(branches[-1].orelse[0], ast.If):
        branches.append(branches[-1].orelse[0])
    return branches


def _route_branches(source):
    """``(Adressen aller Zweige, Zweige der längsten if/elif-Kette, nicht lesbare Stellen)`` des Quelltextes ``source``: Die längste Kette ist die
    Verzweigung der GET-Seiten (``_dispatch_get``). Je Zweig der Kette ``(Bedingung als Text, Adressen)``."""
    addresses, unread, longest = set(), [], []
    tree = ast.parse(source)
    branches = [node for node in ast.walk(tree) if isinstance(node, ast.If)]
    elifs = {id(node.orelse[0]) for node in branches if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If)}
    for first in (node for node in branches if id(node) not in elifs):
        chain = [(ast.get_source_segment(source, node.test), *_addresses(node.test)) for node in _chain(first)]
        for _text, found, unreadable in chain:
            addresses |= found
            unread += unreadable
        if len(chain) > len(longest):
            longest = chain
    return addresses, [(text, found) for text, found, _unreadable in longest], unread


def _get_routes():
    """Die GET-Routen aus dem Quelltext von ``server/app.py`` (``_dispatch_get``, ``_auth_routes_get``): jede Adresse, mit der eine Bedingung die Adresse
    vergleicht – ``==``, ``in``, ``startswith`` –, dazu die Adressen der Mengen und Konstanten, auf die sie sich beziehen (``_SEARCH_PATHS``,
    ``_HOME_SCREEN_FILES``, ``pages_mobile.HOME``). ``(Routen, Zweige der Kette von _dispatch_get ohne erkannte Adresse, nicht lesbare Stellen)``."""
    routes, chain, unread = set(), [], []
    for function in (server_app.SimpleWebServer._dispatch_get, server_app.SimpleWebServer._auth_routes_get):
        addresses, longest, unreadable = _route_branches(textwrap.dedent(inspect.getsource(function)))
        routes |= addresses
        unread += unreadable
        if function is server_app.SimpleWebServer._dispatch_get:
            chain = longest
    assert len(chain) > 60, 'die Kette der Zweige von _dispatch_get ließ sich nicht lesen'
    return {route.rstrip('?') for route in routes}, [text for text, found in chain if not found], unread


def test_every_get_page_is_in_the_sweep():
    found, branches_without_address, unread = _get_routes()
    assert len(found) > 60, 'die Routen ließen sich nicht aus server/app.py lesen'
    assert not branches_without_address, f'Ein Zweig von _dispatch_get vergleicht keine Adresse, die der Test lesen kann: {branches_without_address}'
    assert not unread, f'Ein Vergleich der Adresse ließ sich nicht auf feste Werte zurückführen: {unread}'
    swept = {page.route() for page in PAGES} | set(NOT_HTML) | set(JSON_GET)
    assert not found - swept, f'Neue GET-Route: gehört in PAGES (HTML mit gespeicherten Werten) oder mit Grund in NOT_HTML: {sorted(found - swept)}'
    assert not swept - found, f'Eintrag ohne GET-Route in server/app.py: {sorted(swept - found)}'
    assert not {page.route() for page in PAGES} & set(NOT_HTML)


def test_the_route_guard_reads_every_kind_of_branch():
    """Der Wächter selbst: Er liest ``==``, ``in`` (Aufzählung, Menge, Name aus ``server/app.py``), ``startswith`` und Summen mit einer Konstante. Ein Zweig,
    dessen Bedingung er nicht versteht, und ein Vergleich mit einem Wert, den er nicht kennt, fallen auf; die Mengen der Aktionen nur per POST zählen nicht als Seite."""
    source = textwrap.dedent('''
        def handler(self):
            route = self.path.split('?', 1)[0]
            if route in _ACTION_PATHS:
                self._respond_post_only()
            if self.path == "/a" or self.path.startswith("/b?"):
                pass
            elif route.startswith("/c"):
                pass
            elif route in ("/d", "/e"):
                pass
            elif self.path in ("/f",):
                pass
            elif route in _SEARCH_PATHS:
                pass
            elif route == pages_mobile.HOME + "/":
                pass
            elif self.path.split('?', 1)[0] == other_value:
                pass
            elif frobnicate(route):
                pass
            else:
                pass
    ''')
    addresses, chain, unread = _route_branches(source)
    assert addresses == {'/a', '/b?', '/c', '/d', '/e', '/f', '/m/'} | set(server_app._SEARCH_PATHS)
    assert [text for text, found in chain if not found] == ["self.path.split('?', 1)[0] == other_value", 'frobnicate(route)']
    assert unread == ["self.path.split('?', 1)[0] == other_value"]
    assert len(chain) == 8
