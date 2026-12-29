# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Das gemeinsame Skript der Auswertungen (``static/js/reports.js``): BWA, EÜR, Summen- und Saldenliste, Liquidität und Voranmeldung laden ihre Dateien und
klappen ihre Konten mit denselben Funktionen auf. Es läuft hier in Node (``vm``, ohne Browser) gegen das kleine DOM aus ``tests/js_dom.py`` und gegen die
Zeilen, die ``group_row`` und ``account_row`` schreiben. Dazu die Bausteine selbst: Jeder Wert steht maskiert da.

Alle Namen sind erfundene Testwerte.
"""
import json
import re
import shutil
import subprocess

import pytest

from server.pages_bwa import account_row, choice_form, file_buttons, group_row, numbers, report_script
from tests.dom_helpers import calls, script_file
from tests.js_dom import MINI_DOM_JS

NODE = shutil.which('node')
NO_NODE = pytest.mark.skipif(NODE is None, reason='Node ist nicht installiert')
HOSTILE = '<script>alert(1)</script>"x'

HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const [, , sourceFile, scenarioFile] = process.argv;
const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));
const document = miniPage([]), files = [];
function make(tag, attributes, text) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text) node.textContent = text;
  document.body.append(node);
  return node;
}
const rows = {};
for (const [key, count] of Object.entries(scenario.groups)) {
  make('span', {class: 'split-toggle-icon', id: 'report-icon-' + key}, '\u25B6');
  rows[key] = Array.from({length: count}, () => { const row = make('tr', {'data-report-parent': key}); row.hidden = true; return row; });
}
if (scenario.accounts !== undefined) { make('input', {type: 'checkbox', id: 'reportAccounts'}).checked = scenario.accounts; }
const sandbox = {document, console, appDownload: url => files.push(url)};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(sourceFile, 'utf8'), sandbox);
const shown = [];
for (const action of scenario.actions) {
  vm.runInContext(action, sandbox);
  shown.push(Object.fromEntries(Object.entries(rows).map(([key, list]) => [key, [document.getElementById('report-icon-' + key).textContent, ...list.map(row => !row.hidden)]])));
}
console.log(JSON.stringify({files, shown}));
"""


def run_script(tmp_path, actions, groups=None, addresses=None, **scenario):
    """Führt ``actions`` nacheinander aus: ``files`` (die geladenen Adressen) und ``shown`` – nach jedem Schritt je Gruppe ihr Zeichen und ob ihre Zeilen zu sehen sind."""
    harness, script, data = (tmp_path / name for name in ('harness.js', 'page.js', 'scenario.json'))
    harness.write_text(MINI_DOM_JS + HARNESS, encoding='utf-8')
    script.write_text(script_file('reports', **(addresses or {'pdf': ''})), encoding='utf-8')
    data.write_text(json.dumps({'actions': actions, 'groups': groups or {}, **scenario}), encoding='utf-8')
    done = subprocess.run([NODE, str(harness), str(script), str(data)], capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


CLOSED, OPEN = '▶', '▼'


@NO_NODE
def test_a_click_on_a_line_opens_and_closes_the_accounts_of_that_line_only(tmp_path):
    shown = run_script(tmp_path, ["reportToggle('costs')", "reportToggle('n-other')", "reportToggle('costs')"], {'costs': 2, 'n-other': 1})['shown']
    assert shown == [{'costs': [OPEN, True, True], 'n-other': [CLOSED, False]},
                     {'costs': [OPEN, True, True], 'n-other': [OPEN, True]},
                     {'costs': [CLOSED, False, False], 'n-other': [OPEN, True]}]


@NO_NODE
def test_the_button_opens_every_line_as_long_as_one_is_closed_and_then_closes_them_all(tmp_path):
    shown = run_script(tmp_path, ["reportToggle('a')", 'reportToggleAll()', 'reportToggleAll()'], {'a': 1, 'b': 2})['shown']
    assert shown[1:] == [{'a': [OPEN, True], 'b': [OPEN, True, True]}, {'a': [CLOSED, False], 'b': [CLOSED, False, False]}]


@NO_NODE
def test_a_line_that_does_not_exist_changes_nothing(tmp_path):
    assert run_script(tmp_path, ["reportToggle('gibt-es-nicht')", 'reportToggleAll()'])['shown'] == [{}, {}]


@NO_NODE
@pytest.mark.parametrize('accounts, suffix', [(True, '&accounts=1'), (False, '&accounts=0'), (None, '')])
def test_a_file_takes_the_tick_for_the_accounts_where_the_page_has_one(tmp_path, accounts, suffix):
    """Das Häkchen „mit Kontennachweis“ gilt für jede Datei der Seite; eine Seite ohne es lädt die Adresse, wie sie ist."""
    tick = {} if accounts is None else {'accounts': accounts}
    done = run_script(tmp_path, ["reportFile('pdf')", "reportFile('csv')"], addresses={'pdf': '/x/pdf?year=2026', 'csv': '/x/csv?year=2026'}, **tick)
    assert done['files'] == [f'/x/pdf?year=2026{suffix}', f'/x/csv?year=2026{suffix}']


def test_the_script_uses_only_var_and_function_and_the_ids_the_rows_carry():
    script = script_file('reports')
    for forbidden in ('const ', 'let ', '=>', 'innerHTML', 'eval('):
        assert forbidden not in script, forbidden
    assert re.findall(r'^function (\w+)\(', script, flags=re.M) == ['reportFile', 'reportSetGroup', 'reportToggle', 'reportToggleAll']
    assert "substring(12)" in script and len('report-icon-') == 12
    assert 'id="report-icon-k"' in group_row('k', 'Zeile', '', True) and 'data-report-parent="k"' in account_row('k', '')
    assert calls(file_buttons('pdf', 'csv')) == ["reportFile('pdf')", "reportFile('csv')"]


def test_every_value_of_the_blocks_is_escaped():
    escaped = '&lt;script&gt;alert(1)&lt;/script&gt;&quot;x'
    for html in (numbers([HOSTILE]), group_row('k', HOSTILE, '', True), group_row('k', HOSTILE, '', False),
                 choice_form(HOSTILE, HOSTILE, HOSTILE, HOSTILE, HOSTILE, {HOSTILE: HOSTILE}, '')):
        assert escaped in html and HOSTILE not in html
    assert '</script>"x' not in report_script(pdf=HOSTILE) and report_script(pdf=HOSTILE).count('</script>') == 2             # die Daten und die Datei
