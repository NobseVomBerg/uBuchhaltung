# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Grund einer Ablehnung, die der Browser nicht zu sehen bekommt, wird bei jedem Upload nachgefragt.

Lehnt der Server einen Upload ab, ohne den Body zu lesen (``SimpleWebServer._refuse_body``: zu groß, Demo-Modus), schließt er die
Verbindung; ist der ungelesene Rest größer als ``MAX_DRAIN_BODY``, kommt die Antwort im Browser nicht an – er meldet nur den Abbruch. Jede
Upload-Anfrage trägt darum eine gewürfelte Kennung im Kopf ``X-Upload-Attempt``; ``_refuse_body`` merkt unter ihr den festen Satz der
Ablehnung (``wiso_upload.note_failure``), und die Seite fragt ihn nach dem Abbruch ab (``POST /wiso/fdb-upload-result``, wie beim Upload der
WISO-Datenbank, ``tests/test_wiso_fdb_upload.py``). Geprüft wird:

* der Server (echt): Belege, Kontoauszüge und Logo merken die Ablehnung vor dem Lesen unter der Kennung des Kopfes – nicht ohne Kopf, nicht
  bei einer Kennung in falscher Form, nicht bei falschem Token, nicht bei einem unvollständigen Body (408, zu kurz), nicht bei einem Erfolg;
  auch die 503 während einer Wiederherstellung (``_refuse_restoring``) merkt den Satz, nur bei einem POST mit der Kennung;
  der Upload der WISO-Datenbank merkt weiter nur die Kennung in der Adresse; ``_refuse_body`` und ``_logo_refusal`` einzeln;
* die Seiten: Belege (PC und mobil), Kontoauszüge und Logo senden den Kopf und fragen im Fehlerzweig nach (Text und Lauf in Node), die Helfer
  ``appUploadAttempt``/``appUploadReason`` des Seitenfußes (Lauf in Node; die Nachfrage endet nach 5 Sekunden, auch ohne ``AbortController``
  und wenn keine Antwort kommt) und die Größenprüfung des Textexports vor dem Absenden.

