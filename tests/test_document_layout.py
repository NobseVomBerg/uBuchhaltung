# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Rechnung, Angebot und Stundenzettel: Auch mit langen Angaben läuft nichts ineinander, aus der Seite oder in den Fuß – gemessen am fertigen PDF.

* jedes Feld für sich überlang: Es wird kleiner, bricht um oder endet mit „…“ (``pdf_text.fitted_lines``);
* eine Position, die länger ist als eine Seite, läuft Zeile für Zeile weiter; eine, die auf eine Seite passt, bleibt zusammen; die Kopfzeile der Tabelle steht nie allein;
* Menge und Einzelpreis nennen die Stellen, mit denen gerechnet wird.

Die Lage gewöhnlicher Belege halten die Schnappschüsse fest (``test_golden_invoice_outputs.py``, ``test_single_rate_snapshots.py``).
"""
import io
import json
import os
import re
import struct
import zlib

import pdfplumber
import pytest

import server.handlers as handlers
import userctx
from export import pdf_core
from export import pdf_document as D
from export.invoice_files import stored_invoice_document
from export.pdf_text import fitted_lines, fitted_size, text_width
from export.pdf_worktime import generate_worktime_pdf
from money import from_minor, multiply, round_minor, to_minor
from tests.document_helpers import write_file
from tests.invoice_world import run_sql, save_open, set_invoice_status
from tests.test_mixed_tax_mask import make_doc, world  # noqa: F401  (Fixture)

KINDS = ['invoice', 'quote']
LONG_NAME = 'Wohnungseigentümergemeinschaft Musterstraße 12 bis 18 vertreten durch die Hausverwaltung Beispiel'
MAIL = 'buchhaltung.und.rechnungswesen@schreibwaren-hoffmann.de'


def pdf_of(world, kind, doc_id):
    if kind == 'quote':
        return handlers.handle_quote_pdf_generate(doc_id)[0]
    result = handlers.handle_invoice_pdf_generate(doc_id)
    assert result['error'] is None, result
    return stored_invoice_document(world.db, doc_id)[0]


def runs(pdf):
    """Die Textstücke des PDF, wie sie gesetzt sind: ``(Seite, x0, x1, oben, unten, Größe, Text)`` – ``x1`` ohne das Leerzeichen am Ende"""
    found, cursor = [], 0
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        for number, page in enumerate(document.pages):
            for char in page.chars:
                last = found[-1] if found else None
                if last and last[0] == number and abs(last[3] - char['top']) < 0.01 and abs(last[5] - char['size']) < 0.01 and abs(char['x0'] - cursor) < 0.6:
                    last[2], last[6] = char['x1'] if char['text'].strip() else last[2], last[6] + char['text']
                else:
                    found.append([number, char['x0'], char['x1'], char['top'], char['bottom'], char['size'], char['text']])
                cursor = char['x1']
    return [run for run in found if run[6].strip()]


def trouble(pdf, right=D.RIGHT + D.OVERHANG + 1):
    """Was über den Rand läuft oder sich überdeckt"""
    found, bad = runs(pdf), []
    for number, one in enumerate(found):
        if one[1] < 39 or one[2] > right or one[3] < 5 or one[4] > 837:
            bad.append(f'über den Rand: {one[6]!r} ({one[1]:.0f}–{one[2]:.0f}, {one[3]:.0f}–{one[4]:.0f})')
        for other in found[number + 1:]:
            if (one[0] == other[0] and min(one[2], other[2]) - max(one[1], other[1]) > 1
                    and min(one[4], other[4]) - max(one[3], other[3]) > 0.15 * min(one[5], other[5])):
                bad.append(f'überdeckt: {one[6]!r} und {other[6]!r}')
    return bad


def printed(pdf):
    """Der ganze Text ohne jeden Leerraum – so zählt nicht, wo eine Angabe umbricht"""
    return ''.join(''.join(run[6].split()) for run in runs(pdf))


# ── Jedes Feld für sich überlang ─────────────────────────────────────────────────────────────

#: Feld → (Position, Spalten des Belegs, ob alles davon gedruckt ist)
LONG = {
    'gewöhnlich': ({}, {}, True),
    'Einheit in einem Wort': ({'unit': 'Quadratmeter'}, {}, True),
    'Einheit in zwei Wörtern': ({'unit': 'laufende Meter'}, {}, True),
    'Einheit mit 20 Zeichen': ({'unit': 'Unterrichtseinheiten'}, {}, True),
    'Einheit ohne Ende': ({'unit': 'Einheit ' * 30}, {}, False),
    'große Menge': ({'quantity': 1234567.89}, {}, True),
    'großer Preis': ({'unitPrice': 12345678.9}, {}, True),
    'Webadresse': ({'description': 'https://www.beispiel.example/' + 'pfad/' * 20}, {}, True),
    'Kunde': ({}, {'BuyerCompany': LONG_NAME}, True),
    'abweichender Name': ({}, {'BuyerName': LONG_NAME}, True),
    'Straße': ({}, {'BuyerStreet': LONG_NAME}, True),
    'Belegnummer': ({}, {'InvoiceNumber': 'RE-2026-000123-A-Nachtrag'}, True),
    'Belegnummer ohne Ende': ({}, {'InvoiceNumber': 'RE-2026-' * 20}, False),
    'Leistungsdatum als Text': ({}, {'DeliveryDate': 'Kalenderwochen 23 bis 26 und 28'}, True),     # Altbestand; die Maske nimmt nur ein Datum an
    'eigene Firma': ({}, {'SellerCompany': LONG_NAME}, True),
    'eigene Straße': ({}, {'SellerStreet': LONG_NAME}, True),
    'E-Mail': ({}, {'SellerEmail': MAIL}, True),
    'Telefon': ({}, {'SellerPhone': '+49 (0) 30 1234567-890 / mobil +49 170 1234567'}, True),
    'Bank': ({}, {'BankName': 'Vereinigte Volksbank Raiffeisenbank Beispielstadt-Musterland eG'}, True),
    'Steuernummer': ({}, {'SellerVATID': '12/345/67890 Finanzamt Beispielstadt-Nord'}, True),
}


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('field', list(LONG))
def test_no_long_value_runs_into_another_one_or_off_the_page(world, field, kind):
    position, columns, whole = LONG[field]
    line = {'position': 1, 'quantity': 1, 'unit': 'Stk.', 'description': 'Leistung mit einer Bezeichnung, die bis an den rechten Rand der Spalte reicht', 'unitPrice': 100.0, 'taxRate': 19}
    doc_id = make_doc(kind, world, [{**line, **position}], mixed=False)
    for column, value in columns.items():
        run_sql(world.db, f'UPDATE Invoices SET {column} = ? WHERE ID = ?', value, doc_id)

    pdf = pdf_of(world, kind, doc_id)

    assert trouble(pdf) == []
    if kind == 'quote' and ('BankName' in columns or 'DeliveryDate' in columns):                   # ein Angebot nennt keine Bank und nur ein lesbares Leistungsdatum
        return
    text = printed(pdf)
    for value in (*position.values(), *columns.values()):
        if isinstance(value, str) and whole:
            assert ''.join(value.split()) in text, field
    if not whole:
        assert '…' in text
    if 'quantity' in position:
        assert '1234567,89' in text
    if 'unitPrice' in position:
        assert text.count('12.345.678,90EUR') >= 2                     # Einzelpreis und Gesamt


@pytest.mark.parametrize('kind', KINDS)
def test_everything_long_at_once(world, kind):
    line = {'position': 1, 'quantity': 123456.78, 'unit': 'laufende Quadratmeter', 'description': f'{LONG_NAME} https://www.beispiel.example/' + 'pfad/' * 20, 'unitPrice': 1234567.89, 'taxRate': 19}
    doc_id = make_doc(kind, world, [line, {**line, 'position': 2}], mixed=False)
    run_sql(world.db, 'UPDATE Invoices SET BuyerCompany = ?, BuyerName = ?, BuyerCity = ?, BuyerStreet = ?, SellerCompany = ?, SellerStreet = ?, SellerEmail = ?, SellerPhone = ?, '
                      'BankName = ?, InvoiceNumber = ? WHERE ID = ?', *[LONG_NAME] * 6, MAIL, '+49 (0) 30 1234567-890 / mobil +49 170 1234567', LONG_NAME, 'RE-2026-000123-A-Nachtrag', doc_id)
    pdf = pdf_of(world, kind, doc_id)
    assert trouble(pdf) == [] and printed(pdf).count(''.join(LONG_NAME.split())) >= 5


def test_the_head_of_a_corrected_and_of_a_cancelled_invoice(world):
    """„Fassung: 2“ ist die letzte Zeile neben der Anschrift, „zu Rechnung Nr. … vom …“ steht unter dem Titel – auch neben einem langen Namen."""
    invoice_id = make_doc('invoice', world, [{'position': 1, 'quantity': 1, 'unit': 'Stk.', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19}], mixed=False)
    run_sql(world.db, 'UPDATE Invoices SET BuyerCompany = ?, InvoiceNumber = ? WHERE ID = ?', LONG_NAME, 'RE-2026-000123-A-Nachtrag', invoice_id)
    assert set_invoice_status(invoice_id, 'sent')[1]['success'] is True
    assert save_open(world, invoice_id, orderNumber='B-18')['success'] is True
    answer = json.loads(handlers.handle_invoice_cancel(json.dumps({'invoiceId': invoice_id, 'date': '2026-06-08'}).encode())[1])
    assert answer['success'] is True, answer
    for doc_id, words in ((invoice_id, ('Fassung:2', 'Rechnung')), (answer['storno_id'], ('Stornorechnung', 'zuRechnungNr.RE-2026-000123-A-Nachtragvom'))):
        pdf = stored_invoice_document(world.db, doc_id)[0]
        assert trouble(pdf) == [] and all(word in printed(pdf) for word in words), doc_id


def test_numbers_of_several_lines_push_the_title_down(world):
    """Zeitraum, lange Rechnungs- und Kundennummer und die Fassung füllen den Block neben dem Logo weiter als bis zum Titel."""
    number = 'RE-2026-000123-A-Nachtrag-42-Stellen-lang-'
    values = {'customer_number': number, 'version': 2}
    rows = [('Rechnungsdatum:', '2026-06-07'), ('Leistungszeitraum:', '2026-06-01'), ('', 'bis 2026-06-05'), ('Rechnungs-Nr.:', number), ('Kunden-Nr.:', values['customer_number']), ('Bestell-Nr.:', number),
            ('Fassung:', str(values['version']))]
    for count in range(1, len(rows) + 1):
        flow = D.PageFlow([[], [], []])
        flow.y = D.draw_letterhead(flow.ops, None, 'Rechnung', rows[:count], 'Eigene Firma GmbH', ['Malermeister Pinsel'], subtitle=f'zu Rechnung Nr. {number * 3} vom 07.06.2026')
        title = next(float(op.split()[5]) for op in flow.ops if '(Rechnung) Tj' in op)
        D.draw_item_table(flow, [position(1, 1)], tax_rate_pct='19', sum_net=100, tax_amount=19, sum_gross=119)
        pdf = pdf_core.build_multi_page_pdf(flow.finish())
        assert trouble(pdf) == [], count
        assert (title == D.ADDR_TOP) == (count < 5), (count, title)                                # ein gewöhnlicher Block lässt den Titel, wo er steht
        assert printed(pdf).count(number) >= 3 + (count > 3) + (count > 4) + (count > 5)


def test_only_a_long_subtitle_moves_the_table():
    """„zu Rechnung Nr. … vom …“ steht rechts neben der Anschrift: Auch neben einer Zeile Anschrift bleibt die Tabelle, wo sie ohne ihn stünde."""
    def below(address_lines, subtitle):
        return D.draw_letterhead([], None, 'Stornorechnung', [('Rechnungsdatum:', '2026-06-07')], '', ['Zeile'] * address_lines, subtitle=subtitle)
    for count in (1, 2, 3, 6):
        assert below(count, 'zu Rechnung Nr. 26R100 vom 07.06.2026') == below(count, None) == D.ADDR_TOP - 15 * count - 42
    assert below(1, f'zu Rechnung Nr. {"RE-2026-" * 20} vom 07.06.2026') < below(1, None)


def test_a_value_shrinks_before_it_wraps_and_wraps_before_it_ends():
    assert fitted_lines('kurz', 60, 9, 6.5, 3) == (['kurz'], 9) and fitted_lines('', 60, 9, 6.5, 3) == fitted_lines(None, 60, 9, 6.5, 3) == ([''], 9)
    assert fitted_lines('Quadratmeter', 42, 9, 6.5, 3) == (['Quadratmeter'], 6.5)                  # ein Wort bleibt ganz, solange eine kleinere Schrift hilft
    assert fitted_lines('laufende Meter', 42, 9, 6.5, 3) == (['laufende', 'Meter'], 9)             # am Wortrand umbrechen kostet keine Größe
    assert fitted_lines('eins zwei drei vier fünf', 30, 9, 9, 2) == (['eins', 'zwei…'], 9)
    lines, size = fitted_lines(MAIL, 120, 8, 6.5, 2)
    assert (lines, size) == (['buchhaltung.und.rechnungswesen@', 'schreibwaren-hoffmann.de'], 6.5)   # an einer Stelle, an der man eine Adresse trennt
    assert fitted_lines('info@blumenhaus-rosengarten.de', 80, 8, 8, 3)[0] == ['info@blumenhaus-', 'rosengarten.de']        # der Rest hinter dem „@“ passte nicht auf eine Zeile
    assert fitted_lines('Vereinigte-Volksbanken-Beispiel', 60, 8, 8, 3)[0] == ['Vereinigte-', 'Volksbanken-', 'Beispiel']
    for text in ('W' * 4000, 'wort ' * 4000, '@' * 50, 'a-' * 300):
        lines, size = fitted_lines(text, 70, 9, 6, 3)
        assert len(lines) == 3 and lines[-1].endswith('…') and all(text_width(line, size) <= 70 for line in lines), text[:9]
    assert fitted_size('1,00', 37, 9, 6) == 9 and fitted_size('1234567,89', 37, 9, 6) == 7 and fitted_size('9' * 40, 37, 9, 6) == 6


# ── Die Fußzeile ─────────────────────────────────────────────────────────────────────────────

def footer(columns):
    """``(Texte mit Lage, Höhe der Trennlinie)``"""
    ops, line_ops = [], []
    D.draw_footer_columns(ops, line_ops, columns)
    sizes = [float(op.split()[1]) for op in ops if op.endswith(' Tf')]
    cells = [(float(m[1]), float(m[2]), m[3].strip(), size) for (m, size) in zip((re.fullmatch(r'1 0 0 1 (\S+) (\S+) Tm \((.*)\) Tj', op) for op in ops if op.endswith(' Tj')), sizes)]
    return cells, float(line_ops[0].split()[1])


def test_the_line_above_the_footer_rises_with_the_rows_but_never_into_the_text():
    own = ['Eigene Firma GmbH', 'Hauptstr. 1', '10115 Berlin']
    ordinary, line = footer([own, [], []])
    assert line == 74 and [cell[1] for cell in ordinary] == [63, 52, 41]
    assert footer([[*own, 'Deutschland'], [], []])[1] == 74                                        # vier Zeilen haben Platz
    for rows, expected in ((5, 85), (6, 96), (7, 107), (8, 107), (20, 107)):
        cells, line = footer([['Zeile'] * rows, [], []])
        assert line == expected < D.PageFlow([]).bottom - 10 and len(cells) == rows
        assert cells[0][1] == line - 11 and cells[-1][1] >= 20, rows                               # die letzte bleibt auf der Seite


def test_the_footer_is_laid_out_once_per_document(monkeypatch):
    calls, real = [], D.draw_footer_columns
    monkeypatch.setattr(D, 'draw_footer_columns', lambda *args: calls.append(1) or real(*args))
    flow = D.PageFlow([['Eigene Firma GmbH'], [], []])
    for _ in range(4):
        flow.new_page()
    pages = flow.finish()
    assert len(calls) == 1 and len(pages) == 5 and all(page == pages[0] and '1 0 0 1 50.0 63.0 Tm (Eigene Firma GmbH) Tj' in page for page in pages)


def test_a_wrapped_value_stays_in_its_column_and_the_labels_stand_beside_the_first_line():
    cells, _line = footer([['Eigene Firma GmbH'], [('Tel.:', '030 1234567'), ('E-Mail:', MAIL), ('USt-IdNr.:', 'DE123456789')], [('IBAN:', 'DE89 3704 0044 0532 0130 00')]])
    contact = [cell for cell in cells if D.FOOTER_CONTACT_X <= cell[0] < D.FOOTER_BANK_X]
    assert [cell[2] for cell in contact] == ['Tel.:', '030 1234567', 'E-Mail:', 'buchhaltung.und.rechnungswesen@', 'schreibwaren-hoffmann.de', 'USt-IdNr.:', 'DE123456789']
    values = [cell for cell in contact if not cell[2].endswith(':')]
    assert len({cell[0] for cell in values}) == 1 and [cell[1] for cell in values] == [63, 52, 41, 30]          # vier Zeilen haben Platz: die Linie bleibt, wo sie war
    assert {cell[2]: cell[1] for cell in contact}['E-Mail:'] == 52 and {cell[2]: cell[1] for cell in contact}['USt-IdNr.:'] == 30
    assert [cell[3] for cell in values] == [8, 6.5, 6.5, 8]


# ── Die Positionstabelle ─────────────────────────────────────────────────────────────────────

def table(start, items, **over):
    """Die Tabelle ab der Höhe ``start`` setzen; je Seite ihre Texte ``(x, y, Text)``."""
    flow = D.PageFlow([[], [], []])
    flow.y = start
    values = {'tax_rate_pct': '19', 'sum_net': 100, 'tax_amount': 19, 'sum_gross': 119, **over}
    D.draw_item_table(flow, items, **values)
    return [[(float(m[1]), float(m[2]), m[3]) for m in re.finditer(r'1 0 0 1 (\S+) (\S+) Tm \((.*?)\) Tj', '\n'.join(ops))] for ops in flow.finish()]


def position(number, lines, **over):
    """Eine Position, deren Bezeichnung ``lines`` Zeilen hat"""
    return {'pos': number, 'quantity': 1, 'unit': 'Stk.', 'description': ';'.join(f'P{number}-{line}' for line in range(1, lines + 1)), 'price': 100, 'total': 100, **over}


def described(page):
    return [(y, text) for x, y, text in page if x == D.COL_DESC and re.fullmatch(r'P\d+-\d+', text)]


FRESH = 49                                                                                         # so viele Zeilen hat eine neue Seite unter der Kopfzeile


@pytest.mark.parametrize('lines', [1, 3, 4, 48, 49, 50, 54, 62, 98, 99, 150])
def test_every_line_of_a_position_is_printed_once_above_the_footer_wherever_the_table_begins(lines):
    """Über alle Anfänge der Tabelle auf der ersten Seite: Kein Text steht im Fuß, jede Zeile genau einmal und in der Reihenfolge, die Kopfzeile nie allein."""
    items = [position(1, 2), position(2, lines), position(3, 1)]
    expected = [f'P{number}-{line}' for number, count in ((1, 2), (2, lines), (3, 1)) for line in range(1, count + 1)]
    for start in range(120, 700, 7):
        pages = table(start, items)
        assert [text for page in pages for _y, text in described(page)] == expected, start
        for number, page in enumerate(pages):
            body = described(page)
            headers = [y for x, y, text in page if text == 'Bezeichnung']
            assert all(y >= 120 for y, _text in body) and len(headers) == bool(body), (start, number)
            assert not body or headers[0] - body[0][0] == 17, (start, number)                      # die erste Zeile gleich unter der Kopfzeile
        on = [[int(text.split('-')[1]) for _y, text in described(page) if text.startswith('P2-')] for page in pages]
        parts = [part for part in on if part]
        if lines <= FRESH:
            assert len(parts) == 1, start                                                          # was auf eine Seite passt, bleibt zusammen
        else:
            assert len(parts[0]) >= 4 and all(len(part) == FRESH for part in parts[1:-1]), start   # länger als eine Seite: ab vier Zeilen beginnt sie, wo sie an der Reihe ist


def test_the_figures_of_a_long_position_stand_once_beside_its_first_line():
    pages = table(300, [position(1, 120, unit='laufende Meter')])
    assert len(pages) >= 3
    first = [(x, text) for x, y, text in pages[0] if y == described(pages[0])[0][0]]
    assert [text for _x, text in first][:3] == ['1', '1,00', 'laufende'] and first[-1][1] == 'P1-1'
    assert sum(text == '100,00 EUR' for page in pages for _x, _y, text in page) == 2 + 1          # Einzelpreis, Gesamt und „Summe netto“


def test_a_unit_of_several_lines_pushes_the_next_position_down():
    page, = table(600, [position(1, 1, unit='laufende Meter'), position(2, 1)])
    rows = {text: y for x, y, text in page}
    assert rows['laufende'] == rows['P1-1'] and rows['laufende'] - rows['Meter'] == 13 and rows['P1-1'] - rows['P2-1'] == 26


def test_on_a_later_page_only_the_description_counts():
    """Die zweizeilige Einheit steht auf der ersten Seite: Läuft auf der letzten nur noch eine Zeile der Bezeichnung über, folgt die nächste Position gleich darunter."""
    items = [position(1, FRESH + 10, unit='laufende Meter'), position(2, 1)]
    for start in range(200, 700, 13):
        last = {text: y for y, text in described(table(start, items)[-1])}
        if len(last) == 2:
            assert last[f'P1-{FRESH + 10}'] - last['P2-1'] == 13
            break
    else:
        raise AssertionError('kein Anfang, bei dem genau eine Zeile überläuft')


@pytest.mark.parametrize('quantity, shown', [(1, '1,00'), (2.5, '2,50'), (0.125, '0,125'), (0.3333, '0,3333'), (1 / 3, '0,333333'), (0.1 + 0.2, '0,30'), (-1, '-1,00'), (None, '0,00'),
                                             (1234567.89, '1234567,89')])
def test_the_quantity_shows_the_decimals_it_has(quantity, shown):
    page, = table(600, [position(1, 1, quantity=quantity)])
    assert [text for x, y, text in page if x == D.COL_QTY and text != 'Menge'] == [shown]


@pytest.mark.parametrize('quantity, price, shown', [
    (1 / 3, 300, '0,333333'), (1 / 3, 30000, '0,3333333'), (0.3333333, 30000, '0,3333333'), (-1 / 3, 30000, '-0,3333333'), (1 / 3, -30000, '0,3333333'), (1 / 3, 1000000, '0,33333333'),
    (22 / 3, 95, '7,333333'), (1e-7, 1e9, '0,0000001')])
def test_the_quantity_has_as_many_decimals_as_the_total_needs(quantity, price, shown):
    """Ein Drittel von 30.000 € sind 10.000 €: Mit sechs Stellen stünde daneben eine Menge, die nur 9.999,99 € ergibt."""
    page, = table(600, [position(1, 1, quantity=quantity, price=price, total=from_minor(round_minor(multiply(to_minor(price), quantity), 2)))])
    assert [text for x, y, text in page if x == D.COL_QTY and text != 'Menge'] == [shown]


@pytest.mark.parametrize('price, shown', [(100, '100,00'), (0.035, '0,035'), (0.0351, '0,0351'), (12.5, '12,50'), (1234.5678, '1.234,5678'), (-50, '-50,00'), (-0.125, '-0,125'), (None, '0,00')])
def test_the_unit_price_shows_the_decimals_the_total_is_made_of(price, shown):
    page, = table(600, [position(1, 1, price=price, total=7)])
    assert f'{shown} EUR' in [text for _x, _y, text in page]


@pytest.mark.parametrize('unit', ['Pauschale', 'Kilogramm', 'Zentimeter', 'Leistungen', 'Std.', 'pausch.', ''])
def test_a_unit_that_has_its_room_keeps_its_size(unit):
    ops = D.PageFlow([[], [], []])
    ops.y = 600
    D.draw_item_table(ops, [position(1, 1, unit=unit, quantity=12345.67)], tax_rate_pct='19', sum_net=100, tax_amount=19, sum_gross=119)
    text = '\n'.join(ops.ops)
    assert f'/F1 9 Tf\n1 0 0 1 120.0 569.0 Tm ({unit}) Tj' in text and '/F1 9 Tf\n1 0 0 1 80.0 569.0 Tm (12345,67) Tj' in text


def test_a_wide_price_takes_its_room_from_the_description():
    words = 'Leistung mit einer Bezeichnung über mehrere Zeilen, die bis an den rechten Rand der Spalte reicht'
    ordinary, = table(600, [position(1, 1, description=words)])
    wide, = table(600, [position(1, 1, description=words, price=123456789.0123)])
    right = {name: max(x + text_width(text, 9) for x, y, text in page if x == D.COL_DESC and text in words) for name, page in (('ordinary', ordinary), ('wide', wide))}
    left_edge = min(x for x, y, text in wide if text == '123.456.789,0123 EUR')
    assert right['wide'] <= left_edge - 3 < right['ordinary'] <= D.COL_PRICE_R - 65


# ── Der Kopf des Stundenzettels ──────────────────────────────────────────────────────────────

def png(width, height):
    """Ein einfarbiges Bild (RGB)"""
    def chunk(name, data):
        return struct.pack('>I', len(data)) + name + data + struct.pack('>I', zlib.crc32(name + data))
    rows = zlib.compress((b'\0' + b'\x40\x80\x40' * width) * height)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) + chunk(b'IDAT', rows) + chunk(b'IEND', b'')


@pytest.mark.parametrize('size', [(200, 200), (400, 100), (50, 300), None], ids=['quadratisch', 'breit', 'hoch', 'ohne Logo'])
def test_the_head_of_the_timesheet_keeps_logo_and_names_apart_and_on_the_page(tmp_db, size):
    if size:
        write_file(os.path.join(userctx.user_subdir('logos'), 'logo.png'), png(*size))
    tmp_db.insert_contact(contact_type='own', entity_type='company', display_name=LONG_NAME, company_name=LONG_NAME, logo='data/logos/logo.png' if size else '')
    person = tmp_db.insert_contact(contact_type='employee', entity_type='person', display_name='Erika Probe-Beispiel', first_name='Erika', last_name='Probe-Beispiel')
    pdf = generate_worktime_pdf(tmp_db, person, '2026-03-01', '2026-03-31', store=False)[0]

    assert trouble(pdf, right=581) == []
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        page = document.pages[0]
        line = next(run for run in runs(pdf) if run[6].startswith('Person: '))
        assert 540 < line[2] < 556 if size is None else line[2] < 421                              # ohne Logo ist die ganze Breite frei
        assert line[6].startswith('Person: Erika Probe-Beispiel, Wohnungseigentümergemeinschaft Musterstraße') and line[6].endswith('…')
        assert len(page.images) == bool(size)
        for image in page.images:
            assert 0 < image['top'] and image['x1'] <= page.width - 14 and image['x0'] >= line[2] + 8
            assert abs((image['x1'] - image['x0']) / (image['bottom'] - image['top']) - size[0] / size[1]) < 0.02       # nicht verzerrt
