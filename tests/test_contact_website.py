# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Webseite eines Kontakts (2.15.0): im Formular unter der E-Mail, als Momentaufnahme am Beleg, im Fuß von Rechnung und Angebot.

Anlass: Im Fuß der Rechnungen fehlte die Webseite der eigenen Firma, und das Formular hatte kein Feld dafür. Jetzt gilt:

* Das Formular führt unter „Kontakt & Sonstiges“ das Feld „Webseite“ direkt unter der E-Mail – beim Anlegen wie beim Ändern, maskiert.
  Gespeichert wird der Text ohne Leerraum am Rand; leer oder nur Leerraum = NULL. Ein Ändern ohne das Feld lässt die gespeicherte stehen.
* Ein Beleg übernimmt die Webseite der eigenen Firma beim Speichern als Momentaufnahme (``Invoices.SellerWebsite``) wie E-Mail und Telefon:
  Eine gesperrte Rechnung holt sie nie neu – auch nicht beim Berichtigen, das ihr Dokument neu erzeugt. Angebot, Umwandlung und Storno
  tragen sie weiter.
* Der Fuß des PDF nennt sie unter der E-Mail („Web:“). Kontakt- und Bankspalte stehen bündig: Bezeichnungen links, Werte untereinander.
  Eine zu lange Webadresse wird gekürzt, statt in die Bankverbindung zu laufen. Die Vorschau der Maske zeigt die Webseite ebenso.

Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import datetime
import io
import json
import re
from types import SimpleNamespace
from urllib.parse import unquote

import pdfplumber
import pytest

import userctx
from export import pdf_document
from export.pdf_invoice import generate_invoice_pdf
from export.pdf_quote import generate_quote_pdf
from server import handlers
from server.pages_contacts import PageContactEdit, PageContactNew
from server.pages_invoice import PageInvoice
from tests.document_helpers import add_contacts, add_document
from tests.invoice_world import build_world, force_status, make_invoice, save_open, set_invoice_status

USER = 'anna'
SITE = 'www.eigene-firma.example'
PAYLOAD = '"><img src=x onerror=alert(1)>'
BANK = {'bank_name': 'Testbank Musterstadt', 'bank_iban': 'DE89370400440532013000', 'bank_bic': 'TESTDEFFXXX'}
STORNO_TODAY = datetime.date(2026, 11, 21)
EMAIL_ROW = '<tr><td>E-Mail:</td> <td><input type="email" name="email" value="{email}"></td></tr>'
WEBSITE_ROW = '<tr><td>Webseite:</td> <td><input type="text" name="website" value="{website}" inputmode="url" maxlength="200"></td></tr>'
TOO_LONG = 'Die Webseite darf höchstens 200 Zeichen lang sein.'
CONTACT_COLUMN = [('Tel:', '030 1234567'), ('E-Mail:', 'info@example.com'), ('USt-IdNr.:', 'DE123456789')]     # die eigene Firma aus ``add_contacts``


