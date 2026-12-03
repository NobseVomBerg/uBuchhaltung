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

from document_parser import _DKB_FIELDS, _DKB_FIELDS_OF_A_BOOKING, DocumentParser, _dkb_cut_fields
from tests.test_dkb_pdf_dates import DEBIT, credit, read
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
])
def test_a_field_name_standing_for_itself_ends_the_text(text, kept):
    assert _dkb_cut_fields(text, _DKB_FIELDS_OF_A_BOOKING) == kept


@pytest.mark.parametrize('text', [
    'Bickel Haustechnik GmbH\nRechnung 4711', 'Kaffee Arabica Lieferung 12', 'Taxi Bandit Berlin', 'Kundenref: 12', 'Vertragsreferenz: 7',
    'Neue IBAN beachten', 'IBAN: folgt', 'Scheck Bic 12', 'BIC Tabelle', 'BIC Abcdefghi',             # kein Wert der Form dahinter
    'Unseref+3', 'Xsvwz+1', 'Stabwa+2', 'Lieferung 12', '',
])
def test_text_without_a_field_stays_whole(text):
    assert _dkb_cut_fields(text, _DKB_FIELDS_OF_A_BOOKING) == text == _dkb_cut_fields(text)


def test_the_continuation_of_a_booking_knows_the_same_fields_but_not_the_bare_ref():
    assert _DKB_FIELDS_OF_A_BOOKING[:-1] == _DKB_FIELDS and len(_DKB_FIELDS) == 8
    assert _dkb_cut_fields('Rest der Vorseite\nREF+12\nEREF+3') == 'Rest der Vorseite\nREF+12\n'
