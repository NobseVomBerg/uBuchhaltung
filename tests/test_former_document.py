# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Datei einer Rechnung, die es nicht mehr gibt, ist nie das Dokument der nächsten.

Wird eine ältere Sicherung zurückgespielt („überschreiben“), bleiben die Dokumente späterer Rechnungen liegen, und der Nummernkreis steht wieder davor: Die nächste Rechnung
an denselben Kunden trägt dieselbe Nummer, ihre Datei hieße genauso. Der Name allein sagt darum nicht, wem eine Datei gehört – was die Datenbank nicht zuordnet, wird weder
gezeigt noch überschrieben, verschoben oder gelöscht. Ausnahme: eine versendete Rechnung, die nicht die App versendet hat und zu der die Datenbank keine Datei nennt.

Alle Namen und Nummern sind erfundene Testwerte."""
import json
import os
import re
import urllib.parse

import pytest

import export.pdf_invoice
import server.handlers as handlers
import userctx
from export.invoice_files import DOCUMENT_REMOVED, generate_invoice_documents, stored_invoice_path
from tests import http_client
from tests.document_helpers import as_user, post_json, read_file, write_file
from tests.invoice_world import archived_versions, build_world, columns, make_invoice, make_payload, run_sql, save, save_open, set_invoice_status
from tests.test_document_files import LONG_NAME, call_customer, pages_text, quote, text_of

ROUTE = '04011000-1234512345-35'
STEM = '26R100 Malermeister Pinsel'
OLD = {'pdf': b'%PDF-1.4 ging an den Kunden', 'xml': b'<alt/>'}


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return build_world(tmp_db)


@pytest.fixture
def former(world):
    """PDF und XRechnung einer Rechnung 26R100, die die Datenbank nicht (mehr) kennt."""
    folder = os.path.join(userctx.user_data_dir(), 'invoices', '2026')
    return {kind: str(write_file(os.path.join(folder, f'{STEM}.{kind}'), data)) for kind, data in OLD.items()}


def untouched(former):
    return {kind: read_file(path) for kind, path in former.items()} == OLD


def offered(world, doc_id):
    return [stored_invoice_path(world.db, doc_id, kind)[0] for kind in ('pdf', 'xml')]


def names(world, doc_id):
    return [os.path.basename(path) if path else None for path in offered(world, doc_id)]


@pytest.mark.parametrize('status', ['draft', 'finalized'])
def test_a_new_invoice_does_not_show_it(world, former, status):
    doc_id = make_invoice(world, status)
    assert offered(world, doc_id) == [None, None]
    assert handlers.handle_invoice_document_download(doc_id, 'pdf', 'invoice')[2] == 'Kein PDF vorhanden.'


@pytest.mark.parametrize('reference', [None, ROUTE], ids=['nur-PDF', 'mit-XRechnung'])
def test_sending_makes_an_own_file_and_leaves_it_alone(world, former, reference):
    doc_id = make_invoice(world, buyerReference=reference)
    assert set_invoice_status(doc_id, 'sent')[0] == 200
    own = f'{STEM} (ID {doc_id})'
    assert names(world, doc_id) == [own + '.pdf', own + '.xml' if reference else None] and untouched(former)


def test_every_step_after_that_leaves_it_alone(world, former):
    """Neu erzeugen, ändern, versenden, zurückholen, berichtigen, löschen."""
    doc_id = make_invoice(world, buyerReference=ROUTE)
    for _ in range(2):
        generate_invoice_documents(world.db, doc_id)
    changed = save(make_payload(world, invoiceId=doc_id, invoiceNumber='26R100', orderNumber='neu', buyerReference=ROUTE))
    assert changed['warning'] == DOCUMENT_REMOVED and offered(world, doc_id) == [None, None] and untouched(former)

    set_invoice_status(doc_id, 'sent')
    assert set_invoice_status(doc_id, 'draft')[0] == 200
    assert sorted(re.sub(r' – versendet bis .*\.', '.', os.path.basename(row['RelPath'])) for row in archived_versions(world.db, doc_id)) == [
        f'{STEM} (ID {doc_id}).pdf', f'{STEM} (ID {doc_id}).xml']
    assert untouched(former)

    save(make_payload(world, invoiceId=doc_id, invoiceNumber='26R100', buyerReference=None))         # keine XRechnung mehr gewollt
    generate_invoice_documents(world.db, doc_id)
    assert names(world, doc_id) == [f'{STEM} (ID {doc_id}).pdf', None] and untouched(former)

    set_invoice_status(doc_id, 'sent')
    assert save_open(world, doc_id, paymentTerms='berichtigt')['success'] is True
    assert names(world, doc_id) == [f'{STEM} (ID {doc_id}).pdf', None] and untouched(former)
    assert len(archived_versions(world.db, doc_id)) == 3                             # die beiden vom Zurückholen und das PDF vor der Berichtigung


def test_a_former_file_under_a_very_long_name_stays_too(world):
    """Früher hieß eine Datei ungekürzt nach dem Kunden."""
    name = LONG_NAME[:240].strip()
    call_customer(world, name)
    doc_id = make_invoice(world)
    old = write_file(os.path.join(userctx.user_data_dir(), 'invoices', '2026', f'26R100 {name}.pdf'), OLD['pdf'])
    assert generate_invoice_documents(world.db, doc_id)['pdf_path'] != str(old) and read_file(old) == OLD['pdf']


def test_a_sent_invoice_whose_document_could_not_be_made_does_not_get_it_either(world, former, monkeypatch):
    """Die Platte ist voll: Die Rechnung ist versendet, ihr Dokument fehlt – was so heißt, ist nicht ihres. „PDF + E-Rechnung“ holt es nach."""
    doc_id = make_invoice(world, buyerReference=None)
    with monkeypatch.context() as full:
        def no_space(*args):
            raise OSError(28, 'No space left on device (Test)')
        full.setattr(export.pdf_invoice, 'write_document', no_space)
        assert set_invoice_status(doc_id, 'sent')[0] == 200
    assert columns(world.db, doc_id)['Status'] == 'sent' and offered(world, doc_id) == [None, None]
    assert os.path.basename(generate_invoice_documents(world.db, doc_id)['pdf_path']) == f'{STEM} (ID {doc_id}).pdf'
    set_invoice_status(doc_id, 'draft')
    assert len(archived_versions(world.db, doc_id)) == 1 and untouched(former)


def test_deleting_the_draft_leaves_it_alone(world, former):
    doc_id = make_invoice(world)
    assert handlers.handle_delete_invoice(world.db, doc_id) == (303, '/invoice')
    assert untouched(former)


@pytest.mark.parametrize('status', ['draft', 'sent', 'accepted'])
def test_a_quote_does_not_show_or_replace_it_either(world, status):
    first = quote(world, '26A9', 'Text des ersten Angebots')
    _, path = handlers.handle_quote_pdf_generate(first)
    world.db.delete_quote(first)
    before = read_file(path)
    second = quote(world, '26A9', 'Text des zweiten Angebots')
    world.db.set_quote_status(second, status)
    assert handlers.handle_invoice_document_download(second, 'pdf', 'quote')[2] == 'Kein PDF vorhanden – bitte zuerst erzeugen.'
    handlers.handle_quote_pdf_generate(second)
    text, name = text_of(world, second)
    assert 'Text des zweiten Angebots' in text and name == f'26A9 Malermeister Pinsel (ID {second}).pdf' and read_file(path) == before


# ── Mehrere fremde Dateien ───────────────────────────────────────────────────
def with_an_own_file(world, own, moved=None):
    """Eine Rechnung mit dem Dokument ``own``, daneben fremde unter den übrigen Namen, die sie haben könnte. ``moved``: Ihr gespeicherter Pfad stammt von einem früheren Ort."""
    doc_id = make_invoice(world, buyerReference=None)
    folder = os.path.join(userctx.user_data_dir(), 'invoices', '2026')
    names = [f'{STEM}.pdf', f'{STEM} (ID {doc_id}).pdf', f'{STEM} (ID {doc_id}, 2).pdf']
    paths = {name: str(write_file(os.path.join(folder, name), b'%PDF-1.4 fremd')) for name in names[:max(own + 1, 2)]}
    path = paths.pop(names[own])
    write_file(path, b'%PDF-1.4 eigen')
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', path if moved is None else moved + names[own], doc_id)
    return doc_id, path, paths.values()


FORMER_PLACES = pytest.mark.parametrize('moved', [None, '/frueher/invoices/2026/', 'C:\\Daten\\invoices\\2026\\'], ids=['hier', 'umgezogen', 'von-Windows'])


@FORMER_PLACES
@pytest.mark.parametrize('own', [0, 1, 2])
def test_the_stored_path_says_which_of_several_files_is_the_own_one(world, own, moved):
    """Dieselbe ältere Sicherung zweimal zurückgespielt: Dann ist auch der Name mit der ID vergeben. Der Pfad gilt, auch nach einem Umzug des Datenordners."""
    doc_id, path, others = with_an_own_file(world, own, moved)
    assert offered(world, doc_id) == [path, None]
    changed = save(make_payload(world, invoiceId=doc_id, invoiceNumber='26R100', orderNumber='neu', buyerReference=None))
    assert changed['warning'] == DOCUMENT_REMOVED and not os.path.exists(path) and offered(world, doc_id) == [None, None]
    assert [read_file(other) for other in others] == [b'%PDF-1.4 fremd'] * len(others)


@FORMER_PLACES
@pytest.mark.parametrize('own', [0, 1, 2])
def test_taking_the_invoice_back_archives_only_its_own_file(world, own, moved):
    doc_id, path, others = with_an_own_file(world, own, moved)
    run_sql(world.db, "UPDATE Invoices SET Status = 'sent', SentAt = '2026-03-01 08:00:00' WHERE ID = ?", doc_id)
    assert set_invoice_status(doc_id, 'draft')[0] == 200
    (version,) = archived_versions(world.db, doc_id)
    assert read_file(os.path.join(userctx.user_data_dir(), 'invoices', version['RelPath'])) == b'%PDF-1.4 eigen' and not os.path.exists(path)
    assert [read_file(other) for other in others] == [b'%PDF-1.4 fremd'] * len(others)


def test_an_xml_path_bent_to_the_own_pdf_still_finds_the_own_xml(world):
    """Der Pfad lässt sich per SQL verändern: Die XRechnung wird unter ihrem Namen neu geschrieben und beim Zurückholen mit abgelegt."""
    doc_id = make_invoice(world, buyerReference=ROUTE)
    made = generate_invoice_documents(world.db, doc_id)
    for _ in range(2):
        run_sql(world.db, 'UPDATE Invoices SET XMLPath = PDFPath WHERE ID = ?', doc_id)
        assert generate_invoice_documents(world.db, doc_id)['xml_path'] == made['xml_path']
    set_invoice_status(doc_id, 'sent')
    run_sql(world.db, 'UPDATE Invoices SET XMLPath = PDFPath WHERE ID = ?', doc_id)
    set_invoice_status(doc_id, 'draft')
    assert [row['Kind'] for row in archived_versions(world.db, doc_id)] == ['pdf', 'xml'] and not os.path.exists(made['xml_path'])


STEPS = {'zeigen': lambda world, doc_id: None,
         'aendern': lambda world, doc_id: save(make_payload(world, invoiceId=doc_id, invoiceNumber='26R100', orderNumber='neu')),
         'erzeugen': lambda world, doc_id: generate_invoice_documents(world.db, doc_id),
         'versenden-und-zurueckholen': lambda world, doc_id: [set_invoice_status(doc_id, status) for status in ('sent', 'draft')],
         'loeschen': lambda world, doc_id: handlers.handle_delete_invoice(world.db, doc_id)}


@pytest.mark.parametrize('step', STEPS)
def test_a_file_that_could_be_another_invoices_is_left_alone(world, step):
    """„26R1/00“ und „26R100“ ergeben denselben Namen, der Datenordner ist umgezogen, und die eigene Datei fehlt: Was da liegt, ist die der anderen."""
    first, second = make_invoice(world, number='26R1/00'), make_invoice(world, number='26R100')
    path = str(write_file(os.path.join(userctx.user_data_dir(), 'invoices', '2026', f'{STEM}.pdf'), OLD['pdf']))
    for doc_id, name in ((first, f'{STEM}.pdf'), (second, f'{STEM} (ID {second}).pdf')):
        run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', '/frueher/invoices/2026/' + name, doc_id)
    assert offered(world, second)[0] is None
    STEPS[step](world, second)
    assert read_file(path) == OLD['pdf'] and offered(world, first)[0] == path


def test_the_same_name_in_another_year_leaves_no_doubt(world):
    """Die Rechnungen liegen nach Jahren getrennt."""
    make_invoice(world, number='26R1/00', invoiceDate='2025-06-07', deliveryDate='2025-06-05', dueDate='2025-06-21')
    second = make_invoice(world, number='26R100')
    path = str(write_file(os.path.join(userctx.user_data_dir(), 'invoices', '2026', f'{STEM}.pdf'), OLD['pdf']))
    run_sql(world.db, "UPDATE Invoices SET PDFPath = '/umgezogen/alter Name.pdf' WHERE ID = ?", second)
    assert offered(world, second)[0] == path


def test_a_quote_does_not_take_the_file_of_another_one_after_a_move(world):
    """„26A/9“ und „26A9“ ergeben denselben Namen; das Jahr steht bei einem Angebot nicht im Datensatz."""
    first, second = quote(world, '26A/9'), quote(world, '26A9')
    path = str(write_file(os.path.join(userctx.user_data_dir(), 'quotes', '2025', '26A9 Malermeister Pinsel.pdf'), OLD['pdf']))
    for doc_id, name in ((first, '2025/26A9 Malermeister Pinsel.pdf'), (second, f'2026/26A9 Malermeister Pinsel (ID {second}).pdf')):
        run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', '/frueher/quotes/' + name, doc_id)
    assert offered(world, first)[0] == path and offered(world, second)[0] is None


def test_a_renamed_invoice_takes_its_former_file_along_after_a_move(world, former):
    doc_id = make_invoice(world, buyerReference=ROUTE)
    run_sql(world.db, "UPDATE Invoices SET PDFPath = ?, XMLPath = ?, BuyerCompany = 'Bau AG' WHERE ID = ?",
            f'/frueher/invoices/2026/{STEM}.pdf', f'/frueher/invoices/2026/{STEM}.xml', doc_id)
    generate_invoice_documents(world.db, doc_id)
    assert names(world, doc_id) == ['26R100 Bau AG.pdf', '26R100 Bau AG.xml'] and not any(os.path.exists(path) for path in former.values())


def test_when_the_own_file_is_gone_a_similar_name_does_not_replace_it(world):
    """Der gespeicherte Pfad stimmt, die Datei hat jemand gelöscht."""
    doc_id, path, others = with_an_own_file(world, 0)
    os.remove(path)
    assert offered(world, doc_id) == [None, None]
    save(make_payload(world, invoiceId=doc_id, invoiceNumber='26R100', orderNumber='neu', buyerReference=None))
    assert [read_file(other) for other in others] == [b'%PDF-1.4 fremd']


# ── Was weiter am Namen erkannt wird ─────────────────────────────────────────
def test_a_sent_invoice_without_any_stored_path_keeps_its_files(world, former):
    """Ein Import oder ein Bestand, dessen Datenbank keine Pfade nennt."""
    doc_id = make_invoice(world)
    run_sql(world.db, "UPDATE Invoices SET Status = 'paid' WHERE ID = ?", doc_id)
    assert offered(world, doc_id) == [former['pdf'], former['xml']]


@pytest.mark.parametrize('pdf, found', [(STEM + '.pdf', True), (STEM + ' (ID 9).pdf', False)])
def test_the_xrechnung_beside_the_known_pdf_counts_when_both_have_the_same_name(world, former, pdf, found):
    doc_id = make_invoice(world)
    path = str(write_file(os.path.join(os.path.dirname(former['pdf']), pdf), b'%PDF-1.4 bekannt'))
    run_sql(world.db, "UPDATE Invoices SET Status = 'sent', PDFPath = ? WHERE ID = ?", path, doc_id)
    assert offered(world, doc_id) == [path, former['xml'] if found else None]


def test_after_a_move_of_the_data_folder_a_draft_finds_and_replaces_its_own_file(world, former):
    doc_id = make_invoice(world, buyerReference=ROUTE)
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ?, XMLPath = ? WHERE ID = ?', f'/frueher/{STEM}.pdf', f'/frueher/{STEM}.xml', doc_id)
    assert offered(world, doc_id) == [former['pdf'], former['xml']]
    generate_invoice_documents(world.db, doc_id)
    assert offered(world, doc_id) == [former['pdf'], former['xml']] and read_file(former['pdf']) != OLD['pdf']


def test_a_name_that_changes_only_its_case_stays_one_file(world, monkeypatch):
    """Windows und macOS trennen „Pinsel“ und „PINSEL“ nicht: Dort gibt es die Datei unter dem neuen Namen schon – es ist die eigene."""
    doc_id = make_invoice(world)
    path = generate_invoice_documents(world.db, doc_id)['pdf_path']
    respelled = os.path.join(os.path.dirname(path), '26R100 Malermeister PINSEL.pdf')
    os.link(path, respelled)
    run_sql(world.db, "UPDATE Invoices SET BuyerCompany = 'Malermeister PINSEL' WHERE ID = ?", doc_id)
    assert generate_invoice_documents(world.db, doc_id)['pdf_path'] == respelled


# ── Der ganze Weg ────────────────────────────────────────────────────────────
@pytest.mark.parametrize('scope', ['all', 'db'])
def test_the_whole_way_through_an_older_backup(auto_login, server_port, scope):
    csrf = auto_login.csrf
    with as_user():
        world = build_world(auto_login.db)

    def location(path, **form):
        return urllib.parse.parse_qs(urllib.parse.urlsplit(http_client.post(server_port, path, form=form, csrf=csrf).headers['Location']).query)

    def send_invoice(**fields):
        doc_id = json.loads(post_json(server_port, '/invoice/save', make_payload(world, invoiceNumber='26R100', **fields), csrf).body)['invoice_id']
        before = http_client.get(server_port, f'/invoice/pdf_download?id={doc_id}').status
        assert json.loads(post_json(server_port, '/invoice/status', {'invoice_id': doc_id, 'status': 'sent'}, csrf).body)['success'] is True
        with as_user():
            return doc_id, before, offered(world, doc_id)

    archive = location('/backup/create', scope=scope)['file'][0]
    first, _, paths = send_invoice(buyerReference=ROUTE)
    sent = {path: read_file(path) for path in paths}
    assert [os.path.basename(path) for path in sent] == [STEM + '.pdf', STEM + '.xml']
    assert location('/backup/restore', archive=archive, mode='overwrite')['restore'] == ['ok']

    other = [{'position': 1, 'quantity': 1, 'unit': 'C62', 'description': 'Etwas anderes', 'unitPrice': 9.0, 'taxRate': 19}]
    second, before, (pdf, xml) = send_invoice(buyerReference=None, items=other)
    assert second == first and before == 404                                             # dieselbe ID, dieselbe Nummer, derselbe Kunde – und kein altes PDF
    assert 'Etwas anderes' in pages_text(http_client.get(server_port, f'/invoice/pdf_download?id={second}').body)
    assert pdf not in sent and xml is None and {path: read_file(path) for path in sent} == sent
