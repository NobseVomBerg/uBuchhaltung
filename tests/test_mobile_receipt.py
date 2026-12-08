# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die mobile Beleg-Seite, Stufe 3 (``docs/regeln/mobil.md``, Abschnitt „Beleg (/m/receipt)“): ``GET /m/receipt``.

* Die Seite ist nur GET und schreibt nichts: zwei Dateifelder (Foto mit ``capture``, Datei mit ``multiple``), ein Statuskasten, der Ergebnisbereich
  und die Grenzen (``RECEIPT_LIMITS``). Ohne Sitzung führt sie nach ``/login?m=1``, ohne Konto nach ``/setup`` (wie ``/m``).
* Es gibt keine neue POST-Route: Das feste Skript der Seite nutzt ``POST /receipts/upload`` und ``POST /receipts/read``. Es enthält keinen
  Wert vom Server, setzt Text nur über ``textContent``/``createElement`` und kennt nur ``var`` und ``function``.
* Im Demo-Modus steht der feste Satz ``RECEIPTS_DEMO_REFUSED`` statt der Dateifelder, ohne Skript der Seite.
* Jede Klasse der Seite (und des Skripts) steht in ``mobil.css``.

Echter Server (Fixture ``server_port``); Namen und Dateien sind erfundene Testwerte, „heute“ ist ein festes Datum.
"""
import contextlib
import html as html_lib
import json
import os
import re
import sqlite3
from types import SimpleNamespace

import pytest

import auth
import demo
import userctx
from db import numbering
from server import pages_mobile, receipt_files
from server.pages_mobile import RECEIPT, RECEIPT_LIMITS, PageMobileReceipt
from server.upload_handler import RECEIPTS_DEMO_REFUSED
from tests import installation
from tests.entry_form_helpers import bank_account
from tests.http_client import get, own_origin, post, send
from version import APP_VERSION

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = '2026-03-04'
HEIC_SENTENCE = 'Dieses Fotoformat (HEIC) lässt sich nicht anzeigen und nicht lesen – nicht hochgeladen. Bitte als JPG aufnehmen.'


# ── Hilfen ───────────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    """Der Tag des Uploads und das laufende Jahr sind fest."""
    monkeypatch.setattr(receipt_files, '_today', lambda: DAY)
    monkeypatch.setattr(numbering, '_current_year', lambda: 2026)


@pytest.fixture
def site():
    """Installation mit Passwort (keine automatische Anmeldung), eine Sitzung des Administrators, ein Bankkonto."""
    installation.set_up(auto_login=False)
    db = installation.open_db(installation.ADMIN)
    bank_account(db, 'Giro-Eins', 1800)
    token = auth.create_session(installation.ADMIN)
    return SimpleNamespace(db=db, token=token, csrf=auth.csrf_for(token), headers={'Cookie': f'session={token}'})


@pytest.fixture
def demo_site(monkeypatch):
    """Nur Demodaten, Variable gesetzt: Jeder Besucher arbeitet als ``demo`` (keine Anmeldung)."""
    monkeypatch.setenv(demo.ENV_VAR, '1')
    userctx.set_mode('multi')
    auth.create_user('demo', installation.PASSWORD, is_admin=False, allow_reserved=True)
    db = installation.open_db('demo')
    bank_account(db, 'Giro-Eins', 1800)
    with open(os.path.join(userctx.DATA_ROOT, 'users', 'demo', demo.MARKER_FILE), 'w', encoding='utf-8') as handle:
        handle.write('x')
    return SimpleNamespace(db=db, csrf=auth.csrf_for('auto-login:demo'))


def page(port, headers=None):
    resp = get(port, RECEIPT, headers)
    assert resp.status == 200, resp.status
    return resp.text


def script_blocks(text):
    return re.findall(r'<script>.*?</script>', text, re.S)


def page_script(text):
    """Der Block der Seite: der letzte Skriptblock (der erste gehört dem Gerüst)."""
    return script_blocks(text)[-1]


def count_documents(db):
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT COUNT(*) FROM Documents').fetchone()[0]


def multipart(filename, content):
    boundary = 'GRENZE1234567890'
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{filename}"\r\n'
            'Content-Type: application/octet-stream\r\n\r\n').encode('utf-8') + content + f'\r\n--{boundary}--\r\n'.encode()
    return f'multipart/form-data; boundary={boundary}', body


def upload(port, csrf, headers=None, filename='rechnung.pdf', content=b'%PDF-1.4\nEine kleine Rechnung Nr. 4711\n%%EOF\n'):
    content_type, body = multipart(filename, content)
    sent = {'Origin': own_origin(port), 'Content-Type': content_type, **(headers or {})}
    if csrf:
        sent['X-CSRF-Token'] = csrf
    return send(port, 'POST', '/receipts/upload', sent, body)


def css_classes(css):
    """Die Klassen aus den Auswahlen von ``mobil.css`` (ohne Kommentare und ohne Inhalt der Blöcke)."""
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    selectors = re.sub(r'\{[^{}]*\}', ';', css)
    return set(re.findall(r'\.([A-Za-z_][\w-]*)', selectors))


def read_css():
    with open(os.path.join(PROJECT_ROOT, 'static', 'mobil.css'), encoding='utf-8') as handle:
        return handle.read()


# ── 1. Die Seite ─────────────────────────────────────────────────────────────
def test_the_receipt_page_is_the_mobile_shell_with_its_title(server_port, site):
    text = page(server_port, site.headers)
    assert f'/mobil.css?v={APP_VERSION}' in text and 'buch.css' not in text
    assert "<meta name='viewport'" in text
    assert '<title>uBuchhaltung – Beleg</title>' in text
    assert '<h1>Beleg</h1>' in text


def test_the_camera_field_takes_one_photo_from_the_camera(server_port, site):
    text = page(server_port, site.headers)
    tag = re.search(r"<input type='file' id='mCamera'[^>]*>", text).group(0)
    assert "accept='image/*'" in tag and "capture='environment'" in tag
    assert 'multiple' not in tag


def test_the_file_field_takes_several_pdf_image_or_xml_files(server_port, site):
    text = page(server_port, site.headers)
    tag = re.search(r"<input type='file' id='mFiles'[^>]*>", text).group(0)
    accept = re.search(r"accept='([^']*)'", tag).group(1)
    assert 'application/pdf' in accept and 'image/*' in accept and '.xml' in accept
    assert re.search(r'\bmultiple\b', tag) and 'capture' not in tag


def test_the_page_has_exactly_two_file_fields(server_port, site):
    assert page(server_port, site.headers).count("<input type='file'") == 2


def test_the_status_box_is_hidden_and_the_result_area_is_there(server_port, site):
    text = page(server_port, site.headers)
    assert re.search(r"<div id='mUploadStatus'[^>]*\bhidden>", text)
    assert "<div id='mUploadResults'></div>" in text


def test_all_four_limits_stand_there_escaped():
    assert len(RECEIPT_LIMITS) == 4
    text = PageMobileReceipt()
    for sentence in RECEIPT_LIMITS:
        assert f'<li>{html_lib.escape(sentence, quote=True)}</li>' in text


def test_the_limits_stand_on_the_served_page(server_port, site):
    text = page(server_port, site.headers)
    for sentence in RECEIPT_LIMITS:
        assert html_lib.escape(sentence, quote=True) in text


def test_the_page_shows_no_style_attribute(server_port, site):
    assert 'style=' not in page(server_port, site.headers)


# ── 2. Ohne Sitzung, ohne Konto ──────────────────────────────────────────────
def test_the_page_without_a_session_leads_to_the_mobile_login(server_port):
    installation.set_up(auto_login=False)
    bank_account(installation.open_db(installation.ADMIN), 'Giro-Eins', 1800)
    resp = get(server_port, RECEIPT)
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'


def test_a_fresh_database_leads_to_the_setup(server_port):
    installation.set_up(auto_login=False)
    token = auth.create_session(installation.ADMIN)
    installation.open_db(installation.ADMIN)                          # ohne Konto
    resp = get(server_port, RECEIPT, {'Cookie': f'session={token}'})
    assert resp.status == 303 and resp.headers['Location'] == '/setup'


# ── 3. Kein Schreibweg an der Seite ──────────────────────────────────────────
def test_posting_to_the_page_gives_no_page_and_creates_no_receipt(server_port, site):
    before = count_documents(site.db)
    resp = post(server_port, RECEIPT, headers={**site.headers, 'Origin': own_origin(server_port)}, form={'x': '1'}, csrf=site.csrf)
    assert resp.status == 404                  # kein Weg `POST /m/receipt`: wie jede unbekannte Adresse unter /m
    assert count_documents(site.db) == before


# ── 4. Die Knopfleiste ───────────────────────────────────────────────────────
@pytest.mark.parametrize('path', ['/m', RECEIPT])
def test_the_button_bar_shows_both_links(server_port, site, path):
    resp = get(server_port, path, site.headers)
    assert resp.status == 200
    assert re.search(r"<a class='mButton mPrimary' href='/m'>Kennzahlen</a>", resp.text)
    assert re.search(r"<a class='mButton mPrimary' href='/m/receipt'>Beleg</a>", resp.text)


def test_the_mobile_login_page_shows_no_button_bar(server_port):
    installation.set_up(auto_login=False)
    resp = get(server_port, '/login?m=1')
    assert resp.status == 200
    assert 'mNav' not in resp.text and "href='/m/receipt'" not in resp.text and "href='/m'" not in resp.text


# ── 5. Demo-Modus ────────────────────────────────────────────────────────────
def test_in_the_demo_mode_the_page_shows_the_refusal_and_no_upload(server_port, demo_site):
    text = page(server_port)
    assert html_lib.escape(RECEIPTS_DEMO_REFUSED, quote=True) in text
    assert "<input type='file'" not in text and 'type="file"' not in text
    assert '/receipts/upload' not in text and '/receipts/read' not in text
    assert len(script_blocks(text)) == 1 and pages_mobile._RECEIPT_JS not in text
    assert f"<div class='mBanner'>{pages_mobile._esc(demo.BANNER_TEXT)}</div>" in text


def test_in_the_demo_mode_the_upload_route_stays_closed(server_port, demo_site):
    resp = upload(server_port, demo_site.csrf)
    assert resp.status == 403
    assert count_documents(demo_site.db) == 0


# ── 6. Automatische Anmeldung ────────────────────────────────────────────────
def test_with_the_automatic_login_the_page_is_there(server_port, auto_login):
    bank_account(auto_login.db, 'Giro-Eins', 1800)
    resp = get(server_port, RECEIPT)
    assert resp.status == 200 and "id='mCamera'" in resp.text
    assert f"<meta name='csrf-token' content='{auto_login.csrf}'>" in resp.text


# ── 7. Das Skript ────────────────────────────────────────────────────────────
@pytest.fixture
def script(server_port, site):
    return page_script(page(server_port, site.headers))


def test_the_served_script_is_the_fixed_text(script):
    assert script == pages_mobile._RECEIPT_JS


@pytest.mark.parametrize('word', ['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('])
def test_the_script_never_writes_markup_or_code(script, word):
    assert word not in script


def test_the_script_sets_text_only_through_text_content_and_create_element(script):
    assert 'textContent' in script and 'createElement' in script


@pytest.mark.parametrize('word', ['let ', 'const ', '=>'])
def test_the_script_knows_only_var_and_function(script, word):
    assert word not in script
    assert 'var ' in script and 'function' in script


def test_the_script_names_only_the_routes_and_the_login(script):
    """Hochladen und Lesen eines Belegs, dazu die Nachfrage nach dem Satz einer Ablehnung, die der Browser nicht zu sehen bekam (nur lesend)."""
    quoted = {match.group(2) for match in re.finditer(r"""(['"])(/[^'"]*)\1""", script)}
    assert quoted == {'/receipts/upload', '/receipts/read', '/wiso/fdb-upload-result', '/login'}


