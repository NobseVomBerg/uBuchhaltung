# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""PDF und E-Rechnung nennen dieselbe Leistung und denselben Betrag – oder der Nutzer erfährt es.

* **Einheit** (``export/unit_codes.py``): Die Schreibweisen des Alltags haben ihren Code; was keinen hat, geht als „Stück“ hinaus, und Antwort und Rechnungsseite sagen es.
* **Rabattzeile:** Der Einzelpreis der E-Rechnung ist nie negativ (BR-27) – das Minus steht in der Menge, die Beträge bleiben.
* **Importierte Bruttorechnung:** Das PDF druckt die gespeicherten Summen, die E-Rechnung rechnet aus den Positionen. Wenige Cent stehen als Rundungsbetrag da (BT-114):
  Zu zahlen ist in beiden dasselbe. Ein größerer Unterschied ist keine Rundung und wird gemeldet.

Alle Namen, Nummern und Beträge sind erfundene Testwerte."""
import io
import json
import random
import re
import unicodedata
import xml.etree.ElementTree as ET
from decimal import ROUND_HALF_UP, Decimal

import pdfplumber
import pytest

import server.handlers as handlers
from db.invoice_lock import _items_differ
from export.cii_invoice import NS
from export.einvoice_model import MAX_UNIT_IN_TEXT, _rounding, build_einvoice, shown_quantity
from export.invoice_files import generate_invoice_documents, stored_invoice_document
from export.unit_codes import _CODES, _SAME, _WRITTEN, AMBIGUOUS, LABELS, _key, unit_code, unit_display
from money import multiply, round_minor, to_minor
from server.pages_invoice import PageInvoice
from tests.document_helpers import make_books, post_action
from tests.dom_helpers import data_block, Dom
from tests.invoice_world import build_world, make_invoice, run_sql, save_open, set_invoice_status
from tests.test_zugferd_integration import embedded_xml

UBL = {'cac': 'urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2', 'cbc': 'urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2'}


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return build_world(tmp_db)


def line(description='Beratung', quantity=1, unit='Stk.', price=100.0, rate=19, position=1):
    return {'position': position, 'quantity': quantity, 'unit': unit, 'description': description, 'unitPrice': price, 'taxRate': rate}


def invoice(world, *lines, **over):
    """Eine Rechnung über den Weg der Maske, ohne Skonto; mit Leitweg-ID entsteht auch die XRechnung."""
    return make_invoice(world, items=[{**item, 'position': position} for position, item in enumerate(lines, 1)],
                        **{'discountPercentage': None, 'discountDays': None, **over})


def cancel(invoice_id, day='2026-06-08'):
    """Stornieren über die Route: die Antwort der App"""
    answer = json.loads(handlers.handle_invoice_cancel(json.dumps({'invoiceId': invoice_id, 'date': day}).encode())[1])
    assert answer['success'] is True, answer
    return answer


def documents(world, invoice_id):
    """``(Text des PDF, CII, UBL, Ergebnis)``"""
    result = generate_invoice_documents(world.db, invoice_id, overwrite_sent=True)
    pdf = stored_invoice_document(world.db, invoice_id, 'pdf')[0]
    ubl = stored_invoice_document(world.db, invoice_id, 'xml')[0]
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        text = '\n'.join(page.extract_text() for page in document.pages)
    return text, ET.fromstring(embedded_xml(pdf)), None if ubl is None else ET.fromstring(ubl), result


def cii_lines(cii):
    """Je Position ``(Bezeichnung, Einzelpreis, Menge, Einheit, Summe)``"""
    return [(item.findtext('.//ram:Name', None, NS), item.findtext('.//ram:NetPriceProductTradePrice/ram:ChargeAmount', None, NS), item.findtext('.//ram:BilledQuantity', None, NS),
             item.find('.//ram:BilledQuantity', NS).get('unitCode'), item.findtext('.//ram:LineTotalAmount', None, NS)) for item in cii.iter(f'{{{NS["ram"]}}}IncludedSupplyChainTradeLineItem')]


def ubl_lines(ubl, tag='InvoiceLine', quantity='InvoicedQuantity'):
    return [(item.findtext('cac:Item/cbc:Name', None, UBL), item.findtext('cac:Price/cbc:PriceAmount', None, UBL), item.findtext(f'cbc:{quantity}', None, UBL),
             item.find(f'cbc:{quantity}', UBL).get('unitCode'), item.findtext('cbc:LineExtensionAmount', None, UBL)) for item in ubl.findall(f'cac:{tag}', UBL)]


def cii_sums(cii):
    """Die Summen am Ende der CII in der Reihenfolge des Dokuments"""
    return [(element.tag.split('}')[1], element.text) for element in cii.find('.//ram:SpecifiedTradeSettlementHeaderMonetarySummation', NS)]


def ubl_sums(ubl):
    return [(element.tag.split('}')[1], element.text) for element in ubl.find('cac:LegalMonetaryTotal', UBL)]


# ── Einheiten ────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('written, code', [
    ('Quadratmeter', 'MTK'), ('m²', 'MTK'), ('M2', 'MTK'), ('qm', 'MTK'), ('Kubikmeter', 'MTQ'), ('Meter', 'MTR'), ('Kilometer', 'KMT'), ('Kilogramm', 'KGM'), ('Tonne', 'TNE'),
    ('lfm', 'LM'), ('lfd. Meter', 'LM'), ('laufende  Meter', 'LM'), ('Personentag', 'DAY'), ('Personen-Tage', 'DAY'), ('Quartal', 'QAN'), ('Rolle', 'XRO'), ('Paket', 'XPK'),
    ('Palette', 'XPX'), ('Pauschale', 'LS'), ('PSCH.', 'LS'), ('%', 'P1'), ('kWh', 'KWH'), ('Sitzung', 'C62'),
    ('STK', 'C62'), ('KG', 'KGM'), ('STD', 'HUR'), ('GB', 'E34'), ('PAL', 'XPX'),      # Großbuchstaben sind noch kein Code: STK hieße „Zigarette“, GB „Gallone am Tag“
    ('E48', 'E48'), ('XPA', 'XPA'), ('H87', 'C62'), ('EA', 'C62'), ('NAR', 'C62'), ('XPP', 'C62'), ('E49', 'DAY'), ('HAR', 'H18'), ('Hektar', 'H18'),    # Codes aus einem Import
    (unicodedata.normalize('NFD', 'Stück'), 'C62'), ('HUR', 'HUR'), ('XPX', 'XPX')])
def test_everyday_units_have_their_code(written, code):
    unknown = []
    assert unit_code(written, unknown) == code and unknown == []


@pytest.mark.parametrize('written', ['Zauberstab', 'VE', 'TAG1', 'ZZZ', 'WE', 'P10',     # das Zehnerpack; als Code hieße es „Coulomb je Meter“
                                     'MM', 'KW', 'M', 'T',                              # Mannmonat oder Millimeter, Kalenderwoche oder Kilowatt, Monat oder Meter, Tag oder Tonne
                                     '4L'])                                             # das Gebinde, nicht der Code für Megabyte
def test_a_unit_without_a_code_is_a_piece_and_is_named(written):
    unknown = []
    assert unit_code(written, unknown) == 'C62' and unknown == [written]


def test_every_label_and_every_code_leads_back_to_itself():
    """Ein gespeicherter Code (Import) wird zur Kurzform, und wer den Beleg speichert, schickt die Kurzform: Die Einheit der E-Rechnung bleibt dieselbe."""
    assert set(LABELS) == set(_WRITTEN)
    for code, label in LABELS.items():
        assert unit_display(code) == label and unit_code(label) == unit_code(code) == code and label not in AMBIGUOUS
        assert not _items_differ([('Artikel', 1, code, 10000, 19)], [{'description': 'Artikel', 'quantity': 1, 'unit': label, 'price_per_unit': 1, 'tax_rate': 19}])
    words = [word for words in _WRITTEN.values() for word in words.split()]
    assert len(words) == len(_CODES) - len(_SAME) == len({_key(word) for word in words})                    # keine Schreibweise steht für zwei Codes
    assert [unit_display(code) for code in _SAME] == ['Stk.', 'Stk.', 'Stk.', 'Stk.', 'Tag', 'ha'] == [unit_display(same) for same in _SAME.values()]


UNKNOWN_ONE = 'Die E-Rechnung kennt die Einheit „Zauberstab“ nicht und nennt dort „Stück“.'


def test_an_unknown_unit_is_named_wherever_the_document_is_made(world):
    """Auf der Seite und vor dem Versenden, beim Erzeugen, beim Versenden, beim Berichtigen und beim Stornieren – die Dokumente entstehen trotzdem."""
    invoice_id = invoice(world, line('Vorführung', unit='Zauberstab'), line('Anreise', unit='Zauberstab'), line('Abbau', unit='Std.'))
    page = PageInvoice(world.db, {}, invoice_id)
    assert f'<tr><td>E-Rechnung:</td><td>{UNKNOWN_ONE}</td></tr>' in page
    assert data_block(Dom(page), 'INVOICE_ACTIONS')['sendQuestion'] == f'{UNKNOWN_ONE} Trotzdem versenden?'

    text, cii, ubl, result = documents(world, invoice_id)
    assert result['hints'] == [UNKNOWN_ONE] and result['error'] is None and result['xml_path']
    assert [item[3] for item in cii_lines(cii)] == [item[3] for item in ubl_lines(ubl)] == ['C62', 'C62', 'HUR'] and text.count('Zauberstab') == 2

    assert set_invoice_status(invoice_id, 'sent')[1]['warning'] == f'Status gesetzt, aber: {UNKNOWN_ONE}'
    assert save_open(world, invoice_id, orderNumber='B-18')['warning'] == f'Die Berichtigung ist gespeichert, aber: {UNKNOWN_ONE}'
    assert cancel(invoice_id)['warning'] == f'Die Stornorechnung ist gespeichert, aber: {UNKNOWN_ONE}'


def test_the_pdf_button_answers_200_with_the_hint_as_a_warning(auto_login, server_port):
    books = make_books(auto_login)
    run_sql(books.db, "UPDATE InvoiceItems SET Unit = 'Zauberstab' WHERE InvoiceId = ?", books.invoice)
    response = post_action(server_port, f'/invoice/pdf_generate?id={books.invoice}', books.csrf)
    answer = json.loads(response.text)
    assert response.status == 200 and answer['success'] is True and answer['warning'] == UNKNOWN_ONE


def test_several_unknown_units_are_named_once_each_and_a_long_one_is_cut(world):
    invoice_id = invoice(world, line(unit='VE'), line(unit='VE'), line(unit='Z' * 300))
    hint, = documents(world, invoice_id)[3]['hints']
    assert hint == f'Die E-Rechnung kennt die Einheiten „VE“, „{"Z" * MAX_UNIT_IN_TEXT}…“ nicht und nennt dort „Stück“.'


def test_ordinary_units_give_no_hint_anywhere(world):
    invoice_id = invoice(world, line(unit='Stk.'), line(unit='Std.'), line(unit=''), line(unit='Quadratmeter'))
    assert 'nennt dort' not in PageInvoice(world.db, {}, invoice_id)
    result = documents(world, invoice_id)[3]
    assert (result['error'], result['hints'], result['incomplete']) == (None, [], False)
    assert 'warning' not in set_invoice_status(invoice_id, 'sent')[1]


def test_the_message_keeps_the_order_and_offers_a_retry_only_after_a_failure():
    assert handlers.document_message({'error': None}) is handlers.document_message({'error': None, 'hints': []}, 'Nochmal.') is None
    assert handlers.document_message({'error': 'Fehler.', 'hints': ['Hinweis.']}, 'Nochmal.') == 'Fehler. Nochmal. Hinweis.'
    assert handlers.document_message({'error': 'Es fehlt etwas.', 'incomplete': True, 'hints': ['Hinweis.']}, 'Nochmal.') == 'Es fehlt etwas. Hinweis.'
    assert handlers.document_message({'error': None, 'hints': ['Eins.', 'Zwei.']}, 'Nochmal.') == 'Eins. Zwei.'


# ── Rabattzeile ──────────────────────────────────────────────────────────────────────────────────

def test_a_discount_line_carries_its_minus_in_the_quantity(world):
    invoice_id = invoice(world, line(quantity=2), line('Rabatt', price=-50.0), line('Nachlass', quantity=-3, price=10.0))
    text, cii, ubl, result = documents(world, invoice_id)
    assert cii_lines(cii) == ubl_lines(ubl) == [('Beratung', '100.00', '2', 'C62', '200.00'), ('Rabatt', '50.00', '-1', 'C62', '-50.00'), ('Nachlass', '10.00', '-3', 'C62', '-30.00')]
    assert dict(cii_sums(cii))['GrandTotalAmount'] == dict(ubl_sums(ubl))['TaxInclusiveAmount'] == '142.80' and result['hints'] == []
    assert '2 1,00 Stk. Rabatt -50,00 EUR -50,00 EUR' in text and 'Gesamtbetrag: 142,80 EUR' in text       # auf dem Papier steht, was eingegeben ist


def test_the_cancellation_of_a_discount_line_has_no_negative_price_either(world):
    invoice_id = invoice(world, line(), line('Rabatt', quantity=2, price=-10.0))
    set_invoice_status(invoice_id, 'sent')
    storno_id = cancel(invoice_id)['storno_id']
    _text, cii, ubl, _result = documents(world, storno_id)
    assert cii_lines(cii) == ubl_lines(ubl, 'CreditNoteLine', 'CreditedQuantity') == [('Beratung', '100.00', '1', 'C62', '100.00'), ('Rabatt', '10.00', '-2', 'C62', '-20.00')]
    assert dict(cii_sums(cii))['GrandTotalAmount'] == '95.20'


# ── Importierte Rechnung: gespeicherte Summen gegen Positionen ───────────────────────────────────

def imported(world, sums, nets, status='sent', rate=0.19):
    """Eine Rechnung, wie der Datenbank-Import sie anlegt: Summen im Kopf, je Position ihr gerundetes Netto."""
    net, tax, gross = sums
    invoice_id = world.db.insert_invoice({
        'invoice_number': 'I-7', 'invoice_date': '2026-03-01', 'delivery_date': '2026-03-01', 'payment_due_date': '2026-03-15', 'own_company_id': world.own, 'customer_id': world.cust,
        'seller_name': 'Anna Verkäufer', 'seller_company': 'Eigene Firma GmbH', 'seller_street': 'Hauptstr. 1', 'seller_postal_code': '10115', 'seller_city': 'Berlin',
        'seller_country': 'DE', 'seller_vat_id': 'DE123456789', 'seller_email': 'info@example.com', 'seller_phone': '030 1234567', 'buyer_name': 'Bau AG', 'buyer_company': 'Bau AG',
        'buyer_street': 'Baustr. 9', 'buyer_postal_code': '20095', 'buyer_city': 'Hamburg', 'buyer_country': 'DE', 'buyer_route_id': '991-12345-67',
        'bank_iban': 'DE89370400440532013000', 'payment_terms': 'Danke', 'tax_rate': rate, 'sum_net': net, 'tax_amount': tax, 'sum_gross': gross, 'amount_due': gross, 'status': status})
    for position, amount in enumerate(nets, 1):
        world.db.insert_invoice_item({'invoice_id': invoice_id, 'position': position, 'description': f'Artikel {position}', 'quantity': 1, 'unit': 'C62', 'price_per_unit': amount,
                                      'total_net': amount, 'tax_rate': rate})
    return invoice_id


def test_both_documents_ask_for_the_amount_the_invoice_names(world):
    """Zwei Posten zu je 100,00 € brutto: je 84,03 € netto, die Rechnung nennt 168,07 € netto und 200,00 € brutto."""
    text, cii, ubl, result = documents(world, imported(world, (168.07, 31.93, 200.00), (84.03, 84.03)))
    assert 'Gesamtbetrag: 200,00 EUR' in text and result['hints'] == [] and result['error'] is None
    assert cii_sums(cii) == [('LineTotalAmount', '168.06'), ('TaxBasisTotalAmount', '168.06'), ('TaxTotalAmount', '31.93'), ('RoundingAmount', '0.01'), ('GrandTotalAmount', '199.99'),
                             ('DuePayableAmount', '200.00')]
    assert ubl_sums(ubl) == [('LineExtensionAmount', '168.06'), ('TaxExclusiveAmount', '168.06'), ('TaxInclusiveAmount', '199.99'), ('PayableRoundingAmount', '0.01'), ('PayableAmount', '200.00')]


def test_an_invoice_of_the_app_has_no_rounding_amount(world):
    _text, cii, ubl, _result = documents(world, invoice(world, line(quantity=3, price=33.33), line(price=0.07, rate=19)))
    assert 'RoundingAmount' not in dict(cii_sums(cii)) and 'PayableRoundingAmount' not in dict(ubl_sums(ubl))


def test_the_credit_note_of_a_rounded_invoice_gives_the_same_amount_back(world):
    invoice_id = imported(world, (168.07, 31.93, 200.00), (84.03, 84.03))
    storno_id = cancel(invoice_id)['storno_id']
    text, cii, ubl, result = documents(world, storno_id)
    assert 'Gesamtbetrag: -200,00 EUR' in text and result['hints'] == []
    assert dict(cii_sums(cii))['DuePayableAmount'] == dict(ubl_sums(ubl))['PayableAmount'] == '200.00' and dict(cii_sums(cii))['RoundingAmount'] == '0.01'


#: Positionen, gespeichert (Netto, Steuer, Brutto) → Rundungsbetrag in Minor Units, ``None`` = keine Rundung, es gibt einen Hinweis (19 %, wo nichts dabeisteht)
STORED = {
    'gleich': ((100.00,), (100.00, 19.00, 119.00), 0),
    'ein Cent weniger': ((100.00,), (99.99, 19.00, 118.99), -100),
    'zwei Cent bei einer Position': ((100.00,), (100.02, 19.00, 119.02), None),
    'Netto und Steuer je ein Cent': ((100.00,), (100.01, 19.01, 119.02), 200),
    'die Steuer eines anderen Satzes': ((100.00,), (100.00, 7.00, 107.00), None),
    'dasselbe Brutto, anderer Satz': ((100.00,), (112.15, 6.85, 119.00), None),
    'nichts gespeichert': ((100.00,), (0, 0, 0), None),                                  # so liest die Datenbankschicht NULL
    'nur das Brutto falsch': ((100.00,), (100.00, 19.00, 250.00), None),
    'Netto und Steuer runden beide auf': ((100.00,), (100.00, 19.01, 119.00), 0),        # Netto + Steuer sind einen Cent mehr als das Brutto, das alle drei Zahlen nennt
    'zehn Positionen, sechs Cent': ((8.40,) * 10, (84.06, 15.97, 100.03), 700),
    'zehn Positionen, sieben Cent': ((8.40,) * 10, (84.07, 15.97, 100.04), None),
    'fünf Cent netto, drei Cent Steuer': ((8.40,) * 10, (84.05, 15.99, 100.04), None),
    'eine kleine Position fehlt': ((2.00,) * 100, (200.80, 38.15, 238.95), None),
    'nur die Steuer, viele Positionen': ((10.00,) * 30, (300.00, 57.30, 357.30), None),
    'Netto gegen Steuer verschoben': ((10.00,) * 30, (299.70, 57.30, 357.00), None),
    'Bruchteile eines Cents': ((84.0336, 84.0336), (168.07, 31.93, 200.00), 0),          # nur über die SQL-Konsole; auf den Cent sind beide gleich
}


@pytest.mark.parametrize('nets, sums, rounding', list(STORED.values()), ids=list(STORED))
def test_only_what_rounding_explains_is_a_rounding(world, nets, sums, rounding):
    """Je Position höchstens einen halben Cent und einen für das Netto selbst; die Steuer weicht nur so weit ab, wie das Netto es erklärt, und einen Cent; Netto und
    Steuer ergeben das Brutto. Alles andere erfährt der Nutzer – auch wenn nur Netto und Steuer auseinandergehen."""
    invoice_id = imported(world, sums, nets)
    model = build_einvoice(world.db, world.db.get_invoice_by_id(invoice_id), world.db.get_invoice_items(invoice_id))
    assert model.totals.rounding == (rounding or 0) and model.totals.payable == model.totals.grand_total + (rounding or 0)
    assert len(model.warnings) == (rounding is None)


def test_with_several_rates_the_highest_one_explains_the_tax(world):
    """Zwölf Positionen zu 7 % und zu 19 %: Sechs Cent mehr Netto erklären zwei Cent Steuer nur mit dem höheren Satz."""
    invoice_id = imported(world, (100.86, 13.13, 113.99), (8.40,) * 12)
    run_sql(world.db, 'UPDATE InvoiceItems SET TaxRate = 0.07 WHERE Position > 6')
    model = build_einvoice(world.db, world.db.get_invoice_by_id(invoice_id), world.db.get_invoice_items(invoice_id))
    assert [ln.tax_rate for ln in model.lines] == [19] * 6 + [7] * 6 and (model.totals.tax_basis, model.totals.tax_total) == (1008000, 131100)
    assert model.totals.rounding == 800 and model.warnings == []


def test_a_wrong_rate_shows_even_when_it_is_worth_only_cents(world):
    invoice_id = imported(world, (0.16, 0.01, 0.17), (0.16,))                            # im Kopf 7 %, an der Position 19 %
    model = build_einvoice(world.db, world.db.get_invoice_by_id(invoice_id), world.db.get_invoice_items(invoice_id))
    assert model.warnings == ['Das PDF nennt 0,17 EUR (Steuer 0,01 EUR), die E-Rechnung darin aus den Positionen 0,19 EUR (Steuer 0,03 EUR).']


def test_gross_invoices_as_an_import_brings_them_are_always_a_rounding(world):
    """Feste Folge der Zufallszahlen: Bruttopreise auf den Cent, je Position das gerundete Netto, die Summen aus dem Brutto gerechnet – dann nennt keine Rechnung einen Unterschied."""
    chance, seen = random.Random(1920), 0
    for number in range(300):
        rate = chance.choice([19, 7])
        gross = [chance.randint(1, chance.choice([500, 20000, 500000])) for _ in range(chance.choice([1, 2, 5, 12, 40]))]
        cents = lambda value: int(value.quantize(Decimal(1), ROUND_HALF_UP))
        nets = [cents(Decimal(amount * 100) / (100 + rate)) for amount in gross]
        net = cents(Decimal(sum(gross) * 100) / (100 + rate))
        stored = [100 * amount for amount in (net, sum(gross) - net, sum(gross))]
        tax = cents(Decimal(sum(nets) * rate) / 100)
        rounding = _rounding(stored, [100 * amount for amount in (sum(nets), tax, sum(nets) + tax)], len(gross), Decimal(rate))
        assert rounding is not None and rounding == stored[2] - 100 * (sum(nets) + tax), (number, rate, gross)
        seen += rounding != 0
    assert seen > 100


DIFFERENT = 'Das PDF nennt 250,00 EUR (Steuer 39,92 EUR), die E-Rechnung darin aus den Positionen 119,00 EUR (Steuer 19,00 EUR).'


def test_a_real_difference_is_named_and_not_rounded_away(world):
    invoice_id = imported(world, (210.08, 39.92, 250.00), (100.00,), status='draft')
    page = PageInvoice(world.db, {}, invoice_id)
    assert f'<tr><td>E-Rechnung:</td><td>{DIFFERENT}</td></tr>' in page
    assert data_block(Dom(page), 'INVOICE_ACTIONS')['sendQuestion'] == f'{DIFFERENT} Trotzdem versenden?'
    text, cii, ubl, result = documents(world, invoice_id)
    assert 'Gesamtbetrag: 250,00 EUR' in text and result['hints'] == [DIFFERENT]
    assert dict(cii_sums(cii))['DuePayableAmount'] == dict(ubl_sums(ubl))['PayableAmount'] == '119.00' and 'RoundingAmount' not in dict(cii_sums(cii))


def test_the_difference_of_a_credit_note_is_named_with_the_signs_of_the_paper(world):
    invoice_id = imported(world, (210.08, 39.92, 250.00), (100.00,))
    assert cancel(invoice_id)['warning'] == ('Die Stornorechnung ist gespeichert, aber: Das PDF nennt -250,00 EUR (Steuer -39,92 EUR), die E-Rechnung darin aus den Positionen -119,00 EUR '
                                             '(Steuer -19,00 EUR).')


# ── Texte ────────────────────────────────────────────────────────────────────────────────────────

def test_decomposed_umlauts_are_composed_in_the_e_invoice(world):
    """Ein Text vom Mac trägt „ü“ als „u“ und ein eigenes Zeichen für die Punkte: gleich zu lesen, für einen Abgleich beim Empfänger aber ein anderer Name."""
    invoice_id = invoice(world, line(unicodedata.normalize('NFD', 'Türen für Müller')))
    run_sql(world.db, 'UPDATE Invoices SET BuyerCompany = ? WHERE ID = ?', unicodedata.normalize('NFD', 'Bäckerei Größe'), invoice_id)
    _text, cii, ubl, _result = documents(world, invoice_id)
    assert cii_lines(cii)[0][0] == ubl_lines(ubl)[0][0] == 'Türen für Müller' and cii.findtext('.//ram:BuyerTradeParty/ram:Name', None, NS) == 'Bäckerei Größe'


def test_an_unreadable_contact_stays_in_the_log(world, capsys, monkeypatch):
    invoice_id = invoice(world, line())
    row, items = world.db.get_invoice_by_id(invoice_id), world.db.get_invoice_items(invoice_id)
    monkeypatch.setattr(world.db, 'get_contact_by_id', lambda contact_id: 1 / 0)
    model = build_einvoice(world.db, row, items)
    assert model.warnings == [] and 'division by zero' in capsys.readouterr().out                             # nie ein Ausnahmetext beim Nutzer


@pytest.mark.parametrize('quantity, price, printed, sent', [
    (1 / 3, 300.0, '0,333333', '0.333333'), (1 / 3, 30000.0, '0,3333333', '0.3333333'), (0.1 + 0.2, 100.0, '0,30', '0.3'), (0.125, 80.0, '0,125', '0.125'), (12, 5.0, '12,00', '12')])
def test_the_pdf_and_the_e_invoice_name_the_same_quantity(world, quantity, price, printed, sent):
    invoice_id = invoice(world, line(quantity=quantity, price=price))
    text, cii, ubl, _result = documents(world, invoice_id)
    assert re.search(rf'^1 {printed} ?Stk\.', text, re.M) and [entry[2] for entry in cii_lines(cii)] == [entry[2] for entry in ubl_lines(ubl)] == [sent]
    set_invoice_status(invoice_id, 'sent')
    text, cii, ubl, _result = documents(world, cancel(invoice_id)['storno_id'])
    assert re.search(rf'^1 -{printed} ?Stk\.', text, re.M) and [entry[2] for entry in cii_lines(cii)] == [entry[2] for entry in ubl_lines(ubl, 'CreditNoteLine', 'CreditedQuantity')] == [sent]


def test_quantity_times_price_is_the_total_of_the_line():
    """Zufällige Mengen (auch Brüche, die nie enden) und Preise: Wer nachrechnet, kommt mit der gedruckten Menge auf die gedruckte Summe."""
    numbers = random.Random(221)
    for _ in range(3000):
        quantity = numbers.choice([numbers.randint(1, 500) / numbers.randint(1, 60), round(numbers.uniform(-50, 500), numbers.randint(0, 9)), numbers.random()])
        price = to_minor(round(numbers.choice([1, 100, 10000, 1000000]) * numbers.uniform(-1, 1), numbers.randint(0, 4)))
        net = round_minor(multiply(price, quantity), 2)
        shown = shown_quantity(quantity, price, net)
        assert round_minor(multiply(price, shown), 2) == net, (quantity, price)
        assert shown == Decimal(str(quantity)) or -shown.as_tuple().exponent <= 12
    assert shown_quantity(1 / 3, to_minor(100), to_minor(7)) == Decimal('0.333333')                # eine Summe, die niemand so gerechnet hat (Import mit Rabatt)


def test_a_fraction_in_the_quantity_stays_exact_when_the_sign_moves(world):
    _text, cii, _ubl, _result = documents(world, invoice(world, line(quantity=1.25, price=-80.0), line(price=500)))
    assert cii_lines(cii)[0][1:3] == ('80.00', '-1.25') and Decimal(cii_lines(cii)[0][4]) == -100
