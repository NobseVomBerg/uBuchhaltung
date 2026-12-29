# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der freie Rest einer Bankbewegung: Dasselbe Geld bezahlt keine zwei Rechnungen.

Vergeben ist eine Bewegung an ihre Buchungssätze und an die Rechnungen, denen sie zugeordnet ist. Meist ist beides dasselbe Geld: Der Satz „Bank an Debitoren“ ist die
Zahlung der Rechnung. Entfernt der Nutzer den importierten Satz (✕ im Editor, Löschen in der Liste), bleibt die Zuordnung an der Bewegung – dann zählt sie zu den Sätzen
dazu, bis sie auf der Rechnungsseite entfernt ist. Zu welcher Zuordnung kein Satz passt, sagt :func:`db.invoice_payments.rows_missing`; hier steht, was das für die Wege
der App heißt: zuordnen, erstatten, Listen, Guthaben, Prüfliste. Alle Namen, Nummern und Beträge sind erfunden.
"""
import contextlib
import random
import sqlite3
from decimal import Decimal

import pytest

from db.invoice_payments import NOTHING_TO_ASSIGN_MESSAGE, REFUND_EXHAUSTED_MESSAGE, rows_missing
from money import to_minor
from server.pages_transactions import PageTransactions
from tests.entry_form_helpers import bank_account, coa, euer, execute, query
from tests.entry_form_roundtrip import add_row, adopt_row, drop_row, open_form, submit
from tests.wiso_bank_helpers import account, line
from tests.wiso_file_helpers import BANK, DEBTORS, NO_GROUP, REVENUE, WisoFile, entry_id, movements, open_amount, parent_of, payments_of, run

GIRO = account(1, BANK, iban='DE00000000000000000001')
DAY = '2026-02-20'
DEBTOR, OFFICE = 10000, 6815


# ── Die Regel ────────────────────────────────────────────────────────────────
# Beträge in ganzen Euro. Ein Satz trägt die Nummer einer Rechnung (Zahl), eine andere Beleg-Nr. (Text) oder keine (``None``)

def lacking(paid, rows, detached=(), **options):
    found = rows_missing({invoice: euro * 10_000 for invoice, euro in paid.items()}, *([(label, euro * 10_000) for label, euro in some] for some in (rows, detached)), **options)
    return {invoice: minor / 10_000 for invoice, minor in found.items()}


@pytest.mark.parametrize('paid, rows, missing', [
    # Die Sätze ergeben, was zugeordnet ist: So schreibt es ein Import, mit und ohne Rechnungsnummer am Satz
    ({1: 81}, [(1, 81), (None, 101)], {}),
    ({1: 81}, [('KA 1', 101), ('KA 2', 81)], {}),
    ({1: 81}, [(1, 50), (1, 31), (None, 101)], {}),
    ({1: 100}, [(None, 60), (None, 25), (None, 40)], {}),
    ({1: 81, 2: 101}, [(None, 101), (None, 81)], {}),
    ({1: 119}, [(None, 119), (None, 119)], {}),
    ({1: 98}, [(1, 100), (None, -2), ('KA 1', 300)], {}),                           # Zahlung abzüglich Gebühr
    ({1: 98}, [('KA 1', 100), ('KA 1', -2), (None, 300)], {}),
    ({1: 100, 2: -50}, [(None, -50), (None, 100)], {}),                             # verrechnete Gutschrift
    ({1: 60, 2: 40}, [(1, 60), (1, 40)], {}),                                       # ein Vorgang, überall die Nummer der ersten Rechnung …
    ({2: 40}, [(1, 60), (1, 40)], {}),                                              # … deren Zuordnung der Nutzer entfernt hat
    ({1: 119, 2: 59}, [(None, 59), (None, 60), (None, 119)], {}),                   # der einzelne Satz geht vor: 59 + 60 wären auch 119
    ({1: 100, 2: 110}, [(None, 60), (None, 40), (None, 50), (None, 50), (None, 50)], {}),    # 60 + 40 ließen für die zweite nichts übrig
    ({1: 60, 2: 40}, [(None, 100)], {}),                                            # ein Satz für beide
    ({1: 0}, [(1, 101)], {}),
    ({}, [(None, 101)], {}),
    # Ein Satz ist gelöscht, geändert oder nie gebucht: Die Zuordnung ist anderes Geld als die Sätze
    ({1: 81}, [], {1: 81}),
    ({1: 81}, [(None, 101)], {1: 81}),
    ({1: 81}, [(1, 101)], {1: 81}),                                                 # der andere Satz trägt dieselbe Nummer
    ({1: 81}, [(1, 80)], {1: 81}),
    ({1: 100}, [(None, 60), (None, 101)], {1: 100}),
    ({1: 81, 2: 40}, [(None, 40), (None, 101)], {1: 81}),
    ({1: 81, 2: 100}, [(None, 60), (None, 40), (None, 300)], {1: 81}),
    ({1: 81, 2: 100}, [(2, 81), (2, 19)], {1: 81}),                                 # alle Sätze mit ihrer Nummer gehen vor
    ({1: 100, 2: 100, 3: 70}, [(None, 60), (None, 40), (None, 50), (None, 20)], {2: 100}),
    ({1: 100, 2: -50}, [(1, 100)], {2: -50}),
    # Sätze mit verschiedenen Beleg-Nummern sind zusammen keine Zahlung
    ({1: 119}, [('KA 1', 60), ('KA 2', 59), ('KA 3', 30)], {1: 119}),
    ({1: 119}, [(1, 60), ('KA 2', 59)], {1: 119}),
    ({1: 119}, [('KA 1', 60), ('KA 2', 30), ('KA 1', 59)], {}),
])
def test_an_assignment_without_its_row_is_missing(paid, rows, missing):
    assert lacking(paid, rows) == missing


@pytest.mark.parametrize('paid, rows, detached, missing', [
    ({1: 81}, [(None, 101)], [(1, 81)], {1: 81}),
    ({1: 81}, [(1, 101)], [(1, 81)], {1: 81}),                                      # beide Sätze mit derselben Nummer
    ({1: 81}, [(None, 101)], [(None, 81)], {1: 81}),
    ({1: 81}, [(None, 81)], [(1, 81)], {1: 81}),                                    # die Nummer sagt, welcher es war …
    ({1: 81}, [(1, 101), (None, 81)], [(1, 81)], {1: 81}),
    ({1: 81}, [(1, 81)], [(None, 81)], {}),
    ({1: 81}, [(1, 81), (1, 19)], [('KA 1', 81)], {}),
    ({1: 81}, [(None, 81)], [(2, 81)], {}),
    ({1: 40, 2: 60}, [('KA 1', 40), (2, 60)], [(2, 40)], {}),
    ({1: 81}, [(None, 81)], [(None, 81)], {1: 81}),                                 # … ohne sie ist Geld im Zweifel nicht frei
    ({1: 81}, [(1, 81)], [(1, 81)], {1: 81}),
    ({1: 81}, [(None, 81)], [(None, 80)], {}),
    ({1: 81, 2: 81}, [(None, 81)], [(2, 81)], {2: 81}),
    ({1: 81, 2: 81}, [(None, 81)], [(None, 81)], {1: 81}),                          # ein gelöster Satz nimmt eine Zuordnung mit, nicht zwei
    ({1: 100}, [(1, 60)], [(1, 40)], {1: 40}),                                      # einer ihrer beiden Sätze
    ({1: 100}, [('KA 1', 60)], [('KA 1', 40)], {1: 40}),
    ({1: 100}, [('KA 1', 60)], [('KA 2', 40)], {1: 100}),
    ({1: 100}, [(None, 60), (None, 40)], [(None, 40)], {1: 40}),
    ({1: 100}, [(None, 100), (None, 40)], [(None, 60)], {}),                        # der andere Erlös ist gelöst: Der einzelne Satz geht vor
    ({1: 60, 2: 40}, [(1, 60)], [(1, 40)], {2: 40}),
    ({1: 81, 2: 40}, [(None, 101)], [(1, 81), (2, 40)], {1: 81, 2: 40}),
    ({1: 81, 2: 40}, [(None, 40)], [(None, 81), (None, 40)], {1: 81, 2: 40}),
    ({1: 100, 2: 100}, [(None, 60), (None, 40), (None, 70), (None, 30)], [(None, 40), (None, 30)], {1: 40, 2: 30}),
    ({1: 60, 2: 40}, [(None, 30)], [(None, 100)], {1: 60, 2: 40}),
    ({1: 100, 2: -50}, [(1, 100)], [(2, -50)], {2: -50}),
])
def test_a_detached_row_says_whose_money_is_missing(paid, rows, detached, missing):
    assert lacking(paid, rows, detached) == missing


@pytest.mark.parametrize('paid, rows, least', [
    ({1: 81}, [(None, 101)], {1: 81}), ({1: 100}, [(None, 60), (None, 101)], {1: 40}), ({1: 100}, [(1, 50), (1, 30), ('KA 1', 60)], {1: 20}),
    ({1: 100}, [('KA 1', 60), ('KA 2', 40)], {}), ({1: 81}, [(1, 100)], {}), ({1: 81}, [('KA 1', 100)], {1: 81}), ({1: 81}, [(1, 100), (2, 30)], {}),
    ({1: 100}, [(None, -5)], {1: 100}), ({1: 100, 2: 90}, [('KA 1', 60)], {1: 40, 2: 30}), ({1: 81}, [(None, 81), (None, 60)], {}), ({1: -50}, [(None, 40)], {1: -50})])
def test_at_least_so_much_is_missing(paid, rows, least):
    """Für die Prüfliste: Ein übriger Satz kann der Rest einer Zahlung sein, von der nur ein Teil gelöscht ist, und ein größerer mit ihrer Nummer enthält sie (der Kunde hat zu viel gezahlt)."""
    assert lacking(paid, rows, at_least=True) == least


def test_whatever_an_import_writes_adds_up():
    """Unberührt fehlt nie etwas, wie die Sätze auch liegen: vier Rechnungen aus bis zu drei Sätzen mit derselben Beleg-Nr. oder ohne eine, dazu andere Erlöse, runde Beträge, die sich auf
    viele Arten ergeben."""
    for seed in range(400):
        rng = random.Random(seed)
        parts = {invoice: [rng.choice([10, 20, 30, 40, 50, 60, 100, 150, -5]) for _ in range(rng.choice([1, 1, 2, 3]))] for invoice in range(1, rng.randint(2, 5))}
        rows = [(label, part) for invoice, some in parts.items() for label in [rng.choice([None, None, invoice, 1, f'KA {invoice}'])] for part in some]
        rows += [(rng.choice([None, 9, f'KO {index}']), rng.choice([10, 20, 40, 60, 100])) for index in range(rng.randint(0, 4))]
        rng.shuffle(rows)
        paid = {invoice: sum(some) for invoice, some in parts.items()}
        assert lacking(paid, rows) == {}, seed


def test_a_payment_for_many_invoices():
    """Eine Sammelzahlung für tausend Rechnungen, jede mit ihrem Satz: Der gelöste und der gelöschte sind genau benannt – auch wo sich aus so vielen Sätzen jeder Betrag ergäbe."""
    paid = {invoice: 10_000 + 7 * invoice for invoice in range(1000)}
    rows = [(None, minor) for minor in paid.values()]
    assert lacking(paid | {1000: 170}, [('Z', 90), *rows, ('Z', 80)]) == {}
    assert lacking(paid, rows[:500] + rows[501:], [rows[500]]) == {500: paid[500]}
    assert lacking(paid, [(f'KA {invoice}', euro) for invoice, euro in paid.items() if invoice != 500]) == {500: paid[500]}
    many = [(f'KA {index}', 500 + 7 ** (index % 6) * index) for index in range(1, 101)]
    assert lacking({1: 4810, 2: 77, 3: 170}, [*many, ('Z', 90), ('Z', 80)], [(1, 4810)]) == {1: 4810, 2: 77}
    assert lacking({1: 77}, [(None, euro) for _label, euro in many]) == {1: 77}


@pytest.mark.parametrize('minor, missing', [(809_999, {}), (810_049, {}), (810_050, {1: 810_000}), (809_900, {1: 810_000})])
def test_half_a_cent_is_no_difference(minor, missing):
    """Der Bestand rechnet auf Hundertstel Cent; ein Satz aus einer anderen Rundung ist derselbe."""
    assert rows_missing({1: 810_000}, [(None, minor)]) == missing


# ── Der Weg des Nutzers: importieren, im Editor lösen, eine zweite Rechnung zuordnen ─

@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Giro', 1800)
    execute(tmp_db, "UPDATE Accounts SET Number = NULL WHERE Name = 'Giro'")          # ohne IBAN: das Konto der Datei gilt als dasselbe
    return tmp_db


def imported(db, tmp_path, ref='', other=101.0, amount=None, group=900, other_ref='KA 12', more=()):
    """Ein Kontoumsatz über 182 €: 81 € zahlen Rechnung 2026001 (Satz „Zahlung“, Beleg-Nr. ``ref``), 101 € sind ein anderer Erlös. Rechnung 2026002 über 81 € ist offen."""
    amount = 81.0 + other + sum(more) if amount is None else amount
    source = (WisoFile(accounts=[GIRO], lines=[line(1, amount=amount, day=f'{DAY} 00:00:00', text='Re 2026001 und 2026002', recipient='Beispiel GmbH')], payments=[(51, 1)])
              .invoice(1, '2026001', gross=81.0).invoice(2, '2026002', gross=81.0, paystate=10)
              .booking(BANK, DEBTORS, 81.0, 'Zahlung', group=group, day=DAY, ref=ref, invoice=1, payment=51)
              .booking(BANK, REVENUE, other, 'Anderer Erlös', group=group, day=DAY, ref=other_ref, payment=51))
    for index, value in enumerate(more):
        source.booking(BANK, REVENUE, value, f'Weiterer Erlös {index}', group=group, day=DAY, ref=f'KA {index}', payment=51)
    run(db, source.write(tmp_path / 'a.fdb'))
    ((bank, _day, minor),) = movements(db)
    assert minor == to_minor(Decimal(str(amount))) and payments_of(db, '2026001') == [(bank, 810000, 'bank')]            # die Zuordnung nennt die Bewegung
    assert parent_of(db, entry_id(db, 'Zahlung')) == parent_of(db, entry_id(db, 'Anderer Erlös')) == bank
    return bank


def invoice_id(db, number):
    return query(db, 'SELECT ID FROM Invoices WHERE InvoiceNumber = ?', (number,))[0][0]


def detach(db, bank, text):
    """Das ✕ an der Zeile dieses Satzes im Editor der Bankbewegung, dann „Aktualisieren“."""
    entry = entry_id(db, text)
    post, _options = open_form(db, bank)
    submit(db, drop_row(post, entry))
    assert parent_of(db, entry) is None
    return entry


def offered(db, bank):
    """Der freie Betrag der Bewegung, wie ihn jede Stelle nennt: die Maske, die Liste der Rechnungsseite, das Guthaben des Kunden, die Vorschläge."""
    contact = query(db, 'SELECT CustomerId FROM Invoices WHERE InvoiceNumber = ?', ('2026002',))[0][0]
    execute(db, 'UPDATE Bookings SET Contact_ID = ? WHERE ID = ?', (contact, bank))
    free = db.get_booking_unallocated_amount(bank)
    listed = {row[0]: row[5] for row in db.get_unallocated_bank_bookings()}.get(bank, 0)
    credit = {row[0]: row[5] for row in db.get_open_items_for_contact(contact)['credits']}.get(bank, 0)
    assert free == listed == credit
    assert bool(free) == ('name="invoice_id"' in PageTransactions(db, edit_transaction_id=bank)) == bool(db.suggest_invoices_for_booking(bank) or open_amount(db, '2026002') == 0 and free)
    return free


def delete(db, bank, text):
    """Der Satz ganz gelöscht, in der Liste der Buchungen."""
    db.delete_transaction(entry_id(db, text))


#: Die Sätze der Bewegung: Beleg-Nr. der Zahlung, die des anderen Erlöses, weitere Erlöse
ROWS = [('2026001', 'KA 12', ()), ('', 'KA 12', ()), ('KA 11', 'KA 12', ()), ('2026001', '2026001', ()),
        ('2026001', 'KA 12', (12.37, 23.89, 17.44, 41.03, 35.71, 59.96, 8.33, 29.15, 47.62, 71.48, 14.27, 65.05, 83.36, 19.09, 53.51, 37.13))]


@pytest.mark.parametrize('remove', [detach, delete], ids=['gelöst', 'gelöscht'])
@pytest.mark.parametrize('ref, other_ref, more', ROWS, ids=['Rechnungsnummer', 'ohne Nummer', 'andere Nummer', 'beide Sätze mit der Rechnungsnummer', 'viele Sätze'])
def test_the_money_of_a_removed_payment_does_not_pay_a_second_invoice(db, tmp_path, ref, other_ref, more, remove):
    """Der Satz ist fort, Rechnung 2026001 bleibt mit der Bewegung bezahlt: Von ihr ist nichts mehr frei."""
    bank = imported(db, tmp_path, ref, other_ref=other_ref, more=more)
    assert offered(db, bank) == 0
    remove(db, bank, 'Zahlung')
    assert offered(db, bank) == 0 and open_amount(db, '2026001') == 0
    before = query(db, 'SELECT * FROM Bookings ORDER BY ID'), query(db, 'SELECT * FROM InvoicePayments')

    result = db.assign_invoice_payment(invoice_id(db, '2026002'), bank)

    assert (result.ok, result.message) == (False, NOTHING_TO_ASSIGN_MESSAGE)
    assert (query(db, 'SELECT * FROM Bookings ORDER BY ID'), query(db, 'SELECT * FROM InvoicePayments')) == before
    assert db.find_payment_inconsistencies() == []


def test_the_money_stays_taken_when_the_rest_is_booked_by_hand(db, tmp_path):
    """Beide importierten Sätze gelöscht, den anderen Erlös von Hand neu gebucht: Kein importierter Satz erinnert mehr an den Import, die Zuordnung steht noch."""
    bank = imported(db, tmp_path, '2026001')
    for text in ('Zahlung', 'Anderer Erlös'):
        delete(db, bank, text)
    assert offered(db, bank) == 101
    post, _options = open_form(db, bank)
    submit(db, add_row(post, split_amount='101.00', split_coa=coa(db, 4300), split_text='Neu gebucht'))
    assert offered(db, bank) == 0


def test_booking_more_frees_no_money(db, tmp_path):
    """Zwei gleich hohe Sätze ohne Rechnungsnummer, einer ist gelöst. Bucht der Nutzer die Hälfte von Hand, ist der Rest nicht auf einmal frei."""
    bank = imported(db, tmp_path, '', other=81.0, more=(100.0,))
    detach(db, bank, 'Zahlung')
    assert offered(db, bank) == 0
    post, _options = open_form(db, bank)
    submit(db, add_row(post, split_amount='50.00', split_coa=coa(db, 4300), split_text='Neu gebucht'))
    assert offered(db, bank) == 0 and overbooked(db) == []


def test_the_other_row_leaves_its_money_free(db, tmp_path):
    """Gelöst ist der andere Erlös: Seine 101 € sind frei, die Zahlung steht noch da."""
    bank = imported(db, tmp_path)
    detach(db, bank, 'Anderer Erlös')
    assert offered(db, bank) == 101
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), bank).ok and offered(db, bank) == 20
    assert db.find_payment_inconsistencies() == []


def test_the_payment_put_back_or_its_assignment_removed(db, tmp_path):
    """Zurück unter die Bewegung: alles wie zuvor. Die Zuordnung auf der Rechnungsseite entfernt: Das Geld ist frei und zahlt die andere Rechnung."""
    bank = imported(db, tmp_path)
    before = query(db, 'SELECT * FROM Bookings ORDER BY ID')
    entry = detach(db, bank, 'Zahlung')
    post, options = open_form(db, bank)
    submit(db, adopt_row(post, next(option for option in options if option['value'] == str(entry))))
    assert query(db, 'SELECT * FROM Bookings ORDER BY ID') == before and offered(db, bank) == 0

    detach(db, bank, 'Zahlung')
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments')[0][0])
    assert offered(db, bank) == 81 and open_amount(db, '2026001') == 810000
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), bank).ok
    assert offered(db, bank) == 0 and euer(db) == {4400: Decimal('169.07'), 3806: Decimal('12.93')} and db.find_payment_inconsistencies() == []


@pytest.mark.parametrize('ref, free', [('2026001', 81), ('', 0)], ids=['Rechnungsnummer', 'ohne Nummer'])
def test_two_rows_of_the_same_amount_are_told_apart_by_the_number(db, tmp_path, ref, free):
    """Zahlung und anderer Erlös über je 81 €. Bleibt die Zahlung stehen, zeigt das ihre Rechnungsnummer; ohne sie könnte der gelöste Satz die Zahlung sein – dann ist nichts frei."""
    bank = imported(db, tmp_path, ref, other=81.0)
    detach(db, bank, 'Anderer Erlös')
    assert offered(db, bank) == free


# ── Wie ein Import bucht, ohne Datei ─────────────────────────────────────────

def _movement(db, amount, **extra):
    return db.insert_booking(DAY, amount, booking_type='bank', account_id=query(db, "SELECT ID FROM Accounts WHERE Name = 'Giro'")[0][0], recipient_client='Beispiel GmbH', **extra)


def _document(db, number, gross):
    return db.insert_invoice({
        'invoice_number': number, 'invoice_date': '2026-01-05', 'payment_due_date': '2099-12-31', 'seller_name': 'Kim Muster', 'seller_company': 'Muster GmbH',
        'buyer_name': 'Alex Beispiel', 'buyer_company': 'Beispiel GmbH', 'tax_rate': 0.19, 'sum_net': round(gross / 1.19, 2), 'tax_amount': round(gross - round(gross / 1.19, 2), 2), 'sum_gross': gross, 'amount_due': gross, 'status': 'sent'})


def _row(db, bank, amount, number=None, group='W-1', front=1800, back=4400, **extra):
    """Ein Satz unter der Bewegung (``bank`` leer: allein) aus dem Vorgang ``group``, ohne einen (``''``) von Hand gebucht."""
    row = db.insert_booking(DAY, amount, coa_id=coa(db, front), counter_coa_id=coa(db, back), booking_type='entry', parent_booking_id=bank, document_number=number, **extra)
    execute(db, 'UPDATE Bookings SET SourceGroup = ? WHERE ID = ?', (group, row))
    return row


def booked(db, amount, *rows, group='W-1', **paid):
    """Eine Bewegung über ``amount`` mit diesen Sätzen (Betrag, oder mit Beleg-Nr.) und Zuordnungen (``A=81.0``: Rechnung „A“)."""
    bank = _movement(db, amount)
    for row in rows:
        value, number = row if isinstance(row, tuple) else (row, None)
        _row(db, bank, value, number, group, *((1800, 4400) if amount > 0 else (OFFICE, 1800)))
    for number, value in paid.items():
        db.link_invoice_to_transaction(_document(db, number, value), bank, value)
    return bank


def free(db, bank):
    """Der freie Rest von Eingang oder Ausgang, wie ihn die Liste der Rechnungsseite nennt."""
    rows = db.get_unallocated_bank_bookings(limit=None) + db.get_unallocated_outgoing_bookings(limit=None)
    return {row[0]: row[5] for row in rows}.get(bank, 0)


@pytest.mark.parametrize('amount, rows, paid, rest', [
    (400.0, (59.5, 59.5, 119.0), {'A': 119.0, 'B': 59.5}, 162),
    (300.0, ((60.0, 'A'), (40.0, 'A')), {'A': 60.0, 'B': 40.0}, 200),
    (400.0, ((100.0, 'A'), (-2.0, ' ')), {'A': 98.0}, 302),
    (300.0, (100.0,), {'A': 60.0, 'B': 40.0}, 200),
    (-400.0, (-59.5, -59.5, -119.0), {'A': -119.0, 'B': -59.5}, 162),
    (-300.0, (-60.0, -40.0, -30.0), {'A': -100.0}, 170),
], ids=['zwei halbe geben auch den ganzen', 'beide mit der ersten Nummer', 'Zahlung mit Gebühr', 'ein Satz für zwei', 'Ausgang', 'Ausgang aus zwei Sätzen'])
def test_an_import_nobody_touched_keeps_its_rest(db, amount, rows, paid, rest):
    bank = booked(db, amount, *rows, **paid)
    assert free(db, bank) == rest and db.find_payment_inconsistencies() == []


@pytest.mark.parametrize('amount, rows, paid, rest', [
    (150.0, (150.0,), {'A': 100.0}, 0), (98.0, (100.0, -2.0), {'A': 98.0}, 0), (300.0, (100.0,), {'A': 60.0, 'B': 40.0}, 200), (300.0, (81.0,), {'A': 81.0}, 219),
    (182.0, (101.0,), {'A': 81.0}, 0), (300.0, (101.0,), {'A': 81.0}, 118), (300.0, (), {'A': 81.0}, 219), (-50.0, (-20.0,), {'A': -30.0}, 0)],
    ids=['überzahlt', 'Gebühr', 'ein Satz für zwei', 'ihr Satz', 'anderer Erlös daneben', 'zum Teil gebucht', 'ohne Sätze', 'Ausgang'])
def test_what_was_booked_by_hand_follows_the_same_rule(db, amount, rows, paid, rest):
    """Ein alter Bestand kennt Zuordnungen ohne markierte Sätze der App. Passt ein Satz zu ihr, ist es ihr Geld, sonst nicht. Ein Befund ist es nie: Der Satz kann die Zuordnung enthalten."""
    bank = booked(db, amount, *rows, group='', **paid)
    assert free(db, bank) == rest and overbooked(db) == []


@pytest.mark.parametrize('group, number, own, account_number, rest', [
    ('W-1', None, False, 1800, 219), ('W-2', None, False, 1800, 300), ('W-2', 'A', False, 1800, 219), ('W-2', 'B', False, 1800, 300), ('', 'A', False, 1800, 300),
    ('W-1', None, True, 1800, 300), ('W-1', None, False, 1810, 300), ('W-1', None, False, None, 219)],
    ids=['derselbe Vorgang', 'anderer Vorgang', 'ihre Rechnungsnummer', 'andere Rechnungsnummer', 'kein Import', 'mit eigener Zuordnung', 'anderes Bankkonto', 'Bankkonto leer'])
def test_which_rows_count_as_detached_from_the_movement(db, group, number, own, account_number, rest):
    """Von 381 € sind 81 € der Rechnung A zugeordnet, gebucht ist ein Satz über 81 € ohne Rechnungsnummer. Allein da steht ein zweiter Satz über 81 €: Gehörte er zur Bewegung?"""
    bank_account(db, 'Tagesgeld', 1810)
    bank, other = booked(db, 381.0, (81.0, 'KA 12'), A=81.0), _document(db, 'B', 81.0)
    alone = _row(db, None, 81.0, number, group, account_number)
    if own:
        db.link_invoice_to_transaction(other, alone, 81.0)
    assert free(db, bank) == rest


@pytest.mark.parametrize('other_row, rest', [(101.0, 0), (81.0, 81)], ids=['anderer Betrag', 'gleich hoher Satz'])
def test_a_row_attached_elsewhere_is_the_money_of_that_movement(db, other_row, rest):
    """Der gelöste Satz hängt unter einem anderen Umsatz und ist dessen Geld. Hier bleibt die Zuordnung ohne Satz – außer ein gleich hoher steht für sie."""
    bank, alone, other = booked(db, 81.0 + other_row, other_row, A=81.0), _row(db, None, 81.0, 'A'), _movement(db, 81.0)
    assert free(db, bank) == 0
    execute(db, 'UPDATE Bookings SET ParentBooking_ID = ? WHERE ID = ?', (other, alone))
    assert (free(db, bank), free(db, other)) == (rest, 0)


def test_a_row_with_its_own_assignment_is_the_money_of_its_invoice(db):
    """Ein Import ordnet auch dem Satz selbst zu: Der über 81 € zahlt B. Für die Zuordnung der Bewegung zu A steht er nicht, auch wenn ihr Betrag derselbe ist, für die zu B schon."""
    bank, other = booked(db, 300.0, A=81.0), _document(db, 'B', 81.0)
    row = _row(db, bank, 81.0)
    assert free(db, bank) == 219
    db.link_invoice_to_transaction(other, row, 81.0)
    assert free(db, bank) == 138
    db.link_invoice_to_transaction(other, bank, 81.0)
    assert free(db, bank) == 138
    assert assign_again(db, bank, _document(db, 'C', 219.0)).ok and [number for number, _text in overbooked(db)] == ['A']


def test_only_rows_that_move_money_count(db):
    """Der Privatanteil unter der Bewegung bucht um, ohne Geld zu bewegen – auch wenn er den Betrag der Zuordnung trägt."""
    bank = booked(db, 300.0, 101.0, A=81.0)
    for amount in (81.0, 50.0):
        _row(db, bank, amount, front=OFFICE)
    assert free(db, bank) == 118


def test_a_payment_booked_in_both_programs(db):
    """Die App hat zugeordnet und gebucht, ein Import brachte dieselbe Zahlung noch einmal, sie steht allein: Zur Zuordnung der App gehören deren Sätze."""
    bank = _movement(db, 300.0)
    assert db.assign_invoice_payment(_document(db, 'A', 81.0), bank).ok
    _row(db, None, 81.0, 'A')
    assert free(db, bank) == 219 and overbooked(db) == []


def test_a_detached_payment_beside_rows_booked_by_hand(db):
    """Der Import hat nur die Zahlung gebucht, den Rest der Nutzer: Ist die Zahlung gelöst, steht kein importierter Satz mehr unter der Bewegung."""
    bank = booked(db, 162.0, 81.0, group='', A=81.0)
    assert free(db, bank) == 81
    _row(db, None, 81.0, 'A')
    assert free(db, bank) == 0 and overbooked(db) == []


def test_the_rows_of_the_app_belong_to_its_own_assignment(db):
    """81 € zahlen in der App Rechnung B, zugeordnet aus dem Rest: Ihre Sätze stehen nicht für A, deren importierter Satz über denselben Betrag gelöscht ist."""
    bank = booked(db, 300.0, 101.0, (81.0, 'KA 1'), A=81.0)
    assert db.assign_invoice_payment(_document(db, 'B', 81.0), bank).ok and free(db, bank) == 37
    db.delete_transaction(query(db, "SELECT ID FROM Bookings WHERE DocumentNumber = 'KA 1'")[0][0])
    assert free(db, bank) == 37


@pytest.mark.parametrize('ref', ['2026001', ''], ids=['Rechnungsnummer', 'ohne Nummer'])
def test_a_movement_that_is_booked_in_part_keeps_its_rest(db, tmp_path, ref):
    """Von 400 € sind 182 € gebucht, ohne jeden Eingriff: 218 € sind frei – nach dem Lösen der Zahlung ebenso viel."""
    bank = imported(db, tmp_path, ref, amount=400.0)
    assert offered(db, bank) == 218
    detach(db, bank, 'Zahlung')
    assert offered(db, bank) == 218


# ── Ausgang: Erstattung und Auszahlung ───────────────────────────────────────

@pytest.fixture
def storno(db):
    """Eine stornierte Rechnung mit 50 € Guthaben, die sich erstatten lässt: ``(Stornorechnung, Ausgang über 80 €)``."""
    invoice = db.insert_invoice({
        'invoice_number': '26R010', 'invoice_date': '2026-01-05', 'payment_due_date': '2099-12-31', 'seller_name': 'Kim Muster', 'seller_company': 'Muster GmbH',
        'buyer_name': 'Alex Beispiel', 'buyer_company': 'Beispiel GmbH', 'tax_rate': 0.19, 'sum_net': 42.02, 'tax_amount': 7.98, 'sum_gross': 50.0, 'amount_due': 50.0, 'status': 'sent'})
    db.ensure_receivable_booking(invoice)
    assert db.assign_invoice_payment(invoice, _movement(db, 50.0)).ok
    return db.cancel_invoice(invoice, '2026-03-01').storno_id, _movement(db, -80.0)


@pytest.mark.parametrize('remove', [False, True], ids=['unberührt', 'Satz der Gutschrift gelöscht'])
def test_a_refund_takes_no_money_of_a_credit_note(db, storno, remove):
    """80 € gingen hinaus: 30 € zahlen eine Gutschrift, 40 € sind Büromaterial, beides importiert. Zu erstatten sind daraus 10 € – auch wenn der Satz der Gutschrift gelöscht ist."""
    storno_id, bank = storno
    _row(db, bank, -40.0, 'KA 1', front=OFFICE, back=1800)
    payout = _row(db, bank, -30.0, 'KA 2', front=DEBTOR, back=1800)
    db.link_invoice_to_transaction(_document(db, 'G', -30.0), bank, -30.0)
    if remove:
        db.delete_transaction(payout)
    assert free(db, bank) == 10
    assert db.assign_storno_refund(storno_id, bank).ok and free(db, bank) == 0
    assert (result := db.assign_storno_refund(storno_id, bank)).ok is False and result.message != REFUND_EXHAUSTED_MESSAGE         # schon zugeordnet
    assert query(db, 'SELECT SUM(Amount) FROM InvoicePayments WHERE BookingID = ?', (bank,)) == [(-400000,)]


def test_a_refund_from_an_outgoing_movement_that_is_used_up(db, storno):
    storno_id, _bank = storno
    bank = booked(db, -70.0, -40.0, G=-30.0)
    assert free(db, bank) == 0
    assert (result := db.assign_storno_refund(storno_id, bank)).ok is False and result.message == REFUND_EXHAUSTED_MESSAGE


def test_money_in_transit_counts_once(db):
    """Unter dem Ausgang über 100 € gehen 60 € als „Aufwand an Geldtransit“ und „Geldtransit an Bank“ hinaus, 20 € zahlen eine Gutschrift, deren Satz fehlt: 20 € sind frei."""
    bank_account(db, 'Geldtransit', 1460)
    bank = booked(db, -100.0, G=-20.0)
    for front, back in ((OFFICE, 1460), (1460, 1800)):
        _row(db, bank, -60.0, front=front, back=back)
    assert free(db, bank) == 20


def test_an_imported_transfer_counts_by_its_effect_on_the_account(db):
    """Unter dem Ausgang über 60 € steht der Übertrag aufs Tagesgeld, wie ein Import ihn schreibt (+30 auf 1810), 20 € zahlen eine Gutschrift, deren Satz fehlt: 10 € sind frei."""
    bank_account(db, 'Tagesgeld', 1810)
    bank = booked(db, -60.0, G=-20.0)
    _row(db, bank, 30.0, front=1810, back=1800, entry_form='mirror_coa')
    assert free(db, bank) == 10


# ── Prüfliste ────────────────────────────────────────────────────────────────

def assign_again(db, bank, invoice):
    """Der Rechnung das Geld der Bewegung zuordnen, das eine ältere Version noch für frei hielt: Die Zuordnungen des Imports sind so lange beiseitegelegt."""
    kept = query(db, 'SELECT ID, InvoiceID, BookingID, Amount, PaymentDate FROM InvoicePayments WHERE BookingID = ?', (bank,))
    execute(db, 'DELETE FROM InvoicePayments WHERE BookingID = ?', (bank,))
    result = db.assign_invoice_payment(invoice, bank)
    for ident, *row in kept:
        execute(db, 'INSERT INTO InvoicePayments (ID, InvoiceID, BookingID, Amount, PaymentDate) VALUES (?, ?, ?, ?, ?)', (ident + 100, *row))
    return result


def overbooked(db, invoice=None):
    return [(finding['invoice_number'], finding['text']) for finding in db.find_payment_inconsistencies(invoice) if finding['category'] == 'movement_overbooked']


@pytest.mark.parametrize('remove', [detach, delete], ids=['gelöst', 'gelöscht'])
def test_the_check_list_names_a_movement_that_pays_twice(db, tmp_path, remove):
    """Der Bestand, den eine ältere Version hinterließ: Der Satz der Zahlung ist fort, ihr Geld zahlt auch Rechnung 2026002."""
    bank = imported(db, tmp_path)
    first, second = invoice_id(db, '2026001'), invoice_id(db, '2026002')
    remove(db, bank, 'Zahlung')
    assert assign_again(db, bank, second).ok
    text = f'Von Bewegung #{bank} (182,00 €) ist mehr vergeben, als sie hat: Zur Zuordnung der Rechnung 2026001 (81,00 €) fehlt dort ein Buchungssatz.'

    assert db.find_payment_inconsistencies() == [{'category': 'movement_overbooked', 'invoice_id': first, 'invoice_number': '2026001', 'text': text}]        # einmal …
    assert (overbooked(db, first), overbooked(db, second)) == ([('2026001', text)], [('2026002', text)])                                                    # … und an jeder ihrer Rechnungen

    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments WHERE InvoiceID = ?', (first,))[0][0])
    assert db.find_payment_inconsistencies() == [] and free(db, bank) == 0


@pytest.mark.parametrize('ref', ['2026001', ''], ids=['Rechnungsnummer', 'ohne Nummer'])
def test_the_money_booked_again_by_hand(db, tmp_path, ref):
    """Der Nutzer löst die Zahlung und bucht ihre 81 € im Editor neu: Der neue Satz steht für die Zuordnung, auch solange der gelöste noch da ist."""
    bank = imported(db, tmp_path, ref)
    entry = detach(db, bank, 'Zahlung')
    post, _options = open_form(db, bank)
    submit(db, add_row(post, split_amount='81.00', split_coa=coa(db, 4300), split_text='Neu gebucht'))
    assert overbooked(db) == [] and offered(db, bank) == 0
    db.delete_transaction(entry)
    assert db.find_payment_inconsistencies() == [] and offered(db, bank) == 0


@pytest.mark.parametrize('amount, rows, paid', [
    (400.0, (59.5, 59.5, 119.0), {'A': 119.0, 'B': 59.5}), (300.0, ((60.0, 'A'), (40.0, 'A')), {'A': 60.0, 'B': 40.0}), (181.0, ((81.0, 'KA 1'),), {'A': 81.0}),
    (300.0, ((100.0, 'Anderer'),), {'A': 100.0})], ids=['zwei halbe', 'beide mit der ersten Nummer', 'andere Beleg-Nr.', 'Nummer einer anderen Rechnung'])
def test_an_import_whose_rest_the_app_assigned_is_no_finding(db, amount, rows, paid):
    """Daneben steht ein gleich hoher Satz aus demselben Vorgang, der nie unter der Bewegung stand. Auch wenn der Nutzer eine Zuordnung des Imports entfernt, fehlt den übrigen nichts."""
    _document(db, 'Anderer', 500.0)
    bank = booked(db, amount, *rows, **paid)
    rest = _document(db, 'Rest', float(free(db, bank)))
    assert db.assign_invoice_payment(rest, bank).ok
    _row(db, None, 81.0, 'KA 2')
    assert free(db, bank) == 0 and db.find_payment_inconsistencies() == []
    db.unassign_invoice_payment(query(db, 'SELECT MIN(ID) FROM InvoicePayments')[0][0])
    assert free(db, bank) == 0 and overbooked(db) == []


@pytest.mark.parametrize('group', [900, NO_GROUP], ids=['Vorgang', 'ohne Vorgangsnummer'])
@pytest.mark.parametrize('changed', [800000, 900000], ids=['kleiner', 'größer'])
def test_an_imported_row_that_was_changed_is_no_finding(db, tmp_path, group, changed):
    """Ein importierter Satz trägt in der App einen anderen Betrag. Die App hat hier nichts zugeordnet: Was der Import so führt, nennt er selbst."""
    bank = imported(db, tmp_path, group=group)
    execute(db, 'UPDATE Bookings SET Amount = ? WHERE ID = ?', (changed, entry_id(db, 'Zahlung')))
    assert db.find_payment_inconsistencies() == [] and offered(db, bank) == 0


@pytest.mark.parametrize('amount, rows, group, paid, assigned', [
    (300.0, ((60.0, 'A'), 101.0), 'W-1', 100.0, 99.0), (200.0, (150.0,), '', 81.0, 50.0), (400.0, ((60.0, 'KA 1'), (40.0, 'KA 2')), 'W-1', 100.0, 300.0), (400.0, ((100.0, 'A'),), 'W-1', 81.0, 300.0)],
    ids=['nur ein Teil der Zahlung gelöscht', 'von Hand in einem Satz gebucht', 'zwei Beleg-Nummern', 'Satz auf den gezahlten Betrag erhöht'])
def test_what_may_have_another_reason_is_no_finding(db, amount, rows, group, paid, assigned):
    """Zur Zuordnung A passt kein Satz, und die App hat den Rest zugeordnet. Trotzdem kann alles Platz haben: Ein Satz ist der Rest der Zahlung (60 + 40 + 101 + 99 = 300) oder enthält sie."""
    bank = booked(db, amount, *rows, group=group, A=paid)
    assert assign_again(db, bank, _document(db, 'B', assigned)).ok
    assert overbooked(db) == [] and free(db, bank) == 0


def test_an_outgoing_movement_is_named_with_its_sign(db, storno):
    storno_id, bank = storno
    _row(db, bank, -50.0, front=OFFICE, back=1800)
    db.link_invoice_to_transaction(_document(db, 'G', -30.0), bank, -30.0)
    kept = query(db, 'SELECT ID FROM InvoicePayments WHERE BookingID = ?', (bank,))[0][0]
    execute(db, 'UPDATE InvoicePayments SET BookingID = ? WHERE ID = ?', (_movement(db, -1.0), kept))
    assert db.assign_storno_refund(storno_id, bank).ok
    execute(db, 'UPDATE InvoicePayments SET BookingID = ? WHERE ID = ?', (bank, kept))
    assert overbooked(db) == [('G', f'Von Bewegung #{bank} (-80,00 €) ist mehr vergeben, als sie hat: Zur Zuordnung der Rechnung G (-30,00 €) fehlt dort ein Buchungssatz.')]


def test_an_assignment_without_its_invoice_does_not_stop_the_check_list(db):
    """Nur die SQL-Konsole löscht eine Rechnung und lässt ihre Zuordnung stehen."""
    bank = booked(db, 100.0, 20.0, A=40.0, B=30.0)
    assert assign_again(db, bank, _document(db, 'C', 80.0)).ok and [number for number, _text in overbooked(db)] == ['A', 'B']
    with contextlib.closing(sqlite3.connect(db.db_name)) as conn:                                # ohne Fremdschlüssel
        conn.execute("DELETE FROM Invoices WHERE InvoiceNumber = 'A'")
        conn.commit()
    assert query(db, 'SELECT COUNT(*) FROM InvoicePayments') == [(3,)] and [number for number, _text in overbooked(db)] == ['B']


@pytest.mark.parametrize('booked_amount', [150.0, 100.0], ids=['überzahlt', 'genau'])
def test_a_double_assignment_can_still_be_repaired(db, booked_amount):
    """„Zuordnung neu aufbauen“ nimmt alles zurück, wenn danach ein neuer Befund dasteht: Der von Hand gebuchte Satz ist keiner."""
    bank = booked(db, booked_amount, booked_amount, group='')
    invoice = _document(db, 'A', 100.0)
    db.link_invoice_to_transaction(invoice, bank, 100.0)
    execute(db, 'DROP INDEX ux_invoicepayments_invoice_booking')
    execute(db, 'INSERT INTO InvoicePayments (InvoiceID, BookingID, Amount, PaymentDate) SELECT InvoiceID, BookingID, Amount, PaymentDate FROM InvoicePayments')
    assert 'duplicate_payment' in [finding['category'] for finding in db.find_payment_inconsistencies(invoice)]
    assert (result := db.rebuild_invoice_payments(invoice)).ok, result.message


def test_rebuilding_an_assignment_needs_no_new_money(db):
    """„Zuordnung neu aufbauen“ schreibt die Sätze zu Rechnung A. Daneben passt zu Rechnung B kein Satz (40 € statt 50 €): Im Zweifel reicht der Rest nicht für 81 €, aber die von A
    sind schon vergeben, an A."""
    bank = booked(db, 150.0, (40.0, 'B'), group='', A=81.0, B=50.0)
    invoice = invoice_id(db, 'A')
    db.ensure_receivable_booking(invoice)
    result = db.rebuild_invoice_payments(invoice)
    assert result.ok and [(action.kind, action.booking_id, action.amount) for action in result.plan.actions] == [('rebuild', bank, 810000)], result


# ── Aufwand und kaputte Werte ────────────────────────────────────────────────

def test_the_lists_ask_no_more_often_with_more_movements(db, monkeypatch):
    """Welchen Zuordnungen der Satz fehlt, kommt für alle Bewegungen aus denselben Abfragen."""
    def statements():
        seen, original = [], type(db)._get_connection

        def counting(self):
            conn = original(self)
            conn.set_trace_callback(seen.append)
            return conn
        with monkeypatch.context() as patch:
            patch.setattr(type(db), '_get_connection', counting)
            assert db.get_unallocated_bank_bookings(limit=None) and db.get_unallocated_outgoing_bookings(limit=None)
            db.find_payment_inconsistencies()
        return len(seen)

    def add(count, start):
        for index in range(start, start + count):
            for sign in (1, -1):
                booked(db, (300.0 + index) * sign, 100.0 * sign, **{f'X{sign}{index}': 50.0 * sign})
    add(2, 0)
    few = statements()
    add(12, 10)
    assert statements() == few
    incoming, outgoing = db.get_unallocated_bank_bookings(limit=None), db.get_unallocated_outgoing_bookings(limit=None)
    assert sorted(row[5] for row in incoming) == sorted(row[5] for row in outgoing) == [150 + index for index in (0, 1, *range(10, 22))]
    assert all(db.get_booking_unallocated_amount(row[0]) == row[5] for row in incoming)


@pytest.mark.parametrize('attached', [True, False], ids=['unter der Bewegung', 'gelöst'])
@pytest.mark.parametrize('value', ['kaputt', 12.5])
def test_an_amount_that_is_no_number_breaks_nothing(db, value, attached):
    """Nur die SQL-Konsole schreibt so etwas: Die Seiten stehen trotzdem."""
    bank = booked(db, 300.0, 100.0, A=50.0)
    execute(db, 'UPDATE Bookings SET Amount = ? WHERE ID = ?', (value, _row(db, bank if attached else None, 50.0, 'A')))
    assert db.get_booking_unallocated_amount(bank) > 0 and db.get_unallocated_bank_bookings() and isinstance(db.find_payment_inconsistencies(), list)
