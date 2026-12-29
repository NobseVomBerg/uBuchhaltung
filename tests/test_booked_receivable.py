# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine Forderung, die schon auf dem Erlöskonto steht: Ein Import bringt sie als „10000 an 4400“ mit (die Quelle versteuert nach Soll), nicht über das Wartekonto.

Die Zahlung gleicht dann nur noch die Debitoren aus. Daneben steht ein Satz mit dem Erlöskonto auf beiden Seiten: In der EÜR ist er die Einnahme am Tag der Zahlung, in der Summen- und
Saldenliste nimmt er die Steuer aus dem Erlös. Im Stapel für das Steuerbüro fehlt er – dort stehen Erlös und Steuer seit der Forderung. Ob die Umsatzsteuer schon gemeldet ist, weiß die App
nicht: Die Voranmeldung nennt die Zahlung mit eigenem Grund und zählt sie in keiner Kennzahl.

Alle Namen, Nummern und Beträge sind erfundene Testwerte.
"""
import json

import pytest

from db.ustva import UNASSIGNED_REASONS
from server import handlers
from tests.datev_helpers import confirmed_export, raw_fields
from tests.invoice_world import make_invoice, query_rows, run_sql
from tests.test_credit_payout import pay_out
from tests.test_invoice_refund import FORM_LIQUID, FORM_PURPOSE, FORM_TRANSFER, coa, comparable, euer_on, outgoing, refund
from tests.test_invoice_reissue import TODAY, findings, payment_rows, reissue, standing
from tests.test_invoice_storno import DEBTORS, NO_SKONTO, ONE_ITEM, WAITING, cancel, sent, set_invoice_status, world          # noqa: F401 – ``world`` ist eine Fixture
from tests.test_mixed_tax_locks import MIXED_ITEMS

NUMBER = 'R-100'
BOOKED, PAID = '2026-06-07', '2026-07-10'
GROSS, TAX = 1190000, 190000


def receivable(w, *rows, number=NUMBER, source='Q-1', day=BOOKED):
    """Sätze einer Forderung: ``(Konto, Gegenkonto, Betrag, Steuer, Satz)`` in Euro, ohne Bankbewegung."""
    for account, counter, amount, tax, rate in rows:
        for wanted in {account, counter}:
            w.db._ensure_standard_coa(wanted, 'Konto der Quelle')
        booking = w.db.insert_booking(day, amount, coa_id=coa(w.db, account), counter_coa_id=coa(w.db, counter), tax_rate=rate, tax_amount=tax, document_number=number,
                                      booking_type='entry', entry_form=FORM_TRANSFER)
        run_sql(w.db, 'UPDATE Bookings SET SourceGroup = ? WHERE ID = ?', source, booking)


def imported(w, account=4400, net=100.0, number=NUMBER, **over):
    """Eine versendete Rechnung mit 19 %, deren Forderung ein Import direkt auf ``account`` gebucht hat."""
    w.db._receivable_accounts(0.19)                                                  # 10000 und 4405 gibt es
    invoice = make_invoice(w, 'sent', number=number, items=[dict(ONE_ITEM[0], unitPrice=net)], dueDate='2999-12-31', **{**NO_SKONTO, **over})
    receivable(w, (DEBTORS, account, round(net * 1.19, 2), round(net * .19, 2), .19), number=number)
    return invoice


def incoming(w, amount, day=PAID):
    return w.db.insert_booking(day, amount, booking_type='bank', account_id=w.bank, recipient_client='Malermeister Pinsel')


def link(w, invoice, bank, **extra):
    """„Als Zahlung zuordnen“ auf der Rechnungsseite."""
    assert handlers.handle_link_invoice_payment(json.dumps({'invoice_id': invoice, 'transaction_id': bank, **extra}).encode()) == (200, f'/invoice/view?id={invoice}')


def paid(w, invoice, amount=119.0, day=PAID, **extra):
    bank = incoming(w, amount, day)
    link(w, invoice, bank, **extra)
    return bank


def balances(db, month=12):
    """Summen- und Saldenliste Ende ``month`` 2026: Konto → Saldo (Soll minus Haben), nur Konten mit Saldo."""
    return {account.number: account.closing for group in db.get_susa(2026, month).groups for account in group.accounts if account.closing}


def stack(db):
    """Die Zeilen des Stapels für das Steuerbüro: (Konto, Gegenkonto, S/H, Betrag)."""
    lines = confirmed_export(db, '2026-01-01', '2026-12-31')[0].decode('cp1252').split('\r\n')[2:]
    return [(int(fields[6]), int(fields[7]), fields[1].strip('"'), fields[0]) for fields in map(raw_fields, filter(None, lines))]


def unassigned(db, month):
    return [(group.key, group.net, group.tax) for group in db.get_ustva(2026, month, 'monat').unassigned]


# ── Zahlung ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('account', [4400, 4300, 4845])
def test_the_payment_is_the_income_of_the_day_and_closes_the_debtor(world, account):
    """Das Erlöskonto ist das der Forderung, auch wenn die App für 19 % ein anderes nähme."""
    db, invoice = world.db, imported(world, account)
    assert euer_on(db, BOOKED) == {}
    bank = paid(world, invoice)
    assert payment_rows(db, NUMBER) == [(1800, DEBTORS, GROSS, None, PAID, FORM_LIQUID), (account, account, GROSS, TAX, PAID, FORM_TRANSFER)]
    assert euer_on(db, PAID) == {account: 100, 3806: 19}
    assert standing(db, invoice) == [('paid', 0)] and findings(db) == []
    assert query_rows(db, 'SELECT c.AccountNumber AS n FROM Bookings b JOIN ChartOfAccounts c ON c.ID = b.COA_ID WHERE b.ID = ?', bank) == [{'n': account}]


def test_the_ledger_and_the_stack_book_the_revenue_once(world):
    db, invoice = world.db, imported(world)
    paid(world, invoice)
    assert balances(db, 6) == {DEBTORS: GROSS, 4400: -GROSS}                         # brutto bis zur Zahlung, wie jede Forderung
    assert balances(db) == {1800: GROSS, 4400: TAX - GROSS, 3806: -TAX}
    assert stack(db) == [(DEBTORS, 4400, 'S', '119,00'), (1800, DEBTORS, 'S', '119,00')]
    exported = query_rows(db, 'SELECT b.EntryForm FROM BookingExports x JOIN Bookings b ON b.ID = x.Booking_ID WHERE b.ParentBooking_ID IS NOT NULL')
    assert exported == [{'EntryForm': FORM_LIQUID}]                                  # vermerkt ist nur, was im Stapel steht


@pytest.mark.parametrize('account', [4400, 6845])
def test_a_row_of_the_source_with_the_same_account_twice_keeps_its_reading(world, account):
    """Eine Umbuchung zwischen zwei Konten der Quelle, die im Kontenrahmen eines sind: Sie hebt sich auf, auch unter einer Bankbewegung, und steht im Stapel, wie die Quelle sie hat."""
    db, bank = world.db, incoming(world, 119.0)
    world.db._receivable_accounts(.19)
    for first, second, amount, tax, rate, form in ((1800, 4400, 119, 19, .19, FORM_LIQUID), (account, account, 50, None, None, FORM_TRANSFER)):
        row = db.insert_booking(PAID, amount, coa_id=coa(db, first), counter_coa_id=coa(db, second), tax_rate=rate, tax_amount=tax, parent_booking_id=bank, booking_type='entry', entry_form=form)
        run_sql(db, "UPDATE Bookings SET SourceGroup = 'Q-1' WHERE ID = ?", row)
    assert euer_on(db, PAID) == {4400: 100, 3806: 19}
    assert (account, account, 'S', '50,00') in stack(db) and 'booked_before' not in [key for key, _net, _tax in unassigned(db, 7)]


def test_the_advance_return_names_the_payment_and_counts_it_nowhere(world):
    db, invoice = world.db, imported(world)
    assert unassigned(db, 6) == [('no_bank', GROSS - TAX, TAX)]                      # die Forderung selbst, solange sie offen ist
    paid(world, invoice)
    report = db.get_ustva(2026, 7, 'monat')
    assert [figure.base for figure in report.figures] == [0, 0] and unassigned(db, 7) == [('booked_before', GROSS - TAX, TAX)]
    assert report.recon_difference == -TAX                                            # die EÜR zählt die vereinnahmte Steuer
    assert [line.number for line in report.unassigned[0].accounts] == [4400] and 'schon' in UNASSIGNED_REASONS['booked_before']


def test_partial_payments_add_up_to_the_invoice(world):
    db, invoice = world.db, imported(world)
    for day, amount in (('2026-07-10', 39.67), ('2026-07-11', 39.67), ('2026-07-12', 50)):
        paid(world, invoice, amount, day)
    assert [row[3] for row in payment_rows(db, NUMBER) if row[5] == FORM_TRANSFER] == [63300, 63300, 63400]
    assert {number: round(total, 2) for number, _name, total in db.get_euer_data('2026-07-01', '2026-07-31')} == {4400: 100, 3806: 19}
    assert standing(db, invoice) == [('paid', 0)] and findings(db) == [] and balances(db)[4400] == TAX - GROSS


def test_a_payment_with_a_cash_discount(world):
    db, invoice = world.db, imported(world, discountPercentage=2, discountDays=14)
    paid(world, invoice, 116.62, skonto=True)
    assert euer_on(db, PAID) == {4400: 100, 4736: -2, 3806: 18.62} and findings(db) == []
    assert balances(db) == {1800: 1166200, 4400: TAX - GROSS, 4736: 20000, 3806: -186200}


def test_an_invoice_with_two_rates(world):
    db = world.db
    world.db._receivable_accounts(.07)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=MIXED_ITEMS, taxMode='mixed', dueDate='2999-12-31', **NO_SKONTO)
    receivable(world, (DEBTORS, 4845, 119, 19, .19), (DEBTORS, 4300, 53.5, 3.5, .07))
    paid(world, invoice, 100)
    paid(world, invoice, 72.5, '2026-07-11')
    assert {number: round(total, 2) for number, _name, total in db.get_euer_data('2026-07-01', '2026-07-31')} == {4845: 100, 4300: 50, 3806: 22.5}
    assert all(row[0] == row[1] for row in payment_rows(db, NUMBER) if row[5] == FORM_TRANSFER)
    assert balances(db) == {1800: 1725000, 4845: -1000000, 4300: -500000, 3806: -190000, 3801: -35000}
    assert standing(db, invoice) == [('paid', 0)] and findings(db) == []


@pytest.mark.parametrize('account', [4400, 4845])
def test_removing_the_payment_restores_everything(world, account):
    db, invoice = world.db, imported(world, account)
    bank = incoming(world, 119.0)
    run_sql(db, "UPDATE Bookings SET RecipientClient = 'Unbekannt' WHERE ID = ?", bank)
    before = comparable(db)
    link(world, invoice, bank)
    assert handlers.handle_delete_invoice_payment(json.dumps({'payment_id': db.get_invoice_payments(invoice)[0][0]}).encode()) == (200, 'ok')
    assert comparable(db) == before


def test_the_account_of_the_source_teaches_nothing(world):
    db = world.db
    paid(world, imported(world, 4845))
    paid(world, sent(world), day='2026-07-11')
    assert euer_on(db, '2026-07-11') == {4400: 100, 3806: 19}


# ── Geld an den Kunden ───────────────────────────────────────────────────────

@pytest.mark.parametrize('row', [(DEBTORS, 4400, -119, -19, .19), (4400, DEBTORS, 119, 19, .19)], ids=['negativ', 'umgekehrt'])
def test_the_payout_of_a_credit_note_closes_the_debtor_too(world, row):
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=[dict(ONE_ITEM[0], unitPrice=-100.0)], dueDate='2999-12-31', **NO_SKONTO)
    receivable(world, row)
    pay_out(world, invoice, outgoing(world, 119.0))
    assert euer_on(db, PAID) == {4400: -100, 3806: -19} and findings(db) == []
    assert balances(db) == {1800: -GROSS, 4400: GROSS - TAX, 3806: TAX}


@pytest.mark.parametrize('account', [4400, 4845])
def test_cancelled_and_refunded_nothing_is_left(world, account):
    """Die Erstattung nimmt den Erlös auf dem Konto der Zahlung zurück."""
    db, invoice = world.db, imported(world, account)
    paid(world, invoice)
    refund(world, cancel(world, invoice, '2026-07-12').storno_id, outgoing(world, 119.0, '2026-07-20'))
    assert euer_on(db, PAID) == {account: 100, 3806: 19} and euer_on(db, '2026-07-20') == {account: -100, 3806: -19}
    assert balances(db) == {} and findings(db) == []


def test_a_refund_never_becomes_input_tax(world):
    """Hat die Quelle auf ein Aufwandskonto weiterberechnet, steht die Erstattung trotzdem auf dem Erlöskonto der App: In Kennzahl 66 gehört nur Vorsteuer aus Eingangsrechnungen."""
    db, invoice = world.db, imported(world, 6845)
    paid(world, invoice)
    refund(world, cancel(world, invoice, '2026-07-12').storno_id, outgoing(world, 119.0, '2026-08-20'))
    report = db.get_ustva(2026, 8, 'monat')
    assert report.input_tax.tax == 0 and report.figures[0].base == TAX - GROSS and sum(total for *_account, total in db.get_euer_data('2026-01-01', '2026-12-31')) == 0


def test_the_payment_stays_with_the_cancelled_invoice(world, monkeypatch):
    """Zu einer importierten Forderung bucht das Stornieren nichts dagegen: Zöge die Zahlung auf die Ersatzrechnung um, stünde der Erlös zweimal in den Büchern."""
    db, invoice = world.db, imported(world)
    paid(world, invoice)
    cancel(world, invoice, TODAY)
    new = reissue(db, invoice, monkeypatch)
    code, answer = set_invoice_status(new, 'sent')
    assert code == 200 and 'die Forderung der stornierten Rechnung steht aus einem Import direkt auf dem Erlöskonto' in answer['hint']
    assert standing(db, new) == [('sent', GROSS)] and len(payment_rows(db, NUMBER)) == 2 and euer_on(db, PAID) == {4400: 100, 3806: 19}
    assert balances(db) == {1800: GROSS, DEBTORS: GROSS, WAITING: -GROSS, 4400: TAX - GROSS, 3806: -TAX}


# ── Was keine solche Forderung ist ───────────────────────────────────────────

def test_a_fee_with_the_number_of_the_invoice_is_not_its_receivable(world):
    """„10000 an 4845“ über 5 € neben einer Rechnung ohne Forderung: Die Zahlung ist der Einzelsatz auf dem Erlöskonto der App."""
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (DEBTORS, 4845, 5, None, None))
    paid(world, invoice)
    assert payment_rows(db, NUMBER) == [(4400, 1800, GROSS, TAX, PAID, FORM_PURPOSE)] and euer_on(db, PAID) == {4400: 100, 3806: 19}
    assert differs(db) == ['Auf Erfolgskonten steht die Forderung mit 5,00 € (#1), die Rechnung lautet über 119,00 €.'] and len(findings(db)) == 1


@pytest.mark.parametrize('account', [WAITING, 4400])
def test_an_older_fee_does_not_hide_the_receivable(world, account):
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (DEBTORS, 4845, 5, None, None), (DEBTORS, account, 119, 19, .19))
    paid(world, invoice)
    assert [row[:2] for row in payment_rows(db, NUMBER)] == [(1800, DEBTORS), (account, 4400)] and euer_on(db, PAID) == {4400: 100, 3806: 19} and findings(db) == []


@pytest.mark.parametrize('amount', [118.99, 50])
def test_a_receivable_on_a_waiting_account_counts_with_any_amount(world, amount):
    """Von dort lässt sich der Erlös immer umbuchen, auch wenn die Quelle weniger gebucht hat; die Gebühr daneben ist keine Forderung."""
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (DEBTORS, 4830, 5, None, None), (DEBTORS, WAITING, amount, 19, .19))
    paid(world, invoice)
    assert [row[:2] for row in payment_rows(db, NUMBER)] == [(1800, DEBTORS), (WAITING, 4400)] and findings(db) == []


def test_a_debtor_against_a_debtor_is_no_receivable(world):
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (DEBTORS, DEBTORS, 119, None, None))
    paid(world, invoice)
    assert [row[:2] for row in payment_rows(db, NUMBER)] == [(4400, 1800)] and findings(db) == []


def differs(db):
    return [text for category, _id, _number, text in findings(db) if category == 'receivable_differs']


@pytest.mark.parametrize('rows, account, total', [
    ([(4400, 118.99)], 4400, '118,99 € (#1)'),
    ([(4400, 119.01)], 4400, '119,01 € (#1)'),
    ([(4400, 124)], 4400, '124,00 € (#1)'),                                          # die Gebühr steht im selben Satz
    ([(4845, 59.5), (4400, 59.5), (4830, 5)], 4845, '124,00 € (#1, #2, #3)'),
    ([(4400, 99), (1370, 20)], 4400, '99,00 € (#1)'),                                # ein durchlaufender Posten
    ([(1370, 20), (4400, 99)], 4400, '99,00 € (#2)'),
    ([(1370, 69), (4400, 50)], 4400, '50,00 € (#2)'),
    ([(4400, 100), (3806, 19)], 4400, '100,00 € (#1)'),                              # Erlös und Steuer getrennt
], ids=['Cent weniger', 'Cent mehr', 'mit Gebühr', 'drei Sätze', 'durchlaufend', 'durchlaufend zuerst', 'meist durchlaufend', 'netto und Steuer'])
def test_another_amount_is_still_the_receivable_and_is_named(world, rows, account, total):
    """Als eigener Erlös gebucht, stünde er zweimal in den Büchern und im Stapel."""
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, *[(DEBTORS, counter, amount, None, None) for counter, amount in rows])
    paid(world, invoice)
    assert [row[:2] for row in payment_rows(db, NUMBER)] == [(1800, DEBTORS), (account, account)] and euer_on(db, PAID) == {account: 100, 3806: 19}
    assert [row[:2] for row in stack(db)] == [*[(DEBTORS, counter) for counter, _amount in rows], (1800, DEBTORS)]
    assert findings(db, invoice) == findings(db) and differs(db) == [f'Auf Erfolgskonten steht die Forderung mit {total}, die Rechnung lautet über 119,00 €.'] and len(findings(db)) == 1


@pytest.mark.parametrize('account, named', [(4830, 'Erfolgskonten'), (1370, 'anderen Konten')])
def test_a_receivable_split_between_a_waiting_account_and_another_is_named(world, account, named):
    """Vom Wartekonto geht der ganze Betrag aufs Erlöskonto, 20 € davon standen nicht dort."""
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (DEBTORS, WAITING, 99, None, None), (DEBTORS, account, 20, None, None))
    paid(world, invoice)
    assert balances(db)[WAITING] == 200000 and [row[-1] for row in findings(db)] == [f'Auf {named} steht die Forderung mit 20,00 € (#2), die Rechnung lautet über 119,00 €.']


def test_a_fee_beside_the_waiting_account_of_a_source_is_no_finding(world):
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (DEBTORS, 3280, 118.99, None, None), (DEBTORS, 4830, 5, None, None))
    paid(world, invoice)
    assert [row[:2] for row in payment_rows(db, NUMBER)] == [(1800, DEBTORS), (3280, 4400)] and differs(db) == []


@pytest.mark.parametrize('first', [True, False], ids=['vorher', 'nachher'])
def test_a_small_part_on_another_account_is_named(world, first):
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    steps = [lambda: receivable(world, (DEBTORS, 3280, 50, None, None)), lambda: paid(world, invoice)]
    for step in steps if first else steps[::-1]:
        step()
    (row,) = query_rows(db, 'SELECT ID FROM Bookings WHERE Amount = 500000')
    assert [entry[:2] for entry in payment_rows(db, NUMBER)] == [(4400, 1800)]
    assert [entry[-1] for entry in findings(db)] == [f"Auf anderen Konten steht die Forderung mit 50,00 € (#{row['ID']}), die Rechnung lautet über 119,00 €."]


def test_a_rebate_without_a_receivable_is_no_finding(world):
    db = world.db
    db._receivable_accounts(.19)
    make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (4736, DEBTORS, 2.38, .38, .19))
    assert findings(db) == []


def test_a_receivable_the_source_has_corrected_counts_with_what_is_left(world):
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (DEBTORS, 4400, 150, None, None), (4400, DEBTORS, 31, None, None))
    paid(world, invoice)
    assert [row[:2] for row in payment_rows(db, NUMBER)] == [(1800, DEBTORS), (4400, 4400)] and findings(db) == []


@pytest.mark.parametrize('row', [(DEBTORS, 4400, -50, None, None), (4400, DEBTORS, 50, None, None)], ids=['negativ', 'umgekehrt'])
def test_a_credit_note_with_another_amount_is_named(world, row):
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=[dict(ONE_ITEM[0], unitPrice=-100.0)], dueDate='2999-12-31', **NO_SKONTO)
    receivable(world, row)
    pay_out(world, invoice, outgoing(world, 119.0))
    assert [entry[-1] for entry in findings(db)] == ['Auf Erfolgskonten steht die Forderung mit -50,00 € (#1), die Rechnung lautet über -119,00 €.']


@pytest.mark.parametrize('other', [(2100, 10), (WAITING, 5), (DEBTORS, 119), (4830, 5)], ids=['privat', 'Wartekonto', 'hebt sich auf', 'Gebühr'])
@pytest.mark.parametrize('first', [True, False])
def test_the_row_with_the_amount_of_the_invoice_is_the_receivable(world, other, first):
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    rows = [(DEBTORS, *other, None, None), (DEBTORS, 4400, 119, 19, .19)]
    receivable(world, *(rows if first else rows[::-1]))
    paid(world, invoice)
    assert [row[:2] for row in payment_rows(db, NUMBER)] == [(1800, DEBTORS), (4400, 4400)] and euer_on(db, PAID) == {4400: 100, 3806: 19} and findings(db) == []


@pytest.mark.parametrize('amount', [119, 118.99])
def test_a_receivable_that_arrives_after_the_payment_is_named(world, amount):
    """Die Zahlung ist als eigener Erlös gebucht: Zuordnung entfernen und neu anlegen."""
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    paid(world, invoice)
    receivable(world, (DEBTORS, 4400, amount, 19, .19))
    assert {'no_settlement', 'transfer_mismatch'} <= {row[0] for row in findings(db)}


def test_two_rates_with_another_cent_are_settled(world):
    db = world.db
    db._receivable_accounts(.19), db._receivable_accounts(.07)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=MIXED_ITEMS, taxMode='mixed', dueDate='2999-12-31', **NO_SKONTO)
    receivable(world, (DEBTORS, 4400, 119, 19, .19), (DEBTORS, 4300, 53.49, 3.5, .07))
    paid(world, invoice, 172.5)
    assert euer_on(db, PAID) == {4400: 100, 4300: 50, 3806: 22.5} and [row[0] for row in findings(db)] == ['receivable_differs']


def test_a_receivable_in_two_rows_counts_with_their_sum(world):
    """Die Quelle hat die Rechnung auf zwei Erlöskonten verteilt: Die Zahlung steht auf dem ersten."""
    db = world.db
    db._receivable_accounts(.19)
    invoice = make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (DEBTORS, 4845, 59.5, 9.5, .19), (DEBTORS, 4400, 59.5, 9.5, .19))
    paid(world, invoice)
    assert euer_on(db, PAID) == {4845: 100, 3806: 19} and balances(db)[1800] == GROSS and DEBTORS not in balances(db) and findings(db) == []


# ── Prüfliste: die Forderung aus zwei Quellen ────────────────────────────────

def twice(db):
    return [text for category, _id, _number, text in findings(db) if category == 'receivable_twice']


@pytest.mark.parametrize('account', [WAITING, 4400])
def test_a_receivable_of_the_app_and_one_of_an_import_are_found(world, account):
    db, invoice = world.db, sent(world, NUMBER)
    assert twice(db) == []
    receivable(world, (DEBTORS, account, 119, 19, .19))
    (text,) = twice(db)
    ids = ', '.join(f"#{row['ID']}" for row in query_rows(db, "SELECT ID FROM Bookings WHERE DocumentNumber = ? AND BookingType = 'entry' ORDER BY ID", NUMBER))
    assert text == f'Die Forderung steht vielleicht 2-mal in den Büchern ({ids}): 238,00 €, die Rechnung lautet über 119,00 €.'
    assert [row[0] for row in findings(db, invoice)] == ['receivable_twice'] == [row[0] for row in findings(db)]


def test_two_imports_brought_it_and_the_payment_hides_nothing(world):
    db = world.db
    invoice = imported(world)
    receivable(world, (DEBTORS, WAITING, 119, 19, .19), source='Q-2')
    assert len(twice(db)) == 1
    paid(world, invoice)
    assert len(twice(db)) == 1 and euer_on(db, PAID) == {4400: 100, 3806: 19}


def test_two_imports_with_another_cent_are_one_finding(world):
    db = world.db
    db._receivable_accounts(.19)
    make_invoice(world, 'sent', number=NUMBER, items=ONE_ITEM, **NO_SKONTO)
    receivable(world, (DEBTORS, 4400, 118.99, 19, .19), (DEBTORS, 4400, 118.99, 19, .19))
    assert [row[0] for row in findings(db)] == ['receivable_twice']


def test_two_of_the_app_are_the_other_finding(world):
    db = world.db
    sent(world, NUMBER)
    receivable(world, (DEBTORS, WAITING, 119, 19, .19), source=None)
    assert [row[0] for row in findings(db)] == ['receivable_mismatch']


@pytest.mark.parametrize('row', [(DEBTORS, WAITING, -119, -19, .19), (WAITING, DEBTORS, 119, 19, .19)], ids=['negativ', 'umgekehrt'])
def test_a_credit_note_booked_twice(world, row):
    db = world.db
    sent(world, NUMBER, items=[dict(ONE_ITEM[0], unitPrice=-100.0)], **NO_SKONTO)
    receivable(world, row)
    assert twice(db) == ['Die Forderung steht vielleicht 2-mal in den Büchern (#1, #2): -238,00 €, die Rechnung lautet über -119,00 €.']


def test_a_cent_less_in_the_second_one_is_found_too(world):
    sent(world, NUMBER)
    receivable(world, (DEBTORS, 4400, 118.99, 19, .19))
    assert len(twice(world.db)) == 1 and differs(world.db) == []


@pytest.mark.parametrize('rows', [
    [(DEBTORS, 4845, 5, None, None)],                                                # eine Mahngebühr
    [(DEBTORS, 4845, 150, None, None)],                                              # höher als die Rechnung
    [(DEBTORS, 4845, 100, None, None)],                                              # fast so hoch
    [(DEBTORS, WAITING, 119, 19, .19), (WAITING, DEBTORS, 119, 19, .19)],            # in der Quelle gebucht und zurückgenommen
    [(4736, DEBTORS, 2.38, .38, .19)],                                               # ein Nachlass
    [(DEBTORS, DEBTORS, 119, None, None)],                                           # hebt sich auf
    [(DEBTORS, 4830, 238, None, None)],                                              # höher als die Rechnung, zusammen das Dreifache
], ids=['Gebühr', 'hoch', 'fast', 'zurückgenommen', 'Nachlass', 'Debitor an Debitor', 'Vielfaches'])
def test_what_is_no_second_receivable(world, rows):
    sent(world, NUMBER)
    receivable(world, *rows)
    assert findings(world.db) == []


# ── Prüfliste: zugeordnet gegen umgebucht, unter einer importierten Bewegung ──

def mismatch(db):
    return [text for category, _id, _number, text in findings(db) if category == 'transfer_mismatch']


@pytest.mark.parametrize('direct', [True, False])
def test_the_free_rest_of_an_imported_movement_pays_an_invoice(world, direct):
    """Unter der Bewegung steht ein Satz der Quelle, den Rest bekommt eine Rechnung der App: Zuordnung und Umbuchung zählen beide."""
    db, invoice = world.db, imported(world) if direct else sent(world, NUMBER)
    bank = incoming(world, 219.0)
    row = db.insert_booking(PAID, 100, coa_id=coa(db, 1800), counter_coa_id=coa(db, 4830) or db._ensure_standard_coa(4830, 'Pfand'), parent_booking_id=bank, booking_type='entry', entry_form=FORM_LIQUID)
    run_sql(db, "UPDATE Bookings SET SourceGroup = 'Q-9' WHERE ID = ?", row)
    link(world, invoice, bank)
    assert findings(db) == []
    run_sql(db, "UPDATE Bookings SET Amount = 1000000 WHERE Status = 'invoice_payment' AND EntryForm = 'transfer'")
    assert mismatch(db) == ['Zugeordnet sind 119,00 €, auf das Erlöskonto umgebucht 100,00 €.']


@pytest.mark.parametrize('direct', [True, False])
@pytest.mark.parametrize('taken', [(FORM_LIQUID,), (FORM_TRANSFER,), (FORM_LIQUID, FORM_TRANSFER)], ids=['Zahlung', 'Umbuchung', 'beide'])
def test_an_import_that_takes_over_the_rows_of_the_app_is_no_finding(world, direct, taken):
    db, invoice = world.db, imported(world) if direct else sent(world, NUMBER)
    paid(world, invoice)
    for form in taken:
        run_sql(db, "UPDATE Bookings SET SourceGroup = 'Q-9' WHERE Status = 'invoice_payment' AND EntryForm = ?", form)
    assert mismatch(db) == []
