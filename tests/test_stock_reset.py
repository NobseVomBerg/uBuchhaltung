# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Bestand leeren (``POST /data/reset``; ``db/reset.py``, ``server/stock_reset.py``, Kasten auf der Seite *Daten*).

Gedacht für die Anfangszeit: **Alles geht, nur die Einrichtung bleibt.**

* Geleert: alle Zeilen in ``Bookings`` samt Zusatzzeilen, Zahlungszuordnungen, Anlagen samt AfA-Plan, Rechnungen und Angebote samt
  Positionen, Protokoll und Fassungen, Belege samt Lesungen, Arbeitszeiten, Fahrten, alle Kontakte außer der eigenen Firma bzw. Person;
  die Zähler aller Nummernkreise auf 0.
* Bleibt: eigene Firma samt DATEV-Nummern und Logo, Zahlungskonten, Kontenrahmen, Kategorien, Artikel, Anlagenkategorien,
  Steuerschlüssel, Steuersätze, Einstellungen, die Nummernkreise selbst; IDs zählen weiter.
* Jede Tabelle der Datenbank ist zugeordnet (eine neue Tabelle lässt den Test scheitern, bis sie eingeordnet ist).
* Dateien erst nach dem Commit und nur, was in der Sicherung steht: erst die Dateien der gelöschten Zeilen über die Prüfstellen, dann
  alles Übrige im Datenordner (Kontoauszüge, Fassungen, Altbestand, Zwischenablage …); es bleiben die Datenbank samt Begleitdateien,
  ``logos/`` und was die Sicherung nie anfasst (``backup/``, ``users/``, ``tests/``, ``upload_tmp/``).
* Ablauf: vorher eine Vollsicherung (scheitert sie, wird nichts gelöscht), Sperre wie beim Wiederherstellen, nur der angemeldete
  Benutzer, nur Administratoren, nie im Demo-Modus, Bestätigungswort, GET 405.
* Danach läuft der Import aus der WISO-Datenbank ohne die Rückfrage für einen vorhandenen Bestand.

