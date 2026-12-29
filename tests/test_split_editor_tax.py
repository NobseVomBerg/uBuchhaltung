# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Steuerbetrag im Buchungssatz-Editor und im Vorschlag aus der Historie (🪄).

* **Das Skript der Bankmaske** (in Node, mit einer kleinen Attrappe der Seite): Der Betrag ist brutto – ändert er sich, folgt die enthaltene Steuer dem
  Steuersatz, gleich in welcher Reihenfolge man beide einträgt; ohne Satz bleibt ein eingetragener Steuerbetrag stehen. Der Vorschlag gibt einer
  einzelnen Zeile den offenen Betrag und den Verwendungszweck DIESER Bewegung, eine Aufteilung behält ihre Beträge; eine vorhandene Beleg-Nr. bleibt.
* **Das Speichern** lehnt einen Steuerbetrag ab, der nicht im Betrag enthalten sein kann (anderes Vorzeichen, größer als er) – im Editor mit der Nummer
  der Zeile, in der Einzelmaske, und nur, wenn Betrag oder Steuer sich ändern.

Alle Werte sind erfundene Testdaten.
"""
import json
import shutil
import subprocess

import pytest

from server.handlers import INVALID_REQUEST, TAX_AMOUNT_REFUSED, handle_add_transaction
from server.pages_transactions import PageTransactions
from tests.dom_helpers import call, Dom
from tests.entry_form_helpers import bank_account, coa, execute, query
from tests.entry_form_roundtrip import add_row, open_form, snapshot, submit

NODE = shutil.which('node')
NO_NODE = pytest.mark.skipif(NODE is None, reason='Node.js nicht installiert – nur die Läufe des Skripts entfallen')
TEXT = 'Rechnung Februar'
FULLY_ASSIGNED = 'Die Bewegung ist schon ganz zugeordnet. Nur die Beleg-Nr. ist eingetragen.'

HARNESS = r"""
const vm = require('vm');
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const rows = [];
const table = {insertBefore: row => { rows.push(row); }};
const NAMES = {'.splitAmount': 'amount', '[name=split_amount]': 'amount', '.splitRate': 'rate', '[name=split_tax_rate]': 'rate', '.splitTax': 'tax',
               '[name=split_tax_amount]': 'tax', '[name=split_coa]': 'coa', '[name=split_counter_coa]': 'counter', '[name=split_text]': 'text',
               '[name=split_docnr]': 'docnr'};
