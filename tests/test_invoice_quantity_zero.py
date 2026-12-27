# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Menge 0 einer Position in Rechnung und Angebot (``server/pages_invoice.py``, ``server/pages_quote.py``).

Eine Menge 0 ist erlaubt und steht als 0 da: Der Server nimmt sie an, rechnet mit ihr (Zeilensumme 0) und speichert sie (``handlers.recompute_invoice_totals``, ``_stored_quantity``);
eine leere Menge rechnet er als 1. Die Masken zeigen und senden dieselbe Zahl: ``rowQuantity`` liest die Menge einer Zeile – eine lesbare Zahl, auch 0, bleibt, ein leeres oder
unlesbares Feld ist 1 –, und Zeilensumme, Summen und Speichern gehen alle darüber.

Geprüft wird in vier Schichten:

* der Server: Rechnung und Angebot mit einer Menge 0 (Spalte, Zeilensumme, Summen);
* die Seiten, die eine gespeicherte Menge zeigen: Bearbeiten, Kopie („Als neu kopieren“), versendete Rechnung, Ersatzrechnung, Stornorechnung, Angebot → Rechnung – die 0 steht als 0 im Feld;
* die Ausgaben: PDF von Rechnung und Angebot, die E-Rechnung (CII im PDF, UBL) – ohne Java, nur die Dateien, die die App selbst schreibt;
* die Masken in Node (das Skript der Seite, das echte): eingetippt 0 geht als 0 hinaus und zeigt die Zeilensumme 0, ein leeres Feld ist 1, eine gespeicherte 0 bleibt beim Speichern 0 –
  und statisch, dass nur ``rowQuantity`` das Mengenfeld liest.

Die Tests mit Node überspringen sich ohne Node. Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import datetime
import json
import math
import re
import xml.etree.ElementTree as ET
import zlib
from decimal import Decimal

import pytest

import server.handlers as handlers
from export.cii_invoice import NS as CII_NS
from export.invoice_files import generate_invoice_documents
from export.pdf_invoice import generate_invoice_pdf
from export.pdf_quote import generate_quote_pdf
from server.pages_invoice import PageInvoice
from tests.dom_helpers import Dom
from tests.invoice_world import build_world, columns, force_status, query_rows
from tests.test_mixed_tax_mask import KINDS, NO_NODE, SAVE_FUNCTION, extract_function, item, make_doc, page_of, page_script, run_mask

USER = 'anna'
DAY = datetime.date(2026, 8, 1)                  # der Tag, den Stornierung, Ersatzrechnung und Umwandlung als „heute“ nehmen – fest, nie die Uhr

# 0 × 100,00 € und 1 × 50,00 €: netto 50,00 €, Steuer 9,50 €, brutto 59,50 €
ZERO_AND_ONE = [item(1, 'Beratung', 100.0, 19, quantity=0), item(2, 'Material', 50.0, 19)]
ONLY_ZERO = [item(1, 'Beratung', 100.0, 19, quantity=0)]
STORED_ZERO_AND_ONE = [(1, 'real', 0.0, 0), (2, 'real', 1.0, 500000)]          # (Position, typeof(Quantity), Quantity, TotalNet in Minor Units)


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    world = build_world(tmp_db)
    tmp_db.insert_number_range('invoice', 2026, 'R', current_number=0)
    return world


# ── Hilfen ───────────────────────────────────────────────────────────────────

def stored_items(db, doc_id):
    """``(Position, typeof(Quantity), Quantity, TotalNet)`` je Position, direkt per SQL gelesen."""
    return [(r['Position'], r['kind'], r['Quantity'], r['TotalNet']) for r in query_rows(
        db, 'SELECT Position, typeof(Quantity) AS kind, Quantity, TotalNet FROM InvoiceItems WHERE InvoiceId = ? ORDER BY Position, ID', doc_id)]


def stored_sums(db, doc_id):
    head = columns(db, doc_id)
    return head['SumNet'], head['TaxAmount'], head['SumGross']


