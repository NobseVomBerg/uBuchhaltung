# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Upload eines echten Kontoauszugs (``POST /upload_receipts``) liefert Wert für Wert dieselbe Vorschau und legt dieselbe Datei ab – gleich, ob die PDF
im Serverprozess oder im Kindprozess gelesen wird (``document_parser.parse_document_isolated``).

Die Erwartungen stehen als Literale da: Sie gelten für das Lesen im Serverprozess und im Kindprozess gleichermaßen (beide Stände liefern genau sie) und ändern sich
nur, wenn sich das Lesen oder die Vorschau selbst ändern. Festgehalten sind die Antwort (``files``, ``other_files``), die Vorschau in ``pending_imports/<Kennung>.json``
(ohne Kennung und Zeit) und der Platz der Datei (``Belege/<Jahr>/Konten/<Bank>/``); danach ist die Zwischenablage leer.

Namen, Beträge und Daten sind erfundene Testwerte; die IBAN ist die erlaubte Test-IBAN.
"""
import json
import os
import re

import pytest

from server.upload_handler import PDF_SENTENCES
from tests.test_backup_download import admin_dir
from tests.test_statement_import_guards import (A_BOOKING, B_BOOKING, CLOSING_LINE, FOOT, OPENING_LINE, OWN_IBAN, head, make_pdf,
                                                one_page)
from tests.test_upload_feedback import upload

PENDING = 'pending_imports'


@pytest.fixture
def giro(auto_login):
    """Das Konto zur IBAN der Auszüge in der Datenbank des Servers; ``giro.id`` ist seine ID."""
    auto_login.db.insert_account('Giro', 'Owner', OWN_IBAN, 'TESTDEFF', 'Testbank', skr_account=1800)
    auto_login.id = next(row[0] for row in auto_login.db.fetch_accounts() if row[3] == OWN_IBAN)
    return auto_login


def card(account_id, **overrides):
    """Die Karte der Vorschau eines Auszugs: die Felder, die sich nie ändern, dazu ``overrides``."""
    base = {'file_index': 0, 'currency': None, 'account_id': account_id, 'account_name': 'Giro', 'selectable': False, 'dup_count': 0,
            'dup_upload_count': 0, 'dup_upload_differs_count': 0, 'problems': [], 'iban': OWN_IBAN, 'bank_code': 'VBR'}
    base.update(overrides)
    return base


def row(index, date, recipient, reference, amount, **overrides):
    base = {'index': index, 'importable': True, 'date': date, 'recipient': recipient, 'reference': reference, 'amount': amount,
            'foreign_iban': '', 'dup': False, 'dup_source': None, 'text_differs': False, 'ref_differs': False, 'forceable': False,
            'warn': []}
    base.update(overrides)
    return base


def pending_of(data):
    """Die Vorschau in ``pending_imports/``, ohne Kennung und Zeit (beide ändern sich bei jedem Upload)."""
    with open(os.path.join(admin_dir(), PENDING, data['import_id'] + '.json'), encoding='utf-8') as handle:
        stored = json.load(handle)
    assert len(stored.pop('import_id')) == 32 and stored.pop('parsed_at')
    return stored


def files_below(root):
    return sorted(os.path.relpath(os.path.join(folder, name), root).replace(os.sep, '/')
                  for folder, _dirs, names in os.walk(root) for name in names)


def test_a_clean_statement_gives_this_preview_and_is_filed_in_its_place(server_port, giro):
    pdf = make_pdf(one_page(OPENING_LINE, *A_BOOKING, *B_BOOKING, CLOSING_LINE))
    response = upload(server_port, giro, ('auszug_januar.pdf', pdf))
    assert response.status == 200
    data = json.loads(response.text)
    assert len(data['import_id']) == 32 and data['other_files'] == []
    assert data['files'] == [card(giro.id, filename='auszug_januar.pdf', document_date='2025-01-03 00:00:00', total=2, new_count=2, status='ok',
                                  warnings=[], transactions=[
        row(0, '2024-12-30', 'Musterhaendler GmbH', 'Rechnung 4711', -120.5),
        row(1, '2025-01-02', 'Beispiel Kunde GmbH', 'Zahlung Rechnung 12', 300.0)])]
    assert pending_of(data) == {'original_filename': 'combined_1_files', 'files': [{
        'filename': 'auszug_januar.pdf', 'bank_code': 'VBR', 'iban': OWN_IBAN, 'document_date': '2025-01-03 00:00:00', 'currency': None, 'warnings': [],
        'transactions': [
            {'date': '2024-12-30', 'amount': -120.5, 'recipient': 'Musterhaendler GmbH', 'reference': 'Rechnung 4711', 'foreign_iban': '', 'warnings': []},
            {'date': '2025-01-02', 'amount': 300.0, 'recipient': 'Beispiel Kunde GmbH', 'reference': 'Zahlung Rechnung 12', 'foreign_iban': '',
             'warnings': []}]}]}
    placed = os.path.join(admin_dir(), 'Belege', '2025', 'Konten', 'VBR', 'auszug_januar.pdf')
    with open(placed, 'rb') as handle:
        assert handle.read() == pdf                                                     # die hochgeladene Datei, Byte für Byte
    assert files_below(os.path.join(admin_dir(), 'Belege')) == ['2025/Konten/VBR/auszug_januar.pdf']
    assert not os.path.exists(os.path.join(admin_dir(), 'Documents')) or os.listdir(os.path.join(admin_dir(), 'Documents')) == []
    staging = os.path.join(admin_dir(), 'upload_tmp', 'statements')
    assert not os.path.isdir(staging) or os.listdir(staging) == []


def test_a_statement_over_two_pages_with_a_wrong_closing_balance_gives_this_preview(server_port, giro):
    page1 = head() + [OPENING_LINE, *A_BOOKING[:1]] + FOOT
    page2 = head() + [*A_BOOKING[1:], *B_BOOKING, CLOSING_LINE.replace('1.179,50', '1.179,51')] + FOOT
    pdf = make_pdf([page1, page2])
    data = json.loads(upload(server_port, giro, ('auszug_mit_abweichung.pdf', pdf)).text)
    assert data['other_files'] == []
    assert data['files'] == [card(giro.id, filename='auszug_mit_abweichung.pdf', document_date='2025-01-03 00:00:00', total=2, new_count=2,
                                  status='warn', warnings=['balance'], transactions=[
        row(0, '2024-12-30', 'Musterhaendler GmbH', 'Rechnung 4711', -120.5),
        row(1, '2025-01-02', 'Beispiel Kunde GmbH', 'Zahlung Rechnung 12', 300.0)])]
    stored = pending_of(data)['files'][0]
    assert stored['warnings'] == ['balance'] and [t['date'] for t in stored['transactions']] == ['2024-12-30', '2025-01-02']
    assert files_below(os.path.join(admin_dir(), 'Belege')) == ['2025/Konten/VBR/auszug_mit_abweichung.pdf']


def test_a_pdf_that_is_no_statement_is_filed_in_documents_and_gives_no_preview(server_port, giro):
    pdf = make_pdf([['Mietvertrag', 'ueber Raeume im Erdgeschoss', 'Seite 1']])
    data = json.loads(upload(server_port, giro, ('vertrag.pdf', pdf)).text)
    assert data == {'import_id': None, 'files': [], 'other_files': [{'filename': 'vertrag.pdf', 'status': 'organized', 'path': 'vertrag.pdf'}]}
    with open(os.path.join(admin_dir(), 'Documents', 'vertrag.pdf'), 'rb') as handle:
        assert handle.read() == pdf
    assert not os.path.exists(os.path.join(admin_dir(), PENDING))


def test_a_statement_without_transactions_is_filed_with_its_bank_and_reported_as_a_warning(server_port, giro):
    pdf = make_pdf(one_page(OPENING_LINE, CLOSING_LINE))
    data = json.loads(upload(server_port, giro, ('leer.pdf', pdf)).text)
    assert data['import_id'] is None and data['files'] == []
    assert data['other_files'] == [{'filename': 'leer.pdf', 'status': 'warning', 'error': 'Kontoauszug erkannt, aber keine Umsätze gelesen.',
                                    'path': os.path.join('..', 'Belege', '2025', 'Konten', 'VBR', 'leer.pdf')}]
    assert files_below(os.path.join(admin_dir(), 'Belege')) == ['2025/Konten/VBR/leer.pdf']


# ── Eine PDF ohne lesbaren Text sieht nie wie erledigt aus ───────────────────

def with_password(pdf):
    """Dieselbe PDF, verschlüsselt mit einem Kennwort: ein Wörterbuch, dessen Prüfsumme zu keinem leeren Kennwort passt."""
    lock = b'99 0 obj\n<< /Filter /Standard /V 1 /R 2 /O <' + b'11' * 32 + b'> /U <' + b'22' * 32 + b'> /P -44 >>\nendobj\n'
    objects, rest = pdf[:pdf.rindex(b'\nxref') + 1], pdf[pdf.rindex(b'\nxref') + 1:]
    trailer = re.search(rb'trailer\s*<<(.*?)>>\s*startxref', rest, re.S).group(1)
    ident = b'<00112233445566778899aabbccddeeff>'
    return objects + lock + b'trailer\n<<' + trailer + b' /Encrypt 99 0 R /ID [' + ident + b' ' + ident + b'] >>\nstartxref\n0\n%%EOF\n'


A_STATEMENT = make_pdf(one_page(OPENING_LINE, *A_BOOKING, *B_BOOKING, CLOSING_LINE))


@pytest.mark.parametrize('name, content, reason', [
    ('kontoauszug_maerz.pdf', with_password(A_STATEMENT), 'encrypted'),
    ('vbr.pdf', with_password(A_STATEMENT), 'encrypted'),                         # der Name klingt nach einem Auszug: trotzdem das Kennwort nennen
    ('halb.pdf', A_STATEMENT[:len(A_STATEMENT) // 2], 'unreadable'),
    ('leer.pdf', b'', 'unreadable'),
    ('notiz.pdf', b'keine PDF', 'unreadable'),
    ('scan.pdf', make_pdf([[]]), 'no_text'),
])
def test_a_pdf_without_readable_text_is_a_warning_with_its_reason(server_port, giro, name, content, reason):
    data = json.loads(upload(server_port, giro, (name, content), ('gut.pdf', A_STATEMENT)).text)
    assert data['other_files'] == [{'filename': name, 'status': 'warning', 'error': PDF_SENTENCES[reason], 'path': name}]
    assert [f['filename'] for f in data['files']] == ['gut.pdf']                  # die Datei daneben kommt wie sonst in die Vorschau
    with open(os.path.join(admin_dir(), 'Documents', name), 'rb') as handle:
        assert handle.read() == content                                           # abgelegt ist sie trotzdem


def test_every_reason_of_the_reader_has_its_sentence_and_names_the_missing_import():
    assert set(PDF_SENTENCES) == {'encrypted', 'unreadable', 'no_text'} and all('keine Umsätze importiert' in text for text in PDF_SENTENCES.values())
