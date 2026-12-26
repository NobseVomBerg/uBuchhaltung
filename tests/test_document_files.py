# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Abgelegte Dokumente: nie eine halbe Datei, nie die eines anderen Belegs.

* ``write_document`` schreibt neben das Dokument und tauscht dann: Ist die Platte voll, bleibt das bisherige – eine halbe Datei gälte als Dokument der Rechnung.
* Zwei Angebote, deren Nummern zum selben Dateinamen werden, haben zwei Dateien; heißt ein Angebot inzwischen anders, geht seine frühere Datei.
* Angebot und Stundenzettel nennen sich in den Eigenschaften der Datei (Titel im Reiter des Betrachters).

Alle Namen und Nummern sind erfundene Testwerte."""
import builtins
import datetime
import io
import json
import os

import pytest
from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfparser import PDFParser
from pdfminer.utils import decode_text

import server.handlers as handlers
from export.invoice_files import drop_stale_file, generate_invoice_documents, stored_invoice_document, write_document
from export.pdf_worktime import generate_worktime_pdf
from tests.document_helpers import write_file
from tests.invoice_world import build_world, columns, make_invoice, run_sql, set_invoice_status
from tests.test_mixed_tax_mask import item, quote_payload

ROUTE = '04011000-1234512345-35'


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return build_world(tmp_db)


@pytest.fixture
def disk_full(monkeypatch):
    """Ein Schalter: Danach nimmt jede zum Schreiben geöffnete Datei nur noch 1000 Bytes auf, dann ist „kein Platz mehr“."""
    real = builtins.open

    class Full:
        def __init__(self, file):
            self.file = file

        def write(self, data):
            self.file.write(data[:1000])
            raise OSError(28, 'No space left on device')

        def __enter__(self):
            return self

        def __exit__(self, *details):
            self.file.close()

    def switch():
        monkeypatch.setattr(builtins, 'open', lambda path, mode='r', *args, **kwargs: (
            Full(real(path, mode, *args, **kwargs)) if any(letter in mode for letter in 'wxa') else real(path, mode, *args, **kwargs)))
    return switch


def quote(world, number, text='Guten Tag', customer=None, **over):
    payload = quote_payload(world, quoteNumber=number, introText=text, customerId=customer or world.cust, items=[item(1, 'Beratung', 100.0, 19)], **over)
    answer = json.loads(handlers.handle_quote_save(json.dumps(payload).encode()))
    assert answer['success'] is True, answer
    return answer['quote_id']


def text_of(world, doc_id, kind='quote'):
    data, name, error = handlers.handle_invoice_document_download(doc_id, 'pdf', kind)
    assert error is None, error
    return pages_text(data), name


def pages_text(data):
    import pdfplumber
    with pdfplumber.open(io.BytesIO(data)) as document:
        return '\n'.join(page.extract_text() for page in document.pages)


# ── Schreiben ────────────────────────────────────────────────────────────────────────────────────

def test_a_new_document_and_a_replaced_one_stand_whole_and_leave_nothing_beside_them(tmp_path):
    path = str(tmp_path / 'neu' / 'Dokument.pdf')
    write_document(path, b'eins')
    write_document(path, b'zwei')
    with open(path, 'rb') as f:
        assert f.read() == b'zwei'
    assert os.listdir(tmp_path / 'neu') == ['Dokument.pdf']


def test_a_failing_write_keeps_the_former_document(tmp_path, disk_full):
    path = write_file(str(tmp_path / 'Dokument.pdf'), b'bisher')
    disk_full()
    with pytest.raises(OSError, match='No space left'):
        write_document(path, b'x' * 5000)
    with pytest.raises(OSError, match='No space left'):
        write_document(str(tmp_path / 'anderes.pdf'), b'x' * 5000)
    assert os.listdir(tmp_path) == ['Dokument.pdf'] and os.path.getsize(path) == 6


@pytest.mark.skipif(os.name == 'nt', reason='Dateirechte nur unter POSIX')
def test_a_replaced_document_keeps_its_permissions(tmp_path):
    path = write_file(str(tmp_path / 'Dokument.pdf'), b'bisher')
    os.chmod(path, 0o640)
    write_document(path, b'neu')
    write_document(str(tmp_path / 'neu.pdf'), b'neu')
    umask = os.umask(0)
    os.umask(umask)
    assert os.stat(path).st_mode & 0o777 == 0o640 and os.stat(tmp_path / 'neu.pdf').st_mode & 0o777 == 0o666 & ~umask


def test_a_document_that_cannot_take_its_place_leaves_no_part_behind(tmp_path):
    (tmp_path / 'Dokument.pdf').mkdir()                                                    # auf einen Ordner lässt sich nichts tauschen
    with pytest.raises(OSError):
        write_document(str(tmp_path / 'Dokument.pdf'), b'x')
    assert os.listdir(tmp_path) == ['Dokument.pdf']


def files(world, doc_id):
    row = columns(world.db, doc_id)
    return {path: open(path, 'rb').read() for path in (row['PDFPath'], row['XMLPath']) if path}


def test_a_full_disk_keeps_the_documents_of_an_invoice_and_says_so(world, disk_full, capsys):
    invoice_id = make_invoice(world, buyerReference=ROUTE)
    handlers.handle_invoice_pdf_generate(invoice_id)
    before = files(world, invoice_id)
    folder = os.path.dirname(next(iter(before)))
    assert len(before) == 2

    disk_full()
    result = handlers.handle_invoice_pdf_generate(invoice_id)

    assert result['error'] == 'PDF konnte nicht erstellt werden.' and 'No space left' in capsys.readouterr().out       # der Grund steht nur im Server-Log
    assert files(world, invoice_id) == before and len(os.listdir(folder)) == 2


def test_a_full_disk_keeps_the_xrechnung_too(world, monkeypatch, disk_full):
    """Das PDF gelingt, das XML nicht: Das bisherige XML bleibt, und die Antwort nennt es."""
    import export.invoice_files as invoice_files
    invoice_id = make_invoice(world, buyerReference=ROUTE)
    handlers.handle_invoice_pdf_generate(invoice_id)
    before = files(world, invoice_id)
    real = invoice_files.write_document
    monkeypatch.setattr(invoice_files, 'write_document', lambda path, content: (disk_full(), real(path, content)))     # nur das XML holt die Funktion hier

    result = handlers.handle_invoice_pdf_generate(invoice_id)

    assert result['error'] == 'XRechnung (XML) konnte nicht erstellt werden.' and result['pdf_path']
    xml = next(path for path in before if path.endswith('.xml'))
    assert files(world, invoice_id)[xml] == before[xml]


def test_only_a_missing_pdf_is_made_again_for_a_sent_invoice(world):
    """Das XML einer versendeten Rechnung ist das, was der Kunde bekam: Fehlt nur das PDF, entsteht nur das PDF."""
    invoice_id = make_invoice(world, buyerReference=ROUTE)
    set_invoice_status(invoice_id, 'sent')
    pdf, xml = files(world, invoice_id)
    write_file(xml, b'<versendet/>')
    os.remove(pdf)

    result = handlers.handle_invoice_pdf_generate(invoice_id)

    assert result['error'] is None and result['xml_path'] == xml and result['xml_filename'] == os.path.basename(xml)
    assert os.path.isfile(pdf) and files(world, invoice_id)[xml] == b'<versendet/>'

    os.remove(pdf), os.remove(xml)                                                        # fehlen beide, entstehen beide
    assert handlers.handle_invoice_pdf_generate(invoice_id)['xml_path'] == xml and files(world, invoice_id)[xml].startswith(b'<?xml')

    write_file(xml, b'<versendet/>')                                                      # wer die Dokumente ausdrücklich neu erzeugt (Versenden, Berichtigen), bekommt beide neu
    generate_invoice_documents(world.db, invoice_id, overwrite_sent=True)
    assert files(world, invoice_id)[xml].startswith(b'<?xml')


def test_a_full_disk_keeps_the_document_of_a_quote(world, disk_full):
    quote_id = quote(world, '26A1')
    handlers.handle_quote_pdf_generate(quote_id)
    before = files(world, quote_id)
    disk_full()
    assert handlers.handle_quote_pdf_generate(quote_id) == (None, None)
    assert files(world, quote_id) == before and len(os.listdir(os.path.dirname(next(iter(before))))) == 1


# ── Angebote: jedes hat seine Datei ──────────────────────────────────────────────────────────────

def test_two_quotes_whose_names_become_the_same_have_two_files(world):
    first, second = quote(world, 'A/1', 'Text des ersten Angebots'), quote(world, 'A1', 'Text des zweiten Angebots')
    handlers.handle_quote_pdf_generate(first)
    handlers.handle_quote_pdf_generate(second)
    text, name = text_of(world, first)
    assert 'Text des ersten Angebots' in text and name == 'A1 Malermeister Pinsel.pdf'
    text, name = text_of(world, second)
    assert 'Text des zweiten Angebots' in text and name == f'A1 Malermeister Pinsel (ID {second}).pdf'

    handlers.handle_quote_pdf_generate(second)                                                   # noch einmal: derselbe Name, keine dritte Datei
    folder = os.path.dirname(columns(world.db, second)['PDFPath'])
    assert sorted(os.listdir(folder)) == [f'A1 Malermeister Pinsel (ID {second}).pdf', 'A1 Malermeister Pinsel.pdf']


def test_a_quote_finds_its_own_file_when_the_stored_path_is_gone(world):
    first, second = quote(world, 'A/1', 'Text des ersten Angebots'), quote(world, 'A1', 'Text des zweiten Angebots')
    for quote_id in (first, second):
        handlers.handle_quote_pdf_generate(quote_id)
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = NULL WHERE ID = ?', second)
    assert 'Text des zweiten Angebots' in text_of(world, second)[0]
    world.db.delete_quote(first)                                                                # seine Datei bleibt liegen, gehört aber niemandem mehr
    assert 'Text des zweiten Angebots' in text_of(world, second)[0]


def test_without_a_stored_path_the_file_of_the_latest_year_counts(world):
    """Der Datensatz kennt das Jahr der Erzeugung nicht: Liegt das Angebot in mehreren Jahresordnern, ist das neueste Dokument seines."""
    quote_id = quote(world, '26A6')
    handlers.handle_quote_pdf_generate(quote_id)
    path = columns(world.db, quote_id)['PDFPath']
    for year in ('2023', '2021', '2022'):
        write_file(os.path.join(os.path.dirname(os.path.dirname(path)), year, os.path.basename(path)), f'aus {year}'.encode())
    os.remove(path)
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = NULL WHERE ID = ?', quote_id)
    assert stored_invoice_document(world.db, quote_id)[0] == b'aus 2023'


def test_a_quote_never_gets_the_file_of_another_one(world):
    first, second = quote(world, 'A/1'), quote(world, 'A1')
    handlers.handle_quote_pdf_generate(first)
    assert stored_invoice_document(world.db, second)[2] == 'Kein PDF vorhanden – bitte zuerst erzeugen.'                     # nie die Datei des anderen


def test_a_renamed_quote_takes_its_former_file_along(world):
    quote_id = quote(world, '26A7')
    handlers.handle_quote_pdf_generate(quote_id)
    former = columns(world.db, quote_id)['PDFPath']
    quote(world, '26A7', quoteId=quote_id, customer=world.cust2)
    assert os.path.isfile(former)                                                               # das Speichern lässt sie liegen: Sie kann beim Kunden sein

    handlers.handle_quote_pdf_generate(quote_id)

    path = columns(world.db, quote_id)['PDFPath']
    assert os.path.basename(path) == '26A7 Bau AG.pdf' and not os.path.exists(former) and os.listdir(os.path.dirname(path)) == ['26A7 Bau AG.pdf']


def test_the_same_file_under_another_spelling_is_no_former_file(world, tmp_path):
    """Der gespeicherte Pfad nennt dieselbe Datei anders – über einen Link, auf Windows und macOS schon mit anderer Groß- und Kleinschreibung: Sie ist gerade neu geschrieben."""
    quote_id = quote(world, '26A4')
    handlers.handle_quote_pdf_generate(quote_id)
    path = columns(world.db, quote_id)['PDFPath']
    folder, name = os.path.split(path)
    os.symlink(folder, os.path.join(os.path.dirname(folder), 'verweis'))
    linked, respelled = os.path.join(os.path.dirname(folder), 'verweis', name), os.path.join(folder, '26a4 MALERMEISTER Pinsel.pdf')
    os.link(path, respelled)                                                              # zwei Namen, eine Datei – wie zwei Schreibweisen auf solch einem Dateisystem
    for other in (linked, respelled):
        drop_stale_file(other, path, world.db, quote_id, world.db.get_document(quote_id, 'quote'))
        assert os.path.isfile(other) and os.path.isfile(path)

    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', linked, quote_id)
    handlers.handle_quote_pdf_generate(quote_id)
    assert os.path.isfile(path) and columns(world.db, quote_id)['PDFPath'] == path


def test_the_file_of_an_earlier_year_stays(world):
    """Der Ordner ist das Jahr der Erzeugung: Was das Angebot in einem früheren Jahr hatte, bleibt – unter demselben Namen und unter einem alten."""
    quote_id = quote(world, '26A5')
    years = {str(datetime.date.today().year)}
    handlers.handle_quote_pdf_generate(quote_id)
    path = columns(world.db, quote_id)['PDFPath']
    assert os.path.basename(os.path.dirname(path)) in years | {str(datetime.date.today().year)}
    for name in (os.path.basename(path), '26A5 Früherer Name.pdf'):
        earlier = write_file(os.path.join(os.path.dirname(os.path.dirname(path)), '2024', name), b'aus einem anderen Jahr')
        run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', earlier, quote_id)
        handlers.handle_quote_pdf_generate(quote_id)
        assert columns(world.db, quote_id)['PDFPath'] == path and os.path.isfile(path) and os.path.isfile(earlier)


def test_a_name_that_looks_like_an_id_is_not_taken_for_it(world):
    """Ein Kunde heißt „… (ID n)“ wie der Zusatz eines anderen Angebots: Auch dann hat jedes seine Datei."""
    first = quote(world, 'A/1', 'Text des ersten Angebots')
    second = quote(world, 'A1', 'Text des zweiten Angebots')
    run_sql(world.db, 'UPDATE Invoices SET BuyerCompany = ? WHERE ID = ?', f'Malermeister Pinsel (ID {second})', first)
    third = quote(world, 'A:1', 'Text des dritten Angebots')
    for quote_id in (first, third, second):
        handlers.handle_quote_pdf_generate(quote_id)
    for quote_id, text in ((first, 'ersten'), (second, 'zweiten'), (third, 'dritten')):
        assert f'Text des {text} Angebots' in text_of(world, quote_id)[0]
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = NULL WHERE ID = ?', second)
    assert stored_invoice_document(world.db, second)[2] == 'Kein PDF vorhanden – bitte zuerst erzeugen.'


def test_a_stored_path_bent_elsewhere_costs_no_other_file(world, tmp_path):
    """Der gespeicherte Pfad lässt sich per SQL verändern: Weg geht nur die eigene frühere Datei im Ordner der Angebote."""
    other, quote_id, invoice_id = quote(world, '26A8'), quote(world, '26A9'), make_invoice(world, buyerReference=None)
    handlers.handle_quote_pdf_generate(other)
    handlers.handle_invoice_pdf_generate(invoice_id)
    outside = write_file(str(tmp_path / 'fremd.pdf'), b'fremd')
    for path in (columns(world.db, other)['PDFPath'], columns(world.db, invoice_id)['PDFPath'], outside):
        run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', path, quote_id)
        handlers.handle_quote_pdf_generate(quote_id)
        assert os.path.isfile(path) and columns(world.db, quote_id)['PDFPath'] != path


# ── Eigenschaften der Datei ──────────────────────────────────────────────────────────────────────

def properties(data):
    info = PDFDocument(PDFParser(io.BytesIO(data))).info[0]
    return [decode_text(info[key]) for key in ('Title', 'Author', 'Subject')]


def test_quote_and_timesheet_name_themselves_in_their_properties(world):
    data, _path = handlers.handle_quote_pdf_generate(quote(world, '26A3 „Ä“'))
    assert properties(data) == ['Angebot 26A3 „Ä“', 'Eigene Firma GmbH', 'Angebot an Malermeister Pinsel']
    sheet, _path = generate_worktime_pdf(world.db, world.own, '2026-03-01', '2026-03-31', store=False)
    assert properties(sheet)[:2] == ['Stundenzettel Eigene Firma GmbH, März 2026', 'Eigene Firma GmbH']


def test_a_stored_timesheet_stands_whole_too(world, disk_full):
    data, path = generate_worktime_pdf(world.db, world.own, '2026-03-01', '2026-03-31')
    with open(path, 'rb') as f:
        assert f.read() == data
    disk_full()
    assert generate_worktime_pdf(world.db, world.own, '2026-03-01', '2026-03-31') == (None, None)
    with open(path, 'rb') as f:
        assert f.read() == data
    assert os.listdir(os.path.dirname(path)) == [os.path.basename(path)]
