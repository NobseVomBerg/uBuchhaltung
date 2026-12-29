# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Was eine offene Seite tut, wenn ihre Anfrage nicht ankommt: Anmeldung abgelaufen, Server neu gestartet, kein Netz, keine JSON-Antwort (``Footer`` in ``server/pages.py``).

Der Server prüft das Sicherheits-Token wie immer; er sagt der Seite nur zusätzlich, dass es daran lag (Kopf ``X-CSRF-Stale``). Sie holt sich dann ein neues und schickt die
Anfrage EINMAL noch einmal – nur für denselben Benutzer und dieselbe Version der App (``page_owner``). Geprüft wird mit dem echten Skript der Seite in Node gegen den echten Server.
Ohne Node bleiben die Prüfungen am Server. Alle Namen und Preise sind erfundene Testwerte.
"""
import json
import re
import shutil
import socket
import subprocess

import pytest

import auth
import userctx
import version
from server.pages import Footer, Header1, page_owner
from server.pages_login import PageLogin
from tests import installation
from tests.dom_helpers import Dom
from tests.http_client import FOREIGN_ORIGIN, get, own_origin, send

NODE = shutil.which('node')
NO_NODE = pytest.mark.skipif(NODE is None, reason='Node.js nicht installiert – die Prüfungen am Server laufen trotzdem')
ARTICLE = {'name': 'Beratung Test', 'unit': 'Std.', 'price': 85, 'taxRate': 19}
EXPIRED = 'Die Anmeldung ist abgelaufen. Bitte in einem neuen Tab anmelden und es dann hier noch einmal versuchen – die Eingaben stehen noch hier.'
OFFLINE = 'Der Server ist nicht erreichbar – die Eingaben stehen noch hier.'
UNANSWERED = 'Keine Antwort vom Server – die Eingaben stehen noch hier. Vor dem nächsten Versuch bitte prüfen, ob sie schon angekommen sind.'
CHANGED = 'Die Seite passt nicht mehr zur Anmeldung oder zur Version der App. Bitte in einem neuen Tab öffnen – die Eingaben stehen noch hier.'

# Die Seite im „Browser“: ihre Meta-Angaben und das Skript ihres Fußes; ``fetch`` geht an den echten Server (mit dem Cookie und der Herkunft, die ein Browser mitschickt).
HARNESS = r"""
const vm = require('vm');
const scenario = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));
const out = {requests: []}, timers = [], listeners = {}, metas = {};
for (const [name, content] of Object.entries(scenario.metas)) metas[name] = {content};
const bar = {style: {}, textContent: '', setAttribute(name, css) { this.style = {display: /display:(\w+)/.exec(css)[1]}; }};
const realFetch = globalThis.fetch;
const listen = target => (type, fn) => { (listeners[target + type] = listeners[target + type] || []).push(fn); };
const sandbox = {
  document: {querySelector: selector => metas[(/^meta\[name="([a-z-]+)"\]$/.exec(selector) || [])[1]] || null, getElementById: id => (id === 'app_msg' ? bar : null),
             addEventListener: listen('document '), createElement: () => ({}), body: {}, querySelectorAll: () => []},
  location: {href: scenario.base + '/about'},
  addEventListener: listen('window '), console, Headers, URL, URLSearchParams, FormData, AbortController, Promise,
  setTimeout: (fn, delay) => timers.push([fn, delay]), clearTimeout: id => { if (id) timers[id - 1] = null; },
  fetch: (url, init) => {
    const headers = new Headers((init || {}).headers || {});
    out.requests.push([((init || {}).method || 'GET').toUpperCase(), url, headers.get('X-CSRF-Token')]);
    headers.set('Origin', scenario.origin); if (scenario.cookie) headers.set('Cookie', scenario.cookie);
    return realFetch(scenario.base + url, Object.assign({}, init, {headers}));
  },
  APP_ACTIONS: [], scenario, metas, bar, listeners, emit: (name, value) => { out[name] = value; },
  wait: delay => timers.forEach((timer, i) => { if (timer && timer[1] <= delay) { timers[i] = null; timer[0](); } }),
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(scenario.script, sandbox);
vm.runInContext('(async () => {' + scenario.program + '\n})()', sandbox).then(() => { process.stdout.write(JSON.stringify(out)); process.exit(0); },
                                                                         error => { process.stderr.write(String(error && error.stack)); process.exit(1); });
"""

QUICK_ADD = """
var article = {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(scenario.article)};
var attempt = async function (url, init) {              // die Antwort oder der Satz, den jede Seite daraus macht
  try { return await (await fetch(url, init)).json(); } catch (error) { return 'Fehler: ' + error; }
};
"""


def cookie(token):
    return f'session={token}'


@pytest.fixture
def site(server_port):
    """Zwei Benutzer mit Anmeldung; ``page()`` ist eine Seite des ersten, wie sie in seinem Browser offen steht."""
    installation.set_up(auto_login=False, users=(('zweite', False),))

    class Site:
        port, token, db = server_port, auth.create_session(installation.ADMIN), installation.open_db(installation.ADMIN)

        def page(self, path='/about'):
            answer = get(self.port, path, headers={'Cookie': cookie(self.token)})
            assert answer.status == 200
            return answer.text

        def names(self, username=installation.ADMIN):
            return [row[1] for row in installation.open_db(username).fetch_articles()]

        def run(self, tmp_path, page, program, token=None, base=None, origin=None):
            (script,) = [text for text in Dom(page).scripts if 'window.fetch = ' in text]
            own = own_origin(self.port)
            metas = {tag['name']: tag['content'] for tag in Dom(page).all('meta') if 'name' in tag}
            scenario = {'metas': metas, 'script': script, 'program': QUICK_ADD + program, 'article': ARTICLE, 'cookie': cookie(token or self.token), 'base': base or own,
                        'origin': origin or own}
            harness, data = tmp_path / 'page_harness.js', tmp_path / 'page_scenario.json'
            harness.write_text(HARNESS, encoding='utf-8')
            data.write_text(json.dumps(scenario), encoding='utf-8')
            done = subprocess.run([NODE, str(harness), str(data)], capture_output=True, text=True, encoding='utf-8', timeout=60)
            assert done.returncode == 0, done.stderr
            return json.loads(done.stdout)

    return Site()


def token_of(page):
    return Dom(page).one('meta', name='csrf-token')['content']


# ── 1. Der Server: Er lehnt ab wie immer und nennt den Grund ─────────────────

@pytest.mark.parametrize('token', ['', 'falsch', 'f' * 64])
def test_a_request_with_a_stale_token_is_refused_and_says_so_in_a_header(site, token):
    headers = {'Cookie': cookie(site.token), 'Origin': own_origin(site.port), 'Content-Type': 'application/json', 'X-CSRF-Token': token}

    answer = send(site.port, 'POST', '/articles/quick-add', headers, json.dumps(ARTICLE).encode())

    assert answer.status == 403 and answer.headers['X-CSRF-Stale'] == '1' and site.names() == []


def test_only_the_token_check_carries_the_header(site):
    """Eine fremde Herkunft bleibt eine Ablehnung ohne zweiten Versuch – und eine angenommene Anfrage trägt den Kopf nicht."""
    headers = {'Cookie': cookie(site.token), 'Content-Type': 'application/json', 'X-CSRF-Token': token_of(site.page())}

    foreign = send(site.port, 'POST', '/articles/quick-add', {**headers, 'Origin': FOREIGN_ORIGIN}, json.dumps(ARTICLE).encode())
    assert foreign.status == 403 and foreign.headers['X-CSRF-Stale'] is None and site.names() == []

    own = send(site.port, 'POST', '/articles/quick-add', {**headers, 'Origin': own_origin(site.port)}, json.dumps(ARTICLE).encode())
    assert own.status == 200 and own.headers['X-CSRF-Stale'] is None and site.names() == [ARTICLE['name']]


def test_a_page_names_its_user_and_its_version_only_as_a_fingerprint(monkeypatch):
    def owner(user):
        userctx.set_user(user)
        try:
            assert Dom(Header1()).one('meta', name='page-owner')['content'] == page_owner()
            return page_owner()
        finally:
            userctx.clear()

    first, second = owner('alice'), owner('bob')
    assert first == owner('alice') and first != second
    assert re.fullmatch('[0-9a-f]{16}', first) and re.fullmatch('[0-9a-f]{16}', second)
    monkeypatch.setattr(version, 'APP_VERSION', version.APP_VERSION + '1')
    assert owner('alice') not in (first, second)


# ── 2. Die Seite: neues Token, ein zweiter Versuch ───────────────────────────

@NO_NODE
def test_a_page_with_a_valid_token_sends_its_request_once(site, tmp_path):
    page = site.page()

    out = site.run(tmp_path, page, "emit('answer', await attempt('/articles/quick-add', article));")

    assert out['answer']['success'] is True and out['requests'] == [['POST', '/articles/quick-add', token_of(page)]]
    assert site.names() == [ARTICLE['name']]


@NO_NODE
def test_after_a_restart_of_the_server_the_page_gets_a_new_token_and_sends_the_request_again(site, tmp_path, monkeypatch):
    """Der Schlüssel der Token lebt nur im Server: Nach einem Neustart gilt das Token jeder offenen Seite nicht mehr – die Anmeldung schon."""
    page = site.page()
    monkeypatch.setattr(auth, '_APP_SECRET', b'nach dem Neustart')
    old, new = token_of(page), token_of(site.page())
    assert old != new

    out = site.run(tmp_path, page, """
        emit('answer', await attempt('/articles/quick-add', article)); emit('meta', metas['csrf-token'].content); emit('untouched', article);
        scenario.article.name = 'Schulung Test'; article.body = JSON.stringify(scenario.article);
        emit('next', await attempt('/articles/quick-add', article));
        var form = {method: 'post', elements: {}, hasAttribute: function () { return false; }, querySelector: function () { return this.field; }, field: {value: ''}};
        listeners['document submit'].forEach(function (hear) { hear({target: form}); }); emit('form', form.field.value);""")

    assert out['answer']['success'] is True and out['next']['success'] is True and site.names() == ['Beratung Test', 'Schulung Test']        # jede genau einmal
    assert out['requests'] == [['POST', '/articles/quick-add', old], ['GET', '/about', None], ['POST', '/articles/quick-add', new], ['POST', '/articles/quick-add', new]]
    assert out['meta'] == new and out['form'] == new                         # auch die Formulare der Seite
    assert out['untouched']['headers'] == {'Content-Type': 'application/json'}


@NO_NODE
def test_a_form_sent_by_script_carries_the_new_token_in_its_field_too(site, tmp_path, monkeypatch):
    page = site.page()
    monkeypatch.setattr(auth, '_APP_SECRET', b'nach dem Neustart')

    out = site.run(tmp_path, page, """
        var body = new URLSearchParams({csrf: metas['csrf-token'].content, name: 'Aus dem Formular', unit: 'Std.', unit_price: '10', tax_rate: '19'});
        var answer = await fetch('/masterdata/articles/add', {method: 'POST', body: body});
        emit('answer', [answer.status, answer.redirected, new URL(answer.url).pathname, body.get('csrf') === metas['csrf-token'].content]);""")

    assert out['answer'] == [200, True, '/masterdata/articles', True] and [request[0] for request in out['requests']] == ['POST', 'GET', 'POST']
    assert site.names() == ['Aus dem Formular']


@NO_NODE
def test_the_input_of_a_page_never_goes_to_another_user_or_another_version(site, tmp_path, monkeypatch):
    page = site.page()

    other = site.run(tmp_path, page, "emit('answer', await attempt('/articles/quick-add', article));", token=auth.create_session('zweite'))
    assert other['answer'] == 'Fehler: ' + CHANGED and [request[:2] for request in other['requests']] == [['POST', '/articles/quick-add'], ['GET', '/about']]
    assert site.names('zweite') == [] and site.names() == []

    monkeypatch.setattr(auth, '_APP_SECRET', b'nach dem Neustart')
    monkeypatch.setattr(version, 'APP_VERSION', version.APP_VERSION + '1')
    newer = site.run(tmp_path, page, "emit('answer', await attempt('/articles/quick-add', article));")
    assert newer['answer'] == 'Fehler: ' + CHANGED and len(newer['requests']) == 2 and site.names() == []


@NO_NODE
def test_a_second_refusal_is_the_last_one(site, tmp_path, monkeypatch):
    """Lehnt der Server auch das neue Token ab, fragt die Seite nicht im Kreis."""
    page = site.page()
    monkeypatch.setattr(auth, 'check_csrf', lambda *given: False)

    out = site.run(tmp_path, page, "emit('answer', await attempt('/articles/quick-add', article));")

    assert out['answer'] == 'Fehler: ' + CHANGED and [request[0] for request in out['requests']] == ['POST', 'GET', 'POST'] and site.names() == []


@NO_NODE
def test_a_refusal_for_another_reason_reaches_the_page_as_it_is(site, tmp_path):
    out = site.run(tmp_path, site.page(), "var answer = await fetch('/articles/quick-add', article); emit('status', answer.status);", origin=FOREIGN_ORIGIN)

    assert out['status'] == 403 and len(out['requests']) == 1 and site.names() == []


# ── 3. Die Seite: sagen, was los ist ─────────────────────────────────────────

@NO_NODE
def test_an_expired_login_is_named_instead_of_a_technical_error(site, tmp_path):
    page = site.page()
    auth.delete_session(site.token)

    out = site.run(tmp_path, page, """emit('answers', [await attempt('/articles/quick-add', article), await attempt('/about')]);
        await fetch('/articles/quick-add', article).catch(function (error) { emit('text', [appErrorText(error, 'fester Satz'), appErrorText(new Error('intern'), 'fester Satz'), error.expired]); });""")

    assert out['answers'] == ['Fehler: ' + EXPIRED] * 2 and out['text'] == [EXPIRED, 'fester Satz', True] and site.names() == []       # expired: eine Schleife hört daran auf


@pytest.fixture
def nobody():
    """Eine Adresse, unter der niemand antwortet."""
    with socket.socket() as closed:
        closed.bind(('127.0.0.1', 0))
        yield f'http://127.0.0.1:{closed.getsockname()[1]}'


@NO_NODE
def test_a_server_that_does_not_answer_is_named_and_an_aborted_request_stays_one(site, tmp_path, nobody):
    """Eine Anfrage, die etwas ändert, kann angekommen sein – verloren ging dann nur die Antwort: Der Satz behauptet nicht, es sei nichts geschehen."""
    out = site.run(tmp_path, site.page(), """
        emit('answers', [await attempt('/about'), await attempt('/about', {method: 'head'}), await attempt('/articles/quick-add', article)]);
        for (var path of ['/about', '/articles/quick-add']) {
          var stop = new AbortController(); stop.abort();
          try { await fetch(path, {method: path === '/about' ? 'GET' : 'POST', signal: stop.signal}); } catch (error) { emit(path, [error.name, !!error.readable]); }
        }""", base=nobody)

    assert out['answers'] == ['Fehler: ' + OFFLINE] * 2 + ['Fehler: ' + UNANSWERED]
    assert out['/about'] == out['/articles/quick-add'] == ['AbortError', False]


@NO_NODE
@pytest.mark.parametrize('answered, message', [(1, OFFLINE), (2, UNANSWERED)], ids=['beim-neuen-Token', 'beim-zweiten-Versuch'])
def test_the_server_leaves_while_the_page_renews_its_token(site, tmp_path, monkeypatch, nobody, answered, message):
    """Abgelehnt ist nichts geschehen; der zweite Versuch dagegen kann angekommen sein."""
    page = site.page()
    monkeypatch.setattr(auth, '_APP_SECRET', b'nach dem Neustart')

    out = site.run(tmp_path, page, f"""
        var here = scenario.base, asked = 0;
        Object.defineProperty(scenario, 'base', {{get: function () {{ return asked++ < {answered} ? here : {json.dumps(nobody)}; }}}});
        emit('answer', await attempt('/articles/quick-add', article));""")

    assert out['answer'] == 'Fehler: ' + message and len(out['requests']) == answered + 1 and site.names() == []


@NO_NODE
def test_an_answer_that_is_no_json_names_its_status_and_stays_readable_as_text(site, tmp_path):
    out = site.run(tmp_path, site.page(), """
        emit('answers', [await attempt('/about'), await attempt('/gibt-es-nicht')]);
        emit('text', (await (await fetch('/about')).text()).indexOf('<title>'));""")

    assert out['answers'][0] == 'Fehler: Der Server hat unerwartet geantwortet (Status 200).' and out['text'] > 0
    assert re.fullmatch(r'Fehler: Der Server hat unerwartet geantwortet \(Status \d+\)\.', out['answers'][1])


@NO_NODE
def test_a_request_nobody_watches_still_shows_its_readable_error(site, tmp_path):
    out = site.run(tmp_path, site.page(), """
        var stopped = 0, event = function (reason) { return {reason: reason, preventDefault: function () { stopped++; }}; };
        var hear = listeners['window unhandledrejection'][0];
        hear(event(new Error('intern'))); hear(event(undefined)); emit('silent', [bar.textContent, stopped]);
        hear(event(appReadable('Ein Satz.'))); emit('shown', [bar.textContent, bar.style.display, stopped]);""")

    assert out['silent'] == ['', 0] and out['shown'] == ['Ein Satz.', 'block', 1]


# ── 4. Meldungen am Seitenrand ───────────────────────────────────────────────

@NO_NODE
def test_the_clock_of_an_earlier_message_does_not_hide_a_later_one(site, tmp_path):
    out = site.run(tmp_path, site.page(), """
        appMsg('gespeichert', 'success'); appMsg('abgelehnt', 'error'); wait(5000); emit('error', [bar.textContent, bar.style.display]);
        appMsg('gespeichert', 'success'); appMsg('fertig', 'info'); wait(5000); emit('info', [bar.textContent, bar.style.display]);
        appMsg('bleibt', 'success', true); wait(5000); emit('stay', [bar.textContent, bar.style.display]);""")

    assert out == {'requests': [], 'error': ['abgelehnt', 'block'], 'info': ['fertig', 'none'], 'stay': ['bleibt', 'block']}


def test_the_script_is_plain_and_every_page_links_its_icon_from_the_root():
    (script,) = [text for text in Dom(Footer()).scripts if 'window.fetch = ' in text]
    code = re.sub(r'/\*.*?\*/', '', script, flags=re.S)
    assert not re.search(r'(?<![A-Za-z0-9_$.])(const|let)\s', code) and '=>' not in code and '`' not in code and 'innerHTML' not in code
    for page in (Header1(), PageLogin()):                                                # die Anmeldung steht an jeder Adresse, die ohne Sitzung aufgerufen wird
        assert Dom(page).one('link', rel='icon')['href'] == '/favicon.ico'               # relativ gäbe es auf /masterdata/… eine Anfrage ins Leere