Ohne Node entfallen nur die Läufe; die Textprüfungen derselben Datei bleiben. Alle Namen und Dateien sind erfundene Testwerte.
"""
import io
import json
import os
import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from PIL import Image

import auth
import demo
import userctx
from server import app as server_app
from server import dirlock, handlers, wiso_upload
from server.app import MAX_DRAIN_BODY, MAX_UPLOAD_BODY, SimpleWebServer
from server.handlers import LOGO_DEMO_REFUSED, LOGO_SIZE_ERROR, LOGO_TYPE_ERROR, MAX_LOGO_BYTES
from server.pages import Footer, script_json
from server.pages_contacts import PageContacts
from server.pages_miscellaneous import WISO_TEXT_TOO_BIG, PageMiscellaneous
from server.pages_mobile import PageMobileReceipt
from server.pages_receipts import PageReceipts
from server.upload_handler import RECEIPTS_DEMO_REFUSED, STATEMENTS_DEMO_REFUSED
from tests import installation
from tests.dom_helpers import data_block, Dom, script_file
from tests.http_client import get, own_origin, send
from tests.test_body_limits import assert_closed, exchange
from tests.test_connection_timeout import LIMIT, Wire
from tests.test_demo_uploads_closed import contact_script
from tests.test_dirlock import admin_dir, exclusive_held
from tests.test_import_upload_http import _node, _preview_source
from tests.test_upload_feedback import run_upload_script
from tests.test_wiso_fdb_upload import ask, attempt, reason_of
from tests.wiso_upload_helpers import upload_request

NODE = shutil.which('node')
NO_NODE = pytest.mark.skipif(NODE is None, reason='Node.js nicht installiert – die Textprüfungen derselben Datei decken das Wichtigste ab')

MULTIPART = 'multipart/form-data; boundary=GRENZE'
RECEIPTS, STATEMENTS, LOGO = '/receipts/upload', '/upload_receipts', '/masterdata/contacts/upload-logo'
TOO_BIG = 'Die Anfrage ist zu groß (höchstens 200 MB).'
SMALL_FILE = 'Eine kleine Datei'.encode('utf-8')
HEADER = 'X-Upload-Attempt'
PAGE_ATTEMPT = 'ab' * 16                      # die Kennung, die die gespielten Seiten in den Läufen in Node „würfeln“

#: Die drei Wege: Adresse, erklärte Länge über der Grenze, der Satz der Ablehnung und der Status der Antwort (das Logo antwortet mit 200
#: und JSON, die anderen mit 413)
REFUSALS = [
    pytest.param(RECEIPTS, MAX_UPLOAD_BODY + 1, TOO_BIG, 413, id='Belege'),
    pytest.param(STATEMENTS, MAX_UPLOAD_BODY + 1, TOO_BIG, 413, id='Kontoauszuege'),
    pytest.param(LOGO, MAX_LOGO_BYTES + 1, LOGO_SIZE_ERROR, 200, id='Logo'),
]


@pytest.fixture(autouse=True)
def _no_failures_left_over(monkeypatch):
    """``wiso_upload._failures`` ist Zustand des Moduls: Jeder Test beginnt und endet mit einem leeren Speicher."""
    monkeypatch.setattr(wiso_upload, '_failures', {})


@pytest.fixture
def short_limit(monkeypatch):
    """Verbindungen, die ab jetzt entstehen, geben nach ``LIMIT`` Sekunden ohne Fortschritt auf."""
    monkeypatch.setattr(server_app.SimpleWebServer, 'timeout', LIMIT)


@pytest.fixture
def demo_site(monkeypatch):
    """Nur Demodaten, Variable gesetzt: Jeder Besucher arbeitet als ``demo`` (kein Administrator, keine Anmeldung)."""
    monkeypatch.setenv(demo.ENV_VAR, '1')
    userctx.set_mode('multi')
    auth.create_user('demo', installation.PASSWORD, is_admin=False, allow_reserved=True)
    installation.open_db('demo')
    with open(os.path.join(userctx.DATA_ROOT, 'users', 'demo', demo.MARKER_FILE), 'w', encoding='utf-8') as handle:
        handle.write('x')
    return SimpleNamespace(csrf=auth.csrf_for('auto-login:demo'))


def refuse(port, csrf, path, length, number=1, **headers):
    """Eine Anfrage, die der Server vor dem Lesen ablehnt: nur die Kopfzeilen, mit der erklärten Länge ``length`` und der Kennung ``number``
    im Kopf ``X-Upload-Attempt`` (``number=None``: ohne; ``headers`` können ihn selbst setzen). Liefert (Status, Antwort, Body)."""
    sent = {'Origin': own_origin(port), 'X-CSRF-Token': csrf, 'Content-Type': MULTIPART, 'Content-Length': str(length), **headers}
    if number is not None:
        sent[HEADER] = attempt(number)
    return exchange(port, path, sent)


# ═════════════════════════════════════════════════════════════════════════════
# 1 – Der Server: Jede Ablehnung vor dem Lesen merkt ihren Satz
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.parametrize('path, length, sentence, status', REFUSALS)
def test_a_refusal_before_reading_is_remembered_under_the_attempt_of_the_header(server_port, auto_login, path, length, sentence, status):
    got, resp, body = refuse(server_port, auto_login.csrf, path, length)
    assert got == status and json.loads(body) == {'success': False, 'error': sentence}
    assert_closed(resp)
    assert reason_of(server_port, auto_login.csrf, 1) == sentence
    assert reason_of(server_port, auto_login.csrf, 2) == ''                          # ein anderer Versuch: nichts gemerkt
    assert list(wiso_upload._failures) == [(installation.ADMIN, attempt(1))]


@pytest.mark.parametrize('path, length, sentence, status', REFUSALS)
def test_without_the_header_the_answer_is_the_same_and_nothing_is_remembered(server_port, auto_login, path, length, sentence, status):
    got, resp, body = refuse(server_port, auto_login.csrf, path, length, number=None)
    assert got == status and json.loads(body) == {'success': False, 'error': sentence}
    assert_closed(resp)
    assert wiso_upload._failures == {} and reason_of(server_port, auto_login.csrf, 1) == ''


BAD_ATTEMPTS = [pytest.param('a' * 31, id='31'), pytest.param('a' * 33, id='33'), pytest.param('A' * 32, id='Grossbuchstaben'),
                pytest.param('../' + 'a' * 29, id='Aufwaerts'), pytest.param('g' * 32, id='kein-Hex'), pytest.param('', id='leer')]


@pytest.mark.parametrize('path, length, sentence, status', REFUSALS)
@pytest.mark.parametrize('value', BAD_ATTEMPTS)
def test_an_attempt_of_the_wrong_form_is_not_remembered_and_the_answer_stays(server_port, auto_login, path, length, sentence, status, value):
    got, _, body = refuse(server_port, auto_login.csrf, path, length, number=None, **{HEADER: value})
    assert got == status and json.loads(body) == {'success': False, 'error': sentence}
    assert wiso_upload._failures == {}


@pytest.mark.parametrize('path, length, sentence, status', REFUSALS)
def test_a_wrong_csrf_token_is_refused_and_not_remembered(server_port, auto_login, path, length, sentence, status):
    got, _, _ = refuse(server_port, 'falsch', path, length)
    assert got == 403
    assert wiso_upload._failures == {} and reason_of(server_port, auto_login.csrf, 1) == ''


DEMO_SENTENCES = [pytest.param(RECEIPTS, RECEIPTS_DEMO_REFUSED, id='Belege'), pytest.param(STATEMENTS, STATEMENTS_DEMO_REFUSED, id='Kontoauszuege'),
                  pytest.param(LOGO, LOGO_DEMO_REFUSED, id='Logo')]


@pytest.mark.parametrize('path, sentence', DEMO_SENTENCES)
def test_in_demo_mode_the_refusal_is_remembered(server_port, demo_site, path, sentence):
    declared = 5 * 1024 * 1024
    assert declared > MAX_DRAIN_BODY                                                # der Rest würde nicht weggelesen: die Antwort käme nicht an
    got, resp, body = refuse(server_port, demo_site.csrf, path, declared)
    assert got == 403 and json.loads(body) == {'success': False, 'error': sentence}
    assert_closed(resp)
    assert reason_of(server_port, demo_site.csrf, 1) == sentence
    assert reason_of(server_port, demo_site.csrf, 2) == ''


# ── Während einer Wiederherstellung: die 503 (``_refuse_restoring``) merkt den Satz ebenso ───────────────────────────────────────
RESTORING = [pytest.param(RECEIPTS, id='Belege'), pytest.param(STATEMENTS, id='Kontoauszuege'), pytest.param(LOGO, id='Logo')]


@pytest.mark.parametrize('path', RESTORING)
def test_a_refusal_during_a_restore_is_remembered_for_the_user_and_can_be_asked_for_afterwards(server_port, auto_login, path):
    headers = {'Origin': own_origin(server_port), 'X-CSRF-Token': auto_login.csrf, 'Content-Type': MULTIPART, 'Content-Length': '5000000',
               HEADER: attempt(1)}
    with exclusive_held(admin_dir()):                                                # die Wiederherstellung läuft
        status, resp, body = exchange(server_port, path, headers)
        assert status == 503 and json.loads(body)['error'] == dirlock.RESTORE_RUNNING and resp.getheader('Retry-After') == '15'
        assert_closed(resp)                                                          # der Body blieb ungelesen
        (key,) = wiso_upload._failures
        assert key == (installation.ADMIN, attempt(1))                              # der Benutzer ist an der Stelle schon gesetzt
        assert wiso_upload._failures[key][1] == dirlock.RESTORE_RUNNING             # derselbe Satz wie in der Antwort
        assert ask(server_port, auto_login.csrf, {'attempt': attempt(1)}).status == 503     # die Nachfrage steht unter derselben Sperre
    assert reason_of(server_port, auto_login.csrf, 1) == dirlock.RESTORE_RUNNING     # danach liefert sie den Satz
    assert reason_of(server_port, auto_login.csrf, 2) == ''


def test_a_restore_remembers_nothing_for_a_get_a_missing_or_a_malformed_attempt(server_port, auto_login):
    headers = {'Origin': own_origin(server_port), 'X-CSRF-Token': auto_login.csrf, 'Content-Type': MULTIPART, 'Content-Length': '40'}
    with exclusive_held(admin_dir()):
        assert exchange(server_port, RECEIPTS, headers)[0] == 503                                # ohne Kennung
        assert exchange(server_port, RECEIPTS, {**headers, HEADER: 'zu kurz'})[0] == 503         # in falscher Form
        assert get(server_port, '/about', {HEADER: attempt(1)}).status == 503                    # ein GET merkt nie
    assert wiso_upload._failures == {}


# ── Nichts gemerkt: Die Verbindung selbst ist der Grund, oder es gab keine Ablehnung ─────────────────────────────────────────────
def receipts_headers(port, csrf, number=1, **extra):
    return {'Origin': own_origin(port), 'X-CSRF-Token': csrf, 'Content-Type': MULTIPART, HEADER: attempt(number), **extra}


def test_a_body_that_never_arrives_is_408_and_not_remembered(server_port, auto_login, short_limit):
    start = b'--GRENZE\r\nContent-Disposition: form-data; name="files"; filename="teil.txt"\r\n\r\nAnfang der Datei'
    headers = {'Content-Type': MULTIPART, 'X-CSRF-Token': auto_login.csrf, HEADER: attempt(1)}      # ``Wire`` setzt die Herkunft selbst
    with Wire(server_port) as wire:
        wire.request('POST', RECEIPTS, headers, start, declared=len(start) + 500)
        answer = wire.response()
        assert answer.status == 408 and answer.headers['connection'] == 'close' and wire.closed()
    assert wiso_upload._failures == {} and reason_of(server_port, auto_login.csrf, 1) == ''


def test_a_body_shorter_than_declared_is_400_and_not_remembered(server_port, auto_login):
    headers = receipts_headers(server_port, auto_login.csrf, **{'Content-Length': '100'})
    status, resp, body = exchange(server_port, RECEIPTS, headers, b'nur zehn B', half_close=True)
    assert status == 400 and json.loads(body) == {'success': False, 'error': 'Ungültige Anfrage.'}
    assert_closed(resp)
    assert wiso_upload._failures == {} and reason_of(server_port, auto_login.csrf, 1) == ''


def png():
    buffer = io.BytesIO()
    Image.new('RGB', (8, 6), 'red').save(buffer, 'PNG')
    return buffer.getvalue()


def multipart(field, filename, content):
    head = f'--GRENZE\r\nContent-Disposition: form-data; name="{field}"; filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'
    return head.encode('utf-8') + content + b'\r\n--GRENZE--\r\n'


@pytest.mark.parametrize('path, field, filename, content, key', [
    pytest.param(RECEIPTS, 'files', 'notiz.txt', SMALL_FILE, 'success', id='Belege'),
    pytest.param(STATEMENTS, 'files', 'notiz.txt', SMALL_FILE, 'other_files', id='Kontoauszuege'),
    pytest.param(LOGO, 'logofile', 'logo.png', png(), 'success', id='Logo'),
])
def test_a_successful_upload_leaves_nothing_to_ask(server_port, auto_login, path, field, filename, content, key):
    answer = send(server_port, 'POST', path, receipts_headers(server_port, auto_login.csrf), multipart(field, filename, content))
    assert answer.status == 200 and key in json.loads(answer.body)
    assert json.loads(answer.body).get('success', True) is True
    assert wiso_upload._failures == {} and reason_of(server_port, auto_login.csrf, 1) == ''


# ── Der Upload der WISO-Datenbank bleibt, wie er ist ─────────────────────────────────────────────────────────────────────────────
def test_the_wiso_database_upload_still_remembers_only_the_attempt_in_the_address(server_port, auto_login):
    answer = upload_request(server_port, auto_login.csrf, b'', query=f'?slot=client&attempt={attempt(1)}', headers={HEADER: attempt(2)})
    assert answer.status == 400 and json.loads(answer.body)['error'] == 'Die Datei ist leer.'
    assert reason_of(server_port, auto_login.csrf, 1) == 'Die Datei ist leer.'
    assert reason_of(server_port, auto_login.csrf, 2) == ''                          # der Kopf gilt dort nicht
    assert list(wiso_upload._failures) == [(installation.ADMIN, attempt(1))]


def test_a_cut_off_wiso_database_upload_is_not_remembered_even_with_the_header(server_port, auto_login):
    headers = {'Origin': own_origin(server_port), 'X-CSRF-Token': auto_login.csrf, 'Content-Type': 'application/octet-stream',
               'Content-Length': '100', HEADER: attempt(1)}
    status, _, _ = exchange(server_port, f'/wiso/fdb-upload?slot=client&attempt={attempt(2)}', headers, b'nur zehn B', half_close=True)
    assert status == 400
    assert wiso_upload._failures == {}


# ── Die Bausteine ────────────────────────────────────────────────────────────────────────────────────────────────────────────────
class Handler:
    """Ersatz für den Request-Handler von ``_refuse_body``: die Kopfzeilen, die Flagge der Verbindung und was geantwortet wurde."""

    def __init__(self, headers):
        self.headers = headers
        self.close_connection = False
        self.answers = []

    def respond(self, status, content, headers=None, content_type='text/html'):
        self.answers.append(('html', status, content, headers))

    def _respond_json(self, status, payload, headers=None):
        self.answers.append(('json', status, payload, headers))


@pytest.mark.parametrize('as_json', [True, False], ids=['JSON', 'HTML'])
def test_refuse_body_remembers_the_sentence_by_default_and_not_with_note_false(as_json):
    noted, quiet = Handler({HEADER: attempt(1)}), Handler({HEADER: attempt(2)})
    SimpleWebServer._refuse_body(noted, 413, 'Ein Satz', as_json)
    SimpleWebServer._refuse_body(quiet, 400, 'Anderer Satz', as_json, note=False)
    assert wiso_upload.failure(attempt(1)) == 'Ein Satz' and wiso_upload.failure(attempt(2)) == ''
    assert noted.close_connection is True and quiet.close_connection is True          # geschlossen wird in jedem Fall
    assert [entry[1] for entry in noted.answers + quiet.answers] == [413, 400]
    assert all(entry[3] == {'Connection': 'close'} for entry in noted.answers + quiet.answers)


def test_refuse_body_without_the_header_remembers_nothing():
    SimpleWebServer._refuse_body(Handler({}), 413, 'Ein Satz', True)
    assert wiso_upload._failures == {}


class Request:
    """Ersatz für den Request-Handler des Logo-Uploads (``tests/test_logo_rules.py``): Kopfzeilen, Body und die Flagge der Verbindung."""

    def __init__(self, headers, body=b''):
        self.headers = headers
        self.rfile = io.BytesIO(body)
        self.close_connection = False


def logo_request(body, **headers):
    return Request({'Content-Type': MULTIPART, 'Content-Length': str(len(body)), **headers}, body)


def test_a_logo_refusal_without_a_read_body_is_remembered_and_closes_the_connection():
    request = Request({HEADER: attempt(1)})
    assert json.loads(handlers._logo_refusal('Ein Satz', request)) == {'success': False, 'error': 'Ein Satz'}
    assert request.close_connection is True and wiso_upload.failure(attempt(1)) == 'Ein Satz'


def test_a_logo_refusal_after_reading_the_body_is_not_remembered():
    assert json.loads(handlers._logo_refusal('Ein Satz')) == {'success': False, 'error': 'Ein Satz'}
    assert wiso_upload._failures == {}


@pytest.mark.parametrize('headers', [{}, {HEADER: 'zu kurz'}], ids=['ohne-Kopf', 'falsche-Form'])
def test_a_logo_refusal_without_a_valid_attempt_remembers_nothing(headers):
    request = Request(headers)
    handlers._logo_refusal('Ein Satz', request)
    assert request.close_connection is True and wiso_upload._failures == {}


def test_an_oversized_logo_is_remembered_but_a_wrong_type_after_reading_is_not():
    big = Request({'Content-Type': MULTIPART, 'Content-Length': str(MAX_LOGO_BYTES + 1), HEADER: attempt(1)})
    assert json.loads(handlers.handle_logo_upload(big))['error'] == LOGO_SIZE_ERROR and big.close_connection is True
    assert wiso_upload.failure(attempt(1)) == LOGO_SIZE_ERROR

    wrong = logo_request(multipart('logofile', 'skript.js', b'alert(1)'), **{HEADER: attempt(2)})
    assert json.loads(handlers.handle_logo_upload(wrong))['error'] == LOGO_TYPE_ERROR and wrong.close_connection is False
    assert wiso_upload.failure(attempt(2)) == ''                                      # gelesen, die Antwort kommt an


# ═════════════════════════════════════════════════════════════════════════════
# 2 – Die Seiten: Text
# ═════════════════════════════════════════════════════════════════════════════
def script_with(page, marker):
    (script,) = [text for text in Dom(page).scripts if marker in text]
    return script


def part(script, start, end):
    """Der Teil des Skripts ab ``start`` bis vor ``end`` (beide kommen genau einmal vor)."""
    assert script.count(start) == 1 and script.count(end) == 1, (start, end)
    return script[script.index(start):script.index(end)]


def test_the_footer_carries_the_two_helpers_and_never_writes_markup():
    script = script_with(Footer(), 'function appUploadReason(')
    helpers = part(script, 'function appUploadAttempt()', '/* CSRF: Token aus dem Meta-Tag')
    assert 'function appUploadReason(attempt)' in helpers
    assert "headers: {'Content-Type': 'application/json'}, body: JSON.stringify({attempt: attempt})" in helpers
    assert "fetch('/wiso/fdb-upload-result', init)" in helpers and "method: 'POST'" in helpers
    assert 'r.status === 200' in helpers and "typeof data.reason === 'string'" in helpers
    assert 'Promise.race([asked, limit])' in helpers and "controller.abort();" in helpers       # die Frist gilt auch ohne ``AbortController``
    assert 'window.crypto.getRandomValues' in helpers and 'Math.random' in helpers      # Zufall des Browsers, sonst ``Math.random``
    for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
        assert forbidden not in helpers, forbidden


def test_the_receipts_page_sends_the_header_and_asks_in_the_error_branch(tmp_db):
    script = script_with(PageReceipts(tmp_db), 'function uploadFiles(')
    upload = script[script.index('function uploadFiles(files) {'):]
    assert 'const attempt = appUploadAttempt();' in upload
    assert re.search(r"fetch\('/receipts/upload', \{\s*method: 'POST',\s*headers: \{'X-Upload-Attempt': attempt\},", upload)
    assert upload.index('appUploadAttempt()') < upload.index("fetch('/receipts/upload'") < upload.index('.catch(error => {')
    assert 'appUploadReason(attempt).then(reason => {' in upload
    assert "showUploadStatus('Fehler beim Hochladen: ' + (reason || error), 'errorColor');" in upload
    assert 'innerHTML' not in script                                                 # der ganze Skriptblock der Seite: nur Text


def test_the_statements_page_sends_the_header_and_asks_in_the_error_branch(tmp_db):
    script = _preview_source(tmp_db)
    upload = part(script, 'function uploadFiles(files) {', '// Befund-Schlüssel der Plausibilitätsprüfung')
    assert 'const attempt = appUploadAttempt();' in upload
    assert "fetch('/upload_receipts', { method: 'POST', headers: { 'X-Upload-Attempt': attempt }, body: formData })" in upload
    assert ".catch(err => appUploadReason(attempt).then(reason => {" in upload
    assert "appMsg('Fehler beim Hochladen: ' + (reason || err), 'error');" in upload
    assert upload.index('.catch(err =>') < upload.index('.finally(')                 # frei wird die Ablage erst nach der Nachfrage
    assert 'clearUploadStatus();' in upload
    assert 'innerHTML' not in upload


def test_the_contact_form_sends_the_header_and_frees_the_save_button_only_after_the_question(tmp_db):
    script = contact_script(PageContacts(tmp_db))
    upload = part(script, 'const attempt = appUploadAttempt();', '// Datei-Input verdrahten')
    assert ("fetch('/masterdata/contacts/upload-logo', {method: 'POST', headers: {'X-Upload-Attempt': attempt}, body: fd})" in upload)
    assert ".catch(err => appUploadReason(attempt).then(reason => alert('Logo-Upload fehlgeschlagen: ' + (reason || err))))" in upload
    assert upload.index('.catch(err =>') < upload.index('.finally(() => { if (saveBtn) saveBtn.disabled = false; _logoUploadPromise = null; })')
    assert 'innerHTML' not in upload                                                 # (die Vorschau aus der lokalen Datei steht davor)


def test_the_mobile_page_sends_the_header_and_shows_the_reason_instead_of_no_connection():
    script = script_with(PageMobileReceipt(), 'function askReason(')
    assert 'xhr.setRequestHeader(\'X-Upload-Attempt\', attempt);' in script
    assert "xhr.onerror = function () { askReason(attempt, function (reason) { done(0, null, '', reason); }); };" in script
    assert "line(box, reason || 'Keine Verbindung zum Server – nicht hochgeladen.', 'mError');" in script
    assert "fetch('/wiso/fdb-upload-result', init)" in script and "typeof data.reason === 'string'" in script
    for word in ('innerHTML', 'let ', 'const ', '=>'):                               # nur ``var`` und ``function``, nur Text (``mobil.md``)
        assert word not in script, word


#: Der Teil des Skripts, der die Größe der Textdatei vor dem Absenden prüft
TEXT_SIZE = script_file('data_page', 'WISO-Textexport: Größe der Datei')


def test_the_text_import_page_checks_the_size_before_sending_and_keeps_its_form(tmp_db):
    page = PageMiscellaneous(tmp_db)
    assert page.count('<form method="POST" action="/wiso/import" enctype="multipart/form-data">') == 1          # das Formular bleibt, wie es war
    assert 'name="csvfile" accept=".txt,.csv" required' in page
    data, script = data_block(Dom(page), 'DATA_PAGE'), TEXT_SIZE
    assert (data['maxTextBytes'], data['textTooBig']) == (MAX_UPLOAD_BODY, WISO_TEXT_TOO_BIG)
    assert 'const MAX_BYTES = DATA_PAGE.maxTextBytes;' in script and 'const TOO_BIG = DATA_PAGE.textTooBig;' in script
    assert 'file.size <= MAX_BYTES' in script and 'event.preventDefault();' in script and "appMsg(TOO_BIG, 'error');" in script
    for forbidden in ('fetch', 'XMLHttpRequest', 'FormData', 'innerHTML', 'requestSubmit', '.submit('):     # der Transport bleibt das Formular
        assert forbidden not in script, forbidden
    assert WISO_TEXT_TOO_BIG == f'Die Datei ist zu groß (höchstens {server_app._size_text(MAX_UPLOAD_BODY)}).'
    assert WISO_TEXT_TOO_BIG == 'Die Datei ist zu groß (höchstens 200 MB).'


def test_in_demo_mode_the_text_import_page_has_neither_form_nor_check(server_port, demo_site):
    page = get(server_port, '/miscellaneous').text
    assert 'action="/wiso/import"' not in page


# ═════════════════════════════════════════════════════════════════════════════
# 3 – Die Seiten: Läufe in Node (vm, ohne Browser)
# ═════════════════════════════════════════════════════════════════════════════
def run_node(tmp_path, runner, source, scenario):
    """``runner`` (der Rahmen mit den gespielten Browser-Teilen) liest das Skript ``source`` und das ``scenario`` (JSON) und gibt ein
    JSON-Objekt aus."""
    harness, script, data = (tmp_path / name for name in ('runner.js', 'page.js', 'scenario.json'))
    harness.write_text(runner, encoding='utf-8')
    script.write_text(source, encoding='utf-8')
    data.write_text(json.dumps(scenario), encoding='utf-8')
    done = subprocess.run([NODE, str(harness), str(script), str(data)], capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# ── Die Helfer des Seitenfußes ───────────────────────────────────────────────────────────────────────────────────────────────────
HELPERS_RUNNER = r"""
const vm = require('vm');
const fs = require('fs');
const [, , sourceFile, scenarioFile] = process.argv;
const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));
const requests = [], delays = [], cleared = [], timers = [];
let aborts = 0, pending = null;
const sandbox = {
  document: {querySelector: () => null, getElementById: () => null, addEventListener() {}, createElement: () => ({}), body: {}},
  window: Object.assign({addEventListener() {}, location: {href: ''}},
                        scenario.crypto ? {crypto: {getRandomValues(array) { for (let i = 0; i < array.length; i++) array[i] = (i * 17 + 5) % 256; return array; }}} : {}),
  Headers: class {}, URL: {},
  setTimeout: (fn, delay) => { timers.push(fn); delays.push(delay); return delays.length; },
  clearTimeout: id => cleared.push(id),
  fetch: (url, init) => {
    requests.push({url, method: init.method, headers: init.headers, body: init.body, signal: !!init.signal});
    if (scenario.throwNow) throw new Error('sofort');
    if (scenario.reject) return Promise.reject(new Error('offline'));
    if (scenario.hang) return new Promise((resolve, reject) => { pending = reject; });
    return Promise.resolve({status: scenario.status, json: () => scenario.badJson ? Promise.reject(new SyntaxError('kein JSON'))
                                                                                  : Promise.resolve(scenario.answer)});
  },
};
if (scenario.abort) sandbox.AbortController = class { constructor() { this.signal = {}; } abort() { aborts += 1; if (pending) pending(new Error('abgebrochen')); } };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(sourceFile, 'utf8'), sandbox);
(async () => {
  const attempts = [1, 2, 3].map(() => vm.runInContext('appUploadAttempt()', sandbox));
  let reason = null, rejected = false;
  const asking = vm.runInContext('appUploadReason(' + JSON.stringify(scenario.attempt) + ')', sandbox);
  if (scenario.hang) { await new Promise(resolve => setTimeout(resolve, 5)); timers[0](); }       // die 5 Sekunden sind um
  try { reason = await asking; } catch (error) { rejected = true; }
  console.log(JSON.stringify({attempts, reason, rejected, requests, delays, cleared, aborts}));
})();
"""


def helpers_run(tmp_path, **scenario):
    script = script_with(Footer(), 'function appUploadReason(')
    return run_node(tmp_path, HELPERS_RUNNER, script, {'attempt': attempt(1), 'status': 200, **scenario})


@NO_NODE
@pytest.mark.parametrize('crypto', [True, False], ids=['mit-crypto', 'ohne-crypto'])
def test_an_attempt_is_32_lower_case_hex_characters_with_or_without_the_random_numbers_of_the_browser(tmp_path, crypto):
    out = helpers_run(tmp_path, crypto=crypto, answer={'reason': ''})
    assert all(len(value) == 32 and set(value) <= set('0123456789abcdef') for value in out['attempts'])
    if crypto:                                                                          # die Zahlen des Browsers (hier: die der Attrappe), je Byte zwei Zeichen
        assert out['attempts'] == ['05162738495a6b7c8d9eafc0d1e2f304'] * 3
    else:                                                                               # ohne sie wird gewürfelt: jedes Mal ein anderer Wert
        assert len(set(out['attempts'])) == 3


@NO_NODE
def test_the_question_is_a_post_with_the_attempt_as_json_and_returns_the_sentence_of_the_server(tmp_path):
    sentence = 'Die Anfrage ist zu groß (höchstens 200 MB).'
    out = helpers_run(tmp_path, abort=True, answer={'success': True, 'reason': sentence})
    assert out['reason'] == sentence and out['rejected'] is False
    (request,) = out['requests']
    assert (request['url'], request['method']) == ('/wiso/fdb-upload-result', 'POST')
    assert request['headers'] == {'Content-Type': 'application/json'} and json.loads(request['body']) == {'attempt': attempt(1)}
    assert request['signal'] is True and out['delays'] == [5000] and out['cleared'] == [1] and out['aborts'] == 0    # Frist aufgeräumt


NO_SENTENCE = [
    pytest.param({'answer': {'success': True, 'reason': ''}}, id='leerer-Grund'),
    pytest.param({'answer': {'success': True}}, id='ohne-Grund'),
    pytest.param({'answer': {'success': True, 'reason': 42}}, id='Grund-eine-Zahl'),
    pytest.param({'answer': {'success': True, 'reason': ['Satz']}}, id='Grund-eine-Liste'),
    pytest.param({'answer': None}, id='null'),
    pytest.param({'status': 403, 'answer': {'success': True, 'reason': 'Ein Satz'}}, id='Status-403-mit-Grund'),
    pytest.param({'status': 500, 'answer': {'error': 'Interner Fehler'}}, id='Status-500'),
    pytest.param({'badJson': True}, id='kein-JSON'),
    pytest.param({'reject': True}, id='Netzwerkfehler'),
    pytest.param({'throwNow': True}, id='fetch-wirft-sofort'),
]


@NO_NODE
@pytest.mark.parametrize('scenario', NO_SENTENCE)
@pytest.mark.parametrize('abort', [True, False], ids=['mit-AbortController', 'ohne-AbortController'])
def test_the_question_never_fails_it_just_returns_an_empty_text(tmp_path, scenario, abort):
    out = helpers_run(tmp_path, abort=abort, **scenario)
    assert out['reason'] == '' and out['rejected'] is False
    assert out['delays'] == [5000] and out['cleared'] == [1]                         # die Frist läuft immer und ist danach aufgeräumt
    assert out['requests'][0]['signal'] is abort


@NO_NODE
@pytest.mark.parametrize('abort', [False, True], ids=['ohne-AbortController', 'mit-AbortController'])
def test_a_question_that_never_returns_ends_after_five_seconds_with_an_empty_text(tmp_path, abort):
    """Die Anfrage kommt nie zurück (``hang``); die Frist (hier: der gestellte ``setTimeout``) beendet die Nachfrage – ein
    ``AbortController``, wo es ihn gibt, bricht die Anfrage nur zusätzlich ab."""
    out = helpers_run(tmp_path, abort=abort, hang=True)
    assert out['reason'] == '' and out['rejected'] is False and out['delays'] == [5000]
    assert out['aborts'] == (1 if abort else 0) and out['requests'][0]['signal'] is abort


# ── Belege-Seite (PC) ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def receipts_page_script(tmp_db):
    return script_with(PageReceipts(tmp_db), 'function uploadFiles(')


@NO_NODE
def test_after_a_network_error_the_receipts_page_shows_the_sentence_of_the_server(tmp_path, tmp_db):
    out = run_upload_script(tmp_path, receipts_page_script(tmp_db), {'network_error': True, 'reason': TOO_BIG})
    assert [(note['text'], note['className']) for note in out['notes']] == [('Fehler beim Hochladen: ' + TOO_BIG, 'errorColor')]
    assert out['sent'] == [{'url': '/receipts/upload', 'method': 'POST', 'headers': {HEADER: PAGE_ATTEMPT}}]
    assert out['asked'] == [PAGE_ATTEMPT] and out['delays'] == []                      # gefragt nach der Kennung des Kopfes, nichts lädt neu


@NO_NODE
def test_without_a_sentence_the_receipts_page_keeps_the_message_of_the_browser(tmp_path, tmp_db):
    out = run_upload_script(tmp_path, receipts_page_script(tmp_db), {'network_error': True, 'reason': ''})
    assert [(note['text'], note['className']) for note in out['notes']] == [('Fehler beim Hochladen: Error: offline', 'errorColor')]
    assert out['asked'] == [PAGE_ATTEMPT]


@NO_NODE
@pytest.mark.parametrize('ok, status, body', [(True, 200, json.dumps({'success': True, 'files': []})),
                                              (False, 413, json.dumps({'success': False, 'error': TOO_BIG}))],
                         ids=['Erfolg', 'Antwort-kam-an'])
def test_an_answer_that_arrives_is_shown_and_nobody_asks(tmp_path, tmp_db, ok, status, body):
    out = run_upload_script(tmp_path, receipts_page_script(tmp_db), {'ok': ok, 'status': status, 'body': body, 'reason': 'Falscher Satz'})
    assert out['asked'] == [] and out['sent'][0]['headers'] == {HEADER: PAGE_ATTEMPT}
    assert 'Falscher Satz' not in json.dumps(out['notes'])


# ── Kontoauszüge (Seite „Buchungen“) ─────────────────────────────────────────────────────────────────────────────────────────────
@NO_NODE
def test_after_a_network_error_the_statements_page_shows_the_sentence_of_the_server_and_stays_usable(tmp_path, tmp_db):
    twice = ["uploadFiles([{name: 'eins.xml'}])", "uploadFiles([{name: 'zwei.xml'}])"]
    out = _node(tmp_path, _preview_source(tmp_db), {'network_error': True, 'reason': TOO_BIG, 'action': twice})
    assert out['messages'] == [['Fehler beim Hochladen: ' + TOO_BIG, 'error']] * 2      # beide Versuche liefen (die Ablage war wieder frei)
    assert [call['url'] for call in out['calls']] == ['/upload_receipts'] * 2
    assert out['headers'] == [{HEADER: PAGE_ATTEMPT}] * 2 and out['asked'] == [PAGE_ATTEMPT] * 2
    assert out['status'] == ''                                                         # der Hinweis „Lade hoch …“ ist weg


@NO_NODE
def test_without_a_sentence_the_statements_page_keeps_the_message_of_the_browser(tmp_path, tmp_db):
    out = _node(tmp_path, _preview_source(tmp_db), {'network_error': True, 'action': "uploadFiles([{name: 'eins.xml'}])"})
    assert out['messages'] == [['Fehler beim Hochladen: Error: offline', 'error']] and out['asked'] == [PAGE_ATTEMPT]


@NO_NODE
def test_an_answer_that_arrives_on_the_statements_page_is_shown_and_nobody_asks(tmp_path, tmp_db):
    response = {'error': TOO_BIG}
    out = _node(tmp_path, _preview_source(tmp_db), {'response': response, 'reason': 'Falscher Satz',
                                                    'action': "uploadFiles([{name: 'eins.xml'}])"})
    assert out['messages'] == [['Fehler: ' + TOO_BIG, 'error']] and out['asked'] == []
    assert out['headers'] == [{HEADER: PAGE_ATTEMPT}]


# ── Logo (Kontaktformular) ───────────────────────────────────────────────────────────────────────────────────────────────────────
CONTACT_RUNNER = r"""
const vm = require('vm');
const fs = require('fs');
const [, , sourceFile, scenarioFile] = process.argv;
const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));
const alerts = [], sent = [], asked = [], timers = [];
let release = null;
const make = () => ({addEventListener() {}, value: '', dataset: {}, style: {}, disabled: false});
const elements = {contact_form: make(), field_logo: make(), logo_preview_div: make(), logo_file_input: make(), field_company_name: make(),
                  field_first_name: make(), field_last_name: make()};