def test_the_script_sends_the_token_as_a_header(script):
    assert re.search(r"setRequestHeader\('X-CSRF-Token', token\)", script)


def test_the_script_takes_the_token_from_the_meta_tag(script):
    assert 'meta[name="csrf-token"]' in script


def test_the_heic_check_goes_by_extension_and_by_type(script):
    check = re.search(r'function isHeic\(file\) \{.*?\n  \}', script, re.S).group(0)
    assert re.search(r'\\\.\(heic\|heif\)\$', check)                  # Endung
    assert re.search(r'image\\/\(heic\|heif\)', check)                # Typ
    assert 'file.name' in check and 'file.type' in check


def test_the_heic_refusal_sentence_is_in_the_script(script):
    assert HEIC_SENTENCE in script


def test_the_note_to_check_at_the_pc_is_in_the_script(script):
    assert 'Bitte am PC prüfen.' in script


def test_the_script_is_the_same_for_two_users_and_tokens(monkeypatch):
    blocks = []
    for user, token in (('anna', 'token-eins'), ('bernd', 'token-zwei')):
        monkeypatch.setattr(userctx, 'get_user', lambda user=user: user)
        monkeypatch.setattr(userctx, 'get_csrf_token', lambda token=token: token)
        text = PageMobileReceipt()
        assert f"content='{token}'" in text and user in text          # Gegenprobe: Benutzer und Token stehen im Gerüst
        blocks.append(page_script(text))
    assert blocks[0] == blocks[1]
    assert 'anna' not in blocks[0] and 'token-eins' not in blocks[0] and 'token-zwei' not in blocks[0]


