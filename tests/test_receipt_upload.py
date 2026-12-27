# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Belege hochladen (2.5.11): ``POST /receipts/upload`` – jede Datei wird ein Beleg.

* Jede Datei, die auf der Belege-Seite hochgeladen wird, bekommt sofort einen Eintrag (Nummer aus dem Kreis „Belegnummern
  Firma“, Datum, Dateiname) und liegt unter ``Belege/<Jahr>/<Nummer>_<Name>``; ``Documents.Path`` steht relativ zum Datenordner
  des Benutzers. Den Pfad setzt der Server. Nummer, Datei und Eintrag gehören zusammen: Scheitert ein Schritt, ist der Zähler
  nicht verbraucht, es gibt keinen Eintrag, und keine Datei bleibt liegen.
* Ein Kontoauszug ist dort ein Beleg wie jede andere Datei (Datum aus dem Auszug, ein Hinweis auf den Import der Seite „Buchungen“):
  kein Import, nichts in ``pending_imports/``, nichts unter ``Documents/``. ``POST /upload_receipts`` bleibt der Import dieser Seite.
* Der Dateiname wird bereinigt (nie ein Pfad, nie ein Name aus dem Ordner heraus, nie ein Windows-Gerät, höchstens 200 Bytes, kein
  Name der Ordner des Kontoauszug-Imports); eine vorhandene Datei wird nie überschrieben (``_2``, ``_3`` …).
* Die Datei wird VOR der Transaktion als Teildatei geschrieben (das Schreiben hält keine Schreibsperre der Datenbank); danach belegt die
  Transaktion nur den Namen. Ein Jahresordner, der ein Link ist, nimmt nichts an.
* Jedes Belegjahr hat seinen Kreis „Belegnummern Firma“: Hat der Beleg ein Datum in einem Jahr ohne Kreis, entsteht einer (Buchstabe, Zusatz
  und Vorlage des jüngsten Kreises mit Jahreszahl in der Vorlage, Zähler 0; ohne jeden Kreis Buchstabe ``B`` und die Standardvorlage) – nie für ein
  Jahr, das noch nicht begonnen hat. Eine eigene Nummer hebt einen Zähler nur bis ``MAX_RUNNING`` und löst nie einen Fehler aus.
* Nur ein gültiges ISO-Datum der Jahre 1900–2200 bestimmt das Belegjahr des Kreises (höchstens das laufende); jedes andere – leer, „0202-05-01“, ein
  Text – gilt als das laufende Jahr und legt nie einen Kreis für ein Jahr an, das es nie gab.
* Die Antwort nennt je Beleg, ob das Datum aus der Datei stammt (``dateRead``; sonst ist der Tag des Uploads eingesetzt), und die Seite des Belegs
  sagt es nach dem Upload einer einzelnen Datei (``/receipts/edit?id=<n>&uploaded=1&date_read=0|1``).
* Vor dem ersten gelesenen Byte stehen das CSRF-Token, die Herkunft, der Demo-Modus (abgeschaltet) und die Größe.
* Das Formular „Beleg hinzufügen“ (Papierbeleg) verbraucht die Nummer jetzt auch; ein Pfad wird dort nie angenommen. Bekommt der Beleg eine andere
  Nummer, als das Formular zeigte, oder steht er nicht im Zeitraum der Liste, sagt es die Seite.

Alle Namen, Nummern und Inhalte sind erfundene Testwerte; „heute“ ist ein festes Datum (``receipt_files._today``), das laufende Jahr
des Kreises ebenso (``numbering._current_year``).
"""
import contextlib
import json
import os
import re
import sqlite3
import unicodedata
from urllib.parse import parse_qs, quote, urlsplit

import pytest

import auth
import demo
import userctx
from db import Database, numbering
from db.receipts import ReceiptUpdate
from server import receipt_files
from server.app import MAX_UPLOAD_BODY
from server.handlers import (RECEIPT_FILE_STAYS, RECEIPT_KEPT_IN_USE, RECEIPT_KEPT_NO_COUNTER, RECEIPT_KEPT_NOT_LAST, RECEIPT_NUMBER_GIVEN, RECEIPT_NUMBER_NEXT,
                             RECEIPT_NUMBER_OF_YEAR, RECEIPT_RENUMBERED, receipt_update_message)
from server.pages import script_json
from server.upload_handler import (MAX_RECEIPT_FILES, RECEIPT_EMPTY_FILE, RECEIPT_NO_NUMBER_HINT, RECEIPT_STATEMENT_HINT,
                                   RECEIPT_TOO_MANY_FILES, RECEIPT_UPLOAD_FAILED, RECEIPTS_DEMO_REFUSED)
from tests import installation
from tests.dom_helpers import Dom, app_msg_arguments
from tests.http_client import FOREIGN_ORIGIN, get, own_origin, post, send
from tests.test_backup_download import make_symlink
from tests.test_body_limits import assert_closed, exchange
from tests.test_dkb_csv_import import NEW_ROWS, new_format
from tests.test_statement_import_guards import (A_BOOKING, B_BOOKING, CLOSING_LINE, OPENING_LINE, make_pdf, one_page)

DAY = '2026-03-04'
SECRET = '/srv/geheim/ablage'
FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    """Der Tag des Uploads und das laufende Jahr sind fest: Datum, Jahresordner und der Kreis, der ohne jeden Kreis entsteht, hängen nie
    an der Uhr der Maschine."""
    monkeypatch.setattr(receipt_files, '_today', lambda: DAY)
    monkeypatch.setattr(numbering, '_current_year', lambda: 2026)


@pytest.fixture
def circle(auto_login):
    """Ein Nummernkreis „Belegnummern Firma“ für 2026, Zähler 0: Die Nummern heißen 26B001, 26B002 …"""
    auto_login.db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    return auto_login


# ── Hilfen ───────────────────────────────────────────────────────────────────
def plain_pdf():
    return make_pdf([['Eine Rechnung', 'Nr. 4711']])


def statement_pdf():
    return make_pdf(one_page(OPENING_LINE, *A_BOOKING, *B_BOOKING, CLOSING_LINE))


def admin_dir():
    return os.path.join(userctx.DATA_ROOT, 'users', installation.ADMIN)


def belege(*parts):
    return os.path.join(admin_dir(), 'Belege', *parts)


def multipart(files, escape=True):
    """Ein Multipart-Body mit je einem Teil ``files``. ``escape`` setzt Rückstrich und Anführungszeichen im Dateinamen als
    Quoted-Pair (``\\\\``, ``\\"``), so kommt der Name verlustfrei an; ohne ``escape`` stehen sie roh da – wie bei Browsern, die
    nur ``"`` und Zeilenumbrüche ersetzen (der Parser macht aus ``C:\\a\\b.pdf`` dann ``C:ab.pdf``)."""
    boundary = 'GRENZE1234567890'
    body = b''
    for name, content in files:
        shown = name.replace('\\', '\\\\').replace('"', '\\"') if escape else name
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{shown}"\r\n'
                 'Content-Type: application/octet-stream\r\n\r\n').encode('utf-8') + content + b'\r\n'
    body += f'--{boundary}--\r\n'.encode()
    return f'multipart/form-data; boundary={boundary}', body


def upload(port, login, *files, headers=None, escape=True):
    """Dateien über die Route des Servers hochladen, wie es die Belege-Seite tut (eigene Herkunft, Token als Header)."""
    content_type, body = multipart(files, escape)
    return send(port, 'POST', '/receipts/upload', {'Origin': own_origin(port), 'X-CSRF-Token': login.csrf,
                                                    'Content-Type': content_type, **(headers or {})}, body)


def created(response):
    """Die Einträge einer gelungenen Antwort."""
    assert response.status == 200, response.text
    assert response.headers['Content-Type'] == 'application/json'
    data = json.loads(response.text)
    assert data['success'] is True
    return data['files']


def counter(db):
    return db.fetch_number_ranges('receipt_company')[0][5]


def read(path):
    with open(path, 'rb') as handle:
        return handle.read()


def files_in(root):
    """Alle Dateien unter ``root`` (relativ, mit ``/``), ohne Ordner."""
    found = []
    for folder, _dirs, names in os.walk(root):
        found += [os.path.relpath(os.path.join(folder, name), root).replace(os.sep, '/') for name in names]
    return sorted(found)


def scalar(db, sql, *args):
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute(sql, args).fetchone()[0]


def staging_is_empty():
    """Das Lesen einer PDF legt nichts ab (ein Kindprozess bekommt die Bytes): Es gibt keinen Zwischenordner für Belege, auch keinen leeren."""
    return not os.path.exists(os.path.join(admin_dir(), 'upload_tmp', 'receipts'))


# ── Der Weg: Eintrag, Datei, Zähler ──────────────────────────────────────────
def test_an_uploaded_file_becomes_a_receipt_with_number_date_name_and_file(server_port, circle):
    content = plain_pdf()
    entries = created(upload(server_port, circle, ('rechnung.pdf', content)))
    (row,) = circle.db.fetch_receipts()
    assert entries == [{'filename': 'rechnung.pdf', 'status': 'created', 'id': row[0], 'number': '26B001', 'date': DAY, 'dateRead': False}]
    assert row[1:] == ('26B001', DAY, 'rechnung.pdf', 'Belege/2026/26B001_rechnung.pdf', '')     # relativ, mit /, vom Server
    assert read(belege('2026', '26B001_rechnung.pdf')) == content
    assert counter(circle.db) == 1
    assert staging_is_empty()                                                                  # das Lesen hinterließ nichts
    assert not os.path.exists(os.path.join(admin_dir(), 'pending_imports'))
    assert not os.path.exists(os.path.join(admin_dir(), 'Documents'))                          # nicht der Ordner des Imports


@pytest.mark.parametrize('name, content_type, content', [
    pytest.param('Rechnung 4711.eml', 'message/rfc822', b'From: rechnung@example.com\r\nSubject: Rechnung 4711\r\n\r\nGesamtbetrag 119,00 EUR\r\n', id='E-Mail'),
    pytest.param('Bestellung.mht', 'multipart/related', b'Content-Type: multipart/related; boundary="b"\r\n\r\n--b\r\n\r\n<p>x</p>\r\n--b--\r\n', id='gespeicherte-Webseite')])
def test_a_mail_or_a_saved_web_page_is_a_receipt_with_its_whole_content(server_port, circle, name, content_type, content):
    """Der Browser nennt den Typ der Datei; der Server legt ihren Inhalt ab, ohne ihn auszulegen."""
    body = (f'--XB\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\nContent-Type: {content_type}\r\n\r\n').encode() + content + b'\r\n--XB--\r\n'
    (entry,) = created(send(server_port, 'POST', '/receipts/upload', {'Origin': own_origin(server_port), 'X-CSRF-Token': circle.csrf,
                                                                      'Content-Type': 'multipart/form-data; boundary=XB'}, body))
    assert (entry['status'], entry['filename'], entry['number']) == ('created', name, '26B001')
    assert read(belege('2026', '26B001_' + name)) == content


def test_two_files_get_two_numbers_in_order_and_each_file_its_own_name(server_port, circle):
    entries = created(upload(server_port, circle, ('a.pdf', plain_pdf()), ('a.txt', b'Notiz'), ('a.pdf', b'anderer Inhalt')))
    assert [(e['filename'], e['number']) for e in entries] == [('a.pdf', '26B001'), ('a.txt', '26B002'), ('a.pdf', '26B003')]
    assert files_in(belege()) == ['2026/26B001_a.pdf', '2026/26B002_a.txt', '2026/26B003_a.pdf']
    assert counter(circle.db) == 3
    assert [row[1] for row in circle.db.fetch_receipts()] == ['26B001', '26B002', '26B003']


def test_a_circle_without_a_usable_template_gives_the_receipt_no_number_a_hint_and_only_its_name(server_port, auto_login):
    """Liefert der Kreis keine Nummer (Vorlage ohne Zähler), hat der Beleg keine, die Antwort einen Hinweis, und die Datei trägt nur ihren
    Namen. Es entsteht auch kein weiterer Kreis – nur ein Bestand GANZ ohne Kreis bekommt einen (siehe unten)."""
    auto_login.db.insert_number_range('receipt_company', 2026, 'B', number_format='{yy}{l}')
    (entry,) = created(upload(server_port, auto_login, ('rechnung.pdf', plain_pdf())))
    assert entry['number'] == '' and entry['hint'] == RECEIPT_NO_NUMBER_HINT
    assert RECEIPT_NO_NUMBER_HINT == 'Kein brauchbarer Nummernkreis „Belegnummern Firma“ – der Beleg hat keine Nummer.'
    (row,) = auto_login.db.fetch_receipts()
    assert row[1] == '' and row[4] == 'Belege/2026/rechnung.pdf'                               # ohne Nummer nur der Name
    assert files_in(belege()) == ['2026/rechnung.pdf']
    assert [r[2:4] for r in auto_login.db.fetch_number_ranges('receipt_company')] == [(2026, 'B')]       # kein zweiter Kreis


def test_without_any_circle_the_first_upload_creates_one_for_the_year_of_the_receipt_and_numbers_from_it(server_port, auto_login, monkeypatch):
    """Ein Bestand ohne Kreis „Belegnummern Firma“: Der erste Upload legt einen an – für das Jahr des Belegdatums, nicht für das laufende
    (hier 2031) – und nummeriert aus ihm; der zweite zählt weiter, ohne einen zweiten Kreis."""
    monkeypatch.setattr(numbering, '_current_year', lambda: 2031)
    first, second = created(upload(server_port, auto_login, ('a.pdf', plain_pdf()), ('b.pdf', plain_pdf())))
    assert (first['number'], second['number']) == ('26B001', '26B002') and first['date'] == second['date'] == DAY
    assert 'hint' not in first and 'hint' not in second
    assert [row[1:] for row in auto_login.db.fetch_number_ranges('receipt_company')] == [
        ('receipt_company', 2026, 'B', '', 2, 'Belegnummern Firma', '{yy}{l}{nnn}{s}')]
    assert files_in(belege()) == ['2026/26B001_a.pdf', '2026/26B002_b.pdf']
    assert [row[1] for row in auto_login.db.fetch_receipts()] == ['26B001', '26B002']