def quantity_fields(html):
    """Die Werte der Mengenfelder einer Seite, wie ein Browser sie liest (die Zeilenvorlagen im Skript zählen nicht)."""
    return [tag.get('value') for tag in Dom(html).all('input') if 'item-quantity' in (tag.get('class') or '').split()]


def as_numbers(values):
    """Die Werte der Felder als Zahlen – ein leeres Feld, ``None`` oder Text wirft."""
    return [float(value) for value in values]


def euro(amount):
    """Ein Betrag, wie die Maske ihn zeigt: ``1.234,50 €``."""
    return f'{amount:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.') + ' €'


# ── 1. Der Server ────────────────────────────────────────────────────────────

@pytest.mark.parametrize('kind', KINDS)
def test_a_quantity_of_zero_is_stored_as_zero_with_a_line_net_of_zero_and_the_sums_follow(world, kind):
    doc_id = make_doc(kind, world, ZERO_AND_ONE, mixed=False)

    assert stored_items(world.db, doc_id) == STORED_ZERO_AND_ONE
    assert stored_sums(world.db, doc_id) == (500000, 95000, 595000)


@pytest.mark.parametrize('kind', KINDS)
def test_a_document_with_only_zero_quantities_sums_to_zero(world, kind):
    no_discount = {'discountPercentage': None, 'discountDays': None} if kind == 'invoice' else {}      # Skonto gibt es nur bei einem positiven Betrag
    doc_id = make_doc(kind, world, ONLY_ZERO, mixed=False, **no_discount)

    assert stored_items(world.db, doc_id) == [(1, 'real', 0.0, 0)]
    assert stored_sums(world.db, doc_id) == (0, 0, 0)


# ── 2. Die Seiten, die eine gespeicherte Menge zeigen ────────────────────────

@pytest.mark.parametrize('kind', KINDS)
def test_the_mask_loads_a_stored_zero_as_zero_in_the_field(world, kind):
    doc_id = make_doc(kind, world, ZERO_AND_ONE, mixed=False)

    assert as_numbers(quantity_fields(page_of(kind, world, doc_id))) == [0.0, 1.0]


def test_a_sent_invoice_shows_the_zero_too(world):
    invoice_id = make_doc('invoice', world, ZERO_AND_ONE, mixed=False)
    force_status(world.db, invoice_id, 'sent')

    assert as_numbers(quantity_fields(page_of('invoice', world, invoice_id))) == [0.0, 1.0]


def test_a_copy_of_an_invoice_carries_the_zero_over(world):
    invoice_id = make_doc('invoice', world, ZERO_AND_ONE, mixed=False)

    html = PageInvoice(world.db, {}, copy_from=invoice_id)

    assert 'Kopie von 26R100' in html                                        # das Formular einer Kopie, nicht das leere
    assert as_numbers(quantity_fields(html)) == [0.0, 1.0]


def test_the_storno_and_the_replacement_invoice_keep_a_zero_as_zero(world):
    db = world.db
    invoice_id = make_doc('invoice', world, ZERO_AND_ONE, mixed=False)
    force_status(db, invoice_id, 'sent')
    storno = db.cancel_invoice(invoice_id, '2026-07-01', USER, today=DAY)
    assert storno.ok is True, storno.message
    replacement = db.create_replacement_draft(invoice_id, USER, today=DAY)
    assert replacement.ok is True, replacement.message

    negated = stored_items(db, storno.storno_id)
    assert negated == [(1, 'real', 0.0, 0), (2, 'real', -1.0, -500000)]
    assert math.copysign(1, negated[0][2]) == 1.0                            # eine 0 wird nicht zu -0.0
    assert stored_items(db, replacement.invoice_id) == STORED_ZERO_AND_ONE
    assert as_numbers(quantity_fields(page_of('invoice', world, replacement.invoice_id))) == [0.0, 1.0]
    assert as_numbers(quantity_fields(page_of('invoice', world, storno.storno_id))) == [0.0, -1.0]


