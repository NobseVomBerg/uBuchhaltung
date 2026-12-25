# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""DATEV-Export: Die Hinweise zum Stapel, die keine Rückfrage auslösen, kommen bei der Seite an.

Der Export liefert die Datei. Der Hinweis (``DatevStack.hint``: Sätze mit einem Steuersatz ohne BU-Schlüssel oder mit einem Steuerbetrag, der nicht zu ihm passt) ist nicht Teil der Datei – er reist prozentkodiert im Kopf ``X-Datev-Hint``, daneben der Dateiname in
``X-Filename``. Das Skript der Seite *Daten* holt den Stapel, speichert ihn und zeigt den Hinweis als Text unter dem Formular; einer
Weiterleitung (Ablehnung, Rückfrage) folgt es. Geprüft werden die Köpfe über den echten Server, dass die Bytes der Datei die des Handlers
sind, die Stellen des Skripts und sein Ablauf in Node (``vm``, ohne Browser; ohne Node entfallen nur diese Läufe). Alle Werte sind
erfundene Testdaten.
"""
import json
import shutil
import subprocess
from urllib.parse import unquote

import pytest

from server import handlers
from server.pages_miscellaneous import DATEV_FETCH_FAILED, DATEV_FETCH_REFUSED, PageMiscellaneous
from tests.dom_helpers import footer_function
from tests.entry_form_helpers import execute
from tests.http_client import own_origin, post
from tests.invoice_world import build_world

NODE = shutil.which('node')
NO_NODE = pytest.mark.skipif(NODE is None, reason='Node.js nicht installiert – die Textprüfungen derselben Datei decken das Wichtigste ab')

DAY = '2026-03-10'
FORM = {'date_from': '2026-01-01', 'date_to': '2026-12-31'}
NAME = 'EXTF_Buchungsstapel_2026_20260101-20261231.csv'


def _coa(db, number):
    coa = db.get_coa_id_by_account_number(number)
    assert coa is not None, number
    return coa


def _plain_expense(db):
    """Eine Ausgabe mit 19 % – der Stapel hat dazu nichts anzumerken."""
    return db.insert_booking(DAY, -11.90, coa_id=_coa(db, 6815), counter_coa_id=_coa(db, 1800), tax_rate=0.19, tax_amount=-1.90, text='Papier',
                             document_number='A-1', entry_form='purpose_first')


def _unkeyed_rate(db):
    """Eine Ausgabe mit 5,5 %: Für den Satz leitet der Export keinen BU-Schlüssel ab – der Stapel zählt sie."""
    return db.insert_booking(DAY, -10.55, coa_id=_coa(db, 6815), counter_coa_id=_coa(db, 1800), tax_rate=0.055, text='Zeitung',
                             document_number='A-2', entry_form='purpose_first')


def _export(server_port, auto_login):
    return post(server_port, '/datev/export', headers={'Origin': own_origin(server_port)}, csrf=auto_login.csrf, form=FORM)


def test_over_http_the_hint_travels_in_a_header_next_to_the_unchanged_file(server_port, auto_login):
    build_world(auto_login.db)
    _unkeyed_rate(auto_login.db)

    answer = _export(server_port, auto_login)

    assert answer.status == 200
    assert unquote(answer.headers['X-Datev-Hint']) == handlers.DATEV_UNKEYED_RATES_HINT_ONE
    assert answer.headers['X-Datev-Hint'].isascii() and ' ' not in answer.headers['X-Datev-Hint']
    assert unquote(answer.headers['X-Filename']) == NAME
    assert answer.headers['Content-Disposition'] == f'attachment; filename="{NAME}"'
    assert answer.body.decode('cp1252').startswith('"EXTF"')
    assert handlers.DATEV_UNKEYED_RATES_HINT_ONE.encode('cp1252') not in answer.body          # der Hinweis steht nicht in der Datei


def test_over_http_the_name_starts_with_the_format_mark_and_every_line_ends_with_cr_lf(server_port, auto_login):
    """Was das einlesende Programm an der Datei verlangt: der Name beginnt mit ``EXTF_``, jede Zeile endet mit CR LF – auch wenn Text,
    Belegnummer oder Währung der Buchung selbst einen Umbruch tragen. Geprüft an den Bytes, die der Server sendet."""
    build_world(auto_login.db)
    _plain_expense(auto_login.db)
    auto_login.db.insert_booking(DAY, -5.00, coa_id=_coa(auto_login.db, 6815), counter_coa_id=_coa(auto_login.db, 1800), tax_rate=0.19,
                                 text='Zeile eins\nZeile zwei\r\nZeile drei', document_number='A\n2', currency='EU\nR\r', entry_form='purpose_first')

    answer = _export(server_port, auto_login)

    assert answer.status == 200
    assert unquote(answer.headers['X-Filename']).startswith('EXTF_') and unquote(answer.headers['X-Filename']).endswith('.csv')
    assert answer.headers['Content-Disposition'].startswith('attachment; filename="EXTF_')
    body = answer.body
    assert body.endswith(b'\r\n') and not body.endswith(b'\r\n\r\n')
    assert body.count(b'\r\n') == 4                                    # Vorlauf, Spaltennamen, zwei Buchungen
    assert body.count(b'\n') == body.count(b'\r') == 4                  # kein einzelnes LF, kein einzelnes CR


def test_over_http_a_stack_without_a_hint_carries_no_hint_header(server_port, auto_login):
    build_world(auto_login.db)
    _plain_expense(auto_login.db)

    answer = _export(server_port, auto_login)

    assert answer.status == 200 and 'X-Datev-Hint' not in answer.headers
    assert unquote(answer.headers['X-Filename']) == NAME


def test_over_http_the_hint_names_the_days_of_a_tax_that_does_not_fit_the_key(server_port, auto_login):
    """Zahl und Buchungsdatum, nie Text oder Empfänger; ab der vierten Buchung stehen nur die ersten drei Tage da."""
    db = auto_login.db
    build_world(db)

    def expense(day, tax):
        return db.insert_booking(day, -100.00, coa_id=_coa(db, 6815), counter_coa_id=_coa(db, 1800), tax_rate=0.19, tax_amount=tax, text='Geheimer Text',
                                 recipient_client='Geheimer Name', document_number='G-1', entry_form='purpose_first')
    expense('2026-03-01', -15.97)
    expense('2026-03-10', -9.00)
    assert unquote(_export(server_port, auto_login).headers['X-Datev-Hint']) == handlers.DATEV_TAX_HINT_ONE.format(dates='10.03.2026')

    for day in ('2026-03-10', '2026-04-02', '2026-05-03', '2026-06-04'):
        expense(day, -9.00)
    _unkeyed_rate(db)
    assert unquote(_export(server_port, auto_login).headers['X-Datev-Hint']) == ' '.join([
        handlers.DATEV_UNKEYED_RATES_HINT_ONE, handlers.DATEV_TAX_HINT.format(n=5, dates='10.03.2026, 02.04.2026, 03.05.2026')])


def test_over_http_a_refusal_is_still_a_redirect_without_the_headers(server_port, auto_login):
    build_world(auto_login.db)
    answer = post(server_port, '/datev/export', headers={'Origin': own_origin(server_port)}, csrf=auto_login.csrf,
                  form={'date_from': '2026-12-01', 'date_to': '2027-01-31'})
    assert answer.status == 303 and 'datev_export=error' in answer.headers['Location']
    assert 'X-Datev-Hint' not in answer.headers and 'X-Filename' not in answer.headers


def _block(db):
    page = PageMiscellaneous(db)
    return page.split('<h2>DATEV Export</h2>')[1].split('<h2>Zahlungszuordnungen</h2>')[0]


def test_the_page_has_an_empty_hidden_place_for_the_hint_below_the_form(tmp_db):
    block = _block(tmp_db)
    assert block.count('<p class="hint warnColor" id="datevStackHint" hidden></p>') == 1
    assert block.index('</form>') < block.index('id="datevStackHint"')
    assert '<form method="POST" action="/datev/export">' in block                       # ohne Skript sendet das Formular wie immer


def test_the_script_fetches_the_stack_follows_a_redirect_and_shows_the_hint_as_text(tmp_db):
    block = _block(tmp_db)
    script = block.split("form[action=\"/datev/export\"]")[1].split('</script>')[0]
    assert "fetch(form.action, {method: 'POST', body: new URLSearchParams(new FormData(form))})" in script
    assert 'if (r.redirected) { window.location.href = r.url; return null; }' in script
    assert "const hint = plain(r.headers.get('X-Datev-Hint'));" in script and 'note.textContent = hint;' in script
    assert "const name = plain(r.headers.get('X-Filename'));" in script and "a.download = name || 'EXTF_Buchungsstapel.csv';" in script
    assert "try { return value ? decodeURIComponent(value) : ''; } catch (e) { return ''; }" in script     # ein unlesbarer Kopf ist kein Fehler
    assert 'innerHTML' not in block
    assert DATEV_FETCH_FAILED == 'Der DATEV-Export ist nicht angekommen – bitte erneut versuchen.'
    assert "appMsg(appErrorText(error, failed), 'error');" in script and 'r.text()' not in script             # nie der Text der Antwort


def test_over_http_the_file_is_byte_for_byte_what_the_handler_delivers(server_port, auto_login, monkeypatch):
    """Auch Bytes, die kein Text sind, kommen unverändert an; der Hinweis des Stapels steht nur im Kopf."""
    stack = b'"EXTF";510\r\n\x80\x81\xfc;"x"\r\n'
    monkeypatch.setattr(handlers, 'handle_datev_export', lambda db, post: (handlers.DatevStack(stack, 'Hinweis: 100 % & mehr'), 'stapel.csv'))
    answer = _export(server_port, auto_login)
    assert answer.status == 200 and answer.body == stack
    assert answer.headers['Content-Length'] == str(len(stack))
    assert answer.headers['X-Datev-Hint'] == 'Hinweis%3A%20100%20%25%20%26%20mehr'
    assert unquote(answer.headers['X-Filename']) == 'stapel.csv'


# ── Das Skript in Node ───────────────────────────────────────────────────────

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const scenario = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const state = {messages: [], location: null, saved: null, sent: null, prevented: false};
const note = {hidden: true, textContent: ''};
const button = {disabled: false};
let onSubmit = null;
const form = {action: '/datev/export',
              addEventListener: function (type, fn) { if (type === 'submit') onSubmit = fn; },
              querySelector: function () { return button; }};
const location = {};
Object.defineProperty(location, 'href', {set: function (value) { state.location = value; }});
const sandbox = {
  document: {querySelector: function () { return form; }, getElementById: function () { return note; },
             createElement: function () { return {click: function () { state.saved = this.download; }, remove: function () {}}; },
             body: {appendChild: function () {}}},
  window: {fetch: true, location: location},
  URLSearchParams: function (data) { this.data = data; }, FormData: function (f) { this.form = f; },
  URL: {createObjectURL: function () { return 'blob:x'; }, revokeObjectURL: function () {}},
  setTimeout: function () {}, decodeURIComponent: decodeURIComponent,
  appMsg: function (text, type) { state.messages.push([text, type]); },
  fetch: function (url, init) {
    state.sent = [url, init.method];
    state.disabledWhileSending = button.disabled;
    if (scenario.network) return Promise.reject(new Error('net'));
    if (scenario.readable) return Promise.reject(Object.assign(new Error(scenario.readable), {readable: true}));
    return Promise.resolve({redirected: !!scenario.redirected, url: scenario.url || '', status: scenario.status, ok: scenario.status === 200,
                            headers: {get: function (name) { return (scenario.headers || {})[name] || null; }},
                            blob: function () { return Promise.resolve({}); }});
  }};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);
onSubmit({preventDefault: function () { state.prevented = true; }});
setTimeout(function () {
  state.note = [note.hidden, note.textContent];
  state.disabledAfter = button.disabled;
  process.stdout.write(JSON.stringify(state));
}, 20);
"""


