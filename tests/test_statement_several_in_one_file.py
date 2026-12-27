# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Mehrere Kontoauszüge in EINER PDF: Jeder wird für sich gelesen, mit seinem Jahr, seinem Konto und seiner Saldoprüfung.

Jede Seite nennt in ihrem Kopf, zu welchem Auszug sie gehört (Nummer, Erstellungsdatum bzw. Zeitraum, Konto, IBAN). Nennt eine Seite etwas anders als die Seiten davor,
beginnt dort der nächste Auszug, ebenso wo dieselbe Seite zum zweiten Mal kommt; was eine Seite nicht nennt, trennt nie. Ein einzelner Auszug bleibt genau, was er war.

Konto, Datum und Jahr stehen im Kopf des Auszugs selbst: Eine fremde Seite in der Datei (ein Brief, eine Anlage) gibt ihm nie ihr Konto oder ihr Jahr.

Der Aufbau der Volksbank-Seiten folgt der Zeilenfolge echter Auszüge (die IBAN steht nur auf der ersten Seite, am Ende eine Hinweisseite ohne Tabelle). Namen, Beträge
und Daten sind erfundene Testwerte; die IBANs sind erlaubte Test-IBANs.
"""
import json
import os
from contextlib import closing

import pytest

import importers
from export.pdf_core import build_multi_page_pdf, escape_pdf_string
from importers.document_parser import DocumentParser, _dkb_page_head
from importers.pdftext import statement_sections
from importers.vbr import page_head
from money import to_minor
from tests.test_backup_download import admin_dir
from tests.test_import_upload_http import _bookings, _confirm
from tests.test_statement_import_guards import FOOT, OTHER_IBAN, OWN_IBAN, make_pdf
from tests.test_statement_upload_preview import giro  # noqa: F401  (Fixture)
from tests.test_upload_feedback import upload

HINTS = ['Sehr geehrte Kundin,', 'Sie haben eine Bankmitteilung', 'Volksbank Musterstadt eG']


def grouped(iban):
    return ' '.join(iban[at:at + 4] for at in range(0, len(iban), 4))


def vbr_page(number, created, page, *body, iban=OWN_IBAN, account='12345678', foot=FOOT):
    """Eine Seite eines Volksbank-Auszugs; ``iban`` steht nur auf der ersten (``page`` = 1)."""
    lines = ['Internet: www.volksbank-musterstadt.de', 'Telefon: 0000 000-0 / Fax: 0000 000-000', 'Bankleitzahl: 123 456 78', 'Firmenkonto M',
             f'EUR-Konto Kontonummer {account}', 'Nina Nutzer', f'Kontoauszug Nr. {number}', f'erstellt am {created} 22:05 Blatt {page} von 9']
    if page == 1:
        lines += ['Nina Nutzer', 'Beispielstr. 2', f'IBAN: {grouped(iban)} BIC: GENODEF1XXX']
    return [*lines, 'Bu-Tag Wert Vorgang', *body, *foot]


def debit(day, amount='100,00', name='Muster AG', purpose='Rechnung 1'):
    return [f'{day} {day} Lastschrift PN:931 {amount} S', name, purpose]


def credit(day, amount='300,00', name='Beispiel Kunde GmbH', purpose='Rechnung 2'):
    return [f'{day} {day} Gutschrift PN:931 {amount} H', name, purpose]


def balances(opened, opening, created, closing):
    return f'alter Kontostand vom {opened} {opening} H', f'neuer Kontostand vom {created} {closing} H'


def december(**kw):
    first, last = balances('30.11.2024', '1.000,00', '31.12.2024', '900,00')
    return [vbr_page('12/2024', '31.12.2024', 1, first, *debit('10.12.'), last, **kw), HINTS]


def january(**kw):
    first, last = balances('31.12.2024', '900,00', '31.01.2025', '1.200,00')
    return [vbr_page('1/2025', '31.01.2025', 1, first, *credit('15.01.'), last, **kw), HINTS]


def february(**kw):
    first, last = balances('31.01.2025', '1.200,00', '28.02.2025', '1.100,00')
    return [vbr_page('2/2025', '28.02.2025', 1, first, *debit('03.02.'), last, **kw), HINTS]


def read(tmp_path, data, name='auszug.pdf'):
    """Alle Auszüge der PDF, geprüft wie im Upload."""
    path = tmp_path / name
    path.write_bytes(data)
    statement = importers.parse_statement(str(path), name)
    return [statement, *statement.following]


def told(statement):
    return (statement.iban, statement.document_date and statement.document_date.date().isoformat(), [(t.date, t.amount) for t in statement.transactions], statement.warnings)


# ── Welche Seiten gehören zusammen? ──────────────────────────────────────────

@pytest.mark.parametrize('heads, sections', [
    ([], []),
    ([{}], [[0]]),
    ([{'number': '1'}, {'number': '1'}, {}], [[0, 1, 2]]),
    ([{'number': '1'}, {'number': '2'}], [[0], [1]]),
    ([{'number': '1', 'iban': 'A'}, {'number': '1'}, {'number': '1', 'iban': 'B'}, {'number': '1'}], [[0, 1], [2, 3]]),     # nur die erste Seite nennt die IBAN
    ([{}, {'number': '1'}, {'number': '1'}], [[0, 1, 2]]),                                                                     # ein Deckblatt ohne Kopf trennt nicht
    ([{'number': '1'}, {}, {'number': '2'}, {}], [[0, 1], [2, 3]]),                                                            # die Hinweisseite bleibt beim Auszug davor
    ([{'number': '1'}, {'created': 'x'}, {'number': '1', 'created': 'y'}], [[0, 1], [2]]),                                     # was eine spätere Seite ergänzt, zählt mit
    ([{'number': '1'}, {'number': '2'}, {'number': '1'}], [[0], [1], [2]]),
    ([{'number': '1', 'iban': 'A'}, {'number': '2'}, {'number': '2', 'iban': 'B'}], [[0], [1, 2]]),                            # was der vorige Auszug nannte, gilt nicht weiter
])
def test_a_page_starts_a_new_statement_only_where_its_head_differs(heads, sections):
    pages = [f'Seite {number}' for number in range(len(heads))]
    assert statement_sections(pages, dict(zip(pages, heads)).get) == sections


@pytest.mark.parametrize('pages, sections', [
    ('A1 A2 - A1 A2 -', [[0, 1, 2], [3, 4, 5]]),          # derselbe Auszug zweimal; die gleiche Hinweisseite trennt nie
    ('A1 - - A2 -', [[0, 1, 2, 3, 4]]),
    ('A1 A2 A2 A3', [[0, 1], [2, 3]]),                    # eine Seite doppelt: Beide Teile sind unvollständig und sagen es
    ('A1 B1 A1', [[0], [1], [2]]),
    ('A3 A2 A1', [[0, 1, 2]]),                            # falsch herum eingelegt: EIN Auszug
])
def test_a_page_that_comes_twice_starts_the_same_statement_again(pages, sections):
    assert statement_sections(pages.split(), lambda page: {'number': page[0]} if page != '-' else {}) == sections


# ── Volksbank ────────────────────────────────────────────────────────────────

def test_december_and_january_each_get_their_own_year(tmp_path):
    first, second = read(tmp_path, make_pdf([*december(), *january()]))
    assert told(first) == (OWN_IBAN, '2024-12-31', [('2024-12-10', -100.0)], [])
    assert told(second) == (OWN_IBAN, '2025-01-31', [('2025-01-15', 300.0)], [])


def test_two_months_of_one_year_stay_in_this_year(tmp_path):
    """Die Buchungen des zweiten Auszugs liegen nach dem Erstellungsdatum des ersten – sie gehören deshalb nicht ins Vorjahr."""
    first, second = read(tmp_path, make_pdf([*january(), *february()]))
    assert [told(first)[2], told(second)[2]] == [[('2025-01-15', 300.0)], [('2025-02-03', -100.0)]]
    assert first.warnings == second.warnings == []


def test_the_order_of_the_statements_in_the_file_does_not_matter(tmp_path):
    statements = read(tmp_path, make_pdf([*february(), *december(), *january()]))
    assert [(told(s)[1], told(s)[2], s.warnings) for s in statements] == [
        ('2025-02-28', [('2025-02-03', -100.0)], []), ('2024-12-31', [('2024-12-10', -100.0)], []), ('2025-01-31', [('2025-01-15', 300.0)], [])]


def test_two_accounts_in_one_file_keep_their_bookings_apart(tmp_path):
    """Dieselbe Nummer, dasselbe Erstellungsdatum, zwei Konten: Die Umsätze des zweiten stehen nicht auf dem ersten."""
    first, second = read(tmp_path, make_pdf([*january(), *january(iban=OTHER_IBAN, account='87654321')]))
    assert (first.iban, second.iban) == (OWN_IBAN, OTHER_IBAN)
    assert len(first.transactions) == len(second.transactions) == 1 and first.warnings == second.warnings == []


@pytest.mark.parametrize('changed', [{'number': '2/2025'}, {'created': '01.02.2025'}], ids=['Nummer', 'Erstellungsdatum'])
def test_each_mark_of_a_later_sheet_alone_starts_a_statement(changed):
    marks = {'number': '1/2025', 'created': '31.01.2025'}
    pages = ['\n'.join(vbr_page(page=sheet, **{**marks, **new})) for sheet, new in ((1, {}), (2, {}), (3, changed))]
    assert statement_sections(pages, page_head) == [[0, 1], [2]]


def test_the_iban_alone_separates_when_no_account_number_is_printed(tmp_path):
    pages = [[line for line in january(iban=iban)[0] if 'Kontonummer' not in line] for iban in (OWN_IBAN, OTHER_IBAN)]
    first, second = read(tmp_path, make_pdf(pages))
    assert (first.iban, second.iban) == (OWN_IBAN, OTHER_IBAN) and len(first.transactions) == len(second.transactions) == 1


def test_the_account_number_alone_separates_when_no_iban_is_readable(tmp_path):
    pages = [january()[0], [line for line in january(account='87654321')[0] if not line.startswith('IBAN:')]]
    first, second = read(tmp_path, make_pdf(pages))
    assert first.iban == OWN_IBAN and second.iban is None and second.warnings == ['no_iban']           # nie auf das Konto des ersten gebucht
    assert len(first.transactions) == len(second.transactions) == 1


def test_the_same_statement_twice_in_a_file_is_two_statements(tmp_path):
    """Auch wenn sich die Umsätze aufheben: Zusammen gelesen ginge die Saldoprüfung auf, und jeder Umsatz stünde doppelt da."""
    first, last = balances('31.12.2024', '900,00', '31.01.2025', '900,00')
    sheets = [vbr_page('1/2025', '31.01.2025', 1, first, *credit('15.01.')), vbr_page('1/2025', '31.01.2025', 2, *debit('16.01.', '300,00'), last), HINTS]
    for again in (sheets, [[line.replace('22:05', '23:10') for line in sheet] for sheet in sheets]):            # am selben Tag noch einmal erzeugt: nur die Uhrzeit ist anders
        one, two = read(tmp_path, make_pdf([*sheets, *again]))
        assert told(one) == told(two) == (OWN_IBAN, '2025-01-31', [('2025-01-15', 300.0), ('2025-01-16', -300.0)], [])


def test_a_statement_without_its_first_sheet_never_takes_the_account_of_the_next(tmp_path):
    """Zwei Konten, dieselbe Nummer, derselbe Tag, dem ersten fehlt Blatt 1: Wo der zweite beginnt, ist nicht zu sehen. Die Umsätze stehen dann auf keinem Konto."""
    first = vbr_page('1/2025', '31.01.2025', 2, *credit('16.01.'), *debit('17.01.', '300,00'))
    one, = read(tmp_path, make_pdf([first, *january(iban=OTHER_IBAN, account='87654321')]))
    assert one.iban is None and one.warnings == ['no_iban']


# ── Fremde Seiten in der Datei ───────────────────────────────────────────────

LETTER = ['Nina Nutzer Beratung', 'Rechnung R26001, erstellt am 05.03.2023', f'Bitte überweisen auf IBAN: {grouped(OTHER_IBAN)} BIC: TESTDEFFXXX', 'Kontoauszug Nr. 9/2023 liegt bei']


def test_account_date_and_year_come_from_the_head_of_the_statement_not_from_a_page_before_it(tmp_path):
    one, = read(tmp_path, make_pdf([LETTER, *january()]))
    assert told(one) == (OWN_IBAN, '2025-01-31', [('2025-01-15', 300.0)], [])


def test_the_day_of_the_old_balance_comes_from_the_table_of_the_statement(tmp_path):
    first, last = balances('29.11.2024', '900,00', '02.01.2025', '1.200,00')
    one, = read(tmp_path, make_pdf([[*LETTER, 'alter Kontostand vom 01.01.2023 5,00 H'], vbr_page('12/2024', '02.01.2025', 1, first, *credit('02.01.'), last)]))
    assert told(one)[2] == [('2025-01-02', 300.0)]


def test_the_iban_of_a_booking_is_never_the_account_of_the_statement(tmp_path):
    """Der Kopf nennt keine lesbare IBAN, die erste Buchung ein anderes eigenes Konto: Der Auszug hat dann kein Konto und sagt es."""
    page = vbr_page('1/2025', '31.01.2025', 1, *credit('15.01.', purpose=f'IBAN: {grouped(OTHER_IBAN)} BIC: GENODEF1XXX'))
    one, = read(tmp_path, make_pdf([[line for line in page if grouped(OWN_IBAN) not in line]]))
    assert (one.iban, one.transactions[0].foreign_iban) == (None, OTHER_IBAN) and 'no_iban' in one.warnings


FOREIGN_BOOKINGS = ['Kontoauszug Nummer 001 / 2025 vom 05.01.2025 bis 04.02.2025', 'Kontonummer 99 / IBAN ' + grouped(OTHER_IBAN), 'Bu.Tag Wert Vorgang Belastung Gutschrift',
                    '15.01. 15.01. Gutschrift 300,00', 'Beispiel Kunde GmbH']


@pytest.mark.parametrize('pages', [[FOREIGN_BOOKINGS, *january()], [*january(), FOREIGN_BOOKINGS]], ids=['davor', 'dahinter'])
def test_bookings_on_a_page_without_the_table_of_the_bank_are_reported(tmp_path, pages):
    """Die Seite einer anderen Bank liest der Leser nicht: Ihre Umsätze fehlen, und der Auszug sagt es."""
    one, = read(tmp_path, make_pdf(pages))
    assert told(one) == (OWN_IBAN, '2025-01-31', [('2025-01-15', 300.0)], ['unparsed'])


def test_dates_on_a_page_without_a_table_are_no_missing_bookings(tmp_path):
    """Eine Zeitspanne mit einem Betrag ist keine Buchung: Bei der liegen Buchungstag und Wert nah beieinander."""
    hints = [*HINTS, 'Zinssätze im Quartal', '01.01. 31.03. laut Aushang', '01.01. 31.03. Sollzins 9,75 %', 'gültig vom 01.01. 02.01. 1,00 S', '01.01. 31.03. Kontoführung 5,00 S',
             '01.01. 31.01. Kontoführung 5,00 S', '02.01. 03.01. ohne Betrag']
    one, = read(tmp_path, make_pdf([january()[0], hints]))
    assert one.warnings == []


def test_a_wrong_closing_balance_is_reported_at_its_own_statement(tmp_path):
    broken = [[line.replace('1.200,00', '1.200,01') if line.startswith('neuer') else line for line in january()[0]], HINTS]
    first, second = read(tmp_path, make_pdf([*december(), *broken]))
    assert first.warnings == [] and second.warnings == ['balance']


def test_a_statement_over_several_pages_is_one_statement(tmp_path):
    """Eine Buchung läuft über den Seitenumbruch, die IBAN steht nur auf Seite 1 – und am Ende folgt der nächste Auszug."""
    first, last = balances('31.12.2024', '900,00', '31.01.2025', '1.100,00')
    head, name, purpose = debit('20.01.')
    pages = [vbr_page('1/2025', '31.01.2025', 1, first, *credit('15.01.'), head), vbr_page('1/2025', '31.01.2025', 2, name, purpose, last), HINTS]
    one, = read(tmp_path, make_pdf(pages))
    assert told(one) == (OWN_IBAN, '2025-01-31', [('2025-01-15', 300.0), ('2025-01-20', -100.0)], [])
    assert (one.transactions[1].recipient, one.transactions[1].reference) == ('Muster AG', 'Rechnung 1')
    january_again, following = read(tmp_path, make_pdf([*pages, vbr_page('2/2025', '28.02.2025', 1, *debit('03.02.'))]))
    assert told(january_again) == told(one) and told(following)[2] == [('2025-02-03', -100.0)]


@pytest.mark.parametrize('sheet', [2, 10, 12])
def test_a_later_sheet_never_starts_a_statement_by_its_account(tmp_path, sheet):
    """Konto und IBAN zählen nur auf Blatt 1: Druckt die Bank sie auf den Folgeblättern anders, bleibt es ein Auszug. Zwei Konten trennt weiter ihr erstes Blatt."""
    later = [line.replace('Kontonummer 12345678', 'Kontonummer 0012345678') for line in vbr_page('1/2025', '31.01.2025', sheet, *credit('17.01.'))]
    one, = read(tmp_path, make_pdf([vbr_page('1/2025', '31.01.2025', 1, *debit('15.01.')), later]))
    assert [t.date for t in one.transactions] == ['2025-01-15', '2025-01-17']
    other = [vbr_page('1/2025', '31.01.2025', page, *credit('18.01.'), iban=OTHER_IBAN, account='87654321') for page in (1, 2)]
    first, second = read(tmp_path, make_pdf([vbr_page('1/2025', '31.01.2025', 1, *debit('15.01.')), later, *other]))
    assert [len(first.transactions), len(second.transactions), second.iban] == [2, 2, OTHER_IBAN]


def test_a_purpose_that_names_another_statement_does_not_start_one(tmp_path):
    body = [*debit('15.01.', purpose='Entgelt Kontoauszug Nr. 9/2023'), *credit('16.01.')]
    one, = read(tmp_path, make_pdf([vbr_page('1/2025', '31.01.2025', 1, *body), vbr_page('1/2025', '31.01.2025', 2, *credit('17.01.'))]))
    assert [t.date for t in one.transactions] == ['2025-01-15', '2025-01-16', '2025-01-17']
    assert one.transactions[0].reference == 'Entgelt Kontoauszug Nr. 9/2023'


def test_a_statement_without_bookings_between_two_others_is_kept_as_an_empty_one(tmp_path):
    first, last = balances('31.01.2025', '1.200,00', '28.02.2025', '1.200,00')
    statements = read(tmp_path, make_pdf([*january(), vbr_page('2/2025', '28.02.2025', 1, first, last)]))
    assert [len(s.transactions) for s in statements] == [1, 0] and statements[1].warnings == ['no_transactions']


def test_the_serialised_result_of_a_single_statement_has_no_new_key(tmp_path):
    path = tmp_path / 'auszug.pdf'
    path.write_bytes(make_pdf(january()))
    parser = DocumentParser(data_dir=str(tmp_path), log_dir=str(tmp_path))
    assert set(parser.parse_document(str(path))) == {'bank_code', 'iban', 'document_date', 'currency', 'transactions', 'warnings'}
    path.write_bytes(make_pdf([*january(), *february()]))
    result = parser.parse_document(str(path))
    following, = result['following']
    assert set(following) == {'bank_code', 'iban', 'document_date', 'currency', 'transactions', 'warnings'}
    assert [t['warnings'] for t in following['transactions']] == [[]]                      # auch der zweite Auszug ist geprüft


# ── DKB ──────────────────────────────────────────────────────────────────────

def dkb_pages(number, period, rows, opening, closing, iban=OWN_IBAN, account='1234567890', pages=1):
    """Ein DKB-Auszug über ``pages`` Seiten (alle Buchungen auf der ersten, die Salden auf der letzten)."""
    streams = []
    for page in range(pages):
        ops = ['BT', '/F1 10 Tf']

        def put(x, y, text, ops=ops):
            ops.extend([f'1 0 0 1 {x} {y} Tm', f'({escape_pdf_string(text)}) Tj'])
        put(40, 800, f'Kontoauszug Nummer {number} {period}')
        put(40, 786, f'Kontonummer {account} / IBAN {grouped(iban)}')
        put(40, 772, 'Bu.Tag Wert Vorgang Belastung Gutschrift')
        y = 560
        for day, amount, column in rows if page == 0 else ():
            put(30, y, day)
            put(80, y, day)
            put(130, y, 'Zahlung')
            put(520 if column == 'H' else 420, y, amount)
            put(130, y - 14, 'Muster AG')
            y -= 28
        if page == pages - 1:
            put(40, y - 10, f'ALTER KONTOSTAND {opening} +')
            put(40, y - 24, f'NEUER KONTOSTAND {closing} +')
        put(40, 40, 'DEUTSCHE KREDITBANK AG IBAN: DE02 2005 0550 1015 8713 93 BIC: TESTDEFFXXX')
        ops.append('ET')
        streams.append(ops)
    return streams


def text_page(lines):
    """Eine Seite, auf der nur diese Zeilen stehen."""
    ops = ['BT', '/F1 10 Tf']
    for number, line in enumerate(lines):
        ops.extend([f'1 0 0 1 40 {800 - 14 * number} Tm', f'({escape_pdf_string(line)}) Tj'])
    return [*ops, 'ET']


DKB_DECEMBER = ('012 / 2015', 'vom 05.12.2015 bis 04.01.2016', [('10.12.', '100,00', 'S'), ('04.01.', '1,00', 'S')], '1.000,00', '899,00')
DKB_JANUARY = ('001 / 2016', 'vom 05.01.2016 bis 04.02.2016', [('15.01.', '300,00', 'H')], '899,00', '1.199,00')


def test_two_dkb_statements_are_read_one_by_one(tmp_path):
    first, second = read(tmp_path, build_multi_page_pdf([*dkb_pages(*DKB_DECEMBER), *dkb_pages(*DKB_JANUARY, pages=2)]))
    assert told(first) == (OWN_IBAN, '2016-01-04', [('2015-12-10', -100.0), ('2016-01-04', -1.0)], [])
    assert told(second) == (OWN_IBAN, '2016-02-04', [('2016-01-15', 300.0)], [])


def test_the_dkb_statement_of_december_does_not_give_its_years_to_the_one_behind(tmp_path):
    """Jeder hat seinen eigenen Zeitraum: Die Buchung vom 15.01. gehört nach 2015, nicht nach 2014."""
    old = ('012 / 2014', 'vom 05.12.2014 bis 31.12.2014', [('10.12.', '100,00', 'S')], '1.000,00', '900,00')
    new = ('001 / 2015', 'vom 02.01.2015 bis 30.01.2015', [('15.01.', '300,00', 'H')], '900,00', '1.200,00')
    first, second = read(tmp_path, build_multi_page_pdf([*dkb_pages(*old), *dkb_pages(*new)]))
    assert [told(first)[2], told(second)[2]] == [[('2014-12-10', -100.0)], [('2015-01-15', 300.0)]] and first.warnings == second.warnings == []


def test_two_dkb_accounts_in_one_file_keep_their_bookings_apart(tmp_path):
    first, second = read(tmp_path, build_multi_page_pdf([*dkb_pages(*DKB_JANUARY), *dkb_pages(*DKB_JANUARY, iban=OTHER_IBAN, account='99')]))
    assert (first.iban, second.iban) == (OWN_IBAN, OTHER_IBAN) and len(first.transactions) == len(second.transactions) == 1


def test_the_head_of_a_dkb_page_ends_where_its_bookings_begin():
    """Der Zweck einer Buchung kann einen anderen Auszug nennen – auch auf einer Seite, deren Kopf selbst nichts sagt."""
    head = 'Kontoauszug Nummer 002 / 2016 vom 05.01.2016 bis 04.02.2016\nKontonummer 1234567890 / IBAN DE89 3704 0044 0532 0130 00\n'
    other = '04.01. 04.01. Lastschrift 1,00\nEntgelt Kontoauszug Nummer 009 / 2015 vom 01.01.2015 bis 02.02.2015\nKontonummer 99 IBAN DE02 1203 0000 0000 2020 51'
    said = {'number': '002/2016', 'period': 'vom05.01.2016bis04.02.2016', 'account': '1234567890', 'iban': OWN_IBAN}
    assert _dkb_page_head(head + 'Bu.Tag Wert Vorgang\n' + other) == _dkb_page_head(head + other) == said
    assert _dkb_page_head('Bu.Tag Wert Vorgang\n' + other) == _dkb_page_head(other) == _dkb_page_head('') == {}


DKB_HEAD = f'Kontoauszug Nummer 002 / 2016 vom 05.01.2016 bis 04.02.2016\nKontonummer 1234567890 / IBAN {grouped(OWN_IBAN)}\nBu.Tag Wert Vorgang\n'


@pytest.mark.parametrize('old, new', [('002 / 2016', '003 / 2016'), ('bis 04.02.2016', 'bis 05.02.2016'), ('1234567890', '99'), (grouped(OWN_IBAN), grouped(OTHER_IBAN))],
                         ids=['Nummer', 'Zeitraum', 'Kontonummer', 'IBAN'])
def test_each_mark_of_a_dkb_page_alone_starts_a_statement(old, new):
    pages = [DKB_HEAD + '05.01.', DKB_HEAD + '06.01.', DKB_HEAD.replace(old, new) + '07.01.']
    assert statement_sections(pages, _dkb_page_head) == [[0, 1], [2]]


@pytest.mark.parametrize('annex', [['Anlage Nr. 1', 'Abrechnung 30.12.2015', 'Abrechnungszeitraum vom 01.10.2015 bis 31.12.2015'], ['Ihre Karte wird ueber', f'IBAN {grouped(OTHER_IBAN)} abgerechnet'],
                                   ['Kontoauszug Nummer 011 / 2015 liegt bei', 'Kontonummer 99']], ids=['Zeitraum', 'IBAN', 'Nummer'])
@pytest.mark.parametrize('place', [0, 1, 2])
def test_an_annex_without_a_table_stays_with_its_dkb_statement(tmp_path, annex, place):
    """Eine Anlage oder Hinweisseite nennt einen anderen Zeitraum oder ein anderes Konto: Sie beginnt keinen Auszug und gibt ihm weder Jahr noch Konto."""
    pages = dkb_pages(*DKB_DECEMBER, pages=2)
    pages.insert(place, text_page(annex))
    one, = read(tmp_path, build_multi_page_pdf(pages))
    assert told(one) == (OWN_IBAN, '2016-01-04', [('2015-12-10', -100.0), ('2016-01-04', -1.0)], [])


def test_the_same_dkb_statement_twice_in_a_file_is_two_statements(tmp_path):
    rows = [('15.01.', '300,00', 'H'), ('16.01.', '300,00', 'S')]
    pages = dkb_pages('001 / 2016', 'vom 05.01.2016 bis 04.02.2016', rows, '899,00', '899,00', pages=2)
    one, two = read(tmp_path, build_multi_page_pdf([*pages, *pages]))
    assert told(one) == told(two) == (OWN_IBAN, '2016-02-04', [('2016-01-15', 300.0), ('2016-01-16', -300.0)], [])


def test_a_dkb_statement_over_two_pages_is_one_statement(tmp_path):
    one, = read(tmp_path, build_multi_page_pdf(dkb_pages(*DKB_JANUARY, pages=2)))
    assert told(one) == (OWN_IBAN, '2016-02-04', [('2016-01-15', 300.0)], [])


def test_a_dkb_statement_that_breaks_off_does_not_take_the_next_one_with_it(tmp_path, monkeypatch):
    real, calls = DocumentParser._parse_dkb_page, []

    def breaking(self, page, *args):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError('Seite nicht lesbar')
        return real(self, page, *args)
    monkeypatch.setattr(DocumentParser, '_parse_dkb_page', breaking)
    first, second = read(tmp_path, build_multi_page_pdf([*dkb_pages(*DKB_DECEMBER), *dkb_pages(*DKB_JANUARY)]))
    assert first.transactions == [] and 'parse_error' in first.warnings
    assert told(second) == (OWN_IBAN, '2016-02-04', [('2016-01-15', 300.0)], [])


# ── Über den Upload: je Auszug eine Karte ────────────────────────────────────

def test_the_preview_shows_one_card_per_statement_and_the_import_books_the_right_years(server_port, giro):
    data = json.loads(upload(server_port, giro, ('zusammen.pdf', make_pdf([*december(), *january(), *february()]))).text)
    assert data['other_files'] == []
    assert [(f['filename'], f['document_date'][:10], f['status'], f['warnings'], [t['date'] for t in f['transactions']]) for f in data['files']] == [
        ('zusammen.pdf (Auszug 1)', '2024-12-31', 'ok', [], ['2024-12-10']), ('zusammen.pdf (Auszug 2)', '2025-01-31', 'ok', [], ['2025-01-15']),
        ('zusammen.pdf (Auszug 3)', '2025-02-28', 'ok', [], ['2025-02-03'])]
    assert os.path.isfile(os.path.join(admin_dir(), 'Belege', '2024', 'Konten', 'VBR', 'zusammen.pdf'))          # EINE Datei, abgelegt nach dem ersten Auszug


def test_each_card_carries_the_account_and_the_findings_of_its_own_statement(server_port, giro):
    giro.db.insert_account('Zweit', 'Owner', OTHER_IBAN, 'TESTDEFF', 'Testbank', skr_account=1810)
    broken = [line.replace('1.200,00', '1.200,01') if line.startswith('neuer') else line for line in january(iban=OTHER_IBAN, account='87654321')[0]]
    data = json.loads(upload(server_port, giro, ('zusammen.pdf', make_pdf([*january(), broken]))).text)
    assert [(f['iban'], f['account_name'], f['status'], f['warnings']) for f in data['files']] == [(OWN_IBAN, 'Giro', 'ok', []), (OTHER_IBAN, 'Zweit', 'warn', ['balance'])]
    _confirm(server_port, giro, data['import_id'])
    accounts = {row[0]: row[1] for row in giro.db.fetch_accounts()}
    with closing(giro.db._get_connection()) as conn:
        assert sorted(accounts[row[0]] for row in conn.execute("SELECT Account_ID FROM Bookings WHERE BookingType = 'bank'")) == ['Giro', 'Zweit']


def test_the_same_statement_twice_in_a_file_is_booked_once(server_port, giro):
    data = json.loads(upload(server_port, giro, ('zusammen.pdf', make_pdf(january() * 2))).text)
    assert [(f['filename'], f['total'], f['new_count'], f['dup_count']) for f in data['files']] == [('zusammen.pdf (Auszug 1)', 1, 1, 0), ('zusammen.pdf (Auszug 2)', 1, 0, 1)]
    _confirm(server_port, giro, data['import_id'])
    assert [tuple(row) for row in _bookings(giro)] == [('2025-01-15', to_minor('300.00'))]


def test_an_empty_statement_of_the_file_is_reported_beside_the_cards_of_the_others(server_port, giro):
    first, last = balances('31.01.2025', '1.200,00', '28.02.2025', '1.200,00')
    data = json.loads(upload(server_port, giro, ('zusammen.pdf', make_pdf([*january(), vbr_page('2/2025', '28.02.2025', 1, first, last)]))).text)
    assert [f['filename'] for f in data['files']] == ['zusammen.pdf (Auszug 1)']
    (entry,) = data['other_files']
    assert (entry['filename'], entry['status'], entry['error']) == ('zusammen.pdf (Auszug 2)', 'warning', 'Kontoauszug erkannt, aber keine Umsätze gelesen.')