def test_a_quote_with_a_zero_becomes_an_invoice_with_the_zero(world):
    quote_id = make_doc('quote', world, ZERO_AND_ONE, mixed=False)

    invoice_id = world.db.convert_quote_to_invoice(quote_id, today=DAY)

    assert stored_items(world.db, invoice_id) == STORED_ZERO_AND_ONE
    assert stored_sums(world.db, invoice_id) == (500000, 95000, 595000)
    assert as_numbers(quantity_fields(page_of('invoice', world, invoice_id))) == [0.0, 1.0]


# ── 3. Die Ausgaben ──────────────────────────────────────────────────────────

def flate_streams(pdf):
    """Die entpackten FlateDecode-Streams eines PDF: die Seiten und der Anhang ``factur-x.xml``."""
    found, position = [], 0
    while True:
        marker = pdf.find(b'/FlateDecode', position)
        if marker == -1:
            return found
        start = pdf.find(b'stream\n', marker) + len(b'stream\n')
        end = pdf.find(b'\nendstream', start)
        try:
            found.append(zlib.decompress(pdf[start:end]))
        except zlib.error:
            pass
        position = end + 1


def page_texts(pdf):
    """Die Texte der Seiten (``… Tm (Text) Tj``) in der Reihenfolge, in der das PDF sie setzt."""
    texts = []
    for stream in flate_streams(pdf):
        texts += re.findall(r'^.*? Tm \((.*)\) Tj$', stream.decode('latin-1'), re.M)
    return texts


def has_run(texts, run):
    """Steht ``run`` unmittelbar hintereinander in ``texts``?"""
    return any(texts[start:start + len(run)] == run for start in range(len(texts) - len(run) + 1))


# Pos., Menge, Einheit, Einzelpreis, Gesamt, Bezeichnung – je Zeile; darunter die Summen
PDF_TABLE = ['1', '0,00', 'Stk.', '100,00 EUR', '0,00 EUR', 'Beratung', '2', '1,00', 'Stk.', '50,00 EUR', '50,00 EUR', 'Material']
PDF_TOTALS = ['Summe netto:', '50,00 EUR', 'zzgl. 19% MwSt.:', '9,50 EUR', 'Gesamtbetrag:', '59,50 EUR']


def test_the_invoice_pdf_prints_a_zero_quantity_as_0_00_with_a_line_total_of_zero(world):
    invoice_id = make_doc('invoice', world, ZERO_AND_ONE, mixed=False)

    pdf, _path = generate_invoice_pdf(world.db, invoice_id)

    texts = page_texts(pdf)
    assert has_run(texts, PDF_TABLE) and has_run(texts, PDF_TOTALS)


def test_the_quote_pdf_prints_a_zero_quantity_as_0_00_with_a_line_total_of_zero(world):
    quote_id = make_doc('quote', world, ZERO_AND_ONE, mixed=False)

    pdf, _path = generate_quote_pdf(world.db, quote_id)

    texts = page_texts(pdf)
    assert has_run(texts, PDF_TABLE) and has_run(texts, PDF_TOTALS)


RAM = '{' + CII_NS['ram'] + '}'
CAC = '{urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2}'
CBC = '{urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2}'


def cii_lines(xml):
    """Die Positionen einer CII (Factur-X): ``(LineID, BilledQuantity, LineTotalAmount)``."""
    return [(line.find(f'.//{RAM}LineID').text, line.find(f'.//{RAM}BilledQuantity').text, line.find(f'.//{RAM}LineTotalAmount').text)
            for line in ET.fromstring(xml).iter(f'{RAM}IncludedSupplyChainTradeLineItem')]


def embedded_cii(pdf_path):
    """Die ``factur-x.xml`` im PDF (der einzige Stream, der mit ``<?xml`` beginnt)."""
    with open(pdf_path, 'rb') as handle:
        (xml,) = [stream for stream in flate_streams(handle.read()) if stream.lstrip().startswith(b'<?xml')]
    return xml


