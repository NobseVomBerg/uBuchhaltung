# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Skripte der Seiten: Dateien in ``static/js``, eingebunden mit ``pages.script``.

* Der Quelltext einer Seite trägt kein Skript, nur Daten: Das prüft der Durchlauf über alle Seiten (``tests/test_output_sweep.py``, ``markup_problems``).
* Jede Datei ist gültiges JavaScript, trägt den Kopf mit der Lizenz und sagt, wofür sie da ist.
* Der Server liefert genau diese Dateien aus, auch ohne Anmeldung (die Anmeldeseite am Handy bindet eine ein) – und unter ``/js/`` nichts anderes.
"""
import json
import os
import re
import shutil
import subprocess
from urllib.parse import quote

import pytest

from server.pages import message, script
from tests import installation
from tests.dom_helpers import SCRIPTS, Dom, markup_problems, script_file, script_names, shown_message
from tests.entry_form_helpers import execute
from tests.http_client import get, own_origin, post
from tests.page_js import NO_NODE, use_page
from version import APP_VERSION

NAMES = sorted(path.stem for path in SCRIPTS.iterdir())
HOSTILE = '</script><img src=x onerror=alert(1)> & "\u2028\'%s'


# ── Einbinden ────────────────────────────────────────────────────────────────

def test_a_script_is_a_file_with_the_version_and_its_data_are_a_block_before_it():
    assert script('links') == f'<script src="/js/links.js?v={APP_VERSION}"></script>'
    html = script('receipt', id=7, linked=[HOSTILE], suggest=None)
    assert html == (f'<script type="application/json" id="receipt_data">{Dom(html).scripts and re.search(r">(.*?)</script>", html)[1]}</script>\n'
                    f'<script src="/js/receipt.js?v={APP_VERSION}"></script>')
    block, included = re.findall(r'<script[^>]*>(.*?)</script>', html, re.S)
    assert json.loads(block) == {'id': 7, 'linked': [HOSTILE], 'suggest': None} and included == ''
    assert not set('<>&\u2028') & set(block) and markup_problems(html) == []


@NO_NODE
def test_a_number_without_end_in_the_stock_does_not_stop_the_script_of_a_page(server_port, auto_login, tmp_path):
    """JSON kennt weder Unendlich noch NaN: Ein Datenblock, den der Browser nicht lesen kann, hielte das ganze Skript der Maske an."""
    auto_login.db.insert_article(name='Ohne Ende', unit='Std.', unit_price=1, tax_rate=19, description='')
    auto_login.db.insert_article(name='Ohne Anfang', unit='Std.', unit_price=1, tax_rate=19, description='')
    execute(auto_login.db, "UPDATE Articles SET TaxRate = CASE Name WHEN 'Ohne Ende' THEN 9e999 ELSE -9e999 END")
    out = use_page(tmp_path, server_port, '/invoice', """out.read = Object.values(articlesData).map(article => [article.name, String(article.taxRate)]);
        filterArticles('ohne'); out.found = document.querySelectorAll('.article-option').length;""")
    assert sorted(out['read']) == [['Ohne Anfang', '-Infinity'], ['Ohne Ende', 'Infinity']] and out['found'] == 2
    assert script('x', nan=float('nan')).split('</script>')[0].endswith('{"nan": null}')


def test_a_message_is_data_and_without_a_text_there_is_none():
    html = message(HOSTILE, 'warn', stay=True)
    assert shown_message(html) == [HOSTILE, 'warn', True] and [attrs['type'] for tag, attrs in Dom(html).tags] == ['application/json']
    assert message('x') == '<script type="application/json" data-message>["x", "error", false]</script>'
    assert message('') == message(None) == '' and shown_message('<p></p>') is None


@NO_NODE
@pytest.mark.parametrize('path, look', [('/transactions?err=', 'background:#f8d7da'), ('/receipts?msg=', 'background:#d1ecf1')], ids=['Fehler', 'Hinweis'])
def test_the_page_shows_the_message_of_its_address_as_text(server_port, auto_login, tmp_path, path, look):
    out = use_page(tmp_path, server_port, path + quote(HOSTILE, safe=''), "out.shown = [message(), $('app_msg').getAttribute('style')];")
    assert out['shown'][0] == HOSTILE and out['shown'][1].startswith(look) and 'display:block' in out['shown'][1]


# ── Die Dateien ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize('name', NAMES)
def test_every_script_names_its_licence_and_its_purpose(name):
    lines = script_file(name).split('\n')
    assert re.fullmatch('[a-z_]+', name)
    licence = (SCRIPTS.parent.parent / 'version.py').read_text(encoding='utf-8').split('\n')[:3]                  # derselbe Kopf wie in jedem Modul
    assert lines[:3] == [line.replace('# ', '// ', 1) for line in licence] and 'SPDX-License-Identifier' in lines[0]
    assert lines[3].startswith('// ') and len(lines[3]) > 30


@NO_NODE
def test_every_script_is_valid_javascript(tmp_path):
    """Alle in EINEM Aufruf: ``vm.Script`` liest eine Datei wie ein klassisches Skript des Browsers."""
    check = tmp_path / 'check.js'
    check.write_text("const fs = require('fs'), vm = require('vm');\nfor (const file of process.argv.slice(2)) new vm.Script(fs.readFileSync(file, 'utf8'), {filename: file});\n", encoding='utf-8')
    done = subprocess.run([shutil.which('node'), str(check), *(str(SCRIPTS / f'{name}.js') for name in NAMES)], capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0, done.stderr


# ── Ausliefern ───────────────────────────────────────────────────────────────

def test_the_server_delivers_every_script_without_a_login(server_port):
    installation.set_up(auto_login=False)
    for name in NAMES:
        resp = get(server_port, f'/js/{name}.js?v={APP_VERSION}')
        assert resp.status == 200 and resp.headers['Content-Type'] == 'text/javascript; charset=utf-8', name
        assert resp.body.decode('utf-8').replace('\r\n', '\n') == script_file(name) and resp.headers['X-Content-Type-Options'] == 'nosniff'
    assert script_names(get(server_port, '/login?m=1').text) == ['mobile']


@pytest.mark.parametrize('path', ['/js/', '/js', '/js/gibt_es_nicht.js', '/js/app', '/js/app.js/', '/js/../buch.css', '/js/..%2fbuch.css', '/js/%2e%2e/%2e%2e/version.py', '/JS/app.js'])
def test_nothing_else_is_reachable_below_the_address(server_port, path):
    installation.set_up(auto_login=False)
    resp = get(server_port, path)
    assert (resp.status, resp.headers.get('Location')) == (303, '/login') and resp.body == b''


def test_the_exception_is_for_reading_only(server_port):
    installation.set_up(auto_login=False)
    resp = post(server_port, '/js/app.js', headers={'Origin': own_origin(server_port)}, form={'x': '1'})
    assert (resp.status, resp.headers.get('Location')) == (303, '/login')


def test_the_folder_holds_only_scripts():
    assert {os.path.splitext(name)[1] for name in os.listdir(SCRIPTS)} == {'.js'}
