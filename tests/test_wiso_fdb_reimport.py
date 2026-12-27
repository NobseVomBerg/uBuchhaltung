# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die WISO-Datenbank wird ein weiteres Mal importiert, nachdem sich im Bestand oder in der Datei etwas geändert hat.

Zwei Fragen: Steht eine Zahlung schon an ihrer Rechnung – auch wenn ihr Buchungssatz inzwischen eine Bankbewegung bekommen oder verloren hat? Und
ist ein Kontoumsatz schon gebucht – in der App, während ihn auch die Quelle gebucht hat? Beides darf kein zweites Mal in die Bücher kommen, und
was sich nicht sicher zuordnen lässt, steht im Ergebnis. Alle Dateien sind erfunden (``tests/wiso_file_helpers.py``). Die Regeln der Zahlungen einzeln:
``tests/test_wiso_payments.py``.
"""
import json
import os

import pytest

import userctx
from db.invoice_payments import NOTHING_TO_ASSIGN_MESSAGE
from db.wiso_fdb_import import PAYMENT_FAILED
from importers.wiso_fdb import WisoBooking
from server import handlers
from server.pages_miscellaneous import PageMiscellaneous, _import_notice_items
from tests.entry_form_helpers import bank_account, children, coa, euer, execute, minor, query
from tests.wiso_bank_helpers import account, line
from tests.wiso_file_helpers import (BANK, DEBTORS, NO_GROUP, REVENUE, SUPPLIES, WAITING, WisoFile, entry_id, movements, open_amount, parent_of,
                                     payments_of, run)
from tests.wiso_upload_helpers import uploaded

GIRO = account(1, BANK, iban='DE00000000000000000001')
PAID = '2026-02-20'


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Giro', 1800)
    execute(tmp_db, "UPDATE Accounts SET Number = NULL WHERE Name = 'Giro'")          # ohne IBAN: das Konto der Datei gilt als dasselbe
    return tmp_db


def giro(db):
    return query(db, "SELECT ID FROM Accounts WHERE Name = 'Giro'")[0][0]


def statement(db, amount=119.0, day=PAID, text='Re 2026001'):
    """Eine Bewegung aus einem Kontoauszug."""
    return db.insert_booking(day, amount, account_id=giro(db), recipient_client='Beispiel GmbH', text=text, booking_type='bank')


def invoice_id(db, number='2026001'):
    return query(db, 'SELECT ID FROM Invoices WHERE InvoiceNumber = ?', (number,))[0][0]


def snapshot(db):
    """Alles, was der Import schreibt: Buchungen, Vermerke der Quelle, Rechnungen und Zahlungen."""
    return [query(db, f'SELECT * FROM {table} ORDER BY 1') for table in ('Bookings', 'BookingSources', 'Invoices', 'InvoicePayments')]


# ═════════════════════════════════════════════════════════════════════════════
# Teil 1 – Zahlungen der Rechnungen
# ═════════════════════════════════════════════════════════════════════════════

def paid_invoice(**bank):
    """Eine Rechnung über 119 € und ihre Zahlung (Bank an Debitor)."""
    return WisoFile(**bank).invoice(1, '2026001').booking(BANK, DEBTORS, 119.0, 'Zahlung Re 2026001', group=900, day=PAID, invoice=1, payment=51)


def with_line(amount=119.0):
    """Die Tabellen der Kontoumsätze zu ``paid_invoice``: ein Umsatz, zu dem die Zahlung 51 gehört."""
    return dict(accounts=[GIRO], lines=[line(1, amount=amount, day=f'{PAID} 00:00:00', text='Re 2026001', recipient='Beispiel GmbH')], payments=[(51, 1)])


def test_a_payment_is_not_linked_again_once_its_entry_has_a_movement_of_the_statement(db, tmp_path):
    """Erst die Datenbank, dann der Kontoauszug, dann dieselbe Datenbank: Die Zahlung hängt am Buchungssatz und bleibt dort."""
    path = paid_invoice().write(tmp_path / 'a.fdb')
    run(db, path)
    entry = entry_id(db, 'Zahlung Re 2026001')
    assert payments_of(db, '2026001') == [(entry, 1190000, 'entry')]
    bank = statement(db)
    db.link_bank_to_entries()
    assert parent_of(db, entry) == bank                                         # Vorbedingung: Der Satz hat jetzt eine Bewegung
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and payments['payment_warnings'] == [] and payments['payments_added'] == []
    assert snapshot(db) == stock and open_amount(db, '2026001') == 0


def test_payments_of_a_stock_without_movements_stay_when_the_file_brings_its_bank_lines(db, tmp_path):
    """Bestand aus einem Import ohne Kontoumsätze: Der nächste Import legt die Bewegungen an und hängt die Sätze daran – die Zahlungen sind da."""
    def source(**bank):
        built = WisoFile(**bank)
        for number in range(1, 6):
            built.invoice(number, f'202600{number}', gross=119.0 * number, day=f'2026-01-{10 + number}')
            built.booking(BANK, DEBTORS, 119.0 * number, f'Zahlung {number}', group=900 + number, day=f'2026-02-{10 + number}', invoice=number,
                          payment=50 + number)
        return built
    lines = [line(number, amount=119.0 * number, day=f'2026-02-{10 + number} 00:00:00', text=f'Re 202600{number}') for number in range(1, 6)]
    run(db, source().write(tmp_path / 'a.fdb'))
    before = [payments_of(db, f'202600{number}') for number in range(1, 6)]
    path = source(accounts=[GIRO], lines=lines, payments=[(50 + number, number) for number in range(1, 6)]).write(tmp_path / 'b.fdb')

    result, payments = run(db, path)

    assert (result['bank_movements'], result['bank_entries_linked']) == (5, 5)
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, [])
    assert [payments_of(db, f'202600{number}') for number in range(1, 6)] == before
    assert [open_amount(db, f'202600{number}') for number in range(1, 6)] == [0] * 5


def test_a_payment_on_the_movement_is_found_when_its_entry_was_detached_by_hand(db, tmp_path):
    path = paid_invoice(**with_line()).write(tmp_path / 'a.fdb')
    run(db, path)
    ((bank, _day, _amount),) = movements(db)
    assert payments_of(db, '2026001') == [(bank, 1190000, 'bank')]
    entry = entry_id(db, 'Zahlung Re 2026001')
    execute(db, 'UPDATE Bookings SET ParentBooking_ID = NULL WHERE ID = ?', (entry,))

    result = db.import_wiso_fdb(path, today='2026-06-30')                       # ohne den Abgleich danach: Der Satz bleibt gelöst
    payments = db.link_wiso_invoice_payments(path)

    assert result['bank_entries_linked'] == 0 and parent_of(db, entry) is None
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, [])
    assert payments_of(db, '2026001') == [(bank, 1190000, 'bank')] and open_amount(db, '2026001') == 0


def test_a_payment_that_the_app_assigned_to_another_booking_is_not_linked_a_second_time(db, tmp_path):
    """Die Rechnung kam offen herein, bezahlt wurde sie in der App (Bewegung des Kontoauszugs). Die neuere Datei führt dieselbe Zahlung."""
    run(db, WisoFile().invoice(1, '2026001', paystate=10).write(tmp_path / 'a.fdb'))
    bank = statement(db)
    assert db.assign_invoice_payment(query(db, 'SELECT ID FROM Invoices')[0][0], bank).ok
    before = payments_of(db, '2026001')

    _result, payments = run(db, paid_invoice().write(tmp_path / 'b.fdb'))

    assert payments['payments_linked'] == 0 and payments_of(db, '2026001') == before and open_amount(db, '2026001') == 0
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist schon einer anderen Buchung zugeordnet – nicht noch einmal zugeordnet, bitte prüfen, '
        'ob sie doppelt gebucht ist.']


def test_a_payment_that_would_exceed_the_invoice_is_not_linked_beside_one_of_the_app(db, tmp_path):
    """In der App sind 100 € zugeordnet, die Datei kennt nur eine Zahlung über 119 €: Zusammen wäre die Rechnung überzahlt."""
    run(db, WisoFile().invoice(1, '2026001', paystate=10).write(tmp_path / 'a.fdb'))
    bank = statement(db, amount=100.0)
    assert db.assign_invoice_payment(query(db, 'SELECT ID FROM Invoices')[0][0], bank).ok

    _result, payments = run(db, paid_invoice().write(tmp_path / 'b.fdb'))

    assert payments['payments_linked'] == 0 and open_amount(db, '2026001') == minor('19.00')
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist nicht zugeordnet – mit den schon zugeordneten wäre die Rechnung überzahlt.']


def test_a_further_payment_of_a_newer_file_is_linked_and_named(db, tmp_path):
    first = WisoFile().invoice(1, '2026001', paystate=20).booking(BANK, DEBTORS, 50.0, 'Teil 1', group=900, day=PAID, invoice=1)
    run(db, first.write(tmp_path / 'a.fdb'))
    assert open_amount(db, '2026001') == minor('69.00')
    second = (WisoFile().invoice(1, '2026001').booking(BANK, DEBTORS, 50.0, 'Teil 1', group=900, day=PAID, invoice=1)
              .booking(BANK, DEBTORS, 69.0, 'Teil 2', group=901, day='2026-03-05', invoice=1))

    _result, payments = run(db, second.write(tmp_path / 'b.fdb'))

    assert (payments['payments_linked'], payments['payment_warnings']) == (1, [])
    assert payments['payments_added'] == ['2026001: 69,00 €'] and open_amount(db, '2026001') == 0


def test_an_invoice_overpaid_in_the_source_keeps_both_payments(db, tmp_path):
    source = (WisoFile().invoice(1, '2026001').booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1)
              .booking(BANK, DEBTORS, 119.0, 'Noch einmal', group=901, day='2026-02-25', invoice=1))
    path = source.write(tmp_path / 'a.fdb')
    _result, payments = run(db, path)
    assert (payments['payments_linked'], open_amount(db, '2026001'), payments['payments_added']) == (2, minor('-119.00'), [])
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


def test_a_payment_removed_in_the_app_comes_back_and_the_result_names_it(db, tmp_path):
    """Die Datenbank ist maßgeblich, und von Hand ließe sich die Zahlung nicht wieder zuordnen: Sie kommt zurück – aber nicht still."""
    path = paid_invoice().write(tmp_path / 'a.fdb')
    run(db, path)
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments')[0][0])
    assert open_amount(db, '2026001') == minor('119.00')

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 1 and payments['payments_added'] == ['2026001: 119,00 €']
    assert len(payments_of(db, '2026001')) == 1 and open_amount(db, '2026001') == 0


def test_the_first_import_names_no_payment_as_added(db, tmp_path):
    source = (paid_invoice().invoice(2, '2026002').booking(BANK, DEBTORS, 59.5, 'Teil 1', group=901, day=PAID, invoice=2)
              .booking(BANK, DEBTORS, 59.5, 'Teil 2', group=902, day=PAID, invoice=2))
    _result, payments = run(db, source.write(tmp_path / 'a.fdb'))
    assert payments == {'payments_linked': 3, 'payments_added': [], 'payment_warnings': [], 'errors': []}


# ── Mehrere Zahlungen in einem Vorgang oder unter einer Bewegung ─────────────

def collective(**bank):
    """Ein Vorgang mit zwei gleich hohen Zahlungen für zwei Rechnungen."""
    return (WisoFile(**bank).invoice(1, '2026001').invoice(2, '2026002')
            .booking(BANK, DEBTORS, 119.0, 'Zahlung Re 2026001', group=900, day=PAID, invoice=1, payment=51)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung Re 2026002', group=900, day=PAID, invoice=2, payment=51))


def test_two_equal_invoices_of_one_group_get_their_own_entry(db, tmp_path):
    path = collective().write(tmp_path / 'a.fdb')
    run(db, path)
    assert payments_of(db, '2026001') == [(entry_id(db, 'Zahlung Re 2026001'), 1190000, 'entry')]
    assert payments_of(db, '2026002') == [(entry_id(db, 'Zahlung Re 2026002'), 1190000, 'entry')]
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


def test_two_equal_invoices_share_the_movement_of_their_group(db, tmp_path):
    path = collective(accounts=[GIRO], lines=[line(1, amount=238.0, day=f'{PAID} 00:00:00')], payments=[(51, 1)]).write(tmp_path / 'a.fdb')
    run(db, path)
    ((bank, _day, _amount),) = movements(db)
    assert payments_of(db, '2026001') == payments_of(db, '2026002') == [(bank, 1190000, 'bank')]
    _result, payments = run(db, path)
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, [])


def test_a_stock_with_both_payments_on_the_first_entry_of_the_group_is_recognised(db, tmp_path):
    """So hat eine ältere Version zwei gleich hohe Zahlungen eines Vorgangs zugeordnet: beide am ersten Satz. Sie bleiben, wie sie sind."""
    path = collective().write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, 'UPDATE InvoicePayments SET BookingID = ?', (entry_id(db, 'Zahlung Re 2026001'),))
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


def split_payment(**bank):
    """Eine Rechnung, bezahlt mit einer Überweisung, die in der Quelle auf zwei Sätze verteilt ist."""
    return (WisoFile(**bank).invoice(1, '2026001')
            .booking(BANK, DEBTORS, 100.0, 'Zahlung Teil 1', group=900, day=PAID, invoice=1, payment=51)
            .booking(BANK, DEBTORS, 19.0, 'Zahlung Teil 2', group=901, day=PAID, invoice=1, payment=51))


def test_two_entries_of_one_invoice_under_one_movement_give_one_payment_with_their_sum(db, tmp_path):
    path = split_payment(**with_line()).write(tmp_path / 'a.fdb')
    _result, payments = run(db, path)
    ((bank, _day, _amount),) = movements(db)
    assert payments['payments_linked'] == 1 and payments_of(db, '2026001') == [(bank, 1190000, 'bank')] and open_amount(db, '2026001') == 0
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


def test_two_equal_part_payments_of_one_group_are_both_linked(db, tmp_path):
    source = (WisoFile().invoice(1, '2026001').booking(BANK, DEBTORS, 59.5, 'Teil 1', group=900, day=PAID, invoice=1)
              .booking(BANK, DEBTORS, 59.5, 'Teil 2', group=900, day=PAID, invoice=1))
    _result, payments = run(db, source.write(tmp_path / 'a.fdb'))
    assert payments['payments_linked'] == 2 and open_amount(db, '2026001') == 0
    assert [row[0] for row in payments_of(db, '2026001')] == [entry_id(db, 'Teil 1'), entry_id(db, 'Teil 2')]


def test_a_payment_booked_cancelled_and_booked_again_under_one_movement_counts_once(db, tmp_path):
    source = (WisoFile(**with_line()).invoice(1, '2026001')
              .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
              .booking(DEBTORS, BANK, 119.0, 'Storno', group=901, day=PAID, invoice=1, payment=51)
              .booking(BANK, DEBTORS, 119.0, 'Zahlung neu', group=902, day=PAID, invoice=1, payment=51))
    _result, payments = run(db, source.write(tmp_path / 'a.fdb'))
    assert payments['payments_linked'] == 1 and [row[1] for row in payments_of(db, '2026001')] == [1190000] and open_amount(db, '2026001') == 0


def test_the_part_that_an_older_version_left_out_is_assigned(db, tmp_path):
    """Eine ältere Version hat von zwei Sätzen unter einer Bewegung nur den ersten zugeordnet: Der zweite kommt an seinen Satz, die Zuordnung bleibt."""
    path = split_payment(**with_line()).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    execute(db, 'UPDATE InvoicePayments SET Amount = 1000000')
    execute(db, "UPDATE Invoices SET AmountDue = 190000, Status = 'partial_payment'")

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 1 and payments['payment_warnings'] == [] and open_amount(db, '2026001') == 0
    assert payments_of(db, '2026001') == [(movement, 1000000, 'bank'), (entry_id(db, 'Zahlung Teil 2'), 190000, 'entry')]
    stock = snapshot(db)
    _result, payments = run(db, path)
    assert payments['payment_warnings'] == [] and snapshot(db) == stock


def test_a_payment_with_an_unknown_part_of_the_sum_stays_and_is_reported(db, tmp_path):
    """Zu diesem Betrag passt keiner der beiden Sätze: Der Import ändert die Zuordnung nicht, er nennt sie."""
    path = split_payment(**with_line()).write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, 'UPDATE InvoicePayments SET Amount = 900000')
    execute(db, "UPDATE Invoices SET AmountDue = 290000, Status = 'partial_payment'")
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and snapshot(db) == stock
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Zugeordnet sind 90,00 €, nach der Datenbank müssten es 119,00 € sein – die Zuordnung entfernen und den Import '
        'wiederholen.']


def test_an_entry_detached_from_a_shared_movement_does_not_overpay_the_invoice(db, tmp_path):
    """Zwei Sätze einer Zahlung unter der Bewegung des Kontoauszugs, eine Zuordnung mit ihrer Summe – dann löst der Nutzer einen der Sätze. Die
    Zuordnung steht noch für beide; wer sie entfernt, wie der Hinweis sagt, bekommt beim nächsten Import beide einzeln."""
    path = split_payment().write(tmp_path / 'a.fdb')
    db.import_wiso_fdb(path, today='2026-06-30')
    bank = statement(db)
    execute(db, "UPDATE Bookings SET ParentBooking_ID = ? WHERE Text LIKE 'Zahlung Teil%'", (bank,))
    db.link_wiso_invoice_payments(path)
    assert payments_of(db, '2026001') == [(bank, 1190000, 'bank')]                 # Vorbedingung
    detached = entry_id(db, 'Zahlung Teil 2')
    execute(db, 'UPDATE Bookings SET ParentBooking_ID = NULL WHERE ID = ?', (detached,))

    payments = db.link_wiso_invoice_payments(path)

    assert payments['payments_linked'] == 0 and open_amount(db, '2026001') == 0
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Zugeordnet sind 119,00 €, nach der Datenbank müssten es 100,00 € sein – die Zuordnung entfernen und den Import '
        'wiederholen.',
        'Rechnung 2026001: Die Zahlung über 19,00 € ist nicht zugeordnet – mit den schon zugeordneten wäre die Rechnung überzahlt.']
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments')[0][0])
    payments = db.link_wiso_invoice_payments(path)
    assert payments_of(db, '2026001') == [(bank, 1000000, 'bank'), (detached, 190000, 'entry')]
    assert payments['payment_warnings'] == [] and open_amount(db, '2026001') == 0


def test_a_payment_that_an_earlier_import_linked_twice_is_named(db, tmp_path):
    """Der Bestand, den eine ältere Version hinterließ: dieselbe Zahlung am Buchungssatz und an seiner Bewegung. Gelöscht wird nichts."""
    path = paid_invoice().write(tmp_path / 'a.fdb')
    run(db, path)
    bank = statement(db)
    db.link_bank_to_entries()
    invoice_id = query(db, 'SELECT ID FROM Invoices')[0][0]
    db.link_invoice_to_transaction(invoice_id, bank, 119.0)
    assert open_amount(db, '2026001') == minor('-119.00')
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and snapshot(db) == stock
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist doppelt zugeordnet (Buchungssatz und Bankbewegung) – bitte eine der Zuordnungen entfernen.']
    assert [finding['text'] for finding in db.find_payment_inconsistencies()] == [
        'Überzahlt: Zugeordnet sind 238,00 €, die Rechnung lautet über 119,00 €.']      # die Prüfliste der Seite *Daten* nennt sie auch ohne Import


def test_a_payment_that_an_earlier_import_linked_to_its_claim_too_is_named(db, tmp_path):
    """Forderung und Zahlung in einem Vorgang: Zugeordnet war zuerst der erste gleich hohe Satz, mit den Kontoumsätzen kam die Bewegung dazu."""
    path = (WisoFile(**with_line()).invoice(1, '2026001').booking(DEBTORS, WAITING, 119.0, 'Forderung', group=900, day='2026-01-10', invoice=1)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    db.link_invoice_to_transaction(invoice_id(db), entry_id(db, 'Forderung'), 119.0)
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and snapshot(db) == stock
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist doppelt zugeordnet (Buchungssatz und Bankbewegung) – bitte eine der Zuordnungen entfernen.']
    for left in ('bank', 'entry'):                                              # welche der beiden er entfernt, ist gleich
        execute(db, 'DELETE FROM InvoicePayments')
        db.link_invoice_to_transaction(invoice_id(db), movements(db)[0][0] if left == 'bank' else entry_id(db, 'Forderung'), 119.0)
        assert run(db, path)[1]['payment_warnings'] == [] and [row[2] for row in payments_of(db, '2026001')] == [left]


@pytest.mark.parametrize('gross,paid,text', [
    (119.0, 119.0, None), (119.0, 50.0, None), (119.0, 0, None), (-119.0, 0, None), (-119.0, -119.0, None), (-119.0, -50.0, None),
    (119.0, 238.0, 'Überzahlt: Zugeordnet sind 238,00 €, die Rechnung lautet über 119,00 €.'),
    (-119.0, -238.0, 'Überzahlt: Zugeordnet sind -238,00 €, die Rechnung lautet über -119,00 €.'),
    (119.0, -119.0, 'Gegenrichtung: Zugeordnet sind -119,00 €, die Rechnung lautet über 119,00 €.'),
    (-119.0, 119.0, 'Gegenrichtung: Zugeordnet sind 119,00 €, die Rechnung lautet über -119,00 €.')])
def test_the_check_list_names_what_goes_beyond_the_invoice_or_the_wrong_way(db, tmp_path, gross, paid, text):
    """Eine offene Rechnung oder Gutschrift ist kein Befund, eine Zahlung über den Betrag hinaus oder in die falsche Richtung ist einer."""
    run(db, WisoFile().invoice(1, '2026001', gross=gross, paystate=10).write(tmp_path / 'a.fdb'))
    if paid:
        invoice_id = query(db, 'SELECT ID FROM Invoices')[0][0]
        db.link_invoice_to_transaction(invoice_id, statement(db, amount=paid), paid)
    assert [finding['text'] for finding in db.find_payment_inconsistencies()] == ([text] if text else [])


def test_the_refund_of_an_overpaid_invoice_is_no_finding_of_its_storno(db, tmp_path):
    """150 € auf eine Rechnung über 119 €, storniert und ganz erstattet: Die Stornorechnung trägt mehr, als sie ausweist – das ist richtig so."""
    source = WisoFile().invoice(1, '2026001').booking(BANK, DEBTORS, 150.0, 'Zahlung', group=900, day=PAID, invoice=1)
    run(db, source.write(tmp_path / 'a.fdb'))
    storno = db.cancel_invoice(invoice_id(db), '2026-03-01')
    assert db.assign_storno_refund(storno.storno_id, statement(db, amount=-150.0, day='2026-03-11', text='Erstattung')).ok
    assert [finding['text'] for finding in db.find_payment_inconsistencies() if finding['invoice_id'] == storno.storno_id] == []


def test_an_open_credit_note_is_no_finding_of_the_check_list(db, tmp_path):
    run(db, WisoFile().invoice(1, '2026001', gross=-50.0, paystate=10).write(tmp_path / 'a.fdb'))
    assert open_amount(db, '2026001') == minor('-50.00') and db.find_payment_inconsistencies() == []


# ── Was sich nicht zuordnen lässt, steht im Ergebnis ─────────────────────────

def two_entries_of_one_group():
    """Die Zahlung und eine Umbuchung desselben Vorgangs: Fehlt eine der beiden, kommt sie nicht zurück (der Vorgang ist bekannt)."""
    return (WisoFile().invoice(1, '2026001').booking(BANK, DEBTORS, 119.0, 'Zahlung Re 2026001', group=900, day=PAID, invoice=1)
            .booking(WAITING, REVENUE, 119.0, 'Umbuchung', group=900, day=PAID))


def test_a_payment_whose_entry_is_gone_is_reported_while_the_invoice_is_open(db, tmp_path):
    """Der Satz der Zahlung ist in der App gelöscht: Er kommt nicht zurück, und die Rechnung bliebe ohne ein Wort offen."""
    path = two_entries_of_one_group().write(tmp_path / 'a.fdb')
    run(db, path)
    db.delete_transaction(entry_id(db, 'Zahlung Re 2026001'))
    assert open_amount(db, '2026001') == minor('119.00') and payments_of(db, '2026001') == []

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and payments_of(db, '2026001') == []
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist nicht zugeordnet – ihr Buchungssatz steht nicht (mehr) so in den Büchern.']


def test_a_payment_whose_entry_is_gone_is_no_matter_once_the_invoice_is_settled(db, tmp_path):
    path = two_entries_of_one_group().write(tmp_path / 'a.fdb')
    run(db, path)
    db.delete_transaction(entry_id(db, 'Zahlung Re 2026001'))
    assert db.assign_invoice_payment(query(db, 'SELECT ID FROM Invoices')[0][0], statement(db)).ok

    _result, payments = run(db, path)

    assert (payments['payments_linked'], payments['payment_warnings']) == (0, [])


def test_a_payment_whose_entry_has_another_amount_in_the_app_is_not_linked(db, tmp_path):
    """Der Satz ist in der App geändert, seine Zuordnung entfernt: Welcher Betrag gilt, weiß der Import nicht."""
    path = two_entries_of_one_group().write(tmp_path / 'a.fdb')
    run(db, path)
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments')[0][0])
    execute(db, 'UPDATE Bookings SET Amount = 1000000 WHERE ID = ?', (entry_id(db, 'Zahlung Re 2026001'),))

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and payments_of(db, '2026001') == []
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist nicht zugeordnet – ihr Buchungssatz steht nicht (mehr) so in den Büchern.']


@pytest.mark.parametrize('assigned', [0, 50.0])
def test_the_payment_of_another_invoice_with_the_same_number_is_not_linked(db, tmp_path, assigned):
    """Dieselbe Nummer, in der App und in der Datei je eine andere Rechnung: Die Zahlung gehört nicht zu der in der App."""
    run(db, WisoFile().invoice(1, '2026001', gross=238.0, paystate=10).write(tmp_path / 'a.fdb'))
    if assigned:
        assert db.assign_invoice_payment(query(db, 'SELECT ID FROM Invoices')[0][0], statement(db, amount=assigned)).ok

    _result, payments = run(db, paid_invoice().write(tmp_path / 'b.fdb'))

    assert payments['payments_linked'] == 0 and open_amount(db, '2026001') == minor('238.00') - round(assigned * 10000)
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: In der App steht sie mit 238,00 €, in der Datenbank mit 119,00 € – neue Zahlungen sind nicht zugeordnet.']


def test_another_amount_in_the_app_is_no_matter_while_no_payment_is_new(db, tmp_path):
    path = paid_invoice().write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, 'UPDATE Invoices SET SumGross = 2380000')
    assert run(db, path)[1]['payment_warnings'] == []


def test_a_payment_that_fails_halfway_leaves_nothing_behind(db, tmp_path, monkeypatch):
    """Die Zuordnung ist geschrieben, der offene Betrag lässt sich nicht rechnen: Sie wird zurückgenommen, die der anderen Rechnungen bleiben."""
    recalc = db._recalc_invoice

    def failing(conn, invoice):
        if conn.execute('SELECT InvoiceNumber FROM Invoices WHERE ID = ?', (invoice,)).fetchone()[0] == '2026001':
            raise RuntimeError('Probe')
        return recalc(conn, invoice)
    monkeypatch.setattr(db, '_recalc_invoice', failing)

    _result, payments = run(db, collective().write(tmp_path / 'a.fdb'))

    assert payments_of(db, '2026001') == [] and payments_of(db, '2026002') == [(entry_id(db, 'Zahlung Re 2026002'), 1190000, 'entry')]
    assert (payments['payments_linked'], payments['payment_warnings']) == (1, [f'Rechnung 2026001: {PAYMENT_FAILED}'])


def test_of_two_invoices_with_one_number_the_one_in_the_app_gets_its_payments(db, tmp_path):
    """Die App legt von zwei Rechnungen einer Nummer die erste der Datei an. Der Satz der zweiten steht vor dem der ersten – maßgeblich ist er nicht."""
    source = (WisoFile().invoice(1, '2026001').invoice(2, '2026001', gross=119.0, day='2026-01-15')
              .booking(BANK, DEBTORS, 100.0, 'Zahlung der zweiten', group=900, day=PAID, invoice=2)
              .booking(BANK, DEBTORS, 119.0, 'Zahlung der ersten', group=901, day=PAID, invoice=1))
    path = source.write(tmp_path / 'a.fdb')
    for linked in (1, 0):
        _result, payments = run(db, path)
        assert payments['payments_linked'] == linked and payments_of(db, '2026001') == [(entry_id(db, 'Zahlung der ersten'), 1190000, 'entry')]
        assert payments['payment_warnings'] == [
            'Rechnung 2026001: Die Nummer tragen in der Datenbank mehrere Rechnungen – zugeordnet sind nur die Zahlungen der ersten.']
    db.link_invoice_to_transaction(invoice_id(db), entry_id(db, 'Zahlung der zweiten'), 100.0)              # so ordnete eine ältere Version zu
    assert run(db, path)[1]['payment_warnings'][1:] == [stray('2026001', '100,00')]


def test_a_payment_is_not_linked_to_an_invoice_cancelled_in_the_app(db, tmp_path):
    run(db, WisoFile().invoice(1, '2026001', paystate=10).write(tmp_path / 'a.fdb'))
    execute(db, "UPDATE Invoices SET Status = 'cancelled'")

    _result, payments = run(db, paid_invoice().write(tmp_path / 'b.fdb'))

    assert payments['payments_linked'] == 0 and payments_of(db, '2026001') == []
    assert payments['payment_warnings'] == ['Rechnung 2026001: In der App storniert – die Zahlung über 119,00 € ist nicht zugeordnet.']


def test_a_credit_note_and_its_repayment_are_linked_once(db, tmp_path):
    """Eine Gutschrift: Brutto und Zahlung negativ (Debitor an Bank)."""
    source = WisoFile().invoice(1, '2026001', gross=-119.0).booking(DEBTORS, BANK, 119.0, 'Erstattung', group=900, day=PAID, invoice=1)
    path = source.write(tmp_path / 'a.fdb')
    run(db, path)
    assert [row[1] for row in payments_of(db, '2026001')] == [-1190000] and open_amount(db, '2026001') == 0
    _result, payments = run(db, path)
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and len(payments_of(db, '2026001')) == 1


@pytest.mark.parametrize('bank, notes', [
    (True, []),
    (False, ['Rechnung 2026001: Die Zahlung über -119,00 € ist schon einer anderen Buchung zugeordnet – nicht noch einmal zugeordnet, bitte prüfen, ob sie doppelt gebucht ist.']),
], ids=['Kontoumsatz-der-Datei', 'Kontoauszug'])
def test_a_payout_that_the_app_assigned_is_not_linked_a_second_time(db, tmp_path, bank, notes):
    """Die Gutschrift kam offen herein und mit ihr ihre Forderung („Wartekonto an Debitoren“), ausgezahlt wurde sie in der App. Die neuere Datei führt dieselbe Auszahlung."""
    def source(paid):
        tables = with_line(-119.0) if bank else {}
        file = (WisoFile(**{**tables, **({} if paid or not bank else {'payments': []})}).invoice(1, '2026001', gross=-119.0, paystate=30 if paid else 10)
                .booking(WAITING, DEBTORS, 119.0, 'Gutschrift', group=800, day='2026-01-10', ref='2026001', invoice=1))
        return file.booking(DEBTORS, BANK, 119.0, 'Auszahlung', group=900, day=PAID, invoice=1, payment=51) if paid else file
    run(db, source(False).write(tmp_path / 'a.fdb'))
    movement = movements(db)[0][0] if bank else statement(db, -119.0)
    assert db.assign_payout(invoice_id(db), movement).ok and db.find_payment_inconsistencies() == []
    before = payments_of(db, '2026001')

    _result, payments = run(db, source(True).write(tmp_path / 'b.fdb'))

    assert (payments['payments_linked'], payments['payment_warnings']) == (0, notes)
    assert payments_of(db, '2026001') == before and open_amount(db, '2026001') == 0


# ── Umbuchungen, Raten, Erstattungen: Was ist dieselbe Zahlung? ──────────────

CLEARING = 1360


def via_clearing(same_group=True, **bank):
    """Der Kunde zahlt auf das Verrechnungskonto, von dort geht das Geld auf die Bank – beide Sätze nennen die Rechnung."""
    return (WisoFile(**bank).invoice(1, '2026001').booking(CLEARING, DEBTORS, 119.0, 'Zahlung', group=900, day='2026-02-18', invoice=1)
            .booking(BANK, CLEARING, 119.0, 'Auszahlung', group=900 if same_group else 901, day=PAID, invoice=1, payment=51))


@pytest.mark.parametrize('same_group', [True, False])
@pytest.mark.parametrize('bank', [{}, with_line()], ids=['ohne', 'mit'])
def test_a_transfer_between_own_accounts_is_no_second_payment(db, tmp_path, same_group, bank):
    path = via_clearing(same_group, **bank).write(tmp_path / 'a.fdb')
    _result, payments = run(db, path)
    assert payments['payments_linked'] == 1 and payments_of(db, '2026001') == [(entry_id(db, 'Zahlung'), 1190000, 'entry')]
    assert open_amount(db, '2026001') == 0
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


def transfer_of(db):
    """Die Buchung, an der eine ältere Version die Umbuchung zugeordnet hat: ihre Bewegung, sonst ihr Satz."""
    entry = entry_id(db, 'Auszahlung')
    return parent_of(db, entry) or entry


@pytest.mark.parametrize('same_group', [True, False])
@pytest.mark.parametrize('bank', [{}, with_line()], ids=['ohne', 'mit'])
def test_a_stock_with_the_payment_on_the_transfer_is_recognised(db, tmp_path, same_group, bank):
    """So steht es, wenn der Nutzer die Bewegung der Bank zugeordnet hat: an der Umbuchung statt am Satz der Zahlung – es ist dasselbe Geld."""
    path = via_clearing(same_group, **bank).write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, 'UPDATE InvoicePayments SET BookingID = ?', (transfer_of(db),))
    stock = snapshot(db)
    _result, payments = run(db, path)
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


@pytest.mark.parametrize('same_group', [True, False])
@pytest.mark.parametrize('bank', [{}, with_line()], ids=['ohne', 'mit'])
def test_a_transfer_that_an_earlier_import_linked_too_is_named(db, tmp_path, same_group, bank):
    path = via_clearing(same_group, **bank).write(tmp_path / 'a.fdb')
    run(db, path)
    db.link_invoice_to_transaction(query(db, 'SELECT ID FROM Invoices')[0][0], transfer_of(db), 119.0)
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and snapshot(db) == stock
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Zugeordnet ist auch die Umbuchung über 119,00 € zwischen zwei Zahlungskonten – das ist dieselbe Zahlung noch einmal, bitte diese '
        'Zuordnung entfernen.']


def test_a_transfer_is_the_payment_when_the_invoice_has_no_other(db, tmp_path):
    source = WisoFile().invoice(1, '2026001').booking(BANK, CLEARING, 119.0, 'Auszahlung', group=900, day=PAID, invoice=1)
    _result, payments = run(db, source.write(tmp_path / 'a.fdb'))
    assert payments['payments_linked'] == 1 and open_amount(db, '2026001') == 0


@pytest.mark.parametrize('account,amount', [(DEBTORS, '19.00'), (DEBTORS, '119.00'), (SUPPLIES, '3.50')], ids=['Teilerstattung', 'Rücklastschrift', 'Gebühr'])
def test_money_that_went_back_does_not_take_the_place_of_the_payment(db, tmp_path, account, amount):
    """Nur die Auszahlung vom Verrechnungskonto nennt die Rechnung; später kommt ein Satz dazu, mit dem Geld von der Bank geht. Die Auszahlung bleibt die Zahlung."""
    def source(back):
        file = WisoFile().invoice(1, '2026001').booking(BANK, CLEARING, 119.0, 'Auszahlung', group=900, day=PAID, invoice=1)
        return file.booking(account, BANK, float(amount), 'Zurück', group=901, day='2026-03-10', invoice=1) if back else file
    run(db, source(False).write(tmp_path / 'a.fdb'))

    _result, payments = run(db, source(True).write(tmp_path / 'b.fdb'))

    assert payments['payment_warnings'] == [] and open_amount(db, '2026001') == minor(amount)
    assert [row[:2] for row in payments_of(db, '2026001')] == [(entry_id(db, 'Auszahlung'), 1190000), (entry_id(db, 'Zurück'), -minor(amount))]


def unclear(number, counted=True):
    return (f'Rechnung {number}: Die Umbuchung über 119,00 € zwischen zwei Zahlungskonten zählt {"" if counted else "nicht "}als Zahlung – ob sie eine ist, '
            'zeigen die anderen Buchungssätze der Rechnung nicht, bitte prüfen.')


@pytest.mark.parametrize('first', [[(BANK, DEBTORS, 119.0)], [(CLEARING, DEBTORS, 119.0), (BANK, CLEARING, 115.5)]], ids=['auf der Bank', 'über das Verrechnungskonto'])
def test_a_part_payment_that_only_its_transfer_shows_is_linked_and_named(db, tmp_path, first):
    """Die zweite Hälfte kam über das Verrechnungskonto, und nur die Auszahlung von dort nennt die Rechnung. Sie passt zum offenen Betrag."""
    source = WisoFile().invoice(1, '2026001', gross=238.0)
    for debit, credit, amount in first:
        source.booking(debit, credit, amount, 'Hälfte 1', group=900, day=PAID, invoice=1)
    path = source.booking(BANK, CLEARING, 119.0, 'Hälfte 2', group=901, day='2026-03-25', invoice=1).write(tmp_path / 'a.fdb')

    _result, payments = run(db, path)

    assert (payments['payments_linked'], payments['payment_warnings']) == (2, [unclear('2026001')]) and open_amount(db, '2026001') == 0
    stock = snapshot(db)
    assert run(db, path)[1]['payment_warnings'] == [unclear('2026001')] and snapshot(db) == stock


@pytest.mark.parametrize('second,note', [((1210, 19.0), []), ((CLEARING, 19.0), ['angenommen'])], ids=['vom Bankkonto', 'vom Verrechnungskonto'])
def test_only_a_bank_account_balances_a_refund(db, tmp_path, second, note):
    """Der Bank fehlen nach einer Erstattung 19 €, und gleich viel kommt von einem anderen Konto: Vom Bankkonto ist es der Ausgleich, vom Verrechnungskonto eher
    eine weitere Zahlung."""
    bank_account(db, 'Zweitkonto', 1810)
    (account, amount), first = second, 100.0 if note else 119.0
    path = (WisoFile().invoice(1, '2026001').booking(BANK if note else CLEARING, DEBTORS, first, 'Zahlung', group=900, day=PAID, invoice=1)
            .booking(DEBTORS, BANK, 19.0, 'Zurück', group=901, day='2026-03-10', invoice=1)
            .booking(BANK, account, amount, 'Vom anderen Konto', group=902, day='2026-03-11', invoice=1)).write(tmp_path / 'a.fdb')
    _result, payments = run(db, path)
    assert payments['payments_linked'] == 2 + len(note)
    assert payments['payment_warnings'] == [unclear('2026001').replace('119,00', '19,00') for _kind in note]


def test_a_transfer_whose_money_no_entry_shows_does_not_overpay_the_invoice(db, tmp_path):
    """Das Geld ging über drei Konten, und der Satz in der Mitte nennt die Rechnung nicht."""
    bank_account(db, 'Zweitkonto', 1810)
    path = (WisoFile().invoice(1, '2026001').booking(1210, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1)
            .booking(CLEARING, 1210, 119.0, 'Weg 1', group=901, day=PAID)
            .booking(BANK, CLEARING, 119.0, 'Weg 2', group=902, day=PAID, invoice=1)).write(tmp_path / 'a.fdb')

    _result, payments = run(db, path)

    assert payments['payment_warnings'] == [unclear('2026001', False)] and payments_of(db, '2026001') == [(entry_id(db, 'Zahlung'), 1190000, 'entry')]
    db.link_invoice_to_transaction(invoice_id(db), entry_id(db, 'Weg 2'), 119.0)                            # so ordnete eine ältere Version zu
    stock = snapshot(db)
    assert run(db, path)[1]['payment_warnings'] == [
        'Rechnung 2026001: Zugeordnet ist auch die Umbuchung über 119,00 € zwischen zwei Zahlungskonten – bitte prüfen.'] and snapshot(db) == stock


def test_money_that_goes_on_with_other_money_is_no_second_payment(db, tmp_path):
    """Nur Umbuchungen nennen die Rechnung: 119 € kommen auf das zweite Konto und gehen von dort mit anderem Geld weiter."""
    bank_account(db, 'Zweitkonto', 1810)
    path = (WisoFile().invoice(1, '2026001').booking(1210, CLEARING, 119.0, 'Auszahlung', group=900, day=PAID, invoice=1)
            .booking(BANK, 1210, 500.0, 'Weiter', group=901, day=PAID, invoice=1)).write(tmp_path / 'a.fdb')
    for linked in (1, 0):
        _result, payments = run(db, path)
        assert (payments['payments_linked'], payments['payment_warnings']) == (linked, [])
        assert payments_of(db, '2026001') == [(entry_id(db, 'Auszahlung'), 1190000, 'entry')] and open_amount(db, '2026001') == 0


INSTALMENTS = dict(accounts=[GIRO], payments=[(51, 1), (52, 2)],
                   lines=[line(1, amount=59.5, day='2026-01-20 00:00:00', text='Rate 1'), line(2, amount=59.5, day=f'{PAID} 00:00:00', text='Rate 2')])


def test_transfers_without_another_payment_count_once_per_way(db, tmp_path):
    """Zwei Umbuchungen vom selben Konto sind zwei Zahlungen; die Kette über zwei eigene Konten ist eine."""
    bank_account(db, 'Zweitkonto', 1810)
    source = WisoFile().invoice(1, '2026001').invoice(2, '2026002')
    for text in ('Teil 1', 'Teil 2'):
        source.booking(BANK, CLEARING, 59.5, text, group=NO_GROUP, day=PAID, invoice=1)
    source.booking(1210, CLEARING, 119.0, 'Weg 1', group=900, day=PAID, invoice=2).booking(BANK, 1210, 119.0, 'Weg 2', group=900, day=PAID, invoice=2)

    run(db, source.write(tmp_path / 'a.fdb'))

    assert payments_of(db, '2026001') == [(entry_id(db, text), 595000, 'entry') for text in ('Teil 1', 'Teil 2')]
    assert payments_of(db, '2026002') == [(entry_id(db, 'Weg 1'), 1190000, 'entry')]


def test_an_instalment_on_another_bank_line_is_another_payment(db, tmp_path):
    """Zwei gleich hohe Raten auf zwei Umsätzen: Die erste ist in der App zugeordnet, die zweite führt nur die Datei. Sie ist nicht dieselbe."""
    run(db, WisoFile(**INSTALMENTS).invoice(1, '2026001', paystate=10).write(tmp_path / 'a.fdb'))
    (first, _day, _amount), (second, _day, _amount) = movements(db)
    assert db.assign_invoice_payment(query(db, 'SELECT ID FROM Invoices')[0][0], first).ok
    source = WisoFile(**INSTALMENTS).invoice(1, '2026001', paystate=20).booking(BANK, DEBTORS, 59.5, 'Rate 2', group=900, day=PAID, invoice=1, payment=52)

    _result, payments = run(db, source.write(tmp_path / 'b.fdb'))

    assert payments['payments_added'] == ['2026001: 59,50 €'] and payments['payment_warnings'] == []
    assert payments_of(db, '2026001') == [(first, 595000, 'bank'), (second, 595000, 'bank')] and open_amount(db, '2026001') == 0


def test_instalments_weeks_apart_are_not_the_same_payment(db, tmp_path):
    """Rate 1 kam mit dem Kontoauszug und ist in der App zugeordnet; die Datei führt nur die Raten 2 und 3. Beide kommen dazu, und der Hinweis nennt die, die
    sie nicht kennt."""
    run(db, WisoFile().invoice(1, '2026001', gross=178.5, paystate=10).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(query(db, 'SELECT ID FROM Invoices')[0][0], statement(db, amount=59.5, day='2026-01-20', text='Rate 1')).ok
    source = WisoFile().invoice(1, '2026001', gross=178.5)
    for number, day in ((2, '2026-02-20'), (3, '2026-03-20')):
        source.booking(BANK, DEBTORS, 59.5, f'Rate {number}', group=900 + number, day=day, invoice=1)
    path = source.write(tmp_path / 'b.fdb')

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 2 and open_amount(db, '2026001') == 0
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Neu zugeordnet sind 119,00 €; daneben sind 59,50 € zugeordnet, die nicht in der Datenbank stehen – bitte prüfen, ob eine '
        'Zahlung doppelt gebucht ist.']
    assert run(db, path)[1]['payment_warnings'] == []                              # genannt wird es nur, wenn etwas dazukommt


def test_an_overpayment_and_its_refund_are_linked_in_one_run(db, tmp_path):
    """Die Rechnung ist in der App bezahlt. Die Datei führt dazu eine Überzahlung und ihre Erstattung: Zusammen passen sie, gleich in welcher Reihenfolge."""
    run(db, WisoFile().invoice(1, '2026001', paystate=10).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(query(db, 'SELECT ID FROM Invoices')[0][0], statement(db)).ok
    source = (WisoFile().invoice(1, '2026001').booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1)
              .booking(BANK, DEBTORS, 19.0, 'Zu viel', group=901, day=PAID, invoice=1)
              .booking(DEBTORS, BANK, 19.0, 'Zurück', group=902, day='2026-02-27', invoice=1))
    path = source.write(tmp_path / 'b.fdb')

    _result, payments = run(db, path)

    assert [row[1] for row in payments_of(db, '2026001')] == [1190000, 190000, -190000] and open_amount(db, '2026001') == 0
    stock = snapshot(db)
    _result, payments = run(db, path)
    assert payments['payments_linked'] == 0 and snapshot(db) == stock


# ── Eine Buchung bezahlt nicht zwei Rechnungen ───────────────────────────────

def moved_payment(invoice, group=900, number=1, **bank):
    """Eine Zahlung und zwei offene Rechnungen; ``invoice`` sagt, zu welcher sie in der Datei gehört."""
    return (WisoFile(**bank).invoice(1, '2026001').invoice(2, '2026002')
            .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=group, number=number, day=PAID, invoice=invoice, payment=51))


@pytest.mark.parametrize('bank', [{}, with_line()], ids=['ohne', 'mit'])
@pytest.mark.parametrize('group,number', [(900, 1), (950, 7)], ids=['derselbe', 'neu'])
def test_a_payment_moved_to_another_invoice_is_not_counted_twice(db, tmp_path, bank, group, number):
    """In der Quelle umgehängt (oder neu angelegt): Die Zuordnung der App bleibt, die neue kommt erst, wenn der Nutzer die alte entfernt hat."""
    run(db, moved_payment(2, **bank).write(tmp_path / 'a.fdb'))
    before = payments_of(db, '2026002')
    path = moved_payment(1, group, number, **bank).write(tmp_path / 'b.fdb')

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and payments_of(db, '2026001') == [] and payments_of(db, '2026002') == before
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist nicht zugeordnet – ihre Buchung ist noch der Rechnung 2026002 zugeordnet. Dort entfernen und den '
        'Import wiederholen.']
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments')[0][0])
    _result, payments = run(db, path)
    assert payments_of(db, '2026001') == before and payments_of(db, '2026002') == [] and payments['payment_warnings'] == []


def misplaced(number, advice='die Zuordnung entfernen und den Import wiederholen'):
    return (f'Rechnung {number}: Die Zahlung über 119,00 € ist einer Buchung zugeordnet, die nach der Datenbank nicht zu dieser Rechnung gehört – '
            f'{advice}.')


def of_other(number, other, advice='Dort entfernen und den Import wiederholen', amount='119,00'):
    return f'Rechnung {number}: Die Zahlung über {amount} € ist nicht zugeordnet – ihre Buchung ist noch der Rechnung {other} zugeordnet. {advice}.'


def both_paid(first, second, second_group=901, **bank):
    """Zwei Zahlungen und zwei Rechnungen; ``first`` und ``second`` sagen, zu welcher Rechnung sie in der Datei gehören."""
    return moved_payment(first, **bank).booking(BANK, DEBTORS, 119.0, 'Zahlung 2', group=second_group, number=2, day='2026-02-25', invoice=second, payment=52)


def detach(db, text):
    """Einen Satz von seiner Bewegung lösen, wie im Bank-Editor."""
    db.remove_split_row(entry_id(db, text))
    assert parent_of(db, entry_id(db, text)) is None


def unassign(db, number):
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments WHERE InvoiceID = ?', (invoice_id(db, number),))[0][0])


@pytest.mark.parametrize('group,named', [(901, [misplaced('2026002')]), (900, [])], ids=['zwei Vorgänge', 'ein Vorgang'])
def test_a_payment_moved_while_the_other_invoice_got_its_own_pays_only_one(db, tmp_path, group, named):
    """In der Quelle berichtigt: Die Zahlung der zweiten Rechnung gehört der ersten, und die zweite hat ihre eigene bekommen. An der alten Zuordnung
    vorbei bezahlte dieselbe Buchung beide."""
    run(db, both_paid(2, None, group).write(tmp_path / 'a.fdb'))
    path = both_paid(1, 2, group).write(tmp_path / 'b.fdb')

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and payments_of(db, '2026001') == []
    assert payments['payment_warnings'] == [of_other('2026001', '2026002'), *named]
    unassign(db, '2026002')                                                       # was der Hinweis rät
    assert run(db, path)[1]['payment_warnings'] == []
    assert payments_of(db, '2026001') == [(entry_id(db, 'Zahlung'), 1190000, 'entry')]
    assert payments_of(db, '2026002') == [(entry_id(db, 'Zahlung 2'), 1190000, 'entry')]


def stray(number, amount='119,00'):
    return f'Rechnung {number}: Zugeordnet sind {amount} € an einer Buchung, die nach der Datenbank nicht zu ihr gehört – bitte prüfen.'


def test_a_payment_that_the_source_took_from_its_invoice_is_named_at_the_movement_of_the_statement(db, tmp_path):
    """Die Datei kennt keine Kontoumsätze; zugeordnet ist die Bewegung aus dem Kontoauszug, unter der ihr Satz steht."""
    run(db, moved_payment(None).write(tmp_path / 'a.fdb'))
    bank = statement(db)
    db.link_bank_to_entries()
    run(db, moved_payment(1).write(tmp_path / 'b.fdb'))
    assert payments_of(db, '2026001') == [(bank, 1190000, 'bank')]              # Vorbedingung
    assert run(db, moved_payment(None).write(tmp_path / 'c.fdb'))[1]['payment_warnings'] == [stray('2026001')]


def test_a_payment_that_the_source_took_from_its_invoice_is_named(db, tmp_path):
    """In der Quelle gelöst: Die Zuordnung der App bleibt, steht aber im Ergebnis, bis der Nutzer sie entfernt."""
    run(db, both_paid(1, 2).write(tmp_path / 'a.fdb'))
    path = both_paid(None, 2).write(tmp_path / 'b.fdb')
    stock = snapshot(db)

    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [stray('2026001')] and snapshot(db) == stock

    unassign(db, '2026001')
    _result, payments = run(db, path)
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and payments_of(db, '2026001') == []


def test_a_payment_taken_away_from_two_invoices_is_named_at_each_of_them_only(db, tmp_path):
    """Der Bestand einer älteren Version: dieselbe Buchung an zwei Rechnungen, und die Datei gibt sie jetzt keiner. Dass sie mehr trägt, als sie hat, ist dasselbe."""
    run(db, both_paid(1, 1).write(tmp_path / 'a.fdb'))
    db.link_invoice_to_transaction(invoice_id(db, '2026002'), entry_id(db, 'Zahlung'), 119.0)
    assert run(db, both_paid(None, 1).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == [stray('2026001'), stray('2026002')]


def test_the_only_payment_that_the_source_took_away_is_named(db, tmp_path):
    """Kein Satz der Datei nennt mehr eine Rechnung."""
    run(db, moved_payment(1).write(tmp_path / 'a.fdb'))
    assert run(db, moved_payment(None).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == [stray('2026001')]


def test_a_payment_taken_away_beside_a_new_one_is_named_once(db, tmp_path):
    """Die Rechnung bekommt in der Quelle eine andere Zahlung: Dass die alte „nicht in der Datenbank steht“, stimmte nicht."""
    def source(old, new):
        return (WisoFile().invoice(1, '2026001', gross=238.0, paystate=20).booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=old)
                .booking(BANK, DEBTORS, 60.0, 'Zahlung 2', group=901, day=PAID, invoice=new))
    run(db, source(1, None).write(tmp_path / 'a.fdb'))
    _result, payments = run(db, source(None, 1).write(tmp_path / 'b.fdb'))
    assert payments['payments_linked'] == 1 and payments['payment_warnings'] == [stray('2026001')]


@pytest.mark.parametrize('bank', [{}, with_line()], ids=['am Satz', 'an der Bewegung'])
def test_an_entry_of_the_invoice_that_is_no_payment_any_more_is_no_stray(db, tmp_path, bank):
    """In der Quelle umkontiert: Der Satz bewegt kein Geld mehr, nennt die Rechnung aber weiter. Zu ihr gehört die Buchung also."""
    run(db, paid_invoice(**bank).write(tmp_path / 'a.fdb'))
    path = (WisoFile(**bank).invoice(1, '2026001').booking(SUPPLIES, DEBTORS, 119.0, 'Zahlung Re 2026001', group=900, day=PAID, invoice=1, payment=51)
            .write(tmp_path / 'b.fdb'))
    assert run(db, path)[1]['payment_warnings'] == [] and len(payments_of(db, '2026001')) == 1


def test_a_payment_whose_entry_or_invoice_left_the_source_is_no_stray(db, tmp_path):
    """Den gelöschten Satz nennt das Ergebnis selbst; über eine Rechnung, die sie nicht führt, sagt die Datei nichts."""
    run(db, moved_payment(1).write(tmp_path / 'a.fdb'))
    stock = snapshot(db)
    result, payments = run(db, WisoFile().invoice(1, '2026001').invoice(2, '2026002').write(tmp_path / 'b.fdb'))
    assert (result['orphaned_rows_count'], payments['payment_warnings']) == (1, [])
    path = WisoFile().invoice(2, '2026002').booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, number=1, day=PAID, payment=51).write(tmp_path / 'c.fdb')
    result, payments = run(db, path)
    assert (result['orphaned_rows_count'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


def test_a_payment_moved_between_two_entries_of_its_invoice_is_misplaced(db, tmp_path):
    """Beide Sätze kennt die Datei, die Zahlung ist jetzt der andere: Nichts ist doppelt gebucht."""
    run(db, both_paid(1, None).write(tmp_path / 'a.fdb'))
    path = both_paid(None, 1).write(tmp_path / 'b.fdb')
    assert run(db, path)[1]['payment_warnings'] == [misplaced('2026001')]
    unassign(db, '2026001')
    assert run(db, path)[1]['payment_warnings'] == [] and payments_of(db, '2026001') == [(entry_id(db, 'Zahlung 2'), 1190000, 'entry')]


def test_an_old_assignment_on_a_movement_that_the_source_fills_itself_is_named(db, tmp_path):
    """Beide Hälften des Umsatzes hat die Quelle gebucht. Die erste gehörte der zweiten Rechnung und gehört jetzt der ersten; für die andere nennt sie keine."""
    def source(invoice):
        return moved_payment(invoice, **with_line(238.0)).booking(BANK, DEBTORS, 119.0, 'Andere Hälfte', group=901, number=2, day=PAID, payment=51)
    run(db, source(2).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)

    _result, payments = run(db, source(1).write(tmp_path / 'b.fdb'))

    assert payments_of(db, '2026001') == payments_of(db, '2026002') == [(movement, 1190000, 'bank')]
    assert payments['payment_warnings'] == [stray('2026002')]


def test_a_misplaced_payment_whose_own_entry_is_not_in_the_books_gets_no_advice(db, tmp_path):
    """Der Satz, zu dem sie nach der Datei gehört, steht in der App mit einem anderen Betrag: Nach dem Entfernen ordnete kein Import sie wieder zu."""
    run(db, both_paid(1, None).write(tmp_path / 'a.fdb'))
    execute(db, "UPDATE Bookings SET Amount = 1180000 WHERE Text = 'Zahlung 2'")
    assert run(db, both_paid(None, 1).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == [misplaced('2026001', 'bitte prüfen')]


@pytest.mark.parametrize('group', [900, NO_GROUP], ids=['mit Vorgang', 'ohne Vorgang'])
def test_the_part_that_the_user_has_assigned_does_not_hide_the_one_of_the_source(db, tmp_path, group):
    """Die eine Hälfte des Umsatzes hat die Datei der ersten Rechnung gegeben und wieder genommen, die andere hat der Nutzer der zweiten zugeordnet. Was die App
    geschrieben hat, sagen ihre eigenen Sätze – nicht ein Satz der Datei, der die Rechnungsnummer als Beleg-Nr. trägt."""
    def source(invoice):
        return (WisoFile(**with_line(238.0)).invoice(1, '2026001').invoice(2, '2026002', paystate=10)
                .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=group, number=1, day=PAID, ref='2026001', invoice=invoice, payment=51))
    run(db, source(1).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movements(db)[0][0]).ok
    assert run(db, source(None).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == [stray('2026001')]


def test_an_entry_of_the_source_makes_no_assignment_one_of_the_app(db, tmp_path):
    """Auch dann nicht, wenn er die Marke der App und die Rechnungsnummer trägt (dieselbe Regel wie ``_payment_children``): Die Zahlung ist zugeordnet, es ist
    nicht der Rest neben ihr."""
    path = part_beside_the_rest(1).write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, "UPDATE Bookings SET Status = 'invoice_payment', DocumentNumber = '2026001' WHERE Text = 'Teil'")
    stock = snapshot(db)
    assert run(db, path)[1]['payment_warnings'] == [] and snapshot(db) == stock


def test_a_payment_moved_on_a_movement_with_room_is_named(db, tmp_path):
    """Die Bewegung trägt mehr, als die Datei dort bucht: Beide Rechnungen sehen bezahlt aus, das Geld ist aber nur einmal gebucht."""
    run(db, moved_payment(2, **with_line(238.0)).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    _result, payments = run(db, moved_payment(1, **with_line(238.0)).write(tmp_path / 'b.fdb'))
    assert payments_of(db, '2026001') == payments_of(db, '2026002') == [(movement, 1190000, 'bank')]
    assert payments['payment_warnings'] == [stray('2026002')]


@pytest.mark.parametrize('rest', [False, True], ids=['Rest frei', 'Rest zugeordnet'])
def test_a_payment_moved_after_its_entry_was_detached_is_named_at_the_old_invoice(db, tmp_path, rest):
    """Unter der Bewegung steht kein Satz mehr, der sagte, wem sie gehört. Die Datei kennt aber ihren Umsatz – auch wenn der Nutzer den Rest daneben schon der
    anderen Rechnung zugeordnet hat."""
    def source(invoice):
        return (WisoFile(**with_line(200.0)).invoice(1, '2026001', gross=81.0).invoice(2, '2026002', gross=238.0, paystate=20)
                .booking(BANK, DEBTORS, 81.0, 'Zahlung', group=900, day=PAID, invoice=invoice, payment=51))
    run(db, source(1).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    if rest:
        assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok and payments_of(db, '2026002') == [(movement, 1190000, 'bank')]
    detach(db, 'Zahlung')
    path = source(2).write(tmp_path / 'b.fdb')
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [
            *['Rechnung 2026002: Zugeordnet sind 119,00 €, nach der Datenbank müssten es 81,00 € sein – bitte prüfen.'] * rest, stray('2026001', '81,00')]


def differs(number, there, wanted, advice='bitte prüfen'):
    return f'Rechnung {number}: Zugeordnet sind {there} €, nach der Datenbank müssten es {wanted} € sein – {advice}.'


@pytest.mark.parametrize('detached', [False, True], ids=['Satz an der Bewegung', 'Satz gelöst'])
@pytest.mark.parametrize('moved', [1, None], ids=['andere Rechnung', 'keine Rechnung'])
def test_a_payment_moved_while_the_new_one_of_its_invoice_was_left_out_is_named(db, tmp_path, moved, detached):
    """Die Quelle nimmt der Rechnung eine Zahlung und gibt ihr am selben Umsatz eine andere. Deren Satz bleibt draußen (die App hat die Bewegung gebucht): Die alte
    Zuordnung steht dann für keine von beiden."""
    def source(invoice, more):
        file = WisoFile(**with_line(400.0))
        for number in (1, 2, 3):
            file.invoice(number, f'202600{number}', gross=60.0, paystate=10)
        file.booking(BANK, DEBTORS, 60.0, 'Teil 1', group=900, day=PAID, invoice=invoice, payment=51)
        return file.booking(BANK, DEBTORS, 19.0, 'Teil 2', group=901, day=PAID, invoice=2, payment=51) if more else file
    run(db, source(2, False).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    if detached:
        detach(db, 'Teil 1')
    assert db.assign_invoice_payment(invoice_id(db, '2026003'), movement).ok
    path = source(moved, True).write(tmp_path / 'b.fdb')
    for _again in range(2):
        result, payments = run(db, path)
        assert result['bank_booked_in_app'] == 1 and payments_of(db, '2026002') == [(movement, 600000, 'bank')]
        assert payments['payment_warnings'] == [differs('2026002', '60,00', '19,00')]


@pytest.mark.parametrize('sign', [1, -1], ids=['Zahlung', 'Gutschrift'])
def test_a_payment_moved_while_the_entry_of_the_other_was_deleted_is_named(db, tmp_path, sign):
    """Eine Zuordnung steht für zwei Zahlungen. Den Satz der einen hat der Nutzer gelöscht, die andere gibt die Quelle einer anderen Rechnung."""
    sides = (BANK, DEBTORS) if sign > 0 else (DEBTORS, BANK)

    def source(invoice):
        return (WisoFile(**with_line(400.0 * sign)).invoice(1, '2026001', gross=238.0 * sign, paystate=10).invoice(2, '2026002', gross=119.0 * sign, paystate=10)
                .booking(*sides, 119.0, 'Teil 1', group=900, day=PAID, invoice=1, payment=51)
                .booking(REVENUE, WAITING, 5.0, 'Rest des Vorgangs', group=900, day=PAID, payment=51)
                .booking(*sides, 119.0, 'Teil 2', group=901, day=PAID, invoice=invoice, payment=51))
    run(db, source(1).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    assert payments_of(db, '2026001') == [(movement, 2380000 * sign, 'bank')]
    db.delete_transaction(entry_id(db, 'Teil 1'))
    minus = '-' if sign < 0 else ''
    path = source(2).write(tmp_path / 'b.fdb')
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [differs('2026001', f'{minus}238,00', f'{minus}119,00')]
        assert payments_of(db, '2026002') == [(movement, 1190000 * sign, 'bank')]


@pytest.mark.parametrize('changed, wanted', [(100.0, '100,00'), (0.0, '0,00')])
def test_an_amount_changed_in_the_source_is_named(db, tmp_path, changed, wanted):
    """Den geänderten Betrag eines bekannten Satzes übernimmt kein Import. An der Rechnung steht darum weiter der alte. Der Satz in den Büchern trägt ihn auch:
    Nach dem Entfernen käme nichts zurück, auch nicht, wenn die Quelle die Zahlung auf 0 gesetzt hat."""
    def source(amount):
        return WisoFile(**with_line()).invoice(1, '2026001').booking(BANK, DEBTORS, amount, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
    run(db, source(119.0).write(tmp_path / 'a.fdb'))
    path = source(changed).write(tmp_path / 'b.fdb')
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [differs('2026001', '119,00', wanted)]


def test_payments_exchanged_in_the_source_are_named_and_not_linked_again(db, tmp_path):
    run(db, both_paid(1, 2).write(tmp_path / 'a.fdb'))
    path = both_paid(2, 1).write(tmp_path / 'b.fdb')
    stock = snapshot(db)[-1]

    _result, payments = run(db, path)

    assert payments['payment_warnings'] == [misplaced('2026002'), misplaced('2026001')] and snapshot(db)[-1] == stock
    unassign(db, '2026001')
    assert run(db, path)[1]['payment_warnings'] == [misplaced('2026002'), of_other('2026001', '2026002')]
    unassign(db, '2026002')
    assert run(db, path)[1]['payment_warnings'] == []
    assert [payments_of(db, number)[0][0] for number in ('2026001', '2026002')] == [entry_id(db, 'Zahlung 2'), entry_id(db, 'Zahlung')]


@pytest.mark.parametrize('fixed', ['storniert', 'anderer Betrag'])
def test_no_advice_costs_an_invoice_its_payment(db, tmp_path, fixed):
    """An die zweite Rechnung ordnet kein Import mehr zu: Wer ihre Zuordnung entfernt, bekäme sie nicht wieder."""
    run(db, moved_payment(2).write(tmp_path / 'a.fdb'))
    if fixed == 'storniert':
        assert db.cancel_invoice(invoice_id(db, '2026002'), '2026-03-01').ok
    else:
        execute(db, "UPDATE Invoices SET SumGross = 1200000 WHERE InvoiceNumber = '2026002'")
    _result, payments = run(db, both_paid(1, 2).write(tmp_path / 'b.fdb'))
    assert payments['payments_linked'] == 0
    assert payments['payment_warnings'] == [of_other('2026001', '2026002', 'Bitte prüfen'), misplaced('2026002', 'bitte prüfen')]


def shared(number, other, advice=', nach der Datenbank gehört sie nur hierher – bitte dort entfernen'):
    return f'Rechnung {number}: Die Buchung ihrer Zahlung über 119,00 € ist auch der Rechnung {other} zugeordnet{advice}.'


def test_what_the_user_assigned_to_the_other_invoice_elsewhere_changes_no_advice(db, tmp_path):
    """Die Quelle hat die Zahlung umgehängt. Die andere Rechnung trägt dazu eine Zuordnung von Hand, aber an einer anderen Bewegung: Um die geht es nicht."""
    def source(invoice):
        return (WisoFile().invoice(1, '2026001').invoice(2, '2026002', gross=238.0, paystate=20)
                .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, number=1, day=PAID, invoice=invoice))
    run(db, source(2).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), statement(db, day='2026-04-20', text='Rest')).ok
    assert run(db, source(1).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == [of_other('2026001', '2026002')]


@pytest.mark.parametrize('counter', [DEBTORS, CLEARING], ids=['Zahlung', 'ungewisse Umbuchung'])
def test_no_advice_costs_the_other_invoice_a_payment_whose_entry_is_gone(db, tmp_path, counter):
    """Die Quelle hat die Zahlungen zweier Rechnungen getauscht, und der Satz, der jetzt zur ersten gehört, ist in der App gelöscht: Wer deren Zuordnung entfernt,
    bekäme dafür keine andere."""
    def source(first, second):
        return (WisoFile().invoice(1, '2026001', gross=238.0).invoice(2, '2026002').booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=first)
                .booking(BANK, counter, 119.0, 'Zahlung 2', group=901, day='2026-02-25', invoice=second)
                .booking(BANK, DEBTORS, 60.0, 'Teilzahlung', group=902, day=PAID, invoice=1).booking(SUPPLIES, 1400, 5.0, 'Anderes', group=901, day=PAID))
    run(db, source(1, 2).write(tmp_path / 'a.fdb'))
    db.delete_transaction(entry_id(db, 'Zahlung 2'))
    assert sorted(run(db, source(2, 1).write(tmp_path / 'b.fdb'))[1]['payment_warnings']) == [
        *[unclear('2026001')] * (counter == CLEARING), misplaced('2026001', 'bitte prüfen'), of_other('2026002', '2026001', 'Bitte prüfen')]


def test_no_advice_costs_the_other_invoice_a_payment_whose_movement_is_taken(db, tmp_path):
    """Die Zahlung der zweiten Rechnung gehört in der Datei jetzt der ersten, und die zweite hat ihre eigene bekommen. Deren Bewegung hat der Nutzer aber der
    dritten gegeben: Wer die alte Zuordnung entfernt, bekäme an der zweiten keine andere. Beide Hinweise sagen dasselbe."""
    lines = [line(1, amount=119.0, day=f'{PAID} 00:00:00', text='Eins'), line(2, amount=119.0, day='2026-02-25 00:00:00', text='Zwei')]
    bank = dict(accounts=[GIRO], lines=lines, payments=[(51, 1), (52, 2)])
    run(db, both_paid(2, None, **bank).invoice(3, '2026003', paystate=10).write(tmp_path / 'a.fdb'))
    detach(db, 'Zahlung 2')
    assert db.assign_invoice_payment(invoice_id(db, '2026003'), movements(db)[1][0]).ok
    path = both_paid(1, 2, **bank).invoice(3, '2026003', paystate=10).write(tmp_path / 'b.fdb')
    assert run(db, path)[1]['payment_warnings'] == [of_other('2026001', '2026002', 'Bitte prüfen'), misplaced('2026002', 'bitte prüfen')]


def test_no_advice_starts_a_chain_that_ends_at_a_booking_that_is_taken(db, tmp_path):
    """Jede Zahlung ist in der Quelle eine Rechnung weitergerückt. Die Buchung der letzten hält eine Rechnung, die nicht mehr in der Datei steht: Damit fände
    keine der Rechnungen ihre neue Zahlung."""
    def source(*invoices):
        file = WisoFile()
        for number in sorted({*invoices, 1, 2}):
            file.invoice(number, f'202600{number}', paystate=10)
        for number, invoice in enumerate(invoices, 1):
            file.booking(BANK, DEBTORS, 119.0, f'Zahlung {number}', group=900 + number, number=number, day=f'2026-02-2{number}', invoice=invoice)
        return file
    run(db, source(1, 2, 3).write(tmp_path / 'a.fdb'))
    assert run(db, source(4, 1, 2).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == [
        of_other('2026004', '2026001', 'Bitte prüfen'), misplaced('2026001', 'bitte prüfen'), misplaced('2026002', 'bitte prüfen')]


def test_no_advice_costs_the_other_invoice_the_rest_that_another_payment_filled(db, tmp_path):
    """Wie im nächsten Test, und eine zweite Rechnung braucht den Platz an der Bewegung: Auch ihr Hinweis rät nicht, dort zu entfernen."""
    def source(fee, second):
        return (paid_invoice(**with_line(219.0)).invoice(2, '2026002', paystate=10).invoice(3, '2026003', paystate=10)
                .booking(SUPPLIES, BANK, 19.0, 'Gebühr', group=900, day=PAID, invoice=fee, payment=51)
                .booking(BANK, DEBTORS, 119.0, 'Zahlung 2', group=900, day=PAID, invoice=second, payment=51))
    run(db, source(1, 2).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(invoice_id(db), statement(db, 19.0, '2026-04-20', 'Nachzahlung')).ok and open_amount(db, '2026001') == 0
    assert run(db, source(None, 3).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == [
        'Rechnung 2026001: Zugeordnet sind 100,00 €, nach der Datenbank müssten es 119,00 € sein – bitte prüfen.',
        of_other('2026003', '2026001, 2026002', 'Bitte prüfen')]


def test_no_advice_costs_an_invoice_the_part_that_another_payment_filled(db, tmp_path):
    """100 € kamen an, 19 € hielt eine Gebühr zurück: Solange die Quelle sie der Rechnung zuschrieb, waren 100 € zugeordnet, und die fehlenden 19 € hat der Nutzer
    von einer anderen Bewegung zugeordnet. Jetzt gehören der Rechnung die vollen 119 €: Neben den 19 € fänden sie keinen Platz mehr."""
    def source(fee):
        return paid_invoice(**with_line(100.0)).booking(SUPPLIES, BANK, 19.0, 'Gebühr', group=900, day=PAID, invoice=fee, payment=51)
    run(db, source(1).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(invoice_id(db), statement(db, 19.0, '2026-04-20', 'Nachzahlung')).ok and open_amount(db, '2026001') == 0
    assert run(db, source(None).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == [
        'Rechnung 2026001: Zugeordnet sind 100,00 €, nach der Datenbank müssten es 119,00 € sein – bitte prüfen.']


@pytest.mark.parametrize('cancelled', [False, True])
def test_a_booking_that_an_earlier_import_linked_to_two_invoices_is_named(db, tmp_path, cancelled):
    """Der Bestand einer älteren Version: dieselbe Buchung an zwei Rechnungen, eine davon kennt die Datei nicht (mehr) als bezahlt. Ist sie in der App storniert,
    käme dort nach dem Entfernen keine andere Zahlung mehr dazu."""
    path = moved_payment(1).write(tmp_path / 'a.fdb')
    run(db, path)
    db.link_invoice_to_transaction(invoice_id(db, '2026002'), entry_id(db, 'Zahlung'), 119.0)
    if cancelled:
        assert db.cancel_invoice(invoice_id(db, '2026002'), '2026-03-01').ok
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and snapshot(db) == stock
    assert payments['payment_warnings'] == [shared('2026001', '2026002', *[' – bitte prüfen'] * cancelled)]


def overbooked(number, amount, total, other=None):
    return (f'Rechnung {number}: Von der Buchung vom 20.02.2026 über {amount} € sind {total} € zugeordnet' + (f', auch der Rechnung {other}' if other else '')
            + ' – bitte prüfen.')


@pytest.mark.parametrize('changed', [False, True])
def test_the_money_of_a_detached_entry_that_the_user_gave_to_another_invoice_is_named(db, tmp_path, changed):
    """Die Zahlung hängt am Satz, die Bewegung hat der Nutzer danach einer anderen Rechnung zugeordnet. Trägt der Satz in der App einen anderen Betrag, sagt die
    Datei nicht sicher, wem das Geld gehört."""
    def source(**bank):
        return paid_invoice(**bank).invoice(2, '2026002', paystate=10)
    run(db, source().write(tmp_path / 'a.fdb'))
    entry, path = entry_id(db, 'Zahlung Re 2026001'), source(**with_line()).write(tmp_path / 'b.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    execute(db, 'UPDATE Bookings SET ParentBooking_ID = NULL, Amount = Amount - ? WHERE ID = ?', (10000 * changed, entry))
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok

    assert run(db, path)[1]['payment_warnings'] == [
        overbooked('2026002', '119,00', '238,00', '2026001') if changed else shared('2026001', '2026002', ' – bitte prüfen')]


def test_the_money_of_a_payment_assigned_at_its_claim_that_the_user_gave_to_another_invoice_is_named(db, tmp_path):
    """Eine ältere Version hat die Zahlung am ersten gleich hohen Satz ihres Vorgangs zugeordnet, an der Forderung. Die Bewegung dazu hat der Nutzer einer anderen
    Rechnung gegeben: Beide sehen bezahlt aus, gekommen ist das Geld einmal."""
    path = (WisoFile(**with_line()).invoice(1, '2026001').invoice(2, '2026002', paystate=10)
            .booking(DEBTORS, WAITING, 119.0, 'Forderung', group=900, day='2026-01-10', invoice=1)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    execute(db, 'UPDATE InvoicePayments SET BookingID = ?', (entry_id(db, 'Forderung'),))
    execute(db, "UPDATE Bookings SET ParentBooking_ID = NULL WHERE Text = 'Zahlung'")
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok
    assert run(db, path)[1]['payment_warnings'] == [shared('2026001', '2026002', ' – bitte prüfen')]


def test_the_money_of_a_payment_given_to_an_invoice_whose_own_entry_is_gone_is_named(db, tmp_path):
    """Den Satz der ersten Rechnung hat der Nutzer gelöscht, den der zweiten von seiner Bewegung gelöst und diese dann der ersten zugeordnet. Für deren Zahlung
    steht sie jetzt – das Geld der zweiten ist es trotzdem."""
    def source(**bank):
        return (WisoFile(**bank).invoice(1, '2026001').invoice(2, '2026002')
                .booking(BANK, DEBTORS, 119.0, 'Zahlung 1', group=900, day=PAID, invoice=1).booking(SUPPLIES, 1400, 5.0, 'Anderes', group=900, day=PAID)
                .booking(BANK, DEBTORS, 119.0, 'Zahlung 2', group=901, day=PAID, invoice=2, payment=51))
    run(db, source().write(tmp_path / 'a.fdb'))
    path = source(**with_line()).write(tmp_path / 'b.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    assert parent_of(db, entry_id(db, 'Zahlung 2')) == movement                 # Vorbedingung
    db.delete_transaction(entry_id(db, 'Zahlung 1'))
    detach(db, 'Zahlung 2')
    assert db.assign_invoice_payment(invoice_id(db), movement).ok
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [shared('2026002', '2026001', ' – bitte prüfen')]


def test_a_note_about_something_else_does_not_hide_the_overbooked_movement(db, tmp_path):
    """Der anderen Rechnung fehlt außerdem eine Anzahlung, deren Satz die App geändert hat: Beides steht im Ergebnis."""
    def source(**bank):
        return (paid_invoice(**bank).invoice(2, '2026002', gross=300.0, paystate=20)
                .booking(BANK, DEBTORS, 50.0, 'Anzahlung', group=901, day=PAID, invoice=2))
    run(db, source().write(tmp_path / 'a.fdb'))
    path = source(**with_line()).write(tmp_path / 'b.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    unassign(db, '2026002')
    execute(db, "UPDATE Bookings SET ParentBooking_ID = NULL, Amount = Amount - 10000 WHERE Text IN ('Zahlung Re 2026001', 'Anzahlung')")
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [
            'Rechnung 2026002: Die Zahlung über 50,00 € ist nicht zugeordnet – ihr Buchungssatz steht nicht (mehr) so in den Büchern.',
            overbooked('2026002', '119,00', '238,00', '2026001')]


def test_a_new_payment_beside_it_does_not_hide_the_overbooked_movement(db, tmp_path):
    """Die Zahlung der ersten Rechnung hängt am Satz, ihre Bewegung hat der Nutzer der zweiten gegeben – und die bekommt in der Datei eine eigene."""
    def source(second, **bank):
        return (paid_invoice(**bank).invoice(2, '2026002', gross=300.0, paystate=20)
                .booking(BANK, DEBTORS, 50.0, 'Anzahlung', group=901, day=PAID, invoice=second))
    run(db, source(None).write(tmp_path / 'a.fdb'))
    run(db, source(None, **with_line()).write(tmp_path / 'b.fdb'))
    ((movement, _day, _amount),) = movements(db)
    execute(db, "UPDATE Bookings SET ParentBooking_ID = NULL, Amount = Amount - 10000 WHERE Text = 'Zahlung Re 2026001'")
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok
    named = overbooked('2026002', '119,00', '238,00', '2026001')
    path = source(2, **with_line()).write(tmp_path / 'c.fdb')
    assert run(db, path)[1]['payment_warnings'] == [
        'Rechnung 2026002: Neu zugeordnet sind 50,00 €; daneben sind 119,00 € zugeordnet, die nicht in der Datenbank stehen – bitte prüfen, ob eine Zahlung '
        'doppelt gebucht ist.', named]
    assert run(db, path)[1]['payment_warnings'] == [named]


@pytest.mark.parametrize('in_the_books', [False, True], ids=['Satz mit altem Betrag', 'Satz geändert'])
@pytest.mark.parametrize('transfer', [False, True], ids=['Zahlung', 'ungewisse Umbuchung'])
def test_a_note_about_the_amount_does_not_hide_the_overbooked_movement(db, tmp_path, transfer, in_the_books):
    """Die Zahlung hängt am Satz, die ganze Bewegung hat der Nutzer danach einer anderen Rechnung gegeben. Ändert die Quelle den Betrag, sagt der Hinweis dazu
    nichts über die andere: Auch mit dem neuen Betrag hat die Bewegung keinen Platz für beide."""
    def source(amount, **bank):
        file = WisoFile(**bank).invoice(1, '2026001', gross=139.0, paystate=10).invoice(2, '2026002', gross=150.0, paystate=10)
        file.booking(BANK, DEBTORS, 10.0, 'Anzahlung', group=890, day='2026-01-20', invoice=1)
        return file.booking(BANK, CLEARING if transfer else DEBTORS, amount, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
    run(db, source(129.0).write(tmp_path / 'a.fdb'))
    run(db, source(129.0, **with_line(150.0)).write(tmp_path / 'b.fdb'))
    ((movement, _day, _amount),) = movements(db)
    detach(db, 'Zahlung')
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok
    if in_the_books:
        execute(db, 'UPDATE Bookings SET Amount = 1190000 WHERE ID = ?', (entry_id(db, 'Zahlung'),))
    path = source(119.0, **with_line(150.0)).write(tmp_path / 'c.fdb')
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [unclear('2026001')] * transfer + [
            differs('2026001', '129,00', '119,00'), overbooked('2026001', '150,00', '279,00', '2026002')]


def test_a_note_about_the_amount_does_not_hide_what_the_same_invoice_has_beside_it(db, tmp_path):
    """Neben der Zahlung an ihrem Satz trägt die Rechnung aus einem alten Stand die ganze Bewegung noch einmal. Der Hinweis zum Betrag spricht nur von der
    ersten Zuordnung."""
    def source(amount):
        return (WisoFile(**with_line(100.0)).invoice(1, '2026001', gross=160.0, paystate=10)
                .booking(BANK, DEBTORS, amount, 'Zahlung', group=900, day=PAID, invoice=1, payment=51))
    run(db, source(60.0).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    unassign(db, '2026001')
    entry = entry_id(db, 'Zahlung')
    detach(db, 'Zahlung')
    assert db.assign_invoice_payment(invoice_id(db), movement).ok
    db.link_invoice_to_transaction(invoice_id(db), entry, 60.0)
    execute(db, 'UPDATE Bookings SET ParentBooking_ID = ? WHERE ID = ?', (movement, entry))
    path = source(50.0).write(tmp_path / 'b.fdb')
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [differs('2026001', '60,00', '50,00'), overbooked('2026001', '100,00', '160,00')]


def test_a_note_that_explains_the_overbooked_movement_is_enough(db, tmp_path):
    """Eine ältere Version hat die Zahlung der ersten Rechnung zweimal zugeordnet, an der Bewegung und an ihrem Satz. Den Rest der Bewegung hat der Nutzer der
    zweiten gegeben: Trägt die erste, was ihr die Datei gibt, ist für beide Platz."""
    path = (WisoFile(**with_line(238.0)).invoice(1, '2026001').invoice(2, '2026002', paystate=10)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok
    db.link_invoice_to_transaction(invoice_id(db), entry_id(db, 'Zahlung'), 119.0)
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [
            'Rechnung 2026001: Die Zahlung über 119,00 € ist doppelt zugeordnet (Buchungssatz und Bankbewegung) – bitte eine der Zuordnungen entfernen.']


@pytest.mark.parametrize('assigned,with_its_own,groups', [(True, False, (900, 901)), (True, False, (NO_GROUP, NO_GROUP)), (False, False, (900, 901)),
                                                          (False, True, (900, 901))],
                         ids=['zugeordnet', 'ohne Vorgangsnummer', 'noch nicht zugeordnet', 'mit eigenem Umsatz'])
def test_a_movement_that_took_the_entry_of_another_payment_is_overbooked(db, tmp_path, assigned, with_its_own, groups):
    """Zwei gleich hohe Zahlungen am selben Tag, zur zweiten nennt die Quelle keinen Kontoumsatz oder einen eigenen. Steht in der App ihr Satz unter der Bewegung der
    ersten statt deren Satz, hängen beide Rechnungen am selben Geld – die Datei führt es so nicht."""
    tables = with_line()
    if with_its_own:
        tables['lines'].append(line(2, amount=119.0, day=f'{PAID} 00:00:00', text='Re 2026002', recipient='Beispiel GmbH'))
        tables['payments'].append((52, 2))
    path = (WisoFile(**tables).invoice(1, '2026001').invoice(2, '2026002')
            .booking(BANK, DEBTORS, 119.0, 'Zahlung 1', group=groups[0], day=PAID, invoice=1, payment=51)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung 2', group=groups[1], day=PAID, invoice=2, payment=52)).write(tmp_path / 'a.fdb')
    run(db, path)
    movement = movements(db)[0][0]
    for text, parent in (('Zahlung 1', None), ('Zahlung 2', movement)):
        execute(db, 'UPDATE Bookings SET ParentBooking_ID = ? WHERE ID = ?', (parent, entry_id(db, text)))
    if not assigned:
        execute(db, 'DELETE FROM InvoicePayments WHERE InvoiceID = ?', (invoice_id(db, '2026002'),))
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [overbooked('2026002', '119,00', '238,00', '2026001')]
    assert [open_amount(db, number) for number in ('2026001', '2026002')] == [0, 0]


def test_a_movement_that_the_user_gave_again_to_the_same_invoice_is_overbooked(db, tmp_path):
    """Zwei Raten, zur zweiten kennt der erste Import nur die Auszahlung vom Verrechnungskonto. Der Nutzer löst deren Satz von seiner Bewegung und ordnet sie der
    Rechnung noch einmal zu. Mit der neueren Datei sehen beide Raten bezahlt aus – gekommen ist an der Bewegung nur eine."""
    def source(whole, **bank):
        file = WisoFile(**bank).invoice(1, '2026001', gross=238.0)
        if whole:
            file.booking(BANK, DEBTORS, 119.0, 'Rate 1', group=900, number=1, day='2026-02-10', invoice=1)
            file.booking(CLEARING, DEBTORS, 119.0, 'Rate 2', group=901, number=2, day=PAID, invoice=1)
        return file.booking(BANK, CLEARING, 119.0, 'Auszahlung', group=902, number=3, day=PAID, invoice=1, payment=51)
    run(db, source(False).write(tmp_path / 'a.fdb'))
    run(db, source(False, **with_line()).write(tmp_path / 'b.fdb'))
    detach(db, 'Auszahlung')
    ((movement, _day, _amount),) = movements(db)
    assert db.assign_invoice_payment(invoice_id(db), movement).ok
    path = source(True, **with_line()).write(tmp_path / 'c.fdb')
    for _again in range(2):
        _result, payments = run(db, path)
        assert payments['payments_linked'] == 0 and payments['payment_warnings'] == [overbooked('2026001', '119,00', '238,00')]


def test_a_second_run_adds_nothing_after_both_entries_of_a_movement_were_removed_in_the_editor(db, tmp_path):
    """Eine Bewegung für zwei Rechnungen. Im Bank-Editor hat der Nutzer beide Zeilen entfernt – den Satz ohne Vorgangsnummer gibt es damit nicht mehr –, und in der
    Quelle gehört inzwischen alles der zweiten. Was der erste Lauf an der Bewegung zuordnet, ist die Zahlung des Satzes, den er wieder anlegt."""
    def source(first, **bank):
        return (WisoFile(**bank).invoice(1, '2026001').invoice(2, '2026002', gross=238.0)
                .booking(BANK, DEBTORS, 119.0, 'Teil 1', group=900, day=PAID, invoice=first, payment=51)
                .booking(BANK, DEBTORS, 119.0, 'Teil 2', group=NO_GROUP, day=PAID, invoice=2, payment=51))
    run(db, source(1).write(tmp_path / 'a.fdb'))
    run(db, source(1, **with_line(238.0)).write(tmp_path / 'b.fdb'))
    db.remove_split_row(entry_id(db, 'Teil 2'))
    detach(db, 'Teil 1')
    path = source(2, **with_line(238.0)).write(tmp_path / 'c.fdb')
    ((movement, _day, _amount),) = movements(db)
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [of_other('2026002', '2026001')]
        assert payments_of(db, '2026002') == [(movement, 1190000, 'bank')]
    unassign(db, '2026001')
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == []
        assert payments_of(db, '2026002') == [(movement, 1190000, 'bank'), (entry_id(db, 'Teil 1'), 1190000, 'entry')]


@pytest.mark.parametrize('groups', [(900, 901), (NO_GROUP, NO_GROUP)], ids=['zwei Vorgänge', 'ohne Vorgangsnummer'])
def test_a_movement_that_the_file_itself_gives_twice_is_not_named(db, tmp_path, groups):
    """Zwei Zahlungen über 119 € nennen in der Quelle denselben Kontoumsatz über 119 €: In der App gibt es daran nichts zu berichtigen."""
    path = (WisoFile(**with_line()).invoice(1, '2026001').invoice(2, '2026002')
            .booking(BANK, DEBTORS, 119.0, 'Zahlung 1', group=groups[0], day=PAID, invoice=1, payment=51)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung 2', group=groups[1], day=PAID, invoice=2, payment=51)).write(tmp_path / 'a.fdb')
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == []
    ((movement, _day, _amount),) = movements(db)
    assert payments_of(db, '2026001') == payments_of(db, '2026002') == [(movement, 1190000, 'bank')]


def test_an_open_movement_that_got_its_entries_in_the_app_is_not_overbooked(db, tmp_path):
    """119 € kamen auf das Verrechnungskonto, 9 € Gebühr bucht ein eigener Vorgang, 110 € gingen auf die Bank. Zu dem Kontoumsatz nennt die Quelle keinen Satz,
    erst der Abgleich der App hängt den Vorgang darunter: Einer anderen Zahlung gehört er nicht, und die 9 € führt die Datei so."""
    path = (WisoFile(**dict(with_line(110.0), payments=[])).invoice(1, '2026001')
            .booking(CLEARING, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1)
            .booking(SUPPLIES, CLEARING, 9.0, 'Gebühr', group=901, day=PAID)
            .booking(BANK, CLEARING, 110.0, 'Auszahlung', group=900, day=PAID, invoice=1)).write(tmp_path / 'a.fdb')
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == []
        ((movement, _day, _amount),) = movements(db)
        assert parent_of(db, entry_id(db, 'Zahlung')) == movement                   # Vorbedingung: Der Satz steht unter der Bewegung


@pytest.mark.parametrize('before,now,fee', [(60.0, 50.0, 0.0), (60.0, 50.0, 9.0), (50.0, 60.0, 9.0)], ids=['ohne Gebühr', 'mit Gebühr', 'noch nicht überbucht'])
def test_with_the_amount_of_the_file_there_is_room_for_the_rest(db, tmp_path, before, now, fee):
    """Zwei Zahlungen der ersten Rechnung hängen an ihren Sätzen, eine mit einem alten Betrag, und 10 € hat der Nutzer der zweiten gegeben. Mit dem neuen Betrag
    passt alles auf die Bewegung und auf das, was eine Gebühr von ihr zurückhielt – oder es passt schon mit dem alten."""
    def source(amount, **bank):
        file = WisoFile(**bank).invoice(1, '2026001', gross=179.0, paystate=20).invoice(2, '2026002', paystate=10)
        file.booking(BANK, DEBTORS, 119.0, 'Teil 1', group=900, day=PAID, invoice=1, payment=51)
        if fee:
            file.booking(SUPPLIES, BANK, fee, 'Gebühr', group=900, day=PAID, payment=51)
        return file.booking(BANK, DEBTORS, amount, 'Teil 2', group=901, day=PAID, invoice=1, payment=51)
    run(db, source(before).write(tmp_path / 'a.fdb'))
    run(db, source(before, **with_line(179.0 - fee)).write(tmp_path / 'b.fdb'))
    ((movement, _day, _amount),) = movements(db)
    detach(db, 'Teil 2')
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement, amount=10.0).ok
    path = source(now, **with_line(179.0 - fee)).write(tmp_path / 'c.fdb')
    there, wanted = (f'{amount:.2f}'.replace('.', ',') for amount in (before, now))
    lost = [f'Rechnung 2026001: Die Zahlung über {wanted} € ist nicht zugeordnet – ihr Buchungssatz steht nicht (mehr) so in den Büchern.'] * (now > before)
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [differs('2026001', there, wanted), *lost]


def test_a_payment_assigned_elsewhere_does_not_hide_that_the_booking_there_is_overbooked(db, tmp_path):
    """Die Rechnung hängt an einer Bewegung aus einem Kontoauszug, die Datei führt ihre Zahlung an einem eigenen Satz – und an derselben Bewegung hängt aus einer
    älteren Version noch eine andere Rechnung."""
    def source(paid):
        file = WisoFile().invoice(1, '2026001', paystate=10).invoice(2, '2026002', paystate=10)
        return file.booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day='2026-02-25', invoice=1) if paid else file
    run(db, source(False).write(tmp_path / 'a.fdb'))
    movement = statement(db)
    assert db.assign_invoice_payment(invoice_id(db, '2026001'), movement).ok
    db.link_invoice_to_transaction(invoice_id(db, '2026002'), movement, 119.0)
    path = source(True).write(tmp_path / 'b.fdb')
    for _again in range(2):
        assert run(db, path)[1]['payment_warnings'] == [
            'Rechnung 2026001: Die Zahlung über 119,00 € ist schon einer anderen Buchung zugeordnet – nicht noch einmal zugeordnet, bitte prüfen, ob sie doppelt '
            'gebucht ist.', overbooked('2026002', '119,00', '238,00', '2026001')]


def test_what_hangs_on_the_entries_below_a_movement_fills_it_too(db, tmp_path):
    """100 € kamen an: 119 € der ersten Rechnung, davon 19 € der zweiten zurückgezahlt. Daneben hat der Nutzer 10 € gebucht, und der Bestand einer älteren Version
    führt sie als Zahlung der dritten. Die Erstattung macht nicht noch einmal Platz: Sie ist selbst zugeordnet."""
    def source(**bank):
        return (paid_invoice(**bank).invoice(2, '2026002', gross=-19.0).invoice(3, '2026003', paystate=10)
                .booking(DEBTORS, BANK, 19.0, 'Rückzahlung', group=901, day=PAID, invoice=2, payment=51))
    run(db, source().write(tmp_path / 'a.fdb'))
    path = source(**with_line(100.0)).write(tmp_path / 'b.fdb')
    assert run(db, path)[1]['payment_warnings'] == []
    ((movement, _day, _amount),) = movements(db)
    by_hand = db.insert_booking(PAID, 10.0, text='Von Hand', booking_type='entry')
    execute(db, 'UPDATE Bookings SET ParentBooking_ID = ? WHERE ID = ?', (movement, by_hand))
    db.link_invoice_to_transaction(invoice_id(db, '2026003'), by_hand, 10.0)
    assert run(db, path)[1]['payment_warnings'] == [
        overbooked('2026003', '100,00', '110,00', '2026001, 2026002')]


def test_an_overbooked_movement_without_an_invoice_paid_in_the_file_is_no_matter_of_the_import(db, tmp_path):
    path = WisoFile().invoice(1, '2026001', paystate=10).invoice(2, '2026002', paystate=10).write(tmp_path / 'a.fdb')
    run(db, path)
    movement = statement(db)
    for number in ('2026001', '2026002'):
        db.link_invoice_to_transaction(invoice_id(db, number), movement, 119.0)
    assert run(db, path)[1]['payment_warnings'] == []


def test_no_advice_to_import_again_while_the_user_gave_a_part_of_the_movement_to_another_invoice(db, tmp_path):
    """Neben dieser Zuordnung fände die Zahlung keinen Platz mehr: Wer beide Zuordnungen der ersten Rechnung entfernte, bekäme keine zurück. Auch mit ihrem
    richtigen Betrag passen die beiden Rechnungen nicht auf die Bewegung, darum steht das dabei."""
    path = (WisoFile(**with_line(149.0)).invoice(1, '2026001', gross=300.0, paystate=20).invoice(2, '2026002', gross=50.0, paystate=10)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    unassign(db, '2026001')
    execute(db, "UPDATE Bookings SET ParentBooking_ID = NULL WHERE Text = 'Zahlung'")
    assert run(db, path)[1]['payments_linked'] == 1                             # an ihrem Satz
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok and db.assign_invoice_payment(invoice_id(db), movement).ok
    assert run(db, path)[1]['payment_warnings'] == [
        'Rechnung 2026001: Zugeordnet sind 218,00 €, nach der Datenbank müssten es 119,00 € sein – bitte prüfen.',
        overbooked('2026001', '149,00', '268,00', '2026002')]


def test_the_part_that_the_invoice_has_already_leaves_less_room(db, tmp_path):
    """Eine Bewegung für zwei Rechnungen, in der Quelle gehört dann alles der zweiten: Neben ihrem Teil und der alten Zuordnung der ersten ist kein Platz."""
    def source(first):
        return (WisoFile(**with_line(178.5)).invoice(1, '2026001', gross=59.5, paystate=10).invoice(2, '2026002', gross=178.5, paystate=20)
                .booking(BANK, DEBTORS, 59.5, 'Teil 1', group=900, day=PAID, invoice=first, payment=51)
                .booking(BANK, DEBTORS, 119.0, 'Teil 2', group=900, day=PAID, invoice=2, payment=51))
    run(db, source(1).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    path = source(2).write(tmp_path / 'b.fdb')
    for _again in range(2):
        _result, payments = run(db, path)
        assert payments['payments_linked'] == 0 and payments['payment_warnings'] == [of_other('2026002', '2026001', amount='59,50')]
    unassign(db, '2026001')
    assert run(db, path)[1]['payment_warnings'] == [] and open_amount(db, '2026002') == 0
    assert payments_of(db, '2026002') == [(movement, 1190000, 'bank'), (entry_id(db, 'Teil 1'), 595000, 'entry')]


def test_what_is_assigned_at_the_entries_of_a_movement_leaves_less_room(db, tmp_path):
    """238 € auf der Bewegung: Die zweite Rechnung hat einen Teil an ihr und einen am Satz darunter. Für den ersten, den die Quelle von der ersten zur dritten
    umgehängt hat, ist neben der alten Zuordnung kein Platz."""
    def source(first, late):
        file = WisoFile(**with_line(238.0))
        for number, gross in ((1, 59.5), (2, 178.5), (3, 59.5)):
            file.invoice(number, f'202600{number}', gross=gross, paystate=10)
        file.booking(BANK, DEBTORS, 59.5, 'Teil 1', group=900, day=PAID, invoice=first, payment=51)
        file.booking(BANK, DEBTORS, 59.5, 'Teil 2', group=900, day=PAID, invoice=2, payment=51)
        return file.booking(BANK, DEBTORS, 119.0, 'Teil 3', group=901, day=PAID, invoice=2, payment=51) if late else file
    run(db, source(1, False).write(tmp_path / 'a.fdb'))
    assert run(db, source(1, True).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == []
    assert payments_of(db, '2026002') == [(movements(db)[0][0], 595000, 'bank'), (entry_id(db, 'Teil 3'), 1190000, 'entry')]                # Vorbedingung
    _result, payments = run(db, source(3, True).write(tmp_path / 'c.fdb'))
    assert payments['payments_linked'] == 0 and payments['payment_warnings'] == [of_other('2026003', '2026001', amount='59,50')]


def test_the_rest_of_a_movement_makes_no_room_at_an_entry_that_is_assigned(db, tmp_path):
    """Die Zahlung hängt an ihrem Satz, der erst später unter eine Sammelzahlung kam. Gibt die Quelle sie einer anderen Rechnung, zählt der Platz am Satz."""
    def source(first, **bank):
        return (WisoFile(**bank).invoice(1, '2026001').invoice(2, '2026002')
                .booking(BANK, DEBTORS, 119.0, 'Teil 1', group=900, day=PAID, invoice=first, payment=51)
                .booking(BANK, DEBTORS, 381.0, 'Teil 2', group=900, day=PAID, payment=51))
    run(db, source(1).write(tmp_path / 'a.fdb'))
    path = source(2, **with_line(500.0)).write(tmp_path / 'b.fdb')
    for _again in range(2):
        _result, payments = run(db, path)
        assert payments['payments_linked'] == 0 and payments['payment_warnings'] == [of_other('2026002', '2026001')]
    assert payments_of(db, '2026001') == [(entry_id(db, 'Teil 1'), 1190000, 'entry')] and parent_of(db, entry_id(db, 'Teil 1')) == movements(db)[0][0]


def test_two_payments_of_one_movement_do_not_pass_the_part_that_the_user_gave_to_another_invoice(db, tmp_path):
    """Jede für sich fände neben der Zuordnung des Nutzers Platz, beide zusammen nicht."""
    def source(second):
        return (WisoFile(**with_line(182.0)).invoice(1, '2026001', gross=162.0).invoice(2, '2026002', gross=300.0, paystate=10)
                .booking(BANK, DEBTORS, 81.0, 'Teil 1', group=900, day=PAID, invoice=1, payment=51)
                .booking(BANK, DEBTORS, 81.0, 'Teil 2', group=901, day=PAID, invoice=second, payment=51))
    run(db, source(None).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    unassign(db, '2026001')
    execute(db, "UPDATE Bookings SET ParentBooking_ID = NULL WHERE Text = 'Teil 1'")
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok
    assert [row[1] for row in payments_of(db, '2026002')] == [1010000]          # was der Satz darunter frei lässt

    path = source(1).write(tmp_path / 'b.fdb')
    for linked in (1, 0):
        _result, payments = run(db, path)
        assert payments['payments_linked'] == linked and payments['payment_warnings'] == [of_other('2026001', '2026002', 'Bitte prüfen', '81,00')]


def test_a_payment_without_room_beside_another_of_its_invoice_is_named_once(db, tmp_path):
    """Den einen Satz hat der Nutzer von der Bewegung gelöst und ihren Rest einer anderen Rechnung zugeordnet: Zugeordnet wird nur der, der noch darunter steht."""
    path = (WisoFile(**with_line(171.0)).invoice(1, '2026001', gross=90.0).invoice(2, '2026002', paystate=10)
            .booking(BANK, DEBTORS, 30.0, 'Teil 1', group=900, day=PAID, invoice=1, payment=51)
            .booking(BANK, DEBTORS, 60.0, 'Teil 2', group=901, day=PAID, invoice=1, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    unassign(db, '2026001')
    execute(db, "UPDATE Bookings SET ParentBooking_ID = NULL WHERE Text = 'Teil 2'")
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok
    for linked in (1, 0):
        _result, payments = run(db, path)
        assert payments['payments_linked'] == linked and payments['payment_warnings'] == [
            'Rechnung 2026001: Die Zahlung über 60,00 € ist nicht zugeordnet – ihre Buchung ist noch der Rechnung 2026002 zugeordnet. Bitte prüfen.']


def test_one_invoice_does_not_get_the_money_of_a_movement_twice_unnamed(db, tmp_path):
    """Die Zahlung hängt an ihrem Satz, den der Nutzer geändert und gelöst hat; dann ordnet er derselben Rechnung die Bewegung zu."""
    def source(**bank):
        return (WisoFile(**bank).invoice(1, '2026001', gross=300.0, paystate=20)
                .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51))
    run(db, source().write(tmp_path / 'a.fdb'))
    path = source(**with_line(149.0)).write(tmp_path / 'b.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    execute(db, 'UPDATE Bookings SET ParentBooking_ID = NULL, Amount = 1180000 WHERE ID = ?', (entry_id(db, 'Zahlung'),))
    assert db.assign_invoice_payment(invoice_id(db), movement).ok
    assert run(db, path)[1]['payment_warnings'] == [overbooked('2026001', '149,00', '268,00')]


def test_a_fee_kept_back_makes_room_for_the_whole_payments(db, tmp_path):
    """Angekommen sind 300 €: 119 € und 190 €, davon 9 € Gebühr."""
    def source(**bank):
        return (paid_invoice(**bank).invoice(2, '2026002', gross=300.0, paystate=10)
                .booking(SUPPLIES, BANK, 9.0, 'Gebühr', group=900, day=PAID, payment=51))
    run(db, source().write(tmp_path / 'a.fdb'))
    path = source(**with_line(300.0)).write(tmp_path / 'b.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok
    assert [row[1] for row in payments_of(db, '2026002')] == [1900000]
    assert run(db, path)[1]['payment_warnings'] == []
    execute(db, 'UPDATE InvoicePayments SET Amount = 1910000 WHERE BookingID = ?', (movement,))
    assert run(db, path)[1]['payment_warnings'] == [shared('2026001', '2026002', ' – bitte prüfen')]


@pytest.mark.parametrize('first,second', [((DEBTORS, BANK), (REVENUE, WAITING)), ((DEBTORS, CLEARING), (CLEARING, BANK))],
                         ids=['Erlös zurückgebucht', 'über das Verrechnungskonto'])
@pytest.mark.parametrize('whole', [True, False])
def test_a_refund_moved_to_another_credit_note_is_not_counted_twice(db, tmp_path, first, second, whole):
    """Unter der Erstattung steht noch ein Satz mit dem umgekehrten Vorzeichen, der die Gutschrift nennt oder nicht (``whole``). Eine Gebühr ist er nicht: Platz
    für zwei macht er nicht."""
    def source(invoice):
        return (WisoFile(**with_line(-119.0)).invoice(1, '2026001', gross=-119.0).invoice(2, '2026002', gross=-119.0, paystate=10)
                .booking(*first, 119.0, 'Satz 1', group=900, day=PAID, invoice=invoice, payment=51)
                .booking(*second, 119.0, 'Satz 2', group=900, day=PAID, invoice=invoice if whole else None, payment=51))
    run(db, source(1).write(tmp_path / 'a.fdb'))
    assert len(children(db, movements(db)[0][0])) == 2 and len(payments_of(db, '2026001')) == 1             # Vorbedingung
    _result, payments = run(db, source(2).write(tmp_path / 'b.fdb'))
    assert payments['payments_linked'] == 0 and payments_of(db, '2026002') == []
    assert payments['payment_warnings'] == [
        'Rechnung 2026002: Die Zahlung über -119,00 € ist nicht zugeordnet – ihre Buchung ist noch der Rechnung 2026001 zugeordnet. Dort entfernen und den '
        'Import wiederholen.']


def test_a_refund_on_the_movement_makes_no_room_for_a_payment(db, tmp_path):
    """100 € kamen an: 100 € und 19 €, davon 19 € der zweiten Rechnung zurückgezahlt und an der Bewegung zugeordnet. Die anderen 19 € hat der Nutzer gelöst und der
    vierten gegeben; dann nennt die Quelle für sie die dritte."""
    def source(invoice):
        return (WisoFile(**with_line(100.0)).invoice(1, '2026001', gross=100.0).invoice(2, '2026002', gross=50.0, paystate=20)
                .invoice(3, '2026003', gross=19.0).invoice(4, '2026004', gross=19.0, paystate=10)
                .booking(BANK, DEBTORS, 100.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
                .booking(BANK, DEBTORS, 19.0, 'Kleine Zahlung', group=900, day=PAID, invoice=invoice, payment=51)
                .booking(DEBTORS, BANK, 19.0, 'Rückzahlung', group=900, day=PAID, invoice=2, payment=51))
    run(db, source(None).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    assert payments_of(db, '2026002') == [(movement, -190000, 'bank')]          # Vorbedingung
    detach(db, 'Kleine Zahlung')
    assert db.assign_invoice_payment(invoice_id(db, '2026004'), movement).ok
    _result, payments = run(db, source(3).write(tmp_path / 'b.fdb'))
    assert payments['payments_linked'] == 0 and payments_of(db, '2026003') == []
    assert payments['payment_warnings'] == [
        'Rechnung 2026003: Die Zahlung über 19,00 € ist nicht zugeordnet – ihre Buchung ist noch der Rechnung 2026004 zugeordnet. Bitte prüfen.']


def test_a_refund_assigned_at_its_entry_makes_no_room_for_a_payment(db, tmp_path):
    """100 € kamen an: 219 € und eine Rückzahlung von 119 €, die der Nutzer an ihrem Satz zugeordnet hat. Jetzt gehören die 219 € der dritten Rechnung, an der
    Bewegung hängen aber noch 50 € der ersten; die Rückzahlung nennt keine Rechnung mehr."""
    def source(first, second, refund):
        file = WisoFile(**with_line(100.0)).invoice(1, '2026001', gross=50.0, paystate=10).invoice(2, '2026002', gross=-119.0, paystate=10)
        return (file.invoice(3, '2026003', gross=219.0, paystate=10).booking(BANK, DEBTORS, 50.0, 'Teil 1', group=900, day=PAID, invoice=first, payment=51)
                .booking(BANK, DEBTORS, 169.0, 'Teil 2', group=900, day=PAID, invoice=second, payment=51)
                .booking(DEBTORS, BANK, 119.0, 'Rückzahlung', group=900, day=PAID, invoice=refund, payment=51))
    run(db, source(1, None, None).write(tmp_path / 'a.fdb'))
    db.link_invoice_to_transaction(invoice_id(db, '2026002'), entry_id(db, 'Rückzahlung'), -119.0)
    _result, payments = run(db, source(3, 3, None).write(tmp_path / 'b.fdb'))
    assert payments['payments_linked'] == 0
    assert payments['payment_warnings'] == [of_other('2026003', '2026001', amount='219,00'), stray('2026002', '-119,00')]


def test_an_overbooked_movement_is_named_with_the_amount_of_the_books(db, tmp_path):
    """100 € kamen an, 19 € hielt eine Gebühr zurück. Zu viel ist erst, was über 119 € zugeordnet ist; in den Büchern steht die Buchung aber mit 100 €."""
    path = (WisoFile(**with_line(100.0)).invoice(1, '2026001', gross=300.0, paystate=20)
            .booking(SUPPLIES, BANK, 19.0, 'Gebühr', group=900, day=PAID, payment=51)
            .booking(BANK, DEBTORS, 50.0, 'Anzahlung', group=901, day=PAID, invoice=1)).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    assert db.assign_invoice_payment(invoice_id(db), movement).ok
    for amount, named in ((1190000, []), (1300000, [overbooked('2026001', '100,00', '130,00')])):
        execute(db, 'UPDATE InvoicePayments SET Amount = ? WHERE BookingID = ?', (amount, movement))
        assert run(db, path)[1]['payment_warnings'] == named


def test_the_discount_that_the_app_booked_makes_no_room(db, tmp_path):
    """Skonto hat niemand einbehalten: 116,62 € kamen an, und mehr hat die Bewegung nicht zu verteilen."""
    path = (WisoFile(**with_line(116.62)).invoice(1, '2026001', day='2026-02-15', paystate=10).invoice(2, '2026002', gross=300.0, paystate=20)
            .booking(BANK, DEBTORS, 50.0, 'Anzahlung', group=901, day=PAID, invoice=2)).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    execute(db, 'UPDATE Invoices SET SkontoDays = 14, SkontoPercent = 2')
    assert db.assign_invoice_payment(invoice_id(db), movement, skonto=True).ok and open_amount(db, '2026001') == 0
    assert run(db, path)[1]['payment_warnings'] == []
    db.link_invoice_to_transaction(invoice_id(db, '2026002'), movement, 2.38)
    assert run(db, path)[1]['payment_warnings'] == [overbooked('2026001', '116,62', '119,00', '2026002')]


def test_a_transfer_that_counts_as_a_payment_is_named_at_two_invoices_too(db, tmp_path):
    path = (WisoFile().invoice(1, '2026001', gross=238.0).invoice(2, '2026002', paystate=10)
            .booking(BANK, DEBTORS, 119.0, 'Hälfte 1', group=900, day=PAID, invoice=1)
            .booking(BANK, CLEARING, 119.0, 'Hälfte 2', group=901, day='2026-03-25', invoice=1)).write(tmp_path / 'a.fdb')
    run(db, path)
    db.link_invoice_to_transaction(invoice_id(db, '2026002'), entry_id(db, 'Hälfte 2'), 119.0)
    assert run(db, path)[1]['payment_warnings'] == [unclear('2026001'), shared('2026001', '2026002')]


def test_the_payment_of_an_invoice_that_left_the_source_gets_no_advice(db, tmp_path):
    """Über eine Rechnung, die sie nicht führt, sagt die Datei nichts: Was der Nutzer dort entfernt, ordnete kein Import wieder zu."""
    run(db, moved_payment(2).write(tmp_path / 'a.fdb'))
    path = (WisoFile().invoice(1, '2026001').booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, number=1, day=PAID, invoice=1, payment=51)
            .write(tmp_path / 'b.fdb'))
    assert run(db, path)[1]['payment_warnings'] == [of_other('2026001', '2026002', 'Bitte prüfen')]
    db.link_invoice_to_transaction(invoice_id(db), entry_id(db, 'Zahlung'), 119.0)
    assert run(db, path)[1]['payment_warnings'] == [shared('2026001', '2026002', ' – bitte prüfen')]


def test_a_movement_of_two_invoices_does_not_belong_to_one_of_them_alone(db, tmp_path):
    """Der Umsatz gehört nach der Datei beiden Rechnungen; an der zweiten hängt zu viel davon."""
    path = collective(**with_line(238.0)).write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, 'UPDATE InvoicePayments SET Amount = 2380000 WHERE InvoiceID = ?', (invoice_id(db, '2026002'),))
    assert run(db, path)[1]['payment_warnings'] == [
        shared('2026001', '2026002', ' – bitte prüfen'),
        'Rechnung 2026002: Zugeordnet sind 238,00 €, nach der Datenbank müssten es 119,00 € sein – die Zuordnung entfernen und den Import wiederholen.']


def test_the_payment_of_a_cancelled_invoice_stays_where_the_user_has_put_it(db, tmp_path):
    """In der App storniert, die Zahlung einer anderen Rechnung zugeordnet: Dass die Datei sie noch an der stornierten führt, ist kein Grund, sie dort zu
    entfernen."""
    path = (WisoFile(**with_line()).invoice(1, '2026001').invoice(2, '2026002', paystate=10)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    first, second = (row[0] for row in query(db, 'SELECT ID FROM Invoices ORDER BY ID'))
    ((movement, _day, _amount),) = movements(db)
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments')[0][0])
    assert db.cancel_invoice(first, '2026-03-01').ok and db.assign_invoice_payment(second, movement).message == NOTHING_TO_ASSIGN_MESSAGE
    db.delete_transaction(entry_id(db, 'Zahlung'))                              # erst ohne den Satz der Datei ist die Bewegung frei
    assert db.assign_invoice_payment(second, movement).ok
    stock = snapshot(db)

    result, payments = run(db, path)

    assert result['bank_booked_in_app'] == 1 and (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


def test_a_movement_with_room_for_both_invoices_takes_both(db, tmp_path):
    """Ein Umsatz über 238 €: Die Quelle hat die eine Hälfte gebucht, die andere hat der Nutzer in der App zugeordnet."""
    path = (WisoFile(**with_line(238.0)).invoice(1, '2026001').invoice(2, '2026002', paystate=10)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    unassign(db, '2026001')
    assert db.assign_invoice_payment(invoice_id(db, '2026002'), movement).ok

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 1 and payments['payment_warnings'] == []
    assert payments_of(db, '2026001') == payments_of(db, '2026002') == [(movement, 1190000, 'bank')]


def rest_beside_a_fee():
    """Zahlung und Gebühr der ersten Rechnung ergeben 115,50 €, der Umsatz lautet über 234,50 €."""
    return [(WisoFile(**with_line(234.5)).invoice(1, '2026001').invoice(2, '2026002', paystate=10)
             .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
             .booking(SUPPLIES, BANK, 3.5, 'Gebühr', group=900, day=PAID, invoice=1, payment=51))]


def rest_beside_a_transfer():
    """Die Auszahlung vom Verrechnungskonto ist nur die Hälfte des Umsatzes."""
    return [(WisoFile(**with_line(238.0)).invoice(1, '2026001', gross=238.0, paystate=20)
             .booking(CLEARING, DEBTORS, 119.0, 'Zahlung', group=900, day='2026-02-18', invoice=1)
             .booking(BANK, CLEARING, 119.0, 'Auszahlung', group=901, day=PAID, invoice=1, payment=51))]


def rest_beside_an_equal_entry():
    """Zwei gleich hohe Sätze eines Vorgangs, jeder auf seinem Umsatz; der zweite nennt keine Rechnung und bucht seinen Umsatz nur halb."""
    lines = [line(1, amount=119.0, day=f'{PAID} 00:00:00', text='Eins'), line(2, amount=238.0, day=f'{PAID} 00:00:00', text='Zwei')]
    return [(WisoFile(accounts=[GIRO], lines=lines, payments=[(51, 1), (52, 2)]).invoice(1, '2026001', gross=238.0, paystate=20)
             .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
             .booking(BANK, DEBTORS, 119.0, 'Andere', group=900, day=PAID, payment=52))]


def rest_beside_an_entry_with_the_payment():
    """Zugeordnet ist die Zahlung an ihrem Satz: Der erste Import kannte die Kontoumsätze noch nicht."""
    return [WisoFile(**bank).invoice(1, '2026001', gross=238.0, paystate=20).booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
            for bank in ({}, with_line(238.0))]


@pytest.mark.parametrize('files,number', [(rest_beside_a_fee, '2026002'), (rest_beside_a_transfer, '2026001'), (rest_beside_an_equal_entry, '2026001'),
                                          (rest_beside_an_entry_with_the_payment, '2026001')], ids=['Gebühr', 'Umbuchung', 'gleicher Satz', 'am Satz'])
def test_the_free_rest_that_the_user_has_assigned_is_no_finding(db, tmp_path, files, number):
    """Den freien Rest des Umsatzes hat der Nutzer in der App zugeordnet. Es ist anderes Geld als das der Datei: Dieselbe Datei meldet und ändert nichts."""
    for place, source in enumerate(files()):
        path = source.write(tmp_path / f'{place}.fdb')
        run(db, path)
    assert db.assign_invoice_payment(invoice_id(db, number), movements(db)[-1][0]).ok
    db.link_bank_to_entries()
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


@pytest.mark.parametrize('removed', ['bank', 'entry'])
def test_a_movement_that_the_app_has_booked_alone_is_no_rest(db, tmp_path, removed):
    """Die Zahlung ist an ihrem Satz zugeordnet, und der Nutzer hat ihre Bewegung noch einmal zugeordnet. Dass beide eins sind, sagt erst die nächste Datei: Unter der
    Bewegung steht kein Satz der Datei, neben dem etwas frei wäre."""
    def source(payment):
        return (WisoFile(**with_line()).invoice(1, '2026001', gross=238.0, paystate=20)
                .booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day='2026-02-02', invoice=1, payment=payment))
    run(db, source(None).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(invoice_id(db), movements(db)[0][0]).ok and open_amount(db, '2026001') == 0
    path = source(51).write(tmp_path / 'b.fdb')
    assert run(db, path)[1]['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist doppelt zugeordnet (Buchungssatz und Bankbewegung) – bitte eine der Zuordnungen entfernen.']

    ((link,),) = query(db, 'SELECT p.ID FROM InvoicePayments p JOIN Bookings b ON b.ID = p.BookingID WHERE b.BookingType = ?', (removed,))
    db.unassign_invoice_payment(link)

    assert run(db, path)[1]['payment_warnings'] == [] and len(payments_of(db, '2026001')) == 1 and open_amount(db, '2026001') == minor('119.00')


def test_a_payment_detached_from_its_movement_and_assigned_there_again_is_named(db, tmp_path):
    """Unter der Bewegung steht noch ein anderer Satz; den der Zahlung hat der Nutzer von ihr gelöst und dann den Rest der Rechnung zugeordnet – dasselbe Geld."""
    def source(**bank):
        payment = 51 if bank else None
        return (WisoFile(**bank).invoice(1, '2026001', gross=238.0, paystate=20).booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=payment)
                .booking(BANK, 8400, 81.0, 'Anderes', group=901, day=PAID, payment=payment))
    run(db, source().write(tmp_path / 'a.fdb'))
    path = source(**with_line(200.0)).write(tmp_path / 'b.fdb')
    assert run(db, path)[1]['payment_warnings'] == []
    ((movement, _day, _amount),) = movements(db)
    assert parent_of(db, entry_id(db, 'Zahlung')) == parent_of(db, entry_id(db, 'Anderes')) == movement
    execute(db, 'UPDATE Bookings SET ParentBooking_ID = NULL WHERE Text = ?', ('Zahlung',))
    assert db.assign_invoice_payment(invoice_id(db), movement).ok and open_amount(db, '2026001') == 0
    assert run(db, path)[1]['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist doppelt zugeordnet (Buchungssatz und Bankbewegung) – bitte eine der Zuordnungen entfernen.']


def test_a_payment_of_the_app_that_the_source_books_in_the_same_words_stays_single(db, tmp_path):
    """Der Nutzer hat der Rechnung einen Teil der Bewegung zugeordnet, und die Quelle bucht später dieselbe Zahlung mit genau dem Text der App: Der Import
    übernimmt deren Satz. Die Zuordnung gehört zu ihm, nicht zu einem Rest neben ihm."""
    def source(paid):
        file = (WisoFile(**with_line(300.0)).invoice(1, '2026001', gross=238.0, paystate=10)
                .booking(DEBTORS, WAITING, 238.0, 'Forderung', group=700, day='2026-01-10', invoice=1, ref='2026001'))
        return file.booking(BANK, DEBTORS, 119.0, 'Zahlung zu Re. 2026001', group=900, day=PAID, invoice=1, payment=51, ref='2026001') if paid else file
    run(db, source(False).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(invoice_id(db), movements(db)[0][0], amount=119.0).ok
    there, path = payments_of(db, '2026001'), source(True).write(tmp_path / 'b.fdb')
    for adopted in (1, 0):
        result, payments = run(db, path)
        assert (result['adopted'], payments['payments_linked'], payments['payment_warnings']) == (adopted, 0, [])
        assert payments_of(db, '2026001') == there and open_amount(db, '2026001') == minor('119.00')


def test_the_entries_of_the_app_that_the_import_took_over_belong_to_the_source(db, tmp_path):
    """Der Import hat alle Sätze übernommen, die die App für eine Zuordnung geschrieben hat. Nimmt die Quelle die Zahlung der Rechnung wieder weg, steht das im
    Ergebnis wie bei jeder anderen."""
    def source(booked, invoice=1):
        file = (WisoFile(**with_line()).invoice(1, '2026001', paystate=10)
                .booking(DEBTORS, WAITING, 119.0, 'Forderung', group=700, day='2026-01-10', invoice=1, ref='2026001'))
        for sides, words in (((BANK, DEBTORS), 'Zahlung'), ((WAITING, REVENUE), 'Umb.')) if booked else ():
            file.booking(*sides, 119.0, f'{words} zu Re. 2026001', group=900, day=PAID, invoice=invoice, payment=51, ref='2026001')
        return file
    run(db, source(False).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(invoice_id(db), movements(db)[0][0]).ok
    result, payments = run(db, source(True).write(tmp_path / 'b.fdb'))
    assert (result['adopted'], payments['payments_linked'], payments['payment_warnings']) == (2, 0, [])
    assert run(db, source(True, None).write(tmp_path / 'c.fdb'))[1]['payment_warnings'] == [stray('2026001')]


def test_what_the_user_assigned_of_the_payment_itself_makes_way_for_it(db, tmp_path):
    """Den Satz hat der Nutzer von der Bewegung gelöst und ihr Geld selbst zugeordnet, aber nur, was der Rechnung fehlte: Dem Rat zu folgen, kostet nichts."""
    path = (WisoFile(**with_line()).invoice(1, '2026001', gross=100.0).booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
            .write(tmp_path / 'a.fdb'))
    run(db, path)
    unassign(db, '2026001')
    execute(db, "UPDATE Bookings SET ParentBooking_ID = NULL WHERE Text = 'Zahlung'")
    ((movement, _day, _amount),) = movements(db)
    assert db.assign_invoice_payment(invoice_id(db), movement).ok
    assert run(db, path)[1]['payment_warnings'] == [
        'Rechnung 2026001: Zugeordnet sind 100,00 €, nach der Datenbank müssten es 119,00 € sein – die Zuordnung entfernen und den Import wiederholen.']
    unassign(db, '2026001')
    assert run(db, path)[1]['payment_warnings'] == [] and payments_of(db, '2026001') == [(movement, 1190000, 'bank')]


def test_the_rest_beside_an_entry_changed_in_the_app_is_other_money(db, tmp_path):
    """181 € auf dem Konto, davon bucht die Datei 81 €. Der Nutzer hat den Satz auf 100 € geändert und die übrigen 81 € zugeordnet: Gleich hoch, aber daneben."""
    path = (WisoFile(**with_line(181.0)).invoice(1, '2026001', gross=300.0, paystate=20)
            .booking(BANK, DEBTORS, 81.0, 'Teil', group=900, day=PAID, invoice=1, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    unassign(db, '2026001')
    execute(db, "UPDATE Bookings SET Amount = 1000000 WHERE Text = 'Teil'")
    assert db.assign_invoice_payment(invoice_id(db), movement).ok and payments_of(db, '2026001') == [(movement, 810000, 'bank')]
    assert run(db, path)[1]['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 81,00 € ist nicht zugeordnet – ihr Buchungssatz steht nicht (mehr) so in den Büchern.']


def test_a_payout_that_the_app_has_booked_alone_is_no_rest(db, tmp_path):
    """Der Nutzer hat die Auszahlung zugeordnet, 115,50 € nach Abzug der Gebühr. Die neuere Datei führt die Zahlung auf dem zweiten Konto und die Auszahlung."""
    bank_account(db, 'Zweitkonto', 1810)
    run(db, WisoFile(**with_line(115.5)).invoice(1, '2026001', gross=238.0, paystate=10).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(invoice_id(db), movements(db)[0][0]).ok
    path = (WisoFile(**with_line(115.5)).invoice(1, '2026001', gross=238.0, paystate=20)
            .booking(1210, DEBTORS, 119.0, 'Zahlung', group=900, day='2026-02-18', invoice=1)
            .booking(BANK, 1210, 115.5, 'Auszahlung', group=901, day=PAID, invoice=1, payment=51)).write(tmp_path / 'b.fdb')
    twice = ('Rechnung 2026001: Zugeordnet ist auch die Umbuchung über 115,50 € zwischen zwei Zahlungskonten – das ist dieselbe Zahlung noch einmal, bitte diese '
             'Zuordnung entfernen.')

    result, payments = run(db, path)

    assert result['bank_booked_in_app'] == 1 and payments['payments_linked'] == 1 and payments['payment_warnings'][0] == twice
    assert run(db, path)[1]['payment_warnings'] == [twice]
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments ORDER BY ID')[0][0])
    assert run(db, path)[1]['payment_warnings'] == [] and open_amount(db, '2026001') == minor('119.00')


def part_beside_the_rest(invoice, gross=200.0):
    """200 € auf dem Konto, davon bucht die Datei 81 €; ``invoice``: die Rechnung, die ihr Satz nennt."""
    return (WisoFile(**with_line(200.0)).invoice(1, '2026001', gross=gross, paystate=10)
            .booking(BANK, DEBTORS, 81.0, 'Teil', group=900, day=PAID, invoice=invoice, payment=51))


def test_a_payment_beside_the_assigned_rest_goes_to_its_entry(db, tmp_path):
    """Den Rest des Umsatzes hat der Nutzer zugeordnet; dann nennt die Quelle an ihrem Satz dieselbe Rechnung. Beides ist Geld für sie."""
    run(db, part_beside_the_rest(None).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    assert db.assign_invoice_payment(invoice_id(db), movement).ok and open_amount(db, '2026001') == minor('81.00')
    path = part_beside_the_rest(1).write(tmp_path / 'b.fdb')

    _result, payments = run(db, path)

    both = [(movement, 1190000, 'bank'), (entry_id(db, 'Teil'), 810000, 'entry')]
    assert (payments['payments_added'], payments['payment_warnings']) == (['2026001: 81,00 €'], [])
    assert payments_of(db, '2026001') == both and open_amount(db, '2026001') == 0
    stock = snapshot(db)
    assert run(db, path)[1]['payment_warnings'] == [] and snapshot(db) == stock
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments WHERE BookingID = ?', (movement,))[0][0])
    assert run(db, path)[1]['payment_warnings'] == [] and open_amount(db, '2026001') == minor('119.00')
    assert db.assign_invoice_payment(invoice_id(db), movement).ok                 # der Rest lässt sich von Hand wieder zuordnen
    assert payments_of(db, '2026001') == both[::-1] and open_amount(db, '2026001') == 0


def test_the_assigned_rest_stands_for_the_part_that_the_user_has_deleted(db, tmp_path):
    """Zwei Teile einer Zahlung unter einem Umsatz: Den zweiten Satz hat der Nutzer gelöscht und seinen Betrag selbst zugeordnet. Der erste kommt an seinen Satz."""
    path = split_payment(**with_line()).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, minor_there, _type),) = payments_of(db, '2026001')
    (first, second) = query(db, "SELECT ID, Amount FROM Bookings WHERE BookingType = 'entry' ORDER BY ID")
    assert minor_there == first[1] + second[1] == 1190000
    db.delete_transaction(second[0])
    unassign(db, '2026001')
    assert db.assign_invoice_payment(invoice_id(db), movement).ok

    _result, payments = run(db, path)

    assert payments['payment_warnings'] == [] and payments_of(db, '2026001') == [(movement, second[1], 'bank'), (first[0], first[1], 'entry')]
    assert open_amount(db, '2026001') == 0
    stock = snapshot(db)
    assert run(db, path)[1]['payment_warnings'] == [] and snapshot(db) == stock


def test_a_payment_beside_the_assigned_rest_does_not_overpay_the_invoice(db, tmp_path):
    run(db, part_beside_the_rest(None, 119.0).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(invoice_id(db), movements(db)[0][0]).ok
    stock = snapshot(db)[-1]
    assert run(db, part_beside_the_rest(1, 119.0).write(tmp_path / 'b.fdb'))[1]['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 81,00 € ist nicht zugeordnet – mit den schon zugeordneten wäre die Rechnung überzahlt.']
    assert snapshot(db)[-1] == stock


def test_only_entries_that_move_the_bank_fill_a_movement(db, tmp_path):
    """238 € auf der Bank, davon 119 € über das Verrechnungskonto: Der Satz, der dort nur die Forderung ausgleicht, bucht die Bewegung nicht. Die andere Hälfte
    hat der Nutzer zugeordnet."""
    path = (WisoFile(**with_line(238.0)).invoice(1, '2026001', paystate=10).booking(CLEARING, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, payment=51)
            .booking(BANK, CLEARING, 119.0, 'Auszahlung', group=900, day=PAID, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    assert parent_of(db, entry_id(db, 'Zahlung')) == parent_of(db, entry_id(db, 'Auszahlung')) == movement                # Vorbedingung
    assert db.assign_invoice_payment(invoice_id(db), movement).ok
    assert run(db, path)[1]['payment_warnings'] == []


def test_the_room_of_a_movement_is_filled_once(db, tmp_path):
    """238 € auf einer Bewegung, 50 € davon hängen schon an einer dritten Rechnung: Für zwei Zahlungen über 119 € reicht der Rest nicht."""
    bank = with_line(238.0)
    source = WisoFile(**bank)
    for number in (1, 2, 3):
        source.invoice(number, f'202600{number}', paystate=10)
    run(db, source.write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    db.link_invoice_to_transaction(invoice_id(db, '2026003'), movement, 50.0)

    _result, payments = run(db, collective(**bank).invoice(3, '2026003', paystate=10).write(tmp_path / 'b.fdb'))

    assert payments_of(db, '2026001') == [(movement, 1190000, 'bank')] and payments_of(db, '2026002') == []
    assert payments['payment_warnings'] == [
        'Rechnung 2026002: Die Zahlung über 119,00 € ist nicht zugeordnet – ihre Buchung ist noch der Rechnung 2026003 zugeordnet. Dort entfernen und den '
        'Import wiederholen.']


def test_a_booking_given_to_an_invoice_with_payments_of_its_own_pays_no_second_one(db, tmp_path):
    """Der Nutzer hat die Zahlung der ersten Rechnung der zweiten gegeben, die in der Datei selbst eine Teilzahlung hat."""
    path = (WisoFile().invoice(1, '2026001').invoice(2, '2026002', gross=238.0, paystate=20)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung 1', group=900, day=PAID, invoice=1)
            .booking(BANK, DEBTORS, 50.0, 'Zahlung 2', group=901, day=PAID, invoice=2)).write(tmp_path / 'a.fdb')
    run(db, path)
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments WHERE InvoiceID = ?', (invoice_id(db),))[0][0])
    db.link_invoice_to_transaction(invoice_id(db, '2026002'), entry_id(db, 'Zahlung 1'), 119.0)
    stock = snapshot(db)

    _result, payments = run(db, path)

    assert payments['payments_linked'] == 0 and snapshot(db) == stock
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist nicht zugeordnet – ihre Buchung ist noch der Rechnung 2026002 zugeordnet. Dort entfernen und den '
        'Import wiederholen.']


# ── An welcher Buchung steht die Zahlung? ────────────────────────────────────

def test_the_note_counts_in_its_own_group_first(db, tmp_path):
    """Ein alter Satz trägt dieselbe Nummer der Quelle, aber einen anderen Vorgang: Die Zahlung hängt an dem Satz ihres Vorgangs."""
    old = db.insert_booking('2025-03-01', 119.0, booking_type='entry', coa_id=coa(db, 1800), counter_coa_id=coa(db, 4400), text='Alter Satz')
    execute(db, "UPDATE Bookings SET SourceGroup = '77' WHERE ID = ?", (old,))
    execute(db, 'INSERT INTO BookingSources (Booking_ID, SourceRow) VALUES (?, 1)', (old,))
    path = paid_invoice().write(tmp_path / 'a.fdb')
    run(db, path)
    entry = entry_id(db, 'Zahlung Re 2026001')
    assert payments_of(db, '2026001') == [(entry, 1190000, 'entry')]
    unassign(db, '2026001')
    execute(db, 'UPDATE Bookings SET SourceGroup = NULL WHERE ID = ?', (entry,))                            # ein Satz seines Vorgangs blieb draußen
    db.link_wiso_invoice_payments(path)
    assert payments_of(db, '2026001') == [(entry, 1190000, 'entry')]


def test_a_payment_without_a_note_takes_the_money_row_of_its_accounts_each_once(db):
    """Sätze eines Vorgangs ohne Vermerk der Quelle, alle gleich hoch: zuerst der mit den Konten der Zahlung, dann ein anderer, der Geld bewegt."""
    rows = [db.insert_booking(PAID, 119.0, booking_type='entry', coa_id=coa(db, first), counter_coa_id=coa(db, second), text=text)
            for first, second, text in ((6815, 4400, 'Umbuchung'), (1460, 4400, 'Verrechnung'), (1800, 4400, 'Bank'))]
    execute(db, "UPDATE Bookings SET SourceGroup = '900'")
    bookings = [WisoBooking(amount=119.0, account=1800, counter_account=4400, group='900', source_id=number) for number in (1, 2, 3)]
    with db.transaction() as tx:
        places, *_booked = db._payment_places(tx.conn.cursor(), bookings, {1800, 1460})
        assert [places(booking).target for booking in bookings] == [rows[2], rows[1], None]


def test_a_payment_on_the_movement_of_its_group_stays_there(db, tmp_path):
    """So hat eine ältere Version zugeordnet: an der Bankbewegung des Vorgangs. Der Satz der Auszahlung nennt die Rechnung hier nicht."""
    path = (WisoFile(**with_line()).invoice(1, '2026001').booking(CLEARING, DEBTORS, 119.0, 'Zahlung', group=900, day='2026-02-18', invoice=1)
            .booking(BANK, CLEARING, 119.0, 'Auszahlung', group=900, day=PAID, payment=51)).write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, 'UPDATE InvoicePayments SET BookingID = ?', (movements(db)[0][0],))
    stock = snapshot(db)
    _result, payments = run(db, path)
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


@pytest.mark.parametrize('number', [1, 7], ids=['dieselbe Nummer', 'eine andere'])
@pytest.mark.parametrize('kept', [True, False], ids=['noch in der Datei', 'nicht mehr'])
def test_the_number_of_an_entry_is_not_the_number_of_a_bank_line(db, tmp_path, number, kept):
    """In der App ist die Rechnung einem Satz der Quelle zugeordnet, die neuere Datei führt ihre Zahlung mit dem Kontoumsatz 1. Trägt der Satz auch die 1, ist er
    nicht der Umsatz; trägt er eine andere, sind es keine zwei Kontoumsätze."""
    def source(*entries, paystate=10):
        built = WisoFile(**with_line()).invoice(1, '2026001', paystate=paystate)
        if 'Vorab' in entries:
            built.booking(CLEARING, DEBTORS, 119.0, 'Vorab', group=890, day=PAID, number=number)
        if 'Zahlung' in entries:
            built.booking(BANK, DEBTORS, 119.0, 'Zahlung', group=900, day=PAID, number=8, invoice=1, payment=51)
        return built
    run(db, source().write(tmp_path / 'a.fdb'))                                 # erst der Umsatz, dann der Satz
    run(db, source('Vorab').write(tmp_path / 'b.fdb'))
    db.link_invoice_to_transaction(invoice_id(db), entry_id(db, 'Vorab'), 119.0)

    _result, payments = run(db, source(*['Vorab'] * kept, 'Zahlung', paystate=30).write(tmp_path / 'c.fdb'))

    elsewhere = ('Rechnung 2026001: Die Zahlung über 119,00 € ist schon einer anderen Buchung zugeordnet – nicht noch einmal zugeordnet, bitte prüfen, ob sie '
                 'doppelt gebucht ist.')
    assert payments['payments_linked'] == 0 and payments['payment_warnings'] == [misplaced('2026001') if kept else elsewhere]


def test_a_row_the_user_turned_into_the_twin_of_a_deleted_one_keeps_its_own_payment(db, tmp_path):
    """Der Nutzer hat den Satz der ersten Zahlung gelöscht und den der zweiten auf denselben Betrag geändert: Er bleibt der Satz der zweiten."""
    path = (WisoFile().invoice(1, '2026001').invoice(2, '2026002', gross=50.0)
            .booking(BANK, DEBTORS, 119.0, 'Zahlung 1', group=900, day=PAID, invoice=1)
            .booking(BANK, DEBTORS, 50.0, 'Zahlung 2', group=900, day=PAID, invoice=2)).write(tmp_path / 'a.fdb')
    run(db, path)
    db.delete_transaction(entry_id(db, 'Zahlung 1'))
    second = entry_id(db, 'Zahlung 2')
    execute(db, 'UPDATE Bookings SET Amount = 1190000 WHERE ID = ?', (second,))

    run(db, path)

    assert payments_of(db, '2026001') == [] and query(db, 'SELECT Booking_ID, SourceRow FROM BookingSources') == [(second, 2)]


def test_a_stock_without_notes_gets_them_even_where_the_text_has_changed(db, tmp_path):
    path = paid_invoice().write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, 'DELETE FROM BookingSources')
    execute(db, "UPDATE Bookings SET Text = 'Vom Nutzer umbenannt'")
    result, payments = run(db, path)
    assert (result['skipped'], result['sources_noted'], payments['payment_warnings']) == (1, 1, [])
    assert query(db, 'SELECT Booking_ID, SourceRow FROM BookingSources') == [(entry_id(db, 'Vom Nutzer umbenannt'), 1)]


@pytest.mark.parametrize('noted', [True, False], ids=['mit Vermerk', 'ohne'])
def test_the_entry_of_another_payment_does_not_stand_in_for_a_deleted_one(db, tmp_path, noted):
    """Ein Vorgang mit zwei gleich hohen Zahlungen, der Satz der ersten ist in der App gelöscht: Der zweite bleibt der Satz der zweiten Rechnung – auch in einem
    Bestand, dessen Sätze noch keinen Vermerk der Quelle tragen (dann sagt es der Text)."""
    path = collective().write(tmp_path / 'a.fdb')
    run(db, path)
    db.delete_transaction(entry_id(db, 'Zahlung Re 2026001'))
    if not noted:
        execute(db, 'DELETE FROM BookingSources')
    second = entry_id(db, 'Zahlung Re 2026002')

    _result, payments = run(db, path)

    assert query(db, 'SELECT SourceRow FROM BookingSources WHERE Booking_ID = ?', (second,)) == [(2,)]
    assert payments_of(db, '2026001') == [] and payments_of(db, '2026002') == [(second, 1190000, 'entry')]
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: Die Zahlung über 119,00 € ist nicht zugeordnet – ihr Buchungssatz steht nicht (mehr) so in den Büchern.']


# ── In der App storniert, ersetzt oder anders verteilt ───────────────────────

def refunded_invoice(refund, **bank):
    """Die bezahlte Rechnung, mit ``refund`` dazu die Erstattung (Debitor an Bank)."""
    source = paid_invoice(**bank)
    return source.booking(DEBTORS, BANK, 119.0, 'Erstattung', group=901, day='2026-03-10', invoice=1, payment=52) if refund else source


def refund_lines(refund):
    lines = [line(1, amount=119.0, day=f'{PAID} 00:00:00', text='Re 2026001'), line(2, amount=-119.0, day='2026-03-10 00:00:00', text='Erstattung')]
    return dict(accounts=[GIRO], lines=lines[:2 if refund else 1], payments=[(51, 1), (52, 2)][:2 if refund else 1])


@pytest.mark.parametrize('with_lines', [True, False])
def test_the_refund_of_an_invoice_cancelled_in_the_app_is_linked(db, tmp_path, with_lines):
    """Bezahlt, in der App mit Stornorechnung storniert, in der Quelle erstattet: Sonst bliebe das Guthaben stehen, und der Kunde bekäme das Geld noch einmal."""
    def path(refund):
        return refunded_invoice(refund, **(refund_lines(refund) if with_lines else {})).write(tmp_path / f'{refund}.fdb')
    run(db, path(False))
    storno = db.cancel_invoice(query(db, 'SELECT ID FROM Invoices')[0][0], '2026-03-01')
    assert db.get_storno_credits() == {storno.storno_id: 119}

    _result, payments = run(db, path(True))

    assert [row[1] for row in payments_of(db, '2026001')] == [1190000, -1190000] and db.get_storno_credits() == {storno.storno_id: 0}
    assert payments['payments_added'] == ['2026001: -119,00 €'] and payments['payment_warnings'] == []
    stock = snapshot(db)
    _result, payments = run(db, path(True))
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, []) and snapshot(db) == stock


@pytest.mark.parametrize('day,note', [
    ('2026-03-11', 'Die Zahlung über -119,00 € ist schon einer anderen Buchung zugeordnet – nicht noch einmal zugeordnet, bitte prüfen, ob sie doppelt gebucht '
                   'ist.'),
    ('2026-05-11', 'In der App storniert – die Zahlung über -119,00 € ist nicht zugeordnet.')], ids=['dieselbe', 'eine zweite'])
def test_a_refund_that_the_app_has_assigned_is_not_counted_twice(db, tmp_path, day, note):
    """Die Erstattung kam mit dem Kontoauszug und hängt in der App an der Stornorechnung; die Datei führt sie an der stornierten Rechnung. Liegen die beiden
    zwei Monate auseinander, sind es zwei – das Guthaben ist aber schon mit der ersten aufgebraucht."""
    run(db, refunded_invoice(False).write(tmp_path / 'a.fdb'))
    storno = db.cancel_invoice(query(db, 'SELECT ID FROM Invoices')[0][0], '2026-03-01')
    assert db.assign_storno_refund(storno.storno_id, statement(db, amount=-119.0, day=day, text='Erstattung')).ok
    assert db.get_storno_credits() == {storno.storno_id: 0}

    _result, payments = run(db, refunded_invoice(True).write(tmp_path / 'b.fdb'))

    assert payments['payments_linked'] == 0 and db.get_storno_credits() == {storno.storno_id: 0}
    assert payments['payment_warnings'] == [f'Rechnung 2026001: {note}']


def test_a_payment_after_the_cancellation_is_named_and_not_linked(db, tmp_path):
    run(db, WisoFile().invoice(1, '2026001', paystate=10).write(tmp_path / 'a.fdb'))
    storno = db.cancel_invoice(query(db, 'SELECT ID FROM Invoices')[0][0], '2026-02-01')

    _result, payments = run(db, refunded_invoice(True).write(tmp_path / 'b.fdb'))

    assert payments_of(db, '2026001') == [] and db.get_storno_credits() == {storno.storno_id: 0}
    assert payments['payment_warnings'] == [
        'Rechnung 2026001: In der App storniert – die Zahlung über 119,00 € ist nicht zugeordnet.',
        'Rechnung 2026001: In der App storniert – die Zahlung über -119,00 € ist nicht zugeordnet.']


def paid_and_replaced(db, path, times=1):
    """Bezahlt, in der App storniert und ersetzt (``times`` Mal), die Zahlung hängt an der letzten Rechnung; Rückgabe: diese. Kennt die Datei ``path`` die
    Zahlung noch nicht, hat die App sie zugeordnet, und sie zieht mit um; eine Zahlung aus der Datei zieht nicht um, der Nutzer ordnet sie neu zu."""
    run(db, path)
    current, ((movement, _day, _amount),) = invoice_id(db), movements(db)
    imported = payments_of(db, '2026001')
    if not imported:
        assert db.assign_invoice_payment(current, movement).ok
    for _again in range(times):
        assert db.cancel_invoice(current, query(db, 'SELECT InvoiceDate FROM Invoices WHERE ID = ?', (current,))[0][0]).ok
        current = db.create_replacement_draft(current).invoice_id
        db.set_invoice_status(current, 'completed')
        db.set_invoice_status(current, 'sent')
    if imported:
        db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments')[0][0])
        db.link_invoice_to_transaction(current, movement, 119.0)
    assert query(db, 'SELECT InvoiceID, BookingID FROM InvoicePayments') == [(current, movement)]          # Vorbedingung
    db.link_bank_to_entries()                                                   # der Abgleich setzt den Status der Sätze, die die App geschrieben hat
    return current


@pytest.mark.parametrize('times', [1, 2])
@pytest.mark.parametrize('by_app', [True, False], ids=['Zahlung aus der App', 'aus der Datei'])
def test_a_payment_that_moved_to_the_replacement_invoice_is_no_finding(db, tmp_path, by_app, times):
    """Die Datei führt die Zahlung weiter an der stornierten Rechnung."""
    bank = with_line()
    path = paid_invoice(**bank).write(tmp_path / 'paid.fdb')
    paid_and_replaced(db, WisoFile(**bank).invoice(1, '2026001', paystate=10).write(tmp_path / 'open.fdb') if by_app else path, times)
    stock = snapshot(db)

    result, payments = run(db, path)

    assert result['bank_booked_in_app'] == int(by_app) and snapshot(db) == stock
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, [])


def test_a_refund_is_not_linked_when_the_payment_has_moved_to_the_replacement(db, tmp_path):
    """Dazu führt die Datei eine Erstattung: An der stornierten Rechnung ist kein Guthaben mehr, von dem sie abginge."""
    current = paid_and_replaced(db, WisoFile(**refund_lines(False)).invoice(1, '2026001', paystate=10).write(tmp_path / 'a.fdb'))

    _result, payments = run(db, refunded_invoice(True, **refund_lines(True)).write(tmp_path / 'b.fdb'))

    assert [row[0] for row in query(db, 'SELECT InvoiceID FROM InvoicePayments')] == [current]
    assert payments['payment_warnings'] == ['Rechnung 2026001: In der App storniert – die Zahlung über -119,00 € ist nicht zugeordnet.']


def test_a_movement_divided_differently_in_the_app_gets_no_wrong_advice(db, tmp_path):
    """Ein Umsatz über 238 €, in der App auf zwei Rechnungen verteilt, in der Quelle ganz auf eine gebucht: Der Satz der Quelle bleibt draußen und steht im Ergebnis.
    „Zuordnung entfernen und den Import wiederholen“ ließe die Rechnung offen."""
    bank = with_line(238.0)
    run(db, WisoFile(**bank).invoice(1, '2026001', paystate=10).invoice(2, '2026002', paystate=10).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    for invoice_id, in query(db, 'SELECT ID FROM Invoices ORDER BY ID'):
        assert db.assign_invoice_payment(invoice_id, movement).ok
    source = (WisoFile(**bank).invoice(1, '2026001').invoice(2, '2026002', paystate=10)
              .booking(BANK, DEBTORS, 238.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51))

    result, payments = run(db, source.write(tmp_path / 'b.fdb'))

    assert result['bank_booked_in_app'] == 1 and (payments['payments_linked'], payments['payment_warnings']) == (0, [])


def test_the_free_rest_of_an_overpaid_movement_is_no_finding(db, tmp_path):
    """150 € auf eine Rechnung über 119 €: In der App ist sie bezahlt und der Rest frei, die Quelle führt den ganzen Betrag als Zahlung."""
    bank = with_line(150.0)
    run(db, WisoFile(**bank).invoice(1, '2026001', paystate=10).write(tmp_path / 'a.fdb'))
    assert db.assign_invoice_payment(query(db, 'SELECT ID FROM Invoices')[0][0], movements(db)[0][0]).ok
    source = WisoFile(**bank).invoice(1, '2026001').booking(BANK, DEBTORS, 150.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
    result, payments = run(db, source.write(tmp_path / 'b.fdb'))
    assert result['bank_booked_in_app'] == 1 and (payments['payments_linked'], payments['payment_warnings']) == (0, [])


def test_a_deleted_entry_beside_another_one_of_the_movement_is_named_the_same_every_time(db, tmp_path):
    """Zwei Sätze einer Rechnung unter einer Bewegung, einer ist in der App gelöscht: Mehr als den anderen kann kein Import zuordnen – der Rat, die Zuordnung zu
    entfernen, führte im Kreis."""
    source = (WisoFile(**with_line()).invoice(1, '2026001').booking(BANK, DEBTORS, 100.0, 'Teil 1', group=900, day=PAID, invoice=1, payment=51)
              .booking(BANK, DEBTORS, 19.0, 'Teil 2', group=900, day=PAID, invoice=1, payment=51))
    path = source.write(tmp_path / 'a.fdb')
    run(db, path)
    ((movement, _day, _amount),) = movements(db)
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments')[0][0])
    db.delete_transaction(entry_id(db, 'Teil 2'))
    expected = ['Rechnung 2026001: Die Zahlung über 19,00 € ist nicht zugeordnet – ihr Buchungssatz steht nicht (mehr) so in den Büchern.']

    for linked in (1, 0, 0):
        _result, payments = run(db, path)
        assert (payments['payments_linked'], payments['payment_warnings']) == (linked, expected)
        assert payments_of(db, '2026001') == [(movement, 1000000, 'bank')] and open_amount(db, '2026001') == minor('19.00')


# ═════════════════════════════════════════════════════════════════════════════
# Teil 2 – Kontoumsätze, die in der App schon gebucht sind
# ═════════════════════════════════════════════════════════════════════════════

EXPENSE_LINE = dict(accounts=[GIRO], lines=[line(1, amount=-50.0, day='2026-02-11 00:00:00', text='Papier')], payments=[(61, 1)])


def expense(**bank):
    """Der Kontoumsatz über −50 €, in der Quelle als Betriebsbedarf gebucht."""
    return WisoFile(**bank).booking(SUPPLIES, BANK, 50.0, 'Papier Quelle', group=950, day='2026-02-11', payment=61)


def book_expense_in_app(db, amount=-50.0, text='Papier App'):
    ((bank, _day, _amount),) = movements(db)
    return db.insert_booking('2026-02-11', amount, booking_type='entry', parent_booking_id=bank, coa_id=coa(db, 6850),
                             counter_coa_id=coa(db, 1800), text=text)


def open_line(db, tmp_path, **bank):
    """Der erste Import: Die Quelle hat den Umsatz noch nicht gebucht, er ist eine offene Bewegung."""
    result, _payments = run(db, WisoFile(**(bank or EXPENSE_LINE)).write(tmp_path / 'open.fdb'))
    assert (result['bank_movements'], result['bank_movements_open']) == (1, 1)


def test_an_entry_for_a_movement_booked_in_the_app_is_not_created(db, tmp_path):
    """Der Umsatz ist in der App gebucht und später auch in der Quelle: Der Aufwand stünde sonst doppelt in den Büchern."""
    open_line(db, tmp_path)
    book_expense_in_app(db)
    before, books = snapshot(db), euer(db)
    assert books[6850] == -50

    result, _payments = run(db, expense(**EXPENSE_LINE).write(tmp_path / 'booked.fdb'))

    assert (result['imported'], result['bank_entries_linked'], result['bank_entries_missing']) == (0, 0, 0)
    assert result['bank_booked_in_app'] == 1
    assert result['bank_booked_in_app_rows'] == [
        {'date': '2026-02-11', 'amount': -50.0, 'account': 6850, 'counter_account': 1800, 'text': 'Papier Quelle'}]
    assert snapshot(db) == before and euer(db) == books


def test_an_entry_without_a_group_for_a_movement_booked_in_the_app_is_not_created(db, tmp_path):
    open_line(db, tmp_path)
    book_expense_in_app(db)
    source = WisoFile(**EXPENSE_LINE).booking(SUPPLIES, BANK, 50.0, 'Papier Quelle', group=NO_GROUP, day='2026-02-11', payment=61)
    result, _payments = run(db, source.write(tmp_path / 'booked.fdb'))
    assert (result['imported'], result['bank_booked_in_app']) == (0, 1) and euer(db)[6850] == -50


@pytest.mark.parametrize('lost', ['UPDATE Bookings SET SourceGroup = NULL WHERE ID = ?', 'DELETE FROM BookingSources WHERE Booking_ID = ?'],
                         ids=['ohne Vorgang', 'ohne Vermerk'])
def test_an_entry_of_the_source_under_the_movement_keeps_no_other_one_out(db, tmp_path, lost):
    """Unter der Bewegung steht ein Satz der Quelle, den sie durch einen anderen ersetzt hat. Er trägt nur ihren Vermerk (ein Satz seines Vorgangs blieb einmal
    draußen) oder nur ihren Vorgang (Bestand eines älteren Imports): Gebucht hat ihn trotzdem nicht der Nutzer."""
    def path(name, *booking, **details):
        return WisoFile(**EXPENSE_LINE).booking(*booking, day='2026-02-11', payment=61, **details).write(tmp_path / name)
    run(db, path('a.fdb', SUPPLIES, BANK, 30.0, 'Papier', group=950, number=1))
    execute(db, lost, (entry_id(db, 'Papier'),))

    result, _payments = run(db, path('b.fdb', 4930, BANK, 20.0, 'Stifte', group=960, number=2))

    assert (result['imported'], result['bank_booked_in_app']) == (1, 0)


def test_once_the_booking_of_the_app_is_deleted_the_next_import_creates_the_entry(db, tmp_path):
    open_line(db, tmp_path)
    own = book_expense_in_app(db)
    path = expense(**EXPENSE_LINE).write(tmp_path / 'booked.fdb')
    run(db, path)
    db.delete_transaction(own)

    result, _payments = run(db, path)

    assert (result['imported'], result['bank_booked_in_app'], result['bank_entries_linked']) == (1, 0, 1)
    assert euer(db)[6850] == -50 and parent_of(db, entry_id(db, 'Papier Quelle')) == movements(db)[0][0]


def test_an_entry_for_an_open_movement_is_created_and_attached(db, tmp_path):
    open_line(db, tmp_path)
    result, _payments = run(db, expense(**EXPENSE_LINE).write(tmp_path / 'booked.fdb'))
    assert (result['imported'], result['bank_booked_in_app'], result['bank_booked_in_app_rows'], result['bank_entries_linked']) == (1, 0, [], 1)
    assert parent_of(db, entry_id(db, 'Papier Quelle')) == movements(db)[0][0] and result['bank_unbalanced'] == 0


def test_a_payment_assigned_in_the_app_keeps_the_revenue_single(db, tmp_path):
    """Die Rechnung ist in der App bezahlt; die neuere Datei führt Zahlung und Erlös desselben Umsatzes – beide Sätze bleiben draußen, auch der ohne
    Geldseite, und die Zahlung der App zählt als die der Datei."""
    bank = with_line()
    run(db, WisoFile(**bank).invoice(1, '2026001', paystate=10).write(tmp_path / 'open.fdb'))
    ((movement, _day, _amount),) = movements(db)
    assert db.assign_invoice_payment(query(db, 'SELECT ID FROM Invoices')[0][0], movement).ok
    before, books = snapshot(db), euer(db)
    assert books[4400] == 100
    source = paid_invoice(**bank).booking(WAITING, REVENUE, 119.0, 'Erlös Re 2026001', group=901, day=PAID, invoice=1, payment=51)

    result, payments = run(db, source.write(tmp_path / 'paid.fdb'))

    assert (result['imported'], result['bank_booked_in_app']) == (0, 2)
    assert (payments['payments_linked'], payments['payment_warnings']) == (0, [])
    assert snapshot(db) == before and euer(db) == books and open_amount(db, '2026001') == 0


def test_the_rest_of_the_group_stays_out_with_the_entry_of_the_booked_movement(db, tmp_path):
    """Ein Satz desselben Vorgangs, der selbst keinen Umsatz nennt, gehört dazu: Ein halber Vorgang stünde schief in den Büchern."""
    open_line(db, tmp_path)
    book_expense_in_app(db)
    source = expense(**EXPENSE_LINE).booking(SUPPLIES, WAITING, 5.0, 'Umbuchung Quelle', group=950, day='2026-02-11')

    result, _payments = run(db, source.write(tmp_path / 'booked.fdb'))

    assert (result['imported'], result['bank_booked_in_app']) == (0, 2)
    assert [row['text'] for row in result['bank_booked_in_app_rows']] == ['Papier Quelle', 'Umbuchung Quelle']
    assert query(db, "SELECT COUNT(*) FROM Bookings WHERE Text LIKE '%Quelle'") == [(0,)]


def test_a_part_booked_in_the_app_keeps_the_entries_of_the_source_out_too(db, tmp_path):
    """Auch ein Teilbetrag aus der App genügt: Der volle Satz der Quelle käme dazu, und die Bewegung trüge mehr als ihren Betrag."""
    open_line(db, tmp_path)
    book_expense_in_app(db, amount=-20.0)
    result, _payments = run(db, expense(**EXPENSE_LINE).write(tmp_path / 'booked.fdb'))
    assert (result['imported'], result['bank_booked_in_app']) == (0, 1) and euer(db)[6850] == -20


def test_other_entries_of_the_file_are_created_as_ever(db, tmp_path):
    open_line(db, tmp_path)
    book_expense_in_app(db)
    source = expense(**EXPENSE_LINE).booking(SUPPLIES, BANK, 7.0, 'Stifte', group=951, day='2026-02-12')
    result, _payments = run(db, source.write(tmp_path / 'booked.fdb'))
    assert (result['imported'], result['bank_booked_in_app']) == (1, 1)
    assert query(db, "SELECT Amount, ParentBooking_ID FROM Bookings WHERE Text = 'Stifte'") == [(minor('-7.00'), None)]


def test_a_replaced_entry_of_the_source_leaves_the_movement_unbalanced_and_counted(db, tmp_path):
    """In der Quelle umgebucht (neuer Vorgang, anderes Konto): Der alte Satz bleibt als verwaiste Zeile an der Bewegung, der neue kommt dazu – beides
    steht im Ergebnis, bis der alte gelöscht ist."""
    run(db, expense(**EXPENSE_LINE).write(tmp_path / 'a.fdb'))
    changed = WisoFile(**EXPENSE_LINE).booking(4930, BANK, 50.0, 'Papier neu', group=960, day='2026-02-11', number=7, payment=61)
    path = changed.write(tmp_path / 'b.fdb')

    result, _payments = run(db, path)

    assert (result['imported'], result['orphaned_rows_count'], result['bank_entries_linked'], result['bank_unbalanced']) == (1, 1, 1, 1)
    assert len(children(db, movements(db)[0][0])) == 2
    again, _payments = run(db, path)
    assert (again['imported'], again['orphaned_rows_count'], again['bank_unbalanced']) == (0, 1, 0)


# ── Ein Vorgang, von dem ein Satz draußen bleibt ─────────────────────────────

def two_parts(first=1, group=950, **bank):
    """Der Umsatz über −50 €, in der Quelle auf zwei Konten verteilt."""
    return (WisoFile(**(bank or EXPENSE_LINE)).booking(SUPPLIES, BANK, 30.0, 'Papier Quelle', group=group, day='2026-02-11', number=first, payment=61)
            .booking(4930, BANK, 20.0, 'Stifte Quelle', group=group, day='2026-02-11', number=first + 1, payment=61))


def book_pens_in_app(db):
    """Derselbe Satz wie „Stifte Quelle“, aus einem Textexport: gleicher Tag, Betrag, Konten und Text, ohne Vorgang der Quelle."""
    ((bank, _day, _amount),) = movements(db)
    return db.insert_booking('2026-02-11', -20.0, booking_type='entry', parent_booking_id=bank, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800),
                             text='Stifte Quelle')


def test_a_taken_over_entry_does_not_close_the_group_while_the_rest_stays_out(db, tmp_path):
    """Ein Teil des Umsatzes stammt aus dem Textexport und wird übernommen, den anderen hat der Nutzer selbst gebucht: Dessen Satz bleibt draußen. Löscht der
    Nutzer seine Buchung, wie es das Ergebnis nahelegt, kommt der Satz – der Vorgang gilt bis dahin nicht als bekannt."""
    open_line(db, tmp_path)
    pens, own = book_pens_in_app(db), book_expense_in_app(db, amount=-30.0)
    path = two_parts(**EXPENSE_LINE).write(tmp_path / 'booked.fdb')

    result, _payments = run(db, path)
    assert (result['adopted'], result['imported'], result['bank_booked_in_app']) == (1, 0, 1)
    assert [row['text'] for row in result['bank_booked_in_app_rows']] == ['Papier Quelle']
    result, _payments = run(db, path)
    assert (result['adopted'], result['skipped'], result['imported'], result['bank_booked_in_app']) == (0, 1, 0, 1)

    db.delete_transaction(own)
    result, _payments = run(db, path)

    assert (result['adopted'], result['skipped'], result['imported'], result['bank_booked_in_app'], result['bank_unbalanced']) == (0, 1, 1, 0, 0)
    assert euer(db)[6850] == -30 and euer(db)[6815] == -20
    assert query(db, "SELECT ID, SourceGroup FROM Bookings WHERE BookingType = 'entry' ORDER BY ID") == [(pens, '950'), (entry_id(db, 'Papier Quelle'), '950')]
    stock = snapshot(db)
    result, _payments = run(db, path)
    assert (result['skipped'], result['imported']) == (2, 0) and snapshot(db) == stock


def test_a_movement_that_holds_only_taken_over_entries_is_not_booked_in_the_app(db, tmp_path):
    """Unter der Bewegung steht nur der Satz aus dem Textexport, den dieser Lauf übernimmt: Er stammt aus der Quelle, der zweite Satz kommt dazu."""
    open_line(db, tmp_path)
    book_pens_in_app(db)
    result, _payments = run(db, two_parts(**EXPENSE_LINE).write(tmp_path / 'booked.fdb'))
    assert (result['adopted'], result['imported'], result['bank_booked_in_app'], result['bank_unbalanced']) == (1, 1, 0, 0)
    assert len(children(db, movements(db)[0][0])) == 2 and euer(db)[6850] == -30


def test_a_group_created_anew_stays_open_while_one_entry_stays_out(db, tmp_path):
    """Dasselbe, wenn die Quelle den Vorgang neu angelegt hat: Der wiedererkannte Satz trägt den neuen Vorgang erst, wenn kein Satz mehr draußen bleibt."""
    run(db, two_parts(**EXPENSE_LINE).write(tmp_path / 'a.fdb'))
    db.delete_transaction(entry_id(db, 'Papier Quelle'))
    own = book_expense_in_app(db, amount=-30.0)
    path = two_parts(first=11, group=960, **EXPENSE_LINE).write(tmp_path / 'b.fdb')

    for _again in range(2):
        result, _payments = run(db, path)
        assert (result['imported'], result['regrouped_rows'], result['orphaned_rows_count'], result['bank_booked_in_app']) == (0, 1, 0, 1)
    db.delete_transaction(own)
    result, _payments = run(db, path)

    assert (result['imported'], result['bank_booked_in_app'], result['bank_unbalanced']) == (1, 0, 0) and euer(db)[6850] == -30
    assert query(db, "SELECT DISTINCT SourceGroup FROM Bookings WHERE BookingType = 'entry'") == [('960',)]


def test_the_payment_of_an_entry_without_its_group_is_found(db, tmp_path):
    """Der übernommene Satz trägt noch keinen Vorgang, ist aber die Zahlung einer Rechnung: Der Vermerk der Quelle nennt ihn."""
    bank = with_line(150.0)
    run(db, WisoFile(**bank).invoice(1, '2026001', paystate=10).write(tmp_path / 'a.fdb'))
    ((movement, _day, _amount),) = movements(db)
    for amount, text in ((119.0, 'Zahlung'), (31.0, 'Eigene Buchung')):
        db.insert_booking(PAID, amount, booking_type='entry', parent_booking_id=movement, coa_id=coa(db, 1800), counter_coa_id=coa(db, 1200), text=text)
    source = (WisoFile(**bank).invoice(1, '2026001').booking(BANK, 1400, 119.0, 'Zahlung', group=900, day=PAID, invoice=1, payment=51)
              .booking(BANK, 1400, 30.0, 'Rest Quelle', group=900, day=PAID, payment=51))

    result, payments = run(db, source.write(tmp_path / 'b.fdb'))

    assert (result['adopted'], result['bank_booked_in_app']) == (1, 1)
    assert (payments['payments_linked'], payments['payment_warnings']) == (1, []) and open_amount(db, '2026001') == 0


# ── Sätze ohne Vorgang ───────────────────────────────────────────────────────

def ungrouped(text='Papier'):
    """Ein Satz, zu dem die Quelle keinen Vorgang nennt."""
    return WisoFile().booking(SUPPLIES, BANK, 20.0, text, group=NO_GROUP, day=PAID)


@pytest.mark.parametrize('text', ['Papier', ''])
def test_an_entry_without_a_group_is_recognised(db, tmp_path, text):
    path = ungrouped(text).write(tmp_path / 'a.fdb')
    run(db, path)
    assert query(db, "SELECT COALESCE(SourceGroup, '') FROM Bookings") == [('',)]                          # Vorbedingung
    stock = snapshot(db)
    result, _payments = run(db, path)
    assert (result['imported'], result['adopted'], result['skipped']) == (0, 0, 1) and snapshot(db) == stock


@pytest.mark.parametrize('change', ["COA_ID = (SELECT ID FROM ChartOfAccounts WHERE AccountNumber = 6815)", "DateBooking = '2026-02-21'", "Amount = -250000",
                                    "Text = 'Druckerpapier'", "Amount = 200000, DateBooking = '2026-02-21', EntryForm = 'liquid_first'"])
def test_an_entry_without_a_group_that_the_user_changed_is_not_created_again(db, tmp_path, change):
    path = ungrouped().write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, f'UPDATE Bookings SET {change}')
    stock = snapshot(db)
    result, _payments = run(db, path)
    assert (result['imported'], result['skipped'], result['form_conflicts_count']) == (0, 1, 0) and snapshot(db) == stock


def test_an_entry_without_a_group_that_is_hardly_the_same_is_created_once(db, tmp_path):
    """Zwei Angaben geändert: Ob es noch derselbe Satz ist, lässt sich nicht sagen. Er kommt neu dazu – einmal, nicht bei jedem Lauf – und die alte Zeile
    steht im Ergebnis, solange beide in den Büchern stehen."""
    path = ungrouped().write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, "UPDATE Bookings SET Text = 'Druckerpapier', DateBooking = '2026-02-21'")
    results = [run(db, path)[0] for _again in range(3)]
    assert [result['imported'] for result in results] == [1, 0, 0]
    assert [[row['text'] for row in result['orphaned_rows']] for result in results] == [['Druckerpapier']] * 3
    assert [result['orphaned_rows_count'] for result in results] == [1] * 3


def test_a_row_named_as_possibly_doubled_is_not_named_twice(db, tmp_path):
    """Bankkonto und Text sind geändert, die Beleg-Nr. ist geblieben: Die Zeile steht schon unter „möglicherweise doppelt“."""
    bank_account(db, 'Zweitkonto', 1810)
    path = WisoFile().booking(BANK, REVENUE, 119.0, 'Verkauf', group=NO_GROUP, day=PAID, ref='R-1').write(tmp_path / 'a.fdb')
    run(db, path)
    execute(db, f"UPDATE Bookings SET Text = 'Barverkauf', COA_ID = {coa(db, 1810)}")
    result, _payments = run(db, path)
    assert (result['imported'], result['possible_duplicates_count'], result['orphaned_rows_count']) == (1, 1, 0)


def test_an_entry_that_joins_a_known_group_keeps_its_row(db, tmp_path):
    """Die Quelle nennt zu dem Satz keinen Vorgang, später einen, den die App schon kennt: Es ist dieselbe Zeile, und sie trägt danach den Vorgang."""
    def source(group):
        return (WisoFile().booking(SUPPLIES, BANK, 20.0, 'Papier', group=group, day=PAID, number=1)
                .booking(SUPPLIES, BANK, 30.0, 'Stifte', group=900, day=PAID, number=2))
    run(db, source(NO_GROUP).write(tmp_path / 'a.fdb'))
    row, path = entry_id(db, 'Papier'), source(900).write(tmp_path / 'b.fdb')
    for _again in range(2):
        result, _payments = run(db, path)
        assert (result['imported'], result['skipped'], result['orphaned_rows_count']) == (0, 2, 0)
        assert query(db, "SELECT ID, SourceGroup FROM Bookings WHERE Text = 'Papier'") == [(row, '900')]


def test_an_entry_without_a_group_that_left_the_source_is_named(db, tmp_path):
    run(db, ungrouped().booking(SUPPLIES, BANK, 7.0, 'Rest', group=5, day=PAID).write(tmp_path / 'a.fdb'))
    path = WisoFile().booking(SUPPLIES, BANK, 7.0, 'Rest', group=5, number=2, day=PAID).write(tmp_path / 'b.fdb')
    result, _payments = run(db, path)
    assert result['imported'] == 0 and result['orphaned_rows_count'] == 1
    assert [(row['text'], row['amount'], row['account'], row['counter_account']) for row in result['orphaned_rows']] == [('Papier', -20.0, 6850, 1800)]


def test_of_two_rows_with_one_note_the_payment_takes_the_one_with_its_amount(db, tmp_path):
    """Betrag und Text sind in der App geändert, die Zuordnung ist entfernt: Der Satz kommt neu dazu, und beide Zeilen tragen seine Nummer."""
    path = (WisoFile().invoice(1, '2026001').booking(BANK, DEBTORS, 119.0, 'Zahlung', group=NO_GROUP, day=PAID, invoice=1)).write(tmp_path / 'a.fdb')
    run(db, path)
    unassign(db, '2026001')
    execute(db, "UPDATE Bookings SET Text = 'Teilzahlung', Amount = 1000000")

    result, payments = run(db, path)

    assert result['imported'] == 1 and payments['payment_warnings'] == []
    assert payments_of(db, '2026001') == [(entry_id(db, 'Zahlung'), 1190000, 'entry')]


def test_equal_entries_without_a_group_keep_their_own_row(db, tmp_path):
    """Zwei gleiche Sätze ohne Vorgang, der erste ist in der App gelöscht: Der zweite behält seine Zeile und mit ihr die Zahlung seiner Rechnung."""
    source = WisoFile().invoice(1, '2026001').invoice(2, '2026002')
    for number in (1, 2):
        source.booking(BANK, DEBTORS, 119.0, 'Zahlung', group=NO_GROUP, day=PAID, invoice=number)
    path = source.write(tmp_path / 'a.fdb')
    run(db, path)
    first, second = (payments_of(db, number)[0][0] for number in ('2026001', '2026002'))
    db.delete_transaction(first)

    _result, payments = run(db, path)

    assert payments_of(db, '2026002') == [(second, 1190000, 'entry')] and payments['payment_warnings'] == []
    assert query(db, 'SELECT SourceRow FROM BookingSources WHERE Booking_ID = ?', (second,)) == [(2,)]


# ═════════════════════════════════════════════════════════════════════════════
# Teil 3 – Die Seite zeigt es
# ═════════════════════════════════════════════════════════════════════════════

def _store(result):
    os.makedirs(userctx.user_data_dir(), exist_ok=True)
    with open(os.path.join(userctx.user_data_dir(), 'wiso_fdb_result.json'), 'w', encoding='utf-8') as handle:
        json.dump(result, handle)


def test_the_page_lists_the_payments_that_need_a_look(tmp_db):
    _store({'file': 'DB1.FDB', 'payment_warnings': [f'Rechnung {number}: <b>offen</b>' for number in range(1, 46)]})
    page = PageMiscellaneous(tmp_db)
    assert 'Zahlungen zu Rechnungen &ndash; 45' in page and '<li>Rechnung 40: &lt;b&gt;offen&lt;/b&gt;</li>' in page
    assert 'Rechnung 41:' not in page and '<li>… und 5 weitere</li>' in page and '<b>offen</b>' not in page
    assert '⚠️ Bitte prüfen (1)' in page


def test_the_page_names_the_payments_added_to_existing_invoices(tmp_db):
    _store({'file': 'DB1.FDB', 'payments_added': ['2026001: 119,00 €', '2026<i>2: 5,00 €']})
    page = PageMiscellaneous(tmp_db)
    assert 'ℹ️ Hinweise (1)' in page and '2026001: 119,00 €' in page and '2026&lt;i&gt;2: 5,00 €' in page and '2026<i>2' not in page


def test_the_upload_brings_the_added_payments_to_the_page(db, tmp_path):
    path = paid_invoice().write(tmp_path / 'a.fdb')
    run(db, path)
    db.unassign_invoice_payment(query(db, 'SELECT ID FROM InvoicePayments')[0][0])

    status, _location = handlers.handle_wiso_fdb_import(db, {**uploaded(path), 'with_invoices': ['1'], 'confirm_existing': ['1']})

    assert status == 303 and '<li>2026001: 119,00 €</li>' in PageMiscellaneous(db)


def test_the_page_lists_the_entries_that_the_app_has_booked_already():
    rows = [{'date': '2026-02-11', 'amount': -50.0, 'account': 6850, 'counter_account': 1800, 'text': 'Papier <Quelle>'}]
    ((kind, html),) = _import_notice_items({'bank_booked_in_app': 2, 'bank_booked_in_app_rows': rows})
    assert kind == 'warn' and '2 Buchungssätze' in html and 'Papier &lt;Quelle&gt;' in html and '<Quelle>' not in html
    assert 'Ihr Kontoumsatz oder ein anderer desselben Vorgangs' in html          # auch ein Satz, dessen eigener Umsatz noch frei ist, bleibt draußen
    assert '-50,00' in html and '6850' in html and '1800' in html


@pytest.mark.parametrize('odd', [{'payment_warnings': 'kein Feld'}, {'payment_warnings': 7}, {'payments_added': {'a': 1}}, {'payments_added': [None, 3]},
                                 {'bank_booked_in_app': 'x', 'bank_booked_in_app_rows': [None, 'x']}])
def test_a_changed_result_file_does_not_break_the_page(tmp_db, odd):
    _store({'file': 'DB1.FDB', **odd})
    assert 'Zuletzt gelesen' in PageMiscellaneous(tmp_db)