def _run(tmp_path, tmp_db, scenario):
    block = _block(tmp_db)
    script = block.split('<script>')[1].split('(function() {\n            const p = new URLSearchParams')[0]
    assert script.count('\n        (function() {\n') == 1 and script.rstrip().endswith('})();')         # genau das eine Skript des Holens
    (tmp_path / 'script.js').write_text(footer_function('appErrorText') + script, encoding='utf-8')
    (tmp_path / 'harness.js').write_text(HARNESS, encoding='utf-8')
    (tmp_path / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')
    done = subprocess.run([NODE, str(tmp_path / 'harness.js'), str(tmp_path / 'script.js'), str(tmp_path / 'scenario.json')],
                          capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@NO_NODE
def test_in_node_the_stack_is_saved_and_the_hint_is_shown_as_text(tmp_path, tmp_db):
    state = _run(tmp_path, tmp_db, {'status': 200, 'headers': {'X-Datev-Hint': '2%20S%C3%A4tze%20%3Cb%3E', 'X-Filename': 'stapel%202026.csv'}})
    assert state['prevented'] and state['sent'] == ['/datev/export', 'POST'] and state['disabledWhileSending'] is True
    assert state['saved'] == 'stapel 2026.csv' and state['note'] == [False, '2 Sätze <b>']
    assert state['messages'] == [] and state['location'] is None and state['disabledAfter'] is False


@NO_NODE
def test_in_node_a_stack_without_a_hint_leaves_the_place_hidden_and_an_unreadable_header_is_no_error(tmp_path, tmp_db):
    state = _run(tmp_path, tmp_db, {'status': 200, 'headers': {'X-Datev-Hint': '%E0%A4%A', 'X-Filename': '%'}})
    assert state['saved'] == 'EXTF_Buchungsstapel.csv' and state['note'] == [True, ''] and state['messages'] == []
    assert state['disabledAfter'] is False


@NO_NODE
def test_in_node_a_redirect_is_followed_and_nothing_is_saved(tmp_path, tmp_db):
    state = _run(tmp_path, tmp_db, {'status': 200, 'redirected': True, 'url': 'http://127.0.0.1/miscellaneous?datev_export=confirm'})
    assert state['location'] == 'http://127.0.0.1/miscellaneous?datev_export=confirm'
    assert state['saved'] is None and state['messages'] == [] and state['note'] == [True, '']


@NO_NODE
@pytest.mark.parametrize('scenario, sentence', [
    ({'status': 403}, DATEV_FETCH_REFUSED),
    ({'status': 500}, DATEV_FETCH_FAILED),
    ({'network': True}, DATEV_FETCH_FAILED),
    ({'readable': 'Die Anmeldung ist abgelaufen.'}, 'Die Anmeldung ist abgelaufen.'),
], ids=['refused', 'server_error', 'no_connection', 'readable_reason'])
def test_in_node_a_failure_shows_a_fixed_sentence_and_frees_the_button(tmp_path, tmp_db, scenario, sentence):
    state = _run(tmp_path, tmp_db, scenario)
    assert state['messages'] == [[sentence, 'error']] and state['saved'] is None and state['location'] is None
    assert state['disabledAfter'] is False and state['note'] == [True, '']
    assert DATEV_FETCH_REFUSED == 'Der Server hat den Export abgelehnt – bitte die Seite neu laden und erneut versuchen.'
