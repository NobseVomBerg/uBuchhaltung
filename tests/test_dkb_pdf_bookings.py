# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Leser der DKB-Auszüge (PDF) verfälscht keine Buchung still:

* Ein Buchungskopf ohne lesbaren Betrag ist keine Buchung – aber die Buchungen danach behalten ihre eigene Spalte (Belastung oder Gutschrift),
  und der Auszug trägt den Befund ``unparsed``.
* Empfänger und Zweck enden erst an einem technischen Feld (``IBAN: …``, ``BIC: …``, ``EREF+…``), nie mitten in einem Wort, das zufällig die
  Buchstaben eines Feldnamens enthält.

Namen, Beträge und Daten sind erfundene Testwerte; die IBAN ist die erlaubte Test-IBAN.
"""
import time

import pytest

from importers.document_parser import _DKB_FIELDS, _DKB_FIELDS_OF_A_BOOKING, DocumentParser, _dkb_cut_fields, _dkb_page_lines
from importers.pdftext import IBAN_LENGTHS, foreign_iban, iban_checks
from tests.test_dkb_pdf_dates import DEBIT, credit, read
from export.pdf_core import build_multi_page_pdf, escape_pdf_string
from tests.test_statement_read_isolated import dkb_pdf
from tests.test_wiso_csv_amounts import _Page

NO_AMOUNT = ('07.01.', 'Lastschrift', 'k.A.', 'S', ['Ohne Betrag GmbH'])
SMALL_DEBIT = ('09.01.', 'Lastschrift', '50,00', 'S', ['Muster Strom AG'])


def amounts(result):
    return [(t['date'], t['amount'], t['recipient']) for t in result['transactions']]


# ── Buchungskopf ohne lesbaren Betrag ────────────────────────────────────────

def test_a_header_without_an_amount_does_not_shift_the_columns_of_the_bookings_after_it(tmp_path):
    result = read(tmp_path, dkb_pdf([DEBIT, NO_AMOUNT, credit('08.01.'), SMALL_DEBIT], closing='1.129,50'))
    assert amounts(result) == [('2016-01-06', -120.5, 'Musterhaendler GmbH'), ('2016-01-08', 300.0, 'Beispiel Kunde GmbH'),
                               ('2016-01-09', -50.0, 'Muster Strom AG')]
    assert result['warnings'] == ['unparsed']                      # gemeldet; die gelesenen Buchungen ergeben den Schlusssaldo


def test_two_headers_without_an_amount_are_reported_once(tmp_path):
    again = ('08.01.', 'Gutschrift', 'offen', 'H', ['Noch ohne Betrag KG'])
    result = read(tmp_path, dkb_pdf([DEBIT, NO_AMOUNT, again, credit('08.01.'), SMALL_DEBIT], closing='1.129,50'))
    assert [t['amount'] for t in result['transactions']] == [-120.5, 300.0, -50.0] and result['warnings'] == ['unparsed']


def test_a_header_without_an_amount_before_the_first_booking_of_the_statement_is_reported(tmp_path):
    """Vor der ersten Buchung des Auszugs gibt es keine Buchung, die so eine Zeile fortsetzen könnte: Sie fiele sonst still weg."""
    result = read(tmp_path, dkb_pdf([NO_AMOUNT, credit('08.01.'), SMALL_DEBIT], closing='1.250,00'))
    assert amounts(result) == [('2016-01-08', 300.0, 'Beispiel Kunde GmbH'), ('2016-01-09', -50.0, 'Muster Strom AG')]
    assert result['warnings'] == ['unparsed']


def test_a_statement_whose_headers_all_carry_an_amount_has_no_finding(tmp_path):
    result = read(tmp_path, dkb_pdf([DEBIT, credit('08.01.'), SMALL_DEBIT], closing='1.129,50'))
    assert [t['amount'] for t in result['transactions']] == [-120.5, 300.0, -50.0] and result['warnings'] == []


def test_the_page_reader_names_the_problem_and_keeps_the_columns():
    """Dasselbe an der Seite selbst (Text und Wortpositionen): Die dritte Zeile steht in der Gutschrift-Spalte und bleibt eine Gutschrift."""
    text = ('Kontoauszug Nummer 004 / 2016\n04.01. 04.01. Lastschrift 10,00\nMuster AG\n05.01. 05.01. Lastschrift unlesbar\nOhne Betrag GmbH\n'
            '06.01. 06.01. Gutschrift 300,00\nBeispiel Kunde GmbH\n')
    words = [{'text': '04.01.', 'x0': 30, 'top': 200}, {'text': '10,00', 'x0': 420, 'top': 200},
             {'text': '05.01.', 'x0': 30, 'top': 220},
             {'text': '06.01.', 'x0': 30, 'top': 240}, {'text': '300,00', 'x0': 520, 'top': 240}]
    problems = []
    rows, continuation = DocumentParser.__new__(DocumentParser)._parse_dkb_page(_Page(text, words), 2016, 2016, problems)
    assert [(r['date'], r['amount']) for r in rows] == [('2016-01-04', -10.0), ('2016-01-06', 300.0)]
    assert problems == ['unparsed'] and continuation == []


# ── Empfänger und Zweck ──────────────────────────────────────────────────────

@pytest.mark.parametrize('details', [
    ['Bickel Haustechnik GmbH', 'Rechnung 4711'],                       # „Bic…“ am Wortanfang
    ['Musterhaendler GmbH', 'Kaffee Arabica Lieferung 12'],             # „…bic…“ mitten im Wort
    ['Taxi Bandit Berlin', 'Fahrt 3'],                                  # „…i Ban…“ über zwei Wörter
    ['Musterhaendler GmbH', 'Kundenref: 12 zur Rechnung 8'],            # „…ref:“ am Wortende
    ['Musterhaendler GmbH', 'Neue IBAN beachten, siehe Schreiben'],     # das Wort allein, ohne IBAN dahinter
])
def test_recipient_and_purpose_are_not_cut_inside_a_word(tmp_path, details):
    result = read(tmp_path, dkb_pdf([('06.01.', 'Lastschrift', '120,50', 'S', details)], closing='879,50'))
    booking, = result['transactions']
    assert (booking['recipient'], booking['reference'], booking['amount']) == (details[0], details[1], -120.5)
    assert booking['warnings'] == [] and result['warnings'] == []


@pytest.mark.parametrize('fields', [
    ['IBAN: DE89 3704 0044 0532 0130 00 BIC: TESTDEFFXXX'],
    ['IBAN: DE89 3704 0044 0532 0130 00', 'BIC: TESTDEFFXXX', 'EREF+4711'],
    ['EREF+4711 MREF+12', 'CRED+DE98ZZZ09999999999'],
    ['SVWZ+Abschlag'],
])
def test_the_technical_fields_behind_the_purpose_are_still_cut_off(tmp_path, fields):
    result = read(tmp_path, dkb_pdf([('06.01.', 'Lastschrift', '120,50', 'S', ['Musterhaendler GmbH', 'Rechnung 4711', *fields])], closing='879,50'))
    booking, = result['transactions']
    assert (booking['recipient'], booking['reference']) == ('Musterhaendler GmbH', 'Rechnung 4711')


@pytest.mark.parametrize('text, kept', [
    ('Muster AG\nRechnung 12\nIBAN: DE89 3704 0044 0532 0130 00 BIC: TESTDEFFXXX', 'Muster AG\nRechnung 12\n'),
    ('Muster AG\nI B A N : DE89370400440532013000\nB I C : TESTDEFFXXX', 'Muster AG\n'),          # vom PDF gesperrt gesetzt
    ('Muster AG\nIBAN DE89370400440532013000 BIC TESTDEFFXXX', 'Muster AG\n'),                    # ohne Doppelpunkt, vor einem Wert
    ('Muster AG BIC TESTDEFF', 'Muster AG '),
    ('Muster AG\niban: DE89370400440532013000', 'Muster AG\n'),
    ('Muster AG\nEREF+1', 'Muster AG\n'), ('Muster AG\nM R E F + 1', 'Muster AG\n'), ('Muster AG\nKREF: 1', 'Muster AG\n'),
    ('Muster AG\nABWA+Firma', 'Muster AG\n'), ('Muster AG\nABWE+Firma', 'Muster AG\n'), ('Muster AG\nSVWZ+Miete', 'Muster AG\n'),
    ('Muster AG\nREF+4711', 'Muster AG\n'),
    ('Rechnung 4711EREF+123', 'Rechnung 4711'), ('Rechnung 4711SVWZ+Miete', 'Rechnung 4711'), ('Nr. 12mref+7', 'Nr. 12'),      # an den Text geklebt
    ('Rechnung 7ABWA+Firma', 'Rechnung 7'), ('Rechnung 7KREF+1 CRED+2', 'Rechnung 7'),
])
def test_a_field_name_standing_for_itself_ends_the_text(text, kept):
    assert _dkb_cut_fields(text, _DKB_FIELDS_OF_A_BOOKING) == kept


@pytest.mark.parametrize('text', [
    'Bickel Haustechnik GmbH\nRechnung 4711', 'Kaffee Arabica Lieferung 12', 'Taxi Bandit Berlin', 'Kundenref: 12', 'Vertragsreferenz: 7',
    'Neue IBAN beachten', 'IBAN: folgt', 'Scheck Bic 12', 'BIC Tabelle', 'BIC Abcdefghi',             # kein Wert der Form dahinter
    'Kundenref+3', 'Lieferung 12', '',
    'Rest der Vorseite\nREF 12', 'Liefere\nref 3', 'Kurs v w z + 3', 'Stab w a + 2',                 # Wortende und Wortanfang ergeben zusammen keinen Schlüssel
])
def test_text_without_a_field_stays_whole(text):
    assert _dkb_cut_fields(text, _DKB_FIELDS_OF_A_BOOKING) == text == _dkb_cut_fields(text)


def test_the_continuation_of_a_booking_knows_the_same_fields_but_not_the_bare_ref():
    assert _DKB_FIELDS_OF_A_BOOKING[:-1] == _DKB_FIELDS and len(_DKB_FIELDS) == 8
    assert _dkb_cut_fields('Rest der Vorseite\nREF+12\nEREF+3') == 'Rest der Vorseite\nREF+12\n'
    assert _dkb_cut_fields('Rest der Vorseite\nREF+12\nEREF+3', _DKB_FIELDS_OF_A_BOOKING) == 'Rest der Vorseite\n'


# ── Zeilen, die nur wie ein Buchungskopf aussehen, und der Seitenumbruch ─────────

def pages_pdf(pages, closing, opening='1.000,00'):
    """Ein DKB-Auszug mit frei gewählten Zeilen je Seite: ``(Tag, Art, Betrag als Text, 'S' oder 'H', Detailzeilen[, x des Datumsworts])``."""
    streams = []
    for number, rows in enumerate(pages):
        ops = ['BT', '/F1 10 Tf']

        def put(x, y, text, ops=ops):
            ops.extend([f'1 0 0 1 {x} {y} Tm', f'({escape_pdf_string(text)}) Tj'])
        put(40, 800, 'Kontoauszug Nummer 002 / 2016 vom 05.01.2016 bis 04.02.2016')
        put(40, 786, 'Kontonummer 1234567890 / IBAN DE89 3704 0044 0532 0130 00')
        put(40, 772, 'Bu.Tag Wert Vorgang Belastung Gutschrift')
        y = 560
        for day, kind, amount, column, details, *date_x in rows:
            put(date_x[0] if date_x else 30, y, day)
            put(80, y, day)
            put(130, y, kind)
            put(520 if column == 'H' else 420, y, amount)
            y -= 14
            for line in details:
                put(130, y, line)
                y -= 14
        if number == len(pages) - 1:
            put(40, y - 10, f'ALTER KONTOSTAND {opening} +')
            put(40, y - 24, f'NEUER KONTOSTAND {closing} +')
        put(40, 40, 'DEUTSCHE KREDITBANK AG IBAN: DE02 2005 0550 1015 8713 93 BIC: TESTDEFFXXX')
        ops.append('ET')
        streams.append(ops)
    return build_multi_page_pdf(streams)


def test_a_detail_line_that_looks_like_a_header_does_not_take_the_column_of_the_next_booking(tmp_path):
    """„01.01. 31.01. Abrechnungszeitraum“ steht in den Details, nicht in der Datumsspalte: Die Zeile ist keine Buchung und verbraucht kein
    Datumswort – die Gutschrift danach bleibt eine Gutschrift. Dass die Zeile nicht gelesen wurde, sagt der Auszug."""
    abo = ('07.01.', 'Lastschrift', '30,00', 'S', ['Muster Abo AG', '01.01. 31.01. Abrechnungszeitraum'])
    result = read(tmp_path, pages_pdf([[DEBIT, abo, credit('08.01.'), SMALL_DEBIT]], closing='1.099,50'))
    assert [t['amount'] for t in result['transactions']] == [-120.5, -30.0, 300.0, -50.0]
    assert result['warnings'] == ['unparsed']


def test_a_header_whose_date_word_stands_outside_the_date_column_does_not_shift_the_columns():
    """Das Datumswort der Zeile ohne Betrag steht nicht in der Datumsspalte (x ≥ 60): Sie verbraucht keines – das nächste gehört der Buchung danach."""
    text = ('Kontoauszug Nummer 004 / 2016\n04.01. 04.01. Lastschrift 10,00\nMuster AG\n05.01. 05.01. Lastschrift unlesbar\nOhne Betrag GmbH\n'
            '06.01. 06.01. Gutschrift 300,00\nBeispiel Kunde GmbH\n07.01. 07.01. Lastschrift 50,00\nMuster Strom AG\n')
    words = [{'text': '04.01.', 'x0': 30, 'top': 200}, {'text': '10,00', 'x0': 420, 'top': 200},
             {'text': '05.01.', 'x0': 70, 'top': 220},
             {'text': '06.01.', 'x0': 30, 'top': 240}, {'text': '300,00', 'x0': 520, 'top': 240},
             {'text': '07.01.', 'x0': 30, 'top': 260}, {'text': '50,00', 'x0': 420, 'top': 260}]
    problems = []
    rows, _ = DocumentParser.__new__(DocumentParser)._parse_dkb_page(_Page(text, words), 2016, 2016, problems)
    assert [(r['date'], r['amount']) for r in rows] == [('2016-01-04', -10.0), ('2016-01-06', 300.0), ('2016-01-07', -50.0)]
    assert problems == ['unparsed']


def test_bookings_on_two_pages_keep_their_columns_when_a_line_without_an_amount_ends_the_first(tmp_path):
    result = read(tmp_path, pages_pdf([[DEBIT, NO_AMOUNT], [credit('08.01.'), SMALL_DEBIT]], closing='1.129,50'))
    assert [t['amount'] for t in result['transactions']] == [-120.5, 300.0, -50.0] and result['warnings'] == ['unparsed']


def test_the_continuation_on_the_next_page_keeps_its_words_and_loses_only_the_fields(tmp_path):
    """Eine Buchung läuft über den Seitenumbruch: Ihr Zweck bekommt den Rest von der Folgeseite – ganz bis zum ersten technischen Feld, auch
    mit einem Wort, das die Buchstaben eines Feldnamens enthält; das bloße ``REF+`` ist in der Fortsetzung kein Feld."""
    rest = ('07.01.', 'Gutschrift', 'Fortsetzung', 'H', ['Rest des Zwecks Bickel', 'REF+99', 'IBAN: DE89 3704 0044 0532 0130 00', 'EREF+1'])
    first = ('07.01.', 'Gutschrift', '10,00', 'H', ['Beispiel Kunde GmbH', 'Abschlag'])
    result = read(tmp_path, pages_pdf([[DEBIT, first], [rest, credit('09.01.'), SMALL_DEBIT]], closing='1.139,50'))
    assert [t['amount'] for t in result['transactions']] == [-120.5, 10.0, 300.0, -50.0] and result['warnings'] == []
    assert result['transactions'][1]['reference'] == 'Abschlag\nGutschrift Fortsetzung\nRest des Zwecks Bickel\nREF+99'


def test_the_bare_ref_field_ends_the_purpose_of_a_booking(tmp_path):
    details = ['Musterhaendler GmbH', 'Rechnung 4711', 'REF+99 intern']
    result = read(tmp_path, dkb_pdf([('06.01.', 'Lastschrift', '120,50', 'S', details)], closing='879,50'))
    booking, = result['transactions']
    assert (booking['recipient'], booking['reference']) == ('Musterhaendler GmbH', 'Rechnung 4711')


# ── Der Betrag am Zeilenende ─────────────────────────────────────────────────

@pytest.mark.parametrize('text, amount', [('1234,56', -1234.56), ('1.234,56', -1234.56), ('12345678,90', -12345678.9), ('0,50', -0.5),
                                          ('12.345.678,90', -12345678.9)])
def test_an_amount_without_thousands_points_is_the_whole_amount(tmp_path, text, amount):
    """„1234,56“ ist 1234,56 – nie nur das Ende der Zahl."""
    result = read(tmp_path, dkb_pdf([('06.01.', 'Lastschrift', text, 'S', ['Musterhaendler GmbH'])], closing='1,00'))
    booking, = result['transactions']
    assert booking['amount'] == amount and 'unparsed' not in result['warnings']


@pytest.mark.parametrize('text', ['12.34,56', '1.2345,67', '12,5', '12,345', '1,234.56', '1..234,56', '.234,56'])
def test_a_line_end_that_only_resembles_an_amount_is_never_read_in_part(tmp_path, text):
    """Kein Teil der Zahl wird zur Buchung (früher: das Ende „34,56“): Die Zeile ist ein Buchungskopf, dessen Betrag sich nicht lesen
    lässt – gemeldet, und die Buchungen daneben behalten Betrag und Spalte."""
    odd = ('07.01.', 'Lastschrift', text, 'S', ['Ohne lesbaren Betrag GmbH'])
    result = read(tmp_path, pages_pdf([[DEBIT, odd, credit('08.01.'), SMALL_DEBIT]], closing='1.129,50'))
    assert [t['amount'] for t in result['transactions']] == [-120.5, 300.0, -50.0] and result['warnings'] == ['unparsed']


def test_an_unreadable_amount_at_the_top_of_a_page_is_reported_and_not_taken_for_a_continuation(tmp_path):
    """Auch als erste Zeile einer Folgeseite: Die Zeile wandert nicht als Text in den Zweck der Buchung davor."""
    odd = ('08.01.', 'Lastschrift', '12.34,56', 'S', ['Ohne lesbaren Betrag GmbH'])
    result = read(tmp_path, pages_pdf([[DEBIT], [odd, credit('09.01.'), SMALL_DEBIT]], closing='1.129,50'))
    assert [t['amount'] for t in result['transactions']] == [-120.5, 300.0, -50.0] and result['warnings'] == ['unparsed']
    assert result['transactions'][0]['reference'] == 'Rechnung 4711'


# ── Die Spalte ohne eigenes Datumswort ───────────────────────────────────────

def page_without_date_word(*rows):
    """Eine Seite (Text und Wörter), auf der die Buchungsköpfe KEIN Datumswort in der Datumsspalte haben: ``(Tag, Art, Betrag, x des Betrags)``."""
    text = 'Kontoauszug Nummer 004 / 2016\n'
    words = []
    for number, (day, kind, amount, x0) in enumerate(rows):
        text += f'{day} {day} {kind} {amount}\nMuster AG\n'
        words.append({'text': amount, 'x0': x0, 'top': 200 + 20 * number})
    return _Page(text, words)


@pytest.mark.parametrize('kind', ['Gutschrift', 'Lastschrift', 'Zahlungseingang', 'Abrechnung'])
def test_without_a_date_word_the_column_is_read_from_the_amount_word_not_from_the_kind_of_booking(kind):
    """Die Art der Buchung entscheidet nie über das Vorzeichen: Der Betrag steht in der Gutschrift-Spalte, also ist er eine Gutschrift –
    und in der Belastungs-Spalte eine Belastung."""
    parse = DocumentParser.__new__(DocumentParser)._parse_dkb_page
    rows, _ = parse(page_without_date_word(('04.01.', kind, '300,00', 520)), 2016, 2016)
    assert [r['amount'] for r in rows] == [300.0]
    rows, _ = parse(page_without_date_word(('04.01.', kind, '300,00', 420)), 2016, 2016)
    assert [r['amount'] for r in rows] == [-300.0]


def test_the_same_amount_twice_in_one_column_is_still_that_column():
    rows, _ = DocumentParser.__new__(DocumentParser)._parse_dkb_page(
        page_without_date_word(('04.01.', 'Lastschrift', '50,00', 420), ('05.01.', 'Lastschrift', '50,00', 420)), 2016, 2016)
    assert [r['amount'] for r in rows] == [-50.0, -50.0]


@pytest.mark.parametrize('kind', ['Zahlungseingang', 'Lastschrift'])
def test_without_a_date_word_an_amount_that_stands_in_both_columns_stays_empty(kind):
    """50,00 steht einmal als Belastung und einmal als Gutschrift auf der Seite, und keine der beiden Zeilen hat ihr Datumswort: Welche
    welche ist, lässt sich nicht lesen – der Betrag bleibt leer, er wird nicht geraten."""
    rows, _ = DocumentParser.__new__(DocumentParser)._parse_dkb_page(
        page_without_date_word(('04.01.', kind, '50,00', 420), ('05.01.', kind, '50,00', 520), ('06.01.', kind, '7,00', 420)), 2016, 2016)
    assert [(r['date'], r['amount']) for r in rows] == [('2016-01-04', None), ('2016-01-05', None), ('2016-01-06', -7.0)]


def test_a_booking_without_a_readable_column_is_marked_and_the_balance_is_not_checked():
    """Über den ganzen Leseweg: Die Zeile trägt den Befund ``amount``, der Auszug ``no_balance`` – nichts sieht geprüft aus."""
    from importers.base import BankStatement, StatementTransaction
    from importers.plausibility import check_balance, check_transaction
    rows, _ = DocumentParser.__new__(DocumentParser)._parse_dkb_page(
        page_without_date_word(('04.01.', 'Lastschrift', '50,00', 420), ('05.01.', 'Gutschrift', '50,00', 520)), 2016, 2016)
    statement = BankStatement(bank_code='DKB', iban=None, document_date=None)
    statement.transactions = [StatementTransaction.from_dict(row) for row in rows]
    assert [check_transaction(t) for t in statement.transactions] == [['amount'], ['amount']]
    from decimal import Decimal
    assert check_balance(statement, Decimal('1000'), Decimal('1000')).warnings == ['no_balance']


# ── Die IBAN der Gegenseite ──────────────────────────────────────────────────

IBAN = 'DE89370400440532013000'
GROUPED = 'DE89 3704 0044 0532 0130 00'


@pytest.mark.parametrize('line', [
    'IBAN: DE89 3704 0044 0532 0130 00 BIC: TESTDEFFXXX',          # in Vierergruppen
    'IBAN: DE89370400440532013000 BIC: TESTDEFFXXX',
    'IBAN: DE89 3704 0044 0532 0130 00',                           # am Zeilenende
    'IBAN DE89 3704 0044 0532 0130 00 BIC TESTDEFFXXX',            # ohne Doppelpunkt
    'I B A N : DE89 3704 0044 0532 0130 00',                       # Feldname gesperrt gesetzt
    'IBAN: DE89 3704 0044 0532 0130 00 Musterfirma Nord',          # Text dahinter gehört nicht dazu
    'IBAN: de89 3704 0044 0532 0130 00',
    'Vermerk IBAN: DE89 3704 0044 0532 0130 00',
])
def test_the_foreign_iban_is_read_whole(tmp_path, line):
    details = ['Musterhaendler GmbH', 'Rechnung 4711', line]
    result = read(tmp_path, dkb_pdf([('06.01.', 'Lastschrift', '120,50', 'S', details)], closing='879,50'))
    assert result['transactions'][0]['foreign_iban'] == IBAN


@pytest.mark.parametrize('text, found', [
    ('IBAN: DE89 3704 0044 0532 0130 00 BIC: X', IBAN),
    ('IBAN: GB82 WEST 1234 5698 7654 32 BIC: X', 'GB82WEST12345698765432'),
    ('IBAN: NL91 ABNA 0417 1643 00', 'NL91ABNA0417164300'),
    ('IBAN: BE68 5390 0754 7034 Musterfirma', 'BE68539007547034'),
    ('IBAN: XK05 1212 0123 4567 8906 Musterfirma', 'XK051212012345678906'),        # Land ohne bekannte Länge: genau EIN Gruppenende passt
    ('IBAN: XK05 2159 0109 2815 9013 Musterfirma', ''),                            # … hier passen zwei (nach 16 und nach 20 Zeichen): keines gilt
    ('IBAN Re 12 Bitte beachten Sie', ''), ('IBAN Kd 78 Bitte beachten Sie', ''),  # Wörter, deren Buchstaben zufällig passende Prüfziffern ergeben
    ('IBAN Kd 63 Kurs 4711 Teil 2', ''),
    ('IBAN: DE8937040044053201300012345', ''),                                     # nie auf die Länge geschnitten
    ('IBAN: DE89 3704 0044 0532 0130 00X', ''),
    ('IBAN: DE89370400440532013000BIC: TESTDEFFXXX', IBAN),                        # „BIC:“ klebt an der IBAN
    ('KontoIBAN: DE89 3704 0044 0532 0130 00', IBAN),                              # der Feldname klebt am Text davor
    ('IBAN: ' + GROUPED[:-1] + '1', ''),                                           # Prüfziffern passen nicht
    ('IBAN: DE89 3704 0044 0532 0130', ''),                                        # zu kurz: nie die ersten Gruppen allein
    ('IBAN: DE89 3704 0044 0532', ''),
    ('IBAN: folgt', ''), ('IBAN:', ''), ('', ''), ('Bitte neue IBAN beachten', ''),
    ('Taxi Bandit DE89 3704 0044 0532 0130 00', ''),                               # kein Feldname davor
    ('IBAN: DE00 0000 0000 0000 0000 00 IBAN: DE89 3704 0044 0532 0130 00', IBAN), # die erste, deren Prüfziffern passen
])
def test_an_iban_counts_only_whole_and_with_fitting_check_digits(text, found):
    assert foreign_iban(text) == found


def test_the_continuation_on_the_next_page_gives_the_iban_whole(tmp_path):
    rest = ('07.01.', 'Gutschrift', 'Fortsetzung', 'H', ['Rest des Zwecks', 'IBAN: DE89 3704 0044 0532 0130 00 BIC: TESTDEFFXXX'])
    first = ('07.01.', 'Gutschrift', '10,00', 'H', ['Beispiel Kunde GmbH', 'Abschlag'])
    result = read(tmp_path, pages_pdf([[DEBIT, first], [rest, credit('09.01.'), SMALL_DEBIT]], closing='1.139,50'))
    assert result['transactions'][1]['foreign_iban'] == IBAN and result['warnings'] == []


#: Die Länge der IBAN je Land (ISO 13616), hier ein zweites Mal von Hand: Die Tabelle des Lesers ändert sich nicht unbemerkt.
LENGTHS = {'AT': 20, 'BE': 16, 'BG': 22, 'CH': 21, 'CY': 28, 'CZ': 24, 'DE': 22, 'DK': 18, 'EE': 20, 'ES': 24, 'FI': 18, 'FR': 27,
           'GB': 22, 'GR': 27, 'HR': 21, 'HU': 28, 'IE': 22, 'IS': 26, 'IT': 27, 'LI': 21, 'LT': 20, 'LU': 20, 'LV': 21, 'MC': 27,
           'MT': 31, 'NL': 18, 'NO': 15, 'PL': 28, 'PT': 25, 'RO': 24, 'SE': 24, 'SI': 19, 'SK': 24, 'SM': 27}


def made_up_iban(country, length):
    """Eine erfundene IBAN dieser Länge mit passenden Prüfziffern (Kontoteil aus Ziffern, kein echtes Konto)."""
    body = ''.join(str((3 * place + len(country) + length) % 10) for place in range(length - 4))
    rest = int(''.join(str(int(char, 36)) for char in body + country + '00')) % 97
    return f'{country}{98 - rest:02d}{body}'


def test_the_table_of_lengths_is_the_one_written_down_here():
    assert IBAN_LENGTHS == LENGTHS


@pytest.mark.parametrize('country, length', sorted(LENGTHS.items()))
def test_an_iban_of_every_listed_country_is_read_whole_in_groups_and_in_one_piece(country, length):
    iban = made_up_iban(country, length)
    grouped = ' '.join(iban[at:at + 4] for at in range(0, len(iban), 4))
    assert iban_checks(iban) and len(iban) == length
    assert foreign_iban(f'IBAN: {grouped} Musterfirma Nord') == iban
    assert foreign_iban(f'IBAN: {iban} BIC: TESTDEFFXXX') == iban
    assert foreign_iban(f'IBAN: {grouped[:-1]} Musterfirma') == ''                # ein Zeichen fehlt: nichts, nie ein Stück davon
    assert foreign_iban(f'IBAN: {grouped}7 Musterfirma') == ''                    # eines zu viel: nichts, nie auf die Länge geschnitten


def test_reading_the_iban_takes_time_in_proportion_to_the_text():
    """Sehr viele ``IBAN``-Felder ohne IBAN dahinter: Jedes liest nur so weit, wie eine IBAN reichen kann."""
    started = time.perf_counter()
    assert foreign_iban('IBAN ' * 200_000 + 'IBAN: DE89 3704 0044 0532 0130 00') == IBAN
    assert time.perf_counter() - started < 20
    started = time.perf_counter()
    assert foreign_iban('IBAN:' * 40_000 + 'IBAN: DE89 3704 0044 0532 0130 00') == IBAN                  # ohne Leerzeichen: ein einziges langes Wort
    assert time.perf_counter() - started < 5


# ── Das eigene Datumswort ────────────────────────────────────────────────────

def page(text, *words):
    return _Page('Kontoauszug Nummer 004 / 2016\n' + text, [{'text': t, 'x0': x0, 'top': top} for t, x0, top in words])


def read_page(a_page):
    problems = []
    rows, continuation = DocumentParser.__new__(DocumentParser)._parse_dkb_page(a_page, 2016, 2016, problems)
    return [(r['date'], r['amount']) for r in rows], continuation, problems


def test_a_booking_without_a_date_word_does_not_take_that_of_the_next_booking_of_the_same_day():
    """Die Lastschrift hat kein Datumswort in der Datumsspalte, die Gutschrift desselben Tags danach hat ihres: Es gehört zur Gutschrift
    (dort steht ihr Betrag), die Lastschrift liest ihre Spalte am eigenen Betragswort."""
    rows, _, problems = read_page(page(
        '04.01. 04.01. Lastschrift 10,00\nMuster AG\n04.01. 04.01. Gutschrift 300,00\nBeispiel Kunde GmbH\n',
        ('10,00', 420, 200), ('04.01.', 30, 220), ('300,00', 520, 220)))
    assert rows == [('2016-01-04', -10.0), ('2016-01-04', 300.0)] and problems == []


def test_a_header_with_an_unreadable_amount_uses_up_its_date_word():
    """Drei Zeilen desselben Tags, die erste mit unlesbarem Betrag: Sie verbraucht ihr Datumswort – die beiden Buchungen mit gleichem
    Betrag in verschiedenen Spalten finden je ihr eigenes."""
    rows, continuation, problems = read_page(page(
        '04.01. 04.01. Lastschrift 12.34,56\nOhne lesbaren Betrag GmbH\n04.01. 04.01. Gutschrift 300,00\nBeispiel Kunde GmbH\n'
        '04.01. 04.01. Lastschrift 300,00\nMuster AG\n',
        ('04.01.', 30, 200), ('12.34,56', 420, 200), ('04.01.', 30, 220), ('300,00', 520, 220), ('04.01.', 30, 240), ('300,00', 420, 240)))
    assert rows == [('2016-01-04', 300.0), ('2016-01-04', -300.0)] and continuation == [] and problems == ['unparsed']


def test_after_an_unreadable_header_at_the_top_of_a_page_nothing_is_taken_for_a_continuation():
    """Nach dem unlesbaren Kopf steht eine Detailzeile, die wie ein Kopf aussieht: Sie gehört zu dieser Seite – nie als Text an die
    Buchung vor dem Seitenumbruch."""
    rows, continuation, problems = read_page(page(
        '04.01. 04.01. Lastschrift 12,5\n01.12. 31.12. Abrechnungszeitraum\nIBAN: DE89 3704 0044 0532 0130 00\n'
        '05.01. 05.01. Gutschrift 300,00\nBeispiel Kunde GmbH\n',
        ('04.01.', 30, 200), ('05.01.', 30, 260), ('300,00', 520, 260)))
    assert rows == [('2016-01-05', 300.0)] and continuation == [] and problems == ['unparsed']


@pytest.mark.parametrize('own', [(340, 200), (420, 150)])
def test_the_own_amount_word_counts_wherever_it_stands(own):
    """Das eigene Betragswort steht links der Betragsspalten oder im Kopfbereich, derselbe Betrag steht woanders als Gutschrift: Die
    Spalte ist nicht eindeutig – der Betrag bleibt leer und wird nicht nach dem anderen Wort gelesen."""
    rows, _, _ = read_page(page(
        '04.01. 04.01. Lastschrift 50,00\nMuster AG\n05.01. 05.01. Gutschrift 50,00\nBeispiel Kunde GmbH\n',
        ('50,00', own[0], own[1]), ('05.01.', 30, 220), ('50,00', 520, 220)))
    assert rows == [('2016-01-04', None), ('2016-01-05', 50.0)]


# ── Was zur Buchung gehört und was zum Vordruck ──────────────────────────────

BANK_ITSELF = ('07.01.', 'Lastschrift', '100,00', 'S', ['DEUTSCHE KREDITBANK AG', 'IBAN: DE89 3704 0044 0532 0130 00', 'Rate Darlehen'])


def texts(result):
    return [(t['date'][5:], t['amount'], t['recipient'], t['reference']) for t in result['transactions']]


def test_a_transfer_to_the_bank_itself_does_not_end_the_page(tmp_path):
    """„DEUTSCHE KREDITBANK AG“ mit einer IBAN dahinter ist nur am Ende der Seite die Fußzeile."""
    result = read(tmp_path, pages_pdf([[DEBIT, BANK_ITSELF, credit('08.01.')], [SMALL_DEBIT]], closing='1.029,50'))
    assert texts(result) == [('01-06', -120.5, 'Musterhaendler GmbH', 'Rechnung 4711'), ('01-07', -100.0, 'DEUTSCHE KREDITBANK AG', 'Lastschrift'),
                             ('01-08', 300.0, 'Beispiel Kunde GmbH', 'Gutschrift'), ('01-09', -50.0, 'Muster Strom AG', 'Lastschrift')]
    assert result['transactions'][1]['foreign_iban'] == IBAN and result['warnings'] == []


@pytest.mark.parametrize('pages', [[[DEBIT, BANK_ITSELF]], [[DEBIT, BANK_ITSELF], [credit('08.01.')]]], ids=['vor-den-Salden', 'vor-der-Fusszeile'])
def test_a_transfer_to_the_bank_as_the_last_booking_of_a_page_keeps_its_recipient(tmp_path, pages):
    result = read(tmp_path, pages_pdf(pages, closing='779,50' if len(pages) == 1 else '1.079,50'))
    assert texts(result)[1] == ('01-07', -100.0, 'DEUTSCHE KREDITBANK AG', 'Lastschrift') and result['transactions'][1]['foreign_iban'] == IBAN
    assert result['warnings'] == []


@pytest.mark.parametrize('behind, kept', [
    (['DEUTSCHE KREDITBANK AG', 'IBAN: DE89 3704', 'ALTER KONTOSTAND 1,00 +'], ['DEUTSCHE KREDITBANK AG', 'IBAN: DE89 3704']),               # Empfänger, dann die Salden, keine Fußzeile
    (['Muster AG', 'DEUTSCHE KREDITBANK AG IBAN: DE02', 'ALTER KONTOSTAND 1,00 +'], ['Muster AG']),                                         # Fußzeile vor den Salden
    (['Muster AG', 'ALTER KONTOSTAND 1,00 +', 'DEUTSCHE KREDITBANK AG IBAN: DE02'], ['Muster AG']),
    (['DEUTSCHE KREDITBANK AG IBAN: DE02'], []),                                                                                           # allein: die Fußzeile
])
def test_what_stands_behind_the_last_booking_of_a_page(behind, kept):
    lines, last = _dkb_page_lines('\n'.join(['Bu.Tag Wert', '04.01. 04.01. Lastschrift 1,00', *behind]))
    assert last == 1 and [line for line in lines[last + 1:] if line] == kept


@pytest.mark.parametrize('body, header', [
    (['Muster AG', 'Rechnung 1'], 1), (['DEUTSCHE KREDITBANK AG IBAN: DE89 3704', 'Rate Darlehen'], 1),
    (['Muster AG', 'ALTER KONTOSTAND 5,00 laut Schreiben', '05.01. 05.01. Gutschrift 2,00', 'Kunde Zwei'], 4),                                # ein Zweck kurz vor den Salden nennt einen Betrag
])
def test_both_balances_with_their_amounts_end_the_page_whatever_follows(body, header):
    """Unter den Salden kann eine Abrechnung stehen, deren Zeilen wie ein Buchungskopf aussehen."""
    kept = ['Bu.Tag Wert', '04.01. 04.01. Lastschrift 1,00', *body]
    behind = ['ALTER KONTOSTAND 1.000,00 +', 'NEUER KONTOSTAND 999,00 +', 'Abrechnung 30.12.2016', '01.10. 31.12. Habenzinsen 1,23', 'DEUTSCHE KREDITBANK AG IBAN: DE02']
    lines, last = _dkb_page_lines('\n'.join(kept + behind))
    assert last == header and [line for line in lines if line] == kept


def test_the_footer_under_a_booking_without_details_is_no_recipient(tmp_path):
    bare = ('07.01.', 'Entgelt', '1,00', 'S', [])
    result = read(tmp_path, pages_pdf([[DEBIT, bare], [credit('08.01.')]], closing='1.178,50'))
    assert texts(result)[1] == ('01-07', -1.0, 'Entgelt', 'Entgelt') and result['transactions'][1]['foreign_iban'] == ''


@pytest.mark.parametrize('details', [
    ['Seite 8 Verlag GmbH', 'Rechnung 1'], ['Muster AG', 'Kontonummer 4711'], ['Muster AG', 'Entgelt Kontoauszug Nummer 3'], ['DEUTSCHE KREDITBANK AG', 'Rate Darlehen'],
    ['Muster AG', 'Guthaben sind als Gutschein ausgezahlt'], ['Bu.Tag Verlag', 'Heft 3'], ['Muster AG', 'NEUER KONTOSTAND siehe Schreiben'], ['Muster AG', 'ALTER KONTOSTAND siehe Schreiben'],
    ['Muster AG', 'Seite 2'],
])
def test_every_line_between_two_bookings_belongs_to_the_first(tmp_path, details):
    result = read(tmp_path, dkb_pdf([('06.01.', 'Lastschrift', '120,50', 'S', details), credit('08.01.')]))
    assert texts(result) == [('01-06', -120.5, details[0], details[1]), ('01-08', 300.0, 'Beispiel Kunde GmbH', 'Gutschrift')] and result['warnings'] == []


def test_every_line_of_a_continuation_belongs_to_its_booking(tmp_path):
    rest = ('07.01.', 'Gutschrift', 'Fortsetzung', 'H', ['Kontonummer 4711', 'DEUTSCHE KREDITBANK Musterstadt', 'Danke'])
    first = ('07.01.', 'Gutschrift', '10,00', 'H', ['Beispiel Kunde GmbH', 'Abschlag'])
    result = read(tmp_path, pages_pdf([[DEBIT, first], [rest, credit('09.01.')]], closing='1.189,50'))
    assert texts(result)[1][3] == 'Abschlag\nGutschrift Fortsetzung\nKontonummer 4711\nDEUTSCHE KREDITBANK Musterstadt\nDanke' and result['warnings'] == []


@pytest.mark.parametrize('details, kept', [
    (['Seite 8 Verlag GmbH', 'Rechnung 1'], ('Seite 8 Verlag GmbH', 'Rechnung 1')), (['DEUTSCHE KREDITBANK AG', 'Rate Darlehen'], ('DEUTSCHE KREDITBANK AG', 'Rate Darlehen')),
    (['Muster AG', 'Rechnung 1', 'Seite 1 von 3', 'Guthaben sind als Einlagen geschuetzt'], ('Muster AG', 'Rechnung 1')),
    (['Muster AG', 'Rechnung 1', 'Seite 1/3'], ('Muster AG', 'Rechnung 1')), (['Muster AG', 'Rechnung 1', 'DEUTSCHE KREDITBANK AG 10117 Musterstadt'], ('Muster AG', 'Rechnung 1')),
])
def test_behind_the_last_booking_the_lines_of_the_form_are_left_out(tmp_path, details, kept):
    result = read(tmp_path, dkb_pdf([('06.01.', 'Lastschrift', '120,50', 'S', details)], closing='879,50'))
    assert texts(result) == [('01-06', -120.5, *kept)] and result['warnings'] == []
