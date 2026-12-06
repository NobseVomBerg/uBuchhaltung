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
import pytest

from importers.document_parser import _DKB_FIELDS, _DKB_FIELDS_OF_A_BOOKING, DocumentParser, _dkb_cut_fields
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
