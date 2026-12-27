# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine hochgeladene PDF liest nie der Serverprozess: Das Lesen von Kontoauszügen und das Datum eines Belegs laufen im Kindprozess.

``document_parser.parse_document_isolated`` startet ``python -m importers.worker`` über den gemeinsamen Läufer (``childproc``, siehe ``tests/test_childproc.py``).
Geprüft wird hier:

* **Treue:** Für jede PDF – Kontoauszüge beider Banken (echte PDFs mit ``make_pdf`` der Auszug-Tests), mit Warnungen, mit Saldo-Abweichung, mehrseitig, ein
  Dokument, das kein Auszug ist, eine kaputte Datei – ist das Ergebnis des Kindprozesses Wert für Wert und Typ für Typ das von ``DocumentParser.parse_document``
  im selben Prozess (``tests/test_statement_wire.py`` prüft die Kodierung selbst).
* **Worker:** Kopfzeile, Grenzen (gesetzt, bevor die Datei gelesen wird), eigener Temp-Ordner, nichts auf stdout außer dem Ergebnis, ein unbekannter Typ im Ergebnis
  endet mit Fehler.
* **Einstieg:** Zeitlimit, Absturz, Speicher, Ausgabe, zu große Datei – jedes ist eine ``StatementReadError`` mit fester Kennung, nie ein leerer Auszug und nie ein
  allgemeines Dokument; das Kind bekommt keinen Pfad des Servers, nur die Positivliste der Umgebung und einen privaten Temp-Ordner, den der Server in jedem Ausgang
  entfernt.
* **Wege:** Der Upload der Seite „Buchungen“ (``/upload_receipts``) und der Belege-Seite (``/receipts/upload``) lesen im Kindprozess; scheitert das, ist es dort
  „kein Datum“ mit angelegtem Beleg, hier ein Fehler dieser Datei mit festem Satz – ohne Ablage, ohne Vorschau –, und der Server antwortet danach normal weiter.
* **Höchstens ein Kind zugleich** je Serverprozess (``document_parser._read_lock``): Ein zweiter Aufruf wartet auf den ersten und liefert danach sein eigenes Ergebnis;
  seine Wartezeit zählt in sein Zeitlimit (reicht es nicht, endet er mit ``busy`` und ohne Kind – eigener Grund, eigener Satz auf der Seite „Buchungen“); nach
  jedem Ausgang ist die Sperre frei. Das gilt für beide Wege.
* **Speicher:** Ein erschöpfter Speicher kommt nie als Ergebnis zurück – nicht als leeres Dokument, nicht als halber Auszug. Zwei Sicherungen, jede für sich
  bewiesen: die Importer reichen einen ``MemoryError`` auch dann weiter, wenn pdfplumber ihn verpackt hat (``pdftext.out_of_memory``; ``MemoryError`` in
  ``PDFPageInterpreter.process_page`` auf jeder Seite, im echten Worker und im Prozess der Tests, dazu ein Durchlauf über knappe Speichergrenzen), und der Worker
  gibt kein Ergebnis zurück, wenn sein Adressraum die Grenze bis auf ``MEMORY_RESERVE`` erreicht hat (ein wirklich ausgeschöpfter Speicher mit verschlucktem
  Fehler). Jede Seite wird nach dem Lesen freigegeben: Der Speicher hängt nicht von der Seitenzahl ab, und das Ergebnis bleibt dasselbe.

