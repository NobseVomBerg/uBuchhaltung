# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Leser der DKB-Auszüge (PDF) rät kein Datum: Ein Buchungstag, den es nicht gibt, bleibt leer und trägt den Befund ``date`` – die Vorschau
kennzeichnet die Zeile (``incomplete``), der Import bucht sie nicht. Nennt der Kopf keinen Zeitraum, steht das als ``no_year`` am Auszug; bricht das
Lesen mitten im Auszug ab, als ``parse_error``. Nie steht das heutige Datum an einer Buchung, ohne dass der Auszug es sagt.

Namen, Beträge und Daten sind erfundene Testwerte; die IBAN ist die erlaubte Test-IBAN.
"""
import json
import os

import pytest

from document_parser import DocumentParser
from tests.test_backup_download import admin_dir
from tests.test_statement_import_guards import OWN_IBAN
from tests.test_statement_read_isolated import dkb_pages, dkb_pdf
from tests.test_statement_upload_preview import giro, pending_of  # noqa: F401  (Fixture)
from tests.test_upload_feedback import upload

DEBIT = ('06.01.', 'Lastschrift', '120,50', 'S', ['Musterhaendler GmbH', 'Rechnung 4711'])


def credit(day):
    return (day, 'Gutschrift', '300,00', 'H', ['Beispiel Kunde GmbH'])


def read(tmp_path, data, name='auszug.pdf'):
    """Die PDF lesen, wie es der Kindprozess tut (``DocumentParser.parse_document``)."""
    path = tmp_path / name
    path.write_bytes(data)
    return DocumentParser(data_dir=str(tmp_path), log_dir=str(tmp_path)).parse_document(str(path))


@pytest.mark.parametrize('day, period', [
    ('31.02.', 'vom 05.01.2016 bis 04.02.2016'),
    ('30.02.', 'vom 05.01.2016 bis 04.02.2016'),
    ('29.02.', 'vom 05.02.2015 bis 04.03.2015'),          # 2015 hat keinen 29. Februar
    ('05.13.', 'vom 05.01.2016 bis 04.02.2016'),
    ('00.01.', 'vom 05.01.2016 bis 04.02.2016'),
])
def test_a_booking_day_that_does_not_exist_stays_empty_and_is_reported(tmp_path, day, period):
    result = read(tmp_path, dkb_pdf([DEBIT, credit(day)], period=period))
    assert result['bank_code'] == 'DKB' and result['warnings'] == []                  # die Salden stimmen: Beide Buchungen sind gelesen
    first, second = result['transactions']
    assert (first['date'][4:], first['warnings']) == ('-01-06', [])                   # die Nachbarzeile behält ihr Datum
    assert (second['date'], second['amount'], second['recipient'], second['warnings']) == (None, 300.0, 'Beispiel Kunde GmbH', ['date'])


def test_the_29th_of_february_of_a_leap_year_is_a_date(tmp_path):
    result = read(tmp_path, dkb_pdf([DEBIT, credit('29.02.')], period='vom 05.02.2016 bis 04.03.2016'))
    assert [(t['date'], t['warnings']) for t in result['transactions']] == [('2016-01-06', []), ('2016-02-29', [])]


def test_the_preview_marks_the_booking_without_a_date_as_not_importable(server_port, giro):
    pdf = dkb_pdf([DEBIT, credit('31.02.')])
    data = json.loads(upload(server_port, giro, ('auszug_dkb.pdf', pdf)).text)
    card, = data['files']
    assert (card['bank_code'], card['total'], card['new_count'], card['status']) == ('DKB', 2, 1, 'warn')
    ok, empty = card['transactions']
    assert (ok['date'], ok['importable'], ok['warn']) == ('2016-01-06', True, [])
    assert (empty['date'], empty['importable'], empty['warn']) == (None, False, ['date', 'incomplete'])
    stored = pending_of(data)['files'][0]
    assert [t['date'] for t in stored['transactions']] == ['2016-01-06', None]        # auch die Zwischenablage trägt kein geratenes Datum
    assert os.path.isfile(os.path.join(admin_dir(), 'Belege', '2016', 'Konten', 'DKB', 'auszug_dkb.pdf'))


def test_a_header_without_a_period_is_reported_at_the_statement(tmp_path):
    """Ohne Zeitraum im Kopf kennt der Leser das Jahr nicht: Die Buchungen tragen das laufende, und der Auszug sagt es (``no_year``)."""
    result = read(tmp_path, dkb_pdf([DEBIT], closing='879,50', period=''))
    assert result['warnings'] == ['no_year'] and result['document_date'] is None
    assert [t['date'][4:] for t in result['transactions']] == ['-01-06']


def test_a_header_with_a_period_gives_the_year_and_no_finding(tmp_path):
    result = read(tmp_path, dkb_pdf([DEBIT], closing='879,50'))
    assert result['warnings'] == [] and [t['date'] for t in result['transactions']] == ['2016-01-06']


def test_a_document_without_bookings_does_not_report_a_missing_year(tmp_path):
    """Ohne Buchung gibt es kein Datum, das zu prüfen wäre: Der Befund ``no_year`` stünde nur als Rauschen da."""
    result = read(tmp_path, dkb_pdf([], closing='1.000,00', period=''))
    assert result['transactions'] == [] and 'no_year' not in result['warnings'] and 'no_transactions' in result['warnings']


@pytest.mark.parametrize('header, expected', [
    ('Kontoauszug Nummer 004 / 2016 vom 07.03.2016 bis 01.04.2016', (2016, 2016)),
    ('Kontoauszug Nummer 001 / 2017 vom 05.12.2016 bis 04.01.2017', (2016, 2017)),
    ('Kontoauszug Nummer 004 / 2016', None),
    ('', None),
])
def test_the_year_range_comes_from_the_header_only(header, expected):
    assert DocumentParser._dkb_year_range(header) == expected


def test_a_reading_that_breaks_off_keeps_what_was_read_and_says_so(tmp_path, monkeypatch):
    """Scheitert das Lesen auf der zweiten Seite, bleiben die Buchungen der ersten – aber nie ohne den Befund ``parse_error``."""
    real, calls = DocumentParser._parse_dkb_page, []

    def breaking(self, page, year_from, year_to):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError('Seite nicht lesbar')
        return real(self, page, year_from, year_to)
    monkeypatch.setattr(DocumentParser, '_parse_dkb_page', breaking)
    result = read(tmp_path, dkb_pages(3))
    assert len(result['transactions']) == 5 and len(calls) == 2
    assert result['warnings'][0] == 'parse_error' and 'balance' in result['warnings']    # fehlt eine Seite, stimmt auch die Saldenrechnung nicht


def test_a_reading_that_breaks_off_still_reports_the_missing_year(tmp_path, monkeypatch):
    """Kein Zeitraum im Kopf UND Abbruch auf der zweiten Seite: Die Buchungen der ersten tragen das laufende Jahr – der Auszug sagt beides."""
    real, calls = DocumentParser._parse_dkb_page, []

    def breaking(self, page, year_from, year_to):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError('Seite nicht lesbar')
        return real(self, page, year_from, year_to)
    monkeypatch.setattr(DocumentParser, '_parse_dkb_page', breaking)
    monkeypatch.setattr(DocumentParser, '_dkb_year_range', staticmethod(lambda header: None))
    result = read(tmp_path, dkb_pages(3))
    assert len(result['transactions']) == 5
    assert result['warnings'][:2] == ['parse_error', 'no_year']


def test_a_complete_reading_carries_no_finding(tmp_path):
    result = read(tmp_path, dkb_pages(3))
    assert len(result['transactions']) == 15 and result['warnings'] == []