def ubl_lines(path, line_tag='InvoiceLine', quantity_tag='InvoicedQuantity'):
    """Die Positionen einer UBL-Datei: ``(ID, Menge, Positionssumme)``."""
    return [(line.find(f'{CBC}ID').text, line.find(f'{CBC}{quantity_tag}').text, line.find(f'{CBC}LineExtensionAmount').text)
            for line in ET.parse(path).getroot().iter(f'{CAC}{line_tag}')]


def test_the_e_invoice_of_an_invoice_with_a_zero_quantity_has_the_quantity_0_and_the_line_total_0(world):
    invoice_id = make_doc('invoice', world, ZERO_AND_ONE, mixed=False)

    result = generate_invoice_documents(world.db, invoice_id, with_xml=True)

    assert result['error'] is None, result                                    # nichts fehlt, auch durch die 0 nicht
    assert cii_lines(embedded_cii(result['pdf_path'])) == [('1', '0', '0.00'), ('2', '1', '50.00')]
    assert ubl_lines(result['xml_path']) == [('1', '0', '0.00'), ('2', '1', '50.00')]


def test_the_e_invoice_of_a_storno_with_a_zero_quantity_says_0_not_minus_0(world):
    """Die Stornorechnung steht im Modell positiv (Typ 381): aus der 0 wird dort weder ``-0`` noch ein Fehler."""
    invoice_id = make_doc('invoice', world, ZERO_AND_ONE, mixed=False)
    force_status(world.db, invoice_id, 'sent')
    storno = world.db.cancel_invoice(invoice_id, '2026-07-01', USER, today=DAY)
    assert storno.ok is True, storno.message

    result = generate_invoice_documents(world.db, storno.storno_id, with_xml=True, overwrite_sent=True)

    assert result['error'] is None, result
    assert cii_lines(embedded_cii(result['pdf_path'])) == [('1', '0', '0.00'), ('2', '1', '50.00')]
    assert ubl_lines(result['xml_path'], 'CreditNoteLine', 'CreditedQuantity') == [('1', '0', '0.00'), ('2', '1', '50.00')]


# ── 4. Die Masken ────────────────────────────────────────────────────────────

# Was in das Mengenfeld der ersten Zeile getippt wird: ``(Text, gesendete Menge, Zeilensumme, Summe netto)``. Die Zeile kostet 100,00 € je Stück, die zweite Zeile 50,00 €.
# Ein Zahlenfeld liefert im Browser nur eine Zahl oder nichts (nie ein Komma); die Attrappe gibt den Text weiter – ``2,5`` liest ``parseFloat`` als 2.
QUANTITY_CASES = [
    ('0', 0, '0,00 €', '50,00 €'),
    ('0.0', 0, '0,00 €', '50,00 €'),
    ('', 1, '100,00 €', '150,00 €'),                                          # leer ist 1: so rechnet der Server eine leere Menge
    ('abc', 1, '100,00 €', '150,00 €'),                                       # unlesbar ebenso
    ('3', 3, '300,00 €', '350,00 €'),
    ('2.5', 2.5, '250,00 €', '300,00 €'),
    ('2,5', 2, '200,00 €', '250,00 €'),
    ('0.5', 0.5, '50,00 €', '100,00 €'),
    ('-1', -1, '-100,00 €', '-50,00 €'),
]


def sent_payloads(out, kind):
    """Was das Speichern der Maske abgeschickt hat: bei der Rechnung ``sendInvoice(daten, …)``, beim Angebot der Body jeder Anfrage an ``fetch``."""
    return [entry if kind == 'invoice' else entry['body'] for entry in out['sent']]


