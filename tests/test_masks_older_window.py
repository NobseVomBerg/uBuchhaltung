# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Zwei Fenster: Das ältere überschreibt nicht, was das neuere gespeichert hat.

Die Maske eines vorhandenen Datensatzes trägt den Änderungsstand, den sie zeigt (``loaded_state``, im JSON ``loadedState``; ``db.core.row_state``). Steht der Datensatz
beim Speichern anders da – ein zweites Fenster, der Import, der Abgleich –, lehnt der Server ab: nichts gespeichert, ein Satz sagt es. Geprüft unter der
Schreibsperre, vor dem ersten Schreiben. Was die Maske selbst auslöst (einen Beleg zuordnen), zählt nicht als fremde Änderung.

Umschalter nennen den Stand, den der Nutzer will: Ein zweiter Klick oder ein älteres Fenster dreht ihn nicht zurück.

Die Formulare stammen aus dem HTML der echten Seiten. Alle Namen und Werte sind erfunden.
"""
import json
import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest

import auth
from db import Database, receipts
from db.core import RecordChanged, row_state
from db.invoices import InvoiceCol
from db.matching import as_candidate, candidate_state
from db.receipts import receipt_state
from server import handlers, masks
from server.pages_receipts import PageReceiptEdit, PageReceipts
from server.pages_masterdata import PageSkr
from server.pages_tax_rates import PageTaxRates
from tests import installation
from tests.dom_helpers import calls, Dom
from tests.entry_form_helpers import coa
from tests.entry_form_roundtrip import adopt_row, open_form
from tests.http_client import get, own_origin, post, send
from tests.invoice_world import build_world, make_payload, run_sql, save
from tests.test_mixed_tax_mask import page_of

BOOKING_CHANGED = 'Diese Buchung wurde inzwischen geändert (zum Beispiel in einem zweiten Fenster). Bitte die Seite neu laden – nichts wurde gespeichert.'
RECEIPT_CHANGED = 'Dieser Beleg wurde inzwischen geändert (zum Beispiel in einem zweiten Fenster). Bitte die Seite neu laden – nichts wurde gespeichert.'
INVOICE_CHANGED = 'Die Rechnung wurde inzwischen geändert – bitte die Seite neu laden.'
QUOTE_CHANGED = 'Das Angebot wurde inzwischen geändert – bitte die Seite neu laden.'
DAY = '2026-03-05'


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *args, **kwargs: tmp_db)
    return build_world(tmp_db)


def dump(db):
    with closing(sqlite3.connect(db.db_name)) as con:
        return list(con.iterdump())


def row(db, booking_id):
    booking = db.get_booking_by_id(booking_id)
    return {'text': booking[15], 'number': booking[16], 'coa': booking[8], 'recipient': booking[6], 'amount': booking[11]}


def booking(world, kind):
    """Eine Bankbewegung mit Buchungssatz-Editor, eine mit einem Satz darin, ein eigenständiger Satz – je mit der Art, wie sie geändert wird."""
    db = world.db
    if kind == 'Buchungssatz':
        return db.insert_booking(DAY, -119, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), booking_type='entry', recipient_client='Alt', text='alt')
    bank = db.insert_booking(DAY, -119, account_id=world.bank, booking_type='bank', recipient_client='Alt', text='alt')
    if kind == 'Bewegung mit Satz':
        db.insert_booking(DAY, -119, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), booking_type='entry', parent_booking_id=bank, recipient_client='Alt', text='alt')
    return bank


BOOKINGS = pytest.mark.parametrize('kind', ['Bewegung', 'Bewegung mit Satz', 'Buchungssatz'])


# ── 1. Buchungen ─────────────────────────────────────────────────────────────

@BOOKINGS
def test_an_older_window_does_not_overwrite_a_booking(world, kind):
    db, booking_id = world.db, booking(world, kind)
    older, newer = open_form(db, booking_id)[0], open_form(db, booking_id)[0]

    assert handlers.handle_add_transaction(db, {**newer, 'text': ['richtig'], 'document_nr': ['26B001']})[0] == 303
    stored = dump(db)
    assert handlers.handle_add_transaction(db, {**older, 'recipient': ['Falsch']}) == (400, BOOKING_CHANGED)

    assert dump(db) == stored and row(db, booking_id)['text'] == 'richtig' and row(db, booking_id)['number'] == '26B001'


def test_an_older_window_without_the_editor_is_refused_too(world):
    """Eine Bankbewegung ohne die Zeilen des Editors (ein Konto ohne Nummer im Kontenrahmen): der Weg mit dem automatischen Satz."""
    db, bank = world.db, booking(world, 'Bewegung')
    older = {name: values for name, values in open_form(db, bank)[0].items() if not name.startswith('split_')}
    db.update_booking_text(bank, 'richtig')
    stored = dump(db)
    assert handlers.handle_add_transaction(db, older) == (400, BOOKING_CHANGED) and dump(db) == stored


@BOOKINGS
def test_two_windows_with_the_same_state_both_save(world, kind):
    """Abgelehnt wird nur, wo etwas verloren ginge: Hat das andere Fenster nichts geändert, speichert auch das zweite."""
    db, booking_id = world.db, booking(world, kind)
    older, newer = open_form(db, booking_id)[0], open_form(db, booking_id)[0]

    assert handlers.handle_add_transaction(db, newer)[0] == 303
    assert handlers.handle_add_transaction(db, {**older, 'recipient': ['Neu']})[0] == 303 and row(db, booking_id)['recipient'] == 'Neu'


@BOOKINGS
def test_a_form_without_the_state_saves_without_a_comparison(world, kind):
    db, booking_id = world.db, booking(world, kind)
    form = open_form(db, booking_id)[0]
    del form['loaded_state']
    db.update_booking_text(booking_id, 'anders')
    assert handlers.handle_add_transaction(db, {**form, 'text': ['neu']})[0] == 303 and row(db, booking_id)['text'] == 'neu'


def test_a_changed_entry_of_the_movement_counts_too(world):
    """Das zweite Fenster ändert nur den Satz unter der Bewegung (Konto, Text) – die Zeile der Bank bleibt gleich."""
    db, bank = world.db, booking(world, 'Bewegung mit Satz')
    older, _ = open_form(db, bank)
    entry = db.get_child_bookings_for_bank(bank)[0][0]
    db.update_booking_fields(entry, coa_id=coa(db, 6805), text='richtig')
    stored = dump(db)
    assert handlers.handle_add_transaction(db, older) == (400, BOOKING_CHANGED) and dump(db) == stored


def test_the_state_of_another_booking_is_no_state(world):
    db, booking_id = world.db, booking(world, 'Buchungssatz')
    form = open_form(db, booking_id)[0]
    for wrong in ('0' * 32, 'x', db.booking_state(booking(world, 'Buchungssatz'))):
        assert handlers.handle_add_transaction(db, {**form, 'loaded_state': [wrong], 'text': ['neu']}) == (400, BOOKING_CHANGED)
    assert row(db, booking_id)['text'] == 'alt'


def test_an_older_window_does_not_move_an_entry_to_another_account(world):
    """Der Weg, auf dem zu einem eigenständigen Satz eine Bankbewegung entsteht."""
    db = world.db
    entry = db.insert_booking(DAY, -119, coa_id=coa(db, 6815), booking_type='entry', recipient_client='Alt', text='alt')
    older = open_form(db, entry)[0]
    db.update_booking_text(entry, 'richtig')
    stored = dump(db)
    assert handlers.handle_add_transaction(db, {**older, 'account': [str(world.bank)]}) == (400, BOOKING_CHANGED) and dump(db) == stored
    assert handlers.handle_add_transaction(db, {**open_form(db, entry)[0], 'account': [str(world.bank)]})[0] == 303


def test_adopting_an_entry_in_the_editor_is_no_foreign_change(world):
    db, bank = world.db, booking(world, 'Bewegung')
    entry = booking(world, 'Buchungssatz')
    form, options = open_form(db, bank)
    (option,) = [option for option in options if option['value'] == str(entry)]
    assert handlers.handle_add_transaction(db, adopt_row(form, option))[0] == 303
    assert db.get_booking_by_id(entry)[18] == bank


def unnoticed_columns(db, table, where, record, state):
    """Die Spalten von ``table``, deren Änderung am Datensatz ``record`` seinen Änderungsstand ``state(conn)`` nicht ändert."""
    before, columns = state(None), []
    with closing(sqlite3.connect(db.db_name)) as con:
        for name in [column[1] for column in con.execute(f'PRAGMA table_info({table})')]:
            if name in ('ID', where):
                continue
            con.execute(f'UPDATE {table} SET {name} = ? WHERE {where} = ?', (123456, record))
            if state(con) == before:
                columns.append(name)
            con.rollback()
    return columns


def test_every_column_of_a_booking_counts_except_what_the_mask_leaves_alone(world):
    db, bank = world.db, booking(world, 'Bewegung mit Satz')
    for where in ('ID', 'ParentBooking_ID'):                             # die Bewegung selbst und der Satz in ihrem Editor
        assert unnoticed_columns(db, 'Bookings', where, bank, lambda con: db.booking_state(bank, con)) == ['BookingGroup_ID', 'Status', 'AutoMirror', 'SourceGroup']


ENTRY = dict(amount=-107, tax_rate=0.07, tax_amount=-7, text='richtig', document_number='26B001', recipient_client='Neu', date_booking='2026-03-06')


@pytest.mark.parametrize('field', [*ENTRY, 'coa_id', 'counter_coa_id'])
def test_an_older_window_does_not_reset_an_entry_it_assigns(world, field):
    """Die Auswahl „vorhandene Buchung zuordnen“ trägt die Werte vom Öffnen der Seite, und das Speichern schreibt sie an den Satz: Hat ihn ein anderes Fenster geändert,
    stünden sonst alter Betrag und neue Steuer nebeneinander."""
    db, bank, entry = world.db, booking(world, 'Bewegung'), booking(world, 'Buchungssatz')
    db.update_booking_fields(entry, tax_rate=0.19, tax_amount=-19)
    form, options = open_form(db, bank)
    (option,) = [option for option in options if option['value'] == str(entry)]
    db.update_booking_fields(entry, **{field: {**ENTRY, 'coa_id': coa(db, 6805), 'counter_coa_id': None}[field]})
    stored = dump(db)

    refused = handlers.handle_add_transaction(db, adopt_row(form, option))

    assert refused == (400, 'Zeile 1: Diese Buchung wurde inzwischen geändert. Bitte die Seite neu laden.') and dump(db) == stored
    without = adopt_row(form, option, split_state='')                       # ohne Stand wird nicht verglichen
    assert handlers.handle_add_transaction(db, without)[0] == 303 and db.get_booking_by_id(entry)[18] == bank


def test_the_entry_in_the_choice_and_the_stored_row_have_one_state(world):
    """Die Auswahl liest einige Spalten, das Speichern die ganze Zeile: Beide ergeben denselben Stand."""
    db = world.db
    for values in (dict(), dict(tax_rate=0.19, tax_amount=-19), dict(tax_rate=0, tax_amount=0), dict(text=None, document_number=''), dict(amount=-119.005, recipient_client=None)):
        db.update_booking_fields(booking(world, 'Buchungssatz'), **values)
    candidates = db.get_unlinked_entry_bookings()
    assert len(candidates) == 5
    for candidate in candidates:
        assert candidate_state(candidate) == candidate_state(as_candidate(db.get_booking_by_id(candidate[0])))
    assert len({candidate_state(candidate) for candidate in candidates}) == 5


def test_of_two_windows_that_save_at_the_same_moment_one_wins(world):
    db, booking_id = world.db, booking(world, 'Buchungssatz')
    forms = [{**open_form(db, booking_id)[0], 'text': [text]} for text in ('eins', 'zwei')]
    gate, answers = threading.Barrier(2), []

    def save_form(form):
        gate.wait()
        answers.append(handlers.handle_add_transaction(db, form)[0])
    threads = [threading.Thread(target=save_form, args=(form,)) for form in forms]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(answers) == [303, 400] and row(db, booking_id)['text'] in ('eins', 'zwei')


def watch_lock(monkeypatch, db, owner, name):
    """Hält die Anfrage schon die Schreibsperre, wenn sie den Stand vergleicht (``owner.name``)? Sonst könnte ein anderes Fenster dazwischen speichern."""
    compare, locked = getattr(owner, name), []

    def comparing(*args, **kwargs):
        with closing(sqlite3.connect(db.db_name, timeout=0)) as other:
            try:
                other.execute('BEGIN IMMEDIATE')
                locked.append(False)
            except sqlite3.OperationalError:
                locked.append(True)
        return compare(*args, **kwargs)
    monkeypatch.setattr(owner, name, comparing)
    return locked


@pytest.mark.parametrize('kind, change', [('Bewegung', {}), ('Bewegung', {'split_amount': None}), ('Buchungssatz', {}), ('Buchungssatz', {'account': True})],
                         ids=['mit-Editor', 'ohne-Editor', 'Satz', 'Satz-auf-anderes-Konto'])
def test_a_booking_is_compared_under_the_write_lock(world, monkeypatch, kind, change):
    db, booking_id = world.db, booking(world, kind)
    form = open_form(db, booking_id)[0]
    if 'split_amount' in change:
        form = {name: values for name, values in form.items() if not name.startswith('split_')}
    if 'account' in change:
        db.update_booking_fields(booking_id, counter_coa_id=None)
        form = {**open_form(db, booking_id)[0], 'account': [str(world.bank)]}
    locked = watch_lock(monkeypatch, db, Database, 'booking_state')
    assert handlers.handle_add_transaction(db, form)[0] == 303 and locked == [True]


# ── 2. Einen Beleg aus der Maske zuordnen ────────────────────────────────────

@pytest.fixture
def site(server_port, auto_login):
    headers = {'Content-Type': 'application/json', 'X-CSRF-Token': auto_login.csrf, 'Origin': own_origin(server_port)}

    def send_json(path, data):
        answer = send(server_port, 'POST', path, headers, json.dumps(data).encode())
        return answer.status, json.loads(answer.text)
    return SimpleNamespace(port=server_port, db=auto_login.db, world=build_world(auto_login.db), csrf=auto_login.csrf, json=send_json,
                           post=lambda path, **form: post(server_port, path, form=form, csrf=auto_login.csrf))


def test_attaching_a_receipt_tells_the_mask_its_new_state(site):
    """Die Buchung übernimmt die Nummer des Belegs: Der Stand der Maske, aus der zugeordnet wurde, zieht mit (``txKeepState``) – sonst hielte ihr Speichern sie für veraltet."""
    db = site.db
    bank = db.insert_booking(DAY, -119, account_id=site.world.bank, booking_type='bank', text='alt')
    db.insert_receipt('26B007', DAY, 'Rechnung', None, '')
    receipt = db.get_receipt_by_number('26B007')[0]
    form = open_form(db, bank)[0]

    status, answer = site.json('/bookings/link-document', {'bookingId': bank, 'documentId': receipt})

    assert status == 200 and answer['numberTaken'] is True
    assert answer['stateBefore'] == form['loaded_state'][0] and answer['stateAfter'] == db.booking_state(bank) != answer['stateBefore']
    again = site.json('/bookings/link-document', {'bookingId': bank, 'documentId': receipt})[1]
    assert again['stateBefore'] == again['stateAfter'] == answer['stateAfter']           # nichts mehr zu übernehmen


def test_an_older_window_no_longer_empties_the_number_of_an_attached_receipt(site):
    db = site.db
    bank = db.insert_booking(DAY, -119, account_id=site.world.bank, booking_type='bank', text='alt')
    db.insert_receipt('26B007', DAY, 'Rechnung', None, '')
    older = open_form(db, bank)[0]
    site.json('/bookings/link-document', {'bookingId': bank, 'documentId': db.get_receipt_by_number('26B007')[0]})

    refused = site.post('/transactions/add', **{name: values for name, values in older.items()})
    assert (refused.status, refused.text) == (400, BOOKING_CHANGED) and db.get_booking_by_id(bank)[16] == '26B007'


# ── 3. Belege ────────────────────────────────────────────────────────────────

def receipt(db, **over):
    values = dict(number='26B001', date=DAY, filename='Quittung', path=None, info='')
    db.insert_receipt(*{**values, **over}.values())
    return db.fetch_receipts()[-1]


def receipt_form(page, receipt_row):
    """Was die Seite für diesen Beleg abschickt – die Liste füllt ihr Formular aus der Zeile (``editReceiptFromRow``)."""
    return dict(id=str(receipt_row[0]), number=receipt_row[1], date=receipt_row[2] or '', filename=receipt_row[3], info=receipt_row[5] or '', loaded_state=page)


def state_in_list(db, receipt_id):
    (line,) = [tag for tag in Dom(PageReceipts(db, '2026-01-01', '2026-12-31')).all('tr') if tag.get('data-id') == str(receipt_id)]
    return line['data-state']


def state_on_page(db, receipt_id):
    return Dom(PageReceiptEdit(db, receipt_id)).one('input', name='loaded_state')['value']


@pytest.mark.parametrize('read', [state_in_list, state_on_page], ids=['Liste', 'Seite'])
def test_an_older_window_does_not_reset_the_number_of_a_receipt(tmp_db, read):
    """Das neuere Fenster legt den Beleg ins Vorjahr, er bekommt eine andere Nummer. Das ältere ändert nur die Info: Seine Nummer sähe aus wie von Hand geändert, und
    ein inzwischen hochgeladener Beleg trüge dieselbe."""
    old = receipt(tmp_db)
    form = receipt_form(read(tmp_db, old[0]), old)
    assert handlers.handle_update_receipt(tmp_db, {name: [value] for name, value in {**form, 'date': '2025-03-05'}.items()})[0] == 303
    stored = dump(tmp_db)

    assert handlers.handle_update_receipt(tmp_db, {name: [value] for name, value in {**form, 'info': 'neu'}.items()}) == (400, RECEIPT_CHANGED)

    assert dump(tmp_db) == stored and tmp_db.get_receipt_by_id(old[0])[1:3] != old[1:3]


def test_a_receipt_that_is_gone_is_reported(tmp_db):
    old = receipt(tmp_db)
    form = receipt_form(state_on_page(tmp_db, old[0]), old)
    tmp_db.delete_receipt(old[0])
    stored = dump(tmp_db)
    refused = handlers.handle_update_receipt(tmp_db, {name: [value] for name, value in {**form, 'info': 'neu'}.items()})
    assert refused == (400, 'Diesen Beleg gibt es nicht (mehr). Es ist nichts gespeichert.') and dump(tmp_db) == stored
    assert Dom(PageReceipts(tmp_db, None, None)).one('input', id='editId')['autocomplete'] == 'off'                 # wie der Stand (``masks.state_field``)


def test_a_receipt_is_compared_under_the_write_lock(tmp_db, monkeypatch):
    old = receipt(tmp_db)
    form = receipt_form(state_on_page(tmp_db, old[0]), old)
    locked = watch_lock(monkeypatch, tmp_db, receipts, 'receipt_state')
    assert handlers.handle_update_receipt(tmp_db, {name: [value] for name, value in form.items()})[0] == 303 and locked == [True]


def test_a_receipt_nobody_changed_is_saved(tmp_db):
    old = receipt(tmp_db)
    form = receipt_form(state_on_page(tmp_db, old[0]), old)
    for info in ('neu', 'neuer'):
        form['loaded_state'] = state_on_page(tmp_db, old[0])
        assert handlers.handle_update_receipt(tmp_db, {name: [value] for name, value in {**form, 'info': info}.items()}) == (303, '/receipts')
        assert tmp_db.get_receipt_by_id(old[0])[5] == info
    del form['loaded_state']                                       # ohne Stand wird nicht verglichen
    assert handlers.handle_update_receipt(tmp_db, {name: [value] for name, value in form.items()})[0] == 303


def test_the_database_layer_refuses_before_it_writes(tmp_db):
    old = receipt(tmp_db)
    stored = dump(tmp_db)
    with pytest.raises(RecordChanged):
        tmp_db.update_receipt(old[0], '26B009', '2025-01-01', 'x', 'y', loaded_state=receipt_state(old[:5] + ('anders',)))
    assert dump(tmp_db) == stored


DATES = ['', '05.03.2026', '0026-03-05', '2026-02-30', 'heute']
NO_DATE = 'Bitte ein gültiges Belegdatum angeben.'


@pytest.mark.parametrize('date', DATES)
def test_a_receipt_without_a_date_is_refused(tmp_db, date):
    """Die Liste zeigt immer einen Zeitraum: Ein Beleg ohne Datum stünde nirgends – etwa nach einem zweiten Klick auf der neu geladenen, leeren Maske."""
    assert handlers.handle_add_receipt(tmp_db, {'date': [date], 'number': ['26B001']}) == (400, NO_DATE) and tmp_db.fetch_receipts() == []
    old = receipt(tmp_db)
    form = {name: [value] for name, value in {**receipt_form('', old), 'date': date}.items()}
    assert handlers.handle_update_receipt(tmp_db, form) == (400, NO_DATE) and tmp_db.fetch_receipts() == [old]


def test_an_old_receipt_without_a_date_can_still_be_changed(tmp_db):
    """Geprüft wird nur, was sich ändert: Ein Bestand ohne Datum lässt sich weiter umbenennen."""
    for stored in (None, '', '05.03.2024'):
        old = receipt(tmp_db, date=stored)
        form = {name: [value] for name, value in {**receipt_form('', old), 'info': 'neu'}.items()}
        assert handlers.handle_update_receipt(tmp_db, form)[0] == 303 and tmp_db.get_receipt_by_id(old[0])[5] == 'neu'


def test_the_browser_asks_for_the_date(tmp_db):
    assert 'required' in Dom(PageReceipts(tmp_db, None, None)).one('input', id='editDate')


# ── 4. Rechnung und Angebot ──────────────────────────────────────────────────

def quote_data(world, **over):
    return {'quoteNumber': '26A900', 'quoteDate': DAY, 'customerId': world.cust, 'ownCompanyId': world.own, 'taxRate': 0.19, 'items': make_payload(world)['items'], **over}


def store(kind, world, **over):
    if kind == 'invoice':
        return save(make_payload(world, **over))
    return json.loads(handlers.handle_quote_save(json.dumps(quote_data(world, **over)).encode()))


def state_of_page(kind, world, document_id):
    return Dom(page_of(kind, world, document_id)).one('input', id='loaded_state')['value']


KINDS = pytest.mark.parametrize('kind, sentence', [('invoice', INVOICE_CHANGED), ('quote', QUOTE_CHANGED)], ids=['Rechnung', 'Angebot'])
NEW_ITEM = {'position': 3, 'quantity': 1, 'unit': 'C62', 'description': 'Dazugekommen', 'unitPrice': 900.0, 'taxRate': 19}


@KINDS
def test_an_older_window_does_not_drop_the_items_of_a_newer_one(world, kind, sentence):
    document_id = store(kind, world)[f'{kind}_id']
    own_id = {f'{kind}Id': document_id}
    opened = state_of_page(kind, world, document_id)
    items = make_payload(world)['items'] + [NEW_ITEM]
    assert store(kind, world, **own_id, items=items, loadedState=opened)['success'] is True
    stored = dump(world.db)

    assert store(kind, world, **own_id, loadedState=opened) == {'success': False, 'error': sentence}

    assert dump(world.db) == stored and len(world.db.get_invoice_items(document_id)) == 3


@KINDS
def test_the_answer_carries_the_state_for_the_next_save_of_the_same_mask(world, kind, sentence):
    """Bis die Seite neu geladen ist, speichert dieselbe Maske mit dem Stand aus der Antwort weiter."""
    answer = store(kind, world, maskId=masks.new_id())
    own_id = {f'{kind}Id': answer[f'{kind}_id']}
    assert answer['loadedState'] == state_of_page(kind, world, answer[f'{kind}_id'])
    for quantity in (2, 3, 4):
        items = make_payload(world)['items']
        items[0]['quantity'] = quantity
        answer = store(kind, world, **own_id, items=items, loadedState=answer['loadedState'])
        assert answer['success'] is True
    assert world.db.get_invoice_items(own_id[f'{kind}Id'])[0][5] == 4


@KINDS
def test_a_save_without_changes_changes_no_state(world, kind, sentence):
    document_id = store(kind, world)[f'{kind}_id']
    opened = state_of_page(kind, world, document_id)
    for _ in range(2):                                     # auch das zweite Fenster darf speichern: Geändert hat das erste nichts
        assert store(kind, world, **{f'{kind}Id': document_id}, loadedState=opened)['success'] is True
    assert state_of_page(kind, world, document_id) == opened


@KINDS
def test_a_document_is_compared_and_its_new_state_read_under_the_write_lock(world, monkeypatch, kind, sentence):
    document_id = store(kind, world)[f'{kind}_id']
    opened = state_of_page(kind, world, document_id)
    locked = watch_lock(monkeypatch, world.db, Database, 'invoice_state')
    assert store(kind, world, **{f'{kind}Id': document_id}, loadedState=opened)['success'] is True and locked == [True, True]


@KINDS
def test_status_and_stored_files_are_no_change_of_the_content(world, kind, sentence):
    """Ein PDF erzeugen oder den Status setzen: Die Maske schreibt beides nicht, sie kann es also auch nicht überschreiben."""
    document_id = store(kind, world)[f'{kind}_id']
    opened = state_of_page(kind, world, document_id)
    (handlers.handle_invoice_pdf_generate if kind == 'invoice' else handlers.handle_quote_pdf_generate)(document_id)
    assert world.db.get_invoice_by_id(document_id)[InvoiceCol.PDF_PATH]
    if kind == 'invoice':
        assert json.loads(handlers.handle_update_invoice_status(json.dumps({'invoice_id': document_id, 'status': 'finalized'}).encode())[1])['success'] is True
    else:
        assert handlers.handle_update_quote_status(json.dumps({'quote_id': document_id, 'status': 'accepted'}).encode())[0] == 200
    assert world.db.invoice_state(document_id) == opened
    assert store(kind, world, **{f'{kind}Id': document_id}, loadedState=opened)['success'] is True


@KINDS
def test_every_field_of_the_document_counts(world, kind, sentence):
    """Jede Spalte, die das Speichern der Maske schreibt, gehört zum Stand – sonst ginge ihre Änderung unbemerkt verloren. Nur die Zusatzzeilen nicht: Sie kommen nie aus der Maske, sondern
    beim Speichern aus dem Kontakt, und ein geänderter Kontakt trägt sie in ältere Belege ein (``test_address_line.py``)."""
    document_id = store(kind, world)[f'{kind}_id']
    db, state = world.db, lambda con: world.db.invoice_state(document_id, con)
    assert unnoticed_columns(db, 'InvoiceItems', 'InvoiceId', document_id, state) == []
    assert unnoticed_columns(db, 'Invoices', 'ID', document_id, state) == ['Status', 'PDFPath', 'XMLPath', 'CreatedAt', 'UpdatedAt', 'SentAt', 'QuoteStatusBefore',
                                                                              'SellerAddressLine', 'BuyerAddressLine']


def test_the_state_of_a_missing_document_and_booking_is_none(tmp_db):
    assert tmp_db.invoice_state(1) is None and tmp_db.booking_state(1) is None


def test_a_deleted_document_is_reported_as_missing(world):
    document_id = store('invoice', world)['invoice_id']
    opened = world.db.invoice_state(document_id)
    world.db.delete_draft_invoice(document_id)
    assert store('invoice', world, invoiceId=document_id, loadedState=opened) == {'success': False, 'error': 'Rechnung nicht gefunden.'}


def test_the_state_tells_values_apart_that_look_alike():
    rows = [[(1,)], [('1',)], [(1.0,)], [(None,)], [('None',)], [(b'1',)], [(1,), (1,)], [(1, 1)], []]
    assert len({row_state(row) for row in rows}) == len(rows)
    assert row_state([['Straße', 1.5, None]]) == row_state([('Straße', 1.5, None)]) and row_state([('\\ud800',)])


# ── 5. Ein anderes Fenster speichert, während die Seite entsteht ─────────────

def meanwhile(monkeypatch, name, change):
    """Unmittelbar bevor die Seite den Änderungsstand liest (``Database.<name>``), speichert ein anderes Fenster (``change``)."""
    read, seen = getattr(Database, name), []

    def reading(self, *args, **kwargs):
        if not seen:
            seen.append(True)                              # auch das Speichern liest den Stand
            change()
        return read(self, *args, **kwargs)
    monkeypatch.setattr(Database, name, reading)


@BOOKINGS
def test_a_page_never_shows_older_values_than_its_state_of_a_booking(world, monkeypatch, kind):
    """Läse sie den Stand nach den Werten, trüge sie die alten Werte mit dem neuen Stand – und überschriebe die Änderung doch."""
    db, booking_id = world.db, booking(world, kind)
    meanwhile(monkeypatch, 'booking_state', lambda: db.update_booking_text(booking_id, 'richtig'))
    form = open_form(db, booking_id)[0]
    assert form['text'] == ['richtig'] and form['loaded_state'] == [db.booking_state(booking_id)]


@KINDS
def test_a_page_never_shows_older_values_than_its_state_of_a_document(world, monkeypatch, kind, sentence):
    document_id = store(kind, world)[f'{kind}_id']

    def change():
        run_sql(world.db, 'UPDATE Invoices SET DeliveryDate = ? WHERE ID = ?', '2026-02-01', document_id)
        run_sql(world.db, 'UPDATE InvoiceItems SET Description = ? WHERE InvoiceId = ? AND Position = 1', 'Richtig', document_id)
    meanwhile(monkeypatch, 'invoice_state', change)
    page = Dom(page_of(kind, world, document_id))
    assert page.one('input', id='delivery_date')['value'] == '2026-02-01'
    assert [tag['value'] for tag in page.all('input') if tag.get('class') == 'item-description'][0] == 'Richtig'
    assert page.one('input', id='loaded_state')['value'] == world.db.invoice_state(document_id)


# ── 6. Umschalter ────────────────────────────────────────────────────────────

def test_switching_a_tax_rate_off_twice_leaves_it_off(site):
    entry = site.db.fetch_tax_rates()[1]
    link = f'/masterdata/taxrates/toggle?id={entry.id}&on=0'
    assert f"appPost('{link}')" in calls(PageTaxRates(site.db))
    for _ in range(2):
        assert site.post(link).status == 303 and site.db.get_tax_rate(entry.id).active is False
    assert f"appPost('{link[:-1]}1')" in calls(PageTaxRates(site.db))
    for _ in range(2):
        assert site.post(link[:-1] + '1').status == 303 and site.db.get_tax_rate(entry.id).active is True


def test_hiding_an_account_twice_leaves_it_hidden(site):
    account = site.db.fetch_chart_of_accounts()[0][0]
    visible = lambda: {line[0]: line[7] for line in site.db.fetch_chart_of_accounts()}[account]
    for on in (0, 1):
        assert f'toggleSkrMenu({account}, {on})' in calls(PageSkr(site.db))
        for _ in range(2):
            assert site.post(f'/masterdata/skr/togglemenu?id={account}&on={on}').status == 303 and visible() == on


@pytest.mark.parametrize('path', ['/masterdata/taxrates/toggle?id=1', '/masterdata/skr/togglemenu?id=1'])
@pytest.mark.parametrize('query', ['', '&on=', '&on=2', '&on=ja', '&on=1&on=0'])
def test_a_switch_without_a_clear_state_changes_nothing(site, path, query):
    stored = dump(site.db)
    refused = site.post(path + query)
    assert (refused.status, refused.text) == (400, 'Ungültige Anfrage.') and dump(site.db) == stored


def test_taking_the_admin_rights_twice_does_not_give_them_back(server_port, auto_login):
    auth.create_user('zweite', installation.PASSWORD, is_admin=True)
    change = lambda **form: post(server_port, '/users/toggle-admin', form={'username': 'zweite', **form}, csrf=auto_login.csrf).headers['Location']
    form = [tag for tag in Dom(get(server_port, '/users').text).all('input') if tag.get('name') == 'admin']
    assert [tag['value'] for tag in form] == ['0']
    for _ in range(2):
        assert 'normaler%20Benutzer' in change(admin='0') and auth.is_admin('zweite') is False
    for _ in range(2):
        assert 'Administrator' in change(admin='1') and auth.is_admin('zweite') is True
    for wrong in ({}, {'admin': ''}, {'admin': '2'}):
        assert 'err=' in change(**wrong) and auth.is_admin('zweite') is True


def test_the_last_administrator_stays_one():
    installation.set_up(auto_login=False, users=(('zweite', False),))
    refused = handlers.handle_user_toggle_admin({'username': [installation.ADMIN], 'admin': ['0']})
    assert 'Der%20letzte%20Administrator' in refused and auth.is_admin(installation.ADMIN) is True
    assert 'normaler%20Benutzer' in handlers.handle_user_toggle_admin({'username': ['zweite'], 'admin': ['0']})        # war nie einer: nichts zu verlieren


def test_a_field_with_no_state_is_empty_and_reads_as_none():
    assert 'value=""' in masks.state_field(None) and masks.loaded_state({}) is None and masks.loaded_state({'loaded_state': ['']}) is None
