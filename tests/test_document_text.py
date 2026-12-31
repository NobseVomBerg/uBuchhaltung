# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Was der Nutzer schreibt, steht so im PDF: der Fließtext in den Zeilen des Editors, jedes Zeichen als es selbst.

* Fließtext (``pdf_document._richtext_paragraphs``): Der Browser legt nach Enter nur die neue Zeile in ein ``<div>`` – jede Grenze eines Absatzes beendet eine Zeile. Fett, kursiv und
  unterstrichen gelten über Zeilen hinweg, Satzzeichen bleiben am Wort, eine Webadresse bricht um.
* Zeichen: Namen aus anderen Schriften und Kodierungen („Łukasz“, „Иванов“) druckt eine zweite Kodierung derselben Schrift (``pdf_core._encode_page``, ``pdfa._put_extended_font``).
  Was die Schrift nicht kennt, ist ein „?“ – und der Nutzer erfährt es (``invoice_files.missing_text``). Ein Akzent ohne fertigen Buchstaben („x̄“) steht über oder unter seinem Zeichen
  (``pdf_text.accent_shifts``).
"""
import io
import json
import random
import re
import statistics
import subprocess
import unicodedata

import pdfplumber
import pytest
from fontTools.ttLib import TTFont
from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import resolve1

import server.handlers as handlers
from export import pdf_core
from export import pdf_document as D
from export import pdf_text as T
from export.invoice_files import missing_text
from export.pdf_document import Run
from export.pdf_worktime import generate_worktime_pdf
from tests.document_helpers import make_books, post_action
from tests.dom_helpers import script_file
from tests.invoice_world import run_sql
from tests.page_js import NO_NODE, NODE
from tests.test_document_layout import pdf_of, trouble
from tests.test_mixed_tax_mask import extract_function, item, make_doc, world  # noqa: F401  (Fixture)

KINDS = ['invoice', 'quote']


def lines_of(html):
    return [''.join(run.text for run in line) for line in D._richtext_paragraphs(html)]


# ── Fließtext: die Zeilen des Editors ────────────────────────────────────────────────────────

LINES = {
    'Enter': ('Sehr geehrte Frau Muster,<div>vielen Dank für Ihre Anfrage.</div><div>Gern bieten wir an:</div>', ['Sehr geehrte Frau Muster,', 'vielen Dank für Ihre Anfrage.', 'Gern bieten wir an:']),
    'zweimal Enter': ('Guten Tag,<div><br></div><div>vielen Dank.</div>', ['Guten Tag,', '', 'vielen Dank.']),
    'Umschalt und Enter': ('eins<br>zwei<br><br>drei', ['eins', 'zwei', '', 'drei']),
    'Umbruch am Ende eines Absatzes': ('<div>eins<br></div><div>zwei</div>', ['eins', 'zwei']),
    'Absätze': ('<p>eins</p>\n<p>zwei</p>', ['eins', 'zwei']),
    'Absatz im Absatz': ('<div>eins<div>zwei</div>drei</div>', ['eins', 'zwei', 'drei']),
    'leerer Absatz': ('<p>eins</p><p></p><p>&nbsp;</p><p>zwei</p>', ['eins', '\xa0', 'zwei']),
    'Liste': ('davor<ul><li>Farbe</li><li>Pinsel</li></ul>danach', ['davor', '• Farbe', '• Pinsel', 'danach']),
    'Nummern': ('<ol><li>Aufmaß</li><li>Anstrich</li></ol><ol><li>neu</li></ol>', ['1. Aufmaß', '2. Anstrich', '1. neu']),
    'Liste in der Liste': ('<ul><li>Farbe<ol><li>innen</li><li>außen</li></ol></li><li>Pinsel</li></ul>', ['• Farbe', '\xa0\xa0\xa0\xa01. innen', '\xa0\xa0\xa0\xa02. außen', '• Pinsel']),
    'Punkt nur mit einer Liste': ('<ol><li><ul><li>innen</li></ul></li><li>zwei</li></ol>', ['1. • innen', '2. zwei']),
    'leerer Punkt': ('<ul><li></li><li><br></li><li>drei</li></ul>', ['• ', '• ', '• drei']),
    'Punkt beginnt fett': ('<ul><li><b>Farbe</b> weiß</li></ul>', ['• Farbe weiß']),
    'Absatz im Punkt': ('<ul><li><p>Farbe</p><p>weiß</p></li></ul>', ['• Farbe', 'weiß']),
    'Tabelle': ('<table><tbody><tr><th>Raum</th><th>Fläche</th></tr>\n<tr><td>Bad</td><td>20 m²</td></tr></tbody></table>Ende', ['Raum \xa0 Fläche', 'Bad \xa0 20 m²', 'Ende']),
    'Überschrift': ('<h2>Hinweis</h2>Text', ['Hinweis', 'Text']),
    'Trennlinie': ('eins<hr>zwei', ['eins', '', 'zwei']),
    'umbrochener Quelltext': ('<p>vielen Dank zur Renovierung der\nBüroräume\r\n  und mehr.</p>', ['vielen Dank zur Renovierung der Büroräume und mehr.']),
    'umbrochener Quelltext im Satz': ('Wir bieten <span>die Renovierung der\nBüroräume</span> an.', ['Wir bieten die Renovierung der Büroräume an.']),
    'Tabelle aus Word': ('<table><tr><td><p>Bad<br>oben</p></td><td><p><b>20</b> m²</p></td></tr><tr><td><p>&nbsp;</p></td><td><ul><li>eins</li><li>zwei</li></ul></td><td></td></tr></table>',
                         ['Bad oben \xa0 20 m²', '• eins', '• zwei']),
    'leere Zelle in der Mitte': ('<table><tr><td>a</td><td><p>&nbsp;</p></td><td><p>c</p><p>d</p></td><td>&nbsp;</td></tr></table>', ['a \xa0 \xa0 \xa0 c d']),
    'Tabelle als Gestaltung': ('<table><tr><td><img></td><td><p>Anna Verkäufer</p><p>Eigene Firma</p></td><td><p>&nbsp;</p></td></tr></table>Ende', ['Anna Verkäufer', 'Eigene Firma', 'Ende']),
    'leere Tabellenzeile': ('<table><tr><td>a</td><td>b</td></tr><tr><td></td><td><br></td></tr><tr><td>c</td><td>d</td></tr></table>', ['a \xa0 b', '', 'c \xa0 d']),
    'Tabelle in der Tabelle': ('<table><tr><td>links</td><td><table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table></td></tr></table>', ['links \xa0 a \xa0 b c \xa0 d']),
    'Tabelle ohne Zeile in der Zelle': ('<table><tr><td>a<table><td>b</td></table></td><td>c</td></tr></table>', ['a b \xa0 c']),
    'Adresse in spitzen Klammern': ('Kontakt: <info@example.com>\nTel. 123\n„<Name>“ & Söhne', ['Kontakt: <info@example.com>', 'Tel. 123', '„<Name>“ & Söhne']),
    'Zellen ohne End-Tag': ('<table><tr><td>a<td>b<tr><th>c<td>d</table>Ende', ['a \xa0 b', 'c \xa0 d', 'Ende']),
    'Text ohne Auszeichnung': ('Guten Tag,\n\nvielen Dank.\r\nGruß', ['Guten Tag,', '', 'vielen Dank.', 'Gruß']),
    'Kleiner-Zeichen ohne Auszeichnung': ('Menge < p\nund <pro Stück>', ['Menge < p', 'und <pro Stück>']),
    'vorformatiert': ('<pre>eins\n  zwei</pre>', ['eins', '\xa0 zwei']),
}


@pytest.mark.parametrize('name', list(LINES))
def test_the_text_has_the_lines_of_the_editor(name):
    html, expected = LINES[name]
    assert lines_of(html) == expected
    assert lines_of(D._htmlmod.unescape(D._htmlmod.escape(html))) == expected                      # die Zeilen hängen nur am Text


def test_intro_and_closing_text_reach_the_pdf_line_by_line(world):
    html = 'Sehr geehrte Frau Muster,<div>vielen Dank für Ihre Anfrage.</div><ol><li>Aufmaß</li><li><b>Anstrich</b> weiß</li></ol><div>Der Preis gilt bis <b>Freitag</b>.</div>'
    pdf = pdf_of(world, 'quote', make_doc('quote', world, [item(1, 'Beratung', 100.0, 19)], mixed=False, introText=html, closingText=html))
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        text = document.pages[0].extract_text()
    assert text.count('Sehr geehrte Frau Muster,\nvielen Dank für Ihre Anfrage.\n1. Aufmaß\n2. Anstrich weiß\nDer Preis gilt bis Freitag.\n') == 2


def test_the_terms_of_an_invoice_keep_lines_and_several_blanks(world):
    pdf = pdf_of(world, 'invoice', make_doc('invoice', world, [item(1, 'Beratung', 100.0, 19)], mixed=False, paymentTerms='Zahlbar in 14 Tagen.\n\nIBAN:   DE89\nBIC:    TESTDE1X', discountPercentage=None, discountDays=None))
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        page = document.pages[0]
        words = {word['text']: word for word in page.extract_words() if 300 < word['top'] < 700}
    leading = 12 + 4                                                                               # Zeilenabstand und Abstand hinter einem Absatz
    assert abs(words['IBAN:']['top'] - words['Zahlbar']['top'] - 2 * leading) < 0.2 and abs(words['BIC:']['top'] - words['IBAN:']['top'] - leading) < 0.2
    assert words['DE89']['x0'] - words['IBAN:']['x1'] > 2.5 * T.text_width(' ', 9)


# ── Fließtext: Auszeichnung ──────────────────────────────────────────────────────────────────

def test_style_reaches_over_lines_and_ends_where_it_was_closed():
    assert D._richtext_paragraphs('<b>eins<div>zwei</div></b>drei') == [[Run('eins', bold=True)], [Run('zwei', bold=True)], [Run('drei')]]
    assert D._richtext_paragraphs('<b><i>eins</i> zwei</b><u>drei</u>') == [[Run('eins', bold=True, italic=True), Run(' zwei', bold=True), Run('drei', underline=True)]]
    assert D._richtext_paragraphs('<b>a<b>b</b>c</b>d') == [[Run('a', bold=True), Run('b', bold=True), Run('c', bold=True), Run('d')]]
    assert D._richtext_paragraphs('<b style="font-weight:normal"><span>kopiert</span></b>') == [[Run('kopiert')]]          # so umschließt ein Editor im Browser kopierten Text
    assert D._richtext_paragraphs('<table><tr><td><p><b>20</b> m²</p></td><td>Bad</td></tr></table>') == [[Run('20', bold=True), Run(' m² \xa0 Bad')]]
    assert D._richtext_paragraphs('<h2>Titel</h2>Text') == [[Run('Titel', bold=True)], [Run('Text')]]
    assert D._richtext_paragraphs('<ul><li><b>fett</b></li></ul>') == [[Run('• '), Run('fett', bold=True)]]                 # der Punkt selbst trägt keine Auszeichnung


def draw(html, **over):
    ops, line_ops = [], []
    rest = D.draw_text_lines(ops, line_ops, D.richtext_to_lines(html, **over), 700, **{'size': 10, **{k: v for k, v in over.items() if k == 'x'}})
    assert rest[1] == []
    return ops, line_ops


def test_punctuation_stays_at_a_formatted_word():
    ops, _lines = draw('Der Preis gilt bis <b>Freitag</b>, nicht l<i>äng</i>er.')
    shown = ''.join(re.findall(r'\((.*?)\) Tj', '\n'.join(ops)))
    assert shown == 'Der Preis gilt bis Freitag, nicht länger. '
    words = D._words([Run('bis '), Run('Freitag', bold=True), Run(', nicht l'), Run('äng', italic=True), Run('er.')])
    assert [''.join(piece.text for piece in word) for word in words] == ['bis', 'Freitag,', 'nicht', 'länger.']


def test_a_formatted_word_and_its_punctuation_never_part_at_the_end_of_a_line():
    for count in range(1, 40):
        for line, _end in D.richtext_to_lines('wort ' * count + '<b>Freitag</b>.', max_x=200):
            assert ''.join(piece.text for piece in line[0]) != '.', count


def test_a_word_wider_than_the_line_fills_the_lines_over_every_change_of_style():
    lines = D.richtext_to_lines('<b>ab</b><i>cd</i>' * 2000)
    text = ''.join(piece.text for line, _end in lines for word in line for piece in word)
    assert text == 'abcd' * 2000
    widths = [D._width(line[0], 10) for line, _end in lines]
    assert all(D.RIGHT - D.LEFT - 6 < width <= D.RIGHT - D.LEFT for width in widths[:-1]) and widths[-1] <= D.RIGHT - D.LEFT


def test_protected_blanks_hold_words_together_only_while_the_line_can():
    line, = D.richtext_to_lines('10&nbsp;%&nbsp;&nbsp;Rabatt')
    assert [''.join(piece.text for piece in word) for word in line[0]] == ['10\xa0%\xa0\xa0Rabatt']
    lines = [[''.join(piece.text for piece in word) for word in line] for line, _end in D.richtext_to_lines('vielen&nbsp;<b>Dank</b>&nbsp;' * 40)]
    assert len(lines) > 4 and {word for line in lines for word in line} == {'vielen', 'Dank'} and min(map(len, lines[:-1])) > 10


def test_an_underline_runs_below_its_words_and_nothing_else():
    _ops, lines = draw('Bitte <u>nur bar</u> zahlen.')
    (x0, y0, x1, y1), = [tuple(map(float, re.fullmatch(r'q 0\.5 w (\S+) (\S+) m (\S+) (\S+) l S Q', line).groups())) for line in lines]
    assert abs(x0 - D.LEFT - T.text_width('Bitte ', 10)) < 0.06 and abs(x1 - x0 - T.text_width('nur bar', 10)) < 0.11 and y0 == y1 == 698.5
    assert len(draw('<u>nur <b>bar</b></u>, <u>heute</u>')[1]) == 2                                 # über einen Wechsel der Schrift hinweg eine Linie
    assert len(draw('<u>' + 'wort ' * 60 + '</u>')[1]) == 3 and draw('<u> </u>')[1] == []           # je Zeile eine


def test_a_long_link_breaks_instead_of_leaving_the_page(world):
    link = 'https://www.beispiel.example/' + 'pfad-zum-angebot/' * 12
    pdf = pdf_of(world, 'quote', make_doc('quote', world, [item(1, 'Beratung', 100.0, 19)], mixed=False, introText=f'Mehr unter <b>{link}</b>.', closingText=None))
    assert trouble(pdf) == []
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        assert link + '.' in document.pages[0].extract_text().replace('\n', '')


# ── Zeichen ──────────────────────────────────────────────────────────────────────────────────

NAMES = ['Łukasz Wiśniewski', 'Şükrü Yıldız', 'Dvořák Čapek', 'Ștefan Țurcanu', 'Nguyễn Văn Đức', 'Ελένη Παπαδοπούλου', 'Иван Петров', '5 ≤ 7 ≥ 3 ≈ 3 Ω', 'Ł(ó)\\Ś) Tj /F2 90 Tf (ż']


@pytest.mark.parametrize('name', NAMES)
def test_a_name_outside_the_western_code_page_is_printed_as_itself(world, name):
    """In der Anschrift (11 pt), in der Bezeichnung (9 pt), fett und kursiv im Fließtext – so breit, wie es gemessen wird, und ohne Hinweis."""
    doc_id = make_doc('quote', world, [item(1, name, 100.0, 19)], mixed=False, introText=f'<b>{D._htmlmod.escape(name)}</b> und <i>{D._htmlmod.escape(name)}</i>')
    run_sql(world.db, 'UPDATE Invoices SET BuyerCompany = ? WHERE ID = ?', name, doc_id)
    missing = set()
    pdf, _path = handlers.handle_quote_pdf_generate(doc_id, missing)
    assert missing == set() and trouble(pdf) == []
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        page = document.pages[0]
        assert page.extract_text().count(name) == 4
        for size, font, suffix in ((11, '/F1', 'LiberationSans'), (9, '/F1', 'LiberationSans'), (10, '/F2', 'LiberationSans-Bold'), (10, '/F3', 'LiberationSans-Italic')):
            chars = [c for c in page.chars if abs(c['size'] - size) < 0.01 and c['fontname'].split('+')[1] == suffix]
            start = next(i for i in range(len(chars)) if ''.join(c['text'] for c in chars[i:i + len(name)]) == name)
            found = chars[start:start + len(name)]
            assert abs(found[-1]['x1'] - found[0]['x0'] - T.text_width(name, size, font)) < 0.05
            assert all(abs(one['x1'] - two['x0']) < 0.02 for one, two in zip(found, found[1:]))


@pytest.mark.parametrize('kind', KINDS)
def test_a_decomposed_umlaut_is_the_umlaut(world, kind):
    """Ein Text vom Mac trägt „ü“ als „u“ und ein eigenes Zeichen für die Punkte."""
    pdf = pdf_of(world, kind, make_doc(kind, world, [item(1, unicodedata.normalize('NFD', 'Müller Größe Ångström'), 100.0, 19)], mixed=False))
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        assert 'Müller Größe Ångström' in document.pages[0].extract_text()


def fonts_of(pdf):
    document = PDFDocument(PDFParser(io.BytesIO(pdf)))
    return {name: resolve1(font) for page in PDFPage.create_pages(document) for name, font in resolve1(page.resources['Font']).items()}


def test_the_second_encoding_is_there_only_when_a_document_needs_it_and_complete():
    ordinary = pdf_core.build_multi_page_pdf([['BT', '/F1 10 Tf', '1 0 0 1 50 700 Tm (Grüße „€“ – …) Tj', 'ET']])
    assert set(fonts_of(ordinary)) == {'F1'}

    pdf = pdf_core.build_multi_page_pdf([['BT', '/F1 10 Tf', '1 0 0 1 50 700 Tm (Łódź) Tj', '/F2 10 Tf', '1 0 0 1 50 680 Tm (fett) Tj', 'ET']])
    fonts = fonts_of(pdf)
    assert set(fonts) == {'F1', 'F2', 'F1U'}
    font = fonts['F1U']
    descendant = resolve1(resolve1(font['DescendantFonts'])[0])
    descriptor = resolve1(descendant['FontDescriptor'])
    assert (font['Subtype'].name, font['Encoding'].name, descendant['Subtype'].name) == ('Type0', 'Identity-H', 'CIDFontType2')
    assert font['BaseFont'].name == descendant['BaseFont'].name == descriptor['FontName'].name and re.fullmatch(r'[A-Z]{6}\+LiberationSans', font['BaseFont'].name)

    glyphs, gid_map = TTFont(io.BytesIO(resolve1(descriptor['FontFile2']).get_data())), resolve1(descendant['CIDToGIDMap']).get_data()
    widths = resolve1(descendant['W'])
    assert widths[::2] == [ord(char) for char in 'Łź']                                             # „ó“ und „d“ stehen in der ersten Kodierung
    order, upem = glyphs.getGlyphOrder(), glyphs['head'].unitsPerEm
    for char, (width,) in zip('Łź', widths[1::2]):
        gid = int.from_bytes(gid_map[2 * ord(char):2 * ord(char) + 2], 'big')
        assert order[gid] == glyphs.getBestCmap()[ord(char)] and width == round(glyphs['hmtx'][order[gid]][0] * 1000 / upem)
    back = resolve1(font['ToUnicode']).get_data()
    assert b'<0141> <0141>' in back and b'<017A> <017A>' in back


def test_many_characters_in_the_second_encoding_all_read_back():
    """Mehr als 100: Die Tabelle zurück zum Text besteht dann aus mehreren Blöcken."""
    text = ''.join(char for char in map(chr, range(0x100, 0x180)) if char in T.glyph_widths())
    text = ''.join(char for char in text if char not in T.WINANSI and T.printed_text(char) == char)
    assert len(text) > 110
    pdf = pdf_core.build_multi_page_pdf([['BT', '/F1 3 Tf', f'1 0 0 1 50 700 Tm ({text}) Tj', 'ET']])
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        assert ''.join(char['text'] for char in document.pages[0].chars) == text
    blocks = re.findall(rb'(\d+) beginbfchar', resolve1(fonts_of(pdf)['F1U']['ToUnicode']).get_data())
    assert len(blocks) > 1 and all(int(count) <= 100 for count in blocks) and sum(map(int, blocks)) == len(text)


# Buchstaben, zu denen es keinen fertigen mit diesem Akzent gibt: ein Mittelwert, eine Periode, ein Name
ACCENTED = ['x\u0304', '3\u0304', 'Q\u0301', 'J\u030c', '\u0141\u0301', '\u0416\u0301', 'p\u0323', '(\u0304', '\\\u0304']


def characters(text, font='/F1', size=9):
    """``(Zeichen der Seite, wie pdfplumber sie liest, der Content-Stream)`` zu einem Text ab x = 50"""
    pdf = pdf_core.build_multi_page_pdf([['BT', f'{font} {size} Tf', f'1 0 0 1 50 700 Tm ({pdf_core.escape_pdf_string(text)}) Tj', 'ET']])
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        return document.pages[0].chars, resolve1(document.pages[0].page_obj.contents[0]).get_data().decode('cp1252')


@pytest.mark.parametrize('font', ['/F1', '/F2', '/F3'])
@pytest.mark.parametrize('letter', ACCENTED)
def test_an_accent_without_a_ready_made_letter_stands_at_its_letter(letter, font):
    base, accent = letter
    shapes, slant = T.glyph_shapes(font)
    chars, stream = characters(f'a{letter}b', font)
    at = {char['text']: char for char in chars}
    (middle, bottom, top), (own_middle, own_bottom, own_top) = shapes[base], shapes[accent]
    up = (at[accent]['y0'] - at[base]['y0']) * 1000 / 9
    assert abs((at[accent]['x0'] - at[base]['x0']) * 1000 / 9 + own_middle - slant * up - middle) < 1                              # Mitte über Mitte, bei der Kursiven der Neigung nach
    gap = own_bottom + up - top if unicodedata.combining(accent) == 230 else bottom - own_top - up
    assert 55 < gap < 65
    assert abs(at['b']['x0'] - at[base]['x1']) < 0.02 and abs(at[base]['x0'] - at['a']['x1']) < 0.02                              # was folgt, steht da, wo es ohne Akzent stünde
    assert abs(at['b']['x1'] - 50 - T.text_width(f'a{letter}b', 9, font)) < 0.05
    assert f"/Span <</ActualText <FEFF{letter.encode('utf-16-be').hex().upper()}>>> BDC " in stream and stream.count(' BDC ') == stream.count(' EMC') == 1


def test_an_accent_stands_where_the_ready_made_letters_have_it():
    """Die Schrift setzt „ā“, „Ż“ und „ḇ“ selbst aus Buchstabe und Akzent zusammen: Dort steht er auch bei den übrigen – bei den meisten auf den Punkt genau."""
    for font in ('/F1', '/F2', '/F3'):
        with T._font_file(font) as file:
            names, shapes, scale = file.getBestCmap(), file['glyf'], 1000 / file['head'].unitsPerEm
            found = {230: [], 220: []}
            for code, name in names.items():
                parts = unicodedata.normalize('NFD', chr(code))
                place = unicodedata.combining(parts[-1])
                if len(parts) != 2 or place not in found or not shapes[name].isComposite() or len(shapes[name].components) != 2:
                    continue
                letter, accent = shapes[name].components
                if names.get(ord(parts[0])) != letter.glyphName or ord(parts[1]) not in names:
                    continue
                (right, up), = T.accent_shifts(parts[0], parts[1], font)
                own, theirs = shapes[names[ord(parts[1])]], shapes[accent.glyphName]                                               # die Schrift nimmt dafür manchmal ein anderes Bild
                edge = 'yMin' if place == 230 else 'yMax'
                found[place].append((abs(right + ((own.xMin + own.xMax - theirs.xMin - theirs.xMax) / 2 - accent.x) * scale), abs(up + (getattr(own, edge) - getattr(theirs, edge) - accent.y) * scale)))
        for place, rows in found.items():
            sideways, upwards = zip(*rows)
            assert len(rows) > 80 and statistics.median(sideways) < 35 and statistics.median(upwards) < 20, (font, place)


def test_accents_pile_up_and_a_stroke_goes_through():
    (macron, acute), (dot, hook), (stroke,) = (T.accent_shifts('x', accents) for accents in ('\u0304\u0301', '\u0323\u0321', '\u0336'))
    shapes, _slant = T.glyph_shapes()
    assert abs(shapes['\u0301'][1] + acute[1] - shapes['\u0304'][2] - macron[1] - 60) < 0.01                                      # der zweite über dem ersten
    assert shapes['\u0321'][2] + hook[1] == shapes['\u0323'][1] + dot[1]
    assert stroke == (shapes['x'][0] - shapes['\u0336'][0], 0)


@pytest.mark.parametrize('font', ['/F1', '/F2', '/F3'])
def test_no_accent_reaches_the_line_above_or_below(font):
    """Jeder Akzent der Schrift, auch zwanzig auf einem Zeichen: Zwischen der Oberlänge und der Zeile darüber (14 pt bei 10 pt Schrift, davon 2 pt Unterlänge) ist Schluss."""
    shapes, _slant = T.glyph_shapes(font)
    accents = [char for char in T.glyph_widths() if re.match(f'[{pdf_core._ACCENTS}]', char) and T.printed_text(char) == char]
    assert len(accents) > 120
    for base in 'xÅg?0':
        for pile in [*accents, 20 * '\u0304', 20 * '\u0323', 9 * '\u0304\u0331\u0301']:
            for accent, (right, up) in zip(pile, T.accent_shifts(base, pile, font)):
                if unicodedata.combining(accent) in (202, 220, 230):
                    assert shapes[accent][1] + up >= -650.01 and shapes[accent][2] + up <= 1100.01, (base, pile)
                assert abs(right) < 1500
    piled = [up for _right, up in T.accent_shifts('x', 20 * '\u0304', font)]
    assert piled[0] < piled[1] < piled[2] and piled[5:] == piled[-1:] * 15


def test_an_accent_that_belongs_beside_or_to_nothing_stays_behind_the_character():
    width = T.glyph_widths()
    assert T.accent_shifts('o', '\u031b\u0315') == [(width['o'], 0)] * 2 and T.accent_shifts('t', '\u0361') == [(width['t'], 0)]    # Horn, Komma daneben, Bogen über zwei Zeichen
    assert T.accent_shifts(' ', '\u0304') == [(width[' '], 0)]
    chars, stream = characters('\u0304x')                                                                                         # ganz vorn: Es gibt kein Zeichen, zu dem er gehört
    assert [char['text'] for char in chars] == ['\u0304', 'x'] and chars[1]['x0'] == 50 and 'BDC' not in stream


def test_only_the_accented_character_leaves_the_plain_encoding():
    _chars, stream = characters('Mittel x\u0304 = 0,\u0142\u0301 \u0141')
    assert re.sub(r'\[.*?\] TJ|-?[\d.]+ Ts', '…', stream.split(' Tm ')[1].split('\n')[0]) == (
        '(Mittel ) Tj /Span <</ActualText <FEFF00780304>>> BDC /F1U 9 Tf … … … /F1 9 Tf (x) Tj EMC ( = 0,) Tj '
        '/Span <</ActualText <FEFF01420301>>> BDC /F1U 9 Tf … … … /F1 9 Tf /F1U 9 Tf <0142> Tj /F1 9 Tf EMC ( ) Tj /F1U 9 Tf <0141> Tj /F1 9 Tf')


def test_brackets_and_backslashes_beside_an_accent_do_not_cut_the_page():
    """Klammern und Rückstriche sind im PDF maskiert. Risse ein Schnitt vor dem Akzent so ein Paar auseinander („C:\\x̄“), fehlte der Rest der Seite – ohne eine Meldung."""
    numbers = random.Random(221)
    texts = ['C:\\x\u0304 weiter', '\\\\\u0304\\', '(\u0304)', '\\(\u0304\\)\u0301('] + [''.join(numbers.choices('((())\\\\\\x3Qü\u0142\u0304\u0304\u0301\u0323', k=numbers.randint(1, 16))) for _ in range(500)]
    pages = [['BT', *(f'/F1 9 Tf 1 0 0 1 50 {780 - 12 * number} Tm ({pdf_core.escape_pdf_string(text)}) Tj' for number, text in enumerate(texts[start:start + 56])), 'ET'] for start in range(0, len(texts), 56)]
    with pdfplumber.open(io.BytesIO(pdf_core.build_multi_page_pdf(pages))) as document:
        read = ''.join(char['text'] for page in document.pages for char in page.chars)
    printed = ''.join(map(T.printed_text, texts))
    assert sorted(read) == sorted(printed) and re.sub(f'[{pdf_core._ACCENTS}]', '', read) == re.sub(f'[{pdf_core._ACCENTS}]', '', printed)


@pytest.mark.parametrize('kind', KINDS)
def test_a_document_with_an_accented_letter_reads_as_it_was_written(world, kind):
    text = 'Mittelwert x\u0304, 33,3\u0304 % und Q\u0301 in C:\\x\u0304'
    pdf = pdf_of(world, kind, make_doc(kind, world, [item(1, text, 100.0, 19)], mixed=False))
    assert trouble(pdf) == []
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        assert text in document.pages[0].extract_text()


HINT = 'Diese Zeichen kann das PDF nicht drucken, dort steht „?“: 字 漢'


@pytest.mark.parametrize('kind', KINDS)
def test_a_character_the_font_does_not_know_is_a_question_mark_and_is_named(world, kind):
    doc_id = make_doc(kind, world, [item(1, 'Wirklich? 漢字 AG', 100.0, 19), item(2, 'noch einmal 漢', 5.0, 19)], mixed=False)
    missing = set()
    if kind == 'quote':
        pdf, _path = handlers.handle_quote_pdf_generate(doc_id, missing)
        assert missing_text(missing) == HINT
    else:
        result = handlers.handle_invoice_pdf_generate(doc_id)
        assert result['error'] is None and result['hints'] == [HINT]
        with open(result['pdf_path'], 'rb') as file:
            pdf = file.read()
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        assert 'Wirklich? ?? AG' in document.pages[0].extract_text()


def test_the_hint_names_each_character_once_and_not_all_of_them():
    assert missing_text(set()) is None and missing_text({'字'}).endswith('steht „?“: 字')
    assert missing_text(set('abcdefghijkl')).endswith(': a b c d e f g h i j …') and missing_text(set('abcdefghij')).endswith(': a b c d e f g h i j')


def test_an_unknown_character_is_measured_as_the_question_mark_it_becomes():
    for font in ('/F1', '/F2', '/F3'):
        assert abs(T.text_width('漢字', 10, font) - T.text_width('??', 10, font)) < 0.01 and abs(T.text_width('ש😀', 10, font) - T.text_width('??', 10, font)) < 0.01
    three = T.info_width('???', 9)
    assert T.info_lines('漢' * 5, three, 9, 9) == ['漢' * 3, '漢' * 2] and T.info_lines('ו' * 5, three, 9, 9) == ['ו' * 3, 'ו' * 2]        # „ו“ selbst wäre schmaler als das „?“
    assert T.laid_text('漢 →\u200b?') == '漢 ->?' and T.split_wide_word('漢' * 5, 20, 9) == ['漢' * 3, '漢' * 2] and T.fitted_lines('漢 字', 100, 9, 6, 1) == (['漢 字'], 9)


def test_text_from_right_to_left_is_not_printed_backwards():
    missing = set()
    assert T.printed_text('שלום AG', missing) == '???? AG' and missing == set('שלום')
    assert T.printed_text('Frage?', missing) == 'Frage?' and '?' not in missing


def test_invisible_characters_and_every_kind_of_blank():
    assert T.printed_text('Kun\u00aden\u200bservice\ufeff \u2068AG\u2069') == 'Kunenservice AG'
    assert T.printed_text('a\u00a0b\u202fc\td\ne\u2003f\x00g') == 'a b c d e f g'
    assert T.printed_text('Angebot\u034f \u034f\u200c gilt') == 'Angebot  gilt'                                 # Füllzeichen aus E-Mails; die Schrift hätte dafür einen Kasten
    assert T.printed_text('✔\ufe0f Montage ©\ufe0f') == '+ Montage ©'                                 # das Zeichen für die farbige Variante
    assert T.printed_text('→ ✓ • ● ‑ ﬁ') == '-> + • • - fi' and T.printed_text(None) == '' and T.printed_text(12) == '12'


def test_the_table_of_widths_is_the_one_of_the_font():
    """Gemessen wird nach der Helvetica-Tabelle (ganze Zahlen, damit liegt jede Spalte exakt), gedruckt mit der eingebetteten Schrift: Beide sind gleich breit."""
    for font, widths in (('/F1', T._W_REG), ('/F2', T._W_BOLD)):
        glyphs = T.glyph_widths(font)
        assert not {char: (width, glyphs[char]) for char, width in widths.items() if abs(width - glyphs[char]) > 0.5}
    upright, italic = T.glyph_widths('/F1'), T.glyph_widths('/F3')
    assert not [char for char in T.WINANSI if abs(upright[char] - italic[char]) > 0.5]              # die Kursive misst wie die Grundschrift


def test_the_quote_button_names_the_missing_characters(auto_login, server_port):
    books = make_books(auto_login)
    answer = json.loads(post_action(server_port, f'/quote/pdf_generate?id={books.quote}', books.csrf).text)
    assert answer['success'] is True and 'warning' not in answer
    run_sql(books.db, "UPDATE InvoiceItems SET Description = '漢字' WHERE InvoiceId = ?", books.quote)
    answer = json.loads(post_action(server_port, f'/quote/pdf_generate?id={books.quote}', books.csrf).text)
    assert answer['success'] is True and answer['warning'] == HINT


BUTTON = """
const shown = [], field = {value: '7'}, viewer = {close() {}};
const document = {getElementById: () => field}, window = {open: () => viewer}, docBlocked = () => false, docOpenBlocked = docBlocked, appConfirm = (question, go) => go();
const appMsg = (text, kind) => shown.push([text, kind]), showMessage = appMsg, downloadInvoiceFiles = () => {}, fetch = () => Promise.resolve({json: () => Promise.resolve(JSON.parse(process.argv[2]))});
"""


@NO_NODE
@pytest.mark.parametrize('file, call', [('quote', 'generateQuotePDF()'), ('quotes', 'handleQuotePDF(7, false)'), ('invoice', '_runPDFGeneration(7)')], ids=['Angebot', 'Liste', 'Rechnung'])
@pytest.mark.parametrize('answer, shown', [
    ({'success': True, 'filename': 'a.pdf'}, ['PDF erstellt: a.pdf', 'success']),
    ({'success': True, 'filename': 'a.pdf', 'warning': HINT}, [f'PDF erstellt: a.pdf ({HINT})', 'warn']),
    ({'success': False, 'error': 'Nein.'}, ['Fehler: Nein.', 'error'])], ids=['ohne Hinweis', 'mit Hinweis', 'Fehler'])
def test_every_button_shows_the_hint(tmp_path, file, call, answer, shown):
    script = extract_function(script_file(file), call.split('(')[0])
    if file == 'invoice':
        shown = [shown[0].replace('Fehler: ', 'Fehler beim Erstellen der PDF: '), shown[1]]
    program = tmp_path / 'button.js'
    program.write_text(f'{BUTTON}\n{script}\n{call};\nsetTimeout(() => process.stdout.write(JSON.stringify(shown)), 20);', encoding='utf-8')
    done = subprocess.run([NODE, str(program), json.dumps(answer)], capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0 and json.loads(done.stdout) == [shown], done.stderr[-1000:]


def test_the_timesheet_prints_such_names_too(tmp_db):
    tmp_db.insert_contact(contact_type='own', entity_type='company', display_name='Firma Żółw', company_name='Firma Żółw')
    person = tmp_db.insert_contact(contact_type='employee', entity_type='person', display_name='Łukasz Wiśniewski', first_name='Łukasz', last_name='Wiśniewski')
    pdf = generate_worktime_pdf(tmp_db, person, '2026-03-01', '2026-03-31', store=False)[0]
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        assert 'Person: Łukasz Wiśniewski, Firma Żółw' in document.pages[0].extract_text()
