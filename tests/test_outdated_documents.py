# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Ein gespeicherter Entwurf und seine abgelegten Dateien (``drop_outdated_documents`` in ``export/invoice_files.py``): Nach einer Änderung gibt es die alten
Dateien einer Rechnung nicht mehr, nach unverändertem Speichern bleiben sie; die eines Angebots bleiben immer. Alle Namen und Nummern sind erfundene Testwerte.
"""
import json
import os
import threading
import time

import pytest

import export.invoice_files as invoice_files
import export.pdf_invoice as pdf_invoice
import server.handlers as handlers
from export.invoice_files import (DOCUMENT_OUTDATED, DOCUMENT_REMOVED, document_state, drop_outdated_documents, stored_invoice_path)
from tests.invoice_world import build_world, columns, force_status, make_payload, run_sql, save, set_invoice_status
from tests.test_mixed_tax_mask import item, quote_payload

ROUTE = '04011000-1234512345-35'


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return build_world(tmp_db)


def payload(kind, world, doc_id=None, **over):
    """Was die Maske schickt – mit Leitweg-ID, damit bei der Rechnung auch eine XRechnung entsteht."""
    if kind == 'invoice':
        return make_payload(world, **({'invoiceId': doc_id} if doc_id else {}), **{'buyerReference': ROUTE, 'items': [item(1, 'Beratung', 100.0, 19)], **over})
    return quote_payload(world, **({'quoteId': doc_id} if doc_id else {}), **{'items': [item(1, 'Beratung', 100.0, 19)], **over})


def store(kind, world, doc_id=None, **over):
    data = payload(kind, world, doc_id, **over)
    answer = save(data) if kind == 'invoice' else json.loads(handlers.handle_quote_save(json.dumps(data).encode()))
    assert answer['success'] is True, answer
    return answer


def filed(kind, world, status='draft', **over):
    """Ein Beleg mit abgelegtem Dokument: ``(ID, Pfade)``."""
    doc_id = store(kind, world, **over)[f'{kind}_id']
    if status != 'draft':
        force_status(world.db, doc_id, status)
    (handlers.handle_invoice_pdf_generate if kind == 'invoice' else handlers.handle_quote_pdf_generate)(doc_id)
    row = columns(world.db, doc_id)
    paths = [path for path in (row['PDFPath'], row['XMLPath']) if path]
    assert len(paths) == (2 if kind == 'invoice' else 1) and all(map(os.path.isfile, paths))
    return doc_id, paths


@pytest.mark.parametrize('kind, status', [('invoice', 'draft'), ('invoice', 'finalized'), ('quote', 'draft')])
def test_saving_without_a_change_keeps_the_files(world, kind, status):
    doc_id, paths = filed(kind, world, status)

    answer = store(kind, world, doc_id)

    assert 'warning' not in answer and all(map(os.path.isfile, paths))
    assert columns(world.db, doc_id)['PDFPath'] == paths[0]


def changed(world, change):
    return {key: getattr(world, value) if value in ('cust2', 'bank2') else value for key, value in change.items()}


@pytest.mark.parametrize('change', [
    {'items': [item(1, 'Beratung', 200.0, 19)]}, {'items': [item(1, 'Beratung', 100.0, 19), item(2, 'Anfahrt', 0, 19)]}, {'paymentTerms': 'Danke'},
    {'deliveryDate': '2026-06-06'}, {'customerId': 'cust2'}, {'bankAccountId': 'bank2'}, {'showTax': False, 'taxRate': 0}], ids=range(7))
def test_saving_a_change_removes_the_files_of_the_old_state(world, change):
    doc_id, paths = filed('invoice', world)

    answer = store('invoice', world, doc_id, **changed(world, change))

    assert answer['warning'] == DOCUMENT_REMOVED and not any(map(os.path.exists, paths))
    row = columns(world.db, doc_id)
    assert row['PDFPath'] is None and row['XMLPath'] is None
    assert stored_invoice_path(world.db, doc_id, 'pdf')[0] is None                            # auch der Rückfall am Dateinamen findet nichts
    assert 'warning' not in store('invoice', world, doc_id)                                   # es liegt nichts mehr ab


def test_a_change_of_the_masterdata_counts_once_it_is_saved(world):
    doc_id, paths = filed('invoice', world)
    run_sql(world.db, "UPDATE ContactAddresses SET City = 'Neustadt' WHERE ContactID = ?", world.cust)
    assert all(map(os.path.isfile, paths))

    assert store('invoice', world, doc_id)['warning'] == DOCUMENT_REMOVED and not any(map(os.path.exists, paths))


def test_the_first_save_and_a_document_without_files_say_nothing(world):
    answer = store('invoice', world)
    assert 'warning' not in answer
    assert 'warning' not in store('invoice', world, answer['invoice_id'], paymentTerms='Danke')


@pytest.mark.parametrize('status', ['draft', 'sent', 'accepted', 'rejected'])
@pytest.mark.parametrize('change', [{'items': [item(1, 'Beratung', 200.0, 19)]}, {'introText': 'Hallo'}, {'validUntil': None}, {'customerId': 'cust2'}], ids=range(4))
def test_a_quote_keeps_its_file_and_the_answer_says_that_it_is_older(world, status, change):
    """Das PDF kann beim Kunden sein, und eine Fassung davon gibt es nicht."""
    doc_id, (path,) = filed('quote', world, status)
    with open(path, 'rb') as handle:
        before = handle.read()

    answer = store('quote', world, doc_id, status=status, **changed(world, change))

    assert answer['warning'] == DOCUMENT_OUTDATED and columns(world.db, doc_id)['PDFPath'] == path
    with open(path, 'rb') as handle:
        assert handle.read() == before


@pytest.mark.parametrize('stored', ['sent', 'accepted', 'rejected'])
def test_saving_a_quote_never_changes_its_status(world, stored):
    """Ein Fenster, das noch „Entwurf“ zeigt, macht aus einem versendeten Angebot keinen Entwurf."""
    doc_id = store('quote', world)['quote_id']
    force_status(world.db, doc_id, stored)

    store('quote', world, doc_id, status='draft', introText='Hallo')

    row = columns(world.db, doc_id)
    assert (row['Status'], row['IntroText']) == (stored, 'Hallo')


def in_thread(function, *args):
    """Eine zweite Anfrage zur selben Zeit."""
    thread = threading.Thread(target=function, args=args, daemon=True)
    thread.start()
    return thread


def test_a_document_of_the_old_state_does_not_survive_a_save_during_its_generation(world, monkeypatch):
    doc_id = store('invoice', world)['invoice_id']
    read, saved = threading.Event(), threading.Event()
    build = pdf_invoice.build_einvoice

    def slow(*args):                                                                          # die Rechnung ist gelesen, das PDF noch nicht geschrieben
        model = build(*args)
        read.set()
        saved.wait(30)
        time.sleep(0.3)
        return model

    def drop(db, before):
        saved.set()
        return drop_outdated_documents(db, before)

    monkeypatch.setattr(pdf_invoice, 'build_einvoice', slow)
    monkeypatch.setattr(invoice_files, 'drop_outdated_documents', drop)
    printing = in_thread(handlers.handle_invoice_pdf_generate, doc_id)
    assert read.wait(30)
    answer = store('invoice', world, doc_id, paymentTerms='Danke')
    printing.join(30)

    assert answer['warning'] == DOCUMENT_REMOVED and columns(world.db, doc_id)['PDFPath'] is None
    assert stored_invoice_path(world.db, doc_id, 'pdf')[0] is None


def test_an_invoice_that_is_sent_while_old_files_are_removed_keeps_its_new_document(world, monkeypatch):
    doc_id, (path, _) = filed('invoice', world)
    drop, sending, waited = invoice_files._drop_document, [], []

    def while_sending(*args, **kwargs):
        if not sending:
            sending.append(in_thread(set_invoice_status, doc_id, 'sent'))
            sending[0].join(0.5)
            waited.append(sending[0].is_alive())
        return drop(*args, **kwargs)

    monkeypatch.setattr(invoice_files, '_drop_document', while_sending)
    store('invoice', world, doc_id, paymentTerms='Danke')
    sending[0].join(30)

    row = columns(world.db, doc_id)
    assert waited == [True] and row['Status'] == 'sent'                                       # das Erzeugen kam erst nach dem Aufräumen dran
    assert row['PDFPath'] == path and os.path.isfile(path)


def test_a_file_whose_name_fits_two_invoices_stays(world):
    """``26R1/07`` und ``26R107`` ergeben denselben Dateinamen; der gespeicherte Pfad der ersten zeigt noch auf den Ordner vor einem Umzug."""
    other, (path, _) = filed('invoice', world, invoiceNumber='26R1/07')
    doc_id = store('invoice', world, invoiceNumber='26R107')['invoice_id']
    run_sql(world.db, 'UPDATE Invoices SET PDFPath = ?, XMLPath = NULL WHERE ID = ?', '/umgezogen/invoices/2026/' + os.path.basename(path), other)
    assert stored_invoice_path(world.db, other, 'pdf')[0] == path

    store('invoice', world, doc_id, invoiceNumber='26R107', paymentTerms='Danke')

    assert stored_invoice_path(world.db, other, 'pdf')[0] == path and os.path.isfile(path)


def test_an_invoice_that_was_sent_in_the_meantime_keeps_its_files(world):
    doc_id, paths = filed('invoice', world)
    before = document_state(world.db, doc_id)
    run_sql(world.db, "UPDATE Invoices SET Status = 'sent', PaymentTerms = 'Danke' WHERE ID = ?", doc_id)

    assert drop_outdated_documents(world.db, before) is None
    assert all(map(os.path.isfile, paths)) and columns(world.db, doc_id)['PDFPath'] == paths[0]


def test_only_the_files_of_this_document_go_never_those_a_path_was_bent_to(world, tmp_path):
    other, other_paths = filed('invoice', world, invoiceNumber='26R101')
    doc_id, (pdf, xml) = filed('invoice', world, invoiceNumber='26R102')
    outside = tmp_path / 'fremd.pdf'
    outside.write_bytes(b'%PDF-1.4 Testinhalt')
    for text, bent in (('Danke', other_paths[0]), ('Vielen Dank', str(outside))):
        run_sql(world.db, 'UPDATE Invoices SET PDFPath = ? WHERE ID = ?', bent, doc_id)

        store('invoice', world, doc_id, invoiceNumber='26R102', paymentTerms=text)

        assert os.path.isfile(bent) and stored_invoice_path(world.db, doc_id, 'pdf')[0] is None
        assert not os.path.exists(pdf) and not os.path.exists(xml)                            # die eigenen, am Dateinamen gefunden
    assert all(map(os.path.isfile, other_paths)) and columns(world.db, other)['PDFPath'] == other_paths[0]


def test_a_failure_while_cleaning_up_never_undoes_the_save(world, monkeypatch, capsys):
    doc_id, paths = filed('invoice', world)

    def broken(*args, **kwargs):
        raise OSError(f'kein Zugriff auf {paths[0]}')

    monkeypatch.setattr(invoice_files, 'remove_document_file', broken)
    answer = store('invoice', world, doc_id, paymentTerms='Danke')

    assert answer == {'success': True, 'invoice_id': doc_id, 'warning': DOCUMENT_OUTDATED}    # kein Pfad, kein Fehlertext
    assert columns(world.db, doc_id)['PaymentTerms'] == 'Danke' and paths[0] in capsys.readouterr().out