function makeRow(values, classes) {
  const row = {className: classes || 'splitRow', style: {}, dataset: {}, parentNode: table, fields: {}, cloneNode: () => makeRow({}, 'splitTemplate'),
               querySelector: selector => row.fields[NAMES[selector]], remove: () => { rows.splice(rows.indexOf(row), 1); }};
  new Set(Object.values(NAMES)).forEach(name => { row.fields[name] = {value: (values || {})[name] || '', closest: () => row}; });
  if ((values || {}).nobank) row.dataset.nobank = '1';
  if ((values || {}).sign) row.dataset.sign = values.sign;
  return row;
}
const template = makeRow({}, 'splitTemplate');
const elements = {splitSummary: {textContent: ''}, suggestNote: {textContent: ''}, suggestRangeId: {value: ''}, tax_rate: {value: ''}};
const field = value => ({value});
let form = {elements: {recipient: field('Laden & Co'), date: field('2026-02-02'), document_nr: field(input.docnr || ''), text: field(input.text), coa_id: field('')}};
const asked = [], questions = [];
const sandbox = {
  document: {
    querySelector: s => (s === '#splitTable tr.splitTemplate' ? template : form),
    querySelectorAll: s => rows.filter(row => !(s.includes(':not(.splitLocked)') && row.className.includes('splitLocked'))),
    getElementById: id => elements[id],
  },
  fetch: url => { asked.push(url); if (input.exchanged) form = {elements: {document_nr: field('')}}; return Promise.resolve({json: () => Promise.resolve(input.answer)}); },
  confirm: text => { questions.push(text); return input.confirm !== false; }, encodeURIComponent, parseFloat, Math, calculateTax: () => {},
};
vm.createContext(sandbox);
input.sources.forEach(source => vm.runInContext(source, sandbox));
(input.rows || []).forEach(spec => rows.push(makeRow(spec, spec.locked ? 'splitRow splitLocked' : 'splitRow')));
(async () => {
  for (const [name, value, index] of input.typed || []) {              // tippen: der Wert steht im Feld, dann läuft der Hörer des Feldes
    const target = rows[index || 0].fields[name];
    target.value = value;
    sandbox.target = target;
    vm.runInContext(input.listeners[name].replace('this', 'target'), sandbox);
  }
  if (input.call) { vm.runInContext(input.call, sandbox); await new Promise(resolve => setTimeout(resolve, 20)); }
  const values = row => Object.fromEntries(Object.entries(row.fields).map(([name, f]) => [name, f.value]));
  console.log(JSON.stringify({rows: rows.map(values), summary: elements.splitSummary.textContent, note: elements.suggestNote.textContent, asked, questions,
                              docnr: form.elements.document_nr.value, range: elements.suggestRangeId.value,
                              coa: (form.elements.coa_id || {}).value, rate: elements.tax_rate.value}));
})();
"""


@pytest.fixture
def db(tmp_db):
    return tmp_db


@pytest.fixture
def movement(db):
    """Eine Bankbewegung über −238,00 € ohne Buchungssatz."""
    return db.insert_booking('2026-02-02', -238.00, account_id=bank_account(db, 'Probe-Bank', 1800), booking_type='bank', recipient_client='Laden & Co', text=TEXT)


def run(db, booking, single=False, **scenario):
    """Die Skripte der Bankmaske ausführen, mit ``single`` das der Maske eines Buchungssatzes. ``typed``: ``[(Feld, Wert[, Zeile])]`` – der Hörer eines Feldes
    ist der, den die Seite ihm gibt."""
    page = PageTransactions(db, edit_transaction_id=booking)
    markers = ('function applySuggestion()',) if single else ('function splitRows()', 'function applySuggestion()')
    sources = [[text for text in Dom(page).scripts if marker in text] for marker in markers]
    assert [len(found) for found in sources] == [1] * len(markers)
    listeners = {} if single else {
        name: call({'data-input': page.split(f'name="split_{key}"', 1)[1].split("data-input='", 1)[1].split("'", 1)[0]}, 'input') for name, key in (('amount', 'amount'), ('rate', 'tax_rate'))}
    done = subprocess.run([NODE, '-e', HARNESS], input=json.dumps({'sources': [found[0] for found in sources], 'listeners': listeners, 'text': TEXT, **scenario}),
                          capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def tax_of(result, index=0):
    return result['rows'][index]['tax']


# ── Das Skript: Betrag und Steuersatz ────────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('typed, tax', [
    ([('rate', '19'), ('amount', '-119.00')], '-19.00'),                                         # erst der Satz, dann der Betrag
    ([('amount', '-119.00'), ('rate', '19')], '-19.00'),
    ([('amount', '-119.00'), ('rate', '19'), ('amount', '-59.50')], '-9.50'),                    # der Betrag ändert sich danach
    ([('amount', '119.00'), ('rate', '7')], '7.79'),
    ([('amount', '-119.00'), ('rate', '19'), ('rate', '')], ''),                                # der Satz fällt weg
    ([('amount', '-119.00'), ('rate', '19'), ('amount', '')], ''),                              # der Betrag auch
], ids=['Satz-zuerst', 'Betrag-zuerst', 'Betrag-geaendert', 'Einnahme-7', 'ohne-Satz', 'ohne-Betrag'])
def test_the_tax_follows_the_amount_and_the_rate_in_any_order(db, movement, typed, tax):
    assert tax_of(run(db, movement, rows=[{}], typed=typed)) == tax


@NO_NODE
def test_a_tax_amount_without_a_rate_stays_when_the_amount_changes(db, movement):
    """Ein gemischter Beleg trägt einen von Hand eingetragenen Steuerbetrag ohne Satz: Der Betrag löscht ihn nicht."""
    result = run(db, movement, rows=[{'amount': '-100.00', 'tax': '-9.00'}, {'amount': '-50.00', 'rate': '19', 'tax': '-7.98'}], typed=[('amount', '-110.00')])
    assert (tax_of(result), tax_of(result, 1)) == ('-9.00', '-7.98')                             # die andere Zeile bleibt unberührt
    assert result['summary'].startswith('Summe -160,00 von -238,00')


# ── Das Skript: der Vorschlag ────────────────────────────────────────────────

ROW = {'coa_id': '6805', 'counter_coa_id': '', 'nobank': False, 'amount': '-119.00', 'tax_rate': '19', 'tax_amount': '-19.00', 'text': 'Rechnung Januar'}


def answer(*rows, **over):
    return {'ok': True, 'document_nr': '26B012', 'range_id': 7, 'source_date': '2026-01-02', 'source_recipient': 'Laden & Co', 'rows': list(rows), **over}


@NO_NODE
def test_a_single_row_takes_amount_tax_and_text_from_the_open_movement(db, movement):
    """Aus der Vorlage kommen nur Konto und Steuersatz: Die Rechnung vom Februar ist doppelt so hoch wie die vom Januar."""
    result = run(db, movement, call='applySuggestion()', answer=answer(ROW), rows=[{'amount': '-1.00'}])
    assert result['rows'] == [{'amount': '-238.00', 'rate': '19', 'tax': '-38.00', 'coa': '6805', 'counter': '', 'text': TEXT, 'docnr': '26B012'}]
    assert (result['docnr'], result['range']) == ('26B012', 7) and result['summary'].endswith('✓')
    assert result['asked'] == [f'/transactions/suggest?id={movement}&recipient=Laden%20%26%20Co&date=2026-02-02']


@NO_NODE
def test_a_single_row_takes_what_the_locked_rows_leave_open(db, movement):
    locked = {'amount': '-38.00', 'locked': True}
    result = run(db, movement, call='applySuggestion()', answer=answer(ROW), rows=[locked, {'amount': '-5.00'}])
    assert [(row['amount'], row['tax']) for row in result['rows']] == [('-38.00', ''), ('-200.00', '-31.93')]
    full = run(db, movement, call='applySuggestion()', answer=answer(ROW), rows=[{'amount': '-238.00', 'locked': True}])
    assert len(full['rows']) == 1 and full['note'] == FULLY_ASSIGNED


@NO_NODE
def test_a_movement_with_nothing_open_keeps_its_rows(db, movement):
    """Ohne die änderbaren Zeilen ist nichts offen (eine bezahlte Rechnung mit einer Umbuchung daneben): Weichen sie der Vorlage, löschte das Speichern ihre Sätze."""
    rows = [{'amount': '-238.00', 'locked': True}, {'amount': '7.50', 'coa': '2100', 'nobank': True}]
    for template in (answer(ROW), answer(ROW, ROW)):
        result = run(db, movement, call='applySuggestion()', answer=template, rows=rows)
        assert [row['amount'] for row in result['rows']] == ['-238.00', '7.50']
        assert (result['note'], result['questions']) == (FULLY_ASSIGNED, [])                      # auch keine Frage nach der Aufteilung


@NO_NODE
def test_a_payment_through_the_clearing_account_keeps_its_rows(db):
    """Das Verrechnungskonto ist als eigenes Konto angelegt: Der Übertrag „1460 an 1800“ steht nicht im Editor, offen ist nichts."""
    bank_account(db, 'Probe-Transit', 1460)
    movement = db.insert_booking('2026-02-02', -238.00, account_id=bank_account(db, 'Probe-Bank', 1800), booking_type='bank', recipient_client='Laden & Co', text=TEXT)
    clearing, bank = coa(db, 1460), coa(db, 1800)
    db.insert_booking('2026-02-02', -238.00, coa_id=clearing, counter_coa_id=bank, booking_type='entry', parent_booking_id=movement)
    db.insert_booking('2026-02-02', -238.00, coa_id=coa(db, 6805), counter_coa_id=clearing, tax_rate=0.19, tax_amount=-38.00, booking_type='entry', parent_booking_id=movement)
    result = run(db, movement, call='applySuggestion()', answer=answer(ROW), rows=[{'amount': '-238.00', 'rate': '19', 'tax': '-38.00', 'sign': '0'}])
    assert [(row['amount'], row['tax']) for row in result['rows']] == [('-238.00', '-38.00')] and result['note'] == FULLY_ASSIGNED


@NO_NODE
def test_a_name_that_is_only_similar_is_asked_for(db, movement):
    """Dasselbe erste Wort kann ein anderer sein („Firma Meier“ und „Firma Schulze“): Übernommen wird erst nach der Frage, die den Namen nennt."""
    similar = answer(ROW, similar=True, source_recipient='Firma Meier')
    refused = run(db, movement, call='applySuggestion()', answer=similar, rows=[{'amount': '-1.00'}], confirm=False)
    assert [row['amount'] for row in refused['rows']] == ['-1.00'] and refused['note'] == 'Nichts übernommen. Nur die Beleg-Nr. ist eingetragen.'
    assert len(refused['questions']) == 1 and '"Firma Meier"' in refused['questions'][0]
    assert run(db, movement, call='applySuggestion()', answer=similar)['rows'][0]['amount'] == '-238.00'
    split = run(db, movement, call='applySuggestion()', answer=answer(ROW, ROW, similar=True, source_recipient='Firma Meier'))
    assert len(split['questions']) == 1 and '"Firma Meier" war ein Split' in split['questions'][0]        # eine Frage, die auch den Namen nennt
    assert run(db, movement, call='applySuggestion()', answer=answer(ROW))['questions'] == []


@NO_NODE
def test_a_split_keeps_the_amounts_and_the_tax_of_the_template(db, movement):
    private = dict(ROW, coa_id='2100', amount='-14.99', tax_rate='', tax_amount='', text='Privat')
    result = run(db, movement, call='applySuggestion()', answer=answer(ROW, private))
    assert [(row['amount'], row['tax'], row['text'], row['docnr']) for row in result['rows']] == [
        ('-119.00', '-19.00', 'Rechnung Januar', '26B012_A'), ('-14.99', '', 'Privat', '26B012_B')]
    refused = run(db, movement, call='applySuggestion()', answer=answer(ROW, private), confirm=False)
    assert refused['rows'] == [] and refused['note'] == 'Aufteilung nicht übernommen. Nur die Beleg-Nr. ist eingetragen.'


@NO_NODE
def test_the_single_mask_takes_the_first_payment_of_a_split(db):
    """Die Einzelmaske hat Platz für einen Satz: Aus einer Aufteilung nimmt sie die erste Zahlung, nicht die Umbuchung davor, und sagt es dazu."""
    entry = db.insert_booking('2026-02-02', -10.00, coa_id=None, recipient_client='Laden & Co', booking_type='entry')
    transfer = dict(ROW, coa_id='2100', counter_coa_id='6805', nobank=True, tax_rate='')
    result = run(db, entry, single=True, call='applySuggestion()', answer=answer(transfer, ROW))
    assert (result['coa'], result['rate'], result['questions']) == ('6805', '19', [])
    assert result['note'].endswith('Sie war eine Aufteilung – hier steht nur ihre erste Zahlung.')
    assert run(db, entry, single=True, call='applySuggestion()', answer=answer(ROW))['note'] == 'Übernommen aus der Buchung vom 2026-01-02 (Laden & Co) – nichts gespeichert.'


@NO_NODE
def test_a_document_number_that_is_there_stays(db, movement):
    """Die Bewegung trägt schon die Nummer ihres Belegs: Der Vorschlag ersetzt sie nicht und verbraucht keine neue."""
    result = run(db, movement, call='applySuggestion()', answer=answer(ROW), docnr='26B007')
    assert (result['docnr'], result['range'], result['rows'][0]['docnr']) == ('26B007', '', '26B007')
    nothing = run(db, movement, call='applySuggestion()', answer=answer(message='Keine ähnliche Buchung gefunden.'), docnr='26B007')
    assert (nothing['docnr'], nothing['note']) == ('26B007', 'Keine ähnliche Buchung gefunden.')
    empty = run(db, movement, call='applySuggestion()', answer=answer(message='Keine ähnliche Buchung gefunden.'))
    assert (empty['docnr'], empty['note']) == ('26B012', 'Keine ähnliche Buchung gefunden. Nur die Beleg-Nr. ist eingetragen.')


@NO_NODE
def test_a_row_added_before_takes_the_number_too(db, movement):
    result = run(db, movement, call='splitAdd(); applySuggestion()', answer=answer(message='Keine ähnliche Buchung gefunden.'))
    assert (result['docnr'], [row['docnr'] for row in result['rows']]) == ('26B012', ['26B012_A'])


@NO_NODE
def test_an_answer_that_comes_after_another_mask_was_opened_is_dropped(db, movement):
    result = run(db, movement, call='applySuggestion()', answer=answer(ROW), exchanged=True)
    assert (result['rows'], result['docnr'], result['range']) == ([], '', '')


# ── Das Speichern ────────────────────────────────────────────────────────────

BAD = [('-119.00', '19.00'), ('119.00', '-19.00'), ('-119.00', '-119.01'), ('-119.00', '-190.00'), ('0', '-19.00')]


@pytest.mark.parametrize('amount, tax', BAD)
def test_the_editor_refuses_a_tax_that_cannot_be_in_the_amount_and_writes_nothing(db, movement, amount, tax):
    post, _options = open_form(db, movement)
    before = snapshot(db)
    good = add_row(post, split_amount='-119.00', split_coa=str(coa(db, 6815)), split_tax_rate='19', split_tax_amount='-19.00')
    bad = add_row(good, split_amount=amount, split_coa=str(coa(db, 6815)), split_tax_rate='19', split_tax_amount=tax)
    status, message = handle_add_transaction(db, bad)
    assert status == 400 and message.startswith('Zeile ') and message.endswith(TAX_AMOUNT_REFUSED)
    assert snapshot(db) == before
    submit(db, good)
    assert query(db, 'SELECT Amount, TaxAmount FROM Bookings WHERE ParentBooking_ID = ?', (movement,)) == [(-1190000, -190000)]


def _entry(db, amount, tax, **over):
    return {'transaction_id': ['0'], 'date': ['2026-02-02'], 'amount': [amount], 'currency': ['EUR'], 'coa_id': [str(coa(db, 6815))], 'tax_rate': ['19'],
            'tax_amount': [tax], 'text': ['Probe'], **over}


@pytest.mark.parametrize('amount, tax', BAD)
def test_the_single_mask_refuses_it_too(db, amount, tax):
    before = snapshot(db)
    assert handle_add_transaction(db, _entry(db, amount, tax)) == (400, TAX_AMOUNT_REFUSED)
    assert snapshot(db) == before
    booking = db.insert_booking('2026-02-02', -119.00, coa_id=coa(db, 6815), tax_rate=0.19, tax_amount=-19.00, booking_type='entry')
    assert handle_add_transaction(db, _entry(db, amount, tax, transaction_id=[str(booking)])) == (400, TAX_AMOUNT_REFUSED)
    assert query(db, 'SELECT Amount, TaxAmount FROM Bookings WHERE ID = ?', (booking,)) == [(-1190000, -190000)]


@pytest.mark.parametrize('percent', ['5', '5.5', '7', '14', '16', '19', '28', '29', '57'])
def test_the_single_mask_shows_the_rate_as_it_was_typed_and_saving_it_unchanged_keeps_it(db, percent):
    """0,07 mal 100 ist als Kommazahl 7.000000000000001: Das Feld zeigt den Satz wie die Zeile des Editors, und unverändert gespeichert bleibt er derselbe."""
    assert handle_add_transaction(db, _entry(db, '-119.00', '', tax_rate=[percent]))[0] == 303
    [(entry, rate)] = query(db, "SELECT ID, TaxRate FROM Bookings WHERE BookingType = 'entry'")
    post, _options = open_form(db, entry)
    assert post['tax_rate'] == [percent] and rate == float(percent) / 100 and post['amount'] == ['-119.00']
    submit(db, post)
    assert query(db, 'SELECT TaxRate FROM Bookings WHERE ID = ?', (entry,)) == [(rate,)]


@pytest.mark.parametrize('amount, tax, shown', [(-1190000, -190000, ('-119.00', '-19.00')), (-1190050, -190008, ('-119.0050', '-19.0008')), (50000000, None, ('5000.00', ''))])
def test_the_single_mask_shows_the_amounts_in_cents_and_every_digit_that_is_stored(db, amount, tax, shown):
    """Betrag und Steuerbetrag stehen wie in der Zeile des Editors: zwei Nachkommastellen, und alle vier nur, wenn der gespeicherte Wert Bruchteile eines Cents trägt."""
    entry = db.insert_booking('2026-02-02', -119.00, coa_id=coa(db, 6815), booking_type='entry', tax_rate=0.19)
    execute(db, 'UPDATE Bookings SET Amount = ?, TaxAmount = ? WHERE ID = ?', (amount, tax, entry))
    post, _options = open_form(db, entry)
    assert (post['amount'][0], post['tax_amount'][0]) == shown
    submit(db, post)
    assert query(db, 'SELECT Amount, TaxAmount FROM Bookings WHERE ID = ?', (entry,)) == [(amount, tax)]


@pytest.mark.parametrize('stored, shown', [(0.10725, '10.72'), (0, ''), (0.0, ''), (19, '1900')])
def test_a_rate_the_single_mask_cannot_show_exactly_stays_when_it_comes_back_unchanged(db, stored, shown):
    """Ein Satz mit mehr als zwei Nachkommastellen, eine gespeicherte 0 oder ein Satz in Prozent (ein Altbestand): Kommt der gezeigte Text zurück, hat ihn niemand geändert – wie im Editor.
    Ein anderer Text gilt, auch ein leerer."""
    entry = db.insert_booking('2026-02-02', -119.00, coa_id=coa(db, 6815), booking_type='entry')
    execute(db, 'UPDATE Bookings SET TaxRate = ? WHERE ID = ?', (stored, entry))
    post, _options = open_form(db, entry)
    assert post['tax_rate'] == [shown]
    submit(db, post)
    assert query(db, 'SELECT TaxRate, typeof(TaxRate) FROM Bookings WHERE ID = ?', (entry,)) == [(stored, 'real')]
    for text, expected in (('7', 0.07), ('', None)):
        submit(db, dict(open_form(db, entry)[0], tax_rate=[text]))
        assert query(db, 'SELECT TaxRate FROM Bookings WHERE ID = ?', (entry,)) == [(expected,)]


def test_a_stored_rate_that_is_no_number_leaves_the_field_of_the_single_mask_empty(db):
    entry = db.insert_booking('2026-02-02', -119.00, coa_id=coa(db, 6815), booking_type='entry')
    execute(db, "UPDATE Bookings SET TaxRate = 'x' WHERE ID = ?", (entry,))
    post, _options = open_form(db, entry)
    assert post['tax_rate'] == ['']
    submit(db, post)                                                                            # und das Speichern scheitert nicht an ihm


def test_rows_of_the_editor_without_a_bank_movement_are_refused(db):
    """Den Editor gibt es nur zu einer Bankbewegung: Ohne sie fielen die Zeilen still weg – und mit ihnen die Prüfung der Steuer."""
    entry = db.insert_booking('2026-02-02', -119.00, coa_id=coa(db, 6815), tax_rate=0.19, tax_amount=-19.00, booking_type='entry')
    before = snapshot(db)
    for transaction_id in ('0', str(entry)):
        post = _entry(db, '-10.00', '19.00', transaction_id=[transaction_id], split_amount=['-10.00'], split_id=[''])
        assert handle_add_transaction(db, post) == (400, INVALID_REQUEST)
    assert snapshot(db) == before


@pytest.mark.parametrize('amount, tax', [('-119.00', '-19.00'), ('119.00', '19.00'), ('-100.00', '-9.00'), ('-50.00', '-45.00'), ('-19.00', '-19.00'), ('-119.00', ''), ('-119.00', '0')])
def test_a_tax_inside_the_amount_is_saved_whatever_the_rate_says(db, amount, tax):
    """Ein gemischter Beleg (Steuer 9,00 bei 100,00 und 19 %) bleibt möglich: Ob Satz und Betrag zusammenpassen, sagt der Hinweis des Exports."""
    assert handle_add_transaction(db, _entry(db, amount, tax))[0] == 303


def test_a_stored_row_with_a_wrong_tax_can_still_be_renamed(db, movement):
    """Ein übernommener Satz trägt eine Steuer mit dem falschen Vorzeichen: Wer nur den Text ändert, wird nicht aufgehalten – wer den Betrag ändert, schon."""
    row = db.insert_booking('2026-02-02', -238.00, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), booking_type='entry', parent_booking_id=movement, text='alt')
    execute(db, 'UPDATE Bookings SET TaxRate = 0.19, TaxAmount = 380000 WHERE ID = ?', (row,))
    post, _options = open_form(db, movement)
    index = post['split_id'].index(str(row))
    post['split_text'][index] = 'neu'
    submit(db, post)
    assert query(db, 'SELECT Text, Amount, TaxAmount FROM Bookings WHERE ID = ?', (row,)) == [('neu', -2380000, 380000)]
    post['split_amount'][index] = '-200.00'
    assert handle_add_transaction(db, post) == (400, f'Zeile {index + 1}: {TAX_AMOUNT_REFUSED}')

    single, _options = open_form(db, row)
    submit(db, dict(single, text=['noch einmal neu']))
    assert query(db, 'SELECT Text, TaxAmount FROM Bookings WHERE ID = ?', (row,)) == [('noch einmal neu', 380000)]
    assert handle_add_transaction(db, dict(single, amount=['-200.00'])) == (400, TAX_AMOUNT_REFUSED)
