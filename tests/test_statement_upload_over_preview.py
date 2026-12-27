# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Ein neuer Upload lässt keine Karte der Import-Vorschau still verschwinden.

Die Seite „Buchungen“ zeigt EINE Vorschau. Ein Upload ersetzt sie – aber nie unter einem laufenden Import, und solange noch Karten offen sind, erst nach einer Rückfrage.
Umgekehrt ruhen die Knöpfe der Vorschau, solange ein Upload läuft: Seine Antwort tauscht sie aus. Kam kein Kontoauszug mit Umsätzen an, bleiben die offenen Karten stehen.

Das Skript der Seite läuft in Node gegen das kleine DOM (``tests/js_dom.py``); die Antworten des Servers kommen, wann der Test es will. Alle Namen sind erfundene Testwerte.
"""
import copy
import json
import subprocess

import pytest

from tests.js_dom import MINI_DOM_JS
from tests.test_confirm_import import db_two_accounts  # noqa: F401  (Fixture)
from tests.test_import_upload_http import NO_NODE, NODE, _preview_source, preview_data  # noqa: F401  (Fixture)

pytestmark = NO_NODE

HARNESS = r"""
const vm = require('vm'), fs = require('fs');
const scenario = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const messages = [], calls = [], pending = [], asked = [];
let agree = true;
const document = miniPage(['importPreview', 'uploadStatus', 'fileInput']);
const picker = document.getElementById('fileInput');
const sandbox = {document, window: {location: {href: 'http://x/transactions'}}, appMsg: (text, kind) => messages.push([text, kind]),
  confirm: text => { asked.push(text); return agree; },
  appUploadAttempt: () => 'ab', appUploadReason: () => Promise.resolve('zu groß'),
  fetch: (url, init) => {
    calls.push([url, init && init.body && String(init.body) !== '[object Object]' ? String(init.body) : '']);
    return new Promise((resolve, reject) => pending.push({url, resolve, reject}));
  },
  DOMParser: class { parseFromString() { return {getElementById: () => null}; } },
  FormData: class { append() {} }, URLSearchParams, console};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);
