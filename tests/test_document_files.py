# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Abgelegte Dokumente: nie eine halbe Datei, nie die eines anderen Belegs.

* ``write_document`` schreibt neben das Dokument und tauscht dann: Ist die Platte voll, bleibt das bisherige – eine halbe Datei gälte als Dokument der Rechnung.
* Zwei Angebote, deren Nummern zum selben Dateinamen werden, haben zwei Dateien; heißt ein Angebot inzwischen anders, geht seine frühere Datei.
* Ein sehr langer Kundenname wird im Dateinamen gekürzt: Er hält weder das Versenden noch das Berichtigen oder Zurückholen auf.
* Ein gelöschter Beleg nimmt seine Dateien mit (``delete_document``), auch ein Angebot – nie die eines anderen.
* Angebot und Stundenzettel nennen sich in den Eigenschaften der Datei (Titel im Reiter des Betrachters).

Alle Namen und Nummern sind erfundene Testwerte."""
import builtins
import datetime
import io
import json
import os
import subprocess
import threading

import pytest
from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfparser import PDFParser
from pdfminer.utils import decode_text

import server.handlers as handlers
import userctx
from export import pdf_invoice, pdf_quote
from export.invoice_files import drop_stale_file, generate_invoice_documents, invoice_dir, invoice_file_stem, stored_invoice_document, stored_invoice_path, write_document
from export.pdf_worktime import generate_worktime_pdf
from server.pages_quote import DELETE_QUOTE_QUESTION, PageQuote
from tests.document_helpers import write_file
from tests.dom_helpers import calls, script_file
from tests.invoice_world import archived_versions, build_world, columns, make_invoice, make_payload, run_sql, save, save_open, set_invoice_status
from tests.page_js import NODE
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
    run_sql(world.db, "UPDATE Invoices SET PDFPath = '/umgezogen/A1.pdf' WHERE ID = ?", second)
    assert 'Text des zweiten Angebots' in text_of(world, second)[0]
    world.db.delete_quote(first)                                                                # seine Datei bleibt liegen, gehört aber niemandem mehr
    assert 'Text des zweiten Angebots' in text_of(world, second)[0]


def test_without_a_usable_path_the_file_of_the_latest_year_counts(world):
    """Der Datensatz kennt das Jahr der Erzeugung nicht: Liegt das Angebot in mehreren Jahresordnern, ist das neueste Dokument seines."""
    quote_id = quote(world, '26A6')
    handlers.handle_quote_pdf_generate(quote_id)
    path = columns(world.db, quote_id)['PDFPath']
    for year in ('2023', '2021', '2022'):
        write_file(os.path.join(os.path.dirname(os.path.dirname(path)), year, os.path.basename(path)), f'aus {year}'.encode())
    os.remove(path)
    run_sql(world.db, "UPDATE Invoices SET PDFPath = '/umgezogen/26A6.pdf' WHERE ID = ?", quote_id)
    assert stored_invoice_document(world.db, quote_id)[0] == b'aus 2023'
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', '/umgezogen/quotes/2021/' + os.path.basename(path), quote_id)
    assert stored_invoice_document(world.db, quote_id)[0] == b'aus 2021'                       # der gespeicherte Pfad nennt das Jahr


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
        os.remove(path)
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


# ── sehr lange Namen ─────────────────────────────────────────────────────────

LONG_NAME = ('Zweckverband ' + 'Abfall und Wasser ' * 30).strip()


def call_customer(world, name):
    run_sql(world.db, 'UPDATE Contacts SET DisplayName = ? WHERE ID = ?', name, world.cust)
    run_sql(world.db, 'UPDATE CompanyDetails SET CompanyName = ? WHERE ContactID = ?', name, world.cust)


def document_names():
    """Alle Dateien im Dokumentordner der Rechnungen, nur ihre Namen."""
    return sorted(name for _folder, _dirs, names in os.walk(os.path.dirname(invoice_dir())) for name in names)


@pytest.mark.parametrize('name', [LONG_NAME[:215], LONG_NAME, 'Straßenmeisterei Überlingen ' * 12, '建設' * 120, '🏗' * 120], ids=['215 Zeichen', '552 Zeichen', 'Umlaute', '3 Bytes', '4 Bytes'])
def test_a_very_long_customer_name_stops_neither_sending_nor_correcting_nor_taking_back(world, name):
    call_customer(world, name.strip())
    doc_id = make_invoice(world, buyerReference=ROUTE)
    code, answer = set_invoice_status(doc_id, 'sent')
    assert code == 200 and 'nicht erstellt' not in str(answer.get('warning'))
    row = columns(world.db, doc_id)
    assert os.path.isfile(row['PDFPath']) and os.path.isfile(row['XMLPath'])
    corrected = save_open(world, doc_id, paymentTerms='sofort')
    assert corrected['success'] is True and corrected['documentVersion'] == 2
    assert set_invoice_status(doc_id, 'draft')[0] == 200
    assert [(r['Version'], r['Kind'], r['Reason']) for r in archived_versions(world.db, doc_id)] == [
        (1, 'pdf', 'corrected'), (1, 'xml', 'corrected'), (2, 'pdf', 'reopened'), (2, 'xml', 'reopened')]
    names = document_names()
    assert len(names) == 4 and all(n.startswith('26R100 ' + name[:8]) and ' – versendet bis ' in n and len(n.encode()) <= 200 for n in names), names


def test_the_name_of_a_document_is_cut_behind_the_number_and_never_in_a_character(world):
    def stem(number, customer):
        row = [None] * 60
        row[1], row[14], row[15] = number, customer, customer
        return invoice_file_stem(row)
    assert stem('26R100', 'Malermeister Pinsel') == '26R100 Malermeister Pinsel'
    whole = 'Zweckverband Abfall und Wasser Landkreis Musterstadt, Körperschaft des öffentlichen Rechts, Rathaus'
    assert stem('26R100', whole) == f'26R100 {whole}'                              # 108 Bytes: Hier ist noch nichts zu kürzen
    assert stem('26R100', LONG_NAME) == '26R100 ' + LONG_NAME[:113].rstrip()
    assert stem('26R100', 'x' * 112 + 'ü') == '26R100 ' + 'x' * 112                 # für das „ü“ bliebe ein Byte
    assert stem('26R100', 'x' * 112 + ' y') == '26R100 ' + 'x' * 112                # kein Leerzeichen vor der Endung
    assert stem('9' * 300, 'Malermeister Pinsel') == '9' * 60 + ' Malermeister Pinsel'
    assert len(stem('ü' * 300, 'ü' * 300).encode()) <= 120


def test_a_document_filed_under_the_whole_long_name_is_still_found_and_moves_along(world):
    """Ein Bestand hat die Datei unter dem ungekürzten Namen: Sie bleibt das Dokument der Rechnung, auch ohne gespeicherten Pfad, und lässt sich zurückholen."""
    name = LONG_NAME[:240].strip()
    call_customer(world, name)
    doc_id = make_invoice(world)
    path = write_file(os.path.join(invoice_dir(world.db.get_invoice_by_id(doc_id)), f'26R100 {name}.pdf'), b'%PDF-1.4 so ging sie zum Kunden')
    run_sql(world.db, "UPDATE Invoices SET Status = 'sent' WHERE ID = ?", doc_id)
    assert stored_invoice_path(world.db, doc_id)[0] == str(path)
    assert set_invoice_status(doc_id, 'draft')[0] == 200
    (filed,) = document_names()
    assert filed.startswith('26R100 Zweckverband Abfall') and ' – versendet bis ' in filed and not os.path.exists(path)


@pytest.mark.parametrize('stored', ['gespeichert', 'veraltet'])
def test_a_draft_filed_under_the_whole_long_name_has_one_document_after_making_it_again(world, stored):
    """Auch wenn der gespeicherte Pfad ins Leere zeigt (der Datenordner ist umgezogen): Bliebe die alte Datei liegen, wäre sie nach der nächsten Änderung
    wieder das Dokument der Rechnung."""
    name = LONG_NAME[:240].strip()
    call_customer(world, name)
    doc_id = make_invoice(world, buyerReference=ROUTE)
    folder = invoice_dir(world.db.get_invoice_by_id(doc_id))
    old = [write_file(os.path.join(folder, f'26R100 {name}.{kind}'), b'alt') for kind in ('pdf', 'xml')]
    paths = {'gespeichert': [str(path) for path in old], 'veraltet': ['/frueher/26R100.pdf', '/frueher/26R100.xml']}[stored]
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ?, XMLPath = ? WHERE ID = ?', *paths, doc_id)
    made = generate_invoice_documents(world.db, doc_id)
    assert document_names() == sorted([made['pdf_filename'], made['xml_filename']]) and not any(os.path.exists(path) for path in old)
    changed = save(make_payload(world, invoiceId=doc_id, invoiceNumber='26R100', orderNumber='neu', buyerReference=ROUTE))
    assert changed.get('documentRemoved') is True and document_names() == []


def test_the_long_named_file_of_another_invoice_stays(world):
    """„26R1/00“ und „26R100“ ergeben denselben Namen: Zeigt der Pfad der ersten ins Leere, sagt der Name allein nicht, wem die Datei gehört."""
    name = LONG_NAME[:200].strip()
    call_customer(world, name)
    first = make_invoice(world, number='26R1/00')
    path = write_file(os.path.join(invoice_dir(world.db.get_invoice_by_id(first)), f'26R100 {name}.pdf'), b'%PDF-1.4 der ersten')
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', '/frueher/invoices/2026/' + os.path.basename(path), first)
    second = make_invoice(world, number='26R100')
    own = write_file(os.path.join(os.path.dirname(path), f'26R100 {name} (ID {second}).pdf'), b'%PDF-1.4 der zweiten, alt')
    run_sql(world.db, "UPDATE Invoices SET PDFPath = '/frueher/26R100 zwei.pdf' WHERE ID = ?", second)
    made = generate_invoice_documents(world.db, second)['pdf_path']
    assert os.path.exists(path) and stored_invoice_document(world.db, first)[0] == b'%PDF-1.4 der ersten'
    assert made not in (str(path), str(own)) and not os.path.exists(own)          # mit ihrer ID im Namen gehört die Datei sicher ihr


def test_the_long_named_file_of_another_invoice_stays_when_only_the_whole_names_agree(world):
    """Zwei sehr lange Nummern: Gekürzt heißen die Dateien verschieden, ungekürzt gleich."""
    call_customer(world, 'Los')
    first = make_invoice(world, number='N' * 70 + ' Kurt')
    path = write_file(os.path.join(invoice_dir(world.db.get_invoice_by_id(first)), 'N' * 70 + ' Kurt Los.pdf'), b'%PDF-1.4 der ersten')
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', '/frueher/invoices/2026/' + os.path.basename(path), first)
    call_customer(world, 'Kurt Los')
    second = make_invoice(world, number='N' * 70)
    run_sql(world.db, "UPDATE Invoices SET PDFPath = '/frueher/N Kurt Los zwei.pdf' WHERE ID = ?", second)
    assert generate_invoice_documents(world.db, second)['pdf_path'] != str(path)
    assert os.path.exists(path) and stored_invoice_document(world.db, first)[0] == b'%PDF-1.4 der ersten'


# ── Löschen ──────────────────────────────────────────────────────────────────────────────────────

def filed_quote(world, number):
    quote_id = quote(world, number)
    handlers.handle_quote_pdf_generate(quote_id)
    return quote_id, columns(world.db, quote_id)['PDFPath']


@pytest.mark.parametrize('status', ['draft', 'sent', 'accepted', 'rejected', 'converted'])
def test_a_deleted_quote_takes_its_file_along(world, status):
    (quote_id, path), (_other, kept) = filed_quote(world, '26A1'), filed_quote(world, '26A2')
    run_sql(world.db, 'UPDATE Invoices SET Status = ? WHERE ID = ?', status, quote_id)
    assert os.path.isfile(path)
    assert handlers.handle_delete_quote(world.db, quote_id) == (303, '/quote')
    assert world.db.get_document(quote_id, 'quote') is None and os.listdir(os.path.dirname(path)) == [os.path.basename(kept)]


def test_a_deleted_quote_takes_its_file_along_after_the_data_folder_has_moved(world):
    quote_id, path = filed_quote(world, '26A1')
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', '/frueher/quotes/' + '/'.join(path.split(os.sep)[-2:]), quote_id)
    handlers.handle_delete_quote(world.db, quote_id)
    assert not os.path.exists(path)


@pytest.mark.parametrize('stored', ['nichts', 'fremder Beleg', 'außerhalb'])
def test_a_deleted_quote_leaves_every_file_that_is_not_its_own(world, tmp_path, stored):
    """Ohne gespeicherten Pfad sagt der Name allein nicht, wem eine Datei gehört; per SQL lässt sich der Pfad auf eine fremde biegen."""
    (quote_id, named), (_other, others) = filed_quote(world, '26A1'), filed_quote(world, '26A2')
    outside = str(write_file(tmp_path / 'draussen.pdf', b'%PDF-1.4 fremd'))
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', {'nichts': None, 'fremder Beleg': others, 'außerhalb': outside}[stored], quote_id)
    handlers.handle_delete_quote(world.db, quote_id)
    assert world.db.get_document(quote_id, 'quote') is None and os.path.isfile(others) and os.path.isfile(outside)
    assert os.path.isfile(named) is (stored != 'außerhalb')                                       # dort gilt die Datei im eigenen Ordner als seine, wie nach einem Umzug


def test_a_deleted_quote_leaves_the_file_of_a_renumbered_one_after_a_move(world):
    """Das erste 26A1 heißt inzwischen 26A5, sein PDF noch wie früher; dem neuen 26A1 fehlt seines. Sind nach einem Umzug beide Pfade veraltet, sagt nur noch der Name im gespeicherten
    Pfad, wem die Datei gehört."""
    first, path = filed_quote(world, '26A1')
    quote(world, '26A5', quoteId=first)
    second, missing = filed_quote(world, '26A1')
    os.remove(missing)
    for doc_id, stored in ((first, path), (second, missing)):
        run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', '/frueher/quotes/' + '/'.join(stored.split(os.sep)[-2:]), doc_id)
    assert stored_invoice_path(world.db, second)[0] is None and stored_invoice_path(world.db, first)[0] == path
    handlers.handle_delete_quote(world.db, second)
    assert world.db.get_document(second, 'quote') is None and stored_invoice_path(world.db, first)[0] == path


def test_a_quote_that_cannot_be_deleted_keeps_its_file(world, monkeypatch):
    quote_id, path = filed_quote(world, '26A1')

    def locked(_quote_id):
        raise RuntimeError('database is locked (Test)')
    monkeypatch.setattr(world.db, 'delete_quote', locked)
    with pytest.raises(RuntimeError):
        handlers.handle_delete_quote(world.db, quote_id)
    assert os.path.isfile(path) and columns(world.db, quote_id)['PDFPath'] == path


@pytest.mark.parametrize('kind', ['quote', 'invoice'])
def test_a_document_is_not_deleted_while_its_file_is_made(world, monkeypatch, kind):
    """Sonst legte das Erzeugen eine Datei zu einem Beleg ab, den es nicht mehr gibt."""
    if kind == 'quote':
        doc_id, module, make, delete = quote(world, '26A1'), pdf_quote, handlers.handle_quote_pdf_generate, handlers.handle_delete_quote
    else:
        doc_id, module, make, delete = make_invoice(world), pdf_invoice, handlers.handle_invoice_pdf_generate, handlers.handle_delete_invoice
    printed, go_on = threading.Event(), threading.Event()

    def slowly(path, content):
        printed.set()
        go_on.wait(30)
        write_document(path, content)
    monkeypatch.setattr(module, 'write_document', slowly)
    making = threading.Thread(target=make, args=(doc_id,), daemon=True)
    deleting = threading.Thread(target=delete, args=(world.db, doc_id), daemon=True)
    making.start()
    assert printed.wait(30)
    deleting.start()
    deleting.join(0.3)
    waited = deleting.is_alive()
    go_on.set()
    making.join(30)
    deleting.join(30)
    left = [name for folder in ('quotes', 'invoices') for _root, _folders, names in os.walk(os.path.join(userctx.user_data_dir(), folder)) for name in names]
    assert waited and world.db.get_document(doc_id, kind) is None and left == []


def test_the_question_names_the_file_in_the_list_and_in_the_mask(world):
    quote_id = quote(world, '26A1')
    page = PageQuote(world.db, quote_id=quote_id)
    assert 'PDF-Datei wird mit gelöscht' in DELETE_QUOTE_QUESTION
    assert f"deleteQuote({quote_id})" in calls(page) and f"appConfirmPost('/quote/delete?id={quote_id}', '{DELETE_QUOTE_QUESTION}')" in calls(page)
    data = page.split('id="quotes_data">')[1].split('</script>')[0]
    assert json.loads(data) == {'deleteQuestion': DELETE_QUOTE_QUESTION}
    if NODE is None:
        pytest.skip('Node.js nicht gefunden')
    program = (f'const document = {{getElementById: () => ({{textContent: {json.dumps(data)}}})}}, appConfirmPost = (...asked) => console.log(JSON.stringify(asked));\n'
               f'{script_file("quotes")}\ndeleteQuote(7);')
    done = subprocess.run([NODE, '-e', program], capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert json.loads(done.stdout) == ['/quote/delete?id=7', DELETE_QUOTE_QUESTION], done.stderr[-500:]
