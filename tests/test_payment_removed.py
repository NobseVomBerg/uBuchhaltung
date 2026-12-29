# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Nach „Zahlung entfernen“ trägt die Bankbewegung nichts mehr von der Rechnung.

Eine Zuordnung über die Oberfläche trägt an der Bankzeile nach, was leer ist: Kunde, Beleg-Nr., Erlöskonto, Steuersatz und Steuerbetrag der Rechnung. Geht sie wieder,
gehen die Werte mit – sonst zeigten Liste, Maske und Kontakt-Saldo weiter die falsche Rechnung, und die nächste Zuordnung füllt nur, was leer ist. Was inzwischen anders
dasteht, bleibt, und der Kunde bleibt, wenn die Bank ihn nennt; hängt noch eine andere Rechnung an der Bewegung, gelten deren Werte. Ein Beleg an einem Satz der Zahlung
wandert an die Bankbewegung.

Alle Namen, Nummern und Beträge sind erfundene Testwerte.
"""
import json
import sqlite3
from contextlib import closing

import pytest

from server import handlers
from server.pages import script_json
from server.pages_invoice import PAYMENT_CONFIRM_QUESTION, PageInvoice
from tests.dom_helpers import Dom, footer_function
from tests.entry_form_roundtrip import drop_row, open_form, submit
from tests.invoice_world import query_rows, run_sql, set_invoice_status
from tests.shortcuts import link_payment
from tests.test_invoice_refund import NO_NODE, REFUND_RUNNER, _node, coa, outgoing, refund
from tests.test_invoice_storno import cancel, sent, world                          # noqa: F401 – ``world`` ist eine Fixture
from tests.test_invoice_reissue import reissue
from tests.test_mixed_tax_bookings import mixed_sent
from tests.test_mixed_tax_mask import extract_function

TRACES = ('Contact_ID', 'DocumentNumber', 'COA_ID', 'TaxRate', 'TaxAmount')
GONE = 'Diese Zuordnung gibt es nicht mehr – bitte die Seite neu laden.'


def movement(w, amount=150.0, recipient='Unbekannt', **over):
    return w.db.insert_booking('2026-07-01', amount, booking_type='bank', account_id=w.bank, recipient_client=recipient, **over)


def row(db, booking_id):
    (found,) = query_rows(db, 'SELECT * FROM Bookings WHERE ID = ?', booking_id)
    return found


def traces(db, booking_id):
    return tuple(row(db, booking_id)[column] for column in TRACES)


def link(invoice_id, booking_id, amount=None):
    status, text = handlers.handle_link_invoice_payment(json.dumps({'invoice_id': invoice_id, 'transaction_id': booking_id, 'amount_paid': amount}).encode())
    assert status == 200, text


def unlink(db, invoice_id, booking_id):
    (payment,) = query_rows(db, 'SELECT ID FROM InvoicePayments WHERE InvoiceID = ? AND BookingID = ?', invoice_id, booking_id)
    return handlers.handle_delete_invoice_payment(json.dumps({'payment_id': payment['ID']}).encode())


def by_editor(db, invoice_id, booking_id):
    """Das ✕ an den Zeilen der Zahlung im Editor der Bankbewegung, dann „Aktualisieren“."""
    form, _ = open_form(db, booking_id)
    while any(form['split_id']):
        form = drop_row(form, form['split_id'][0])
    submit(db, form)


def by_list(db, invoice_id, booking_id):
    """Der Papierkorb an einem Satz der Zahlung."""
    (first, *_) = query_rows(db, "SELECT ID FROM Bookings WHERE ParentBooking_ID = ? AND Status = 'invoice_payment' ORDER BY ID", booking_id)
    assert handlers.handle_delete_transaction(db, first['ID'])[0] == 303


REMOVALS = {'Rechnungsseite': unlink, 'Editor': by_editor, 'Liste': by_list}


@pytest.mark.parametrize('remove', REMOVALS.values(), ids=REMOVALS)
def test_the_movement_is_as_it_was_before_the_payment(world, remove):
    db, invoice, booking = world.db, sent(world), movement(world)
    before = row(db, booking)
    link(invoice, booking)
    assert traces(db, booking) == (world.cust, 'T-100', coa(db, 4400), 0.19, 239500)
    remove(db, invoice, booking)
    assert row(db, booking) == before and db.get_open_items_for_contact(world.cust)['credits'] == []


def test_the_right_invoice_then_leaves_its_own_traces(world):
    """150 € aus Versehen T-100 (Kunde A) zugeordnet, entfernt, dann T-200 (Kunde B): Das Guthaben über 31 € gehört B, die Rechnung von A ist ganz offen."""
    db, wrong, right, booking = world.db, sent(world), sent(world, 'T-200', customerId=world.cust2), movement(world)
    link(wrong, booking)
    unlink(db, wrong, booking)
    link(right, booking)
    assert traces(db, booking)[:2] == (world.cust2, 'T-200')
    first, second = (db.get_open_items_for_contact(contact) for contact in (world.cust, world.cust2))
    assert (first['saldo'], first['credits']) == (119, []) and (second['saldo'], [credit[5] for credit in second['credits']]) == (-31, [31])


@pytest.mark.parametrize('column, value', [('Contact_ID', None), ('DocumentNumber', 'Auszug 7'), ('COA_ID', 4300), ('TaxRate', 0.07)])
def test_what_somebody_changed_in_the_meantime_stays(world, column, value):
    db, invoice, booking = world.db, sent(world), movement(world)
    link(invoice, booking)
    value = {'Contact_ID': world.cust2, 'COA_ID': coa(db, 4300)}.get(column, value)
    run_sql(db, f'UPDATE Bookings SET {column} = ? WHERE ID = ?', value, booking)
    unlink(db, invoice, booking)
    assert {name: found for name, found in zip(TRACES, traces(db, booking)) if found is not None} == {column: value}


@pytest.mark.parametrize('by_hand', [False, True], ids=['nachgetragen', 'von-Hand'])
def test_the_customer_stays_when_the_bank_names_him(world, by_hand):
    """Das Geld kam von ihm: Es steht danach als sein Guthaben da – auch wenn die Bewegung ihn schon vor der Zuordnung trug."""
    db, invoice, booking = world.db, sent(world), movement(world, 50.0, 'Pinsel Malermeister e.K.', **({'contact_id': world.cust} if by_hand else {}))
    link(invoice, booking)
    unlink(db, invoice, booking)
    assert traces(db, booking) == (world.cust, None, None, None, None)
    assert [row[0] for row in db.get_open_items_for_contact(world.cust)['credits']] == [booking]


@pytest.mark.parametrize('recipient, name', [('BAECKEREI MUELLER', 'Bäckerei Müller'), ('Backerei Muller', 'Bäckerei Müller'), ('Bäckerei Müller', 'Baeckerei Mueller')])
def test_the_bank_may_write_the_umlauts_of_his_name_out(world, recipient, name):
    db, invoice, booking = world.db, sent(world), movement(world, recipient=recipient, contact_id=world.cust)
    run_sql(db, 'UPDATE Contacts SET DisplayName = ? WHERE ID = ?', name, world.cust)
    link(invoice, booking)
    unlink(db, invoice, booking)
    assert traces(db, booking)[0] == world.cust


def test_a_name_that_fits_nobody_names_nobody(tmp_db):
    """Auch dann nicht, wenn es nur einen Kontakt gibt."""
    customer = tmp_db.insert_contact(display_name='Pinsel', company_name='Pinsel')
    run_sql(tmp_db, 'DELETE FROM Contacts WHERE ID <> ?', customer)
    with tmp_db._reading() as conn:
        assert [tmp_db._contact_named(conn, text) for text in ('Pinsel e.K.', 'Schreinerei Eiche', '', None)] == [customer, None, None, None]


@pytest.mark.parametrize('name, text, named', [
    ('Bau AG', 'BAU AG', True), ('Bau AG', 'Bau AG Musterstadt', True), ('Max Öz', 'OEZ, MAX', True), ('Ott Bau GmbH', 'OTT BAU GMBH', True), ('Bau AG', 'Ulm AG', False),
    ('Max Ott', 'Ott', False), ('Ott', 'Otto Feld', False), ('Olm Malermeister', 'Olm AG', False), ('X & Y KG', 'X+Y KG', True), ('X & Y KG', 'Meier Handels GmbH & Co. KG', False),
    ('K. Ott', 'Anna Ott', False), ('Bau 24', 'BAU 24', True), ('Bau 24', 'Bau Meier', False), ('7 & 7 AG', 'Fremd AG', False), ('K', 'K. Meier', False)])
def test_a_short_name_counts_when_it_stands_there_in_full(tmp_db, name, text, named):
    """Wörter unter vier Zeichen zählen sonst nicht mit. Besteht ein Name nur aus solchen, nennt ihn die Bank, wenn er ganz dasteht – die Rechtsform allein genügt nicht."""
    customer = tmp_db.insert_contact(display_name=name, company_name=name)
    with tmp_db._reading() as conn:
        assert tmp_db._contact_named(conn, text) == (customer if named else None)


def test_a_long_word_names_better_than_a_short_name(tmp_db):
    """„Malermeister Bau AG“ ist der Malermeister, nicht die Bau AG."""
    tmp_db.insert_contact(display_name='Bau AG', company_name='Bau AG')
    painter = tmp_db.insert_contact(display_name='Malermeister Bau', company_name='Malermeister Bau')
    with tmp_db._reading() as conn:
        assert tmp_db._contact_named(conn, 'Malermeister Bau AG') == painter


def test_two_contacts_with_the_same_short_name_name_nobody(tmp_db):
    for _ in range(2):
        tmp_db.insert_contact(display_name='Bau AG', company_name='Bau AG')
    with tmp_db._reading() as conn:
        assert tmp_db._contact_named(conn, 'Bau AG') is None


def test_the_spelling_as_it_stands_there_wins(world):
    """Zwei Kunden, deren Namen sich nur im Umlaut unterscheiden."""
    db, invoice, booking = world.db, sent(world), movement(world, recipient='Schröder', contact_id=world.cust)
    run_sql(db, "UPDATE Contacts SET DisplayName = 'Schröder' WHERE ID = ?", world.cust)
    db.insert_contact(display_name='Schroder', company_name='Schroder')
    link(invoice, booking)
    unlink(db, invoice, booking)
    assert traces(db, booking)[0] == world.cust


def test_the_customer_goes_when_the_name_fits_another_one_as_well(world):
    """Zwei Kunden mit demselben Namenswort: Die Bank nennt keinen von beiden sicher – oder den anderen besser."""
    db, invoice = world.db, sent(world)
    db.insert_contact(display_name='Pinsel Handel', company_name='Pinsel Handel')
    for recipient in ('Pinsel', 'Pinsel Handel'):
        booking = movement(world, 50.0, recipient)
        link(invoice, booking)
        unlink(db, invoice, booking)
        assert traces(db, booking)[0] is None, recipient


def test_the_payment_and_the_amount_of_the_movement_go_in_one_save(world):
    """Im Editor die Zeilen der Zahlung entfernt und zugleich den Betrag berichtigt: Auch die Steuer des alten Betrags geht mit."""
    db, invoice, booking = world.db, sent(world), movement(world)
    link(invoice, booking)
    form, _ = open_form(db, booking)
    while any(form['split_id']):
        form = drop_row(form, form['split_id'][0])
    submit(db, {**form, 'amount': ['200']})
    assert row(db, booking)['Amount'] == 2000000 and traces(db, booking) == (None, None, None, None, None)


def test_the_values_of_another_payment_of_the_movement_take_over(world):
    """Eine Überweisung für zwei Rechnungen verschiedener Kunden: Ohne die erste gehört die Bewegung zur zweiten."""
    db, first, second, booking = world.db, sent(world), sent(world, 'T-200', customerId=world.cust2), movement(world, 300.0)
    link(first, booking)
    link(second, booking)
    assert traces(db, booking)[:2] == (world.cust, 'T-100')
    unlink(db, first, booking)
    assert traces(db, booking) == (world.cust2, 'T-200', coa(db, 4400), 0.19, 479000)
    unlink(db, second, booking)
    assert traces(db, booking) == (None, None, None, None, None)


def test_removing_the_second_payment_leaves_the_values_of_the_first(world):
    db, first, second, booking = world.db, sent(world), sent(world, 'T-200', customerId=world.cust2), movement(world, 300.0)
    link(first, booking)
    link(second, booking)
    unlink(db, second, booking)
    assert traces(db, booking)[:2] == (world.cust, 'T-100')


def test_the_customer_stays_while_another_invoice_of_him_hangs_there(world):
    """Auch wenn deren Zuordnung keine Sätze der App hat (Import, Altbestand) und ihre Werte darum nicht an die Stelle treten."""
    db, invoice, other, booking = world.db, sent(world), sent(world, 'T-200'), movement(world, 300.0, contact_id=world.cust)
    link_payment(db, other, booking, 119)
    link(invoice, booking)
    unlink(db, invoice, booking)
    assert traces(db, booking) == (world.cust, None, None, None, None)


def test_an_assignment_that_is_gone_again_leaves_nothing(world):
    """Ein zweites Fenster entfernt sie zwischen dem Zuordnen und dem Nachtragen."""
    db, invoice, booking = world.db, sent(world), movement(world)
    link(invoice, booking)
    unlink(db, invoice, booking)
    db.trace_assignment(invoice, booking, coa(db, 4400))
    assert traces(db, booking) == (None,) * 5


@pytest.mark.parametrize('broken', ['T-100', 'T-200'])
def test_text_as_the_tax_rate_does_not_keep_a_payment_from_being_removed(world, broken):
    """An der Rechnung selbst oder an der anderen an dieser Bewegung – so etwas schreibt nur die SQL-Konsole."""
    db, invoice, other, booking = world.db, sent(world), sent(world, 'T-200'), movement(world, 238.0)
    link(invoice, booking)
    link(other, booking)
    run_sql(db, "UPDATE Invoices SET TaxRate = 'kaputt' WHERE InvoiceNumber = ?", broken)
    assert unlink(db, invoice, booking) == (200, 'ok') and traces(db, booking)[:2] == (world.cust, 'T-200')


def test_an_invoice_with_several_tax_rates_leaves_only_customer_and_number(world):
    db, invoice, booking = world.db, mixed_sent(world), movement(world, 500.0)
    link(invoice, booking)
    assert traces(db, booking)[2:] == (None, None, None) and traces(db, booking)[0] == world.cust
    unlink(db, invoice, booking)
    assert traces(db, booking) == (None, None, None, None, None)


def test_a_refund_takes_its_customer_along(world):
    db, invoice, paid = world.db, sent(world), movement(world, 50.0)
    link(invoice, paid)
    storno, back = cancel(world, invoice, '2026-07-02').storno_id, outgoing(world, 50.0, recipient='Unbekannt')
    link(storno, back)
    assert traces(db, back) == (world.cust, None, None, None, None)
    unlink(db, storno, back)
    assert traces(db, back) == (None, None, None, None, None)


def test_a_broken_amount_does_not_keep_a_payment_from_being_removed(world):
    db, invoice, booking = world.db, sent(world), movement(world)
    link(invoice, booking)
    run_sql(db, "UPDATE Bookings SET Amount = 'kaputt' WHERE ID = ?", booking)
    assert unlink(db, invoice, booking) == (200, 'ok') and traces(db, booking) == (None, None, None, None, None)


def test_an_imported_movement_and_a_payment_without_rows_keep_their_values(world):
    """Was die Quelle eines Imports an der Bewegung nennt, stammt nicht aus der Zuordnung – auch wenn es dieselbe Nummer ist."""
    db, invoice = world.db, sent(world)
    imported, bare = movement(world, 50.0, contact_id=world.cust, document_number='T-100'), movement(world, 20.0, contact_id=world.cust, document_number='T-100')
    run_sql(db, "UPDATE Bookings SET SourceGroup = 'G1' WHERE ID = ?", imported)
    link(invoice, imported)
    link_payment(db, invoice, bare, 20.0)                      # wie ein Import: eine Zuordnung ohne Buchungssätze
    for booking in (imported, bare):
        unlink(db, invoice, booking)
        assert traces(db, booking)[:2] == (world.cust, 'T-100')


def test_after_the_move_to_the_new_invoice_the_movement_names_it(world, monkeypatch):
    db, old, booking = world.db, sent(world), movement(world, 119.0)
    link(old, booking)
    cancel(world, old, '2026-07-02')
    new = reissue(db, old, monkeypatch)
    assert set_invoice_status(new, 'sent')[0] == 200
    (number,) = [found['InvoiceNumber'] for found in query_rows(db, 'SELECT InvoiceNumber FROM Invoices WHERE ID = ?', new)]
    assert traces(db, booking) == (world.cust, number, coa(db, 4400), 0.19, 190000)


def test_so_does_a_movement_that_pays_another_invoice_too(world, monkeypatch):
    """Die Ersatzrechnung tritt an die Stelle der stornierten – nicht die Rechnung des anderen Kunden, die auch an der Bewegung hängt."""
    db, old, other, booking = world.db, sent(world), sent(world, 'T-200', customerId=world.cust2), movement(world, 300.0)
    link(old, booking)
    link(other, booking)
    cancel(world, old, '2026-07-02')
    new = reissue(db, old, monkeypatch)
    assert set_invoice_status(new, 'sent')[0] == 200
    (number,) = [found['InvoiceNumber'] for found in query_rows(db, 'SELECT InvoiceNumber FROM Invoices WHERE ID = ?', new)]
    assert traces(db, booking)[:3] == (world.cust, number, coa(db, 4400))


# ── Belege, zweites Fenster, Netzfehler ──────────────────────────────────────

def receipt(db, number='26B001'):
    db.insert_receipt(number, '2026-07-01', 'Avis', None, '')
    return max(found[0] for found in db.fetch_receipts())


def linked(db):
    with closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT Booking_ID, Document_ID, RelationType FROM BookingDocuments ORDER BY Booking_ID, Document_ID').fetchall()


@pytest.mark.parametrize('remove', REMOVALS.values(), ids=REMOVALS)
def test_a_receipt_at_a_row_of_the_payment_moves_to_the_movement(world, remove):
    db, invoice, booking = world.db, sent(world), movement(world)
    link(invoice, booking)
    first, second = (found['ID'] for found in query_rows(db, 'SELECT ID FROM Bookings WHERE ParentBooking_ID = ? ORDER BY ID', booking))
    one, two = receipt(db), receipt(db, '26B002')
    for child, document, kind in ((first, one, 'receipt'), (second, one, 'other'), (second, two, 'contract'), (booking, two, 'receipt')):
        db.link_booking_to_document(child, document, kind)
    remove(db, invoice, booking)
    assert linked(db) == [(booking, one, 'receipt'), (booking, two, 'receipt')]                 # jeder Beleg einmal, seine Art bleibt


def test_so_does_the_receipt_at_a_row_whose_assignment_is_gone(world):
    """Ein übrig gebliebener Zahlungssatz (die Zuordnung hat jemand an der App vorbei gelöscht)."""
    db, invoice, booking = world.db, sent(world), movement(world)
    link(invoice, booking)
    row_id = query_rows(db, 'SELECT ID FROM Bookings WHERE ParentBooking_ID = ? ORDER BY ID', booking)[0]['ID']
    document = receipt(db)
    db.link_booking_to_document(row_id, document, 'receipt')
    run_sql(db, 'DELETE FROM InvoicePayments')
    assert handlers.handle_delete_transaction(db, row_id)[0] == 303 and linked(db) == [(booking, document, 'receipt')]


def test_the_search_offers_the_movement_instead_of_the_rows_of_its_payment(world):
    db, first, second, booking = world.db, sent(world), sent(world, 'T-200'), movement(world, 238.0)
    link(first, booking)
    link(second, booking)
    receivable = query_rows(db, "SELECT ID FROM Bookings WHERE DocumentNumber = 'T-200' AND ParentBooking_ID IS NULL")[0]['ID']
    found = [hit['id'] for hit in json.loads(handlers.handle_booking_search(db, {'q': ['T-200']})[1])['results']]
    assert sorted(found) == sorted([booking, receivable])                                       # T-200 steht nur an den Sätzen der Bewegung


def test_a_payment_that_is_gone_already_says_so(world):
    """Das zweite Fenster zeigt die Zuordnung noch."""
    db, invoice, booking = world.db, sent(world), movement(world)
    link(invoice, booking)
    (payment,) = query_rows(db, 'SELECT ID FROM InvoicePayments')
    body = json.dumps({'payment_id': payment['ID']}).encode()
    assert handlers.handle_delete_invoice_payment(body)[0] == 200
    assert handlers.handle_delete_invoice_payment(body) == (409, GONE)


@NO_NODE
@pytest.mark.parametrize('name, message', [('deletePayment', 'Die Zahlungsverknüpfung wurde nicht entfernt.'), ('deleteRefund', 'Die Erstattung wurde nicht entfernt.')])
def test_a_removal_that_does_not_reach_the_server_says_so(world, tmp_path, name, message):
    db, invoice, booking = world.db, sent(world), movement(world, 50.0)
    link(invoice, booking)
    if name == 'deleteRefund':
        invoice, booking = cancel(world, invoice, '2026-07-02').storno_id, outgoing(world, 50.0)
        refund(world, invoice, booking)
    script = next(block for block in Dom(PageInvoice(db, {}, invoice)).scripts if f'function {name}(' in block)
    log = _node(tmp_path, footer_function('appErrorText') + extract_function(script, name), REFUND_RUNNER, {'call': f'{name}(5)', 'fields': {}, 'answer': None, 'fail': True})
    assert log['messages'] == [[f'Fehler: {message}', 'error']] and log['reloads'] == 0


def test_the_question_before_the_removal_says_what_goes_with_it(world):
    db, invoice, booking = world.db, sent(world), movement(world, 50.0)
    link(invoice, booking)
    assert script_json(PAYMENT_CONFIRM_QUESTION) in PageInvoice(db, {}, invoice) and 'Beleg-Nr.' in PAYMENT_CONFIRM_QUESTION