Alle Namen, Beträge, Nummern und Dateien sind erfundene Testwerte.
"""
import json
import os
import re
import sqlite3
import threading
import urllib.parse
from contextlib import closing
from decimal import Decimal
from types import SimpleNamespace

import pytest

import auth
import userctx
from db import reset as reset_mod
from server import backup as backup_mod
from server import dirlock, handlers, stock_reset
from server.pages_miscellaneous import PageMiscellaneous
from tests import installation
from tests.dom_helpers import calls, script_file
from tests.entry_form_helpers import bank_account, execute, query, wiso_database, wiso_row
from tests.http_client import get, own_origin, post
from tests.shortcuts import backup_names, link_payment
from tests.wiso_upload_helpers import uploaded

#: Was das Leeren vollständig leert
EMPTIED = tuple(table for table, action in reset_mod.TABLES.items() if action == 'empty')
#: Was es nie anfasst
KEPT = tuple(table for table, action in reset_mod.TABLES.items() if action == 'keep')


# ── Bestand ──────────────────────────────────────────────────────────────────
def _file(root, relative, content=b'%PDF-1.4 Testinhalt'):
    path = os.path.join(root, *relative.split('/'))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as handle:
        handle.write(content)
    return path


def _receipt(db, number, date, filename, path):
    with closing(db._get_connection()) as conn:
        receipt_id = conn.execute('INSERT INTO Documents (Number, Date, Filename, Path, Info) VALUES (?, ?, ?, ?, ?)',
                                  (number, date, filename, path, 'Testbeleg')).lastrowid
        conn.commit()
    return receipt_id


def _invoice(db, number, own, customer, document_type='invoice', status='sent', **extra):
    data = {'invoice_number': number, 'invoice_date': '2024-03-01', 'own_company_id': own, 'seller_name': 'Testverkauf',
            'seller_company': 'Musterfirma Test GmbH', 'customer_id': customer, 'buyer_name': 'Kunde Eins',
            'buyer_company': 'Kunde Eins Test GmbH', 'tax_rate': 19, 'sum_net': Decimal('100.00'),
            'tax_amount': Decimal('19.00'), 'sum_gross': Decimal('119.00'), 'amount_due': Decimal('119.00'),
            'status': status, 'document_type': document_type}
    data.update(extra)
    invoice_id = db.insert_invoice(data)
    db.insert_invoice_item({'invoice_id': invoice_id, 'position': 1, 'description': 'Beratung Test', 'quantity': 1,
                            'unit': 'C62', 'price_per_unit': Decimal('100.00'), 'total_net': Decimal('100.00'), 'tax_rate': 19})
    return invoice_id


def build_stock(db, root):
    """Ein Bestand, in dem jede Tabelle Zeilen hat und die Verweise quer laufen."""
    own = db.insert_contact(contact_type='own', entity_type='company', company_name='Musterfirma Test GmbH',
                            logo='logo_test.png', datev_consultant_no='1234567', datev_client_no='12345')
    customer = db.insert_contact(contact_type='customer', company_name='Kunde Eins Test GmbH', customer_number='10001')
    supplier = db.insert_contact(contact_type='supplier', company_name='Lieferant Test GmbH', type_keys=['customer'])
    # eine fremde Person bei einer fremden Firma: beide gehen in einer Anweisung
    employee = db.insert_contact(contact_type='employee', entity_type='person', first_name='Erika', last_name='Testperson',
                                 company_contact_id=customer)
    # die eigene Person, einer fremden Firma zugeordnet: Sie bleibt, nur die Zuordnung fällt
    own_person = db.insert_contact(contact_type='own', entity_type='person', first_name='Max', last_name='Testinhaber',
                                   company_contact_id=customer)
    bank = bank_account(db, 'Testbank', 1800)
    coa_revenue = db.get_coa_id_by_account_number(4400)
    coa_bank = db.get_coa_id_by_account_number(1800)

    bank_row = db.insert_booking('2024-03-10', Decimal('119.00'), account_id=bank, booking_type='bank', text='Zahlung Kunde Eins',
                                 contact_id=customer)
    entry = db.insert_booking('2024-03-10', Decimal('119.00'), coa_id=coa_revenue, counter_coa_id=coa_bank, text='Erlös Test',
                              document_number='R24001', parent_booking_id=bank_row, tax_rate=0.19, contact_id=customer)
    lone_entry = db.insert_booking('2024-04-01', Decimal('-50.00'), coa_id=coa_bank, counter_coa_id=coa_revenue,
                                   text='Handbuchung Test')
    execute(db, 'INSERT INTO BankTransactionDetails (Booking_ID, ValueDate, EndToEndId) VALUES (?, ?, ?)',
            (bank_row, '2024-03-10', 'E2E-TEST-1'))
    execute(db, 'INSERT INTO BookingExports (Booking_ID, ExportedAt) VALUES (?, CURRENT_TIMESTAMP)', (entry,))
    execute(db, 'INSERT INTO BookingSources (Booking_ID, Stamp, SourceRow, StackText) VALUES (?, ?, ?, ?)',
            (entry, '2024-03-10 08:15:00', 4711, 'Handbuchung Test '))
    execute(db, 'INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, ?)', (entry, '2024-03-08'))

    receipt = _receipt(db, 'B24001', '2024-03-01', 'beleg.pdf', 'Belege/2024/B24001_beleg.pdf')
    statement = _receipt(db, 'K24001', '2024-03-31', 'auszug.pdf', 'Belege/2024/Konten/Testbank/auszug.pdf')
    files = SimpleNamespace(
        receipt=_file(root, 'Belege/2024/B24001_beleg.pdf'),
        statement=_file(root, 'Belege/2024/Konten/Testbank/auszug.pdf'),
        logo=_file(root, 'logos/logo_test.png', b'\x89PNG\r\n\x1a\nTest'),
        fdb_result=_file(root, 'wiso_fdb_result.json', b'{"imported": 3}'),
        csv_result=_file(root, 'wiso_import_result.json', b'{"imported": 1}'))
    execute(db, "INSERT INTO DocumentReadings (Document_ID, Status, ReaderVersion, ReadAt) VALUES (?, 'read', 1, '2024-03-02')",
            (receipt,))
    execute(db, 'INSERT INTO BookingDocuments (Booking_ID, Document_ID) VALUES (?, ?)', (entry, receipt))

    asset = db.insert_asset('Laptop Test', '2024-01-15', Decimal('1200.00'), 3, document_id=receipt, booking_id=lone_entry,
                            supplier_id=supplier)
    execute(db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Booking_ID, Status) "
                "VALUES (?, 2024, 4000000, 8000000, ?, 'booked')", (asset, lone_entry))

    quote = _invoice(db, 'A24001', own, customer, document_type='quote', status='converted')
    invoice = _invoice(db, 'R24001', own, customer, source_quote_id=quote, quote_status_before='sent')
    link_payment(db, invoice, bank_row, Decimal('119.00'))
    files.invoice_pdf = _file(root, 'invoices/2024/R24001_Kunde.pdf')
    files.version = _file(root, f'invoices/2024/Fassungen/{invoice}/R24001_Kunde – versendet bis 2024-03-05.pdf')
    files.quote_pdf = _file(root, 'quotes/2024/A24001_Kunde.pdf')
    execute(db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', (files.invoice_pdf, invoice))
    execute(db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', (files.quote_pdf, quote))
    execute(db, "INSERT INTO InvoiceCorrections (InvoiceID, InvoiceNumber, Version, Action, Field, OldValue, NewValue) "
                "VALUES (?, 'R24001', 1, 'status', 'Status', 'draft', 'sent')", (invoice,))
    execute(db, "INSERT INTO InvoiceDocumentVersions (InvoiceID, Version, Kind, RelPath, Reason) VALUES (?, 1, 'pdf', ?, 'reopened')",
            (invoice, f'2024/Fassungen/{invoice}/R24001_Kunde – versendet bis 2024-03-05.pdf'))

    worktime = db.insert_worktime(employee, '2024-03-04', customer_id=customer, start_time='08:00', end_time='12:00')
    own_worktime = db.insert_worktime(own_person, '2024-03-05', start_time='09:00', end_time='11:00')
    trip = db.insert_trip(own_person, '2024-03-05', destination='Teststadt', document_id=receipt)
    db.insert_number_range('invoice', 2024, 'R', current_number=5)
    db.insert_number_range('quote', 2024, 'A', current_number=3)
    db.insert_number_range('receipt_company', 2024, 'B', current_number=7)
    db.set_setting('dashboard_view', '2')
    article = db.insert_article('Beratung Test')
    return SimpleNamespace(own=own, own_person=own_person, customer=customer, supplier=supplier, employee=employee, bank=bank,
                           bank_row=bank_row, entry=entry, lone_entry=lone_entry, receipt=receipt, statement=statement, asset=asset,
                           quote=quote, invoice=invoice, worktime=worktime, own_worktime=own_worktime, trip=trip, article=article,
                           files=files)


def count(db, table, where='1 = 1', params=()):
    return query(db, f'SELECT COUNT(*) FROM {table} WHERE {where}', params)[0][0]


@pytest.fixture
def stock(tmp_db):
    root = userctx.user_data_dir()
    return SimpleNamespace(db=tmp_db, root=root, **vars(build_stock(tmp_db, root)))


def _unchanged(stock):
    db = stock.db
    return (count(db, 'Bookings') == 3 and count(db, 'Invoices') == 2 and count(db, 'Assets') == 1 and count(db, 'Documents') == 2
            and count(db, 'Contacts') == 5 and count(db, 'WorkTimes') == 2 and count(db, 'Trips') == 1)


# ── Zuordnung jeder Tabelle ──────────────────────────────────────────────────
def test_every_table_of_the_database_is_assigned(tmp_db):
    tables = {row[0] for row in query(tmp_db, "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
    assert tables == set(reset_mod.TABLES), ('neue oder entfallene Tabelle – in db/reset.TABLES einordnen',
                                             tables ^ set(reset_mod.TABLES))
    assert set(reset_mod.TABLES.values()) == {'empty', 'own', 'counters', 'keep'}


def test_no_kept_table_points_at_an_emptied_one(tmp_db):
    """Eine Tabelle, die bleibt (ganz oder mit der eigenen Firma), verweist auf keine, die geleert wird – außer, der Fremdschlüssel
    lässt los oder das Leeren hängt die Spalte ausdrücklich ab (die eigene Person und ihre Firma)."""
    handled = {('PersonDetails', 'Contacts')}
    for table, action in reset_mod.TABLES.items():
        if action == 'empty':
            continue
        for parent, on_delete in query(tmp_db, 'SELECT "table", on_delete FROM pragma_foreign_key_list(?)', (table,)):
            if reset_mod.TABLES[parent] in ('empty', 'own') and on_delete not in ('CASCADE', 'SET NULL'):
                assert (table, parent) in handled, (table, parent)


# ── Was geht, was bleibt ─────────────────────────────────────────────────────
def test_everything_but_the_setup_goes(stock):
    db = stock.db
    result = db.reset_stock()
    for table in EMPTIED:
        assert count(db, table) == 0, table
    assert query(db, 'SELECT ID FROM Contacts ORDER BY ID') == [(stock.own,), (stock.own_person,)]
    assert query(db, 'SELECT CurrentNumber FROM NumberRanges') == [(0,), (0,), (0,)]
    assert query(db, 'SELECT Letter, NumberFormat IS NOT NULL FROM NumberRanges ORDER BY Type') == [('R', 1), ('A', 1), ('B', 1)]
    assert result.counts == {'entries': 2, 'bank': 1, 'assets': 1, 'invoices': 1, 'quotes': 1, 'receipts': 2, 'contacts': 3,
                             'worktimes': 2, 'trips': 1, 'counters': 3}
    assert sorted(row[0] for row in result.documents) == sorted([stock.quote, stock.invoice])
    assert sorted(result.receipt_paths) == ['Belege/2024/B24001_beleg.pdf', 'Belege/2024/Konten/Testbank/auszug.pdf']
    assert query(db, 'PRAGMA foreign_key_check') == []


def test_the_own_company_stays_with_its_details_logo_and_datev_numbers(stock):
    db = stock.db
    details = query(db, 'SELECT * FROM CompanyDetails WHERE ContactID = ?', (stock.own,))
    address = query(db, 'SELECT * FROM ContactAddresses WHERE ContactID = ?', (stock.own,))
    db.reset_stock()
    assert query(db, 'SELECT * FROM CompanyDetails WHERE ContactID = ?', (stock.own,)) == details
    assert query(db, 'SELECT * FROM ContactAddresses WHERE ContactID = ?', (stock.own,)) == address
    assert query(db, 'SELECT Logo FROM Contacts WHERE ID = ?', (stock.own,)) == [('logo_test.png',)]
    assert db.get_datev_numbers() == ('1234567', '12345')


def test_the_own_person_stays_and_only_loses_the_foreign_company(stock):
    stock.db.reset_stock()
    assert query(stock.db, 'SELECT FirstName, CompanyContactID FROM PersonDetails WHERE ContactID = ?',
                 (stock.own_person,)) == [('Max', None)]


def test_the_setup_stays_untouched(stock):
    db = stock.db
    before = {table: query(db, f'SELECT * FROM {table} ORDER BY 1') for table in KEPT}
    db.reset_stock()
    for table, rows in before.items():
        assert query(db, f'SELECT * FROM {table} ORDER BY 1') == rows, table
    assert db.get_setting('dashboard_view') == '2'


def test_ids_keep_counting_after_the_reset(stock):
    db = stock.db
    db.reset_stock()
    new = _invoice(db, 'R24099', stock.own, None)
    assert new > stock.invoice                                                       # nie die ID (und der Ordner Fassungen/<ID>) einer gelöschten


def test_a_failure_in_the_middle_rolls_everything_back_and_logs_nothing(stock, monkeypatch):
    """Scheitert ein späterer Schritt, ist auch das Frühere nicht gelöscht, und das Replay-Log bekommt nichts."""
    logged = []
    monkeypatch.setattr(type(stock.db), '_log_sql', lambda self, sql, params, description: logged.append(sql))
    monkeypatch.setattr(reset_mod, '_COUNTERS_SQL', 'UPDATE NumberRanges SET GibtEsNicht = 0')
    with pytest.raises(sqlite3.OperationalError):
        stock.db.reset_stock()
    assert _unchanged(stock) and logged == []


def test_a_reference_the_reset_would_leave_dangling_stops_it(stock, monkeypatch):
    """Zweite Sicherung neben den Fremdschlüsseln: Zeigt nach dem Leeren ein Verweis ins Leere, der es vorher nicht tat, ist nichts
    geändert – hier mit abgeschalteten Fremdschlüsseln und ohne den Schritt, der die eigene Person von der fremden Firma löst."""
    db = stock.db
    monkeypatch.setattr(reset_mod, '_STATEMENTS', tuple(sql for sql in reset_mod._STATEMENTS
                                                        if not sql.startswith('UPDATE PersonDetails')))
    plain = type(db)._get_connection

    def without_foreign_keys(self):
        conn = plain(self)
        conn.execute('PRAGMA foreign_keys = OFF')
        return conn
    monkeypatch.setattr(type(db), '_get_connection', without_foreign_keys)
    with pytest.raises(reset_mod.ResetRefused) as refused:
        db.reset_stock()
    assert str(refused.value) == reset_mod.FOREIGN_KEYS_BROKEN
    assert _unchanged(stock)


def test_an_older_dangling_reference_does_not_stop_the_reset(stock):
    with closing(sqlite3.connect(stock.db.db_name)) as conn:                        # Fremdschlüssel aus: von Hand geschrieben
        conn.execute("UPDATE TaxRates SET RevenueCoaId = 999999 WHERE ID = (SELECT MIN(ID) FROM TaxRates)")
        conn.commit()
    stock.db.reset_stock()
    assert count(stock.db, 'Bookings') == 0 and count(stock.db, 'TaxRates', 'RevenueCoaId = 999999') == 1


def test_the_replay_log_gets_every_statement_after_the_commit(stock, monkeypatch):
    logged = []
    monkeypatch.setattr(type(stock.db), '_log_sql', lambda self, sql, params, description: logged.append((sql, description)))
    stock.db.reset_stock()
    assert [sql for sql, _d in logged] == [*reset_mod._STATEMENTS, reset_mod._COUNTERS_SQL]
    assert {description for _sql, description in logged} == {'Bestand leeren'}


def test_the_preview_counts_what_would_go(stock):
    assert stock.db.reset_stock_preview() == {'entries': 2, 'bank': 1, 'assets': 1, 'invoices': 1, 'quotes': 1, 'receipts': 2,
                                              'contacts': 3, 'worktimes': 2, 'trips': 1}


# ── Ablauf mit Sicherung und Dateien ─────────────────────────────────────────
def test_reset_takes_a_full_backup_first_and_removes_the_files_but_keeps_the_logo(stock):
    outcome = stock_reset.reset(stock.db)
    files = stock.files
    assert outcome.archive in backup_names(stock.root)
    assert not os.path.exists(files.receipt) and not os.path.exists(files.invoice_pdf) and not os.path.exists(files.quote_pdf)
    assert not os.path.exists(files.statement)                                     # Kontoauszug: geht mit
    assert not os.path.exists(files.version)                                       # Fassung: geht mit
    assert os.path.exists(files.logo)
    assert not os.path.exists(files.fdb_result) and not os.path.exists(files.csv_result)
    assert outcome.files_removed == 5 and outcome.files_kept == 0     # Importergebnisse zählen nicht mit
    text = stock_reset.summary(outcome)
    assert outcome.archive in text and '2 Buchungssätze' in text and '3 Kontakte' in text and '5 Dateien entfernt' in text
    assert 'bleibt liegen' not in text and 'bleiben liegen' not in text
    assert '3 Nummernkreise auf 0 gesetzt' in text and stock.root not in text


def test_the_backup_holds_the_stock_before_the_reset(stock, tmp_path):
    outcome = stock_reset.reset(stock.db)
    target = tmp_path / 'entpackt'
    backup_mod._extract(os.path.join(stock.root, 'backup', outcome.archive), str(target))
    with closing(sqlite3.connect(str(target / 'buch.db'))) as conn:
        assert conn.execute('SELECT COUNT(*) FROM Bookings').fetchone()[0] == 3
        assert conn.execute('SELECT COUNT(*) FROM Contacts').fetchone()[0] == 5
    assert (target / 'Belege' / '2024' / 'B24001_beleg.pdf').exists()


@pytest.mark.parametrize('with_7zip', [True, False])
def test_the_archive_lists_the_database_and_the_files(stock, monkeypatch, with_7zip):
    if not with_7zip:
        monkeypatch.setattr(backup_mod, '_find_sevenzip', lambda: None)                 # die Ersatzlösung: .zip
    elif backup_mod._find_sevenzip() is None:
        pytest.skip('7-Zip nicht installiert')
    archive = backup_mod.create_backup(stock.root, stock.db.db_name, 'all').path
    assert archive.endswith('.7zip' if with_7zip else '.zip')
    members = backup_mod.archive_members(archive)
    assert {'buch.db', 'Belege/2024/B24001_beleg.pdf', 'invoices/2024/R24001_Kunde.pdf', 'logos/logo_test.png'} <= members
    assert 'Belege' not in members and 'Belege/2024' not in members                  # nur Dateien, keine Ordner


def test_a_file_missing_in_the_backup_is_not_deleted(stock, monkeypatch):
    """Eine Datei, die sich nicht lesen ließ, verhindert die Sicherung nicht: Was nicht im Archiv steht, bleibt liegen und wird gezählt."""
    listed = backup_mod.archive_members
    monkeypatch.setattr(backup_mod, 'archive_members',
                        lambda archive: listed(archive) - {'Belege/2024/B24001_beleg.pdf'})
    outcome = stock_reset.reset(stock.db)
    assert os.path.exists(stock.files.receipt) and not os.path.exists(stock.files.invoice_pdf)
    assert count(stock.db, 'Documents') == 0 and outcome.files_kept == 1               # nur die Belegdatei (Kontoauszug geht mit)


def test_a_backup_without_the_database_deletes_nothing(stock, monkeypatch):
    monkeypatch.setattr(backup_mod, 'archive_members', lambda archive: {'logos/logo_test.png'})
    with pytest.raises(reset_mod.ResetRefused) as refused:
        stock_reset.reset(stock.db)
    assert 'nichts gelöscht' in str(refused.value) and _unchanged(stock)


def test_a_damaged_database_deletes_nothing(stock, monkeypatch):
    """Aus der Sicherung davor ließe sie sich nicht zurückspielen – das Leeren wäre endgültig."""
    monkeypatch.setattr(backup_mod, '_database_state', lambda db_file: (False, 0, 0))
    with pytest.raises(reset_mod.ResetRefused) as refused:
        stock_reset.reset(stock.db)
    assert str(refused.value) == stock_reset.BACKUP_REFUSED.format(reason=backup_mod.DAMAGED)
    assert _unchanged(stock) and os.path.exists(stock.files.receipt) and backup_mod.downloadable_backups(stock.root) == []


def test_an_unreadable_backup_deletes_nothing(stock, monkeypatch):
    def unreadable(archive):
        raise backup_mod.BackupRefused('Die Sicherung ließ sich nicht lesen.')
    monkeypatch.setattr(backup_mod, 'archive_members', unreadable)
    with pytest.raises(reset_mod.ResetRefused):
        stock_reset.reset(stock.db)
    assert _unchanged(stock) and os.path.exists(stock.files.receipt)


def test_a_failure_while_removing_files_after_the_commit_still_counts_as_done(stock, monkeypatch):
    def broken(*args):
        raise sqlite3.OperationalError('database is locked (Test)')
    monkeypatch.setattr(stock_reset, '_remove_files', broken)
    outcome = stock_reset.reset(stock.db)
    assert count(stock.db, 'Bookings') == 0 and outcome.files_removed == 5             # das Aufräumen am Ende erfasst sie trotzdem
    assert not os.path.exists(stock.files.fdb_result)                                  # das übrige Aufräumen läuft weiter


def test_a_version_folder_counts_whatever_its_spelling(stock):
    """Auf einem Dateisystem ohne Unterscheidung der Schreibweise ist „fassungen“ derselbe Ordner wie „Fassungen“: Dort wird nie
    gelöscht, auch nicht über einen gespeicherten Pfad in anderer Schreibweise."""
    from export.invoice_files import remove_document_file
    path = _file(stock.root, f'invoices/2024/fassungen/{stock.invoice}/R24001_alt.pdf')
    assert remove_document_file(path) is False and os.path.exists(path)


@pytest.mark.parametrize('with_7zip', [True, False])
def test_a_file_name_with_umlauts_is_found_in_the_backup_and_deleted(stock, monkeypatch, with_7zip):
    if not with_7zip:
        monkeypatch.setattr(backup_mod, '_find_sevenzip', lambda: None)
    elif backup_mod._find_sevenzip() is None:
        pytest.skip('7-Zip nicht installiert')
    _receipt(stock.db, 'B24002', '2024-03-02', 'Müller Straße.pdf', 'Belege/2024/B24002_Müller Straße.pdf')
    path = _file(stock.root, 'Belege/2024/B24002_Müller Straße.pdf')
    outcome = stock_reset.reset(stock.db)
    assert not os.path.exists(path) and outcome.files_removed == 6


def test_a_statement_can_be_read_in_again_after_the_reset(stock, tmp_path):
    """Die Kontoauszüge unter ``Belege/<Jahr>/Konten`` gehen mit. Dieselbe Datei noch einmal eingelesen, legt die Ablage sie wieder
    unter ``Belege/<Jahr>/Konten`` ab – das Leeren blockiert den Neuaufbau nicht."""
    import datetime
    from importers.document_parser import DocumentParser
    again = tmp_path / 'auszug.pdf'
    with open(stock.files.statement, 'rb') as source:
        again.write_bytes(source.read())                                             # Kopie vor dem Leeren
    stock_reset.reset(stock.db)
    assert not os.path.exists(stock.files.statement)
    stored = DocumentParser().organize_file(str(again), datetime.datetime(2024, 3, 31), 'bank_statement', 'Testbank')
    assert os.path.exists(stored)
    assert os.path.normcase(os.path.abspath(stored)) == os.path.normcase(os.path.abspath(stock.files.statement))


def _make_symlink(target, link, target_is_directory=False):
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'das Dateisystem kann keine symbolischen Links anlegen ({exc})')


def test_everything_else_in_the_data_folder_goes_too(stock):
    root = stock.root
    gone = [_file(root, 'Belege/2024/Konten/Testbank/zweiter_auszug.pdf'),
            _file(root, 'Belege/2024/general/allgemein.pdf'),
            _file(root, 'Documents/x.pdf'),
            _file(root, f'invoices/2024/Fassungen/{stock.invoice}/alt.pdf'),
            _file(root, 'pending_imports/rest.json', b'{}'),
            _file(root, 'db-export.sql', b'-- Export'),
            _file(root, 'lose_datei.txt', b'lose'),
            _file(root, os.path.basename(stock.db.db_name) + '.20261117-013515.bak', b'Kopie')]
    stays = [stock.db.db_name, stock.files.logo, _file(root, 'upload_tmp/halb.part', b'x')]
    outcome = stock_reset.reset(stock.db)
    assert not any(os.path.lexists(path) for path in gone), [path for path in gone if os.path.lexists(path)]
    assert all(os.path.exists(path) for path in stays)
    assert backup_names(root) == [outcome.archive]
    assert os.path.exists(os.path.join(root, 'backup', outcome.archive))
    for folder in ('Belege', 'Documents', 'invoices', 'quotes', 'pending_imports'):
        assert not os.path.exists(os.path.join(root, folder)), folder              # leer gewordene Ordner sind weg
    expected = ['logos', 'backup', 'upload_tmp']
    if os.path.dirname(os.path.abspath(stock.db.db_name)) == os.path.abspath(root):
        expected.append(os.path.basename(stock.db.db_name))
    assert sorted(os.listdir(root)) == sorted(expected)
    assert outcome.files_kept == 0


def test_a_file_missing_in_the_archive_stays_and_counts_once(stock, monkeypatch):
    stray = _file(stock.root, 'Documents/nicht_gesichert.pdf')
    other = _file(stock.root, 'Documents/gesichert.pdf')
    listed = backup_mod.archive_members
    monkeypatch.setattr(backup_mod, 'archive_members', lambda archive: listed(archive) - {'Documents/nicht_gesichert.pdf'})
    outcome = stock_reset.reset(stock.db)
    assert os.path.exists(stray) and not os.path.exists(other)
    assert outcome.files_kept == 1
    assert '1 Datei bleibt liegen (nicht in der Sicherung oder gerade geöffnet)' in stock_reset.summary(outcome)


def test_any_other_link_in_the_data_folder_stays_with_everything_behind_it(stock, monkeypatch):
    """Nur ``Belege/`` darf ein Link sein und wird geleert. Jeder andere Link direkt im Datenordner bleibt samt Inhalt – auch wenn die Sicherung
    ihm gefolgt ist und seine Dateien im Archiv stehen. Der Link wird hier vorgetäuscht (``_is_link``), damit der Test ohne Link-Recht läuft."""
    behind = _file(stock.root, 'Fremd/wichtig.txt', b'fremd')
    real_is_link = stock_reset._is_link
    monkeypatch.setattr(stock_reset, '_is_link',
                        lambda path: os.path.basename(os.path.normpath(path)) == 'Fremd' or real_is_link(path))
    listed = backup_mod.archive_members
    monkeypatch.setattr(backup_mod, 'archive_members', lambda archive: listed(archive) | {'Fremd/wichtig.txt'})
    outcome = stock_reset.reset(stock.db)
    assert os.path.exists(behind) and not os.path.exists(stock.files.statement)
    assert outcome.files_kept == 1                                                     # der Link zählt als liegengeblieben


def test_a_folder_that_is_a_link_is_emptied_and_the_link_stays(stock, tmp_path, monkeypatch):
    """``Belege/`` als Link auf einen Ordner außerhalb: Der Inhalt geht, soweit er im Archiv steht, der Link und sein Ziel bleiben."""
    import shutil
    outside = tmp_path / 'anderes_laufwerk'
    shutil.move(os.path.join(stock.root, 'Belege'), str(outside))
    link = os.path.join(stock.root, 'Belege')
    _make_symlink(str(outside), link, target_is_directory=True)
    stray = _file(str(outside), 'nicht_gesichert.pdf')
    listed = backup_mod.archive_members
    # Ohne 7-Zip folgt die Sicherung dem Link nicht: das Archiv wird fest vorgegeben (Belege/… steht darin, die eine Datei nicht)
    monkeypatch.setattr(backup_mod, 'archive_members',
                        lambda archive: (listed(archive) | {'Belege/2024/B24001_beleg.pdf', 'Belege/2024/Konten/Testbank/auszug.pdf'})
                        - {'Belege/nicht_gesichert.pdf'})
    outcome = stock_reset.reset(stock.db)
    assert os.path.islink(link) and outside.is_dir()
    assert not (outside / '2024').exists()
    assert os.path.exists(stray) and outcome.files_kept == 1                       # nur die Datei, die nicht in der Sicherung steht


def test_a_link_to_a_file_is_removed_but_not_its_target(stock, tmp_path):
    target = tmp_path / 'draussen.pdf'
    target.write_bytes(b'%PDF-1.4 draussen')
    link = os.path.join(stock.root, 'Belege', '2024', 'verweis.pdf')
    _make_symlink(str(target), link)
    stock_reset.reset(stock.db)
    assert not os.path.lexists(link)
    assert target.read_bytes() == b'%PDF-1.4 draussen'


def test_the_texts_match_the_new_rule():
    from server.pages_miscellaneous import RESET_FILES, RESET_KEEPS, RESET_NEXT
    assert 'Kontoauszug' not in RESET_KEEPS and 'Kontoauszüge' in RESET_FILES
    assert 'Kontoauszüge' in RESET_NEXT and 'WISO-Datenbank' in RESET_NEXT
    assert RESET_NEXT.index('WISO-Datenbank') < RESET_NEXT.index('Kontoauszüge')
    assert 'fehlen' in RESET_NEXT or 'nicht enthält' in RESET_NEXT


LOGS = ('sql_operations.log', 'sql_operations.sql', '20261101-120000_sql_operations.log.7z',
        '20261101-120000-2_sql_operations.sql.gz')


@pytest.mark.parametrize('mode', ['wipe', 'overwrite'])
def test_the_way_back_is_the_backup_named_in_the_message(server_port, people, mode):
    """Der Rückweg, den die Meldung nennt: die Sicherung davor zurückspielen (empfohlen „vorher löschen“, ebenso „überschreiben“) –
    Zeilen, Dateien und die Protokolle, die das Leeren entfernt hat, sind wieder da."""
    logs = {name: _file(people.admin.dir, name, f'Protokoll {name}'.encode()) for name in LOGS}
    other = _file(people.admin.dir, 'notizen_sql_operations.log', b'kein Protokoll der App')
    path, query_ = location_of(as_user(server_port, people.admin, FORM))
    archive = re.search(r'Sicherung (\S+) \(Wiederherstellung', query_['msg'][0]).group(1)
    assert count(people.admin.db, 'Bookings') == 0 and not os.path.exists(people.admin.stock.files.receipt)
    assert not any(os.path.exists(path) for path in logs.values()) and not os.path.exists(other)      # alles Übrige geht mit
    path, query_ = location_of(as_user(server_port, people.admin, {'archive': archive, 'mode': mode}, path='/backup/restore'))
    assert query_['restore'] == ['ok'], query_
    restored = installation.open_db('admin')
    assert count(restored, 'Bookings') == 3 and count(restored, 'Contacts') == 5 and count(restored, 'Invoices') == 2
    assert os.path.exists(people.admin.stock.files.receipt) and os.path.exists(people.admin.stock.files.invoice_pdf)
    for name, path in logs.items():
        with open(path, 'rb') as handle:
            assert handle.read() == f'Protokoll {name}'.encode(), name


def test_the_logs_go_only_when_they_are_in_the_backup(stock, monkeypatch):
    logs = {name: _file(stock.root, name, b'Protokoll') for name in LOGS}
    listed = backup_mod.archive_members
    monkeypatch.setattr(backup_mod, 'archive_members', lambda archive: listed(archive) - {'sql_operations.sql'})
    stock_reset.reset(stock.db)
    assert os.path.exists(logs['sql_operations.sql'])
    assert not any(os.path.exists(path) for name, path in logs.items() if name != 'sql_operations.sql')


def test_a_folder_named_like_a_log_is_no_log_but_goes_with_its_archived_content(stock):
    folder = os.path.join(stock.root, 'sql_operations.log')
    if os.path.exists(folder):
        os.remove(folder)
    _file(stock.root, 'sql_operations.log/drin.txt', b'x')
    stock_reset.reset(stock.db)
    assert not os.path.exists(folder)                                                # kein Protokoll, aber „alles Übrige“


def test_a_path_with_parent_steps_never_counts_as_archived(stock):
    """``abspath`` kürzt „..“ rein textlich, das Löschen löst erst Links auf: Ein solcher Pfad gilt nie als gesichert."""
    members = {stock_reset._key('invoices/2024/R1.pdf')}                              # so legt ``reset`` die Liste an
    assert stock_reset._archived(os.path.join(stock.root, 'invoices', '2024', 'R1.pdf'), stock.root, members)
    assert not stock_reset._archived(os.path.join(stock.root, 'invoices', '2024', 'L', '..', 'R1.pdf'), stock.root, members)
    assert not stock_reset._archived(os.path.join(stock.root, '..', 'R1.pdf'), stock.root, members)


def test_the_import_results_stay_when_they_are_not_in_the_backup(stock, monkeypatch):
    listed = backup_mod.archive_members
    monkeypatch.setattr(backup_mod, 'archive_members', lambda archive: listed(archive) - {'wiso_fdb_result.json'})
    stock_reset.reset(stock.db)
    assert os.path.exists(stock.files.fdb_result) and not os.path.exists(stock.files.csv_result)


def test_an_invoice_file_that_stays_is_named_in_the_message(stock, monkeypatch):
    monkeypatch.setattr(stock_reset, 'remove_document_file', lambda *args: False)
    monkeypatch.setattr(stock_reset, '_sweep', lambda *args: (0, set()))            # sonst räumt das Aufräumen sie doch noch ab
    outcome = stock_reset.reset(stock.db)
    assert outcome.documents_kept == 2 and os.path.exists(stock.files.invoice_pdf)
    assert 'Darunter 2 Rechnungs- und Angebotsdateien: bitte von Hand entfernen' in stock_reset.summary(outcome)


_ENTRY = ('Path = {path}\nSize = 1\nPacked Size = 1\nModified = 2026-11-30 00:00:00\nAttributes = A\nCRC = 00000000\n'
          'Encrypted = -\nMethod = LZMA2:12\nBlock = 0\n')


@pytest.mark.parametrize('listing', [
    _ENTRY.format(path='Belege/a.pdf') + '\n' + _ENTRY.format(path='buch.db'),            # gewöhnlich
    *('\n'.join([_ENTRY.format(path='Belege').replace('Attributes = A', f'Attributes = {attributes}'), _ENTRY.format(path='Belege/a.pdf'), _ENTRY.format(path='buch.db')])
      for attributes in ('D drwxr-xr-x', 'RD dr-xr-xr-x', 'D_ drwxr-xr-x')),                # der Ordner selbst zählt nie, auch schreibgeschützt nicht
], ids=['gewoehnlich', 'Ordner', 'schreibgeschuetzter-Ordner', 'Ordner-anders-geschrieben'])
def test_the_7zip_listing_is_read_entry_by_entry(monkeypatch, listing):
    assert _members_of(monkeypatch, listing) == {'Belege/a.pdf', 'buch.db'}


@pytest.mark.parametrize('listing', [
    'Path = x.pdf\nfortgesetzter Name\nSize = 1\nAttributes = A\n',                       # Zeile ohne „Name = Wert“
    'Path = x.pdf\n\nPath = buch.db\nSize = 1\nAttributes = A\n',                         # Leerzeile im Namen: Eintrag ohne Size
    'Path = x.pdf\nPath = buch.db\nSize = 1\nAttributes = A\n',                           # Schlüssel doppelt
], ids=['ohne-gleichheitszeichen', 'geteilter-eintrag', 'doppelter-schluessel'])
def test_a_listing_that_a_name_with_line_breaks_could_have_forged_is_refused(monkeypatch, listing):
    with pytest.raises(backup_mod.BackupRefused):
        _members_of(monkeypatch, listing)


def _members_of(monkeypatch, listing):
    """``archive_members`` für ein .7zip-Archiv mit der Liste ``listing`` (nach der Trennlinie), ohne 7-Zip aufzurufen."""
    import subprocess
    out = ('7-Zip\n\nListing archive: x.7zip\n\n--\nPath = x.7zip\nType = 7z\n\n----------\n' + listing).encode('utf-8')
    monkeypatch.setattr(backup_mod, '_find_sevenzip', lambda: '7z')
    monkeypatch.setattr(backup_mod.subprocess, 'run',
                        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, stdout=out, stderr=b''))
    return backup_mod.archive_members('x.7zip')


def test_an_orphaned_person_row_pointing_at_a_company_does_not_stop_the_reset(stock):
    with closing(sqlite3.connect(stock.db.db_name)) as conn:                        # Fremdschlüssel aus: Altbestand von Hand
        conn.execute('INSERT INTO PersonDetails (ContactID, FirstName, CompanyContactID) VALUES (999999, ?, ?)',
                     ('Waise', stock.customer))
        conn.commit()
    stock.db.reset_stock()
    assert query(stock.db, 'SELECT CompanyContactID FROM PersonDetails WHERE ContactID = 999999') == [(None,)]


def test_a_failed_backup_deletes_nothing(stock, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError('Platte voll (Test)')
    monkeypatch.setattr(backup_mod, 'create_backup', broken)
    with pytest.raises(reset_mod.ResetRefused) as refused:
        stock_reset.reset(stock.db)
    assert str(refused.value) == stock_reset.BACKUP_FAILED
    assert _unchanged(stock) and os.path.exists(stock.files.receipt) and os.path.exists(stock.files.fdb_result)


def test_a_busy_backup_lock_deletes_nothing_and_says_why(stock):
    with backup_mod._exclusive(stock.root):
        with pytest.raises(reset_mod.ResetRefused) as refused:
            stock_reset.reset(stock.db)
    assert backup_mod.BUSY in str(refused.value) and 'nichts gelöscht' in str(refused.value)
    assert _unchanged(stock)


def test_a_running_request_of_the_user_keeps_the_reset_from_starting(stock, monkeypatch):
    monkeypatch.setattr(dirlock, 'RESTORE_WAIT_SECONDS', 0.2)
    entered, leave = threading.Event(), threading.Event()

    def other_request():
        with dirlock.shared(stock.root):
            entered.set()
            leave.wait(5)
    worker = threading.Thread(target=other_request)
    worker.start()
    entered.wait(5)
    try:
        with pytest.raises(dirlock.DirBusy) as busy:
            stock_reset.reset(stock.db)
    finally:
        leave.set()
        worker.join()
    assert stock_reset.lock_text(busy.value).startswith('Das Leeren wurde nicht begonnen')
    assert _unchanged(stock) and backup_names(stock.root) == []


# ── Route, Rechte, Seite ─────────────────────────────────────────────────────
@pytest.fixture
def people():
    """Installation mit Anmeldung: Administrator ``admin`` und gewöhnlicher Benutzer ``bob`` – je mit Sitzung, Token, Datenbank
    und eigenem Bestand."""
    installation.set_up(auto_login=False, users=[('bob', False)])
    found = {}
    for name in ('admin', 'bob'):
        token = auth.create_session(name)
        folder = os.path.join(userctx.DATA_ROOT, 'users', name)
        db = installation.open_db(name)
        found[name] = SimpleNamespace(name=name, db=db, cookie={'Cookie': f'session={token}'}, csrf=auth.csrf_for(token),
                                      dir=folder, stock=build_stock(db, folder))
    return SimpleNamespace(**found)


def as_user(port, who, form, csrf=True, path='/data/reset'):
    return post(port, path, headers={'Origin': own_origin(port), **who.cookie}, form=form, csrf=who.csrf if csrf else None)


def location_of(resp):
    assert resp.status == 303, (resp.status, resp.text)
    parts = urllib.parse.urlsplit(resp.headers['Location'])
    return parts.path, urllib.parse.parse_qs(parts.query)


FORM = {'confirm_word': 'LEEREN'}


def test_the_administrator_empties_only_his_own_stock(server_port, people):
    path, query_ = location_of(as_user(server_port, people.admin, FORM))
    assert path == '/miscellaneous' and query_['reset'] == ['ok']
    assert 'gelöscht' in query_['msg'][0] and people.admin.dir not in query_['msg'][0]
    assert count(people.admin.db, 'Bookings') == 0 and count(people.admin.db, 'Contacts') == 2
    assert count(people.bob.db, 'Bookings') == 3 and count(people.bob.db, 'Contacts') == 5      # der andere Benutzer: unberührt
    assert os.path.exists(people.bob.stock.files.receipt)
    assert backup_names(people.bob.dir) == []


@pytest.mark.parametrize('word', ['', 'leeren', 'LEEREN!', 'JA'])
def test_without_the_exact_word_nothing_changes(server_port, people, word):
    path, query_ = location_of(as_user(server_port, people.admin, {'confirm_word': word}))
    assert query_['reset'] == ['error'] and query_['msg'] == [handlers.RESET_WORD_MISSING]
    assert count(people.admin.db, 'Bookings') == 3 and backup_names(people.admin.dir) == []


def test_the_word_may_have_blanks_around_it(server_port, people):
    path, query_ = location_of(as_user(server_port, people.admin, {'confirm_word': '  LEEREN '}))
    assert query_['reset'] == ['ok']


def test_an_ordinary_user_may_not_empty_even_his_own_stock(server_port, people):
    resp = as_user(server_port, people.bob, FORM)
    assert resp.status == 403 and handlers.RESET_ADMIN_REFUSED in resp.text
    assert count(people.bob.db, 'Bookings') == 3 and backup_names(people.bob.dir) == []


def test_without_the_token_nothing_changes(server_port, people):
    resp = as_user(server_port, people.admin, FORM, csrf=False)
    assert resp.status in (400, 403)
    assert count(people.admin.db, 'Bookings') == 3


def test_get_is_not_allowed(server_port, people):
    resp = get(server_port, '/data/reset', people.admin.cookie)
    assert resp.status == 405
    assert count(people.admin.db, 'Bookings') == 3


def test_a_failure_says_a_fixed_sentence_never_the_exception(server_port, people, monkeypatch):
    def broken(self):
        raise sqlite3.OperationalError('geheimer Pfad C:/Test/buch.db')
    monkeypatch.setattr(type(people.admin.db), 'reset_stock', broken)
    path, query_ = location_of(as_user(server_port, people.admin, FORM))
    assert query_ == {'reset': ['error'], 'msg': [handlers.RESET_FAILED]}


def test_the_box_shows_for_the_administrator_what_goes_and_what_stays(server_port, people):
    page = get(server_port, '/miscellaneous', people.admin.cookie).text
    assert '<h2>&#x1F9F9; Bestand leeren</h2>' in page and 'action="/data/reset"' in page
    assert 'name="confirm_word" required' in page and 'type="checkbox" name="reset_' not in page
    assert ('Gelöscht werden: Buchungssätze (2), Bank- und Kassenbewegungen (1), Anlagen samt AfA-Plan (1), Rechnungen (1), '
            'Angebote (1), Belege (2), Kontakte außer der eigenen Firma (3), Arbeitszeiten (2), Fahrten (1).') in page
    assert 'Bleiben: eigene Firma mit Logo' in page


def test_the_box_is_missing_for_an_ordinary_user(server_port, people):
    page = get(server_port, '/miscellaneous', people.bob.cookie).text
    assert 'Bestand leeren' not in page and '/data/reset' not in page and 'confirm_word' not in page


def test_the_box_is_missing_in_the_demo(tmp_db, monkeypatch):
    import demo
    monkeypatch.setattr(demo, 'is_active', lambda: True)
    page = PageMiscellaneous(tmp_db)
    assert 'Bestand leeren' not in page and '/data/reset' not in page


def test_the_demo_refuses_the_route(tmp_db, monkeypatch):
    import demo
    monkeypatch.setattr(demo, 'is_active', lambda: True)
    assert handlers.handle_data_reset(tmp_db, {'confirm_word': ['LEEREN']}) == (403, handlers.RESET_DEMO_REFUSED)


def test_the_message_reaches_the_page_only_as_json(tmp_db):
    page = PageMiscellaneous(tmp_db, msg='</script><b>x</b>')
    assert '</script><b>x</b>' not in page
    assert "(ok ? 'Bestand geleert: ' : 'Bestand nicht geleert: ') + miscMsg" in script_file('data_page', 'Bestand leeren: Ergebnis')
    assert any(text.startswith("appAsk('Bestand wirklich leeren?") for text in calls(page, 'submit'))


# ── Zusammenspiel mit dem Import aus der WISO-Datenbank ──────────────────────
def test_after_the_reset_the_wiso_import_runs_without_the_confirmation(stock, tmp_path):
    db = stock.db
    assert db.wiso_import_stock()['bookings'] == 3
    stock_reset.reset(db)
    assert db.wiso_import_stock() == {'bookings': 0, 'wiso_rows': 0}
    path = tmp_path / 'DB1.FDB'
    wiso_database(str(path), [wiso_row(4400, 1200, 119, 'RE-1', ACCOUNTINGID=7001, ACCOUNTINGDATE='2024-05-02')])
    status, location = handlers.handle_wiso_fdb_import(db, uploaded(path))       # ohne confirm_existing
    assert status == 303 and 'wiso_fdb=ok' in location, location
    assert count(db, 'Bookings') == 1
    assert json.load(open(os.path.join(stock.root, 'wiso_fdb_result.json'), encoding='utf-8'))['imported'] == 1