def test_a_receipt_of_a_new_year_gets_a_circle_of_its_own_that_starts_at_one(server_port, auto_login, monkeypatch):
    """Ein Beleg des neuen Jahres bekommt den Kreis dieses Jahres, und der beginnt wieder bei 1 – der Kreis des Vorjahres bleibt, wie er ist."""
    auto_login.db.insert_number_range('receipt_company', 2026, 'B', current_number=3)
    monkeypatch.setattr(numbering, '_current_year', lambda: 2027)
    monkeypatch.setattr(receipt_files, '_today', lambda: '2027-01-05')
    (entry,) = created(upload(server_port, auto_login, ('rechnung.pdf', plain_pdf())))
    assert entry['number'] == '27B001' and entry['date'] == '2027-01-05'
    assert [(r[2], r[5]) for r in auto_login.db.fetch_number_ranges('receipt_company')] == [(2027, 1), (2026, 3)]
    assert files_in(belege()) == ['2027/27B001_rechnung.pdf']


def test_a_template_without_a_counter_gives_no_number_either(server_port, auto_login):
    auto_login.db.insert_number_range('receipt_company', 2026, 'B', number_format='{yy}{l}')
    (entry,) = created(upload(server_port, auto_login, ('rechnung.pdf', plain_pdf())))
    assert entry['number'] == '' and entry['hint'] == RECEIPT_NO_NUMBER_HINT
    assert auto_login.db.fetch_number_ranges('receipt_company')[0][5] == 0


def test_a_year_without_a_circle_gets_one_with_letter_suffix_and_template_of_the_youngest_and_starts_at_one(server_port, auto_login):
    """Gibt es für das Jahr des Belegs keinen Kreis, entsteht einer mit Buchstabe, Zusatz und Vorlage des jüngsten Kreises (seine Vorlage
    trägt eine Jahreszahl) – der Zähler beginnt bei 0, der Kreis des Vorjahres bleibt, wie er ist. ``peek_next_number`` schlägt dieselbe Nummer vor."""
    auto_login.db.insert_number_range('receipt_company', 2025, 'F', prefix='_X', current_number=11)
    assert auto_login.db.peek_next_number('receipt_company', 2026) == ('26F001_X', 'new:2026')      # der Vorschlag legt nichts an
    assert [r[2:4] for r in auto_login.db.fetch_number_ranges('receipt_company')] == [(2025, 'F')]
    (entry,) = created(upload(server_port, auto_login, ('rechnung.pdf', plain_pdf())))           # der Tag des Uploads liegt in 2026
    assert entry['number'] == '26F001_X' and entry['date'] == DAY
    assert files_in(belege()) == ['2026/26F001_X_rechnung.pdf']
    assert [row[1:] for row in auto_login.db.fetch_number_ranges('receipt_company')] == [
        ('receipt_company', 2026, 'F', '_X', 1, 'Belegnummern Firma', '{yy}{l}{nnn}{s}'),
        ('receipt_company', 2025, 'F', '_X', 11, '', '{yy}{l}{nnn}{s}')]


# ── Kontoauszüge sind Belege wie jede andere Datei ───────────────────────────
def test_a_bank_statement_is_a_receipt_with_the_date_of_the_statement_and_a_hint_and_no_import(server_port, circle):
    circle.db.insert_number_range('receipt_company', 2025, 'B', current_number=4)
    content = statement_pdf()
    (entry,) = created(upload(server_port, circle, ('auszug-januar.pdf', content)))
    (row,) = circle.db.fetch_receipts()
    assert entry == {'filename': 'auszug-januar.pdf', 'status': 'created', 'id': row[0], 'number': '25B005',
                     'date': '2025-01-03', 'dateRead': True, 'hint': RECEIPT_STATEMENT_HINT}
    assert RECEIPT_STATEMENT_HINT == ('Kontoauszug erkannt und als Beleg abgelegt – '
                                      'Umsätze werden auf der Seite „Buchungen“ importiert.')
    assert row[2] == '2025-01-03' and row[4] == 'Belege/2025/25B005_auszug-januar.pdf'
    assert files_in(belege()) == ['2025/25B005_auszug-januar.pdf'] and read(belege('2025', '25B005_auszug-januar.pdf')) == content
    # kein Import und nichts Ausstehendes; die Datei wandert nicht nach Belege/<Jahr>/Konten/<Bank>/ oder Documents/
    assert not os.path.exists(os.path.join(admin_dir(), 'pending_imports'))
    assert not os.path.exists(os.path.join(admin_dir(), 'Documents'))
    assert scalar(circle.db, 'SELECT COUNT(*) FROM Bookings') == 0                                  # keine Bankbewegung importiert
    assert counter_of_year(circle.db, 2025) == 5 and counter_of_year(circle.db, 2026) == 0


def counter_of_year(db, year):
    return next(row[5] for row in db.fetch_number_ranges('receipt_company') if row[2] == year)


def test_camt_and_csv_statements_are_receipts_too(server_port, circle):
    camt = read(os.path.join(FIXTURES, 'camt', 'camt053_v02.xml'))
    csv = new_format(*NEW_ROWS).encode('utf-8-sig')
    entries = created(upload(server_port, circle, ('camt.xml', camt), ('umsaetze.csv', csv)))
    assert [(e['filename'], e['date'], e['dateRead'], e['hint']) for e in entries] == [
        ('camt.xml', '2026-03-31', True, RECEIPT_STATEMENT_HINT),                # das Belegdatum nennt der Auszug
        ('umsaetze.csv', DAY, False, RECEIPT_STATEMENT_HINT)]                    # eine Umsatzliste nennt keines: der Tag des Uploads
    assert files_in(belege()) == ['2026/26B001_camt.xml', '2026/26B002_umsaetze.csv']
    assert read(belege('2026', '26B001_camt.xml')) == camt and read(belege('2026', '26B002_umsaetze.csv')) == csv
    assert not os.path.exists(os.path.join(admin_dir(), 'pending_imports'))


# ── Woher das Datum stammt ───────────────────────────────────────────────────
def test_receipt_date_says_whether_the_date_comes_from_the_file(circle):
    """Das Dritte von ``receipt_date``: ``True``, wenn die Datei ein gültiges Datum genannt hat (ein Auszug, ein PDF mit „erstellt am …“), sonst
    ``False`` – dann steht der Tag des Uploads da."""
    camt = read(os.path.join(FIXTURES, 'camt', 'camt053_v02.xml'))
    csv = new_format(*NEW_ROWS).encode('utf-8-sig')
    files = [('camt.xml', camt), ('umsaetze.csv', csv), ('auszug.pdf', statement_pdf()),
             ('rechnung.pdf', make_pdf([['Eine Rechnung', 'erstellt am 15.02.2026']])), ('ohne-datum.pdf', plain_pdf()),
             ('foto.png', b'\x89PNG\r\n\x1a\nbild'), ('kaputt.xml', b'<keine-camt-datei/>')]
    userctx.set_user(installation.ADMIN)
    try:
        found = [receipt_files.receipt_date(name, content) for name, content in files]
    finally:
        userctx.clear()
    assert found == [('2026-03-31', True, True),            # der Auszug nennt sein Belegdatum
                     (DAY, True, False),                    # eine Umsatzliste nennt keines
                     ('2025-01-03', True, True),
                     ('2026-02-15', False, True),           # kein Auszug, aber das PDF nennt ein Datum
                     (DAY, False, False), (DAY, False, False), (DAY, False, False)]


def test_the_answer_of_the_upload_says_per_file_whether_its_date_comes_from_the_file(server_port, circle):
    named = make_pdf([['Eine Rechnung', 'erstellt am 15.02.2026']])
    first, second = created(upload(server_port, circle, ('mit-datum.pdf', named), ('ohne-datum.pdf', plain_pdf())))
    assert (first['date'], first['dateRead']) == ('2026-02-15', True)
    assert (second['date'], second['dateRead']) == (DAY, False)                               # der Tag des Uploads
    assert [row[2] for row in circle.db.fetch_receipts()] == ['2026-02-15', DAY]               # gespeichert ist das angezeigte Datum


@pytest.mark.parametrize('name, content', [
    pytest.param('kaputt.pdf', b'das ist kein PDF', id='kein-PDF'),
    pytest.param('kaputt.xml', b'<keine-camt-datei/>', id='kein-CAMT'),
    pytest.param('liste.csv', b'a;b\n1;2\n', id='keine-DKB-Liste'),
    pytest.param('archiv.zip', b'PK\x03\x04nicht wirklich', id='kein-ZIP'),
    pytest.param('foto.png', b'\x89PNG\r\n\x1a\nbild', id='Bild'),
])
def test_a_file_that_cannot_be_read_as_a_statement_is_a_receipt_all_the_same(server_port, circle, capsys, name, content):
    (entry,) = created(upload(server_port, circle, (name, content)))
    assert entry == {'filename': name, 'status': 'created', 'id': entry['id'], 'number': '26B001', 'date': DAY,
                     'dateRead': False}                                                     # kein Hinweis, das Datum ist der Tag des Uploads
    assert read(belege('2026', f'26B001_{name}')) == content
    assert 'Traceback' not in capsys.readouterr().err and staging_is_empty()


def test_reading_a_pdf_leaves_nothing_behind_and_logs_no_content_even_when_the_reader_fails(circle, monkeypatch, capsys):
    """Ersetzt wird der Einstieg des Servers in den Kindprozess (``document_parser.parse_document_isolated``); im Kind griffe kein Ersatz."""
    from importers import document_parser

    def broken(name, data, timeout=None, command=None):
        raise RuntimeError('geheimer Inhalt der Datei ' + SECRET)
    monkeypatch.setattr(document_parser, 'parse_document_isolated', broken)
    userctx.set_user(installation.ADMIN)
    try:
        assert receipt_files.receipt_date('x.pdf', plain_pdf()) == (DAY, False, False)
        assert not os.path.exists(os.path.join(userctx.user_data_dir(), 'upload_tmp'))             # das Kind bekommt Bytes: keine Zwischendatei
    finally:
        userctx.clear()
    err = capsys.readouterr().err
    assert 'RuntimeError' in err and 'geheimer Inhalt' not in err and SECRET not in err      # nur der Name der Ausnahme


# ── Namen ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('original, expected', [
    ('Rechnung 4711.pdf', 'Rechnung 4711.pdf'),
    ('Büro Müller ß (2).pdf', 'Büro Müller ß (2).pdf'),
    ('A\u0308rger.pdf', 'Ärger.pdf'),                                   # NFC: ein zerlegtes Ä bleibt erlaubt
    ('Cafe\u0301.pdf', 'Caf_.pdf'),                                     # é gehört nicht zu den erlaubten Zeichen
    ('../../x.pdf', 'x.pdf'),
    ('..\\..\\x.pdf', 'x.pdf'),
    ('C:\\a\\..\\b.pdf', 'b.pdf'),
    ('/etc/passwd', 'passwd'),
    ('a/b/c.tar.gz', 'c.tar.gz'),
    ('a\x00b.pdf', 'a_b.pdf'),
    ('a\nb\r.pdf', 'a_b_.pdf'),
    ('a:b*c?d"e<f>g|h.pdf', 'a_b_c_d_e_f_g_h.pdf'),
    ('<img src=x onerror=alert(1)>.pdf', '_img src_x onerror_alert(1)_.pdf'),
    ('...', 'Beleg'), ('..', 'Beleg'), ('.', 'Beleg'), ('', 'Beleg'), (None, 'Beleg'), ('   ', 'Beleg'), ('. .', 'Beleg'),
    ('.hidden', 'hidden'), ('  mit Rand .pdf  ', 'mit Rand .pdf'), ('endet.', 'endet'),
    ('x' * 500, 'x' * 120),
    ('x' * 500 + '.pdf', 'x' * 116 + '.pdf'),                          # die Endung bleibt
    ('x' * 200 + '.' + 'e' * 50, 'x' * 100 + '.' + 'e' * 19),            # eine lange Endung wird gekürzt
    ('NUL.pdf', '_NUL.pdf'), ('con', '_con'), ('Com1.txt', '_Com1.txt'), ('LPT9', '_LPT9'), ('aux.tar.gz', '_aux.tar.gz'),
    ('nul .pdf', '_nul .pdf'), ('CONSOLE.pdf', 'CONSOLE.pdf'), ('COM10.pdf', 'COM10.pdf'), ('Anul.pdf', 'Anul.pdf'),
])
def test_the_stored_file_name_is_a_plain_safe_name(original, expected):
    assert receipt_files.safe_receipt_name(original) == expected
    name = receipt_files.safe_receipt_name(original)
    assert name == os.path.basename(name) and '/' not in name and '\\' not in name and '\0' not in name
    assert not name.startswith(('.', ' ')) and not name.endswith(('.', ' ')) and 0 < len(name) <= 120


@pytest.mark.parametrize('original, expected', [
    ('rechnung.pdf', 'rechnung.pdf'), ('../../x.pdf', 'x.pdf'), ('C:\\a\\b.pdf', 'b.pdf'), ('a\x00b\n.pdf', 'ab.pdf'),
    (unicodedata.normalize('NFD', 'Müller Büro.pdf'), 'Müller Büro.pdf'), (unicodedata.normalize('NFD', 'ä' * 300), 'ä' * 255),       # Umlaute vom Mac: ein Zeichen statt zwei
    ('   ', 'Beleg'), ('', 'Beleg'), ('/', 'Beleg'), ('<b>x.pdf', '<b>x.pdf'), ('y' * 400, 'y' * 255),
])
def test_the_shown_name_is_the_name_without_path_and_control_characters(original, expected):
    assert receipt_files.display_name(original) == expected


@pytest.mark.parametrize('original, expected', [
    ('re‮gnp.pdf', 'regnp.pdf'),                       # Richtungsumkehr (Cf): „gnp.pdf“ erschiene als „pdf.png“
    ('a​b.pdf', 'ab.pdf'),                              # unsichtbares Leerzeichen der Breite null (Cf)
    ('a⁦b⁩.pdf', 'ab.pdf'),                        # Richtungsisolate (Cf)
    ('a\u0085b\u009f.pdf', 'ab.pdf'),                        # C1-Steuerzeichen (Cc)
    ('‮​', 'Beleg'),                               # nichts Sichtbares bleibt
    ('Büro Rechnung ß (2).pdf', 'Büro Rechnung ß (2).pdf'),  # sichtbare Zeichen bleiben
])
def test_the_shown_name_loses_invisible_format_and_c1_control_characters(original, expected):
    assert receipt_files.display_name(original) == expected