Alle Namen, Beträge und Daten sind erfundene Testwerte; „heute“ ist ein festes Datum (``receipt_files._today``).
"""
import ast
import concurrent.futures
import io
import json
import logging
import os
import pathlib
import sys
import tempfile
import threading
import time
import types
import warnings

import pytest

import childproc
from importers import document_parser
from importers.document_parser import DocumentParser, StatementReadError, parse_document_isolated
from export.pdf_core import build_multi_page_pdf, escape_pdf_string
from importers import pdftext, wire, worker
from server import receipt_files
from server.app import MAX_UPLOAD_BODY
from tests.test_backup_download import admin_dir
from tests.test_childproc import has_ended
from tests.test_receipt_upload import created, files_in
from tests.test_receipt_upload import upload as upload_receipts
from server.upload_handler import RECEIPT_STATEMENT_HINT, STATEMENT_BUSY
from tests.test_statement_import_guards import A_BOOKING, B_BOOKING, CLOSING_LINE, FOOT, OPENING_LINE, head, make_pdf, one_page
from tests.test_statement_upload_preview import giro  # noqa: F401  (Fixture)
from tests.test_statement_wire import same
from tests.test_upload_feedback import upload as upload_statements

ROOT = pathlib.Path(__file__).resolve().parent.parent
DAY = '2026-03-04'
POSIX_ONLY = pytest.mark.skipif(os.name != 'posix', reason='RLIMIT_AS und Signale gibt es nur unter POSIX')
LINUX_ONLY = pytest.mark.skipif(not os.path.exists('/proc/self/status'), reason='Der Spitzenverbrauch (VmPeak) steht unter /proc')

MIB, GIB = 1024 ** 2, 1024 ** 3

TIMEOUT_SENTENCE = 'Die Datei ließ sich nicht in der vorgesehenen Zeit lesen und wurde nicht importiert.'
UNREADABLE_SENTENCE = 'Die Datei ließ sich nicht lesen und wurde nicht importiert.'
BUSY_SENTENCE = 'Gerade wird eine andere Datei gelesen – bitte die Datei gleich noch einmal hochladen. Es wurde nichts importiert.'


def python(code):
    return [sys.executable, '-c', code]


# ── Auszüge als echte PDF ────────────────────────────────────────────────────

def dkb_pdf(rows, opening='1.000,00', closing='1.179,50', period='vom 05.01.2016 bis 04.02.2016'):
    """Ein Auszug im Aufbau der DKB: Belastung und Gutschrift stehen in zwei Spalten (x-Lage des Betrags), Wörter an eigenen Positionen.
    ``rows``: ``(Tag, Art, Betrag als Text, 'S' (Belastung) oder 'H' (Gutschrift), Detailzeilen)``; ``period``: der Zeitraum in der Kopfzeile."""
    ops = ['BT', '/F1 10 Tf']

    def put(x, y, text):
        ops.extend([f'1 0 0 1 {x} {y} Tm', f'({escape_pdf_string(text)}) Tj'])

    put(40, 800, f'Kontoauszug Nummer 002 / 2016 {period}'.rstrip())
    put(40, 786, 'Kontonummer 1234567890 / IBAN DE89 3704 0044 0532 0130 00')
    put(40, 772, 'Bu.Tag Wert Vorgang Belastung Gutschrift')
    y = 560
    for day, kind, amount, column, details in rows:
        put(30, y, day)
        put(80, y, day)
        put(130, y, kind)
        put(520 if column == 'H' else 420, y, amount)
        y -= 14
        for line in details:
            put(130, y, line)
            y -= 14
    put(40, y - 10, f'ALTER KONTOSTAND {opening} +')
    put(40, y - 24, f'NEUER KONTOSTAND {closing} +')
    put(40, 40, 'DEUTSCHE KREDITBANK AG IBAN: DE02 2005 0550 1015 8713 93 BIC: TESTDEFFXXX')
    ops.append('ET')
    return build_multi_page_pdf([ops])


def many_bookings(pages, per_page):
    """Ein VBR-Auszug über ``pages`` Seiten mit je ``per_page`` Buchungen (je Kopfzeile und Empfänger); der Schlusssaldo stimmt."""
    total, out = 0, []
    for page in range(pages):
        body = [OPENING_LINE] if page == 0 else []
        for number in range(per_page):
            cents = 100 + (page * per_page + number) * 37 % 90000
            total += cents
            body += [f'{1 + number % 27:02d}.01. {1 + number % 27:02d}.01. Gutschrift {cents // 100},{cents % 100:02d} H', f'Beispiel Kunde {page}-{number} GmbH']
        if page == pages - 1:
            closing = 100000 + total
            body.append(f'neuer Kontostand vom 03.02.2025 {closing // 100:,}'.replace(',', '.') + f',{closing % 100:02d} H')
        out.append(head(created='03.02.2025') + body + FOOT)
    return make_pdf(out)


def dkb_pages(pages, per_page=5):
    """Ein DKB-Auszug über ``pages`` Seiten: Kopf und Fuß auf jeder Seite, die Salden am Ende der letzten; der Schlusssaldo stimmt."""
    streams, total = [], 0
    for page in range(pages):
        ops = ['BT', '/F1 10 Tf']

        def put(x, y, text, ops=ops):
            ops.extend([f'1 0 0 1 {x} {y} Tm', f'({escape_pdf_string(text)}) Tj'])
        put(40, 800, 'Kontoauszug Nummer 002 / 2016 vom 05.01.2016 bis 04.02.2016')
        put(40, 786, 'Kontonummer 1234567890 / IBAN DE89 3704 0044 0532 0130 00')
        put(40, 772, 'Bu.Tag Wert Vorgang Belastung Gutschrift')
        y = 560
        for number in range(per_page):
            cents = 100 + (page * per_page + number) * 37 % 90000
            total += cents
            day = f'{1 + number % 27:02d}.01.'
            put(30, y, day)
            put(80, y, day)
            put(130, y, 'Zahlungseingang')
            put(520, y, f'{cents // 100},{cents % 100:02d}')
            put(130, y - 14, f'Beispiel Kunde {page}-{number} GmbH')
            put(130, y - 28, f'Rechnung {page * per_page + number}')
            y -= 42
        if page == pages - 1:
            closing = 100000 + total
            put(40, y - 10, 'ALTER KONTOSTAND 1.000,00 +')
            put(40, y - 24, f'NEUER KONTOSTAND {closing // 100:,}'.replace(',', '.') + f',{closing % 100:02d} +')
        put(40, 40, 'DEUTSCHE KREDITBANK AG IBAN: DE02 2005 0550 1015 8713 93 BIC: TESTDEFFXXX')
        ops.append('ET')
        streams.append(ops)
    return build_multi_page_pdf(streams)


def text_pages(pages, lines=8):
    """Ein Dokument, das kein Auszug ist, über ``pages`` Seiten reinen Textes."""
    return make_pdf([[f'Seite {page} Zeile {line} Mietvertrag ueber Raeume im Erdgeschoss und weitere Vereinbarungen' for line in range(lines)]
                     for page in range(pages)])


def generic_pdf(*lines):
    return make_pdf([list(lines)])


# Jeder Fall baut seine Datei erst im Test (``build_multi_page_pdf`` setzt die Erstellzeit): ``(Dateiname, Bytes)``; dazu, was das Ergebnis sein muss
# (Art, Zahl der Umsätze, Befunde) – damit „beide gleich“ nicht heißt „beide gleich leer“.
CASES = {
    'VBR-über-den-Jahreswechsel': (lambda: ('auszug.pdf', make_pdf(one_page(OPENING_LINE, *A_BOOKING, *B_BOOKING, CLOSING_LINE))), ('VBR', 2, [])),
    'VBR-Buchung-über-den-Seitenumbruch': (lambda: ('auszug.pdf', make_pdf([head() + [OPENING_LINE, *A_BOOKING[:1]] + FOOT,
                                                                           head() + [*A_BOOKING[1:], *B_BOOKING, CLOSING_LINE] + FOOT])), ('VBR', 2, [])),
    'VBR-Schlusssaldo-weicht-ab': (lambda: ('auszug.pdf', make_pdf(one_page(OPENING_LINE, *A_BOOKING, *B_BOOKING,
                                                                            CLOSING_LINE.replace('1.179,50', '1.179,51')))), ('VBR', 2, ['balance'])),
    'VBR-ohne-Salden': (lambda: ('auszug.pdf', make_pdf(one_page(*A_BOOKING, *B_BOOKING))), ('VBR', 2, ['no_balance'])),
    'VBR-Zeile-ohne-Betrag': (lambda: ('auszug.pdf', make_pdf(one_page(OPENING_LINE, *A_BOOKING, *B_BOOKING, '05.01. 05.01. Lastschrift Telefon',
                                                                       '50,00 S', 'Verlorener Umsatz', CLOSING_LINE.replace('1.179,50', '1.129,50')))),
                              ('VBR', 2, ['unparsed', 'balance'])),
    'VBR-ohne-Jahr-im-Kopf': (lambda: ('auszug.pdf', make_pdf([['Volksbank Musterstadt eG', 'IBAN: DE89 3704 0044 0532 0130 00 BIC: GENODEF1XXX',
                                                                'Bu-Tag Wert Vorgang', OPENING_LINE, *A_BOOKING, CLOSING_LINE] + FOOT])),
                              ('VBR', 1, ['no_year', 'balance'])),
    'VBR-ohne-Umsätze': (lambda: ('leer.pdf', make_pdf(one_page(OPENING_LINE, CLOSING_LINE))), ('VBR', 0, ['balance', 'no_transactions'])),
    'VBR-sechs-Seiten': (lambda: ('gross.pdf', many_bookings(6, 15)), ('VBR', 90, [])),
    'DKB-drei-Seiten': (lambda: ('dkb.pdf', dkb_pages(3)), ('DKB', 15, [])),
    'Dokument-vier-Seiten-Text': (lambda: ('vertrag.pdf', text_pages(4)), ('generic', 0, [])),
    'DKB-Belastung-und-Gutschrift': (lambda: ('dkb.pdf', dkb_pdf([('06.01.', 'Lastschrift', '120,50', 'S', ['Musterhaendler GmbH', 'Rechnung 4711']),
                                                                  ('07.01.', 'Zahlungseingang', '300,00', 'H', ['Beispiel Kunde GmbH', 'Zahlung Rechnung 12'])])),
                                     ('DKB', 2, [])),
    'DKB-Saldo-weicht-ab': (lambda: ('dkb.pdf', dkb_pdf([('06.01.', 'Lastschrift', '120,50', 'S', ['Musterhaendler GmbH'])], closing='1.179,50')),
                            ('DKB', 1, ['balance'])),
    'Bank-am-Dateinamen-erkannt': (lambda: ('Kontoauszug_007.pdf', generic_pdf('Mietvertrag', 'ueber Raeume im Erdgeschoss')), ('DKB', 0, ['no_balance', 'no_transactions', 'no_iban'])),
    'Bank-am-Dateinamen-mit-Umlaut': (lambda: ('Kontoauszug_ä (1).pdf', generic_pdf('Mietvertrag')), ('DKB', 0, ['no_balance', 'no_transactions', 'no_iban'])),
    'Dokument-kein-Auszug': (lambda: ('vertrag.pdf', generic_pdf('Mietvertrag', 'ueber Raeume im Erdgeschoss', 'Seite 1')), ('generic', 0, [])),
    'Dokument-mit-Datum-IBAN-und-Umlauten': (lambda: ('rechnung.pdf', generic_pdf('Rechnung für Müller & Söhne', 'erstellt am 15.02.2026',
                                                                                 'IBAN: DE89 3704 0044 0532 0130 00 BIC: GENODEF1XXX')),
                                             ('generic', 0, [])),
    'kaputte-PDF': (lambda: ('kaputt.pdf', b'%PDF-1.4\nkaputt'), ('generic', 0, [])),
    'kein-PDF': (lambda: ('notiz.pdf', 'Müller\n'.encode()), ('generic', 0, [])),
    'leere-Datei': (lambda: ('leer.pdf', b''), ('generic', 0, [])),
}


def summary(result):
    """``(Art, Zahl der Umsätze, Befunde am Beleg)`` – Art ist die Bank oder ``generic``."""
    if 'transactions' in result:
        return result['bank_code'], len(result['transactions']), result['warnings']
    return result['type'], 0, []


def direct(tmp_path, name, data):
    """Dasselbe Lesen im Prozess der Tests: die Datei unter diesem Namen, ``DocumentParser.parse_document``."""
    path = tmp_path / name
    path.write_bytes(data)
    return DocumentParser(data_dir=str(tmp_path), log_dir=str(tmp_path)).parse_document(str(path))


@pytest.mark.parametrize('case', CASES)
def test_the_result_of_the_child_is_the_result_of_the_parser_value_for_value_and_type_for_type(case, tmp_path):
    name, data = CASES[case][0]()
    expected = direct(tmp_path, name, data)
    isolated = parse_document_isolated(name, data)
    assert same(isolated, expected), (isolated, expected)
    assert isolated == expected
    assert summary(isolated) == CASES[case][1]                                                       # der Fall ist, was er sein soll


def test_the_types_of_a_statement_survive_the_child():
    name, data = CASES['VBR-über-den-Jahreswechsel'][0]()
    result = parse_document_isolated(name, data)
    assert type(result['document_date']).__name__ == 'datetime' and str(result['document_date']) == '2025-01-03 00:00:00'
    assert [type(row['amount']) for row in result['transactions']] == [float, float] and [row['amount'] for row in result['transactions']] == [-120.5, 300.0]
    generic = parse_document_isolated(*CASES['Dokument-mit-Datum-IBAN-und-Umlauten'][0]())
    assert type(generic['date']).__name__ == 'datetime' and generic['iban'] == 'DE89370400440532013000'
    assert generic['type'] == 'generic' and 'Müller & Söhne' in generic['text']                       # Umlaute überstehen den Weg


def test_a_big_text_pdf_with_every_kind_of_character_arrives_unchanged(tmp_path):
    lines = [f'Zeile {number} Gebühr € 12,50 – "Anführung" Müller & Söhne ß ä ö ü' for number in range(120)]
    data = generic_pdf(*lines)
    assert same(parse_document_isolated('text.pdf', data), direct(tmp_path, 'text.pdf', data))


@pytest.mark.parametrize('given, used', [
    ('../../etc/Kontoauszug_007.pdf', 'Kontoauszug_007.pdf'), ('..\\x\\y\\Kontoauszug_007.pdf', 'Kontoauszug_007.pdf'), ('/abs/Kontoauszug_007.pdf', 'Kontoauszug_007.pdf'),
    ('a\0Kontoauszug_007.pdf', 'a_Kontoauszug_007.pdf'), ('', 'dokument.pdf'), ('.', 'dokument.pdf'), ('..', 'dokument.pdf'), (None, 'dokument.pdf'),
    ('Kontoauszug_007.pdf', 'Kontoauszug_007.pdf')])
def test_the_child_gets_only_the_plain_name_of_the_file_and_that_name_decides_the_bank_as_before(given, used, tmp_path):
    assert document_parser._plain_name(given) == used
    data = generic_pdf('Mietvertrag')
    assert same(parse_document_isolated(given, data), direct(tmp_path, used, data))


# ── Der Worker: Kopfzeile ────────────────────────────────────────────────────

def head_line(**overrides):
    request = {'name': 'a.pdf', 'timeout': 120, 'memory': 4 * 1024 ** 3, **overrides}
    return json.dumps(request).encode('utf-8') + b'\n'


def test_the_header_of_the_worker_is_checked_strictly():
    assert worker.parse_header(head_line()) == ('a.pdf', 120.0, 4 * 1024 ** 3)
    assert worker.parse_header(head_line(name='Kontoauszug ä (1).pdf', timeout=0.5, memory=1)) == ('Kontoauszug ä (1).pdf', 0.5, 1)
    bad = [b'', b'\n', b'kein JSON\n', b'[]\n', b'null\n', head_line()[:-1], head_line() + b'x', b'\xff\xfe\n',
           b'{"name": "a.pdf", "timeout": 5}\n', b'{"name": "a.pdf", "memory": 5}\n', b'{"timeout": 5, "memory": 5}\n',
           head_line(name=5), head_line(name=None), head_line(name=''), head_line(name='.'), head_line(name='..'), head_line(name='a/b.pdf'),
           head_line(name='a\\b.pdf'), head_line(name='/etc/passwd'), head_line(name='a\0b.pdf'), head_line(name='x' * 256),
           head_line(timeout=0), head_line(timeout=-1), head_line(timeout=True), head_line(timeout='5'), head_line(timeout=None),
           head_line(timeout=childproc.MAX_TIMEOUT + 1), head_line(timeout=float('inf')),
           head_line(memory=0), head_line(memory=-1), head_line(memory=True), head_line(memory=1.5), head_line(memory='4'), head_line(memory=None),
           head_line(memory=worker.MAX_MEMORY + 1), b'x' * (childproc.MAX_HEADER_BYTES + 1) + b'\n']
    for line in bad:
        assert worker.parse_header(line) is None, line[:60]
    assert worker.parse_header(head_line(name='x' * 255)) is not None                                 # genau die Grenze eines Dateinamens


# ── Der Worker im eigenen Prozess der Tests ──────────────────────────────────

class FakeResource:
    RLIMIT_AS, RLIMIT_CPU, RLIM_INFINITY = 9, 0, -1

    def __init__(self):
        self.calls = []

    def getrlimit(self, which):
        return (-1, -1)

    def setrlimit(self, which, limits):
        self.calls.append((which, limits))


@pytest.fixture
def run_worker(monkeypatch):
    """``worker.main()`` im Prozess der Tests: stdin/stdout durch Puffer ersetzt, die Grenzen des Systems nie gesetzt (``childproc.resource`` fehlt – sonst
    begrenzte der Test seinen eigenen Prozess), Logging und Warnungen danach wie vorher. ``run.out`` ist, was auf stdout geschrieben wurde."""
    monkeypatch.setattr(childproc, 'resource', None)
    monkeypatch.setattr(childproc, 'peak_memory', lambda: None)                  # der Spitzenwert des Prozesses der Tests sagt nichts über das Lesen
    monkeypatch.setattr(logging.root.manager, 'disable', logging.root.manager.disable)

    def run(stdin_bytes):
        run.out = io.BytesIO()
        monkeypatch.setattr(sys, 'stdin', types.SimpleNamespace(buffer=io.BytesIO(stdin_bytes)))
        monkeypatch.setattr(sys, 'stdout', types.SimpleNamespace(buffer=run.out))
        with warnings.catch_warnings():
            return worker.main()
    return run


def test_the_worker_writes_exactly_the_result_of_the_parser_and_nothing_else(run_worker, tmp_path):
    name, data = CASES['VBR-über-den-Jahreswechsel'][0]()
    assert run_worker(head_line(name=name) + data) == 0
    assert run_worker.out.getvalue() == wire.dumps(direct(tmp_path, name, data))


def test_the_worker_keeps_a_print_of_an_importer_off_stdout(run_worker, monkeypatch):
    def noisy(self, filepath):
        print('Error extracting text from x.pdf: Geheimnis')
        sys.stdout.write('mehr')
        return {'type': 'generic'}
    monkeypatch.setattr(DocumentParser, 'parse_document', noisy)
    assert run_worker(head_line() + b'data') == 0
    assert run_worker.out.getvalue() == wire.dumps({'type': 'generic'})


def test_the_worker_refuses_a_bad_header_with_code_2_without_output_and_without_a_temp_folder(run_worker, monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    for stdin in (b'', b'kein JSON\n', head_line(timeout=0) + b'x', head_line(name='../x.pdf') + b'x', head_line(memory=0), head_line()[:-1]):
        assert run_worker(stdin) == 2 and run_worker.out.getvalue() == b''
    assert os.listdir(tmp_path) == []


def test_the_real_worker_process_gives_code_2_for_a_bad_header_and_nothing_on_stdout():
    import subprocess
    done = subprocess.run([sys.executable, '-m', 'importers.worker'], input=b'kein JSON\n', capture_output=True, cwd=ROOT, timeout=60,
                          env=childproc.child_env())
    assert (done.returncode, done.stdout) == (2, b'')


def test_the_real_worker_process_answers_with_exactly_the_result_bytes(tmp_path):
    import subprocess
    name, data = CASES['DKB-Belastung-und-Gutschrift'][0]()
    done = subprocess.run([sys.executable, '-m', 'importers.worker'], input=head_line(name=name) + data, capture_output=True, cwd=ROOT, timeout=60,
                          env=childproc.child_env())
    assert done.returncode == 0 and done.stdout == wire.dumps(direct(tmp_path, name, data))


def test_the_worker_puts_the_file_in_its_own_temp_folder_under_the_name_of_the_header_and_removes_the_folder(run_worker, monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    seen = []

    def parse(self, filepath):
        folder = os.path.dirname(filepath)
        with open(filepath, 'rb') as handle:
            seen.append((os.path.basename(filepath), os.path.dirname(folder), os.path.basename(folder), handle.read(), self.data_dir == folder == self.log_dir,
                         os.listdir(folder)))
        return {'type': 'generic'}
    monkeypatch.setattr(DocumentParser, 'parse_document', parse)
    assert run_worker(head_line(name='Kontoauszug ä (1).pdf') + b'%PDF-1.4 Inhalt') == 0
    (name, parent, folder_name, content, own_folder, listing), = seen
    assert (name, parent, content, own_folder, listing) == ('Kontoauszug ä (1).pdf', str(tmp_path), b'%PDF-1.4 Inhalt', True, ['Kontoauszug ä (1).pdf'])
    assert folder_name.startswith('ub-lesen-')
    assert os.listdir(tmp_path) == []                                                                # der Ordner ist weg
    monkeypatch.setattr(DocumentParser, 'parse_document', lambda self, filepath: (_ for _ in ()).throw(RuntimeError('Absturz')))
    with pytest.raises(RuntimeError):
        run_worker(head_line() + b'x')
    assert os.listdir(tmp_path) == []                                                                # auch nach einem Fehler


def test_a_result_with_a_type_the_codec_does_not_know_ends_the_worker_with_an_error_and_without_output(run_worker, monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    for result in ({'transactions': (1, 2)}, {'amount': object()}, {'date': Exception}, {1: 'a'}):
        monkeypatch.setattr(DocumentParser, 'parse_document', lambda self, filepath, result=result: result)
        with pytest.raises(TypeError):
            run_worker(head_line() + b'x')
        assert run_worker.out.getvalue() == b'' and os.listdir(tmp_path) == []                       # nie ein halbes oder verändertes Ergebnis


def test_the_limits_are_set_from_the_header_before_the_file_is_read(run_worker, monkeypatch):
    fake = FakeResource()
    monkeypatch.setattr(childproc, 'resource', fake)
    at_parse = []
    monkeypatch.setattr(DocumentParser, 'parse_document', lambda self, filepath: at_parse.append(list(fake.calls)) or {})
    assert run_worker(head_line(timeout=30, memory=500 * 1024 * 1024) + b'x') == 0
    expected = [(9, (500 * 1024 * 1024,) * 2), (0, (30 + childproc.CPU_MARGIN,) * 2)]               # Adressraum aus der Kopfzeile, Rechenzeit = Zeitlimit + Rand
    assert fake.calls == expected and at_parse == [expected]                                          # schon gesetzt, als die Datei gelesen wurde
    fake.calls.clear()
    assert run_worker(b'kein JSON\n') == 2 and fake.calls == []                                       # ohne Anfrage keine Grenze, aber auch kein Lesen


# ── Der Einstieg: Grenzen, Fehlschläge, Umgebung ─────────────────────────────

def test_the_limits_of_the_entry_are_constants_read_at_every_call():
    assert document_parser.STATEMENT_READ_TIMEOUT == 120
    assert document_parser.STATEMENT_MEMORY_LIMIT == 512 * MIB                                      # 6,5-fach über dem gemessenen Auszug aus 200 Seiten (78 MiB)
    assert 5 * 78 * MIB <= document_parser.STATEMENT_MEMORY_LIMIT <= 4 * GIB                        # mindestens fünffach, nie über 4 GiB
    assert document_parser.STATEMENT_MAX_FILE_BYTES == MAX_UPLOAD_BODY                              # wie die Upload-Grenze beider Wege
    assert 10 * 1024 * 1024 <= document_parser.STATEMENT_MAX_OUTPUT_BYTES <= 64 * 1024 * 1024


def test_the_reserve_of_the_worker_is_far_above_a_failed_request_and_the_threshold_far_above_a_big_read():
    """Gemessen: Eine gescheiterte Anforderung lässt den Spitzenwert höchstens 0,44 MiB unter der Grenze; ein Auszug aus 200 Seiten erreicht 78 MiB, ein Scan von
    190 MB 246 MiB. Die Reserve fängt jede gescheiterte Anforderung bis 64 MiB, und die Schwelle (Grenze minus Reserve) liegt weit über dem,
    was ein gewöhnlicher Lauf je braucht."""
    assert worker.MEMORY_RESERVE == 64 * MIB and worker.EXIT_MEMORY == 3
    assert worker.MEMORY_RESERVE >= 100 * 0.44 * MIB
    assert document_parser.STATEMENT_MEMORY_LIMIT - worker.MEMORY_RESERVE >= 5 * 78 * MIB
    assert document_parser.STATEMENT_MEMORY_LIMIT - worker.MEMORY_RESERVE >= 1.5 * 246 * MIB


@pytest.mark.parametrize('physical, expected', [
    pytest.param(None, 4 * GIB, id='nicht-bestimmbar'), pytest.param(64 * GIB, 4 * GIB, id='gross'), pytest.param(8 * GIB, 4 * GIB, id='Hälfte-gleich-Konstante'),
    pytest.param(6 * GIB, 3 * GIB, id='Hälfte-darunter'), pytest.param(3 * GIB, 3 * GIB // 2, id='kleiner-Rechner'),
    pytest.param(1 * GIB, childproc.MEMORY_LIMIT, id='nie-unter-dem-Standard-des-Läufers'), pytest.param(256 * MIB, childproc.MEMORY_LIMIT, id='sehr-klein'),
    pytest.param(1, childproc.MEMORY_LIMIT, id='absurd-klein')])
def test_the_memory_limit_of_a_call_is_the_constant_at_most_half_the_memory_of_the_machine_and_never_below_the_default_of_the_runner(physical, expected, monkeypatch):
    monkeypatch.setattr(document_parser, 'STATEMENT_MEMORY_LIMIT', 4 * GIB)                         # eine Konstante über dem Standard des Läufers: die Rechnung wirkt
    monkeypatch.setattr(childproc, 'physical_memory', lambda: physical)
    assert document_parser._memory_limit() == expected


def test_the_header_of_a_call_carries_the_memory_limit_of_that_call(monkeypatch):
    echo = python('import json, sys\nhead = json.loads(sys.stdin.buffer.readline())\nsys.stdout.write(json.dumps({"memory": head["memory"]}))')
    monkeypatch.setattr(document_parser, 'STATEMENT_MEMORY_LIMIT', 4 * GIB)
    for physical, expected in ((3 * GIB, 3 * GIB // 2), (64 * GIB, 4 * GIB), (None, 4 * GIB)):                # bei jedem Aufruf neu: nach dem Arbeitsspeicher JETZT
        monkeypatch.setattr(childproc, 'physical_memory', lambda physical=physical: physical)
        assert parse_document_isolated('a.pdf', b'x', command=echo) == {'memory': expected}


def test_the_shipped_limit_is_the_same_on_every_machine_because_it_is_below_the_default_of_the_runner(monkeypatch):
    """Die Hälfte des Arbeitsspeichers wirkt erst, wenn die Konstante über ``childproc.MEMORY_LIMIT`` liegt; mit den ausgelieferten Werten ist die Grenze überall dieselbe
    (wer die Konstante anhebt, sieht an diesem Test, dass die Rechnung dann greift)."""
    assert document_parser.STATEMENT_MEMORY_LIMIT <= childproc.MEMORY_LIMIT
    for physical in (None, 1, 256 * MIB, 1 * GIB, 64 * GIB):
        monkeypatch.setattr(childproc, 'physical_memory', lambda physical=physical: physical)
        assert document_parser._memory_limit() == document_parser.STATEMENT_MEMORY_LIMIT


def test_a_child_that_runs_too_long_is_a_time_error_and_the_call_returns_soon():
    started = time.perf_counter()
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'%PDF-', timeout=0.5, command=python('import time; time.sleep(60)'))
    assert (caught.value.reason, str(caught.value)) == ('time', 'time') and time.perf_counter() - started < 10


def test_the_default_timeout_is_read_when_the_function_is_called(monkeypatch):
    monkeypatch.setattr(document_parser, 'STATEMENT_READ_TIMEOUT', 0.4)
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'%PDF-', command=python('import time; time.sleep(60)'))
    assert caught.value.reason == 'time'


@pytest.mark.parametrize('code', ['import sys; sys.exit(3)', 'raise RuntimeError("Geheimnis")', 'import os; os._exit(7)', 'import sys; sys.stdout.write("{}"); sys.exit(2)',
                                  pytest.param('import os, signal; os.kill(os.getpid(), signal.SIGKILL)', marks=POSIX_ONLY)])
def test_a_child_that_ends_with_an_error_is_a_failure_even_with_a_good_answer(code):
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'%PDF-', command=python(code))
    assert caught.value.reason == 'memory_or_crash'


@POSIX_ONLY
@LINUX_ONLY
def test_a_grandchild_of_the_reading_child_neither_delays_the_result_nor_outlives_the_call():
    """Das Kind startet einen Enkel, der die Rohre erbt, antwortet und endet: Der Aufruf liefert das Ergebnis sofort (nicht erst am Zeitlimit) und beendet den Enkel."""
    code = ('import subprocess, sys\n'
            'grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
            'sys.stdin.buffer.read()\n'
            'sys.stdout.write(\'{"enkel": %d}\' % grandchild.pid)\n'
            'sys.stdout.flush()')
    started = time.perf_counter()
    result = parse_document_isolated('a.pdf', b'x', timeout=60, command=python(code))
    assert time.perf_counter() - started < 15 and has_ended(result['enkel'])


def test_a_child_that_is_not_there_is_a_failure(tmp_path):
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'%PDF-', command=[str(tmp_path / 'gibt-es-nicht.exe')])
    assert caught.value.reason == 'memory_or_crash'


MEMORY_HOG = ('import resource\nresource.setrlimit(resource.RLIMIT_AS, (200 * 2 ** 20, 200 * 2 ** 20))\nblock = bytearray(500 * 2 ** 20)\n'
              'import sys; sys.stdout.write("{}")')


@POSIX_ONLY
def test_a_child_that_runs_out_of_memory_is_a_failure():
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'%PDF-', command=python(MEMORY_HOG))
    assert caught.value.reason == 'memory_or_crash'


@POSIX_ONLY
def test_a_worker_that_cannot_even_start_reading_for_lack_of_memory_is_a_failure(monkeypatch):
    """Weit unter dem, was der Interpreter mit pdfplumber schon belegt, scheitert das Kind, bevor der Parser läuft: ein Fehler, kein Ergebnis. (Dass auch ein
    Speicherfehler MITTEN im Lesen nie als Ergebnis ankommt, zeigen die Tests darunter.)"""
    name, data = CASES['VBR-über-den-Jahreswechsel'][0]()
    assert summary(parse_document_isolated(name, data)) == ('VBR', 2, [])                            # mit der Grenze der Anwendung gelingt es
    monkeypatch.setattr(document_parser, 'STATEMENT_MEMORY_LIMIT', 16 * MIB)
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated(name, data)
    assert caught.value.reason == 'memory_or_crash'


# ── Speicher: nie ein Ergebnis, das in Wahrheit ein Speicherfehler ist ───────
# pdfplumber verpackt jede Ausnahme beim Lesen einer Seite in ``PdfminerException(e)``; ein ``except MemoryError`` in den Importern erreichte der Fehler nie, das
# folgende ``except Exception`` machte aus ihm ein leeres allgemeines Dokument oder einen Auszug ohne Umsätze. Die Tests setzen deshalb dort an, wo der Fehler
# wirklich entsteht: in ``pdfminer.pdfinterp.PDFPageInterpreter.process_page``.

class Wrapper(Exception):
    """Wie ``PdfminerException``: verpackt den Fehler als erstes Argument."""


def with_cause(inner):
    try:
        raise RuntimeError('verpackt') from inner
    except RuntimeError as error:
        return error


def with_context(inner):
    try:
        try:
            raise inner
        except BaseException:
            raise RuntimeError('beim Behandeln eines anderen Fehlers')
    except RuntimeError as error:
        return error


class SpecialMemoryError(MemoryError):
    pass


def a_loop_with_a_memory_error():
    first, second = RuntimeError('a'), RuntimeError('b')
    first.__cause__, second.__context__, second.args = second, first, (MemoryError(),)
    return first


def a_loop_without_one():
    first, second = RuntimeError('a'), RuntimeError('b')
    first.__cause__, second.__context__ = second, first
    first.args = (first,)
    return first


def deep(levels, inner):
    for _ in range(levels):
        inner = Wrapper(inner)
    return inner


@pytest.mark.parametrize('error', [
    MemoryError(), MemoryError('x'), SpecialMemoryError(), Wrapper(MemoryError()), Wrapper(None, MemoryError()), with_cause(MemoryError()),
    with_context(MemoryError()), Wrapper(with_cause(Wrapper(MemoryError()))), with_cause(with_context(Wrapper(MemoryError()))), deep(30, MemoryError()),
    a_loop_with_a_memory_error()],
    ids=['pur', 'mit-Text', 'Unterklasse', 'als-Argument', 'als-zweites-Argument', 'als-Ursache', 'als-Kontext', 'dreifach-verpackt', 'gemischt-verkettet', 'dreißig-tief',
         'Schleife-mit-Fehler'])
def test_a_memory_error_is_found_wherever_it_is_wrapped(error):
    assert pdftext.out_of_memory(error) is True


@pytest.mark.parametrize('error', [
    ValueError('x'), RuntimeError(), OSError(12, 'Cannot allocate memory'), Wrapper(ValueError()), Wrapper('MemoryError'), with_cause(KeyError('MemoryError')),
    with_context(OSError()), KeyboardInterrupt(), Exception(), a_loop_without_one(), None, 'MemoryError', 5],
    ids=['ValueError', 'RuntimeError', 'ENOMEM-ist-kein-MemoryError', 'verpackter-anderer-Fehler', 'Text-im-Argument', 'Name-im-Text', 'anderer-Kontext', 'Abbruch',
         'leer', 'Schleife-ohne-Fehler', 'None', 'Text', 'Zahl'])
def test_anything_else_is_not_a_memory_error(error):
    assert pdftext.out_of_memory(error) is False


def test_a_very_long_chain_ends_without_waiting_for_ever():
    assert isinstance(pdftext.out_of_memory(deep(5000, ValueError())), bool)


@pytest.fixture
def at_page(monkeypatch):
    """``at_page(n, error)``: Der ``n``-te Aufruf von ``PDFPageInterpreter.process_page`` im Prozess der Tests scheitert mit ``error`` (``n`` = 0: keiner). Ergebnis:
    ein Zähler der Aufrufe (``calls``) und der Seiten, die zugleich offen waren (``open``, ``most_open``): Eine Seite ist offen, von ihrem Aufruf bis ``Page.close``."""
    from pdfminer import pdfinterp
    from pdfplumber import page as pdfplumber_page
    original = pdfinterp.PDFPageInterpreter.process_page
    original_close = pdfplumber_page.Page.close

    def arm(n=0, error=MemoryError):
        state = types.SimpleNamespace(calls=0, open=set(), most_open=0)

        def process_page(self, page):
            state.calls += 1
            if state.calls == n:
                raise error()
            state.open.add(id(page))
            state.most_open = max(state.most_open, len(state.open))
            return original(self, page)

        def close(self):
            state.open.discard(id(self.page_obj))
            return original_close(self)
        monkeypatch.setattr(pdfinterp.PDFPageInterpreter, 'process_page', process_page)
        monkeypatch.setattr(pdfplumber_page.Page, 'close', close)
        return state
    return arm


READERS = {
    'VBR': lambda: ('auszug.pdf', many_bookings(4, 6)),
    'DKB': lambda: ('dkb.pdf', dkb_pages(3)),
    'Dokument': lambda: ('vertrag.pdf', text_pages(4)),
}


@pytest.mark.parametrize('kind', READERS)
def test_a_memory_error_on_any_page_never_becomes_a_result_in_any_reader(kind, at_page, tmp_path):
    """Jeder Aufruf von ``process_page`` – der Text, die Seiten des VBR-Lesers, beide Durchgänge des DKB-Lesers – scheitert nacheinander mit ``MemoryError``:
    Nie kommt ein Ergebnis zurück, und nach dem Fehler wird keine Seite mehr gelesen."""
    name, data = READERS[kind]()
    state = at_page()
    expected = direct(tmp_path, name, data)
    total = state.calls
    assert total >= 4 and ('transactions' in expected) == (kind != 'Dokument')                         # ohne den Fehler gelingt das Lesen, und es sind mehrere Seiten
    for n in range(1, total + 1):
        state = at_page(n)
        with pytest.raises(MemoryError):
            direct(tmp_path, name, data)
        assert state.calls == n                                                                           # der Fehler kam am gemeinten Aufruf, danach wurde nichts gelesen


@pytest.mark.parametrize('error', [ValueError, RuntimeError, KeyError, OSError, ZeroDivisionError, RecursionError])
@pytest.mark.parametrize('kind', READERS)
def test_any_other_error_on_a_page_is_a_result_as_before(kind, error, at_page, tmp_path, capsys):
    """Die Erkennung des Speichers fängt nichts anderes: Ein Lesefehler der Datei bleibt ein Befund (Auszug mit Warnung, leeres allgemeines Dokument) wie bisher."""
    name, data = READERS[kind]()
    state = at_page()
    direct(tmp_path, name, data)
    for n in (1, state.calls // 2 + 1, state.calls):
        at_page(n, error)
        result = direct(tmp_path, name, data)
        assert isinstance(result, dict)
    assert 'Error' in capsys.readouterr().out                                                             # wie bisher steht der Grund im Log


def test_find_importer_passes_a_memory_error_on_and_goes_on_after_any_other_error(monkeypatch):
    import importers

    class Fails:
        bank_code = 'XX'
        error = None

        @classmethod
        def detect(cls, filename, text):
            raise cls.error

    class Finds:
        bank_code = 'YY'

        @classmethod
        def detect(cls, filename, text):
            return True
    monkeypatch.setattr(importers, 'IMPORTERS', [Fails, Finds])
    for error in (MemoryError(), Wrapper(MemoryError()), with_cause(MemoryError())):
        Fails.error = error
        with pytest.raises(MemoryError):
            importers.find_importer('a.pdf', 'text')
    for error in (ValueError('x'), Wrapper(KeyError('y'))):
        Fails.error = error
        assert importers.find_importer('a.pdf', 'text') is Finds                                           # wie bisher: ein defektes Modul stört die anderen nicht


def failing_pages_child(at, error='MemoryError'):
    """Ein Kind: der echte Worker, nur dass der ``at``-te Aufruf von ``PDFPageInterpreter.process_page`` mit ``error`` scheitert – so, wie es ein erschöpfter
    Speicher mitten im Lesen tut (pdfplumber verpackt den Fehler)."""
    return python('import sys\n'
                  'from pdfminer import pdfinterp\n'
                  'original = pdfinterp.PDFPageInterpreter.process_page\n'
                  'calls = [0]\n'
                  'def process_page(self, page):\n'
                  '    calls[0] += 1\n'
                  f'    if calls[0] == {at}:\n'
                  f'        raise {error}\n'
                  '    return original(self, page)\n'
                  'pdfinterp.PDFPageInterpreter.process_page = process_page\n'
                  'from importers import worker\n'
                  'sys.exit(worker.main())')


# (Dokument, Nummer des Aufrufs): VBR liest 4 Seiten als Text (1–4) und dann mit dem eigenen Leser (5–8); DKB 3 Seiten als Text (1–3), dann in zwei Durchgängen
# (4–6, 7–9); das Dokument ohne Auszug nur als Text (1–4). Jedes Dokument: die erste Seite und eine spätere, auch im Leser der Bank.
REAL_POINTS = [('VBR', 1), ('VBR', 5), ('VBR', 7), ('DKB', 1), ('DKB', 4), ('DKB', 8), ('Dokument', 1), ('Dokument', 3)]


@pytest.mark.parametrize('kind, at', REAL_POINTS, ids=[f'{kind}-Aufruf-{at}' for kind, at in REAL_POINTS])
def test_the_real_worker_never_answers_when_the_memory_runs_out_on_a_page(kind, at):
    name, data = READERS[kind]()
    assert ('transactions' in parse_document_isolated(name, data)) == (kind != 'Dokument')              # ohne den Fehler gelingt das Lesen
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated(name, data, command=failing_pages_child(at))
    assert caught.value.reason == 'memory_or_crash'                                                       # nie ein Ergebnis, nie ein leeres Dokument


def test_the_real_worker_still_answers_when_another_error_hits_a_page():
    name, data = READERS['VBR']()
    result = parse_document_isolated(name, data, command=failing_pages_child(6, 'ValueError'))             # wie bisher: ein Befund, nicht der Absturz des Kindes
    assert 'parse_error' in result['warnings']


def exhausting_child(at, *, helper, check):
    """Wie ``failing_pages_child``, aber der Speicher wird WIRKLICH knapp: Beim ``at``-ten Aufruf füllt das Kind den Adressraum bis auf wenige Bytes und lässt dann
    die Seite lesen – die erste Anforderung von pdfminer scheitert mit einem echten ``MemoryError`` (pdfplumber verpackt ihn; danach ist der Speicher wieder frei).
    ``helper=False`` baut die Erkennung in den Lesern aus (``pdftext.out_of_memory``), ``check=False`` die Prüfung des Spitzenwerts im Worker: So zeigt jeder Lauf,
    welche der beiden Sicherungen den Fehler fängt – und ohne beide kommt ein Ergebnis zurück, in dem die Seite fehlt."""
    lines = ['import sys', 'from importers import pdftext, worker', 'from pdfminer import pdfinterp']
    if not helper:
        lines.append('pdftext.out_of_memory = lambda error: False')                                      # eine Bibliothek, die den Fehler verschluckt
    if not check:
        lines.append('worker.memory_exhausted = lambda limit, peak: False')
    lines += ['original = pdfinterp.PDFPageInterpreter.process_page',
              'calls = [0]',
              'def process_page(self, page):',
              '    calls[0] += 1',
              f'    if calls[0] != {at}:',
              '        return original(self, page)',
              '    blocks = []',
              '    try:',
              '        for size in (1 << 20, 1 << 14, 1 << 8):',
              '            try:',
              '                while True:',
              '                    blocks.append(bytearray(size))',
              '            except MemoryError:',
              '                pass',
              '        return original(self, page)',
              '    finally:',
              '        blocks.clear()',
              'pdfinterp.PDFPageInterpreter.process_page = process_page',
              'sys.exit(worker.main())']
    return python('\n'.join(lines))


@POSIX_ONLY
@LINUX_ONLY
@pytest.mark.parametrize('helper, check, outcome', [
    pytest.param(True, False, 'Fehler', id='nur-die-Erkennung-im-Lesen'),
    pytest.param(False, True, 'Fehler', id='nur-die-Prüfung-des-Spitzenwerts'),
    pytest.param(True, True, 'Fehler', id='beide'),
    pytest.param(False, False, 'Ergebnis', id='keine-der-beiden-Kontrolle')])
def test_with_a_really_exhausted_memory_each_safeguard_alone_keeps_the_worker_from_answering(helper, check, outcome, monkeypatch):
    monkeypatch.setattr(document_parser, 'STATEMENT_MEMORY_LIMIT', 256 * MIB)
    name, data = READERS['VBR']()
    complete = parse_document_isolated(name, data)
    command = exhausting_child(6, helper=helper, check=check)                                             # Aufruf 6: Seite 2 im eigenen Leser der Bank
    if outcome == 'Fehler':
        with pytest.raises(StatementReadError) as caught:
            parse_document_isolated(name, data, command=command)
        assert caught.value.reason == 'memory_or_crash'
    else:
        answer = parse_document_isolated(name, data, command=command)
        assert isinstance(answer, dict) and answer != complete                                            # die Kontrolle: Ohne beide Sicherungen käme das Ergebnis an – mit fehlender Seite


# ── Der Worker: Spitzenverbrauch ─────────────────────────────────────────────

def test_a_run_counts_as_exhausted_from_the_reserve_below_the_limit_up():
    limit = 512 * MIB
    assert not worker.memory_exhausted(limit, limit - worker.MEMORY_RESERVE - 1)
    assert worker.memory_exhausted(limit, limit - worker.MEMORY_RESERVE)
    assert worker.memory_exhausted(limit, limit) and worker.memory_exhausted(limit, limit + 1)
    assert not worker.memory_exhausted(limit, 0) and not worker.memory_exhausted(limit, 89 * MIB) and not worker.memory_exhausted(limit, 246 * MIB)
    assert not worker.memory_exhausted(None, limit) and not worker.memory_exhausted(limit, None) and not worker.memory_exhausted(None, None)   # ohne Grenze oder Messung keine Prüfung


def test_the_worker_gives_no_result_when_the_address_space_came_up_to_the_limit(run_worker, monkeypatch, capsys):
    limit = 1000 * MIB
    monkeypatch.setattr(childproc, 'limit_memory', lambda value=None: limit)
    monkeypatch.setattr(DocumentParser, 'parse_document', lambda self, filepath: {'type': 'generic'})
    good = wire.dumps({'type': 'generic'})
    for peak, code in ((0, 0), (246 * MIB, 0), (limit - worker.MEMORY_RESERVE - 1, 0), (limit - worker.MEMORY_RESERVE, worker.EXIT_MEMORY), (limit, worker.EXIT_MEMORY)):
        monkeypatch.setattr(childproc, 'peak_memory', lambda peak=peak: peak)
        assert run_worker(head_line() + b'x') == code
        assert run_worker.out.getvalue() == (good if code == 0 else b'')                                   # kein Byte eines Ergebnisses, das nicht vertrauenswürdig ist
    err = capsys.readouterr().err
    assert err.count('Speichergrenze erreicht') == 2 and 'MiB' in err and 'Traceback' not in err        # ein fester Hinweis für das Log


def test_the_worker_does_not_check_without_a_limit_or_without_a_measurement(run_worker, monkeypatch):
    monkeypatch.setattr(DocumentParser, 'parse_document', lambda self, filepath: {'type': 'generic'})
    monkeypatch.setattr(childproc, 'peak_memory', lambda: 10 * GIB)
    monkeypatch.setattr(childproc, 'limit_memory', lambda value=None: None)                                # Windows, oder das System lässt es nicht zu
    assert run_worker(head_line() + b'x') == 0
    monkeypatch.setattr(childproc, 'limit_memory', lambda value=None: 1000 * MIB)
    monkeypatch.setattr(childproc, 'peak_memory', lambda: None)                                            # kein /proc
    assert run_worker(head_line() + b'x') == 0


def test_the_worker_measures_the_peak_after_encoding_the_result(run_worker, monkeypatch):
    seen = []
    monkeypatch.setattr(childproc, 'limit_memory', lambda value=None: 1000 * MIB)
    monkeypatch.setattr(DocumentParser, 'parse_document', lambda self, filepath: seen.append('gelesen') or {})
    monkeypatch.setattr(wire, 'dumps', lambda value: seen.append('kodiert') or b'{}')
    monkeypatch.setattr(childproc, 'peak_memory', lambda: seen.append('gemessen') or 0)
    assert run_worker(head_line() + b'x') == 0
    assert seen == ['gelesen', 'kodiert', 'gemessen']                                                      # so spät wie möglich: nach dem Lesen und dem Kodieren


# ── Knappe Speichergrenzen: das ganze Ergebnis oder ein Fehler ───────────────

SWEEP_CHILD = python('import atexit, sys\n'
                     'import childproc\n'
                     'atexit.register(lambda: sys.stderr.write("PEAK %d\\n" % childproc.peak_memory()))\n'
                     'from importers import worker\n'
                     'worker.MEMORY_RESERVE = 0\n'                                                         # die Prüfung des Spitzenwerts ist hier aus: Dieser Test zeigt, dass der Fehler selbst nie als Ergebnis ankommt
                     'sys.exit(worker.main())')


def read_with_limit(folder, name, data, limit):
    """Das Kind (``SWEEP_CHILD``) liest ``data`` mit dieser Speichergrenze: ``(Ergebnis des Läufers, größter Adressraum des Kindes oder None)``. Sein temporäres
    Verzeichnis liegt in ``folder`` (ein Kind, das an der Grenze abstürzt, räumt es nicht selbst auf)."""
    head = json.dumps({'name': name, 'timeout': 120, 'memory': int(limit)}).encode('ascii') + b'\n'
    scratch = tempfile.mkdtemp(dir=folder)
    done = childproc.run(SWEEP_CHILD, (head, data), 120, max_output=document_parser.STATEMENT_MAX_OUTPUT_BYTES, cwd=str(ROOT),
                         env={**childproc.child_env(), 'TMPDIR': scratch, 'TEMP': scratch, 'TMP': scratch})
    peak = [line for line in done.stderr.decode('utf-8', 'replace').splitlines() if line.startswith('PEAK ')]
    return done, int(peak[-1].split()[1]) if peak else None


@POSIX_ONLY
@LINUX_ONLY
def test_with_barely_enough_memory_the_child_gives_the_whole_result_or_an_error_and_never_something_in_between(tmp_path):
    """Grenzen dicht unter und über dem, was das Lesen braucht (vom Spitzenwert eines freien Laufs aus): Das Kind scheitert an irgendeiner Stelle des Lesens – oft
    mitten in einer Seite, die pdfplumber verpackt. Jeder Lauf endet entweder mit GENAU dem Ergebnis des freien Laufs oder mit einem Fehler; nie liefert er einen
    Text, dem Seiten fehlen, oder ein leeres Dokument."""
    name, data = 'vertrag.pdf', text_pages(20, 60)
    full, peak = read_with_limit(tmp_path, name, data, 4 * GIB)
    assert full.status == childproc.OK and peak is not None and wire.loads(full.stdout)['type'] == 'generic'
    limits = [peak + MIB - step * MIB / 2 for step in range(12)]                                          # von 1 MiB über dem Spitzenwert in Halbmegabyte-Schritten abwärts
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda limit: read_with_limit(tmp_path, name, data, limit)[0], limits))
    outcomes = ['same' if run.status == childproc.OK and run.stdout == full.stdout else 'error' if run.status == childproc.EXIT else 'in between' for run in runs]
    assert 'in between' not in outcomes, list(zip(limits, outcomes))
    assert outcomes[0] == 'same' and 'error' in outcomes                                                  # die Grenzen umfassen den Bereich: genug Speicher, dann zu wenig


# ── Jede Seite wird nach dem Lesen freigegeben ───────────────────────────────

@pytest.mark.parametrize('kind', READERS)
def test_every_reader_holds_one_page_at_most_while_it_goes_through_the_pages(kind, at_page, tmp_path):
    """``Page.close`` gibt Layout und Zeichen der Seite frei: Ohne den Aufruf hielte pdfplumber jede gelesene Seite bis zum Ende des Dokuments (rund 9 MiB je Seite
    Text). Eine Seite ist offen von ihrer ersten Auswertung bis ``close``; nie ist mehr als eine zugleich offen."""
    name, data = READERS[kind]()
    state = at_page()
    direct(tmp_path, name, data)
    assert state.calls >= 4 and state.most_open == 1


@POSIX_ONLY
@LINUX_ONLY
def test_the_memory_of_the_child_does_not_grow_with_the_number_of_pages(tmp_path):
    """Gemessen (200 Seiten Text: 78 MiB statt 1,9 GiB, 400 Seiten: 83 MiB): Vier Mal so viele Seiten brauchen kaum mehr Speicher; ohne ``close`` wüchse er um 9 MiB je Seite."""
    peaks = {}
    for pages in (8, 32):
        done, peaks[pages] = read_with_limit(tmp_path, 'vertrag.pdf', text_pages(pages, 60), 4 * GIB)
        assert done.status == childproc.OK and peaks[pages]
    assert peaks[32] - peaks[8] < 16 * MIB, peaks


@pytest.mark.parametrize('case', ['VBR-sechs-Seiten', 'VBR-Buchung-über-den-Seitenumbruch', 'DKB-drei-Seiten', 'DKB-Belastung-und-Gutschrift', 'DKB-Saldo-weicht-ab',
                                  'Dokument-vier-Seiten-Text', 'Dokument-mit-Datum-IBAN-und-Umlauten'])
def test_releasing_the_pages_does_not_change_a_result(case, monkeypatch, tmp_path):
    """Dasselbe Lesen mit und ohne ``Page.close`` (dann hielte pdfplumber alles bis zum Ende): Wert für Wert und Typ für Typ gleich."""
    from pdfplumber import page as pdfplumber_page
    name, data = CASES[case][0]()
    released = direct(tmp_path, name, data)
    monkeypatch.setattr(pdfplumber_page.Page, 'close', lambda self: None)
    kept = direct(tmp_path, name, data)
    assert same(released, kept) and summary(released) == CASES[case][1]


@pytest.mark.parametrize('code, reason', [
    ('import sys; sys.stdout.write("x" * 5000)', 'output'),                                           # mehr als die Grenze (unten klein gesetzt)
    ('import sys; sys.stdout.write("{}" + " " * 5000)', 'output'),
    ('import sys; sys.stdout.write("kein JSON")', 'output'), ('', 'output'), ('import sys; sys.stdout.write("[1]")', 'output'),
    ('import sys; sys.stdout.write(\'"text"\')', 'output'), ('import sys; sys.stdout.write("5")', 'output'),
    ('import sys; sys.stdout.write(\'{"a": NaN}\')', 'output'), ('import sys; sys.stdout.write(\'{"a": 1, "a": 2}\')', 'output'),
    ('import sys; sys.stdout.write(\'{"$t": "bytes", "v": "AA=="}\')', 'output'), ('import sys; sys.stdout.write(\'{"$t": "date", "v": "2025-1-3"}\')', 'output'),
    ('import sys; sys.stdout.buffer.write("{\\"a\\": \\"ä\\"}".encode())', 'output'), ('import sys; sys.stdout.write("[" * 900)', 'output'),
])
def test_an_output_that_is_not_the_result_of_the_parser_is_a_failure(code, reason, monkeypatch):
    monkeypatch.setattr(document_parser, 'STATEMENT_MAX_OUTPUT_BYTES', 1000)
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'%PDF-', command=python(code))
    assert caught.value.reason == reason


def test_the_output_limit_is_read_at_every_call_and_counts_the_bytes(monkeypatch):
    answer = wire.dumps({'a': 'x' * 100})
    code = f'import sys; sys.stdout.buffer.write({answer!r})'
    monkeypatch.setattr(document_parser, 'STATEMENT_MAX_OUTPUT_BYTES', len(answer))
    assert parse_document_isolated('a.pdf', b'x', command=python(code)) == {'a': 'x' * 100}          # genau die Grenze: gelesen
    monkeypatch.setattr(document_parser, 'STATEMENT_MAX_OUTPUT_BYTES', len(answer) - 1)
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'x', command=python(code))
    assert caught.value.reason == 'output'


def test_a_child_that_writes_without_end_is_stopped_at_the_limit_and_the_call_fails_soon(monkeypatch):
    monkeypatch.setattr(document_parser, 'STATEMENT_MAX_OUTPUT_BYTES', 100_000)
    code = 'import sys\nblock = b"x" * 65536\nwhile True:\n    sys.stdout.buffer.write(block)\n    sys.stdout.buffer.flush()'
    started = time.perf_counter()
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'x', timeout=30, command=python(code))
    assert caught.value.reason == 'output' and time.perf_counter() - started < 15                    # beendet, nicht erst nach dem Zeitlimit


def test_the_answers_null_and_an_empty_object_are_results():
    assert parse_document_isolated('a.pdf', b'x', command=python('import sys; sys.stdout.write("null")')) is None
    assert parse_document_isolated('a.pdf', b'x', command=python('import sys; sys.stdout.write("{}")')) == {}


def test_a_file_over_the_limit_never_starts_a_process(monkeypatch):
    def started(*args, **kwargs):
        raise AssertionError('es darf kein Prozess starten')
    monkeypatch.setattr(document_parser, 'STATEMENT_MAX_FILE_BYTES', 10)                           # bei jedem Aufruf gelesen
    with monkeypatch.context() as patch:
        patch.setattr(childproc, 'run', started)
        with pytest.raises(StatementReadError) as caught:
            parse_document_isolated('a.pdf', b'x' * 11)
        assert caught.value.reason == 'too_large'
        with pytest.raises(TypeError):
            parse_document_isolated('a.pdf', 'text')                                                # kein Bytes: ein Fehler des Aufrufers, kein Lesen
    assert parse_document_isolated('a.pdf', b'%PDF-1.4 x').get('type') == 'generic'                  # genau die Grenze: gelesen


def test_what_the_child_says_never_reaches_the_error_but_the_log_in_clipped_form(caplog):
    caplog.set_level(logging.WARNING, logger='importers.document_parser')
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'x', command=python('import sys; sys.stderr.write("Geheimnis " * 500); sys.exit(3)'))
    assert caught.value.args == ('memory_or_crash',) and 'Geheimnis' not in str(caught.value) and caught.value.__cause__ is None
    (record,) = caplog.records
    assert 'Code 3' in record.getMessage() and 'Geheimnis' in record.getMessage() and len(record.getMessage()) < 600


def test_a_note_of_the_importers_on_stderr_of_a_good_run_reaches_the_log_like_in_the_server_process(caplog):
    caplog.set_level(logging.WARNING, logger='importers.document_parser')
    result = parse_document_isolated('kaputt.pdf', b'%PDF-1.4\nkaputt')                              # pdftext.extract_text meldet den Fehler mit print
    assert result['type'] == 'generic'
    assert any('Error extracting text from' in record.getMessage() for record in caplog.records)


def test_the_child_gets_the_header_the_bytes_and_the_project_folder_as_its_working_folder():
    code = ('import json, os, sys\nhead = sys.stdin.buffer.readline()\nbody = sys.stdin.buffer.read()\nrequest = json.loads(head)\n'
            'sys.stdout.write(json.dumps({"request": request, "newline": head.endswith(b"\\n"), "body": len(body), "cwd": os.getcwd()}))')
    result = parse_document_isolated('Kontoauszug ä.pdf', b'%PDF-1.7 mehr', timeout=30, command=python(code))
    assert result['request'] == {'name': 'Kontoauszug ä.pdf', 'timeout': 30, 'memory': document_parser.STATEMENT_MEMORY_LIMIT}
    assert result['newline'] is True and result['body'] == 13 and os.path.samefile(result['cwd'], ROOT)


def test_the_child_is_started_without_dash_i_with_the_worker_of_the_importers(monkeypatch):
    calls = []

    def fake_run(command, parts, timeout, **kwargs):
        calls.append((command, parts, timeout, kwargs))
        return childproc.Result(childproc.OK, 0, b'{}', b'')
    monkeypatch.setattr(childproc, 'run', fake_run)
    assert parse_document_isolated('a.pdf', b'%PDF-') == {}
    (command, parts, timeout, kwargs), = calls
    assert command == [sys.executable, '-m', 'importers.worker'] and '-I' not in command
    assert document_parser.STATEMENT_READ_TIMEOUT - 5 < timeout <= document_parser.STATEMENT_READ_TIMEOUT      # dem Kind bleibt die Zeit des Aufrufs (hier ohne Wartezeit)
    assert kwargs['max_output'] == document_parser.STATEMENT_MAX_OUTPUT_BYTES
    assert os.path.samefile(kwargs['cwd'], ROOT)
    head_text, _, body = b''.join(parts).partition(b'\n')
    assert json.loads(head_text) == {'name': 'a.pdf', 'timeout': 120, 'memory': 512 * MIB} and body == b'%PDF-'


def test_the_child_inherits_no_secret_and_gets_a_private_temp_folder_that_is_gone_afterwards(monkeypatch):
    monkeypatch.setenv('UB_TEST_SECRET', 'geheim')
    monkeypatch.setenv('SMTP_PASSWORD', 'noch-ein-geheimnis')
    monkeypatch.setenv('LANG', 'C.UTF-8')
    code = 'import json, os, sys, tempfile\nsys.stdout.write(json.dumps({"env": dict(os.environ), "tmp": tempfile.gettempdir()}))'
    result = parse_document_isolated('a.pdf', b'x', command=python(code))
    env = result['env']
    assert 'UB_TEST_SECRET' not in env and 'SMTP_PASSWORD' not in env and 'geheim' not in json.dumps(env)
    assert env['LANG'] == 'C.UTF-8' and env.get('PATH') == os.environ.get('PATH')                       # die Positivliste kommt an
    assert set(env) <= set(childproc.ENV_NAMES)
    assert env['TMPDIR'] == env['TEMP'] == env['TMP'] == result['tmp'] != tempfile.gettempdir()          # ein eigener Ordner, nicht der des Servers
    assert not os.path.exists(result['tmp'])                                                            # nach dem Aufruf entfernt


def test_the_private_temp_folder_is_removed_even_when_the_child_was_killed_and_could_not_clean_up(monkeypatch):
    made = []
    real = tempfile.mkdtemp
    monkeypatch.setattr(tempfile, 'mkdtemp', lambda *args, **kwargs: made.append(real(*args, **kwargs)) or made[-1])
    monkeypatch.setattr(document_parser, 'STATEMENT_MAX_OUTPUT_BYTES', 100)
    code = ('import os, sys, tempfile\nfolder = tempfile.mkdtemp(prefix="ub-lesen-")\nopen(os.path.join(folder, "beleg.pdf"), "wb").write(b"Inhalt")\n'
            'sys.stdout.write("x" * 5000); sys.stdout.flush()\nimport time; time.sleep(60)')
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'x', command=python(code))
    assert caught.value.reason == 'output'
    (scratch,) = made
    assert not os.path.exists(scratch)                                                                  # samt dem, was das beendete Kind liegen ließ


# ── Die Wege des Servers ─────────────────────────────────────────────────────

def statement_pdf():
    return make_pdf(one_page(OPENING_LINE, *A_BOOKING, *B_BOOKING, CLOSING_LINE))


def failing_read(monkeypatch, command, timeout=None, only=None, times=None):
    """Das Lesen scheitert im Kindprozess: Der Einstieg des Servers bleibt der echte, nur Befehl und Zeitlimit sind die des Tests. ``only``: nur für diese
    Dateinamen; ``times``: nur so oft (danach liest das Kind wieder wirklich)."""
    real = document_parser.parse_document_isolated
    failed = []

    def entry(name, data, timeout_=None, command_=None):
        if (only is None or name in only) and (times is None or len(failed) < times):
            failed.append(name)
            return real(name, data, timeout=timeout, command=command)
        return real(name, data)
    monkeypatch.setattr(document_parser, 'parse_document_isolated', entry)


def forbid_reading_pdfs_in_this_process(monkeypatch):
    """Was ein Server im eigenen Prozess zum Lesen einer PDF aufriefe, schlägt fehl (die Aufrufer fangen die Ausnahme, das Ergebnis wäre also falsch)."""
    import pdfplumber
    from importers import pdftext

    def forbidden(*args, **kwargs):
        raise AssertionError('Die PDF wurde im Serverprozess gelesen.')
    monkeypatch.setattr(pdfplumber, 'open', forbidden)
    monkeypatch.setattr(pdftext, 'extract_text', forbidden)
    monkeypatch.setattr(DocumentParser, 'parse_document', forbidden)


@pytest.fixture
def receipt_circle(auto_login, monkeypatch):
    monkeypatch.setattr(receipt_files, '_today', lambda: DAY)
    from db import numbering
    monkeypatch.setattr(numbering, '_current_year', lambda: 2026)
    auto_login.db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    return auto_login


def test_the_statement_import_and_the_receipt_upload_read_in_the_child_and_never_in_the_server(server_port, giro, receipt_circle, monkeypatch):
    forbid_reading_pdfs_in_this_process(monkeypatch)
    data = json.loads(upload_statements(server_port, giro, ('auszug.pdf', statement_pdf())).text)
    assert data['other_files'] == [] and [t['date'] for t in data['files'][0]['transactions']] == ['2024-12-30', '2025-01-02']
    (entry,) = created(upload_receipts(server_port, receipt_circle, ('auszug.pdf', statement_pdf())))
    assert (entry['date'], entry['dateRead'], entry['hint']) == ('2025-01-03', True, RECEIPT_STATEMENT_HINT)


@pytest.mark.parametrize('command, timeout, reason', [
    pytest.param(python('import time; time.sleep(60)'), 0.5, 'time', id='Zeit'),
    pytest.param(python('import sys; sys.exit(3)'), None, 'memory_or_crash', id='Absturz'),
    pytest.param(python(MEMORY_HOG), None, 'memory_or_crash', id='Speicher', marks=POSIX_ONLY),
    pytest.param(python('import sys; sys.stdout.write("kein Ergebnis")'), None, 'output', id='keine-Ausgabe-des-Parsers'),
])
def test_a_receipt_whose_pdf_cannot_be_read_is_created_all_the_same_without_a_date_and_without_a_hint(server_port, receipt_circle, monkeypatch, capsys,
                                                                                                    command, timeout, reason):
    failing_read(monkeypatch, command, timeout)
    pdf = statement_pdf()                                                                              # eine, die sonst Datum und Hinweis lieferte
    (entry,) = created(upload_receipts(server_port, receipt_circle, ('auszug.pdf', pdf)))
    assert entry == {'filename': 'auszug.pdf', 'status': 'created', 'id': entry['id'], 'number': '26B001', 'date': DAY, 'dateRead': False}      # kein Datum, kein Auszug
    with open(os.path.join(admin_dir(), 'Belege', '2026', '26B001_auszug.pdf'), 'rb') as handle:
        assert handle.read() == pdf                                                                    # der Beleg ist angelegt, die Datei abgelegt
    assert [row[1] for row in receipt_circle.db.fetch_receipts()] == ['26B001']
    err = capsys.readouterr().err
    assert f'PDF nicht gelesen ({reason})' in err and 'Traceback' not in err and 'Musterhaendler' not in err        # nur der Grund, nie Inhalt
    assert not os.path.exists(os.path.join(admin_dir(), 'upload_tmp', 'receipts'))


def test_the_server_answers_normally_after_a_receipt_that_could_not_be_read(server_port, receipt_circle, monkeypatch):
    failing_read(monkeypatch, python('import time; time.sleep(60)'), 0.5, times=1)                    # nur das erste Lesen scheitert
    first, = created(upload_receipts(server_port, receipt_circle, ('erste.pdf', statement_pdf())))
    assert first['dateRead'] is False
    second, = created(upload_receipts(server_port, receipt_circle, ('zweite.pdf', statement_pdf())))
    assert (second['date'], second['dateRead']) == ('2025-01-03', True) and 'Kontoauszug erkannt' in second['hint']       # das nächste Lesen geht


@pytest.mark.parametrize('command, timeout, sentence', [
    pytest.param(python('import time; time.sleep(60)'), 0.5, TIMEOUT_SENTENCE, id='Zeit'),
    pytest.param(python('import sys; sys.exit(3)'), None, UNREADABLE_SENTENCE, id='Absturz'),
    pytest.param(python(MEMORY_HOG), None, UNREADABLE_SENTENCE, id='Speicher', marks=POSIX_ONLY),
    pytest.param(python('import sys; sys.stdout.write("kein Ergebnis")'), None, UNREADABLE_SENTENCE, id='keine-Ausgabe-des-Parsers'),
])
def test_a_statement_that_cannot_be_read_is_an_error_of_its_file_with_a_fixed_sentence_and_nothing_is_filed(server_port, giro, monkeypatch, capsys, command,
                                                                                                          timeout, sentence):
    failing_read(monkeypatch, command, timeout)
    response = upload_statements(server_port, giro, ('auszug.pdf', statement_pdf()))
    assert response.status == 200
    assert json.loads(response.text) == {'import_id': None, 'files': [], 'other_files': [{'filename': 'auszug.pdf', 'status': 'error', 'error': sentence}]}
    for forbidden in ('Traceback', 'sleep', 'Errno', 'memory', 'tmp'):
        assert forbidden not in response.text                                                          # nie ein Text oder Pfad des Kindes
    assert files_in(os.path.join(admin_dir(), 'Belege')) == []                                         # nichts abgelegt
    assert not os.path.isdir(os.path.join(admin_dir(), 'Documents')) or files_in(os.path.join(admin_dir(), 'Documents')) == []
    assert not os.path.exists(os.path.join(admin_dir(), 'pending_imports'))                           # nichts in der Vorschau
    staging = os.path.join(admin_dir(), 'upload_tmp', 'statements')
    assert not os.path.isdir(staging) or os.listdir(staging) == []
    assert 'PDF nicht gelesen' in capsys.readouterr().err


def test_a_file_that_cannot_be_read_does_not_hinder_the_others_of_the_upload_and_the_server_goes_on(server_port, giro, monkeypatch):
    failing_read(monkeypatch, python('import time; time.sleep(60)'), 0.5, only={'kaputt.pdf'})
    data = json.loads(upload_statements(server_port, giro, ('kaputt.pdf', statement_pdf()), ('gut.pdf', statement_pdf()), ('notiz.txt', b'Notiz')).text)
    assert data['other_files'] == [{'filename': 'kaputt.pdf', 'status': 'error', 'error': TIMEOUT_SENTENCE}, {'filename': 'notiz.txt', 'status': 'uploaded'}]
    (card,) = data['files']
    assert card['filename'] == 'gut.pdf' and card['total'] == 2 and card['status'] == 'ok' and data['import_id']
    assert files_in(os.path.join(admin_dir(), 'Belege')) == ['2025/Konten/VBR/gut.pdf']               # nur die gelesene Datei liegt in der Ablage
    again = json.loads(upload_statements(server_port, giro, ('zweite.pdf', statement_pdf())).text)    # und der nächste Upload geht
    assert again['other_files'] == [] and again['files'][0]['total'] == 2


def test_a_failure_is_never_read_as_an_empty_statement_or_a_generic_document(server_port, giro, monkeypatch):
    """Ein gelesener leerer Auszug wäre ``warning`` mit Pfad, ein allgemeines Dokument ``organized`` mit Pfad: Beides legte die Datei ab."""
    failing_read(monkeypatch, python('import sys; sys.exit(3)'))
    (entry,) = json.loads(upload_statements(server_port, giro, ('auszug.pdf', make_pdf(one_page(OPENING_LINE, CLOSING_LINE)))).text)['other_files']
    assert entry['status'] == 'error' and 'path' not in entry and entry['error'] == UNREADABLE_SENTENCE
    assert files_in(os.path.join(admin_dir(), 'Belege')) == []


# ── Höchstens ein lesendes Kind zugleich ─────────────────────────────────────

@pytest.fixture
def children(monkeypatch):
    """Zählt, wie viele Kinder zugleich laufen (``childproc.run`` wird nur umhüllt): ``active`` jetzt, ``peak`` höchstens, ``calls`` insgesamt."""
    state = types.SimpleNamespace(active=0, peak=0, calls=0)
    guard = threading.Lock()
    real = childproc.run

    def counting(*args, **kwargs):
        with guard:
            state.active += 1
            state.calls += 1
            state.peak = max(state.peak, state.active)
        try:
            return real(*args, **kwargs)
        finally:
            with guard:
                state.active -= 1
    monkeypatch.setattr(childproc, 'run', counting)
    return state


def held_child(folder, answer='{}', then=''):
    """Ein Kind, das erst antwortet, wenn die Datei ``frei`` da ist (``gestartet`` zeigt, dass es läuft); ``then``: Code danach. ``(Befehl, gestartet, frei)``."""
    started, release = folder / 'gestartet', folder / 'frei'
    code = ('import os, sys, time\n'
            f'open({str(started)!r}, "w").close()\n'
            f'while not os.path.exists({str(release)!r}):\n    time.sleep(0.01)\n'
            f'sys.stdout.write({answer!r}); sys.stdout.flush()\n{then}')
    return python(code), started, release


def wait_for(path, seconds=30):
    deadline = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < deadline, f'{path.name} entstand nicht'
        time.sleep(0.01)


class Call(threading.Thread):
    """Ein Aufruf von ``parse_document_isolated`` in einem eigenen Thread: danach ``result`` oder ``error``, dazu ``elapsed`` (Sekunden)."""

    def __init__(self, *args, **kwargs):
        super().__init__(daemon=True)
        self.arguments, self.keywords = args, kwargs
        self.result = self.error = self.elapsed = None

    def run(self):
        begun = time.perf_counter()
        try:
            self.result = parse_document_isolated(*self.arguments, **self.keywords)
        except BaseException as error:                      # der Test prüft sie, der Thread meldet sie nicht
            self.error = error
        self.elapsed = time.perf_counter() - begun


ANSWER_TWO = python('import sys; sys.stdout.write(\'{"nummer": 2}\')')


def test_two_calls_at_the_same_time_never_run_two_children_and_the_second_waits_for_the_first(tmp_path, children):
    command, started, release = held_child(tmp_path, '{"nummer": 1}')
    first = Call('a.pdf', b'x', command=command)
    first.start()
    wait_for(started)
    second = Call('b.pdf', b'y', command=ANSWER_TWO)
    second.start()
    time.sleep(0.5)                                                                                    # Zeit genug, ein zweites Kind zu starten, wenn nichts es hielte
    assert second.is_alive() and children.calls == 1 and document_parser._read_lock.locked()          # der zweite wartet: kein zweites Kind
    release.touch()
    first.join(30)
    second.join(30)
    assert first.error is second.error is None and (first.result, second.result) == ({'nummer': 1}, {'nummer': 2})    # jeder bekommt sein eigenes Ergebnis
    assert children.calls == 2 and children.peak == 1                                                  # nie liefen zwei zugleich
    assert not document_parser._read_lock.locked()


def test_many_calls_at_once_run_one_after_the_other(tmp_path, children):
    command, started, release = held_child(tmp_path, '{"nummer": 0}')
    calls = [Call('a.pdf', b'x', command=command)]
    calls[0].start()
    wait_for(started)
    calls += [Call(f'{number}.pdf', b'x', command=python(f'import sys, time; time.sleep(0.05); sys.stdout.write(\'{{"nummer": {number}}}\')'))
              for number in range(1, 6)]
    for call in calls[1:]:
        call.start()
    time.sleep(0.3)
    assert children.calls == 1 and all(call.is_alive() for call in calls)
    release.touch()
    for call in calls:
        call.join(60)
    assert sorted(call.result['nummer'] for call in calls) == [0, 1, 2, 3, 4, 5] and all(call.error is None for call in calls)
    assert children.peak == 1 and children.calls == 6 and not document_parser._read_lock.locked()


@pytest.mark.parametrize('how', ['timeout-argument', 'default-timeout'])
def test_a_call_that_waits_longer_than_its_time_limit_ends_with_busy_and_starts_no_child(how, tmp_path, children, monkeypatch):
    command, started, release = held_child(tmp_path)
    first = Call('a.pdf', b'x', command=command)
    first.start()
    wait_for(started)
    marker = tmp_path / 'zweites-kind'
    second_command = python(f'open({str(marker)!r}, "w").close()')
    keywords = {'timeout': 0.5} if how == 'timeout-argument' else {}
    if how == 'default-timeout':
        monkeypatch.setattr(document_parser, 'STATEMENT_READ_TIMEOUT', 0.5)                          # der Standard gilt auch für die Wartezeit, bei jedem Aufruf gelesen
    begun = time.perf_counter()
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('b.pdf', b'y', command=second_command, **keywords)
    assert caught.value.reason == 'busy' and 0.4 <= time.perf_counter() - begun < 10                  # nicht ``time``: Es lief kein Kind, die Datei wurde nicht gelesen
    assert not marker.exists() and children.calls == 1                                                 # es startete kein Kind
    assert document_parser._read_lock.locked()                                                         # die Sperre gehört dem ersten: Wer nicht zum Zug kam, gibt sie nicht frei
    release.touch()
    first.join(30)
    assert first.result == {} and not document_parser._read_lock.locked()


def test_the_time_spent_waiting_counts_into_the_time_limit_of_the_call(tmp_path, children):
    command, started, release = held_child(tmp_path)
    first = Call('a.pdf', b'x', command=command)
    first.start()
    wait_for(started)
    second = Call('b.pdf', b'y', timeout=3.0, command=python('import time; time.sleep(60)'))          # ein Kind, das nie endet
    second.start()
    time.sleep(2.0)                                                                                    # so lange wartet der zweite auf den ersten
    release.touch()
    second.join(30)
    first.join(30)
    assert isinstance(second.error, StatementReadError) and second.error.reason == 'time'
    assert 2.0 <= second.elapsed < 4.4                                                                  # 3 Sekunden für alles – nicht 2 s warten und dann noch 3 s lesen
    assert children.calls == 2 and children.peak == 1                                                  # sein Kind lief, nur mit der übrigen Sekunde


class LateLock:
    """Wie die Sperre, aber ``acquire`` kehrt erst nach 0,3 s zurück – die Sperre ist frei, doch die Zeit des Aufrufs ist dann schon vorbei."""

    def __init__(self, lock):
        self.lock = lock

    def acquire(self, timeout=-1):
        time.sleep(0.3)
        return self.lock.acquire(timeout=0.0)

    def release(self):
        self.lock.release()


def test_a_call_whose_time_is_used_up_when_it_gets_the_lock_starts_no_child_and_frees_the_lock(children, monkeypatch):
    real = document_parser._read_lock
    monkeypatch.setattr(document_parser, '_read_lock', LateLock(real))
    with pytest.raises(StatementReadError) as caught:
        parse_document_isolated('a.pdf', b'x', timeout=0.2, command=python('import sys; sys.stdout.write("{}")'))
    assert caught.value.reason == 'busy' and children.calls == 0                                       # die Sperre kam zu spät: kein Kind, die Datei wurde nicht gelesen
    assert not real.locked()


ENDINGS = {
    'gelungen': lambda folder: parse_document_isolated('a.pdf', b'x', command=python('import sys; sys.stdout.write("{}")')),
    'Absturz': lambda folder: parse_document_isolated('a.pdf', b'x', command=python('import sys; sys.exit(3)')),
    'Zeitlimit': lambda folder: parse_document_isolated('a.pdf', b'x', timeout=0.5, command=python('import time; time.sleep(60)')),
    'kein-Ergebnis': lambda folder: parse_document_isolated('a.pdf', b'x', command=python('import sys; sys.stdout.write("kein Ergebnis")')),
    'nicht-startbar': lambda folder: parse_document_isolated('a.pdf', b'x', command=[str(folder / 'gibt-es-nicht')]),
    'zu-grosse-Datei': lambda folder: parse_document_isolated('a.pdf', b'x' * (document_parser.STATEMENT_MAX_FILE_BYTES + 1)),
    'Zeitlimit-keine-Zahl': lambda folder: parse_document_isolated('a.pdf', b'x', timeout='lange'),
    'Datei-kein-Bytes': lambda folder: parse_document_isolated('a.pdf', 'text'),
}


@pytest.mark.parametrize('ending', ENDINGS)
def test_the_lock_is_free_again_after_every_ending_and_the_next_call_reads(ending, tmp_path, monkeypatch):
    monkeypatch.setattr(document_parser, 'STATEMENT_MAX_FILE_BYTES', 100)                              # die „zu große“ Datei bleibt klein
    try:
        ENDINGS[ending](tmp_path)
    except (StatementReadError, TypeError):
        pass
    assert not document_parser._read_lock.locked()
    assert parse_document_isolated('b.pdf', b'y', command=python('import sys; sys.stdout.write("{}")')) == {}


@pytest.mark.parametrize('failing', ['Temp-Ordner', 'Läufer'])
def test_the_lock_is_free_again_when_something_fails_inside_it(failing, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError(28, 'Kein Platz mehr (Test)')
    with monkeypatch.context() as patch:
        if failing == 'Temp-Ordner':
            patch.setattr(tempfile, 'mkdtemp', broken)
        else:
            patch.setattr(childproc, 'run', broken)
        with pytest.raises(OSError):
            parse_document_isolated('a.pdf', b'x', command=python('import sys; sys.stdout.write("{}")'))
    assert not document_parser._read_lock.locked()
    assert parse_document_isolated('b.pdf', b'y', command=python('import sys; sys.stdout.write("{}")')) == {}


@pytest.mark.parametrize('how', ['Absturz', 'Zeitlimit'])
def test_a_waiting_call_goes_on_when_the_read_before_it_ends_in_an_error_or_a_timeout(how, tmp_path, children):
    if how == 'Absturz':
        command, started, release = held_child(tmp_path, then='sys.exit(3)')
        first = Call('a.pdf', b'x', command=command)
    else:
        command, started, release = held_child(tmp_path)                                               # wird nie freigegeben: Das Zeitlimit beendet es
        first = Call('a.pdf', b'x', timeout=2.0, command=command)
    first.start()
    wait_for(started)
    second = Call('b.pdf', b'y', command=ANSWER_TWO)
    second.start()
    time.sleep(0.3)
    assert second.is_alive() and children.calls == 1
    if how == 'Absturz':
        release.touch()
    first.join(30)
    second.join(30)
    assert isinstance(first.error, StatementReadError) and first.error.reason == ('memory_or_crash' if how == 'Absturz' else 'time')
    assert second.error is None and second.result == {'nummer': 2}                                     # der zweite bekommt die Sperre und sein Ergebnis
    assert children.peak == 1 and not document_parser._read_lock.locked()


def test_a_statement_import_and_a_receipt_upload_at_the_same_time_read_one_child_after_the_other(server_port, giro, receipt_circle, monkeypatch, children, tmp_path):
    command, started, release = held_child(tmp_path)
    failing_read(monkeypatch, command, times=1)                                                        # das erste Lesen wird angehalten, das zweite ist das echte
    answers = {}

    def statement_import():
        answers['statement'] = upload_statements(server_port, giro, ('erste.pdf', statement_pdf()))

    def receipt_upload():
        answers['receipt'] = upload_receipts(server_port, receipt_circle, ('zweite.pdf', statement_pdf()))
    first = threading.Thread(target=statement_import, daemon=True)
    first.start()
    wait_for(started)
    second = threading.Thread(target=receipt_upload, daemon=True)
    second.start()
    time.sleep(0.5)
    assert second.is_alive() and children.calls == 1                                                   # der Beleg-Upload wartet auf das Lesen des Imports
    release.touch()
    first.join(60)
    second.join(60)
    assert answers['statement'].status == 200 and 'error' not in json.loads(answers['statement'].text)['other_files'][0]
    (entry,) = created(answers['receipt'])
    assert (entry['date'], entry['dateRead'], entry['hint']) == ('2025-01-03', True, RECEIPT_STATEMENT_HINT)    # sein eigenes, richtiges Ergebnis
    assert children.calls == 2 and children.peak == 1 and not document_parser._read_lock.locked()


def test_the_sentence_of_a_busy_read_is_the_fixed_one():
    assert STATEMENT_BUSY == BUSY_SENTENCE and 'noch einmal hochladen' in BUSY_SENTENCE and 'nichts importiert' in BUSY_SENTENCE.lower()


@pytest.mark.parametrize('route', ['Kontoauszug-Import', 'Beleg-Upload'])
def test_an_upload_that_waits_too_long_for_another_read_is_busy_and_not_a_read_that_took_too_long(route, server_port, giro, receipt_circle, monkeypatch, children,
                                                                                               tmp_path, capsys):
    command, started, release = held_child(tmp_path)
    holder = Call('halter.pdf', b'x', timeout=60, command=command)
    holder.start()
    wait_for(started)
    monkeypatch.setattr(document_parser, 'STATEMENT_READ_TIMEOUT', 1.0)                                # der Upload hat für alles eine Sekunde: Warten und Lesen
    if route == 'Kontoauszug-Import':
        response = upload_statements(server_port, giro, ('auszug.pdf', statement_pdf()))
        assert json.loads(response.text) == {'import_id': None, 'files': [], 'other_files': [{'filename': 'auszug.pdf', 'status': 'error', 'error': BUSY_SENTENCE}]}
        assert TIMEOUT_SENTENCE not in response.text and UNREADABLE_SENTENCE not in response.text                       # ein eigener Satz: bitte noch einmal hochladen
        assert files_in(os.path.join(admin_dir(), 'Belege')) == [] and not os.path.exists(os.path.join(admin_dir(), 'pending_imports'))   # nichts abgelegt, keine Vorschau
    else:
        (entry,) = created(upload_receipts(server_port, receipt_circle, ('auszug.pdf', statement_pdf())))
        assert entry == {'filename': 'auszug.pdf', 'status': 'created', 'id': entry['id'], 'number': '26B001', 'date': DAY, 'dateRead': False}   # kein Datum, kein Auszug
    assert children.calls == 1 and 'PDF nicht gelesen (busy)' in capsys.readouterr().err               # nur das Kind des Halters lief; der Grund steht im Log
    release.touch()
    holder.join(30)
    monkeypatch.setattr(document_parser, 'STATEMENT_READ_TIMEOUT', 120)                                # danach geht es wieder
    if route == 'Kontoauszug-Import':
        assert json.loads(upload_statements(server_port, giro, ('zweite.pdf', statement_pdf())).text)['other_files'] == []
    else:
        (entry,) = created(upload_receipts(server_port, receipt_circle, ('zweite.pdf', statement_pdf())))
        assert entry['dateRead'] is True


# ── Kein anderer Weg liest eine PDF im Serverprozess ─────────────────────────

def test_only_the_parser_packages_read_a_pdf_the_server_and_the_rest_of_the_app_never_do():
    """``pdfplumber``/``pdfminer`` und die Aufrufe, die eine PDF im eigenen Prozess lesen (``parse_document``, ``extract_text``, ``parse_statement`` …), stehen nur
    in ``importers/document_parser.py``, ``importers/`` und ``receipt_reading/`` – dort läuft der Kindprozess. Eine neue Stelle in ``server/``, ``db/``, ``export/`` oder einem
    Modul der Wurzel, die eine PDF selbst liest, macht diesen Test rot: Sie gehört in den Kindprozess."""
    sources = [path for pattern in ('*.py', 'server/*.py', 'db/*.py', 'export/*.py', 'demo/*.py') for path in ROOT.glob(pattern)]
    assert len(sources) > 50
    reading_calls = {'parse_document', 'parse_statement', 'extract_text', 'extract_text_from_pdf', 'extract_words', 'parse_bank_statement_vbr',
                     'parse_bank_statement_dkb'}
    found = []
    for path in sources:
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Import):
                found += [(path.name, alias.name) for alias in node.names if alias.name.split('.')[0] in ('pdfplumber', 'pdfminer')]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or '').split('.')[0] in ('pdfplumber', 'pdfminer'):
                found.append((path.name, node.module))
            elif isinstance(node, ast.Call):
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
                if name in reading_calls:
                    found.append((path.name, name))
    assert found == [], found


# ── Jedes breite ``except`` auf dem Leseweg reicht einen Speicherfehler weiter ─

#: Breite Handler, die den Helfer nicht rufen – ``(Datei, Funktion)`` und warum ein erschöpfter Speicher dort kein Ergebnis wird. Jeder Eintrag muss noch einen
#: solchen Handler haben (nichts bleibt veraltet stehen).
OTHER_BROAD_HANDLERS = {
    ('importers/document_parser.py', 'compress_rotated_log'): 'komprimiert eine Log-Datei und liest keine PDF; scheitert es, bleibt die Datei unkomprimiert',
    ('importers/document_parser.py', '_write_json_exclusive'): 'räumt die halbe Datei weg und reicht den Fehler mit ``raise`` weiter',
    ('importers/document_parser.py', 'rewrite_pending_import'): 'räumt die Teildatei weg und reicht den Fehler mit ``raise`` weiter',
    ('importers/document_parser.py', 'organize_file'): 'reicht jeden Fehler außer dem Wechsel des Laufwerks (``EXDEV``) mit ``raise`` weiter und liest keine PDF',
    ('importers/wire.py', 'loads'): 'läuft im Server beim Lesen der Antwort des Kindes: Das Kind hat geantwortet, ein Fehler dort heißt „Ergebnis nicht lesbar“',
}

BROAD = {None, 'Exception', 'BaseException', 'PdfminerException'}                # fängt auch einen verpackten ``MemoryError`` (``None``: das bloße ``except``)


def handler_types(node):
    if node is None:
        return {None}
    if isinstance(node, ast.Tuple):
        return set().union(*(handler_types(item) for item in node.elts))
    if isinstance(node, ast.Name):
        return {node.id}
    return {node.attr} if isinstance(node, ast.Attribute) else set()


def broad_handlers(path):
    """``(umgebende Funktion, Handler)`` für jedes ``except`` in ``path``, das ``Exception``, ``BaseException``, ``PdfminerException`` oder alles fängt (auch in einem
    Tupel)."""
    found = []

    def walk(node, function):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ExceptHandler) and handler_types(child.type) & BROAD:
                found.append((function, child))
            walk(child, child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else function)
    walk(ast.parse(path.read_text(encoding='utf-8')), '<Modul>')
    return found


def passes_a_memory_error_on(handler):
    """Ruft der Handler ``out_of_memory`` mit dem eigenen Fehler und wirft dann ``MemoryError``?"""
    asked = raised = False
    for node in ast.walk(handler):
        if isinstance(node, ast.Call) and (getattr(node.func, 'attr', None) == 'out_of_memory' or getattr(node.func, 'id', None) == 'out_of_memory'):
            asked = asked or any(isinstance(arg, ast.Name) and arg.id == handler.name for arg in node.args)
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Name) and node.exc.id == 'MemoryError':
            raised = True
    return bool(handler.name) and asked and raised


def test_every_broad_except_on_the_reading_path_passes_a_memory_error_on_or_is_listed_with_a_reason():
    """Auf dem Leseweg (``importers/document_parser.py`` und ``importers/``) fängt jedes ``except Exception`` – auch das bloße ``except`` – einen von pdfplumber verpackten
    ``MemoryError`` mit. Jedes ruft darum zuerst ``pdftext.out_of_memory(fehler)`` und wirft ``MemoryError``; wer es nicht tut, steht mit Begründung in
    ``OTHER_BROAD_HANDLERS`` (er liest keine PDF oder reicht den Fehler selbst weiter). Ein neuer Handler ohne beides macht den Test rot."""
    paths = sorted((ROOT / 'importers').glob('*.py'))
    assert len(paths) >= 8
    passing, listed, missing = set(), set(), []
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        for function, handler in broad_handlers(path):
            if passes_a_memory_error_on(handler):
                passing.add((relative, function))
            elif (relative, function) in OTHER_BROAD_HANDLERS:
                listed.add((relative, function))
            else:
                missing.append((relative, function, handler.lineno))
    assert missing == [], f'{missing}: Ein breites except ohne pdftext.out_of_memory(...) und ohne Eintrag in OTHER_BROAD_HANDLERS'
    assert listed == set(OTHER_BROAD_HANDLERS), set(OTHER_BROAD_HANDLERS) - listed                          # kein veralteter Eintrag
    assert passing == {('importers/pdftext.py', 'extract_text'), ('importers/vbr.py', 'parse'), ('importers/__init__.py', 'find_importer'),
                       ('importers/document_parser.py', 'parse_bank_statement_dkb'),
                       ('importers/document_parser.py', '_read_dkb_statement')}                                       # die Leser, die das Dokument wirklich öffnen, und die Erkennung
    assert all(reason for reason in OTHER_BROAD_HANDLERS.values())


def test_the_guard_for_broad_handlers_sees_every_kind_of_handler(tmp_path):
    source = ('def a():\n    try:\n        pass\n    except Exception as e:\n        pass\n'
              'def b():\n    try:\n        pass\n    except:\n        pass\n'
              'def c():\n    try:\n        pass\n    except (ValueError, BaseException):\n        pass\n'
              'def d():\n    try:\n        pass\n    except pdfminer.pdfparser.PdfminerException:\n        pass\n'
              'def e():\n    try:\n        pass\n    except (OSError, ValueError):\n        pass\n'
              'class K:\n    def f(self):\n        try:\n            pass\n        except Exception as error:\n'
              '            if pdftext.out_of_memory(error):\n                raise MemoryError from error\n'
              'def g():\n    try:\n        pass\n    except Exception as error:\n        if out_of_memory(other):\n            raise MemoryError from error\n')
    path = tmp_path / 'm.py'
    path.write_text(source, encoding='utf-8')
    found = [(function, passes_a_memory_error_on(handler)) for function, handler in broad_handlers(path)]
    assert found == [('a', False), ('b', False), ('c', False), ('d', False), ('f', True), ('g', False)]    # e: nur schmale Typen; g: fragt nach einem anderen Fehler
