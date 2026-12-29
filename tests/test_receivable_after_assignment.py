# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Forderung einer Rechnung gilt nach dem Zuordnen von Hand sofort als ausgeglichen.

Die Forderung („10000 an Wartekonto“, ein eigenständiger Satz) steht in der Liste der Buchungen mit dem Abzeichen „Forderung“, bis sie den
Status ``resolved`` trägt; dann blendet die Liste sie aus. Den Status setzt Stufe 7 des Auto-Abgleichs (``Database.link_bank_to_entries``) – und
nach einer Zuordnung über die Oberfläche ``Database.resolve_covered_receivables``: Die Sätze „… an Debitoren“ gleicher Beleg-Nr. unter
Bankbewegungen decken die SUMME aller eigenständigen Forderungszeilen der Nummer (``matching.receivables_covered``), dann gehen alle noch
offenen Zeilen gemeinsam auf ``resolved``; sonst geschieht nichts. ``assign_invoice_payment``, ``assign_storno_refund`` und
``link_booking_to_invoice_capped`` schreiben den Status nicht.

Aufgerufen wird der Schritt (``handlers.resolve_receivable_after_assignment``, jede Ausnahme bleibt im Server-Log) nach einer erfolgreichen
Zuordnung an drei Stellen: ``handle_link_invoice_payment`` (Zahlung und Erstattung einer Stornorechnung), dem Speichern einer Bankbewegung
in der Buchungsmaske mit gewählter Rechnung und einem ausgeführten Neuaufbau der Zuordnung. Eine abgelehnte Zuordnung ruft ihn nicht auf.

