# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Zahlungsziel, Zahlungshinweis und vorgewähltes Bankkonto einer Rechnung (``db/payment_terms.py``): die eine Stelle, die Maske, Umwandlung, PDF und E-Rechnung
fragen. Dazu, dass PDF und E-Rechnung denselben Text tragen. Alle Namen und Nummern sind erfundene Testwerte.
"""
import re

import pytest

import server.handlers as handlers
from db.payment_terms import (default_bank_account, new_invoice_payment, payment_days, payment_text, payment_text_templates, standard_payment_text)
from export.einvoice_model import DUE_DATE_OR_TERMS_GAP, build_einvoice, einvoice_gaps, gap_texts, SCOPE_EN16931
from tests.invoice_world import build_world, make_invoice, run_sql

IBAN, OTHER_IBAN = 'DE89370400440532013000', 'DE02200505501015871393'


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return build_world(tmp_db)


def account(account_id, number, is_cash=0):
    """Eine Zeile aus ``Accounts`` mit dem, was ``db.payment_terms`` liest."""
    return (account_id, 'Konto', 'Eigene Firma GmbH', number, 'TESTDE1X', 'Testbank AG', is_cash, 1800)


@pytest.mark.parametrize('days, part', [(-3, ' sofort '), (0, ' sofort '), (1, ' innerhalb von 1 Tag ab '), (2, ' innerhalb von 2 Tagen ab '), (30, ' innerhalb von 30 Tagen ab ')])
def test_the_standard_text_names_the_term(days, part):
    text = standard_payment_text(days)
    assert part in text and 'ohne jeden Abzug' in text and '{' not in text


def test_with_a_skonto_the_standard_text_names_neither_deduction_nor_term():
    text = standard_payment_text(30, skonto=True)
    assert 'Abzug' not in text and not re.search(r'\d', text)
    assert text in payment_text_templates().values()


@pytest.mark.parametrize('start, due, days', [
    ('2026-06-07', '2026-06-21', 14), ('2026-06-07', '2026-06-07', 0), ('2026-06-07', '2026-06-01', -6), ('2026-06-07 10:00:00', '2026-06-08', 1),
    ('2026-06-07', None, None), ('2026-06-07', '', None), (None, '2026-06-07', None), ('2026-06-07', 'bald', None), ('2026-06-07', '2026-02-30', None)])
def test_the_term_is_read_from_the_two_dates_or_not_at_all(start, due, days):
    assert payment_days(start, due) == days


@pytest.mark.parametrize('stored, gross, text', [
    ('Zahlbar sofort', 119, 'Zahlbar sofort'), ('', 119, ''), ('', -5, ''), ('Danke', -5, 'Danke'),
    (None, 119, standard_payment_text(30)), (None, 0, ''), (None, -119, ''), (None, None, standard_payment_text(30))])
def test_a_stored_text_stands_as_it_is_and_only_a_missing_one_is_filled(stored, gross, text):
    assert payment_text(stored, '2026-06-07', '2026-07-07', gross) == text


def test_without_a_due_date_the_text_names_the_default_term():
    assert payment_text(None, '2026-06-07', None, 119) == standard_payment_text(14) == standard_payment_text()


@pytest.mark.parametrize('accounts, chosen', [
    ([], None), ([(1, IBAN)], 1), ([(1, IBAN), (2, OTHER_IBAN)], None), ([(1, '1234567'), (2, IBAN)], 2), ([(1, None), (2, '')], None),
    ([(1, 'DE89 3704 0044 0532 0130 00')], 1), ([(1, 'DE8937040044')], None)])
def test_the_only_account_with_an_iban_is_chosen_never_one_of_several(accounts, chosen):
    found = default_bank_account([account(*row) for row in accounts])
    assert (found[0] if found else None) == chosen


def test_a_cash_box_is_never_the_bank_account_of_an_invoice():
    assert default_bank_account([account(1, IBAN, is_cash=1)]) is None
    assert default_bank_account([account(1, IBAN, is_cash=1), account(2, OTHER_IBAN)])[0] == 2


def test_the_payment_of_a_new_invoice_is_complete_and_consistent():
    payment = new_invoice_payment([account(7, IBAN)], '2026-12-25')
    assert payment == {'payment_due_date': '2027-01-08', 'payment_terms': standard_payment_text(14), 'bank_account_id': 7,
                       'bank_name': 'Testbank AG', 'bank_iban': IBAN, 'bank_bic': 'TESTDE1X'}
    without = new_invoice_payment([], '2026-12-25')
    assert without['bank_account_id'] is None and without['bank_iban'] == '' and without['payment_terms'] == standard_payment_text(14)


# ── PDF und E-Rechnung tragen denselben Text ─────────────────────────────────

def pdf_text(db, invoice_id):
    import io
    import pdfplumber
    from export.invoice_files import generate_invoice_documents
    path = generate_invoice_documents(db, invoice_id)['pdf_path']
    with open(path, 'rb') as handle, pdfplumber.open(io.BytesIO(handle.read())) as pdf:
        return ' '.join(' '.join((page.extract_text() or '').split()) for page in pdf.pages)


@pytest.mark.parametrize('stored, due, expected', [
    pytest.param(None, '2026-07-07', standard_payment_text(30), id='nicht-festgelegt'),
    pytest.param(None, None, standard_payment_text(14), id='auch-ohne-Fälligkeit'),
    pytest.param('Zahlbar bis zum Monatsende', '2026-07-07', 'Zahlbar bis zum Monatsende', id='eigener-Text'),
    pytest.param('', '2026-07-07', '', id='geleert')])
def test_the_pdf_and_the_e_invoice_carry_the_same_text(world, stored, due, expected):
    invoice_id = make_invoice(world, discountPercentage=None, discountDays=None)
    run_sql(world.db, 'UPDATE Invoices SET PaymentTerms = ?, PaymentDueDate = ? WHERE ID = ?', stored, due, invoice_id)

    model = build_einvoice(world.db, world.db.get_invoice_by_id(invoice_id), world.db.get_invoice_items(invoice_id))
    printed = pdf_text(world.db, invoice_id)

    assert model.payment_terms == expected
    assert expected in printed and ('überweisen' in printed) == ('überweisen' in expected)


def test_an_angle_bracket_in_the_text_is_printed_and_never_swallows_words(world):
    """Der Zahlungshinweis ist ein einfaches Textfeld: „Mail an <buero@example.com>“ ist Text. Auszeichnungen, die der Satz kennt, bleiben welche."""
    text = 'Fragen? Mail an <buero@example.com> oder <Telefon>. Ab 5 < 6 Tagen <b>fett</b> & gut. <Object> 7 angeben, <!wichtig> bis Monatsende.'
    invoice_id = make_invoice(world, discountPercentage=None, discountDays=None)
    run_sql(world.db, 'UPDATE Invoices SET PaymentTerms = ? WHERE ID = ?', text, invoice_id)

    printed = pdf_text(world.db, invoice_id)

    assert 'Mail an <buero@example.com> oder <Telefon>. Ab 5 < 6 Tagen fett & gut. <Object> 7 angeben, <!wichtig> bis Monatsende.' in printed
    assert build_einvoice(world.db, world.db.get_invoice_by_id(invoice_id), world.db.get_invoice_items(invoice_id)).payment_terms == text


def test_an_amount_to_pay_without_due_date_and_text_is_a_gap_of_the_e_invoice(world):
    invoice_id = make_invoice(world, discountPercentage=None, discountDays=None)

    def gaps():
        db = world.db
        return gap_texts(einvoice_gaps(build_einvoice(db, db.get_invoice_by_id(invoice_id), db.get_invoice_items(invoice_id))), SCOPE_EN16931)

    assert DUE_DATE_OR_TERMS_GAP not in gaps()
    run_sql(world.db, "UPDATE Invoices SET PaymentTerms = '' WHERE ID = ?", invoice_id)
    assert DUE_DATE_OR_TERMS_GAP not in gaps()                                 # die Fälligkeit genügt
    run_sql(world.db, 'UPDATE Invoices SET PaymentDueDate = NULL WHERE ID = ?', invoice_id)
    assert DUE_DATE_OR_TERMS_GAP in gaps()
    run_sql(world.db, 'UPDATE InvoiceItems SET TotalNet = -TotalNet, PricePerUnit = -PricePerUnit WHERE InvoiceId = ?', invoice_id)
    assert DUE_DATE_OR_TERMS_GAP not in gaps()                                 # eine Gutschrift hat nichts zu zahlen