const run = code => vm.runInContext(code, sandbox);
const take = url => pending.splice(pending.findIndex(one => one.url === url), 1)[0];
const all = () => [...document.body.descendants()];
const steps = {
  upload: name => { picker.value = name; run('uploadFiles([{name: ' + JSON.stringify(name) + '}])'); },
  answer: data => take('/upload_receipts').resolve({json: () => Promise.resolve(data)}),
  fail: () => take('/upload_receipts').reject(new Error('offline')),
  import: idx => run(idx === 'all' ? 'importAll()' : 'importBeleg(' + JSON.stringify(idx) + ')'),
  imported: data => take('/confirm_transactions').resolve({json: () => Promise.resolve(data)}),
  refuse: () => { agree = false; },
};
(async () => {
  const out = [];
  for (const [name, value] of scenario) {
    messages.length = calls.length = asked.length = 0;
    steps[name](value);
    await new Promise(resolve => setTimeout(resolve, 15));
    out.push({
      cards: all().filter(node => /^beleg-/.test(node.id)).map(node => node.querySelector('strong').textContent),
      accounts: all().filter(node => /^beleg-/.test(node.id)).map(node => node.querySelector('.muted').textContent),
      locked: all().filter(node => /btnImport(All|Beleg)|btnDismiss/.test(node.className)).map(node => node.disabled),
      notes: all().filter(node => node.id === 'uploadNotes').map(node => node.textContent),
      id: run('currentImportId'), picker: picker.value,
      messages: messages.slice(), calls: calls.filter(([url]) => url !== 'http://x/transactions').slice(), asked: asked.slice(),
    });
  }
  console.log(JSON.stringify(out));
})();
"""


@pytest.fixture
def play(tmp_path, db_two_accounts):
    """Führt Schritte ``(Name, Wert)`` aus und liefert je Schritt den Stand der Seite danach."""
    def run(*steps):
        files = {'harness.js': MINI_DOM_JS + HARNESS, 'seite.js': _preview_source(db_two_accounts), 'schritte.json': json.dumps(steps)}
        for name, text in files.items():
            (tmp_path / name).write_text(text, encoding='utf-8')
        done = subprocess.run([NODE, *(str(tmp_path / name) for name in files)], capture_output=True, text=True, encoding='utf-8', timeout=60)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)
    return run


@pytest.fixture
def preview(preview_data):
    """``preview(Kennung, *Dateinamen)``: die Antwort eines Uploads mit einer Karte je Datei."""
    def build(import_id, *names, others=()):
        cards = []
        for number, name in enumerate(names):
            card = copy.deepcopy(preview_data['files'][0])
            card.update(filename=name, file_index=number)
            cards.append(card)
        return {'import_id': import_id, 'files': cards, 'other_files': list(others)}
    return build


DONE = {'ok': True, 'results': [{'file_index': 0, 'inserted': 1, 'skipped': 0, 'account_found': True}]}
SCAN = {'filename': 'scan.pdf', 'status': 'warning', 'error': 'Die PDF enthält keinen Text.'}
WAIT = 'Ein Import läuft noch – bitte die Datei danach noch einmal hochladen.'


@pytest.mark.parametrize('which', ['0', 'all'])
def test_an_upload_waits_for_a_running_import(play, preview, which):
    """Sonst tauschte der Upload die Vorschau unter dem Import aus, und dessen Ende räumte die Karten des NEUEN Uploads weg."""
    *_, running, refused, finished, second = play(
        ('upload', 'a'), ('answer', preview('A', 'januar.xml')), ('import', which), ('upload', 'b'), ('imported', DONE), ('upload', 'b'))
    assert running['locked'] and all(running['locked'])
    assert (refused['messages'], refused['calls'], refused['cards']) == ([[WAIT, 'warn']], [], ['januar.xml'])
    assert refused['picker'] == ''                                        # dieselbe Datei lässt sich danach wieder wählen
    assert finished['cards'] == [] and finished['messages'] == [['1 neu importiert', 'success']]
    assert second['asked'] == [] and [url for url, _ in second['calls']] == ['/upload_receipts']


def test_an_open_preview_is_replaced_only_after_a_question(play, preview):
    first, kept, *_ = play(('upload', 'a'), ('answer', preview('A', 'januar.xml', 'februar.xml')))
    assert first['asked'] == [] and kept['cards'] == ['januar.xml', 'februar.xml'] and kept['id'] == 'A'
    *_, asked, replaced = play(('upload', 'a'), ('answer', preview('A', 'januar.xml', 'februar.xml')), ('upload', 'c'), ('answer', preview('C', 'maerz.xml')))
    assert asked['asked'] == ['2 Kontoauszüge in der Vorschau sind noch nicht importiert. Der neue Upload ersetzt die Vorschau. Trotzdem hochladen?']
    assert replaced['cards'] == ['maerz.xml'] and replaced['id'] == 'C' and not any(replaced['locked'])
    assert replaced['calls'] == [['/import/discard', '{"importId":"A"}']]        # die ersetzte Vorschau bleibt nicht auf dem Server liegen


def test_a_no_keeps_the_preview_and_sends_nothing(play, preview):
    *_, kept = play(('upload', 'a'), ('answer', preview('A', 'januar.xml')), ('refuse', None), ('upload', 'b'))
    assert kept['asked'] == ['Ein Kontoauszug in der Vorschau ist noch nicht importiert. Der neue Upload ersetzt die Vorschau. Trotzdem hochladen?']
    assert (kept['cards'], kept['id'], kept['calls'], kept['picker']) == (['januar.xml'], 'A', [], '') and not any(kept['locked'])


@pytest.mark.parametrize('which', ['0', 'all'])
def test_the_preview_rests_while_an_upload_runs(play, preview, which):
    """Ein Klick auf „Importieren“ während des Uploads träfe eine Vorschau, die dessen Antwort gleich austauscht."""
    *_, uploading, clicked, answered = play(
        ('upload', 'a'), ('answer', preview('A', 'januar.xml')), ('upload', 'b'), ('import', which), ('answer', preview('B', 'februar.xml')))
    assert uploading['locked'] and all(uploading['locked'])
    assert clicked['calls'] == [] and clicked['messages'] == []
    assert answered['cards'] == ['februar.xml'] and not any(answered['locked'])


@pytest.mark.parametrize('ending', ['nothing_read', 'server_error', 'broken_off'])
def test_an_upload_without_a_statement_leaves_the_open_cards(play, preview, ending):
    """Eine unlesbare zweite Datei leert die Vorschau nicht."""
    step = {'nothing_read': ('answer', preview(None, others=[SCAN])), 'server_error': ('answer', {'error': 'Interner Fehler'}), 'broken_off': ('fail', None)}[ending]
    *_, after, imported = play(('upload', 'a'), ('answer', preview('A', 'januar.xml', 'februar.xml')), ('upload', 'b'), step, ('import', '1'))
    assert after['cards'] == ['januar.xml', 'februar.xml'] and after['id'] == 'A' and not any(after['locked'])
    assert after['calls'] == [] and len(after['messages']) == 1
    assert after['notes'] == (['⚠ scan.pdf: Die PDF enthält keinen Text.'] if ending == 'nothing_read' else [])
    assert imported['calls'][0][0] == '/confirm_transactions' and 'import_id=A' in imported['calls'][0][1]       # und sie lassen sich weiter importieren


def test_the_notes_of_an_upload_stand_once_and_go_with_the_next_preview(play, preview):
    *_, once, twice, new = play(('upload', 'a'), ('answer', preview('A', 'januar.xml')), ('upload', 'b'), ('answer', preview(None, others=[SCAN])),
                                ('upload', 'b'), ('answer', preview(None, others=[SCAN])), ('upload', 'c'), ('answer', preview('C', 'maerz.xml')))[3::2]
    assert len(once['notes']) == len(twice['notes']) == 1 and twice['cards'] == ['januar.xml']
    assert new['notes'] == [] and new['cards'] == ['maerz.xml']


def test_an_upload_that_read_nothing_says_so_instead_of_reporting_a_success(play, preview):
    stored = {'filename': 'vertrag.pdf', 'status': 'organized', 'path': 'vertrag.pdf'}
    _, shown = play(('upload', 'a'), ('answer', preview(None, others=[SCAN, stored])))
    assert shown['messages'] == [['Kein Kontoauszug mit Umsätzen erkannt – es wurde nichts importiert.', 'warn']]
    assert shown['notes'] == ['⚠ scan.pdf: Die PDF enthält keinen Text.vertrag.pdf: kein Kontoauszug erkannt, keine Umsätze importiert – abgelegt (vertrag.pdf)']


def test_a_card_shows_the_day_of_its_statement_without_a_time(play, preview):
    data = preview('A', 'januar.xml')
    data['files'][0].update(bank_code='VBR', iban='DE89', document_date='2025-01-31 00:00:00', account_name='Giro')
    assert play(('upload', 'a'), ('answer', data))[-1]['accounts'] == ['VBR · DE89 · 2025-01-31 · Konto: Giro']


def test_after_the_last_card_is_imported_no_question_is_asked(play, preview):
    *_, imported, second = play(('upload', 'a'), ('answer', preview('A', 'januar.xml')), ('import', '0'), ('imported', DONE), ('upload', 'b'))
    assert imported['cards'] == [] and second['asked'] == [] and len(second['calls']) == 1