const saveButton = make();
const sandbox = {
  document: {getElementById: id => elements[id] || null, addEventListener() {},
             querySelector: selector => (selector === 'button[type="submit"][form="contact_form"]' ? saveButton : null)},
  window: {addEventListener() {}, location: {href: ''}}, FileReader: class { readAsDataURL() {} },
  FormData: class { append() {} },
  fetch: (url, init) => {
    sent.push({url, method: init.method, headers: init.headers});
    if (url === '/wiso/fdb-upload-result') return new Promise(() => {});          // (nur mit dem echten Helfer) die Nachfrage kommt nie zurück
    return scenario.network_error ? Promise.reject(new Error('offline'))
                                  : Promise.resolve({json: () => Promise.resolve(scenario.response)});
  },
  alert: text => alerts.push(text),
  setTimeout: (fn, delay) => { timers.push({fn, delay}); return timers.length; }, clearTimeout() {},
  console,
};
if (!scenario.helper) {                                  // die Attrappen der Helfer des Seitenfußes (``pages.appUploadAttempt``/``appUploadReason``)
  sandbox.appUploadAttempt = () => 'ab'.repeat(16);
  sandbox.appUploadReason = attempt => { asked.push(attempt); return new Promise(resolve => { release = () => resolve(scenario.reason || ''); }); };
}
vm.createContext(sandbox);
if (scenario.helper) vm.runInContext(scenario.helper, sandbox);              // sonst der echte Helfer
vm.runInContext(fs.readFileSync(sourceFile, 'utf8'), sandbox);
const settle = () => new Promise(resolve => setTimeout(resolve, 10));
(async () => {
  vm.runInContext('updateLogoPath({files: [{name: "logo.png"}]}, "field_logo", "logo_preview_div")', sandbox);
  await settle();
  const during = {blocked: saveButton.disabled, promise: vm.runInContext('_logoUploadPromise !== null', sandbox), alerts: alerts.slice(),
                  asked: asked.slice(), timers: timers.map(timer => timer.delay)};
  if (release) release();
  if (scenario.helper) timers[0].fn();                                         // die 5 Sekunden des echten Helfers sind um
  await settle();
  console.log(JSON.stringify({sent, asked, alerts, during, after: {blocked: saveButton.disabled,
                              promise: vm.runInContext('_logoUploadPromise !== null', sandbox), path: elements.field_logo.value}}));
})();
"""


@NO_NODE
def test_after_a_network_error_the_logo_form_asks_and_frees_the_save_button_only_afterwards(tmp_path, tmp_db):
    out = run_node(tmp_path, CONTACT_RUNNER, contact_script(PageContacts(tmp_db)), {'network_error': True, 'reason': LOGO_SIZE_ERROR})
    assert out['sent'] == [{'url': '/masterdata/contacts/upload-logo', 'method': 'POST', 'headers': {HEADER: PAGE_ATTEMPT}}]
    assert out['during'] == {'blocked': True, 'promise': True, 'alerts': [], 'asked': [PAGE_ATTEMPT], 'timers': []}   # bis zur Antwort gesperrt
    assert out['alerts'] == ['Logo-Upload fehlgeschlagen: ' + LOGO_SIZE_ERROR]
    assert out['after'] == {'blocked': False, 'promise': False, 'path': ''}


@NO_NODE
def test_a_question_that_never_returns_ends_after_five_seconds_and_the_logo_form_is_free_again(tmp_path, tmp_db):
    """Mit dem echten Helfer des Seitenfußes, ohne ``AbortController``: Die Nachfrage kommt nie zurück; bis zur Frist bleibt Speichern gesperrt,
    danach steht die Meldung des Browsers da und alles ist frei."""
    helper = script_with(Footer(), 'function appUploadReason(')
    out = run_node(tmp_path, CONTACT_RUNNER, contact_script(PageContacts(tmp_db)), {'network_error': True, 'helper': helper})
    upload, question = out['sent']
    assert upload['url'] == '/masterdata/contacts/upload-logo' and re.fullmatch('[0-9a-f]{32}', upload['headers'][HEADER])
    assert question['url'] == '/wiso/fdb-upload-result' and question['method'] == 'POST'
    assert out['during'] == {'blocked': True, 'promise': True, 'alerts': [], 'asked': [], 'timers': [5000]}
    assert out['alerts'] == ['Logo-Upload fehlgeschlagen: Error: offline']
    assert out['after'] == {'blocked': False, 'promise': False, 'path': ''}


@NO_NODE
def test_without_a_sentence_the_logo_form_keeps_the_message_of_the_browser(tmp_path, tmp_db):
    out = run_node(tmp_path, CONTACT_RUNNER, contact_script(PageContacts(tmp_db)), {'network_error': True})
    assert out['alerts'] == ['Logo-Upload fehlgeschlagen: Error: offline'] and out['asked'] == [PAGE_ATTEMPT]
    assert out['after']['blocked'] is False and out['after']['promise'] is False


@NO_NODE
@pytest.mark.parametrize('response, alerts, path', [
    pytest.param({'success': True, 'path': 'data/logos/logo.png'}, [], 'data/logos/logo.png', id='Erfolg'),
    pytest.param({'success': False, 'error': LOGO_TYPE_ERROR}, ['Logo-Upload fehlgeschlagen: ' + LOGO_TYPE_ERROR], '', id='Ablehnung'),
])
def test_an_answer_that_arrives_at_the_logo_form_is_shown_and_nobody_asks(tmp_path, tmp_db, response, alerts, path):
    out = run_node(tmp_path, CONTACT_RUNNER, contact_script(PageContacts(tmp_db)), {'response': response, 'reason': 'Falscher Satz'})
    assert out['asked'] == [] and out['alerts'] == alerts and out['after'] == {'blocked': False, 'promise': False, 'path': path}
    assert out['sent'][0]['headers'] == {HEADER: PAGE_ATTEMPT}


# ── Belege am Handy (/m/receipt) ─────────────────────────────────────────────────────────────────────────────────────────────────
MOBILE_RUNNER = r"""
const vm = require('vm');
const fs = require('fs');
const [, , sourceFile, scenarioFile] = process.argv;
const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));
const xhrs = [], fetched = [], handlers = {}, timers = [], cleared = [];
let aborts = 0;
function node(id) {
  const n = {id, children: [], className: '', hidden: false, disabled: false, value: '', max: 0, parentNode: {classList: {toggle() {}}},
             addEventListener(name, fn) { handlers[id] = fn; }, appendChild(child) { n.children.push(child); return child; }};
  let text = '';
  Object.defineProperty(n, 'textContent', {get() { return text; }, set(value) { text = value; n.children = []; }});
  return n;
}
const ids = {};
for (const id of ['mCamera', 'mFiles', 'mUploadStatus', 'mUploadText', 'mUploadBar', 'mUploadResults']) ids[id] = node(id);
class FakeXhr {
  constructor() { this.upload = {}; this.headers = {}; xhrs.push(this); }
  open(method, url) { this.method = method; this.url = url; }
  setRequestHeader(name, value) { this.headers[name] = value; }
  send(body) { this.sent = true; }
}
const sandbox = {
  document: {getElementById: id => ids[id], createElement: () => node(''),
             querySelector: selector => (selector === 'meta[name="csrf-token"]' ? {content: 'tok'} : null)},
  window: {crypto: {getRandomValues(array) { for (let i = 0; i < array.length; i++) array[i] = (i * 17 + 5) % 256; return array; }}},
  XMLHttpRequest: FakeXhr, FormData: class { append() {} },
  setTimeout: (fn, delay) => { timers.push({fn, delay}); return timers.length; },     // gestellt: Die Frist von 5 Sekunden läuft nicht wirklich
  clearTimeout: id => cleared.push(id),
  fetch: (url, init) => {
    fetched.push({url, method: init.method, headers: init.headers, body: init.body});
    if (scenario.hang) return new Promise(() => {});                                  // die Nachfrage kommt nie zurück
    if (scenario.reject) return Promise.reject(new Error('offline'));
    return Promise.resolve({status: scenario.askStatus || 200, text: () => Promise.resolve(scenario.askBody)});
  },
};
if (scenario.abort) sandbox.AbortController = class { constructor() { this.signal = {}; } abort() { aborts += 1; } };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(sourceFile, 'utf8'), sandbox);
const settle = () => new Promise(resolve => setTimeout(resolve, 20));
(async () => {
  handlers.mFiles({target: {files: [{name: 'beleg.pdf', size: 100}]}});
  await settle();
  const xhr = xhrs[0];
  if (scenario.outcome === 'error') xhr.onerror();
  else { xhr.status = scenario.status; xhr.responseText = scenario.body; xhr.responseURL = ''; xhr.onload(); }
  await settle();
  const lines = () => ids.mUploadResults.children.map(box => box.children.map(p => ({text: p.textContent, className: p.className})));
  const free = () => !ids.mCamera.disabled && !ids.mFiles.disabled;
  const waiting = {lines: lines(), free: free()};
  if (scenario.hang) { timers[0].fn(); await settle(); }                                // die 5 Sekunden sind um
  console.log(JSON.stringify({xhrs: xhrs.map(x => ({method: x.method, url: x.url, headers: x.headers})), fetched, lines: lines(),
                              status: ids.mUploadText.textContent, free: free(), waiting, delays: timers.map(t => t.delay), cleared, aborts}));
})();
"""

NAME_LINE = {'text': 'beleg.pdf', 'className': 'mResultName'}
NO_CONNECTION = 'Keine Verbindung zum Server – nicht hochgeladen.'


def mobile_run(tmp_path, **scenario):
    return run_node(tmp_path, MOBILE_RUNNER, script_file('mobile') + script_file('mobile_receipt'), scenario)


def ask_body(**fields):
    return json.dumps({'success': True, **fields})


@NO_NODE
@pytest.mark.parametrize('abort', [True, False], ids=['mit-AbortController', 'ohne-AbortController'])
def test_after_a_network_error_the_mobile_page_asks_and_shows_the_sentence_instead_of_no_connection(tmp_path, abort):
    out = mobile_run(tmp_path, outcome='error', abort=abort, askBody=ask_body(reason=TOO_BIG))
    (upload,) = out['xhrs']
    attempt_sent = upload['headers'][HEADER]
    assert upload['method'] == 'POST' and upload['url'] == '/receipts/upload' and upload['headers']['X-CSRF-Token'] == 'tok'
    assert len(attempt_sent) == 32 and set(attempt_sent) <= set('0123456789abcdef')
    (question,) = out['fetched']
    assert (question['url'], question['method']) == ('/wiso/fdb-upload-result', 'POST')
    assert json.loads(question['body']) == {'attempt': attempt_sent}                   # dieselbe Kennung wie im Kopf des Uploads
    assert out['lines'] == [[NAME_LINE, {'text': TOO_BIG, 'className': 'mError'}]]
    assert out['free'] is True                                                         # danach sind beide Dateifelder wieder frei
    assert out['delays'] == [5000] and out['cleared'] == [1] and out['aborts'] == 0    # die Frist ist aufgeräumt, nichts wird abgebrochen


MOBILE_NO_SENTENCE = [
    pytest.param({'askBody': ask_body(reason='')}, id='leerer-Grund'),
    pytest.param({'askBody': ask_body()}, id='ohne-Grund'),
    pytest.param({'askBody': ask_body(reason=7)}, id='Grund-eine-Zahl'),
    pytest.param({'askBody': 'kein JSON'}, id='kein-JSON'),
    pytest.param({'askBody': '', 'askStatus': 403}, id='Status-403'),
    pytest.param({'askBody': ask_body(reason='Ein Satz'), 'askStatus': 500}, id='Status-500-mit-Grund'),
    pytest.param({'reject': True}, id='Netzwerkfehler'),
]


@NO_NODE
@pytest.mark.parametrize('scenario', MOBILE_NO_SENTENCE)
def test_without_a_usable_sentence_the_mobile_page_keeps_its_message(tmp_path, scenario):
    out = mobile_run(tmp_path, outcome='error', **scenario)
    assert len(out['fetched']) == 1                                                    # die Nachfrage wird nicht wiederholt
    assert out['lines'] == [[NAME_LINE, {'text': NO_CONNECTION, 'className': 'mError'}]] and out['free'] is True


@NO_NODE
@pytest.mark.parametrize('abort', [False, True], ids=['ohne-AbortController', 'mit-AbortController'])
def test_a_question_that_never_returns_ends_after_five_seconds_and_the_mobile_page_is_free_again(tmp_path, abort):
    """Die Nachfrage kommt nie zurück (``hang``): Bis zur Frist (hier: der gestellte ``setTimeout``) bleiben die Dateifelder gesperrt und
    nichts steht da; danach steht die Meldung „Keine Verbindung“ da, und beide Felder sind wieder frei. Ein ``AbortController`` bricht die
    Anfrage nur zusätzlich ab."""
    out = mobile_run(tmp_path, outcome='error', hang=True, abort=abort)
    assert len(out['fetched']) == 1 and out['delays'] == [5000]
    assert out['waiting'] == {'lines': [[NAME_LINE]], 'free': False}
    assert out['lines'] == [[NAME_LINE, {'text': NO_CONNECTION, 'className': 'mError'}]] and out['free'] is True
    assert out['aborts'] == (1 if abort else 0)


@NO_NODE
def test_an_answer_that_arrives_on_the_mobile_page_is_shown_and_nobody_asks(tmp_path):
    body = json.dumps({'success': False, 'error': TOO_BIG})
    out = mobile_run(tmp_path, outcome='load', status=413, body=body, askBody=ask_body(reason='Falscher Satz'))
    assert out['fetched'] == [] and out['xhrs'][0]['headers'][HEADER]
    assert out['lines'] == [[NAME_LINE, {'text': TOO_BIG, 'className': 'mError'}]]


# ── Größenprüfung des Textexports ────────────────────────────────────────────────────────────────────────────────────────────────
TEXT_RUNNER = r"""
const vm = require('vm');
const fs = require('fs');
const [, , sourceFile, scenarioFile] = process.argv;
const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));
const messages = [], listeners = {};
const picker = {files: scenario.size === null ? [] : [{name: 'export.csv', size: scenario.size}]};
const form = {addEventListener(name, fn) { listeners[name] = fn; }, querySelector: selector => (selector === 'input[name="csvfile"]' ? picker : null)};
const sandbox = {document: {querySelector: selector => (selector === 'form[action="/wiso/import"]' ? form : null)},
                 appMsg: (text, kind) => messages.push([text, kind])};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(sourceFile, 'utf8'), sandbox);