def typing_program(kind, texts):
    """Jeden Text in das Mengenfeld der ersten Zeile tippen, danach lesen, was die Maske zeigt, und speichern."""
    return (f"var shown = []; {json.dumps(texts)}.forEach(function (text) {{ type(rows()[0].querySelector('.item-quantity'), text); "
            f"shown.push([rows()[0].querySelector('.item-total').textContent, $('sum_net').textContent]); docSending = false; {SAVE_FUNCTION[kind]}(); }}); emit('shown', shown);")


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_what_is_typed_into_the_quantity_is_shown_and_sent_as_the_same_number(world, tmp_path, kind):
    doc_id = make_doc(kind, world, [item(1, 'Beratung', 100.0, 19, quantity=2), item(2, 'Material', 50.0, 19)], mixed=False)

    out = run_mask(tmp_path, page_of(kind, world, doc_id), kind, typing_program(kind, [text for text, *_ in QUANTITY_CASES]))

    sent = [[line['quantity'] for line in payload['items']] for payload in sent_payloads(out, kind)]
    assert sent == [[quantity, 1] for _text, quantity, _total, _net in QUANTITY_CASES]
    assert out['shown'] == [[total, net] for _text, _quantity, total, net in QUANTITY_CASES]
    # gezeigt = gesendet × Preis: für jede Eingabe dieselbe Zahl
    assert [shown[0] for shown in out['shown']] == [euro(Decimal(str(quantity)) * 100) for quantity, _one in sent]


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_a_stored_zero_shows_as_a_line_total_of_zero_and_is_sent_and_stored_as_zero_again(world, tmp_path, kind):
    doc_id = make_doc(kind, world, ZERO_AND_ONE, mixed=False)
    before = (stored_items(world.db, doc_id), stored_sums(world.db, doc_id))

    out = run_mask(tmp_path, page_of(kind, world, doc_id), kind,
                   f"emit('total', rows()[0].querySelector('.item-total').textContent); emit('state', snap()); {SAVE_FUNCTION[kind]}();")

    assert out['total'] == '0,00 €'
    assert (out['state']['sumNet'], out['state']['taxAmount'], out['state']['sumGross']) == ('50,00 €', '9,50 €', '59,50 €')
    (payload,) = sent_payloads(out, kind)
    assert [line['quantity'] for line in payload['items']] == [0, 1]
    save_handler = handlers.handle_invoice_save if kind == 'invoice' else handlers.handle_quote_save
    answer = json.loads(save_handler(json.dumps(payload).encode()))
    assert answer['success'] is True, answer
    assert (stored_items(world.db, doc_id), stored_sums(world.db, doc_id)) == before          # dieselben Zeilen: die 0 blieb 0


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_with_a_rate_per_position_a_zero_line_keeps_its_group_with_a_net_of_zero_in_the_mask_as_on_the_server(world, tmp_path, kind):
    doc_id = make_doc(kind, world, [item(1, 'Beratung', 100.0, 19, quantity=0), item(2, 'Heft', 50.0, 7)])

    state = run_mask(tmp_path, page_of(kind, world, doc_id), kind, "emit('state', snap());")['state']

    assert state['rateRows'] == [['Mehrwertsteuer 19 % auf 0,00 € netto:', '0,00 €'], ['Mehrwertsteuer 7 % auf 50,00 € netto:', '3,50 €']]
    assert (state['sumNet'], state['taxAmount'], state['sumGross']) == ('50,00 €', '3,50 €', '53,50 €')
    assert stored_sums(world.db, doc_id) == (500000, 35000, 535000)


@pytest.mark.parametrize('kind', KINDS)
def test_only_the_reader_of_the_quantity_touches_the_field_and_the_display_and_the_save_both_use_it(world, kind):
    _dom, main, mix = page_script(page_of(kind, world), kind)

    for field, reader in (('quantity', 'rowQuantity'), ('price', 'rowPrice')):
        assert re.search(rf'function {reader}\(row\)\s*\{{', mix)
        assert main.count(f".item-{field}').value") == 0 and len(re.findall(rf'(?<!function ){reader}\(row\)', main)) == 1       # das Speichern liest über die Lesefunktion ...
        assert f'{reader}(row)' in extract_function(mix, 'rowCents')                                                             # ... und die Zeilensumme ebenso
