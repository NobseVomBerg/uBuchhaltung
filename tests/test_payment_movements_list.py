# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Bankbewegungen, die eine Rechnung zum Zuordnen anbietet: die mit genau dem offenen Betrag zuerst, dann die des Kunden, dann die jüngsten – und die Seite sagt, wenn es weitere gibt.

Alle Namen, Nummern und Beträge sind erfundene Testwerte.
"""
import re

import pytest

from server.pages_invoice import MOVEMENTS_ALL, MOVEMENTS_SHOWN, PageInvoice
from tests.dom_helpers import calls
from tests.http_client import get
from tests.test_invoice_storno import cancel, pay, sent, world                     # noqa: F401 – ``world`` ist eine Fixture

MORE = 'Es gibt weitere freie Bankbewegungen.'


def movements(w, sign, count=MOVEMENTS_SHOWN + 5):
    """Eine alte Bewegung über genau 50 € und ``count`` jüngere über andere Beträge, alle ohne Bezug zum Kunden."""
    old = w.db.insert_booking('2026-01-02', sign * 50, booking_type='bank', account_id=w.bank, recipient_client='Unbekannt')
    young = [w.db.insert_booking(f'2026-08-{1 + number % 28:02d}', sign * (100 + number), booking_type='bank', account_id=w.bank, recipient_client='Andere') for number in range(count)]
    return old, young


def offered(html):
    return [int(number) for number in re.findall(r'linkPayment\((\d+), this\)', ' '.join(calls(html)))]


def open_invoice(w, kind):
    """Eine Rechnung mit 50 € offen bzw. eine Stornorechnung mit 50 € Guthaben."""
    invoice = sent(w)
    pay(w, invoice, 69 if kind == 'Zahlung' else 50)
    return invoice if kind == 'Zahlung' else cancel(w, invoice, '2026-07-02').storno_id


KINDS = pytest.mark.parametrize('kind, sign', [('Zahlung', 1), ('Erstattung', -1)])


@KINDS
def test_the_movement_with_the_open_amount_comes_first_however_old_it_is(world, kind, sign):
    invoice = open_invoice(world, kind)
    old, young = movements(world, sign)
    html = PageInvoice(world.db, {}, invoice)
    assert offered(html)[0] == old and len(offered(html)) == MOVEMENTS_SHOWN and MORE in html
    assert f'<a href="/invoice/edit?id={invoice}&amp;movements=all#movements">Alle anzeigen</a>' in html and '<h4 id="movements">' in html
    everything = PageInvoice(world.db, {}, invoice, all_movements=True)
    assert sorted(offered(everything)) == sorted([old, *young]) and MORE not in everything


@KINDS
def test_then_those_of_the_customer_and_then_the_youngest(world, kind, sign):
    db, invoice = world.db, open_invoice(world, kind)
    add = lambda day, amount, **extra: db.insert_booking(day, sign * amount, booking_type='bank', account_id=world.bank, recipient_client='X', **extra)  # noqa: E731
    young, own, exact, own_exact, older = add('2026-08-05', 70), add('2026-01-05', 80, contact_id=world.cust), add('2026-01-04', 50), add('2026-01-03', 50, contact_id=world.cust), add('2026-08-04', 90)
    assert offered(PageInvoice(db, {}, invoice)) == [own_exact, exact, own, young, older]


@KINDS
def test_without_more_movements_the_page_says_nothing(world, kind, sign):
    invoice = open_invoice(world, kind)
    movements(world, sign, count=MOVEMENTS_SHOWN - 1)
    html = PageInvoice(world.db, {}, invoice)
    assert len(offered(html)) == MOVEMENTS_SHOWN and MORE not in html and 'movements=all' not in html


def test_even_the_long_list_ends_somewhere_and_says_so(world, monkeypatch):
    monkeypatch.setattr('server.pages_invoice.MOVEMENTS_ALL', MOVEMENTS_SHOWN + 2)
    invoice = open_invoice(world, 'Zahlung')
    movements(world, 1)
    html = PageInvoice(world.db, {}, invoice, all_movements=True)
    assert len(offered(html)) == MOVEMENTS_SHOWN + 2 and MORE in html and 'movements=all' not in html
    assert 'Kunde an der Bankbewegung eingetragen' in html and MOVEMENTS_ALL >= 500


def test_the_balance_of_a_customer_counts_every_free_payment(world):
    for number in range(MOVEMENTS_SHOWN + 100):
        world.db.insert_booking('2026-07-01', 1, booking_type='bank', account_id=world.bank, contact_id=world.cust)
    items = world.db.get_open_items_for_contact(world.cust)
    assert items['saldo'] == -(MOVEMENTS_SHOWN + 100) == -len(items['credits'])


def test_the_address_of_the_page_knows_the_long_list(server_port, auto_login, monkeypatch):
    from server import handlers
    from tests.invoice_world import build_world
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: auto_login.db)
    w = build_world(auto_login.db)
    invoice = open_invoice(w, 'Zahlung')
    old, young = movements(w, 1)
    for query, count in (('', MOVEMENTS_SHOWN), ('&movements=all', len(young) + 1), ('&movements=1', MOVEMENTS_SHOWN)):
        assert len(offered(get(server_port, f'/invoice/edit?id={invoice}{query}').text)) == count
