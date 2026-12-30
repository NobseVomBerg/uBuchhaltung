# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Migration auf 2.17.0 (Schema 2017): zwei Indizes (``db.schema.LOOKUP_INDEXES``) – und worüber die Abfragen der Seiten ihre Zeilen finden.

* Eine frische und eine migrierte Datenbank sind gleich, auch aus jedem älteren Stand. Keine Zeile ändert sich, vor der Umstellung entsteht eine Sicherung, ein Abbruch rollt zurück.
* **Keine Abfrage einer Seite liest je Zeile eine Tabelle ganz, die mit dem Bestand wächst.** Zu jeder Bankbewegung alle Zahlungen durchzugehen, ist bei hundert Bewegungen nicht zu
  merken; bei zehntausend steht die Seite einer Rechnung eine halbe Sekunde. Geprüft wird der Plan von SQLite, keine Zeit.
* Eine Auswertung liest die Buchungen ihres Zeitraums über das Datum, nicht den halben Bestand, und immer in derselben Reihenfolge.

Namen und Beträge sind erfundene Testwerte.
"""
import os
import random
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import version
from db import Database, MigrationBackupError, _CoreMixin
from db.schema import LOOKUP_INDEX_SCHEMA, LOOKUP_INDEXES
from tests import installation
from tests.entry_form_helpers import bank_account, cash_account_id, coa, execute, query
from tests.entry_form_world import (to_state_2000, to_state_2001, to_state_2002, to_state_2003, to_state_2004, to_state_2005, to_state_2006, to_state_2007, to_state_2008,
                                    to_state_2009, to_state_2010, to_state_2011, to_state_2012, to_state_2013, to_state_2014, to_state_2015, to_state_2016, to_state_2017)
from tests.http_client import get
from tests.shortcuts import dashboard

NEW = {name for name, _columns in LOOKUP_INDEXES}
OLDER = [to_state_2015, to_state_2014, to_state_2013, to_state_2012, to_state_2011, to_state_2010, to_state_2009, to_state_2008, to_state_2007, to_state_2006, to_state_2005,
         to_state_2004, to_state_2003, to_state_2002, to_state_2001, to_state_2000, None]
OLDER_IDS = [f'aus-2.{n}.x' for n in range(15, -1, -1)] + ['aus-1.x']


def _reopen(path):
    """Die Datei so öffnen, als wäre das Programm neu gestartet worden."""
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return Database(db_name=path)


def _objects(path):
    """Tabellen, Indizes, Trigger und Sichten im Wortlaut."""
    with closing(sqlite3.connect(path)) as con:
        return {(kind, name): re.sub(r'\s+', ' ', sql or '') for kind, name, sql in con.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}


def _indexes(path):
    return {name for kind, name in _objects(path) if kind == 'index'}


def _backups(path):
    directory = Path(path).parent / 'backup'
    return sorted(directory.iterdir()) if directory.is_dir() else []


def fill(db):
    """Ein kleiner Bestand mit allem, was die Seiten verknüpfen: Bewegungen mit und ohne Satz, eine Anlage mit gebuchter AfA, eine offene und eine bezahlte Rechnung."""
    account = bank_account(db, 'Index-Bank', 1800)
    for day, amount in (('2026-02-03', -119), ('2026-03-04', 238), ('2025-03-04', -50)):
        bank = db.insert_booking(day, amount, account_id=account, booking_type='bank', text='Bewegung', recipient_client='Firma Muster')
        db.insert_booking(day, amount, booking_type='entry', parent_booking_id=bank, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), text='Satz')
    waiting = db.insert_booking('2026-03-05', 119, account_id=account, booking_type='bank', text='Zahlung', recipient_client='Firma Muster')
    asset = db.insert_asset('Regal', '2024-03-10', 1500.0, 13, coa_id=coa(db, 520))
    db.book_depreciation(asset, 2024, coa_id_expense=coa(db, 6220))
    customer = db.insert_contact(contact_type='customer', entity_type='company', company_name='Firma Muster')
    db.insert_contact(contact_type='own', entity_type='company', company_name='Eigene Firma', vat_method='ist')                   # sonst rechnet die Voranmeldung nicht
    invoices = [db.insert_invoice({'invoice_number': number, 'invoice_date': '2026-01-01', 'payment_due_date': '2026-02-01', 'seller_name': 'Eigene Firma', 'seller_company': 'Eigene Firma',
                                   'buyer_name': 'Firma Muster', 'buyer_company': 'Firma Muster', 'customer_id': customer, 'tax_rate': 0.19, 'sum_net': 100, 'tax_amount': 19,
                                   'sum_gross': 119, 'amount_due': 119, 'status': 'sent'}) for number in ('26R001', '26R002')]
    return {'waiting': waiting, 'entry': db.get_child_bookings_for_bank(bank)[0][0], 'asset': asset, 'customer': customer, 'invoice': invoices[1]}


@pytest.fixture
def stock(tmp_path):
    """Ein Bestand im Stand von 2.16.x."""
    path = str(tmp_path / 'buch.db')
    fill(Database(db_name=path))
    to_state_2016(path)
    _CoreMixin._initialized_dbs.discard(os.path.abspath(path))
    return path


# ── Frisch = migriert ────────────────────────────────────────────────────────

def test_the_stock_is_a_2_16_x_database_before_the_migration(stock):
    assert installation.user_version(stock) == 2016 and not NEW & _indexes(stock)


def test_this_program_is_a_2_17_x_program():
    assert LOOKUP_INDEX_SCHEMA == 2017
    assert version.SCHEMA_VERSION >= 2017 and version.SCHEMA_STEP >= 17


@pytest.mark.parametrize('older', [lambda path: None, *OLDER], ids=['aus-2.16.x', *OLDER_IDS])
def test_a_fresh_and_a_migrated_database_are_the_same(stock, tmp_path, older):
    fresh = str(tmp_path / 'fresh.db')
    Database(db_name=fresh)
    if older is not None:
        older(stock)
    else:
        installation.stamp_user_version(stock, 4)
    assert older is None or not NEW & _indexes(stock)                               # auch jeder ältere Stand beginnt ohne sie
    _reopen(stock)

    assert NEW <= _indexes(stock) == _indexes(fresh)
    assert {key: sql for key, sql in _objects(stock).items() if key[0] == 'index'} == {key: sql for key, sql in _objects(fresh).items() if key[0] == 'index'}
    assert installation.user_version(stock) == installation.user_version(fresh) == version.SCHEMA_VERSION


# ── Der Bestand bleibt ───────────────────────────────────────────────────────

def test_no_table_and_no_row_changes(stock):
    before, tables = installation.dump(stock), {key: sql for key, sql in _objects(stock).items() if key[0] != 'index'}
    _reopen(stock)
    to_state_2017(stock)                                                            # ohne die Spalten, die 2.18.0 beim selben Start anhängt (test_address_line_schema_2018.py)
    assert [line for line in installation.dump(stock) if not any(name in str(line) for name in NEW)] == list(before)
    assert {key: sql for key, sql in _objects(stock).items() if key[0] != 'index'} == tables


def test_the_migration_makes_a_backup_first_and_a_second_start_does_nothing(stock):
    before = installation.dump(stock)
    _reopen(stock)
    (backup,) = _backups(stock)
    assert installation.user_version(str(backup)) == 2016 and installation.dump(str(backup)) == before
    after = installation.dump(stock)
    _reopen(stock)
    assert installation.dump(stock) == after and _backups(stock) == [backup]


def test_a_failing_backup_leaves_the_stock_at_2016(stock):
    (Path(stock).parent / 'backup').write_text('ist eine Datei, kein Ordner')
    with pytest.raises(MigrationBackupError):
        _reopen(stock)
    assert installation.user_version(stock) == 2016 and not NEW & _indexes(stock)


def test_an_aborted_migration_takes_the_indexes_back(stock, monkeypatch):
    ensure = Database._ensure_lookup_indexes

    def boom(self, cursor):
        ensure(self, cursor)
        raise RuntimeError('Abbruch mitten in der Umstellung')

    with monkeypatch.context() as patch:
        patch.setattr(Database, '_ensure_lookup_indexes', boom)
        with pytest.raises(RuntimeError, match='Abbruch'):
            _reopen(stock)
    assert installation.user_version(stock) == 2016 and not NEW & _indexes(stock)
    _reopen(stock)
    assert installation.user_version(stock) == version.SCHEMA_VERSION and NEW <= _indexes(stock)


# ── Wofür sie da sind ────────────────────────────────────────────────────────

#: Tabellen, die mit dem Bestand wachsen (nicht dabei: Stammdaten wie Kontenrahmen, Konten, Kontakte und Anlagen)
GROWING = {'Bookings', 'InvoicePayments', 'AssetDepreciations', 'BookingDocuments', 'Documents', 'Invoices', 'InvoiceItems', 'BookingSources', 'BookingExports', 'BookingTaxDates',
           'YearEndBookings', 'BankTransactionDetails', 'DocumentReadings'}
PAGES = ['/', '/invoice', '/invoice/edit?id={invoice}', '/quote', '/transactions', '/transactions/edit?id={waiting}', '/transactions/edit?id={entry}', '/transactions/suggest?id={waiting}',
         '/transactions/search?q=muster', '/receipts', '/masterdata/contacts/edit?id={customer}', '/assets', '/assets/edit?id={asset}', '/miscellaneous', '/bwa', '/euer', '/susa', '/liquiditaet',
         '/ustva', '/ustva/input-tax?year=2026&month=3&art=monat', '/m']


def names_of(sql):
    """Wie die Tabellen in einer Abfrage heißen: ``{Kurzname oder Name: Tabelle}``."""
    return {alias or table: table for table, alias in re.findall(
        r'(?:FROM|JOIN)\s+([A-Z]\w+)(?:\s+(?:AS\s+)?(?!(?:ON|WHERE|JOIN|LEFT|INNER|CROSS|GROUP|ORDER|LIMIT|UNION)\b)(\w+))?', sql)}


def whole_tables_per_row(con, sql, args):
    """Die wachsenden Tabellen, die ``sql`` in einer Unterabfrage je Zeile ganz liest (``CORRELATED`` und darin ein ``SCAN``)."""
    plan = con.execute('EXPLAIN QUERY PLAN ' + sql, args).fetchall()
    above, text, names, found = {row[0]: row[1] for row in plan}, {row[0]: row[3] for row in plan}, names_of(sql), set()
    for node, parent, _unused, detail in plan:
        while parent:
            if 'CORRELATED' in text.get(parent, '') and detail.startswith('SCAN '):
                found.add(names.get(detail.split()[1], detail.split()[1]))
            parent = above.get(parent, 0)
    return found & GROWING


@pytest.fixture
def watched(auto_login, monkeypatch):
    """Jede verschiedene Abfrage der App, mit ihren Werten."""
    seen = {}

    class Cursor(sqlite3.Cursor):
        def execute(self, sql, *args):
            if re.match(r'\s*(SELECT|WITH)\b', sql):
                seen.setdefault(re.sub(r'\b\d+\b', '0', sql), (sql, args[0] if args else ()))
            return super().execute(sql, *args)

    class Connection(sqlite3.Connection):
        def cursor(self, factory=Cursor):
            return super().cursor(factory)

        def execute(self, sql, *args):
            return self.cursor().execute(sql, *args)

    def connect(self):
        conn = sqlite3.connect(self.db_name, factory=Connection)
        conn.execute('PRAGMA foreign_keys = ON')
        return conn

    monkeypatch.setattr(Database, '_get_connection', connect)
    return seen


def test_no_page_reads_a_growing_table_once_per_row(server_port, auto_login, watched):
    db = auto_login.db
    ids = fill(db)
    watched.clear()
    for page in PAGES:
        assert get(server_port, page.format(**ids)).status == 200, page
    assert len(watched) > 100
    with closing(sqlite3.connect(db.db_name)) as con:
        con.create_function('ub_fold', -1, str)                                     # die Suche legt sich diese Funktion auf ihre Verbindung
        found = {sql: tables for sql, args in watched.values() if (tables := whole_tables_per_row(con, sql, args))}
        assert found == {}
        for name in NEW:                                                            # die Gegenprobe: Ohne die Indizes gäbe es solche Abfragen
            con.execute(f'DROP INDEX {name}')
        assert set().union(*(whole_tables_per_row(con, sql, args) for sql, args in watched.values())) == {'InvoicePayments', 'AssetDepreciations'}


def busy_quarter(db):
    """Bewegungen und Sätze aus drei Monaten, durcheinander angelegt: Die Reihenfolge der IDs ist nicht die der Tage. Von jeder Art, die eine Auswertung eigens liest, mehrere im März."""
    rnd, account, cash = random.Random(2017), bank_account(db, 'Volle Bank', 1810), cash_account_id(db)
    for number in range(120):
        day, amount = f'2026-0{rnd.choice((1, 2, 3, 3, 3))}-{rnd.randint(1, 28):02d}', rnd.choice((-1, 1)) * rnd.randint(100, 99_999) / 100
        tax = {'tax_rate': 0.19, 'tax_amount': round(amount * 19 / 119, 2)}

        def entry(debit, credit, **more):
            db.insert_booking(more.pop('day', day), amount, booking_type='entry', coa_id=coa(db, debit), counter_coa_id=coa(db, credit) if credit else None, text='Satz', **{**tax, **more})

        kind = number % 6
        if kind < 2:                                                                # Bewegungen, ohne Satz oder mit bis zu drei; auch mit einem anderen Tag
            bank = db.insert_booking(day, amount, account_id=account, booking_type='bank', text=f'Bewegung {number}')
            for debit in (4400, 6815, 6805)[:number % 4]:
                entry(debit, 1810, parent_booking_id=bank, day=rnd.choice((day, '2026-04-02', '2026-03-31')))
        elif kind == 2:                                                             # bar, mit dem Konto der Kasse
            entry(6815, 1600)
        elif kind == 3:                                                             # bar, nur über die Kasse der Maske
            entry(6815, None, account_id=cash)
        elif kind == 4:                                                             # Anlage gegen Aufwand
            entry(6220, 520)
        else:                                                                       # bewegt kein Geld: steht nur in der Voranmeldung
            entry(6815, 3300)


REPORTS = {
    'EÜR': lambda db: db.get_euer_data('2026-03-01', '2026-03-31'),
    'Dashboard': lambda db: dashboard(db, '2026-03-01', '2026-03-31'),
    'BWA': lambda db: db.get_bwa(2026, 3, 'vorjahr'),
    'Liquidität': lambda db: db.get_liquidity(2026, 3, 'jahr'),
    'Voranmeldung': lambda db: db.get_ustva(2026, 3, 'monat'),
    'Vorsteuer-Datum': lambda db: db.get_input_tax_review(2026, 3, 'monat', True),
}


@pytest.mark.parametrize('report', REPORTS)
def test_a_report_finds_the_bookings_of_its_period_through_the_date(tmp_db, watched, report):
    fill(tmp_db)
    busy_quarter(tmp_db)
    watched.clear()
    REPORTS[report](tmp_db)
    with closing(sqlite3.connect(tmp_db.db_name)) as con:
        plans = {sql: [row[3] for row in con.execute('EXPLAIN QUERY PLAN ' + sql, args)] for sql, args in watched.values() if re.search(r'DateBooking BETWEEN', sql)}
    assert len(plans) >= 3
    for sql, plan in plans.items():
        assert any('idx_bookings_date (DateBooking>? AND DateBooking<?)' in step for step in plan), (sql, plan)
        assert not any(step.endswith('(BookingType=?)') or 'SCAN Bookings' in step for step in plan), (sql, plan)


MARCH = ('2026-03-01', '2026-03-31')
READERS = {
    'EÜR': lambda db, cursor: list(db._euer_entries(cursor, *MARCH).entries.items()),
    'Dashboard': lambda db, cursor: db._dashboard_movements(cursor, *MARCH, db._dashboard_scope(cursor, None)),
    'Voranmeldung': lambda db, cursor: db._ustva_read(cursor, *MARCH).entries,
}


@pytest.mark.parametrize('reader', READERS)
def test_a_report_reads_its_bookings_in_the_same_order_every_time(tmp_db, reader):
    """Die Auswertungen addieren auch ``float``, da hängt das letzte Bit an der Reihenfolge. SQLite dreht hier jede Abfrage um, die keine nennt."""
    fill(tmp_db)
    busy_quarter(tmp_db)
    with closing(tmp_db._get_connection()) as conn:
        expected = READERS[reader](tmp_db, conn.cursor())
        conn.execute('PRAGMA reverse_unordered_selects = ON')
        assert len(expected) > 40 and READERS[reader](tmp_db, conn.cursor()) == expected


def test_deleting_a_movement_recalculates_its_invoices_in_their_order(tmp_db, monkeypatch):
    """Eine Bewegung bezahlt zwei Rechnungen, die spätere wurde zuerst zugeordnet. Über den Index kämen sie in der Folge der Zuordnung."""
    ids = fill(tmp_db)
    invoices = [row[0] for row in query(tmp_db, 'SELECT ID FROM Invoices ORDER BY ID DESC')]
    for invoice in invoices:
        execute(tmp_db, "INSERT INTO InvoicePayments (InvoiceID, BookingID, Amount, PaymentDate) VALUES (?, ?, 595000, '2026-03-05')", (invoice, ids['waiting']))
    seen, after = [], Database._after_payment_removed
    monkeypatch.setattr(Database, '_after_payment_removed', lambda self, conn, invoice_id, *args, **more: seen.append(invoice_id) or after(self, conn, invoice_id, *args, **more))
    tmp_db.delete_transaction(ids['waiting'])
    assert seen == sorted(invoices) and len(seen) == 2


def test_a_group_is_found_through_its_own_index(tmp_db):
    """Ein Index auf (BookingType, DateBooking) nähme SQLite auch hier: Das Zuordnen einer Gruppe läse dann alle Sätze."""
    with closing(tmp_db._get_connection()) as conn:
        (step,) = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN SELECT ID FROM Bookings WHERE BookingType = 'entry' AND SourceGroup = ?", ('G',))]
    assert step == 'SEARCH Bookings USING INDEX idx_bookings_sourcegroup (SourceGroup=?)'
