# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Auszahlung einer Gutschrift: Eine ausgehende Bankbewegung gleicht eine versendete Rechnung mit negativem Betrag aus.

Gebucht wird das Spiegelbild einer Zahlung – dieselben Sätze wie bei der Erstattung einer Stornorechnung: „Bank an Debitoren“ und „Wartekonto an Erlöskonto“ mit negativem Betrag, zum
Datum der Bankbewegung. Danach stehen Debitoren und Wartekonto auf 0, Erlös und Umsatzsteuer sind am Zahltag zurückgenommen, und die Gutschrift ist bezahlt. Der Kontakt-Saldo zieht eine
offene Gutschrift ab.

Alle Namen, Nummern und Beträge sind erfundene Testwerte.
"""
import json
import re

import pytest

from db.invoice_payments import (INCOMING_ONLY_MESSAGE, MIXED_PAYOUT_MESSAGE, NO_REVENUE_COA, NOTHING_TO_ASSIGN_MESSAGE, PAYOUT_ONLY_NEGATIVE_MESSAGE,
                                 PAYOUT_ONLY_OUTGOING_MESSAGE, SKONTO_REFUND)
from db.invoice_lock import REOPEN_IMPORTED_MESSAGE
from db.invoices import InvoiceNotDeletable
from server import handlers
from server.pages_contacts import PageContacts
from server.pages_invoice import MOVEMENTS_SHOWN, PAYOUT_CONFIRM_QUESTION, PageInvoice
from tests.dom_helpers import calls, Dom, footer_function
from tests.http_client import get
from tests.invoice_world import build_world, columns, make_invoice, query_rows, run_sql, set_invoice_status
from tests.test_invoice_refund import (CUSTOMER_TEXT, FORM_LIQUID, FORM_PURPOSE, FORM_TRANSFER, NO_NODE, REFUND_RUNNER, _node, coa, comparable, euer_on, outgoing, paid_and_cancelled,
                                       refund)
from tests.test_invoice_reissue import allocations, findings, ledger, payment_rows, standing
from tests.test_invoice_storno import DEBTORS, NO_SKONTO, ONE_ITEM, WAITING, sent, tables, world          # noqa: F401 – ``world`` ist eine Fixture

NUMBER = 'G-100'
EVEN = {DEBTORS: 0, WAITING: 0, 4345: 0, 4400: 0, 4300: 0}


def credit(w, net=-100.0, number=NUMBER, rate=19, **over):
    """Eine versendete Gutschrift, wie die Rechnungsmaske sie anlegt: eine Rechnung mit negativem Preis."""
    return sent(w, number, items=[dict(ONE_ITEM[0], description='Nachlass', unitPrice=net, taxRate=rate)], taxRate=rate / 100, **NO_SKONTO, **over)


def imported(w, account=WAITING):
    """Eine versendete Gutschrift, deren Forderung ein Import gebucht hat: „Konto an Debitoren“ mit positivem Betrag."""
    db, invoice = w.db, make_invoice(w, 'sent', number=NUMBER, items=[dict(ONE_ITEM[0], unitPrice=-100.0)], **NO_SKONTO)
    waiting, debtors = db._receivable_accounts(0.19)
    db.insert_booking('2026-06-07', 119, coa_id=waiting if account == WAITING else coa(db, account), counter_coa_id=debtors, tax_rate=0.19, tax_amount=19, document_number=NUMBER,
                      booking_type='entry', entry_form=FORM_TRANSFER)
    run_sql(db, "UPDATE Bookings SET SourceGroup = 'G1' WHERE DocumentNumber = ?", NUMBER)
    return invoice


def pay_out(w, invoice, booking, amount=None, **extra):
    """„Als Auszahlung zuordnen“ auf der Rechnungsseite."""
    body = {'invoice_id': invoice, 'transaction_id': booking, **({} if amount is None else {'amount_paid': amount}), **extra}
    assert handlers.handle_link_invoice_payment(json.dumps(body).encode()) == (200, f'/invoice/view?id={invoice}')


def refused(w, invoice, booking, message, amount=None, **extra):
    before = tables(w.db)
    body = {'invoice_id': invoice, 'transaction_id': booking, **({} if amount is None else {'amount_paid': amount}), **extra}
    assert handlers.handle_link_invoice_payment(json.dumps(body).encode()) == (400, message)
    assert tables(w.db) == before


# ── Buchen ───────────────────────────────────────────────────────────────────

def test_the_payout_settles_the_credit_note_and_takes_the_revenue_back_on_its_day(world):
    db, invoice, bank = world.db, credit(world), outgoing(world, 119.0)
    assert ledger(db) == {**EVEN, DEBTORS: -1190000, WAITING: 1190000} and euer_on(db, '2026-07-10') == {}
    pay_out(world, invoice, bank)
    assert payment_rows(db, NUMBER) == [(1800, DEBTORS, -1190000, None, '2026-07-10', FORM_LIQUID), (WAITING, 4400, -1190000, -190000, '2026-07-10', FORM_TRANSFER)]
    assert ledger(db) == {**EVEN, 4400: 1190000} and euer_on(db, '2026-07-10') == {4400: -100, 3806: -19}
    assert allocations(db, invoice) == [(bank, -1190000, '2026-07-10')] and standing(db, invoice) == [('paid', 0)]
    assert findings(db) == [] and db.get_unallocated_outgoing_bookings() == []
    (receivable,) = query_rows(db, "SELECT Status FROM Bookings WHERE DocumentNumber = ? AND ParentBooking_ID IS NULL AND BookingType = 'entry'", NUMBER)
    assert receivable == {'Status': 'resolved'}


def test_the_rows_are_those_of_a_refund(world):
    """Eine Gutschrift über 119 € auszuzahlen bucht dasselbe wie die Erstattung einer stornierten, bezahlten Rechnung über 119 € – nur Nummer und Wortlaut sind andere."""
    db = world.db
    _original, storno, _paid = paid_and_cancelled(world, 119.0)
    refund(world, storno, outgoing(world, 119.0))
    pay_out(world, credit(world), outgoing(world, 119.0))
    assert payment_rows(db, NUMBER) == payment_rows(db, '26R001')
    assert [row['Text'] for row in query_rows(db, 'SELECT Text FROM Bookings WHERE DocumentNumber = ? AND ParentBooking_ID IS NOT NULL ORDER BY ID', NUMBER)] == [
        'Auszahlung zu Re. G-100', 'Umb. Auszahlung zu Re. G-100']


def test_partial_payouts_add_up_to_the_tax_of_the_credit_note(world):
    """Anteilig wären es dreimal 6,33 € Steuer – der schließenden fehlte ein Cent."""
    db, invoice = world.db, credit(world)
    first, second, third = outgoing(world, 50.0), outgoing(world, 39.67, '2026-07-11'), outgoing(world, 100.0, '2026-07-12')
    pay_out(world, invoice, first, 39.67)                                             # weniger als an der Bewegung frei ist
    assert standing(db, invoice) == [('partial_payment', -793300)] and findings(db) == []
    pay_out(world, invoice, second)
    pay_out(world, invoice, third, 100)                                               # mehr als offen ist: gekappt
    assert standing(db, invoice) == [('paid', 0)] and [amount for _bank, amount, _day in allocations(db, invoice)] == [-396700, -396700, -396600]
    assert [tax for _coa, _counter, _amount, tax, _day, form in payment_rows(db, NUMBER) if form == FORM_TRANSFER] == [-63300, -63300, -63400]
    assert {row[0]: str(row[5]) for row in db.get_unallocated_outgoing_bookings()} == {first: '10.3300', third: '60.3400'} and findings(db) == []


def test_one_transfer_pays_out_two_credit_notes(world):
    db, bank = world.db, outgoing(world, 178.5)
    first, second = credit(world), credit(world, -50.0, 'G-101')
    pay_out(world, first, bank)
    pay_out(world, second, bank)
    assert standing(db, first, second) == [('paid', 0), ('paid', 0)] and ledger(db) == {**EVEN, 4400: 1785000} and findings(db) == []


def test_removing_the_payout_restores_everything(world):
    db, invoice, bank = world.db, credit(world, dueDate='2999-12-31'), outgoing(world, 119.0, recipient='Unbekannt')
    before = comparable(db)
    pay_out(world, invoice, bank)
    assert query_rows(db, 'SELECT Contact_ID, DocumentNumber, COA_ID, TaxRate FROM Bookings WHERE ID = ?', bank) == [
        dict(Contact_ID=world.cust, DocumentNumber=None, COA_ID=None, TaxRate=None)]      # wie bei der Erstattung nur der Kunde
    assert handlers.handle_delete_invoice_payment(json.dumps({'payment_id': db.get_invoice_payments(invoice)[0][0]}).encode()) == (200, 'ok')
    assert comparable(db) == before


def test_without_a_waiting_account_the_payout_is_one_row_and_the_user_picks_the_revenue_account(world):
    db, invoice, bank = world.db, credit(world, rate=16), outgoing(world, 116.0)
    refused(world, invoice, bank, NO_REVENUE_COA)
    html = box(PageInvoice(db, {}, invoice))
    assert 'id="revenueCoa"' in html and 'Für 16 % ist kein Erlöskonto hinterlegt.' in html and 'künftig' not in html       # eine Auszahlung lehrt keines
    pay_out(world, invoice, bank, revenue_coa_id=coa(db, 4400))
    assert payment_rows(db, NUMBER) == [(4400, 1800, -1160000, -160000, '2026-07-10', FORM_PURPOSE)] and standing(db, invoice) == [('paid', 0)]


@pytest.mark.parametrize('day, account', [('2025-12-30', 4185), ('2026-07-10', 4184)])
def test_without_vat_the_revenue_account_follows_the_day_of_the_payout(world, day, account):
    db = world.db
    invoice = credit(world, showTax=False, invoiceDate='2025-12-01', deliveryDate='2025-12-01')
    pay_out(world, invoice, outgoing(world, 100.0, day))
    assert payment_rows(db, NUMBER)[1][:4] == (4340, account, -1000000, None) and findings(db) == []


def test_a_credit_note_whose_receivable_was_imported_the_other_way_round(world):
    """Ein Import bucht sie als „Wartekonto an Debitoren“ mit positivem Betrag: Auch dann stehen Debitoren und Wartekonto nach der Auszahlung auf 0."""
    db, invoice = world.db, imported(world)
    assert ledger(db) == {**EVEN, DEBTORS: -1190000, WAITING: 1190000}
    pay_out(world, invoice, outgoing(world, 119.0))
    assert ledger(db) == {**EVEN, 4400: 1190000} and findings(db) == []


@pytest.mark.parametrize('account', [4400, 4730])
def test_an_import_that_booked_it_straight_to_a_profit_account(world, account):
    """„Erlöskonto an Debitoren“: Der Erlös ist dort schon zurückgenommen. Die Auszahlung gleicht die Debitoren aus und nennt der EÜR dasselbe Konto (``test_booked_receivable.py``)."""
    db, invoice = world.db, imported(world, account)
    pay_out(world, invoice, outgoing(world, 119.0))
    assert payment_rows(db, NUMBER) == [(1800, DEBTORS, -1190000, None, '2026-07-10', FORM_LIQUID), (account, account, -1190000, -190000, '2026-07-10', FORM_TRANSFER)]
    assert euer_on(db, '2026-07-10') == {account: -100, 3806: -19} and ledger(db)[DEBTORS] == 0 and findings(db) == []


def test_the_status_of_a_credit_note_never_books_an_imported_receivable_again(world):
    """Zurück auf Entwurf geht sie nicht (wie jede Rechnung, deren Buchungen ein Import gebracht hat); storniert und wieder versendet bleibt es bei der einen Forderung."""
    db, invoice = world.db, imported(world)
    before = query_rows(db, 'SELECT * FROM Bookings ORDER BY ID')
    for status in ('draft', 'finalized'):
        code, answer = set_invoice_status(invoice, status)
        assert (code, answer['error']) == (409, REOPEN_IMPORTED_MESSAGE)
    assert [set_invoice_status(invoice, status)[0] for status in ('cancelled', 'sent')] == [200, 200]
    assert query_rows(db, 'SELECT * FROM Bookings ORDER BY ID') == before


def test_an_imported_row_over_another_amount_is_not_the_receivable(world):
    """Ein Nachlass über 10 € mit der Nummer der Gutschrift („4730 an Debitoren“): Beim Versenden entsteht die Forderung trotzdem, und auf Entwurf zurück geht sie auch."""
    db, invoice = world.db, make_invoice(world, number=NUMBER, items=[dict(ONE_ITEM[0], unitPrice=-100.0)], **NO_SKONTO)
    _waiting, debtors = db._receivable_accounts(0.19)
    db.insert_booking('2026-06-07', 10, coa_id=coa(db, 4730), counter_coa_id=debtors, document_number=NUMBER, booking_type='entry', entry_form=FORM_TRANSFER)
    assert set_invoice_status(invoice, 'sent')[0] == 200
    assert ledger(db) == {**EVEN, DEBTORS: -1290000, WAITING: 1190000}
    assert set_invoice_status(invoice, 'draft')[0] == 200
    assert ledger(db) == {**EVEN, DEBTORS: -100000}


def test_an_imported_receivable_in_two_rows_is_one(world):
    db, invoice = world.db, imported(world)
    run_sql(db, 'UPDATE Bookings SET Amount = 700000, TaxAmount = 111800 WHERE DocumentNumber = ?', NUMBER)
    waiting, debtors = db._receivable_accounts(0.19)
    db.insert_booking('2026-06-07', 49, coa_id=waiting, counter_coa_id=debtors, tax_rate=0.19, tax_amount=7.82, document_number=NUMBER, booking_type='entry', entry_form=FORM_TRANSFER)
    before = ledger(db)
    assert set_invoice_status(invoice, 'draft')[0] == 409
    assert [set_invoice_status(invoice, status)[0] for status in ('cancelled', 'sent')] == [200, 200]
    assert ledger(db) == before == {**EVEN, DEBTORS: -1190000, WAITING: 1190000}


def test_a_discount_beside_the_imported_receivable_does_not_hide_it(world):
    db, invoice = world.db, imported(world)
    db.insert_booking('2026-06-07', 10, coa_id=coa(db, 4730), counter_coa_id=coa(db, DEBTORS), document_number=NUMBER, booking_type='entry', entry_form=FORM_TRANSFER)
    before = ledger(db)
    assert [set_invoice_status(invoice, status)[0] for status in ('cancelled', 'sent')] == [200, 200]
    assert ledger(db) == before == {**EVEN, DEBTORS: -1290000, WAITING: 1190000}


def test_a_credit_note_with_an_imported_receivable_stays_even_as_a_draft(world):
    db, invoice = world.db, imported(world)
    run_sql(db, "UPDATE Invoices SET Status = 'draft' WHERE ID = ?", invoice)
    with pytest.raises(InvoiceNotDeletable, match='Forderungsbuchung'):
        db.delete_draft_invoice(invoice)


def test_a_second_receivable_beside_the_imported_one_can_be_deleted(world):
    """Dasselbe Wartekonto trägt sie zweimal, eine ist zu viel: Die der App ist dann nicht gesperrt, auch nicht nach der Auszahlung."""
    db, invoice = world.db, imported(world)
    waiting, debtors = db._receivable_accounts(0.19)
    double = db.insert_booking('2026-06-07', -119, coa_id=debtors, counter_coa_id=waiting, tax_rate=0.19, tax_amount=-19, document_number=NUMBER, booking_type='entry',
                               entry_form=FORM_TRANSFER)
    pay_out(world, invoice, outgoing(world, 119.0))
    db.delete_transaction(double)
    assert ledger(db) == {**EVEN, 4400: 1190000} and findings(db) == []


def test_the_check_names_a_payout_whose_receivable_is_missing(world):
    db, invoice = world.db, credit(world)
    pay_out(world, invoice, outgoing(world, 119.0))
    run_sql(db, "DELETE FROM Bookings WHERE DocumentNumber = ? AND ParentBooking_ID IS NULL AND BookingType = 'entry'", NUMBER)
    (finding,) = db.find_payment_inconsistencies()
    assert finding['category'] == 'settlement_without_receivable' and finding['text'].endswith('auf dem Debitorenkonto steht ein Soll-Überhang.')


def test_rows_of_an_import_without_an_assignment_are_no_finding(world):
    """Ein Textimport bringt die Umbuchung ohne Quellklammer und ohne Zuordnung: Beides gehört dem Import."""
    db, _invoice, bank = world.db, imported(world), outgoing(world, 119.0)
    waiting, _debtors = db._receivable_accounts(0.19)
    db.insert_booking('2026-07-10', -119, coa_id=waiting, counter_coa_id=coa(db, 4400), tax_rate=0.19, tax_amount=-19, document_number=NUMBER, booking_type='entry',
                      entry_form=FORM_TRANSFER, parent_booking_id=bank)
    assert findings(db) == []


def test_a_cancelled_credit_note_loses_its_receivable_with_the_payout(world):
    """Erst storniert, dann die Auszahlung entfernt – derselbe Endstand wie umgekehrt."""
    db, invoice, bank = world.db, credit(world), outgoing(world, 119.0)
    pay_out(world, invoice, bank)
    assert set_invoice_status(invoice, 'cancelled')[0] == 200
    db.unassign_invoice_payment(db.get_invoice_payments(invoice)[0][0])
    assert ledger(db) == EVEN and columns(db, invoice)['Status'] == 'cancelled'


# ── Ablehnen ─────────────────────────────────────────────────────────────────

def test_only_an_outgoing_movement_of_a_sent_credit_note(world):
    db, invoice, bank = world.db, credit(world), outgoing(world, 119.0)
    incoming = db.insert_booking('2026-07-01', 119, booking_type='bank', account_id=world.bank)
    refused(world, invoice, incoming, PAYOUT_ONLY_OUTGOING_MESSAGE)
    refused(world, sent(world), bank, INCOMING_ONLY_MESSAGE)                          # eine Rechnung über einen positiven Betrag nimmt weiter nur Eingänge
    refused(world, invoice, bank, 'Der Betrag muss größer 0 sein.', amount=0)
    refused(world, invoice, bank, SKONTO_REFUND, skonto=True)
    refused(world, invoice, bank, 'Ungültige Parameter', amount=119, exact=True)
    pay_out(world, invoice, bank)
    refused(world, invoice, bank, 'Buchung ist bereits mit dieser Rechnung verknüpft')
    refused(world, invoice, outgoing(world, 10.0), 'Die Rechnung ist bereits bezahlt.')
    refused(world, credit(world, number='G-101'), bank, NOTHING_TO_ASSIGN_MESSAGE)
    for other in (sent(world, 'T-200'), paid_and_cancelled(world, 50.0, number='T-201')[1]):
        assert db.assign_payout(other, outgoing(world, 10.0)).message == PAYOUT_ONLY_NEGATIVE_MESSAGE      # weder eine Rechnung noch eine Stornorechnung


@pytest.mark.parametrize('status, message', [('draft', 'versendet'), ('finalized', 'versendet'), ('cancelled', 'storniert')])
def test_not_before_it_is_sent_and_not_when_it_is_cancelled(world, status, message):
    db, invoice, bank = world.db, credit(world), outgoing(world, 119.0)
    run_sql(db, 'UPDATE Invoices SET Status = ? WHERE ID = ?', status, invoice)
    before = tables(db)
    code, text = handlers.handle_link_invoice_payment(json.dumps({'invoice_id': invoice, 'transaction_id': bank}).encode())
    assert code == 400 and message in text and tables(db) == before


def test_several_tax_rates_are_refused(world):
    db, invoice, bank = world.db, credit(world), outgoing(world, 119.0)
    run_sql(db, 'UPDATE Invoices SET MixedTaxRates = 1 WHERE ID = ?', invoice)
    refused(world, invoice, bank, MIXED_PAYOUT_MESSAGE)


# ── Rechnungsseite und Kontakt ───────────────────────────────────────────────

def box(html):
    return html[html.index('id="refund_box"'):html.index('<script', html.index('id="refund_box"'))]


def offered(html):
    return [int(number) for number in re.findall(r'linkPayment\((\d+), this\)', ' '.join(calls(html)))]


def test_the_page_offers_the_outgoing_movements_and_then_lists_the_payout(world):
    db, invoice = world.db, credit(world)
    exact, other = outgoing(world, 119.0, '2026-01-02', 'Unbekannt'), outgoing(world, 30.0, '2026-08-01', 'Andere')
    html = PageInvoice(db, {}, invoice)
    assert '<h3>Auszahlung</h3>' in box(html) and 'Noch auszuzahlen: 119,00 €' in box(html) and offered(html) == [exact, other]
    assert 'Zahlungsverknüpfungen' not in html and 'Zahlung verbuchen' not in html and 'Erstattung' not in box(html)
    pay_out(world, invoice, exact)
    html = PageInvoice(db, {}, invoice)
    (payment,) = db.get_invoice_payments(invoice)
    assert offered(html) == [] and f'deletePayment({payment[0]})' in calls(box(html)) and '-119,00 €' in box(html) and 'Vollständig ausgezahlt.' in box(html)
    assert json.dumps(PAYOUT_CONFIRM_QUESTION)[1:20] in html


def test_the_page_of_an_unsent_credit_note_says_that_it_comes_first(world):
    invoice = make_invoice(world, 'draft', number=NUMBER, items=[dict(ONE_ITEM[0], unitPrice=-100.0)], **NO_SKONTO)
    outgoing(world, 119.0)
    html = PageInvoice(world.db, {}, invoice)
    assert offered(html) == [] and 'Eine Auszahlung lässt sich erst zuordnen, wenn die Rechnung versendet ist.' in box(html)


def test_the_page_says_when_there_are_more_movements(world):
    invoice, old = credit(world), outgoing(world, 119.0, '2026-01-02')
    for number in range(MOVEMENTS_SHOWN + 2):
        outgoing(world, 10.0 + number, '2026-08-01', 'Andere')
    html = PageInvoice(world.db, {}, invoice)
    assert offered(html)[0] == old and len(offered(html)) == MOVEMENTS_SHOWN and 'Es gibt weitere freie Bankbewegungen.' in html


@NO_NODE
def test_the_script_of_the_page_sends_what_the_route_expects(world, tmp_path):
    invoice, bank = credit(world), outgoing(world, 119.0)
    script = next(block for block in Dom(PageInvoice(world.db, {}, invoice)).scripts if 'function linkPayment(' in block)
    log = _node(tmp_path, footer_function('appErrorText') + script, REFUND_RUNNER, {'call': f'linkPayment({bank}, button)', 'fields': {f'payAmount_{bank}': '119.00'}, 'answer': {'success': True}})
    assert json.loads(log['requests'][0]['init']['body']) == {'invoice_id': invoice, 'transaction_id': bank, 'amount_paid': 119}
    log = _node(tmp_path, footer_function('appErrorText') + script, REFUND_RUNNER, {'call': f'linkPayment({bank}, button)', 'fields': {f'payAmount_{bank}': '119.00'}, 'fail': True})
    assert log['messages'] == [['Fehler: Die Auszahlung konnte nicht zugeordnet werden.', 'error']]


def test_the_balance_of_the_customer_subtracts_an_open_credit_note(world):
    db, invoice, bill = world.db, credit(world), sent(world, 'T-200', items=[dict(ONE_ITEM[0], unitPrice=200.0)])
    items = db.get_open_items_for_contact(world.cust)
    assert [(row[0], row[4]) for row in items['open_invoices']] == [(bill, 238), (invoice, -119)] and items['saldo'] == 119
    html = PageContacts(db, edit_contact_id=world.cust)
    assert '-119,00 €' in html and '119,00 €</span></strong>' in html
    pay_out(world, invoice, outgoing(world, 119.0))
    items = db.get_open_items_for_contact(world.cust)
    assert [row[0] for row in items['open_invoices']] == [bill] and items['saldo'] == 238


def test_an_overpaid_invoice_and_a_storno_are_no_open_credit_notes(world):
    db, bill = world.db, sent(world)
    run_sql(db, 'UPDATE Invoices SET AmountDue = -100000 WHERE ID = ?', bill)
    paid_and_cancelled(world, 50.0, number='T-101')
    items = db.get_open_items_for_contact(world.cust)
    assert items['open_invoices'] == [] and items['saldo'] == -50                     # das Guthaben des Storno-Paares


def test_over_http(server_port, auto_login, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: auto_login.db)
    w = build_world(auto_login.db)
    invoice, bank = credit(w), outgoing(w, 119.0, recipient=CUSTOMER_TEXT)
    assert offered(get(server_port, f'/invoice/edit?id={invoice}').text) == [bank]
    pay_out(w, invoice, bank)
    page = get(server_port, f'/invoice/edit?id={invoice}').text
    assert 'Vollständig ausgezahlt.' in page and '>Bezahlt<' in page