# ── 8. Der Weg des Skripts über HTTP ─────────────────────────────────────────
def test_the_way_of_the_script_uploads_and_then_reads_one_receipt(server_port, site):
    resp = upload(server_port, site.csrf, site.headers)
    assert resp.status == 200, resp.text
    data = json.loads(resp.text)
    assert data['success'] is True
    entry = data['files'][0]
    assert entry['status'] == 'created' and isinstance(entry['id'], int)
    assert count_documents(site.db) == 1
    read = send(server_port, 'POST', '/receipts/read',
                {**site.headers, 'Origin': own_origin(server_port), 'Content-Type': 'application/json', 'X-CSRF-Token': site.csrf},
                json.dumps({'documentId': entry['id']}))
    assert read.status == 200, read.text
    answer = json.loads(read.text)
    assert answer['success'] is True
    assert isinstance(answer['reading']['statusLabel'], str) and answer['reading']['statusLabel']


def test_an_upload_without_the_token_header_is_refused_and_creates_no_receipt(server_port, site):
    resp = upload(server_port, None, site.headers)
    assert resp.status == 403
    assert count_documents(site.db) == 0


# ── 9. mobil.css ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize('name', ['mFile', 'mFiles', 'mProgress', 'mResult', 'mOk', 'mWarn', 'mList', 'mStatus'])
def test_the_stylesheet_has_the_classes_of_the_receipt_page(name):
    assert name in css_classes(read_css())