def test_a_name_that_reverses_its_direction_is_shown_and_stored_without_the_reversal(server_port, circle):
    (entry,) = created(upload(server_port, circle, ('re‮gnp.pdf', plain_pdf())))
    assert entry['filename'] == 'regnp.pdf'
    (row,) = circle.db.fetch_receipts()
    assert row[3] == 'regnp.pdf' and '‮' not in row[3] + row[4]
    assert '‮' not in get(server_port, '/receipts').text


@pytest.mark.parametrize('number, original, expected', [
    ('26B001', 'rechnung.pdf', '26B001_rechnung.pdf'),
    ('', 'rechnung.pdf', 'rechnung.pdf'), (None, 'rechnung.pdf', 'rechnung.pdf'),
    ('ER/77', 'x.pdf', 'ER_77_x.pdf'),                          # die Nummer geht durch dieselbe Bereinigung wie der Name
    ('...', 'x.pdf', 'x.pdf'),                                   # von der Nummer bleibt nichts: kein Unterstrich allein davor
    ('N' * 500, 'x.pdf', 'N' * 60 + '_x.pdf'),                   # die Nummer ist höchstens 60 Bytes lang
    ('Ä' * 500, 'x.pdf', 'Ä' * 30 + '_x.pdf'),                   # in Bytes, nicht in Zeichen
    ('26B001', 'con.pdf', '26B001__con.pdf'),                    # Name eines Windows-Geräts: wie bisher
    # der ganze Name ist höchstens 200 Bytes lang: gekürzt wird der Stamm, die Endung bleibt, nie mitten in einem Zeichen
    ('Z' * 41, 'ä' * 300 + '.pdf', 'Z' * 41 + '_' + 'ä' * 77 + '.pdf'),     # 42 + 154 + 4 = 200 Bytes
    ('Z' * 40, 'ä' * 300 + '.pdf', 'Z' * 40 + '_' + 'ä' * 77 + '.pdf'),     # ein Byte bleibt frei: die nächste ``ä`` passte nicht mehr ganz
    ('', 'ä' * 300 + '.pdf', 'ä' * 98 + '.pdf'),                            # 196 + 4 = 200 Bytes
    ('26B001', 'x' * 400 + '.pdf', '26B001_' + 'x' * 116 + '.pdf'),         # bis zu 200 Bytes bleibt es bei den 120 Zeichen
    ('26B001', '  mit Rand .pdf  ', '26B001_mit Rand .pdf'),                 # ein Leerzeichen vor der Endung bleibt, solange nichts gekürzt wird
    ('', 'ä' * 97 + ' ' + 'ä' * 10 + '.pdf', 'ä' * 97 + '.pdf'),             # der Schnitt fällt hinter das Leerzeichen: es geht mit
])
def test_the_stored_name_joins_number_and_name_within_the_byte_limit(number, original, expected):
    stored = receipt_files.stored_file_name(number, original)
    assert stored == expected and len(stored.encode('utf-8')) <= receipt_files.NAME_BYTES == 200


@pytest.mark.parametrize('length', range(0, 70, 7))
def test_the_stored_name_never_exceeds_200_bytes_whatever_the_length_of_the_number(length):
    for original in ('ä' * 300 + '.pdf', 'ü' * 119 + 'x.pdf', 'x' * 400, 'ä' * 150 + '.' + 'ö' * 19):
        stored = receipt_files.stored_file_name('Ä' * length, original)
        assert len(stored.encode('utf-8')) <= 200 and '�' not in stored
        assert stored.endswith(os.path.splitext(receipt_files.safe_receipt_name(original))[1])        # die Endung bleibt


@pytest.mark.parametrize('number, original, expected', [
    ('', 'Konten', '_Konten'), ('', 'KONTEN', '_KONTEN'), ('', 'konten', '_konten'), ('', 'konten.', '_konten'),
    ('', 'general', '_general'), ('', 'GENERAL', '_GENERAL'), ('', 'General', '_General'),
    ('', 'Konten.pdf', 'Konten.pdf'), ('', 'Kontenplan', 'Kontenplan'), ('', 'general.txt', 'general.txt'),      # nur der ganze Name
    ('26B001', 'Konten', '26B001_Konten'), ('26B001', 'general', '26B001_general'),                              # mit Nummer heißt nichts so
])
def test_a_name_like_a_folder_of_the_statement_import_gets_an_underscore(number, original, expected):
    assert receipt_files.stored_file_name(number, original) == expected


def test_a_file_named_like_an_import_folder_is_stored_with_an_underscore_and_leaves_the_folder_free(server_port, auto_login):
    """Der Kontoauszug-Import legt unter ``Belege/<Jahr>/`` die Ordner ``Konten/<Bank>/`` und ``general/`` an; eine Datei, die ohne Nummer so heißt,
    nähme ihnen den Namen (die Nummer fehlt hier, weil die Vorlage des Kreises keinen Zähler hat)."""
    auto_login.db.insert_number_range('receipt_company', 2026, 'B', number_format='{yy}{l}')
    entries = created(upload(server_port, auto_login, ('Konten', b'a'), ('GENERAL', b'b'), ('Konten.pdf', b'c')))
    assert [e['status'] for e in entries] == ['created'] * 3
    assert files_in(belege()) == ['2026/Konten.pdf', '2026/_GENERAL', '2026/_Konten']
    assert [row[4] for row in auto_login.db.fetch_receipts()] == ['Belege/2026/_Konten', 'Belege/2026/_GENERAL', 'Belege/2026/Konten.pdf']
    os.makedirs(belege('2026', 'Konten', 'VBR'))                                          # die Ordner des Imports lassen sich anlegen
    os.makedirs(belege('2026', 'general'))


def test_a_long_name_of_two_byte_characters_gets_a_stored_name_of_at_most_200_bytes(server_port, auto_login):
    """150 × „ä“ (300 Bytes) mit einem Kreis, dessen Zusatz 35 Zeichen lang ist: Der Upload gelingt, der abgelegte Name hat höchstens 200 Bytes
    und endet auf ``.pdf``. (Ein Dateiname darf höchstens 255 Bytes haben; ``_2`` … ``_1000`` kommen noch dazu.)"""
    auto_login.db.insert_number_range('receipt_company', 2026, 'B', prefix='_' + 'Z' * 34, current_number=0)
    content = plain_pdf()
    (entry,) = created(upload(server_port, auto_login, ('ä' * 150 + '.pdf', content)))
    assert entry['status'] == 'created' and entry['number'] == '26B001_' + 'Z' * 34
    (stored,) = [name.split('/', 1)[1] for name in files_in(belege())]
    assert len(stored.encode('utf-8')) <= 200 and stored.endswith('.pdf') and stored.startswith(entry['number'] + '_')
    assert read(belege('2026', stored)) == content
    assert auto_login.db.fetch_receipts()[0][4] == f'Belege/2026/{stored}'
    assert auto_login.db.fetch_receipts()[0][3] == 'ä' * 150 + '.pdf'                       # der angezeigte Name bleibt ganz


@pytest.mark.parametrize('name, stored', [
    pytest.param('../../x.pdf', '26B001_x.pdf', id='aufwaerts'),
    pytest.param('C:\\a\\..\\b.pdf', '26B001_b.pdf', id='Windows-Pfad'),
    pytest.param('/etc/cron.d/job', '26B001_job', id='absolut'),
    pytest.param('x' * 500 + '.pdf', '26B001_' + 'x' * 116 + '.pdf', id='500-Zeichen'),
    pytest.param('...', '26B001_Beleg', id='nur-Punkte'),
    pytest.param('a\x00b.pdf', '26B001_a_b.pdf', id='NUL'),
    pytest.param('con.pdf', '26B001__con.pdf', id='Windows-Gerätename'),
])
def test_a_hostile_name_stays_inside_the_folder_and_is_cleaned(server_port, circle, name, stored):
    tmp_root = os.path.dirname(userctx.DATA_ROOT)
    before = installation.tree(tmp_root)
    content = plain_pdf()
    (entry,) = created(upload(server_port, circle, (name, content)))
    assert entry['status'] == 'created' and entry['number'] == '26B001'
    assert files_in(belege()) == [f'2026/{stored}'] and read(belege('2026', stored)) == content
    (row,) = circle.db.fetch_receipts()
    assert row[4] == f'Belege/2026/{stored}' and '\x00' not in row[3] and '\\' not in row[3] and '/' not in row[3]
    after = installation.tree(tmp_root)
    # außer Datenbank, Protokollen und den Ordnern ist unter dem Testordner nichts entstanden als diese eine Datei
    new_files = {path for path, digest in after.items() if digest is not None and path not in before}
    assert [p for p in new_files if not p.endswith(('.db', '.log', '.sql', '-journal'))] == [
        os.path.join('data', 'users', installation.ADMIN, 'Belege', '2026', stored)]


def test_raw_backslashes_as_browsers_send_them_stay_inside_the_folder_too(server_port, circle):
    (entry,) = created(upload(server_port, circle, ('C:\\Users\\x\\..\\beleg.pdf', plain_pdf()), escape=False))
    assert entry['filename'] == 'C:Usersx..beleg.pdf'                     # der Parser entfernt die Rückstriche (Quoted-Pair)
    assert files_in(belege()) == ['2026/26B001_C_Usersx..beleg.pdf']


def test_a_file_name_of_spaces_only_is_no_file_like_an_empty_file_field(server_port, circle):
    response = upload(server_port, circle, ('   ', b'Inhalt'))
    assert response.status == 400 and json.loads(response.text)['error'] == 'Ungültige Anfrage.'
    assert circle.db.fetch_receipts() == []


def test_a_hostile_name_is_text_in_the_list_never_markup(server_port, circle):
    name = '<img src=x onerror=alert(1)>.pdf'
    (entry,) = created(upload(server_port, circle, (name, b'Inhalt')))
    assert entry['filename'] == name                               # die Antwort ist JSON-Daten, die Seite setzt nur textContent
    page = get(server_port, '/receipts').text
    assert '<img src=x' not in page and Dom(page).all('img') == []
    assert '&lt;img src=x onerror=alert(1)&gt;.pdf' in page
    row = next(a for a in Dom(page).all('tr') if 'receipt-row' in a.get('class', '').split())
    assert row['data-filename'] == name


def test_an_existing_file_is_never_overwritten_the_new_one_gets_a_suffix(server_port, circle):
    os.makedirs(belege('2026'))
    with open(belege('2026', '26B001_beleg.pdf'), 'wb') as handle:
        handle.write(b'alt')
    (entry,) = created(upload(server_port, circle, ('beleg.pdf', b'neu')))
    assert entry['number'] == '26B001'
    assert read(belege('2026', '26B001_beleg.pdf')) == b'alt' and read(belege('2026', '26B001_beleg_2.pdf')) == b'neu'
    assert circle.db.fetch_receipts()[0][4] == 'Belege/2026/26B001_beleg_2.pdf'
    circle.db.update_number_range(circle.db.fetch_number_ranges('receipt_company')[0][0], 2026, 'B', current_number=0)
    (entry,) = created(upload(server_port, circle, ('beleg.pdf', b'dritte')))                       # derselbe Name noch einmal
    assert read(belege('2026', '26B001_beleg_3.pdf')) == b'dritte' and read(belege('2026', '26B001_beleg.pdf')) == b'alt'


def test_a_link_at_the_target_name_is_never_followed(tmp_path):
    folder = tmp_path / 'ziel'
    folder.mkdir()
    outside = tmp_path / 'draussen.txt'
    try:
        os.symlink(outside, folder / 'a.pdf')                                      # zeigt ins Leere
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'das Dateisystem kann keine symbolischen Links anlegen ({exc})')
    path, name = receipt_files.reserve_name(str(folder), 'a.pdf')
    assert name == 'a_2.pdf' and read(path) == b'' and not outside.exists()          # der belegte Platz ist eine leere Datei


def test_a_directory_at_the_target_name_counts_as_taken_too(tmp_path):
    (tmp_path / 'a.pdf').mkdir()
    path, name = receipt_files.reserve_name(str(tmp_path), 'a.pdf')
    assert name == 'a_2.pdf' and os.path.isfile(path)


def test_the_name_search_gives_up_after_a_fixed_number_of_tries(tmp_path, monkeypatch):
    monkeypatch.setattr(receipt_files, 'MAX_NAME_TRIES', 3)
    for name in ('a.pdf', 'a_2.pdf', 'a_3.pdf'):
        (tmp_path / name).write_bytes(b'vorhanden')
    with pytest.raises(FileExistsError):
        receipt_files.reserve_name(str(tmp_path), 'a.pdf')
    assert sorted(os.listdir(tmp_path)) == ['a.pdf', 'a_2.pdf', 'a_3.pdf'] and read(tmp_path / 'a.pdf') == b'vorhanden'


def test_a_write_that_fails_leaves_no_partial_file(tmp_path):
    with pytest.raises(TypeError):
        receipt_files.write_part(str(tmp_path), 'kein Bytes-Objekt')                  # ``write`` scheitert nach dem Anlegen
    assert os.listdir(tmp_path) == []


def test_a_part_file_has_a_random_name_ends_in_part_and_holds_the_content(tmp_path):
    first = receipt_files.write_part(str(tmp_path), b'Inhalt')
    second = receipt_files.write_part(str(tmp_path), b'Inhalt')
    names = sorted(os.listdir(tmp_path))
    assert first != second and len(names) == 2 and all(re.fullmatch(r'[0-9a-f]{32}\.part', name) for name in names)
    assert read(first) == read(second) == b'Inhalt'
    if os.name == 'posix':
        assert os.stat(first).st_mode & 0o137 == 0                                # nie ausführbar, nie von der Gruppe beschreibbar, nie für andere


# ── Nichts halb: Eintrag, Datei und Zähler gehören zusammen ──────────────────
class InsertFails(sqlite3.Connection):
    def execute(self, sql, *args):
        if sql.lstrip().upper().startswith('INSERT INTO DOCUMENTS'):
            raise sqlite3.OperationalError('simulierter Fehler bei ' + SECRET)
        return super().execute(sql, *args)