@pytest.fixture
def world(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    userctx.set_user(USER)
    own, customer = add_contacts(tmp_db)
    return SimpleNamespace(db=tmp_db, own=own, customer=customer)


@pytest.fixture
def books(tmp_db, monkeypatch):
    """Wie die Oberfläche speichert: Rechnungen und Angebote über die Handler (``tests.invoice_world``)."""
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    userctx.set_user(USER)
    tmp_db.insert_number_range('quote', 2026, 'A', current_number=0)
    return build_world(tmp_db)


def _flat(page_html):
    return ' '.join(page_html.split())


def _website(db, contact_id):
    return db.get_contact_by_id(contact_id)[35]


def _set_website(db, contact_id, value):
    with db._get_connection() as connection:
        connection.execute('UPDATE Contacts SET Website = ? WHERE ID = ?', (value, contact_id))


def _stamp(db, document_id):
    with db._get_connection() as connection:
        return connection.execute('SELECT SellerWebsite FROM Invoices WHERE ID = ?', (document_id,)).fetchone()[0]


def _company_form(**fields):
    form = {'entity_type': 'company', 'company_name': 'Probe GmbH', 'display_name': 'Probe GmbH', 'type_keys': 'customer',
            'email': 'probe@example.com'}
    form.update(fields)
    return {key: [value] for key, value in form.items() if value is not None}


def _contact_id(db, name):
    return next(row[0] for row in db.fetch_contacts() if row[3] == name)


def _update(db, contact_id, **fields):
    return handlers.handle_update_contact(db, _company_form(contact_id=str(contact_id), **fields))


def _text(pdf):
    with pdfplumber.open(io.BytesIO(pdf)) as opened:
        return ' '.join(' '.join((page.extract_text() or '').split()) for page in opened.pages)


def _words(pdf):
    with pdfplumber.open(io.BytesIO(pdf)) as opened:
        return [word for page in opened.pages for word in page.extract_words()]


def _document(w, document, **over):
    if document == 'invoice':
        return generate_invoice_pdf(w.db, add_document(w.db, '26R001', own_id=w.own, customer_id=w.customer, **over))[0]
    return generate_quote_pdf(w.db, add_document(w.db, '26A001', 'quote', own_id=w.own, customer_id=w.customer, **over))[0]


def _footer(w, monkeypatch, document, **over):
    """Die drei Spalten des Fußes (Anschrift, Kontakt, Bank), wie das PDF sie bekommt, und das PDF."""
    seen = []

    class Recording(pdf_document.PageFlow):
        def __init__(self, columns, *args, **kwargs):
            seen.append([list(column) for column in columns])
            super().__init__(columns, *args, **kwargs)

    monkeypatch.setattr(pdf_document, 'PageFlow', Recording)
    pdf = _document(w, document, **over)
    (columns,) = seen
    return columns, pdf


# ── a) Formular ──────────────────────────────────────────────────────────────

def test_a_the_form_offers_the_website_directly_under_the_email(world):
    _set_website(world.db, world.own, SITE)
    page = _flat(PageContactEdit(world.db, world.own))
    assert EMAIL_ROW.format(email='info@example.com') + ' ' + WEBSITE_ROW.format(website=SITE) in page


def test_a_a_new_contact_gets_an_empty_website_field_under_the_email(world):
    page = _flat(PageContactNew(world.db))
    assert EMAIL_ROW.format(email='') + ' ' + WEBSITE_ROW.format(website='') in page


def test_a_the_website_is_escaped_in_the_form(world):
    _set_website(world.db, world.own, PAYLOAD)
    page = PageContactEdit(world.db, world.own)
    assert PAYLOAD not in page and 'value="&quot;&gt;&lt;img src=x onerror=alert(1)&gt;" inputmode="url"' in page


# ── b) Speichern am Kontakt ──────────────────────────────────────────────────

def test_b_a_new_contact_stores_its_website_without_surrounding_space(world):
    status, _location = handlers.handle_add_contact(world.db, _company_form(website='  www.probe.example  '))
    assert status == 303
    assert _website(world.db, _contact_id(world.db, 'Probe GmbH')) == 'www.probe.example'


@pytest.mark.parametrize('value', ['', '   ', None], ids=['leer', 'leerraum', 'ohne-feld'])
def test_b_a_new_contact_without_a_website_stores_null(world, value):
    status, _location = handlers.handle_add_contact(world.db, _company_form(website=value))
    assert status == 303 and _website(world.db, _contact_id(world.db, 'Probe GmbH')) is None


def test_b_changing_sets_and_clears_the_website(world):
    handlers.handle_add_contact(world.db, _company_form())
    contact = _contact_id(world.db, 'Probe GmbH')

    assert _update(world.db, contact, website=' www.probe.example ')[0] == 303
    assert _website(world.db, contact) == 'www.probe.example'
    assert _update(world.db, contact, website='   ')[0] == 303
    assert _website(world.db, contact) is None


def test_b_changing_without_the_field_keeps_the_stored_website(world):
    handlers.handle_add_contact(world.db, _company_form(website='www.probe.example'))
    contact = _contact_id(world.db, 'Probe GmbH')

    assert _update(world.db, contact, email='neu@example.com')[0] == 303                 # das Formular schickt kein ``website``

    row = world.db.get_contact_by_id(contact)
    assert row[9] == 'neu@example.com' and row[35] == 'www.probe.example'


def test_b_a_website_longer_than_200_characters_is_refused_and_nothing_is_saved(world):
    long_site = 'www.' + 'a' * 194 + '.example'                                         # 206 Zeichen
    status, location = handlers.handle_add_contact(world.db, _company_form(website=long_site))
    assert status == 303 and TOO_LONG in unquote(location)
    assert not any(row[3] == 'Probe GmbH' for row in world.db.fetch_contacts())
    handlers.handle_add_contact(world.db, _company_form(website='www.probe.example'))
    contact = _contact_id(world.db, 'Probe GmbH')

    status, location = _update(world.db, contact, website=long_site, email='neu@example.com')

    assert status == 303 and TOO_LONG in unquote(location)
    assert world.db.get_contact_by_id(contact)[9] == 'probe@example.com' and _website(world.db, contact) == 'www.probe.example'
    assert _update(world.db, contact, website='w' * 200)[0] == 303 and _website(world.db, contact) == 'w' * 200     # genau 200 geht


def test_b_the_database_layer_keeps_the_website_when_asked_without_it(world):
    _set_website(world.db, world.own, SITE)
    own = world.db.get_contact_by_id(world.own)
    world.db.update_contact(world.own, contact_type='own', entity_type='company', display_name=own[3], company_name=own[4],
                            email='neu@example.com')
    assert _website(world.db, world.own) == SITE


# ── c) Momentaufnahme am Beleg ───────────────────────────────────────────────

def test_c_a_new_invoice_takes_the_website_of_its_own_company(books):
    _set_website(books.db, books.own, f' {SITE} ')
    invoice = make_invoice(books, number='26R100')
    plain = make_invoice(books, number='26R101', ownCompanyId=books.own2)                 # die zweite eigene Firma hat keine
    assert _stamp(books.db, invoice) == SITE and _stamp(books.db, plain) is None


def test_c_a_draft_takes_a_changed_website_when_it_is_saved_again(books):
    _set_website(books.db, books.own, 'www.alt.example')
    invoice = make_invoice(books, number='26R100')
    _set_website(books.db, books.own, 'www.neu.example')

    assert json.loads(handlers.handle_invoice_save(json.dumps(
        {**_draft_payload(books), 'invoiceId': invoice}).encode()))['success'] is True

    assert _stamp(books.db, invoice) == 'www.neu.example'


def _draft_payload(books):
    from tests.invoice_world import make_payload
    return make_payload(books, invoiceNumber='26R100')


def test_c_a_sent_invoice_keeps_its_website_also_when_it_is_corrected(books):
    """Das Berichtigen erzeugt das Dokument einer versendeten Rechnung neu – die Webseite darin bleibt die der Momentaufnahme."""
    _set_website(books.db, books.own, 'www.alt.example')
    invoice = make_invoice(books, number='26R100')
    code, body = set_invoice_status(invoice, 'sent')
    assert code == 200 and 'warning' not in body, body
    _set_website(books.db, books.own, 'www.neu.example')

    answer = save_open(books, invoice, paymentTerms='Zahlbar sofort')

    assert answer['success'] is True and answer.get('documentVersion') == 2, answer
    assert _stamp(books.db, invoice) == 'www.alt.example'
    text = _text(generate_invoice_pdf(books.db, invoice)[0])
    assert 'Web: www.alt.example' in text and 'neu.example' not in text


def test_c_quote_conversion_and_storno_carry_the_website_on(books):
    _set_website(books.db, books.own, SITE)
    answer = json.loads(handlers.handle_quote_save(json.dumps({
        'quoteNumber': '26A100', 'quoteDate': '2026-06-07', 'customerId': books.cust, 'ownCompanyId': books.own,
        'validUntil': '2026-07-07', 'taxRate': 0.19, 'status': 'draft',
        'items': [{'position': 1, 'quantity': 1, 'unit': 'C62', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19}]}).encode()))
    assert answer['success'] is True, answer
    quote = answer['quote_id']
    assert _stamp(books.db, quote) == SITE
    _set_website(books.db, books.own, 'www.neu.example')                                   # später geändert: Die Belege bleiben, wie gespeichert

    force_status(books.db, quote, 'accepted')
    converted = books.db.convert_quote_to_invoice(quote, today=datetime.date(2026, 6, 8))
    assert _stamp(books.db, converted) == SITE

    invoice = make_invoice(books, number='26R100')                                        # trägt schon die neue
    code, body = set_invoice_status(invoice, 'sent')
    assert code == 200, body
    books.db.cancel_invoice(invoice, '2026-06-20', USER, today=STORNO_TODAY)
    with books.db._get_connection() as connection:
        (storno,) = connection.execute('SELECT ID FROM Invoices WHERE CancelsInvoiceId = ?', (invoice,)).fetchone()
    assert _stamp(books.db, invoice) == _stamp(books.db, storno) == 'www.neu.example'


# ── d) Fuß des PDF ───────────────────────────────────────────────────────────

@pytest.mark.parametrize('document', ['invoice', 'quote'])
def test_d_the_footer_prints_the_website_under_the_email(world, monkeypatch, document):
    columns, pdf = _footer(world, monkeypatch, document, seller_website=SITE)
    assert columns[1] == [*CONTACT_COLUMN[:2], ('Web:', SITE, True), CONTACT_COLUMN[2]]
    assert f'Web: {SITE}' in _text(pdf)


@pytest.mark.parametrize('stored', [None, '', '   '], ids=['null', 'leer', 'leerraum'])
@pytest.mark.parametrize('document', ['invoice', 'quote'])
def test_d_without_a_website_the_footer_has_no_web_line(world, monkeypatch, document, stored):
    _set_website(world.db, world.own, SITE)                                               # der Kontakt hat eine, der Beleg nicht
    columns, pdf = _footer(world, monkeypatch, document, seller_website=stored)
    assert columns[1] == CONTACT_COLUMN and 'Web:' not in _text(pdf)


@pytest.mark.parametrize('document', ['invoice', 'quote'])
def test_d_a_later_change_of_the_contact_does_not_change_the_document(world, document):
    _set_website(world.db, world.customer, 'www.kunde.example')
    _set_website(world.db, world.own, 'www.neu.example')
    text = _text(_document(world, document, seller_website='https://www.alt.example/(start)'))
    assert 'Web: https://www.alt.example/(start)' in text
    assert 'neu.example' not in text and 'kunde.example' not in text


def _x(words, text):
    return next(word['x0'] for word in words if word['text'] == text)


def test_d_labels_and_values_of_contact_and_bank_stand_flush(world):
    words = _words(_document(world, 'invoice', seller_website=SITE, **BANK))
    labels = [_x(words, text) for text in ('Tel:', 'E-Mail:', 'Web:', 'USt-IdNr.:')]
    values = [_x(words, text) for text in ('030', 'info@example.com', SITE, 'DE123456789')]
    assert max(labels) - min(labels) < 0.5 and max(values) - min(values) < 0.5             # je eine Kante für Bezeichnungen und Werte
    bank_labels = [_x(words, text) for text in ('Bank:', 'IBAN:', 'BIC:')]
    bank_values = [_x(words, text) for text in ('Testbank', BANK['bank_iban'], BANK['bank_bic'])]
    assert max(bank_labels) - min(bank_labels) < 0.5 and max(bank_values) - min(bank_values) < 0.5
    assert abs(_x(words, 'Bankverbindung') - min(bank_labels)) < 0.5                       # die Überschrift steht über den Bezeichnungen
    assert min(values) > max(word['x1'] for word in words if word['text'] == 'USt-IdNr.:')
    assert min(bank_values) > max(word['x1'] for word in words if word['text'] == 'IBAN:')


def test_d_a_long_website_is_shortened_before_the_bank_details(world):
    site = 'https://www.eine-sehr-lange-webadresse-mit-unterseite.example/kontakt/'
    words = _words(_document(world, 'invoice', seller_website=site, **BANK))
    shown = next(word for word in words if word['text'].startswith('www.eine-sehr-lange'))
    assert shown['text'].endswith('…') and shown['x1'] < _x(words, 'Bankverbindung') - 4


@pytest.mark.parametrize('value', ['www.kurz.example', 'https://www.kurz.example/'])
def test_d_a_link_that_fits_stays_as_stored(value):
    assert pdf_document.shorten_link(value, 200) == value


@pytest.mark.parametrize('value', ['https://www.mittel-lange-adresse.example/', 'HTTP://www.mittel-lange-adresse.example//'])
def test_d_a_link_is_shortened_only_as_far_as_needed(value):
    short = 'www.mittel-lange-adresse.example'
    width = pdf_document.text_width(short, 8) + 1                                       # die Kurzform passt, die gespeicherte nicht
    assert pdf_document.text_width(value, 8) > width and pdf_document.shorten_link(value, width) == short


def test_d_a_very_long_link_costs_only_a_few_measurements(monkeypatch):
    """Halbierend gesucht: Auch 20.000 Zeichen (nur über die SQL-Konsole möglich) kosten nur eine Handvoll Messungen."""
    calls, real = [], pdf_document.text_width
    monkeypatch.setattr(pdf_document, 'text_width', lambda s, size, font='/F1': calls.append(1) or real(s, size, font))
    short = pdf_document.shorten_link('https://' + 'a' * 20_000, 150)
    assert short.endswith('…') and real(short, 8) <= 150 and real(short[:-1] + 'a…', 8) > 150
    assert len(calls) < 40


@pytest.mark.parametrize('company, contact_x', [
    ('Eigene Firma GmbH', 195),                                                         # kurz: die Kontaktspalte steht bei 195
    ('Mustermann Haustechnik GmbH & Co. KG', None),                                     # braucht mehr: die Kontaktspalte rückt dahinter
    ('Mustermann Haustechnik und Sanitärbedarf GmbH & Co. KG', 235),                    # noch breiter: höchstens bis zur alten Stelle
], ids=['kurz', 'lang', 'sehr-lang'])
def test_d_the_contact_column_moves_right_only_as_far_as_the_address_needs(company, contact_x):
    xs = pdf_document.footer_columns_x([[company, 'Hauptstr. 1', '10115 Berlin'], [('Tel:', '030 1234567')], [('IBAN:', 'DE00')]])
    needed = 50 + pdf_document.text_width(company, 8) + 8
    assert xs[0] == 50 and xs[2] == 410
    assert xs[1] == (needed if contact_x is None else contact_x) and (contact_x is not None or 195 < needed < 235)


def test_d_a_long_company_name_does_not_run_into_the_contact_column(world):
    company = 'Mustermann Haustechnik GmbH & Co. KG'
    words = _words(_document(world, 'invoice', seller_company=company, seller_website=SITE))
    tel = _x(words, 'Tel:')
    company_end = max(word['x1'] for word in words if word['top'] > 760 and word['x0'] < tel - 4)
    assert 195 < tel < 235 and company_end < tel - 4


def test_d_a_link_that_still_does_not_fit_ends_with_an_ellipsis_inside_the_width():
    short = pdf_document.shorten_link('https://www.sehr-lange-adresse.example/unterseite/noch-tiefer', 80)
    assert short.endswith('…') and short.startswith('www.sehr-lange') and pdf_document.text_width(short, 8) <= 80


# ── e) Vorschau der Maske ────────────────────────────────────────────────────

def _preview_contact(page_html):
    return _flat(re.search(r'<div id="footer_company_contact">(.*?)</div>', page_html, re.S).group(1))


def test_e_the_preview_shows_the_website_under_the_email(world):
    _set_website(world.db, world.own, PAYLOAD)
    page = PageInvoice(world.db)
    shown = _preview_contact(page)
    assert ('<span class="footer-label">E-Mail</span> info@example.com<br> <span class="footer-label">Web</span> '
            '&quot;&gt;&lt;img src=x onerror=alert(1)&gt;<br>') in shown
    assert PAYLOAD not in page


def test_e_without_a_website_the_preview_has_no_web_line(world):
    assert 'footer-label">Web<' not in _preview_contact(PageInvoice(world.db))