const event = {prevented: false, preventDefault() { this.prevented = true; }};
listeners.submit(event);
console.log(JSON.stringify({prevented: event.prevented, messages, registered: Object.keys(listeners)}));
"""


@NO_NODE
@pytest.mark.parametrize('size, prevented', [
    pytest.param(MAX_UPLOAD_BODY + 1, True, id='ueber-der-Grenze'),
    pytest.param(10 * 1024 ** 3, True, id='sehr-gross'),
    pytest.param(MAX_UPLOAD_BODY, False, id='genau-an-der-Grenze'),
    pytest.param(1024, False, id='klein'),
    pytest.param(0, False, id='leer'),
    pytest.param(None, False, id='keine-Datei'),
])
def test_a_text_export_over_the_limit_is_not_sent_and_the_page_says_so(tmp_path, tmp_db, size, prevented):
    script = f"var DATA_PAGE = {script_json(data_block(Dom(PageMiscellaneous(tmp_db)), 'DATA_PAGE'))};\n{TEXT_SIZE}"
    out = run_node(tmp_path, TEXT_RUNNER, script, {'size': size})
    assert out['registered'] == ['submit'] and out['prevented'] is prevented
    assert out['messages'] == ([[WISO_TEXT_TOO_BIG, 'error']] if prevented else [])