def test_a_failing_insert_leaves_no_file_no_entry_and_no_used_number(server_port, circle, monkeypatch, capsys):
    def connect(self):
        conn = sqlite3.connect(self.db_name, factory=InsertFails)
        conn.execute('PRAGMA foreign_keys = ON')
        return conn
    original = Database._get_connection
    monkeypatch.setattr(Database, '_get_connection', connect)
    response = upload(server_port, circle, ('rechnung.pdf', plain_pdf()))
    assert created(response) == [{'filename': 'rechnung.pdf', 'status': 'error', 'error': RECEIPT_UPLOAD_FAILED}]
    for text in (SECRET, 'simulierter', 'Errno', userctx.DATA_ROOT):
        assert text not in response.text, text                          # kein Ausnahmetext, kein Pfad in der Antwort
    log = capsys.readouterr().err
    assert 'Traceback' in log and SECRET in log                         # der volle Fehler steht im Server-Log
    monkeypatch.setattr(Database, '_get_connection', original)
    assert circle.db.fetch_receipts() == [] and counter(circle.db) == 0
    assert files_in(belege()) == []                                      # die eben angelegte Datei ist wieder weg
    (entry,) = created(upload(server_port, circle, ('rechnung.pdf', plain_pdf())))
    assert entry['number'] == '26B001'                                  # der Zähler war nicht verbraucht


def test_a_failing_write_leaves_no_entry_and_no_used_number(server_port, circle, monkeypatch, capsys):
    def refuse(folder, content):
        raise OSError(13, 'Permission denied', SECRET)
    monkeypatch.setattr(receipt_files, 'write_part', refuse)
    response = upload(server_port, circle, ('rechnung.pdf', plain_pdf()), ('zweite.pdf', b'x'))
    assert [(e['filename'], e['status'], e['error']) for e in created(response)] == [
        ('rechnung.pdf', 'error', RECEIPT_UPLOAD_FAILED), ('zweite.pdf', 'error', RECEIPT_UPLOAD_FAILED)]
    assert SECRET not in response.text and 'Permission' not in response.text
    assert SECRET in capsys.readouterr().err
    assert circle.db.fetch_receipts() == [] and counter(circle.db) == 0 and files_in(belege()) == []


def break_document_inserts(monkeypatch):
    """Jede Verbindung der Datenbank wirft beim ``INSERT INTO Documents`` (``InsertFails``); der Rückgabewert macht sie wieder normal."""
    original = Database._get_connection

    def connect(self):
        conn = sqlite3.connect(self.db_name, factory=InsertFails)
        conn.execute('PRAGMA foreign_keys = ON')
        return conn
    monkeypatch.setattr(Database, '_get_connection', connect)
    return lambda: monkeypatch.setattr(Database, '_get_connection', original)


def test_a_failing_insert_takes_the_circle_it_had_created_back_too(server_port, auto_login, monkeypatch):
    """Ohne Kreis legt die Nummer einen an – in derselben Transaktion: Scheitert der Eintrag danach, gibt es auch den Kreis nicht."""
    restore = break_document_inserts(monkeypatch)
    response = upload(server_port, auto_login, ('rechnung.pdf', plain_pdf()))
    assert created(response) == [{'filename': 'rechnung.pdf', 'status': 'error', 'error': RECEIPT_UPLOAD_FAILED}]
    restore()
    assert auto_login.db.fetch_number_ranges('receipt_company') == [] and auto_login.db.fetch_receipts() == []
    assert files_in(belege()) == []
    (entry,) = created(upload(server_port, auto_login, ('rechnung.pdf', plain_pdf())))
    assert entry['number'] == '26B001' and counter(auto_login.db) == 1


def test_a_failing_insert_never_removes_or_changes_a_foreign_file_of_the_same_name(server_port, circle, monkeypatch):
    os.makedirs(belege('2026'))
    with open(belege('2026', '26B001_a.pdf'), 'wb') as handle:
        handle.write(b'fremd')
    break_document_inserts(monkeypatch)
    assert created(upload(server_port, circle, ('a.pdf', b'neu')))[0]['status'] == 'error'
    assert files_in(belege()) == ['2026/26B001_a.pdf'] and read(belege('2026', '26B001_a.pdf')) == b'fremd'     # die neue Datei ist weg, die fremde nicht
    assert counter(circle.db) == 0


def test_the_file_is_written_before_the_transaction_and_the_name_is_taken_inside_it(tmp_db, monkeypatch):
    """Das Schreiben von bis zu 200 MB hielt die Schreibsperre der Datenbank – andere Schreiber scheiterten solange. Jetzt entsteht die Teildatei
    VOR der Transaktion; erst Nummer und Name werden unter der Sperre vergeben."""
    tmp_db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    probes = []

    def other_writer():
        other = sqlite3.connect(tmp_db.db_name, timeout=0)                  # wartet nicht: gesperrt heißt sofort ein Fehler
        try:
            other.execute('BEGIN IMMEDIATE')
            other.rollback()
            return 'frei'
        except sqlite3.OperationalError:
            return 'gesperrt'
        finally:
            other.close()

    real_write, real_reserve = receipt_files.write_part, receipt_files.reserve_name

    def write(folder, content):
        probes.append(('Teildatei', other_writer()))
        return real_write(folder, content)

    def reserve(folder, name):
        probes.append(('Name', other_writer()))
        return real_reserve(folder, name)
    monkeypatch.setattr(receipt_files, 'write_part', write)
    monkeypatch.setattr(receipt_files, 'reserve_name', reserve)
    tmp_db.insert_receipt_with_file(DAY, 'a.pdf', '', b'Inhalt')
    assert probes == [('Teildatei', 'frei'), ('Name', 'gesperrt')]


class CommitFails(sqlite3.Connection):
    def commit(self):
        raise sqlite3.OperationalError('simulierter Fehler beim COMMIT bei ' + SECRET)


class CommitAndRollbackFail(CommitFails):
    def rollback(self):
        raise sqlite3.OperationalError('simulierter Fehler beim Zurückrollen')


@pytest.mark.parametrize('factory', [CommitFails, CommitAndRollbackFail])
def test_a_failing_commit_leaves_no_file_no_part_and_no_used_number_even_when_the_rollback_fails_too(tmp_db, monkeypatch, capsys, factory):
    """Zuerst räumt der Fehlerweg die Dateien weg, dann rollt er zurück – ein scheiterndes Zurückrollen verhindert das Aufräumen nicht und verdeckt
    die ursprüngliche Ausnahme nicht."""
    tmp_db.insert_number_range('receipt_company', 2026, 'B', current_number=0)

    def connect(self):
        conn = sqlite3.connect(self.db_name, factory=factory)
        conn.execute('PRAGMA foreign_keys = ON')
        return conn
    with monkeypatch.context() as patch:
        patch.setattr(Database, '_get_connection', connect)
        with pytest.raises(sqlite3.OperationalError, match='beim COMMIT'):         # die Ausnahme des COMMIT, nicht die des Zurückrollens
            tmp_db.insert_receipt_with_file(DAY, 'a.pdf', 'Info', b'Inhalt')
    assert os.listdir(os.path.join(userctx.DATA_ROOT, 'Belege', '2026')) == []         # weder die Datei noch die Teildatei
    assert tmp_db.fetch_receipts() == [] and tmp_db.fetch_number_ranges('receipt_company')[0][5] == 0
    if factory is CommitAndRollbackFail:
        assert 'beim Zurückrollen' in capsys.readouterr().err                          # im Log, nicht in der Ausnahme


def test_a_failing_replace_leaves_no_file_no_part_and_no_used_number(tmp_db, monkeypatch):
    tmp_db.insert_number_range('receipt_company', 2026, 'B', current_number=0)

    def refuse(source, target):
        raise PermissionError(13, 'Permission denied (Test)', str(target))
    with monkeypatch.context() as patch:
        patch.setattr(os, 'replace', refuse)
        with pytest.raises(PermissionError):
            tmp_db.insert_receipt_with_file(DAY, 'a.pdf', '', b'Inhalt')
    assert os.listdir(os.path.join(userctx.DATA_ROOT, 'Belege', '2026')) == []         # auch der leere Platz ist weg
    assert tmp_db.fetch_receipts() == [] and tmp_db.fetch_number_ranges('receipt_company')[0][5] == 0


def test_when_no_free_name_is_left_nothing_is_created_a_foreign_file_stays_and_no_number_is_used(tmp_db, monkeypatch):
    tmp_db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    folder = os.path.join(userctx.DATA_ROOT, 'Belege', '2026')
    os.makedirs(folder)
    with open(os.path.join(folder, '26B001_a.pdf'), 'wb') as handle:
        handle.write(b'alt')
    monkeypatch.setattr(receipt_files, 'MAX_NAME_TRIES', 1)
    with pytest.raises(FileExistsError):
        tmp_db.insert_receipt_with_file(DAY, 'a.pdf', '', b'neu')
    assert os.listdir(folder) == ['26B001_a.pdf'] and read(os.path.join(folder, '26B001_a.pdf')) == b'alt'
    assert tmp_db.fetch_receipts() == [] and tmp_db.fetch_number_ranges('receipt_company')[0][5] == 0


def test_a_link_at_the_target_name_is_not_followed_by_the_upload_either(server_port, circle, tmp_path):
    outside = tmp_path / 'draussen.txt'
    outside.write_bytes(b'vorher')
    os.makedirs(belege('2026'))
    make_symlink(outside, belege('2026', '26B001_a.pdf'))
    (entry,) = created(upload(server_port, circle, ('a.pdf', b'neu')))
    assert entry['status'] == 'created' and outside.read_bytes() == b'vorher'               # nichts außerhalb wurde überschrieben
    assert read(belege('2026', '26B001_a_2.pdf')) == b'neu'
    assert circle.db.fetch_receipts()[0][4] == 'Belege/2026/26B001_a_2.pdf'


def test_a_year_folder_that_is_a_link_to_the_outside_takes_no_file_and_uses_no_number(server_port, circle, tmp_path):
    outside = tmp_path / 'fremd'
    outside.mkdir()
    os.makedirs(belege())
    make_symlink(outside, belege('2026'))
    response = upload(server_port, circle, ('rechnung.pdf', plain_pdf()), ('zweite.pdf', b'x'))
    assert created(response) == [{'filename': 'rechnung.pdf', 'status': 'error', 'error': RECEIPT_UPLOAD_FAILED},
                                 {'filename': 'zweite.pdf', 'status': 'error', 'error': RECEIPT_UPLOAD_FAILED}]
    assert str(outside) not in response.text and 'Link' not in response.text                # kein Pfad und kein Ausnahmetext in der Antwort
    assert os.listdir(outside) == []                                                       # außerhalb entsteht nichts, auch keine Teildatei
    assert circle.db.fetch_receipts() == [] and counter(circle.db) == 0


def test_a_year_folder_that_is_a_link_inside_belege_is_refused_too(server_port, circle):
    os.makedirs(belege('2025'))
    make_symlink(belege('2025'), belege('2026'))
    assert created(upload(server_port, circle, ('rechnung.pdf', plain_pdf())))[0]['status'] == 'error'
    assert os.listdir(belege('2025')) == [] and counter(circle.db) == 0


def test_the_folder_belege_itself_may_be_a_link_and_the_upload_follows_it(server_port, circle, tmp_path):
    """Belege auf einem NAS (DEPLOYMENT.md): ``Belege/`` ist ein Link, der Jahresordner darin ein echter Ordner."""
    nas = tmp_path / 'nas'
    nas.mkdir()
    os.makedirs(admin_dir(), exist_ok=True)
    make_symlink(nas, belege())
    content = plain_pdf()                                               # einmal erzeugt: das PDF trägt seinen Erstellungszeitpunkt
    (entry,) = created(upload(server_port, circle, ('rechnung.pdf', content)))
    assert entry['status'] == 'created' and read(nas / '2026' / '26B001_rechnung.pdf') == content