Alle Namen, Nummern und Beträge sind erfundene Testwerte; ein „heute“ steht nie da (Stichtage sind feste Tage).
"""
import json
from decimal import Decimal

import pytest

import server.handlers as handlers
from db import Database
from tests.shortcuts import link_payment
from tests.test_receivable_resolution import NUMBER, _invoice, _mixed, _pay, _raw, _receivable, _status, _write
from tests.test_receivable_row import (DOCNR, RECEIVABLE_BADGE, _badges, _bank_account, _paid, _sent_invoice, _table,
                                       storno_today)


# ── Hilfen ───────────────────────────────────────────────────────────────────

@pytest.fixture
def db(tmp_db, monkeypatch):
    """Die Datenbank, auf die auch die Handler zugreifen (sie öffnen ``Database()`` selbst)."""
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return tmp_db


@pytest.fixture
def acct(db):
    return _bank_account(db)


def _listed(db, number):
    """Die Zeilen der Buchungsliste, die als Forderung der Rechnung ``number`` gelten (Abzeichen „Forderung“, Beleg-Nr.)."""
    return [row for row in _table(db).data_rows()
            if RECEIVABLE_BADGE in _badges(row) and number in row.cells[DOCNR].text]


def _bank(db, account, amount, day='2026-03-20'):
    return db.insert_booking(day, Decimal(amount), account_id=account, booking_type='bank', recipient_client='Käufer AG')


def _link(invoice_id, booking_id, amount=None):
    """Die Route ``/invoice/link-payment`` (JSON) – Returns ``(Status, Text)``."""
    data = {'invoice_id': invoice_id, 'transaction_id': booking_id}
    if amount is not None:
        data['amount_paid'] = amount
    return handlers.handle_link_invoice_payment(json.dumps(data).encode())


def _spy(monkeypatch):
    """Zählt die Aufrufe von ``Database.resolve_covered_receivables`` (und ruft das Original)."""
    calls = []
    original = Database.resolve_covered_receivables

    def counting(self, invoice_id):
        calls.append(invoice_id)
        return original(self, invoice_id)

    monkeypatch.setattr(Database, 'resolve_covered_receivables', counting)
    return calls


def _receivable_states(db):
    """Alle eigenständigen Forderungszeilen („10000 an …“ ohne Bankbewegung) als ``{(Beleg-Nr., Betrag): Status}``."""
    debtors = db.get_coa_id_by_account_number(10000)
    return {(number, amount): status for number, amount, status in _raw(
        db, "SELECT DocumentNumber, Amount, Status FROM Bookings WHERE BookingType = 'entry' AND ParentBooking_ID IS NULL "
            'AND COA_ID = ? ORDER BY ID', debtors)}


# ── A. Database.resolve_covered_receivables ──────────────────────────────────

def test_a_full_payment_resolves_the_receivable_and_a_second_call_changes_nothing(db, acct):
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    _paid(db, invoice, acct, '119.00')
    assert _status(db, receivable) is None and len(_listed(db, 'R26-0001')) == 1      # die Zuordnung selbst löst nicht auf

    assert db.resolve_covered_receivables(invoice) == 1

    assert _status(db, receivable) == 'resolved'
    assert _listed(db, 'R26-0001') == []
    assert db.resolve_covered_receivables(invoice) == 0
    assert _status(db, receivable) == 'resolved'


def test_a_part_payment_resolves_nothing_and_the_receivable_stays_listed(db, acct):
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    _paid(db, invoice, acct, '50.00')

    assert db.resolve_covered_receivables(invoice) == 0

    assert _status(db, receivable) is None
    assert len(_listed(db, 'R26-0001')) == 1


def test_two_part_payments_resolve_the_receivable_with_the_second(db, acct):
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    _paid(db, invoice, acct, '60.00')
    assert db.resolve_covered_receivables(invoice) == 0
    assert _status(db, receivable) is None

    _paid(db, invoice, acct, '59.00', day='2026-03-21')

    assert db.resolve_covered_receivables(invoice) == 1
    assert _status(db, receivable) == 'resolved'
    assert _listed(db, 'R26-0001') == []


def test_an_invoice_without_a_receivable_row_resolves_nothing(db):
    invoice = _invoice(db, 'R-OHNE', 119.00)                                          # versendet, aber keine Forderung gebucht

    assert db.resolve_covered_receivables(invoice) == 0
    assert _raw(db, "SELECT COUNT(*) FROM Bookings WHERE Status = 'resolved'") == [(0,)]


def test_an_unknown_invoice_id_resolves_nothing_and_raises_nothing(db):
    _sent_invoice(db, 'R26-0001')

    assert db.resolve_covered_receivables(999999) == 0
    assert db.resolve_covered_receivables(None) == 0
    assert _raw(db, "SELECT COUNT(*) FROM Bookings WHERE Status = 'resolved'") == [(0,)]


def test_several_receivable_rows_of_one_number_resolve_together_once_the_sum_is_covered(db, acct):
    invoice, big, small = _mixed(db, acct)                                            # 119,00 € + 53,50 €
    _pay(db, invoice, acct, 60.00)

    assert db.resolve_covered_receivables(invoice) == 0                               # für sich wäre die kleinere gedeckt
    assert (_status(db, big), _status(db, small)) == (None, None)

    _pay(db, invoice, acct, 112.50, date='2026-02-02')                                # 60,00 + 112,50 = 172,50

    assert db.resolve_covered_receivables(invoice) == 2                               # gezählt werden die Zeilen
    assert (_status(db, big), _status(db, small)) == ('resolved', 'resolved')
    assert db.resolve_covered_receivables(invoice) == 0


@pytest.mark.parametrize('paid, resolved', [('119.00', 1), ('50.00', 0)], ids=['full', 'part'])
def test_the_step_resolves_the_same_rows_as_stage_7_of_the_matching(db, acct, tmp_path, paid, resolved):
    first_invoice, first = _sent_invoice(db, 'R26-0001')
    _paid(db, first_invoice, acct, paid)
    other = Database(db_name=str(tmp_path / 'zweite.db'))
    other_account = _bank_account(other)
    second_invoice, second = _sent_invoice(other, 'R26-0001')
    _paid(other, second_invoice, other_account, paid)

    assert db.resolve_covered_receivables(first_invoice) == resolved
    assert other.link_bank_to_entries()['resolved'] == resolved

    assert _receivable_states(db) == _receivable_states(other)
    assert _status(db, first) == _status(other, second) == ('resolved' if resolved else None)


def test_an_unreadable_amount_on_the_receivable_resolves_nothing_and_raises_nothing(db, acct):
    invoice = _invoice(db, NUMBER, 119.00)
    row = _receivable(db, NUMBER, 119.00)
    _pay(db, invoice, acct, 119.00)
    _write(db, "UPDATE Bookings SET Amount = 'kein Betrag' WHERE ID = ?", row)

    assert db.resolve_covered_receivables(invoice) == 0

    assert _status(db, row) is None


# ── B. Über die Oberfläche ───────────────────────────────────────────────────

def test_the_route_resolves_the_receivable_after_a_full_payment(db, acct):
    invoice, receivable = _sent_invoice(db, 'R26-0001')

    assert _link(invoice, _bank(db, acct, '119.00')) == (200, f'/invoice/view?id={invoice}')

    assert _status(db, receivable) == 'resolved'
    assert _listed(db, 'R26-0001') == []


def test_the_route_leaves_the_receivable_open_after_a_part_payment(db, acct):
    invoice, receivable = _sent_invoice(db, 'R26-0001')

    assert _link(invoice, _bank(db, acct, '50.00')) == (200, f'/invoice/view?id={invoice}')

    assert _status(db, receivable) is None
    assert len(_listed(db, 'R26-0001')) == 1


def test_the_payment_form_resolves_the_receivable(db, acct):
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    post = {'transaction_id': ['0'], 'date': ['2026-03-20'], 'amount': ['119.00'], 'invoice_id': [str(invoice)],
            'account': [str(acct)]}

    assert handlers.handle_add_transaction(db, post) == (303, f'/invoice/edit?id={invoice}')

    assert _status(db, receivable) == 'resolved'
    assert _listed(db, 'R26-0001') == []


def test_removing_the_payment_opens_the_receivable_again(db, acct):
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    assert _link(invoice, _bank(db, acct, '119.00'))[0] == 200
    assert _status(db, receivable) == 'resolved' and _listed(db, 'R26-0001') == []
    payment_id = db.get_invoice_payments(invoice)[0][0]

    status, _ = handlers.handle_delete_invoice_payment(('{"payment_id": %d}' % payment_id).encode())

    assert status == 200
    assert _status(db, receivable) is None
    assert len(_listed(db, 'R26-0001')) == 1


def _paid_cancelled_and_refunded(db, account, route):
    """Rechnung über 119,00 € versendet, voll bezahlt, storniert, die Erstattung zugeordnet – über die Route (``route``) oder die Datenbank
    (ohne den Schritt). Returns ``(Rechnung, Stornorechnung, Antwort der Erstattung)``."""
    invoice, _receivable_id = _sent_invoice(db, 'R26-0001', day='2026-04-01')
    payment = _bank(db, account, '119.00', day='2026-04-05')
    if route:
        assert _link(invoice, payment) == (200, f'/invoice/view?id={invoice}')
    else:
        assert handlers.link_booking_to_invoice_capped(db, invoice, payment) == (True, None)
    storno = db.cancel_invoice(invoice, '2026-04-10', 'tester', today=storno_today())
    assert storno.ok and storno.counter_booked, storno.message
    outgoing = db.insert_booking('2026-04-12', Decimal('-119.00'), account_id=account, booking_type='bank', recipient_client='Käufer AG')
    if route:
        answer = _link(storno.storno_id, outgoing)
    else:
        refund = db.assign_storno_refund(storno.storno_id, outgoing, None)
        assert refund.ok, refund.message
        answer = None
    return invoice, storno.storno_id, answer


def test_a_refund_of_a_credit_note_through_the_route_resolves_the_rows_the_matching_resolves(db, acct, tmp_path):
    invoice, storno, answer = _paid_cancelled_and_refunded(db, acct, route=True)
    assert answer == (200, f'/invoice/view?id={storno}')
    after_route = _receivable_states(db)
    assert len(after_route) == 2                                                      # die Forderung und die Gegenbuchung des Stornos
    assert after_route[('R26-0001', 1190000)] == 'resolved'                           # die bezahlte Forderung: schon durch die Route

    other = Database(db_name=str(tmp_path / 'zweite.db'))
    _paid_cancelled_and_refunded(other, _bank_account(other), route=False)
    other.link_bank_to_entries()

    assert after_route == _receivable_states(other)


def test_a_rebuild_that_is_executed_resolves_the_receivable(db, acct):
    """Eine Zuordnung des alten Verknüpfungswegs hat nur die Zeile, keine Buchungssätze: Der Neuaufbau legt sie an, danach deckt die Zahlung
    die Forderung."""
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    link_payment(db, invoice, _bank(db, acct, '119.00'), 119.00)
    assert _status(db, receivable) is None

    status, text = handlers.handle_invoice_rebuild_payments(db, json.dumps({'invoiceId': invoice}).encode())
    plan = json.loads(text)
    assert (status, plan['success'], plan['executed']) == (200, True, False)
    assert _status(db, receivable) is None                                            # der Probelauf ändert nichts

    status, text = handlers.handle_invoice_rebuild_payments(
        db, json.dumps({'invoiceId': invoice, 'execute': True, 'check': plan['plan']['check']}).encode())
    result = json.loads(text)

    assert (status, result['success'], result['executed']) == (200, True, True)
    assert _status(db, receivable) == 'resolved'
    assert _listed(db, 'R26-0001') == []


def test_a_rebuild_that_has_nothing_to_do_does_not_call_the_step(db, acct, monkeypatch):
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    assert _link(invoice, _bank(db, acct, '119.00'))[0] == 200
    plan = json.loads(handlers.handle_invoice_rebuild_payments(db, json.dumps({'invoiceId': invoice}).encode())[1])
    _write(db, 'UPDATE Bookings SET Status = NULL WHERE ID = ?', receivable)
    calls = _spy(monkeypatch)

    status, text = handlers.handle_invoice_rebuild_payments(
        db, json.dumps({'invoiceId': invoice, 'execute': True, 'check': plan['plan']['check']}).encode())

    assert status == 200 and json.loads(text)['executed'] is False
    assert calls == [] and _status(db, receivable) is None

def test_a_dry_run_of_the_rebuild_does_not_touch_the_status(db, acct):
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    assert _link(invoice, _bank(db, acct, '50.00'))[0] == 200                         # Teilzahlung: offen
    assert _status(db, receivable) is None

    status, text = handlers.handle_invoice_rebuild_payments(db, json.dumps({'invoiceId': invoice}).encode())

    assert (status, json.loads(text)['executed']) == (200, False)
    assert _status(db, receivable) is None


def test_a_failing_step_neither_undoes_the_assignment_nor_changes_the_answer(db, acct, monkeypatch, capsys):
    invoice, receivable = _sent_invoice(db, 'R26-0001')

    def boom(self, invoice_id):
        raise RuntimeError('geheim')

    monkeypatch.setattr(Database, 'resolve_covered_receivables', boom)

    status, text = _link(invoice, _bank(db, acct, '119.00'))

    assert (status, text) == (200, f'/invoice/view?id={invoice}')
    assert 'geheim' not in text
    assert len(db.get_invoice_payments(invoice)) == 1                                 # die Zuordnung bleibt gespeichert
    assert _status(db, receivable) is None


def test_a_refused_assignment_does_not_call_the_step(db, acct, monkeypatch):
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    bank = _bank(db, acct, '119.00')
    assert _link(invoice, bank, 50.00)[0] == 200                                      # eine Teilzahlung ist zugeordnet
    calls = _spy(monkeypatch)

    status, _ = _link(invoice, bank, 50.00)                                           # dieselbe Bewegung noch einmal

    assert status == 400
    assert calls == []
    assert _status(db, receivable) is None


@pytest.mark.parametrize('amount', [0, -5.00], ids=['zero', 'negative'])
def test_an_assignment_with_an_unusable_amount_does_not_call_the_step(db, acct, monkeypatch, amount):
    invoice, receivable = _sent_invoice(db, 'R26-0001')
    calls = _spy(monkeypatch)

    status, _ = _link(invoice, _bank(db, acct, '119.00'), amount)

    assert status == 400
    assert calls == []
    assert _status(db, receivable) is None
    assert db.get_invoice_payments(invoice) == []


def test_an_assignment_that_succeeds_calls_the_step_once_with_the_invoice(db, acct, monkeypatch):
    invoice, _receivable_id = _sent_invoice(db, 'R26-0001')
    calls = _spy(monkeypatch)

    assert _link(invoice, _bank(db, acct, '50.00'))[0] == 200

    assert calls == [invoice]