def test_the_stylesheet_has_the_rule_for_hidden_elements():
    css = re.sub(r'/\*.*?\*/', '', read_css(), flags=re.S)
    assert re.search(r'\[hidden\]\s*\{[^}]*display\s*:\s*none', css)


def test_every_class_of_the_receipt_page_is_in_the_stylesheet(server_port, site):
    text = page(server_port, site.headers)
    used = {name for value in re.findall(r"class='([^']*)'", text) for name in value.split()}
    assert {'mFile', 'mFiles', 'mProgress', 'mStatus', 'mList'} <= used          # Gegenprobe: die Seite nutzt die neuen Klassen
    assert used - css_classes(read_css()) == set()


def test_every_class_the_script_sets_is_in_the_stylesheet(script):
    used = set()
    for value in re.findall(r"className = '([^']*)'", script) + re.findall(r"classList\.toggle\('([^']*)'", script):
        used.update(value.split())
    used.update(re.findall(r"line\([^;]*?, '(m[A-Za-z]+)'\)", script))
    used.update(re.findall(r"\? '' : '(m[A-Za-z]+)'", script))
    assert {'mBox', 'mResult', 'mBusy', 'mOk', 'mWarn', 'mError', 'mMuted'} <= used
    assert used - css_classes(read_css()) == set()
