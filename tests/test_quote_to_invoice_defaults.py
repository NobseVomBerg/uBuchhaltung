# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Rechnung aus einem Angebot: Fälligkeit, Zahlungshinweis, Bankkonto und Leitweg-ID stehen nach der Umwandlung in der Datenbank – die Maske zeigt nichts, was
nicht gespeichert ist, und die Rechnung lässt sich ohne weiteres Speichern versenden. Alle Namen und Nummern sind erfundene Testwerte.
"""
import datetime

import pytest

import server.handlers as handlers
from db.payment_terms import standard_payment_text
from export.einvoice_model import build_einvoice, einvoice_gaps, gap_texts, SCOPE_EN16931
from server.pages_invoice import PageInvoice
from tests.dom_helpers import Dom
from tests.invoice_world import build_world, columns, query_rows, run_sql, set_invoice_status
from tests.test_mixed_tax_mask import item, make_doc

DAY = datetime.date(2026, 6, 10)
ROUTE = '04011000-1234512345-35'


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return build_world(tmp_db)


def one_account(world):
    run_sql(world.db, 'DELETE FROM Accounts WHERE ID = ?', world.bank2)


def convert(world, items=None, **over):
    quote_id = make_doc('quote', world, items or [item(1, 'Beratung', 100.0, 19)], mixed=False, **over)
    return world.db.convert_quote_to_invoice(quote_id, today=DAY)


def test_the_invoice_carries_due_date_text_and_the_only_bank_account(world):
    one_account(world)

    row = columns(world.db, convert(world))

    assert row['InvoiceDate'] == '2026-06-10' and row['PaymentDueDate'] == '2026-06-24'
    assert row['PaymentTerms'] == standard_payment_text(14)
    assert (row['BankAccountId'], row['BankName'], row['BankIBAN'], row['BankBIC']) == (world.bank, 'Testbank AG', 'DE89370400440532013000', 'TESTDE1X')


def test_with_several_accounts_none_is_guessed_and_the_page_says_so(world):
    invoice_id = convert(world)

    row = columns(world.db, invoice_id)
    assert row['BankAccountId'] is None and not row['BankIBAN']
    assert 'Es ist kein Bankkonto mit IBAN gewählt' in PageInvoice(world.db, {}, invoice_id)


@pytest.mark.parametrize('on_quote, on_customer, expected', [
    (None, None, None), (None, ROUTE, ROUTE), ('991-ABCDE-12', ROUTE, '991-ABCDE-12'), ('', ROUTE, ROUTE)])
def test_the_leitweg_id_comes_from_the_quote_else_from_the_customer(world, on_quote, on_customer, expected):
    run_sql(world.db, 'UPDATE CompanyDetails SET BuyerRouteID = ? WHERE ContactID = ?', on_customer, world.cust)
    quote_id = make_doc('quote', world, [item(1, 'Beratung', 100.0, 19)], mixed=False)
    run_sql(world.db, 'UPDATE Invoices SET BuyerRouteID = ? WHERE ID = ?', on_quote, quote_id)

    row = columns(world.db, world.db.convert_quote_to_invoice(quote_id, today=DAY))

    assert row['BuyerRouteID'] == row['BuyerReference'] == expected


def test_a_quote_over_nothing_to_pay_starts_like_any_new_invoice(world):
    """Leer hieße „kein Zahlungshinweis“ – und das bliebe es, wenn der Entwurf noch einen Preis bekommt."""
    assert columns(world.db, convert(world, [item(1, 'Kostenlose Erstberatung', 0, 19)]))['PaymentTerms'] == standard_payment_text(14)


def test_an_emptied_unit_stays_empty(world):
    invoice_id = convert(world, [{**item(1, 'Pauschale', 100.0, 19), 'unit': ''}, item(2, 'Beratung', 50.0, 19)])
    units = [row['Unit'] for row in query_rows(world.db, 'SELECT Unit FROM InvoiceItems WHERE InvoiceId = ? ORDER BY Position', invoice_id)]
    assert units == ['', 'Stk.']


def test_the_page_shows_what_is_stored_and_nothing_waits_for_a_save(world):
    one_account(world)
    invoice_id = convert(world)
    row = columns(world.db, invoice_id)

    html = PageInvoice(world.db, {}, invoice_id)

    dom = Dom(html)
    assert dom.one('input', id='payment_due_date')['value'] == row['PaymentDueDate'] and dom.one('input', id='payment_term_days')['value'] == '14'
    assert f">{row['PaymentTerms']}</textarea>" in html
    assert 'Noch nicht gespeichert' not in html
    assert 'Es ist kein Bankkonto' not in html


def test_sent_without_another_save_the_invoice_is_reminded_and_its_e_invoice_is_complete(world):
    one_account(world)
    invoice_id = convert(world)
    db = world.db

    assert gap_texts(einvoice_gaps(build_einvoice(db, db.get_invoice_by_id(invoice_id), db.get_invoice_items(invoice_id))), SCOPE_EN16931) == []
    code, answer = set_invoice_status(invoice_id, 'sent')
    assert code == 200 and answer['success'] is True, answer
    assert invoice_id in [row[0] for row in db.get_overdue_invoices()]                 # fällig am 24.06.2026
