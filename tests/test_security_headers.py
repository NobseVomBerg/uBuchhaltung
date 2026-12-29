# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Schutz-Header, der Kopf ``Server`` und zu große IDs.

* Jede Seite trägt eine Content-Security-Policy, die alles Fremde sperrt: Käme trotz Maskierung einmal fremder Text als Skript in eine Seite, lüde es nichts nach und
  schickte per fetch, Bild oder Formular nichts hinaus. Ein PDF trägt sie nicht – der Betrachter des Browsers ist selbst eine Seite, die ihre Regeln stören.
* ``Referrer-Policy: same-origin``: Ein Verweis nach draußen verrät die Adresse der App nicht. ``no-referrer`` wäre falsch: Der Browser schickte dann auch an die App
  ``Origin: null``, und sie lehnte jedes Formular ab.
* Eine ID, die nicht in 64 Bit passt, ist eine ungültige Anfrage und kein interner Fehler.
"""
import os
import re

import pytest

from server import app as server_app
from tests import installation
from tests.conftest import PROJECT_ROOT
from tests.http_client import KeepAlive, get, own_origin, post, send

PAGES = ['/about', '/dashboard', '/transactions', '/invoice', '/quote', '/euer', '/ustva', '/masterdata/contacts', '/m', '/miscellaneous', '/receipts', '/worktime', '/gibt-es-nicht']


def policy(resp):
    """Die Regeln als ``{Name: [Werte]}``; genau ein Kopf."""
    given = resp.headers.get_all('Content-Security-Policy')
    assert given is not None and len(given) == 1
    return {name: values for name, *values in (rule.split() for rule in given[0].split(';'))}


# ── Die Köpfe ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('path', PAGES)
def test_every_page_locks_everything_foreign_out(server_port, auto_login, path):
    resp = get(server_port, path)
    assert resp.headers['Content-Type'].startswith('text/html')
    assert policy(resp) == {
        'default-src': ["'none'"], 'script-src': ["'self'", "'unsafe-inline'"], 'style-src': ["'self'", "'unsafe-inline'"], 'img-src': ["'self'", 'data:'],
        'connect-src': ["'self'"], 'manifest-src': ["'self'"], 'form-action': ["'self'"], 'base-uri': ["'none'"], 'frame-ancestors': ["'none'"]}
    assert resp.headers.get_all('Referrer-Policy') == ['same-origin']
    assert resp.headers.get_all('X-Frame-Options') == ['DENY'] and resp.headers.get_all('X-Content-Type-Options') == ['nosniff']


def test_the_pages_before_the_login_and_refusals_carry_them_too(server_port):
    assert 'default-src' in policy(get(server_port, '/setup'))
    installation.set_up(auto_login=False)
    refused = post(server_port, '/login', headers={'Origin': 'http://evil.example'}, form={'username': 'admin'})
    for resp in (get(server_port, '/login'), get(server_port, '/login?m=1'), refused):
        assert 'default-src' in policy(resp)
    assert refused.status == 403


def test_a_broken_request_line_gets_them_as_well(server_port, auto_login):
    resp = send(server_port, 'KAPUTT', '/about')
    assert resp.status == 501 and 'default-src' in policy(resp) and resp.headers['Referrer-Policy'] == 'same-origin'


@pytest.mark.parametrize('path, kind', [('/buch.css', 'text/css'), ('/js/app.js', 'text/javascript'), ('/favicon.ico', 'image/'), ('/transactions/search?q=x', 'application/json')])
def test_an_answer_that_is_no_page_carries_no_policy_for_pages(server_port, auto_login, path, kind):
    resp = get(server_port, path)
    assert 'Content-Security-Policy' not in resp.headers and resp.headers['Referrer-Policy'] == 'same-origin'


def test_a_pdf_carries_no_policy_for_pages(server_port, auto_login):
    resp = get(server_port, '/euer/pdf?from=2026-01-01&to=2026-12-31')
    assert resp.headers['Content-Type'] == 'application/pdf' and resp.body.startswith(b'%PDF')
    assert 'Content-Security-Policy' not in resp.headers and resp.headers['Referrer-Policy'] == 'same-origin'


def test_the_policy_of_a_page_does_not_reach_the_next_answer_of_the_connection(server_port, auto_login):
    with KeepAlive(server_port) as conn:
        assert 'Content-Security-Policy' in conn.get('/about').headers
        assert 'Content-Security-Policy' not in conn.get('/buch.css').headers
        assert 'Content-Security-Policy' in conn.get('/about').headers


def test_no_answer_names_the_versions_of_the_server(server_port, auto_login):
    for resp in (get(server_port, '/about'), get(server_port, '/gibt-es-nicht'), send(server_port, 'KAPUTT', '/about'), get(server_port, '/buch.css')):
        assert resp.headers.get_all('Server') == ['uBuchhaltung']


# ── Was die Regeln sperren, kommt in keiner Seite vor ────────────────────────
def _sources():
    for folder in ('server', 'demo'):
        for name in sorted(os.listdir(os.path.join(PROJECT_ROOT, folder))):
            if name.endswith('.py'):
                with open(os.path.join(PROJECT_ROOT, folder, name), encoding='utf-8') as file:
                    yield f'{folder}/{name}', file.read()
    for name in ('buch.css', 'mobil.css', *(f'js/{name}' for name in sorted(os.listdir(os.path.join(PROJECT_ROOT, 'static', 'js'))))):
        with open(os.path.join(PROJECT_ROOT, 'static', name), encoding='utf-8') as file:
            yield f'static/{name}', file.read()


FORBIDDEN = {
    'ein Skript, das nicht zur App gehört': r'<script[^>]*\ssrc\s*=(?!"/js/\{name\}\.js\?v=\{APP_VERSION\}">)',
    'ein Rahmen oder ein eingebettetes Objekt': r'<(?:iframe|frame|embed|object|base)\b',
    'Inhalt von einem fremden Server': r'''(?:\ssrc|\saction|formaction)\s*=\s*\\?["']?(?:https?:)?//''',
    'ein Stylesheet oder Bild von einem fremden Server': r'''(?:@import|url\()\s*["']?(?:https?:)?//''',
    'Code aus Text': r'''\beval\(|\bnew Function\(|\bset(?:Timeout|Interval)\(\s*["'`]''',
    'ein Worker': r'\bnew (?:Shared)?Worker\(|serviceWorker|importScripts',
}


@pytest.mark.parametrize('what', FORBIDDEN)
def test_no_page_uses_what_the_policy_forbids(what):
    found = [f'{name}:{text[:match.start()].count(chr(10)) + 1} {match.group()!r}' for name, text in _sources() for match in re.finditer(FORBIDDEN[what], text, re.I)]
    assert found == [], f'{what}: Die Content-Security-Policy (server/app.py) sperrt das'


@pytest.mark.parametrize('what, text', [
    ('ein Skript, das nicht zur App gehört', '<script defer src="/x.js">'), ('ein Rahmen oder ein eingebettetes Objekt', '<iframe src="/x">'),
    ('Inhalt von einem fremden Server', "<img src='https://bild.example/x.png'>"), ('Inhalt von einem fremden Server', '<form method="post" action="//fremd.example/">'),
    ('ein Stylesheet oder Bild von einem fremden Server', 'background: url("https://bild.example/x.png")'), ('Code aus Text', "setTimeout('weiter()', 5)"),
    ('ein Worker', "new Worker('/w.js')")])
def test_the_check_finds_what_it_looks_for(what, text):
    assert re.search(FORBIDDEN[what], text, re.I)


# ── Zu große IDs ─────────────────────────────────────────────────────────────
JSON = {'Content-Type': 'application/json'}
ID_ROUTES = {
    '/invoice/status': '{"invoice_id": %s, "status": "sent"}', '/quote/status': '{"quote_id": %s, "status": "sent"}', '/invoice/delete-payment': '{"payment_id": %s}',
    '/invoice/send-email': '{"invoice_id": %s, "recipient_email": "kunde@example.com", "message_text": "x"}',
    '/invoice/link-payment': '{"invoice_id": %s, "transaction_id": 1}',
}


@pytest.mark.parametrize('value', ['9223372036854775808', '-1', '0', '1.5', '"01"', 'true', '[1]', '1e400', '1' + '0' * 400], ids=lambda value: value[:22])
@pytest.mark.parametrize('route', ID_ROUTES)
def test_an_id_that_can_be_none_is_an_invalid_request(server_port, auto_login, capfd, route, value):
    resp = send(server_port, 'POST', route, {**JSON, 'Origin': own_origin(server_port), 'X-CSRF-Token': auto_login.csrf}, ID_ROUTES[route] % value)
    assert resp.status == 400 and '"success": false' in resp.text
    assert 'Traceback' not in capfd.readouterr().err


def test_the_policy_is_the_one_the_server_sends():
    assert server_app.CONTENT_SECURITY_POLICY.isascii() and '\n' not in server_app.CONTENT_SECURITY_POLICY and "'unsafe-eval'" not in server_app.CONTENT_SECURITY_POLICY