def test_the_database_method_is_all_or_nothing(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    with pytest.raises(TypeError):
        tmp_db.insert_receipt_with_file(DAY, 'a.pdf', '', 'kein Bytes-Objekt')
    assert tmp_db.fetch_receipts() == [] and tmp_db.fetch_number_ranges('receipt_company')[0][5] == 0
    folder = os.path.join(userctx.DATA_ROOT, 'Belege', '2026')
    assert os.listdir(folder) == []                                      # die Teildatei ist weg
    receipt_id, number, relative = tmp_db.insert_receipt_with_file(DAY, 'a.pdf', 'Info', b'Inhalt')
    assert (number, relative) == ('26B001', 'Belege/2026/26B001_a.pdf')
    assert tmp_db.fetch_receipts() == [(receipt_id, '26B001', DAY, 'a.pdf', 'Belege/2026/26B001_a.pdf', 'Info')]


def test_an_empty_file_is_an_error_of_its_row_and_the_others_are_created(server_port, circle):
    entries = created(upload(server_port, circle, ('leer.pdf', b''), ('voll.pdf', b'Inhalt')))
    assert entries[0] == {'filename': 'leer.pdf', 'status': 'error', 'error': RECEIPT_EMPTY_FILE}
    assert RECEIPT_EMPTY_FILE == 'Die Datei ist leer.'
    assert (entries[1]['status'], entries[1]['number']) == ('created', '26B001')                   # die Nummer der leeren ist nicht verbraucht
    assert [row[3] for row in circle.db.fetch_receipts()] == ['voll.pdf'] and counter(circle.db) == 1


def test_more_than_the_limit_of_files_is_refused_and_nothing_is_created(server_port, circle):
    response = upload(server_port, circle, *[(f'd{n}.txt', b'x') for n in range(MAX_RECEIPT_FILES + 1)])
    assert response.status == 400 and json.loads(response.text) == {'success': False, 'error': RECEIPT_TOO_MANY_FILES}
    assert RECEIPT_TOO_MANY_FILES == 'Höchstens 100 Dateien je Upload.' and MAX_RECEIPT_FILES == 100
    assert circle.db.fetch_receipts() == [] and counter(circle.db) == 0 and not os.path.isdir(belege())
    entries = created(upload(server_port, circle, *[(f'd{n}.txt', b'x') for n in range(MAX_RECEIPT_FILES)]))
    assert len(entries) == 100 and {e['status'] for e in entries} == {'created'} and counter(circle.db) == 100   # genau die Grenze geht


@pytest.mark.parametrize('headers, body', [
    pytest.param({'Content-Type': 'text/plain'}, b'keine Datei', id='kein-Multipart'),
    pytest.param({'Content-Type': 'application/json'}, b'{"files": []}', id='JSON'),
    pytest.param({'Content-Type': 'multipart/form-data; boundary=X'}, b'--X\r\nContent-Disposition: form-data; name="a"\r\n\r\nWert\r\n--X--\r\n',
                 id='Multipart-ohne-Datei'),
    pytest.param({'Content-Type': 'multipart/form-data; boundary=X'}, b'', id='leerer-Body'),
])
def test_a_request_without_a_file_is_400_and_creates_nothing(server_port, circle, headers, body):
    response = send(server_port, 'POST', '/receipts/upload', {'Origin': own_origin(server_port),
                                                              'X-CSRF-Token': circle.csrf, **headers}, body)
    assert response.status == 400 and json.loads(response.text) == {'success': False, 'error': 'Ungültige Anfrage.'}
    assert circle.db.fetch_receipts() == [] and counter(circle.db) == 0


# ── Die Route: Token, Herkunft, Größe, Methode, Demo ─────────────────────────
@pytest.mark.parametrize('headers, status, text', [
    pytest.param({'X-CSRF-Token': None}, 403, 'Sicherheits-Token', id='Token-fehlt'),
    pytest.param({'X-CSRF-Token': 'falsch'}, 403, 'Sicherheits-Token', id='Token-falsch'),
    pytest.param({'Origin': FOREIGN_ORIGIN}, 403, 'fremder Herkunft', id='fremder-Origin'),
    pytest.param({'Sec-Fetch-Site': 'cross-site'}, 403, 'fremder Herkunft', id='cross-site'),
    pytest.param({'Sec-Fetch-Site': 'same-site'}, 403, 'fremder Herkunft', id='same-site'),
])
def test_a_request_without_token_or_from_a_foreign_page_is_403_and_creates_nothing(server_port, circle, headers, status, text):
    content_type, body = multipart([('rechnung.pdf', plain_pdf())])
    sent = {'Origin': own_origin(server_port), 'X-CSRF-Token': circle.csrf, 'Content-Type': content_type, **headers}
    sent = {name: value for name, value in sent.items() if value is not None}
    response = send(server_port, 'POST', '/receipts/upload', sent, body)
    assert response.status == status and text in response.text
    assert circle.db.fetch_receipts() == [] and counter(circle.db) == 0 and not os.path.isdir(belege())


def test_a_body_over_the_limit_is_413_without_being_read_and_creates_nothing(server_port, circle):
    status, resp, body = exchange(server_port, '/receipts/upload',
                                  {'Content-Type': 'multipart/form-data; boundary=X', 'X-CSRF-Token': circle.csrf,
                                   'Content-Length': str(MAX_UPLOAD_BODY + 1)})
    assert status == 413 and json.loads(body)['success'] is False
    assert json.loads(body)['error'] == 'Die Anfrage ist zu groß (höchstens 200 MB).'
    assert_closed(resp)
    assert circle.db.fetch_receipts() == [] and get(server_port, '/about').status == 200


def test_get_is_405(server_port, circle):
    response = get(server_port, '/receipts/upload')
    assert response.status == 405 and response.headers['Allow'] == 'POST'


def demo_site(monkeypatch):
    """Nur Demodaten, Variable gesetzt: Jeder Besucher arbeitet als ``demo``."""
    monkeypatch.setenv(demo.ENV_VAR, '1')
    userctx.set_mode('multi')
    auth.create_user('demo', installation.PASSWORD, is_admin=False, allow_reserved=True)
    installation.open_db('demo')
    with open(os.path.join(userctx.DATA_ROOT, 'users', 'demo', demo.MARKER_FILE), 'w', encoding='utf-8') as handle:
        handle.write('x')
    return auth.csrf_for('auto-login:demo')


def test_in_demo_mode_the_upload_is_403_before_anything_is_read_and_nothing_is_created(server_port, monkeypatch):
    csrf = demo_site(monkeypatch)
    before = installation.tree(userctx.DATA_ROOT)
    status, resp, body = exchange(server_port, '/receipts/upload',
                                  {'Content-Type': 'multipart/form-data; boundary=X', 'X-CSRF-Token': csrf,
                                   'Origin': own_origin(server_port), 'Content-Length': '5000000'})   # der Body kommt nie an
    assert status == 403 and json.loads(body) == {'success': False, 'error': RECEIPTS_DEMO_REFUSED}
    assert RECEIPTS_DEMO_REFUSED == 'Im Demo-Modus ist das Hochladen von Belegen abgeschaltet.'
    assert_closed(resp)
    assert installation.tree(userctx.DATA_ROOT) == before                    # keine Datei, kein Eintrag, kein Ordner
    # und mit vollständigem Body ebenso
    content_type, payload = multipart([('rechnung.pdf', plain_pdf())])
    response = send(server_port, 'POST', '/receipts/upload', {'Origin': own_origin(server_port), 'X-CSRF-Token': csrf,
                                                              'Content-Type': content_type}, payload)
    assert response.status == 403 and json.loads(response.text)['error'] == RECEIPTS_DEMO_REFUSED
    assert installation.tree(userctx.DATA_ROOT) == before


def test_in_demo_mode_the_page_shows_the_sentence_instead_of_the_drop_zone(server_port, monkeypatch):
    demo_site(monkeypatch)
    page = get(server_port, '/receipts').text
    assert RECEIPTS_DEMO_REFUSED in page
    assert 'id="dropZone"' not in page and 'id="fileInput"' not in page and '/receipts/upload' not in page
    assert 'uploadFiles' not in page
    assert 'id="receiptForm"' in page                                       # das Formular für Papierbelege bleibt


def test_outside_the_demo_the_page_posts_to_the_new_route_and_takes_every_kind_of_file(server_port, auto_login):
    page = get(server_port, '/receipts').text
    assert RECEIPTS_DEMO_REFUSED not in page and "fetch('/receipts/upload'" in page and '/upload_receipts' not in page
    field = Dom(page).one('input', id='fileInput')
    assert 'accept' not in field and 'multiple' in field                      # jede Datei, mehrere auf einmal


# ── /upload_receipts bleibt der Import der Seite „Buchungen“ ─────────────────
def test_the_import_of_the_transactions_page_is_unchanged_and_creates_no_receipt(server_port, circle):
    content_type, body = multipart([('rechnung.pdf', plain_pdf())])
    response = send(server_port, 'POST', '/upload_receipts', {'Origin': own_origin(server_port),
                                                              'X-CSRF-Token': circle.csrf, 'Content-Type': content_type}, body)
    assert response.status == 200
    data = json.loads(response.text)
    assert set(data) == {'import_id', 'files', 'other_files'} and data['files'] == []
    assert [entry['status'] for entry in data['other_files']] == ['organized']
    assert circle.db.fetch_receipts() == [] and counter(circle.db) == 0                 # kein Beleg, kein Zähler
    assert read(os.path.join(admin_dir(), 'Documents', 'rechnung.pdf')) and files_in(belege()) == []       # wie bisher: Documents/


# ── Das Formular „Beleg hinzufügen“ (Papierbeleg) ────────────────────────────
def form_values(page):
    dom = Dom(page)
    return dom.one('input', id='editNumber')['value'], dom.one('input', name='number_suggestion')['value']


def add_receipt(port, login, **fields):
    form = {'number': '', 'number_suggestion': '', 'date': DAY, 'filename': 'papier.pdf', 'info': '', **fields}
    return post(port, '/add_receipt', headers={'Origin': own_origin(port)}, form=form, csrf=login.csrf)


def test_the_form_takes_the_proposed_number_and_uses_it_up(server_port, circle):
    number, suggestion = form_values(get(server_port, '/receipts').text)
    assert number == suggestion == '26B001'
    response = add_receipt(server_port, circle, number=number, number_suggestion=suggestion)
    assert response.status == 303 and response.headers['Location'] == '/receipts'
    (row,) = circle.db.fetch_receipts()
    assert row[1:] == ('26B001', DAY, 'papier.pdf', '', '') and counter(circle.db) == 1               # ohne Datei, die Nummer ist verbraucht
    assert form_values(get(server_port, '/receipts').text)[0] == '26B002'                              # der nächste Vorschlag


def test_a_proposal_that_another_window_used_up_is_replaced_by_the_next_number(server_port, circle):
    add_receipt(server_port, circle, number='26B001', number_suggestion='26B001')
    second = add_receipt(server_port, circle, number='26B001', number_suggestion='26B001', filename='zweites-fenster.pdf')
    assert [row[1] for row in circle.db.fetch_receipts()] == ['26B001', '26B002'] and counter(circle.db) == 2
    assert note_of(second) == RECEIPT_NUMBER_NEXT.format(new='26B002', shown='26B001')                  # die Seite sagt, welche Nummer es wurde


def note_of(response):
    """Die Meldung (``msg=``) in der Adresse der Weiterleitung – ``None``, wenn es keine gibt."""
    assert response.status == 303, response.text
    return parse_qs(urlsplit(response.headers['Location']).query).get('msg', [None])[0]


def test_a_receipt_of_last_year_says_which_number_it_got_instead_of_the_one_shown(server_port, circle):
    """Jeden Januar der Normalfall: Das Formular zeigt die nächste Nummer des laufenden Jahres, der Beleg vom Dezember bekommt eine des Vorjahres."""
    number, suggestion = form_values(get(server_port, '/receipts').text)
    response = add_receipt(server_port, circle, number=number, number_suggestion=suggestion, date='2025-12-28')
    note = RECEIPT_NUMBER_OF_YEAR.format(new='25B001', shown='26B001')
    assert response.headers['Location'] == '/receipts?msg=' + quote(note, safe='')
    assert f'appMsg({script_json(note)},"info",true)' in get(server_port, response.headers['Location']).text
    assert [row[1] for row in circle.db.fetch_receipts()] == ['25B001'] and counters(circle.db) == {2025: 1, 2026: 0}


@pytest.mark.parametrize('form, stored, note', [
    pytest.param({'number': ''}, '26B001', RECEIPT_NUMBER_GIVEN.format(new='26B001'), id='leeres-Feld'),
    pytest.param({'number': '', 'date': '2025-12-28'}, '25B001', RECEIPT_NUMBER_GIVEN.format(new='25B001'), id='leeres-Feld-Vorjahr'),
    pytest.param({'number': 'ER-77'}, 'ER-77', None, id='eigene-Nummer'), pytest.param({'number': '  ER-77 '}, 'ER-77', None, id='eigene-Nummer-mit-Leerraum'),
    pytest.param({'number': 'ER-77', 'date': '2025-12-28'}, 'ER-77', None, id='eigene-Nummer-Vorjahr'),
    pytest.param({'number': '25B001', 'date': '2025-12-28'}, '25B001', None, id='die-Nummer-des-Vorjahres-getippt'),
    pytest.param({'number': '26B001', 'date': '2027-01-05'}, '26B001', None, id='Datum-in-der-Zukunft')])
def test_only_a_number_that_the_form_did_not_show_is_named(server_port, circle, form, stored, note):
    response = add_receipt(server_port, circle, **{'number_suggestion': '26B001', **form} if form['number'] else form)
    assert (circle.db.fetch_receipts()[0][1], note_of(response)) == (stored, note)


def test_a_circle_without_a_year_names_the_other_window_as_the_reason_not_the_year(server_port, auto_login):
    auto_login.db.insert_number_range('receipt_company', 2026, 'B', current_number=0, number_format='{l}{nnn}')
    first = add_receipt(server_port, auto_login, number='B001', number_suggestion='B001', date='2025-12-28')
    second = add_receipt(server_port, auto_login, number='B001', number_suggestion='B001', date='2025-12-29')
    assert (note_of(first), note_of(second)) == (None, RECEIPT_NUMBER_NEXT.format(new='B002', shown='B001'))


def test_a_circle_that_gives_no_number_any_more_says_that_the_receipt_has_none(server_port, circle):
    range_id = circle.db.fetch_number_ranges('receipt_company')[0][0]
    with contextlib.closing(sqlite3.connect(circle.db.db_name)) as con, con:
        con.execute("UPDATE NumberRanges SET NumberFormat = 'Beleg' WHERE ID = ?", (range_id,))        # inzwischen geändert: ohne Zähler
    response = add_receipt(server_port, circle, number='26B001', number_suggestion='26B001')
    assert (circle.db.fetch_receipts()[0][1], note_of(response)) == ('', RECEIPT_NO_NUMBER_HINT)


# ── Ein Beleg außerhalb des Zeitraums der Liste ──────────────────────────────
OUTSIDE = 'Gespeichert für den {day}. Der Tag liegt außerhalb des angezeigten Zeitraums.'
YEAR_2026 = {'from': '2026-01-01', 'to': '2026-12-31'}


def period_fields(page):
    return {field['name']: field['value'] for field in Dom(page).all('input') if field.get('type') == 'hidden' and field.get('name') in ('from', 'to')}


def test_a_new_receipt_that_the_list_does_not_show_is_named_with_its_day(server_port, circle):
    shown = get(server_port, '/receipts?from=2026-01-01&to=2026-12-31').text
    assert period_fields(shown) == YEAR_2026                                                            # der Zeitraum der Liste geht mit dem Formular
    response = add_receipt(server_port, circle, number='26B001', number_suggestion='26B001', date='2025-12-28', **YEAR_2026)
    note = RECEIPT_NUMBER_OF_YEAR.format(new='25B001', shown='26B001')
    assert response.headers['Location'] == f'/receipts?msg={quote(note, safe="")}&saved=2025-12-28'
    list_2026 = response.headers['Location'] + '&from=2026-01-01&to=2026-12-31'
    assert app_msg_arguments(Dom(get(server_port, list_2026).text)) == [note + ' ' + OUTSIDE.format(day='28.12.2025'), 'info', True]     # EINE Meldung
    list_2025 = response.headers['Location'] + '&from=2025-01-01&to=2025-12-31'
    assert app_msg_arguments(Dom(get(server_port, list_2025).text)) == [note, 'info', True]              # dort steht er: der zweite Satz entfällt


def test_the_note_about_the_day_stands_alone_when_the_number_is_the_one_shown(server_port, circle):
    response = add_receipt(server_port, circle, number='26B001', number_suggestion='26B001', **{'from': '2026-05-01', 'to': '2026-05-31'})
    assert response.headers['Location'] == f'/receipts?saved={DAY}'
    page = Dom(get(server_port, response.headers['Location'] + '&from=2026-05-01&to=2026-05-31').text)
    assert app_msg_arguments(page) == [OUTSIDE.format(day='04.03.2026'), 'info', True]
    inside = add_receipt(server_port, circle, number='26B002', number_suggestion='26B002', **YEAR_2026)
    assert inside.headers['Location'] == '/receipts'


def test_changing_the_date_out_of_the_period_says_it_too_from_the_list_and_from_the_page_of_the_receipt(server_port, circle):
    (entry,) = created(upload(server_port, circle, ('rechnung.pdf', plain_pdf())))
    page = send(server_port, 'GET', f"/receipts/edit?id={entry['id']}", {'Cookie': 'period=2026-01-01..2026-12-31'})
    assert period_fields(page.text) == YEAR_2026                                                        # der Zeitraum, den die Liste gerade zeigt
    response = post(server_port, '/update_receipt', headers={'Origin': own_origin(server_port)}, csrf=circle.csrf,
                    form={'id': entry['id'], 'number': '26B001', 'date': '2025-12-31', 'filename': 'rechnung.pdf', 'info': '', **YEAR_2026})
    assert response.headers['Location'] == f"/receipts?msg={quote(RECEIPT_RENUMBERED.format(new='25B001'), safe='')}&saved=2025-12-31"


@pytest.mark.parametrize('period', [{'from': '"><script>', 'to': '2026-12-31'}, {'from': '2026-01-01'}, {'from': '', 'to': ''}, {'from': '2026-13-01', 'to': '2026-12-31'}])
def test_a_period_that_is_none_changes_nothing(server_port, circle, period):
    response = add_receipt(server_port, circle, number='26B001', number_suggestion='26B001', **period)
    assert response.headers['Location'] == '/receipts'
    hostile = get(server_port, '/receipts?saved=' + quote('"><script>alert(1)</script>', safe='')).text
    assert '<script>alert(1)' not in hostile and 'Gespeichert für den' not in hostile


def test_an_own_number_stays_and_raises_the_counter_but_never_lowers_it(server_port, circle):
    add_receipt(server_port, circle, number='ER-77', number_suggestion='26B001')                       # passt zu keinem Kreis
    assert counter(circle.db) == 0
    add_receipt(server_port, circle, number='26B010', number_suggestion='26B001')                      # passt zur Vorlage: hebt den Zähler
    assert counter(circle.db) == 10
    add_receipt(server_port, circle, number='26B004', number_suggestion='26B011')                      # unter dem Zähler: er bleibt
    assert counter(circle.db) == 10
    assert [row[1] for row in circle.db.fetch_receipts()] == ['ER-77', '26B010', '26B004']


def test_the_form_without_a_circle_stores_a_typed_number_as_typed_and_creates_no_circle(server_port, auto_login):
    add_receipt(server_port, auto_login, number='A-1')
    add_receipt(server_port, auto_login, number='26B007')                                              # auch eine, die zu einer Vorlage passen würde (nicht der Vorschlag 26B001)
    assert [row[1] for row in auto_login.db.fetch_receipts()] == ['A-1', '26B007']
    assert auto_login.db.fetch_number_ranges('receipt_company') == []                                   # eine eigene Nummer legt keinen Kreis an


def test_a_circle_that_the_form_creates_later_starts_behind_the_numbers_typed_before(server_port, auto_login):
    """Eine eigene Nummer, die zur Vorlage passt, legt keinen Kreis an – der Kreis, der danach für das Jahr entsteht, beginnt aber hinter ihr:
    Bei 0 vergäbe er „26B007“ ein zweites Mal."""
    add_receipt(server_port, auto_login, number='A-1')
    add_receipt(server_port, auto_login, number='26B007')
    add_receipt(server_port, auto_login, number='')
    assert [row[1] for row in auto_login.db.fetch_receipts()] == ['A-1', '26B007', '26B008'] and counter(auto_login.db) == 8


def test_the_form_without_a_number_and_without_any_circle_creates_the_circle_of_the_receipt_year(server_port, auto_login):
    """Wie beim Upload: Die Nummer, die der Vorschlag nicht kannte (es gibt keinen Kreis), kommt aus einem neuen Kreis des Jahres des Belegs."""
    response = add_receipt(server_port, auto_login, number='')
    assert response.status == 303
    assert [row[1] for row in auto_login.db.fetch_receipts()] == ['26B001']
    assert [row[1:] for row in auto_login.db.fetch_number_ranges('receipt_company')] == [
        ('receipt_company', 2026, 'B', '', 1, 'Belegnummern Firma', '{yy}{l}{nnn}{s}')]
    add_receipt(server_port, auto_login, number='')
    assert [row[1] for row in auto_login.db.fetch_receipts()] == ['26B001', '26B002'] and len(auto_login.db.fetch_number_ranges('receipt_company')) == 1


@pytest.mark.parametrize('bad_date', [
    pytest.param('0202-05-01', id='Jahr-202'), pytest.param('1899-12-31', id='vor-1900'), pytest.param('kein Datum', id='Text'),
    pytest.param('2026-13-45', id='kein-Kalendertag'), pytest.param('', id='leer'),
])
def test_a_date_that_is_no_valid_date_never_creates_a_circle_for_its_year(server_port, auto_login, bad_date):
    """Der Browser lässt auch „0202-05-01“ zu: Nur ein gültiges ISO-Datum der Jahre 1900–2200 bestimmt ein Belegjahr. Alles andere lehnt das Formular ab – es entsteht
    kein Beleg und kein Kreis für ein Jahr, das es nie gab."""
    refused = add_receipt(server_port, auto_login, number='', date=bad_date)
    assert (refused.status, refused.text) == (400, 'Bitte ein gültiges Belegdatum angeben.')
    assert auto_login.db.fetch_receipts() == [] and auto_login.db.fetch_number_ranges('receipt_company') == []


@pytest.mark.parametrize('number', [
    pytest.param('26B' + '9' * 25, id='25-Neunen'),
    pytest.param('26B9223372036854775807', id='groesste-64-Bit-Zahl'),
    pytest.param('26B1000000000', id='eine-ueber-der-Grenze'),
    pytest.param('26B' + '9' * 5000, id='5000-Ziffern'),
])
def test_an_own_number_beyond_any_counter_is_kept_as_typed_and_lifts_no_counter_and_is_no_error(server_port, circle, number):
    """Eine eigene Nummer, die zur Vorlage passt, hebt den Zähler auf ihre laufende Nummer – aber nur bis ``MAX_RUNNING``. Davor löste
    eine zu große Zahl einen ``OverflowError`` aus (500) und eine mit 64-Bit-Höchstwert einen Zähler am Anschlag, dessen nächster Schritt
    scheiterte."""
    assert numbering.MAX_RUNNING == 999_999_999
    response = add_receipt(server_port, circle, number=number, number_suggestion='26B001')
    assert response.status == 303 and response.headers['Location'] == '/receipts'
    assert [row[1] for row in circle.db.fetch_receipts()] == [number] and counter(circle.db) == 0
    (entry,) = created(upload(server_port, circle, ('rechnung.pdf', plain_pdf())))
    assert entry['number'] == '26B001' and counter(circle.db) == 1                                       # der Zähler läuft ganz normal weiter


def test_an_own_number_up_to_the_maximum_still_lifts_the_counter(server_port, circle):
    add_receipt(server_port, circle, number='26B999999999', number_suggestion='26B001')
    assert counter(circle.db) == 999_999_999
    (entry,) = created(upload(server_port, circle, ('rechnung.pdf', plain_pdf())))
    assert entry['number'] == '26B1000000000'                                                          # der nächste Schritt rechnet ohne Fehler weiter


def test_the_form_never_takes_a_path_and_a_missing_field_is_no_error(server_port, circle):
    response = add_receipt(server_port, circle, number='26B001', number_suggestion='26B001', path='/etc/passwd')
    assert response.status == 303 and circle.db.fetch_receipts()[0][4] == ''
    bare = post(server_port, '/add_receipt', headers={'Origin': own_origin(server_port)},
                form={'number': '26B777', 'date': DAY}, csrf=circle.csrf)                             # kein Name, keine Info
    assert bare.status == 303
    assert circle.db.fetch_receipts()[1][1:] == ('26B777', DAY, '', '', '')


def test_changing_a_receipt_by_hand_never_changes_its_stored_path(server_port, circle):
    """Das Formular schickt nie einen Pfad (ein mitgeschickter wird überhört), und eine von Hand geänderte Nummer lässt die Datei, wo sie liegt – auch
    wenn das Datum das Jahr wechselt: Nur eine unveränderte Nummer bekommt wegen des Jahres eine neue und nimmt ihre Datei mit."""
    (entry,) = created(upload(server_port, circle, ('rechnung.pdf', plain_pdf())))
    response = post(server_port, '/update_receipt', headers={'Origin': own_origin(server_port)}, csrf=circle.csrf,
                    form={'id': entry['id'], 'number': 'NEU-1', 'date': '2025-12-31', 'filename': 'neu.pdf',
                          'path': '/etc/passwd', 'info': 'Info'})
    assert response.status == 303
    row = circle.db.fetch_receipts()[0]
    assert row[1:] == ('NEU-1', '2025-12-31', 'neu.pdf', 'Belege/2026/26B001_rechnung.pdf', 'Info')   # die Datei zieht nicht um
    assert files_in(belege()) == ['2026/26B001_rechnung.pdf']


# ── Ändern: Ein Datum in einem anderen Jahr bringt dem Beleg eine neue Nummer, seine Datei zieht mit ────────────
def counters(db):
    """Die Zähler der Kreise „Belegnummern Firma“: ``{Jahr: Zähler}``."""
    return {row[2]: row[5] for row in db.fetch_number_ranges('receipt_company')}


def receipt_of_2025(db):
    """Der Kreis 2025 (Zähler 0) und ein Beleg mit Datei darin: ``(ID, '25B001', 'Belege/2025/25B001_rechnung.pdf')``."""
    db.insert_number_range('receipt_company', 2025, 'B', current_number=0)
    return db.insert_receipt_with_file('2025-12-20', 'rechnung.pdf', 'Info', b'Inhalt')


def test_a_new_date_in_another_year_gives_the_receipt_the_next_number_of_that_year_and_its_file_moves_along(tmp_db):
    receipt_id, number, relative = receipt_of_2025(tmp_db)
    assert (number, relative) == ('25B001', 'Belege/2025/25B001_rechnung.pdf')
    result = tmp_db.update_receipt(receipt_id, '25B001', '2026-01-05', 'rechnung.pdf', 'Info')
    assert result == ReceiptUpdate(found=True, number='26B001', renumbered=True, old_number='25B001', kept=None, moved=True, has_file=True)
    assert tmp_db.fetch_receipts() == [(receipt_id, '26B001', '2026-01-05', 'rechnung.pdf', 'Belege/2026/26B001_rechnung.pdf', 'Info')]
    folder = os.path.join(userctx.DATA_ROOT, 'Belege')
    assert os.listdir(os.path.join(folder, '2025')) == [] and read(os.path.join(folder, '2026', '26B001_rechnung.pdf')) == b'Inhalt'
    assert counters(tmp_db) == {2025: 0, 2026: 1}                          # 2025 hat die Nummer zurückbekommen, der Kreis 2026 entstand
    assert tmp_db.insert_receipt_with_file('2025-12-21', 'zweite.pdf', '', b'x')[1] == '25B001'        # die Nummer ist wieder frei
    assert receipt_update_message(result) == RECEIPT_RENUMBERED.format(new='26B001')                    # die Datei zog mit: kein Zusatz


def test_the_route_sends_the_note_about_the_new_number_and_the_page_shows_it_as_an_info(server_port, circle):
    (entry,) = created(upload(server_port, circle, ('rechnung.pdf', plain_pdf())))                      # 26B001, Belegdatum 2026-03-04
    response = post(server_port, '/update_receipt', headers={'Origin': own_origin(server_port)}, csrf=circle.csrf,
                    form={'id': entry['id'], 'number': '26B001', 'date': '2025-12-31', 'filename': 'rechnung.pdf', 'info': ''})
    note = RECEIPT_RENUMBERED.format(new='25B001')
    assert response.status == 303 and response.headers['Location'] == '/receipts?msg=' + quote(note, safe='')
    assert circle.db.fetch_receipts()[0][1:] == ('25B001', '2025-12-31', 'rechnung.pdf', 'Belege/2025/25B001_rechnung.pdf', '')
    assert files_in(belege()) == ['2025/25B001_rechnung.pdf'] and counters(circle.db) == {2025: 1, 2026: 0}
    assert f'appMsg({script_json(note)},"info",true)' in get(server_port, response.headers['Location']).text            # ohne Zeitgeber
    assert note not in get(server_port, '/receipts').text                                                # ohne ``msg`` keine Meldung


@pytest.mark.parametrize('why, kept, sentence', [
    pytest.param('later-number', numbering.KEPT_NOT_LAST, RECEIPT_KEPT_NOT_LAST, id='nicht-die-zuletzt-vergebene'),
    pytest.param('booking', numbering.KEPT_IN_USE, RECEIPT_KEPT_IN_USE, id='eine-Buchung-traegt-sie'),
])
def test_a_number_that_cannot_be_given_back_stays_with_the_new_date_and_the_message_says_why(tmp_db, why, kept, sentence):
    tmp_db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    receipt_id, number, relative = tmp_db.insert_receipt_with_file('2026-02-01', 'a.pdf', '', b'a')
    if why == 'later-number':
        tmp_db.insert_receipt_with_file('2026-02-02', 'b.pdf', '', b'b')                  # 26B002: Der Zähler steht nicht mehr auf 26B001
    else:
        tmp_db.insert_booking('2026-02-03', 10, document_number=number)                  # eine Buchung trägt die Nummer
    before = counters(tmp_db)
    result = tmp_db.update_receipt(receipt_id, number, '2025-12-30', 'a.pdf', '')
    assert result == ReceiptUpdate(True, number, False, number, kept, False, True)
    assert receipt_update_message(result) == sentence.format(old=number)
    assert tmp_db.get_receipt_by_id(receipt_id)[1:] == (number, '2025-12-30', 'a.pdf', relative, '')    # das Datum gilt – Nummer und Datei bleiben
    folder = os.path.join(userctx.DATA_ROOT, 'Belege')
    assert read(os.path.join(folder, '2026', '26B001_a.pdf')) == b'a' and not os.path.exists(os.path.join(folder, '2025'))
    assert counters(tmp_db) == before                                                     # kein Zähler bewegt, kein Kreis 2025


def test_a_number_changed_by_hand_wins_over_a_new_year_and_the_counters_follow_it(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    tmp_db.insert_receipt_with_file('2026-02-01', 'a.pdf', '', b'a')                      # 26B001
    receipt_id, _number, relative = tmp_db.insert_receipt_with_file('2026-02-02', 'b.pdf', '', b'b')    # 26B002, die zuletzt vergebene
    result = tmp_db.update_receipt(receipt_id, '26B010', '2025-01-02', 'b.pdf', '')       # Nummer UND Jahr geändert: die Hand gewinnt
    assert result == ReceiptUpdate(True, '26B010', False, '26B002', None, False, True)
    assert tmp_db.get_receipt_by_id(receipt_id)[1:] == ('26B010', '2025-01-02', 'b.pdf', relative, '')  # weder umnummeriert noch umgezogen
    assert counters(tmp_db) == {2026: 10}                                                 # 26B002 ging zurück, die neue Nummer hob den Zähler
    assert not tmp_db.update_receipt(receipt_id, 'ER-5', '2025-01-02', 'b.pdf', '').renumbered
    assert counters(tmp_db) == {2026: 9}                                                  # 26B010 war die zuletzt vergebene: ein Schritt zurück


def test_a_failing_commit_puts_the_moved_file_back_and_changes_nothing(tmp_db, monkeypatch):
    receipt_id, number, _relative = receipt_of_2025(tmp_db)
    before = (tmp_db.fetch_receipts(), tmp_db.fetch_number_ranges('receipt_company'))

    def connect(self):
        conn = sqlite3.connect(self.db_name, factory=CommitFails)
        conn.execute('PRAGMA foreign_keys = ON')
        return conn
    with monkeypatch.context() as patch:
        patch.setattr(Database, '_get_connection', connect)
        with pytest.raises(sqlite3.OperationalError, match='beim COMMIT'):
            tmp_db.update_receipt(receipt_id, number, '2026-01-05', 'rechnung.pdf', 'Info')
    assert (tmp_db.fetch_receipts(), tmp_db.fetch_number_ranges('receipt_company')) == before          # auch der neue Kreis ist weg
    folder = os.path.join(userctx.DATA_ROOT, 'Belege')
    assert read(os.path.join(folder, '2025', '25B001_rechnung.pdf')) == b'Inhalt' and os.listdir(os.path.join(folder, '2026')) == []


def test_a_file_that_another_receipt_points_to_stays_and_a_paper_receipt_has_none_to_leave_behind(tmp_db):
    receipt_id, number, relative = receipt_of_2025(tmp_db)
    tmp_db.insert_receipt('X-1', '2025-12-21', 'gleiche-datei.pdf', relative, '')                       # ein zweiter Beleg zeigt auf dieselbe Datei
    result = tmp_db.update_receipt(receipt_id, number, '2026-01-05', 'rechnung.pdf', 'Info')
    assert result == ReceiptUpdate(True, '26B001', True, '25B001', None, False, True)                    # umnummeriert, die Datei blieb
    assert tmp_db.get_receipt_by_id(receipt_id)[4] == relative
    assert read(os.path.join(userctx.DATA_ROOT, 'Belege', '2025', '25B001_rechnung.pdf')) == b'Inhalt'
    assert receipt_update_message(result) == RECEIPT_RENUMBERED.format(new='26B001') + RECEIPT_FILE_STAYS
    paper_id, paper_number = tmp_db.insert_receipt_entry(None, '2025-12-22', 'papier.pdf', '')
    paper = tmp_db.update_receipt(paper_id, paper_number, '2026-01-06', 'papier.pdf', '')
    assert paper == ReceiptUpdate(True, '26B002', True, '25B001', None, False, False)
    assert receipt_update_message(paper) == RECEIPT_RENUMBERED.format(new='26B002')                      # keine Datei, nichts, was liegen bliebe


def test_a_date_in_the_future_never_creates_a_circle_for_a_year_that_has_not_begun(tmp_db):
    tmp_db.insert_receipt_entry(None, '2062-05-01', 'papier.pdf', '')                                    # das laufende Jahr ist 2026 (``fixed_day``)
    assert counters(tmp_db) == {2026: 1} and tmp_db.fetch_receipts()[0][1] == '26B001'
    assert tmp_db.peek_next_number('receipt_company', 2062)[0] == '26B002'


def test_a_suffix_that_ends_with_a_blank_does_not_stop_the_counter(tmp_db):
    """Die Maske schickt den Vorschlag zurück: Er muss die Nummer sein, die der Kreis vergibt – sonst bliebe der Zähler stehen, und der nächste Beleg bekäme sie noch einmal."""
    tmp_db.insert_number_range('receipt_company', 2026, 'B', prefix='_X ')
    for number in ('26B001_X', '26B002_X'):
        assert tmp_db.peek_next_number('receipt_company', 2026)[0] == number
        receipt_id, given = tmp_db.insert_receipt_entry(number, DAY, 'a.pdf', '')
        assert given == number
    assert counters(tmp_db) == {2026: 2}
    tmp_db.delete_receipt(receipt_id)
    assert counters(tmp_db) == {2026: 1}                                                                 # die letzte kommt zurück


def test_a_template_without_a_year_gets_no_second_circle_and_counts_on(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2025, 'B', current_number=5, number_format='{l}{nnn}')
    assert tmp_db.insert_receipt_entry(None, DAY, 'a.pdf', '')[1] == 'B006'                              # der Tag liegt in 2026
    assert counters(tmp_db) == {2025: 6} and tmp_db.peek_next_number('receipt_company', 2026)[0] == 'B007'


# ── Ein neuer Kreis beginnt hinter den Nummern, die schon zu seiner Vorlage passen ─────────────────────────
def _circle_deleted(db):
    """Der Kreis 2026 ist gelöscht, seine Belege tragen „26B001“ und „26B002“ weiter."""
    db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    db.insert_receipt_entry(None, DAY, 'a.pdf', '')
    db.insert_receipt_entry(None, DAY, 'b.pdf', '')
    db.delete_number_range(db.fetch_number_ranges('receipt_company')[0][0])
    return 2


def _circle_moved_to_another_year(db):
    """Der Kreis 2026 wurde auf 2027 umgestellt; „26B001“ und „26B002“ stehen weiter an den Belegen."""
    db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    db.insert_receipt_entry(None, DAY, 'a.pdf', '')
    db.insert_receipt_entry(None, DAY, 'b.pdf', '')
    circle = db.fetch_number_ranges('receipt_company')[0][0]
    db.update_number_range(circle, 2027, 'B', current_number=2)
    return 2


def _number_typed_by_hand_when_changing(db):
    paper, _number = db.insert_receipt_entry('A-1', DAY, 'papier.pdf', '')
    db.update_receipt(paper, '26B007', DAY, 'papier.pdf', '')                  # es gibt keinen Kreis 2026, den die Nummer heben könnte
    return 7


def _own_number_of_the_form(db):
    db.insert_receipt_entry('26B005', DAY, 'papier.pdf', '')
    return 5


def _booking(db):
    db.insert_booking(DAY, 10, document_number='26B009')
    return 9


def _booking_and_receipt_with_blanks_and_the_highest_of_them(db):
    db.insert_booking(DAY, 10, document_number='  26B004\t')
    db.insert_receipt(' 26B011 ', DAY, 'von-hand.pdf', '', '')
    db.insert_booking(DAY, 10, document_number='26B003')
    return 11


def _numbers_that_do_not_fit(db):
    """Nichts davon passt zur Vorlage des Kreises 2026 (Jahr, Buchstabe, Aufbau, Größe): Nur „26B002“ zählt."""
    for number in ('26F020', '24B050', 'X26B030', '26B031X', '26b040', 'ER-9', '26B' + '9' * 25, ''):
        db.insert_receipt(number, DAY, 'x.pdf', '', '')
    db.insert_booking(DAY, 10, document_number='26B002')
    return 2


@pytest.mark.parametrize('setup', [
    pytest.param(_circle_deleted, id='Kreis-gelöscht'),
    pytest.param(_circle_moved_to_another_year, id='Kreis-auf-anderes-Jahr-umgestellt'),
    pytest.param(_number_typed_by_hand_when_changing, id='Nummer-von-Hand-beim-Ändern'),
    pytest.param(_own_number_of_the_form, id='eigene-Nummer-im-Formular'),
    pytest.param(_booking, id='Beleg-Nr.-einer-Buchung'),
    pytest.param(_booking_and_receipt_with_blanks_and_the_highest_of_them, id='Leerraum-und-die-höchste-zählt'),
    pytest.param(_numbers_that_do_not_fit, id='was-nicht-passt-zählt-nicht'),
])
def test_a_new_circle_starts_behind_the_numbers_that_already_fit_its_template(tmp_db, setup):
    """Ein Kreis, der für ein Jahr neu entsteht, beginnt bei der größten laufenden Nummer, die ein Beleg oder eine Buchung schon zu seiner Vorlage
    trägt – bei 0 vergäbe er sie ein zweites Mal. Der Vorschlag (``peek_next_number``) rechnet vorher genauso; ein wirklich neues Jahr beginnt bei 1."""
    last = setup(tmp_db)
    expected = f'26B{last + 1:03d}'
    assert 2026 not in counters(tmp_db)
    assert tmp_db.peek_next_number('receipt_company', 2026) == (expected, 'new:2026')
    assert 2026 not in counters(tmp_db)                                                                  # das Ansehen legt nichts an
    assert tmp_db.insert_receipt_entry(None, DAY, 'neu.pdf', '')[1] == expected
    assert counters(tmp_db)[2026] == last + 1
    assert tmp_db.insert_receipt_entry(None, '2025-12-20', 'neu.pdf', '')[1] == '25B001'                  # ein Jahr, in dem noch nichts steht: bei 1


def test_numbers_that_are_no_valid_text_do_not_break_the_start_of_a_new_circle(tmp_db):
    """Eine Beleg-Nr. mit ungültigem UTF-8 oder als Zahl (nur per SQL-Konsole möglich) bricht weder Vorschlag noch Anlegen ab: Gelesen wird als
    BLOB, ein ungültiges Byte wird ersetzt und passt dann nicht zur Vorlage; eine gültige Nummer daneben zählt weiter."""
    conn = sqlite3.connect(tmp_db.db_name)
    conn.execute("INSERT INTO Documents (Number, Date, Filename, Path, Info) VALUES (CAST(X'323642FF3033' AS TEXT), ?, 'a.pdf', '', '')",
                 (DAY,))
    conn.execute("INSERT INTO Documents (Number, Date, Filename, Path, Info) VALUES (26, ?, 'b.pdf', '', '')", (DAY,))
    conn.commit()
    conn.close()
    tmp_db.insert_booking(DAY, 10, document_number='26B004')
    assert tmp_db.peek_next_number('receipt_company', 2026) == ('26B005', 'new:2026')
    assert tmp_db.insert_receipt_entry(None, DAY, 'neu.pdf', '')[1] == '26B005' and counters(tmp_db)[2026] == 5


def test_a_template_with_the_counter_first_has_no_prefix_to_narrow_the_search_and_still_counts_what_fits(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2025, 'B', current_number=3, number_format='{nnn}/{yyyy}')
    tmp_db.insert_receipt('004/2026', DAY, 'von-hand.pdf', '', '')
    tmp_db.insert_booking(DAY, 10, document_number='007/2026')
    tmp_db.insert_receipt('009/2025', DAY, 'anderes-jahr.pdf', '', '')
    assert tmp_db.peek_next_number('receipt_company', 2026) == ('008/2026', 'new:2026')
    assert tmp_db.insert_receipt_entry(None, DAY, 'neu.pdf', '')[1] == '008/2026' and counters(tmp_db) == {2025: 3, 2026: 8}


def test_a_blank_before_the_counter_does_not_hide_the_numbers_that_fit(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2025, 'B', prefix=' ', number_format='{s}{nnn}/{yyyy}')
    tmp_db.insert_receipt('004/2026', DAY, 'von-hand.pdf', '', '')
    assert tmp_db.peek_next_number('receipt_company', 2026) == ('005/2026', 'new:2026')


# ── Umnummerieren: in der Reihe des Belegs, mit dem Zähler des Zielkreises, die Datei mit ─────────────────────
@pytest.mark.parametrize('letter, suffix', [
    pytest.param('F', '', id='anderer-Buchstabe'), pytest.param('B', '_X', id='anderer-Zusatz')])
def test_a_second_circle_of_the_new_year_with_another_letter_or_suffix_is_not_the_series_of_the_receipt(tmp_db, letter, suffix):
    receipt_id, number, _relative = receipt_of_2025(tmp_db)
    tmp_db.insert_number_range('receipt_company', 2026, letter, prefix=suffix, current_number=5)
    result = tmp_db.update_receipt(receipt_id, number, '2026-01-05', 'rechnung.pdf', 'Info')
    assert (result.number, result.renumbered) == ('26B001', True)                                         # Buchstabe B ohne Zusatz: die eigene Reihe
    assert {(row[2], row[3], row[4]): row[5] for row in tmp_db.fetch_number_ranges('receipt_company')} == {
        (2025, 'B', ''): 0, (2026, 'B', ''): 1, (2026, letter, suffix): 5}                                 # der andere Kreis bleibt, wie er ist


def test_a_receipt_that_goes_to_the_next_year_and_back_leaves_the_counters_as_they_were(tmp_db):
    receipt_id, number, _relative = receipt_of_2025(tmp_db)
    forth = tmp_db.update_receipt(receipt_id, number, '2026-01-05', 'rechnung.pdf', 'Info')
    assert (forth.number, counters(tmp_db)) == ('26B001', {2025: 0, 2026: 1})
    back = tmp_db.update_receipt(receipt_id, forth.number, '2025-12-21', 'rechnung.pdf', 'Info')
    assert (back.renumbered, back.number, back.old_number) == (True, '25B001', '26B001')
    assert counters(tmp_db) == {2025: 1, 2026: 0} and len(tmp_db.fetch_number_ranges('receipt_company')) == 2     # dieselbe Nummer, keine Lücke, kein zweiter Kreis
    folder = os.path.join(userctx.DATA_ROOT, 'Belege')
    assert read(os.path.join(folder, '2025', '25B001_rechnung.pdf')) == b'Inhalt' and os.listdir(os.path.join(folder, '2026')) == []


def test_a_circle_of_the_new_year_without_a_counter_leaves_everything_as_it_was_and_says_so(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2025, 'B', current_number=0)
    tmp_db.insert_number_range('receipt_company', 2026, 'B', number_format='{yy}{l}')                    # eine Vorlage ohne Zähler
    receipt_id, number, relative = tmp_db.insert_receipt_with_file('2025-12-20', 'rechnung.pdf', 'Info', b'Inhalt')
    before = tmp_db.fetch_number_ranges('receipt_company')
    result = tmp_db.update_receipt(receipt_id, number, '2026-01-05', 'rechnung.pdf', 'Info')
    assert result == ReceiptUpdate(True, number, False, number, numbering.KEPT_NO_COUNTER, False, True)
    assert receipt_update_message(result) == RECEIPT_KEPT_NO_COUNTER.format(old=number) == (
        'Die Nummer 25B001 bleibt: Der Nummernkreis des neuen Jahres liefert keine Nummer.')
    assert tmp_db.fetch_number_ranges('receipt_company') == before                                       # der Zähler des alten Kreises ist wieder da, kein Kreis entstand
    assert tmp_db.get_receipt_by_id(receipt_id)[1:] == (number, '2026-01-05', 'rechnung.pdf', relative, 'Info')   # nur das Datum gilt
    assert read(os.path.join(userctx.DATA_ROOT, 'Belege', '2025', '25B001_rechnung.pdf')) == b'Inhalt'


@pytest.mark.parametrize('new_date', [
    pytest.param('kein Datum', id='Text'), pytest.param('2026-13-45', id='kein-Kalendertag'), pytest.param('', id='leer'),
    pytest.param('0202-05-01', id='Jahr-202'), pytest.param('2026-3-4', id='nicht-ISO')])
def test_a_date_that_is_no_date_changes_nothing_but_the_date(tmp_db, new_date):
    tmp_db.insert_number_range('receipt_company', 2026, 'B', current_number=0)
    receipt_id, number, relative = tmp_db.insert_receipt_with_file('2026-02-01', 'a.pdf', '', b'a')
    result = tmp_db.update_receipt(receipt_id, number, new_date, 'a.pdf', '')
    assert result == ReceiptUpdate(True, number, False, number, None, False, True)                       # weder umnummeriert noch ein Hinweis
    assert tmp_db.get_receipt_by_id(receipt_id)[1:] == (number, new_date, 'a.pdf', relative, '') and counters(tmp_db) == {2026: 1}


def test_a_date_in_the_future_moves_the_file_to_the_folder_of_the_date_but_numbers_in_the_current_year(tmp_db):
    """Ein Datum in der Zukunft legt nie einen Kreis für ein Jahr an, das noch nicht begonnen hat: Die Nummer kommt aus dem Kreis des laufenden Jahres
    (2026). Die Datei folgt dem neuen Datum – wie beim Upload –, nicht dem Jahr des Kreises: Ordner 2062. Liegt der Beleg schon im Kreis
    des laufenden Jahres, bleibt alles, wie es ist."""
    receipt_id, number, _relative = receipt_of_2025(tmp_db)
    result = tmp_db.update_receipt(receipt_id, number, '2062-05-01', 'rechnung.pdf', 'Info')
    assert (result.number, result.moved) == ('26B001', True) and counters(tmp_db) == {2025: 0, 2026: 1}
    assert tmp_db.get_receipt_by_id(receipt_id)[4] == 'Belege/2062/26B001_rechnung.pdf'
    again = tmp_db.update_receipt(receipt_id, '26B001', '2063-01-01', 'rechnung.pdf', 'Info')               # derselbe Kreis, wieder ein Datum in der Zukunft
    assert again == ReceiptUpdate(True, '26B001', False, '26B001', None, False, True) and counters(tmp_db) == {2025: 0, 2026: 1}


# ── Die Datei zieht nicht um: Der Beleg wird trotzdem umnummeriert, sie bleibt an ihrem Platz ─────────────────
def refuse_replace(source, target):
    raise PermissionError(13, 'Permission denied (Test)', str(target))


def refuse_folder(year):
    raise receipt_files.UnsafeFolder('Der Jahresordner der Belege ist ein Link.')


@pytest.mark.parametrize('how', [
    pytest.param('link', id='Zielordner-ist-ein-Link'),
    pytest.param('unsafe-folder', id='year_folder-lehnt-ab'),
    pytest.param('replace', id='os.replace-scheitert'),
])
def test_a_file_that_cannot_be_moved_stays_where_it_is_and_the_receipt_is_renumbered_all_the_same(tmp_db, tmp_path, monkeypatch, capsys, how):
    receipt_id, number, relative = receipt_of_2025(tmp_db)
    folder = os.path.join(userctx.DATA_ROOT, 'Belege')
    outside = tmp_path / 'fremd'
    if how == 'link':
        outside.mkdir()
        make_symlink(outside, os.path.join(folder, '2026'))                         # ohne Recht für Links (Windows) entfällt dieser Fall
    with monkeypatch.context() as patch:
        if how == 'unsafe-folder':
            patch.setattr(receipt_files, 'year_folder', refuse_folder)
        elif how == 'replace':
            patch.setattr(os, 'replace', refuse_replace)
        result = tmp_db.update_receipt(receipt_id, number, '2026-01-05', 'rechnung.pdf', 'Info')
    assert result == ReceiptUpdate(True, '26B001', True, '25B001', None, False, True)
    assert receipt_update_message(result) == RECEIPT_RENUMBERED.format(new='26B001') + RECEIPT_FILE_STAYS
    assert tmp_db.get_receipt_by_id(receipt_id)[1:] == ('26B001', '2026-01-05', 'rechnung.pdf', relative, 'Info')   # der Pfad bleibt
    assert read(os.path.join(folder, '2025', '25B001_rechnung.pdf')) == b'Inhalt'
    if how == 'link':
        assert os.listdir(outside) == []                                            # hinter dem Link entstand nichts
    elif how == 'replace':
        assert os.listdir(os.path.join(folder, '2026')) == []                       # der Platzhalter von ``reserve_name`` ist weg
    assert 'zieht nicht mit der neuen Nummer um' in capsys.readouterr().err         # der Grund steht nur im Server-Log


@pytest.mark.parametrize('what', [pytest.param('file', id='die-Datei-ist-ein-Link'), pytest.param('folder', id='der-Jahresordner-ist-ein-Link')])
def test_a_file_that_is_a_link_or_lies_in_a_folder_that_is_a_link_does_not_move(tmp_db, tmp_path, what):
    receipt_id, number, relative = receipt_of_2025(tmp_db)
    folder = os.path.join(userctx.DATA_ROOT, 'Belege')
    real = tmp_path / 'echt'
    stored = os.path.join(folder, '2025', '25B001_rechnung.pdf')
    if what == 'file':
        real.mkdir()
        os.replace(stored, real / 'datei.pdf')
        make_symlink(real / 'datei.pdf', stored)
        content = real / 'datei.pdf'
    else:
        os.replace(os.path.join(folder, '2025'), real)
        make_symlink(real, os.path.join(folder, '2025'))
        content = real / '25B001_rechnung.pdf'
    result = tmp_db.update_receipt(receipt_id, number, '2026-01-05', 'rechnung.pdf', 'Info')
    assert result == ReceiptUpdate(True, '26B001', True, '25B001', None, False, True)
    assert tmp_db.get_receipt_by_id(receipt_id)[4] == relative and not os.path.exists(os.path.join(folder, '2026'))
    assert read(content) == b'Inhalt'


def test_the_check_whether_the_file_may_move_runs_before_the_write_lock_and_counts_only_while_the_path_is_unchanged(tmp_db, monkeypatch):
    """``movable_path`` liest alle Pfade der Belege: Es läuft VOR der Schreibsperre (ein anderer Schreiber kommt währenddessen durch) und gilt
    in der Transaktion nur, solange der Pfad derselbe ist – hat ihn jemand dazwischen geändert, zieht nichts um."""
    receipt_id, number, relative = receipt_of_2025(tmp_db)
    other_path, probes, real = 'Belege/2025/anderer-Name.pdf', [], receipt_files.movable_path

    def probing(db, path, own_id):
        other = sqlite3.connect(tmp_db.db_name, timeout=0)                           # wartet nicht: gesperrt heißt sofort ein Fehler
        try:
            other.execute('BEGIN IMMEDIATE')
            probes.append('frei')
            other.execute('UPDATE Documents SET Path = ? WHERE ID = ?', (other_path, own_id))      # eine Änderung zwischen Prüfung und Transaktion
            other.commit()
        except sqlite3.OperationalError:
            probes.append('gesperrt')
        finally:
            other.close()
        return real(db, path, own_id)
    monkeypatch.setattr(receipt_files, 'movable_path', probing)
    result = tmp_db.update_receipt(receipt_id, number, '2026-01-05', 'rechnung.pdf', 'Info')
    assert probes == ['frei']
    assert result == ReceiptUpdate(True, '26B001', True, '25B001', None, False, True)               # umnummeriert, aber die Datei blieb
    assert tmp_db.get_receipt_by_id(receipt_id)[4] == other_path
    assert read(os.path.join(userctx.DATA_ROOT, 'Belege', '2025', '25B001_rechnung.pdf')) == b'Inhalt'
    probes.clear()
    tmp_db.update_receipt(receipt_id, '26B001', '2026-02-02', 'rechnung.pdf', 'Info')               # dasselbe Jahr: die Prüfung entfällt ganz
    assert probes == []


def test_the_message_of_the_list_page_is_escaped_cut_to_500_characters_and_stays_until_it_is_clicked_away(server_port, auto_login):
    hostile = '</script><img src=x onerror=alert(1)>'
    text = hostile + 'x' * 600
    page = get(server_port, '/receipts?msg=' + quote(text, safe='')).text
    assert hostile not in page and '<img src=x' not in page and Dom(page).all('img') == []
    assert app_msg_arguments(Dom(page)) == [text[:500], 'info', True]                                    # maskiert, gekürzt, ohne Zeitgeber
    assert not [s for s in Dom(get(server_port, '/receipts').text).scripts if 'function(){appMsg(' in s]       # ohne ``msg`` keine Meldung


READ_SENTENCE = 'Beleg hochgeladen. Das Datum stammt aus der Datei – bitte Datum und Nummer prüfen.'
UPLOAD_DAY_SENTENCE = ('Beleg hochgeladen. Das Datum ließ sich nicht aus der Datei lesen, eingesetzt ist der Tag des Uploads – '
                       'bitte prüfen.')
YEAR_SENTENCE = ('Liegt das Datum in einem anderen Jahr, vergibt die App beim Speichern die Nummer neu, '
                 'sofern der Nummernkreis nach Jahren zählt.')


def test_the_page_of_a_receipt_says_where_the_date_comes_from_after_a_single_upload(server_port, circle):
    """Die Belege-Seite öffnet den Beleg einer einzelnen Datei mit ``uploaded=1&date_read=0|1``: Über dem Formular steht ein fester Satz (der zum
    Tag des Uploads in Warnfarbe) mit dem Hinweis zum Jahr. Jeder andere Wert zeigt nichts."""
    (entry,) = created(upload(server_port, circle, ('rechnung.pdf', plain_pdf())))
    path = f"/receipts/edit?id={entry['id']}"
    read_page = get(server_port, path + '&uploaded=1&date_read=1').text
    day_page = get(server_port, path + '&uploaded=1&date_read=0').text
    assert f'<p>{READ_SENTENCE} {YEAR_SENTENCE}</p>' in read_page and UPLOAD_DAY_SENTENCE not in read_page
    assert f'<p class="warnColor">{UPLOAD_DAY_SENTENCE} {YEAR_SENTENCE}</p>' in day_page and READ_SENTENCE not in day_page
    for page in (read_page, day_page):
        assert page.index('<h1>Beleg bearbeiten</h1>') < page.index('Beleg hochgeladen.') < page.index('action="/update_receipt"')
    for query in ('', '&uploaded=1', '&date_read=1', '&uploaded=0&date_read=1', '&uploaded=2&date_read=1', '&uploaded=true&date_read=1',
                  '&uploaded=01&date_read=1', '&uploaded=1&date_read=2', '&uploaded=1&date_read=', '&uploaded=1&date_read=yes',
                  '&uploaded=&date_read=0'):
        page = get(server_port, path + query)
        assert page.status == 200 and 'Beleg hochgeladen.' not in page.text and YEAR_SENTENCE not in page.text, query


def test_the_receipt_form_has_no_path_field_and_names_the_file_as_text(server_port, circle):
    (entry,) = created(upload(server_port, circle, ('rechnung.pdf', plain_pdf())))
    page = get(server_port, '/receipts').text
    assert Dom(page).all('input') and not [a for a in Dom(page).all('input') if a.get('name') == 'path']
    row = next(a for a in Dom(page).all('tr') if 'receipt-row' in a.get('class', '').split())
    assert row['data-file'] == '26B001_rechnung.pdf' and 'data-path' not in row
    assert 'Belege/2026' not in page and admin_dir() not in page             # der Pfad steht nirgends auf der Seite
    edit = get(server_port, f"/receipts/edit?id={entry['id']}").text
    assert 'Datei:' in edit and '26B001_rechnung.pdf' in edit and not [a for a in Dom(edit).all('input') if a.get('name') == 'path']
