# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Maske, Dokument und Datenbank zeigen denselben Stand (Rechnung und Angebot, ``SAVED_STATE_JS`` und ``outdated_parts`` in ``server/pages_invoice.py``).

Geprüft wird am ganzen Skript der ausgelieferten Seite: in Node mit der DOM-Attrappe aus ``test_mixed_tax_mask.py``; ``fetch``, Rückfragen, Downloads und die Uhr sind
Aufzeichnungen (``run_page``). Ohne Node überspringen sich diese Tests, die Prüfungen am HTML laufen immer. Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import json
import os
import re
import subprocess

import pytest

import server.handlers as handlers
from db.payment_terms import standard_payment_text
from server.pages_invoice import PageInvoice, outdated_parts, outdated_text
from tests.dom_helpers import Dom
from tests.invoice_world import build_world, force_status, make_payload, run_sql, save
from tests.test_mixed_tax_mask import HARNESS, KINDS, NO_NODE, NODE, item, make_doc, page_of

IDS = {'invoice': 'invoice_msg', 'quote': 'quote_msg'}
UNSAVED = 'Es gibt Änderungen, die noch nicht gespeichert sind. Bitte erst „Speichern“ – oder „Abbrechen“, um sie zu verwerfen.'
ROUTE = '04011000-1234512345-35'

# Was die Attrappe nicht mitbringt: Uhr, Neuladen, neues Fenster – und Aufzeichnungen statt Netz und Rückfragen (``asked``: ihre Texte, ``calls``: jede Anfrage und jeder Download)
PRELUDE = r"""
var calls = [], asked = [], opened = 0, waiting = [];
var setTimeout = function (run, delay) { waiting.push([run, delay]); return waiting.length; };
var clearTimeout = function (id) { if (id) waiting[id - 1] = [function () {}, null]; };
var location = window.location; location.reload = function () { calls.push('reload'); };
window.open = function () { opened++; return {close: function () {}}; };
document.addEventListener = function () {};
"""
AFTER_LOAD = r"""
appConfirm = function (text, ok) { asked.push(text); ok(); };
appPost = function (url, data) { calls.push(url); };
appDownload = function (url) { calls.push(url); };
var message = function () { return $('%s').textContent; };
var press = function (call) {                       // der Knopf mit diesem Aufruf: [Meldung, Anfragen und Downloads, Rückfragen]
  var hits = document.querySelectorAll('button').filter(function (b) { var [name, ...values] = JSON.parse(b.getAttribute('data-click') || '[]'); return name + '(' + values.map(JSON.stringify).join(', ') + ')' === call; });
  if (hits.length !== 1) throw new Error(call + ': ' + hits.length + ' Treffer');
  $('%s').textContent = ''; window.location.href = ''; calls.length = 0; sent.length = 0; asked.length = 0;
  fire(hits[0], 'click');
  var left = window.location.href ? [window.location.href] : [];
  return [message(), calls.concat(sent.map(function (s) { return s.url; }), left), asked.slice()];
};
var settle = async function () { for (var i = 0; i < 20; i++) await null; };       // Antworten von fetch laufen lassen
var later = function (delay) {                      // was nach dieser Zeit geschieht (genau eine Uhr läuft so lange): wohin die Seite dann führt
  var due = waiting.filter(function (w) { return w[1] === delay; });
  if (due.length !== 1) throw new Error(delay + ' ms: ' + due.length + ' Uhren');
  due[0][0](); return window.location.href;
};
"""


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return build_world(tmp_db)


def run_page(tmp_path, html, kind, program, before='', answer=None, zone=None):
    """Alle Skripte der Seite in ihrer Reihenfolge, danach ``program``. ``before``: JavaScript vor den Skripten der Seite (was ein Browser beim Neuladen wieder einsetzt),
    ``zone``: die Zeitzone des Browsers (``TZ`` nur für Node)."""
    body = re.sub(r'<(script|style)\b.*?</\1>', '', html, flags=re.S | re.I)
    box = IDS[kind]
    scenario = {'html': body, 'sources': [PRELUDE, before] + Dom(html).scripts, 'boot': AFTER_LOAD % (box, box), 'program': program, 'answer': answer}
    harness, data = tmp_path / 'harness.js', tmp_path / 'scenario.json'
    source = HARNESS
    assert 'JSON.parse(options.body)' in source
    source = source.replace('JSON.parse(options.body)', 'JSON.parse(options.body || null)')           # ein POST ohne Body
    harness.write_text(source, encoding='utf-8')
    data.write_text(json.dumps(scenario), encoding='utf-8')
    done = subprocess.run([NODE, str(harness), str(data)], capture_output=True, text=True, encoding='utf-8', timeout=60,
                          env=None if zone is None else {**os.environ, 'TZ': zone})
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def actions(kind, doc_id, status='draft'):
    """Die Knöpfe der Maske, die den Beleg ausgeben oder weiterverarbeiten."""
    if kind == 'quote':
        return ['generateQuotePDF()', f'setQuoteStatus({doc_id})', f'convertQuote({doc_id})']
    calls = ['generatePDF()', 'downloadPDF()', f'setInvoiceStatus({doc_id})', f'copyInvoiceAsNew({doc_id})']
    return calls if status == 'draft' else calls + [f'cancelInvoice({doc_id})', f'cancelInvoice({doc_id}, true)']


def pressed(calls):
    return f"emit('pressed', {json.dumps(calls)}.map(press));"


def document(world, kind='invoice', status='draft', **over):
    """Ein Beleg ohne Skonto und Leitweg-ID, dessen gespeicherter Stand der ist, den die Maske zeigt."""
    if kind == 'invoice':
        over = {'discountPercentage': None, 'discountDays': None, 'buyerReference': None, 'paymentTerms': standard_payment_text(14), **over}
    doc_id = make_doc(kind, world, over.pop('items', [item(1, 'Beratung', 100.0, 19), item(2, 'Material', 50.5, 19)]), mixed=False, **over)
    if status != 'draft':
        force_status(world.db, doc_id, status)
    return doc_id


# ── 1. Ungespeicherte Änderungen: Nichts geht mit dem alten Stand hinaus ─────

@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_an_untouched_page_lets_every_action_through(world, tmp_path, kind):
    doc_id = document(world, kind)
    calls = [call for call in actions(kind, doc_id) if call != 'downloadPDF()']      # es liegt noch kein PDF ab

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, pressed(calls))

    assert [message for message, _, _ in out['pressed']] == [''] * len(calls)
    assert [requests for _, requests, _ in out['pressed']] == (
        [[f'/invoice/pdf_generate?id={doc_id}'], ['/invoice/status'], [f'/invoice?copy_from={doc_id}']] if kind == 'invoice'
        else [[f'/quote/pdf_generate?id={doc_id}'], ['/quote/status'], ['/quote/convert']])


COMMON = ["type(rows()[0].querySelector('.item-price'), '101')", "type(rows()[1].querySelector('.item-description'), 'Anderes')",
          "type(rows()[0].querySelector('.item-unit'), 'Std.')", "$('customer_select').value = '4'; fire($('customer_select'), 'change')",
          "tick('show_tax', false)", "tick('mixed_tax', true)", 'addFreeRow()', "removeRow(rows()[1].querySelector('button'))"]
CHANGES = ([('invoice', change) for change in COMMON + ["type($('payment_terms'), 'Danke')", "type($('delivery_date'), '2026-06-06')", "type($('order_number'), 'B-99')",
                                                        "type($('payment_term_days'), '30')", "$('bank_account_select').value = '3'"]]
           + [('quote', change) for change in COMMON + ["$('intro_text_editor').innerHTML = 'Hallo'", "type($('valid_until'), '2026-08-01')"]])


@NO_NODE
@pytest.mark.parametrize('kind, change', CHANGES, ids=[f'{kind}-{index}' for index, (kind, _) in enumerate(CHANGES)])
def test_after_any_change_every_action_waits_and_sends_nothing(world, tmp_path, kind, change):
    doc_id = document(world, kind)
    calls = actions(kind, doc_id)

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, change + ';' + pressed(calls))

    assert out['pressed'] == [[UNSAVED, [], []]] * len(calls)


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_a_change_taken_back_is_no_change(world, tmp_path, kind):
    doc_id = document(world, kind)
    call = actions(kind, doc_id)[0]

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, "var price = rows()[0].querySelector('.item-price'); emit('stored', price.value);"
                   f"type(price, '7'); emit('changed', press('{call}')[0]); type(price, '100'); emit('back', press('{call}')[0]);")

    assert out['stored'] == '100.0000' and out['changed'] == UNSAVED and out['back'] == ''    # 100.0000 und 100 sind dieselbe Zahl


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_what_a_browser_puts_back_on_reload_counts_as_unsaved(world, tmp_path, kind):
    doc_id = document(world, kind)
    html, call = page_of(kind, world, doc_id), actions(kind, doc_id)[0]

    def message_after(before):
        return run_page(tmp_path, html, kind, f"emit('message', press('{call}')[0]);", before=before)['message']

    assert message_after('') == ''
    for refilled in (f"$('{kind}_number').value = 'X';", "$('show_tax').checked = false;", "$('customer_select').value = '4';",
                     "rows()[0].querySelector('.item-description').value = 'Anderes';"):
        assert message_after(refilled) == UNSAVED, refilled
    assert message_after("$('customer_number').value = 'K-1';") == ''                         # ein Feld, das nur anzeigt, ist keine Eingabe


@NO_NODE
def test_a_stored_date_with_a_time_is_no_change(world, tmp_path):
    """Ein Datumsfeld zeigt nur einen Kalendertag, einen anderen gespeicherten Wert gar nicht."""
    doc_id = document(world, status='sent')
    run_sql(world.db, "UPDATE Invoices SET InvoiceDate = '2026-06-07 00:00:00', DeliveryDate = '2026-06-07 00:00:00' WHERE ID = ?", doc_id)
    html = page_of('invoice', world, doc_id)
    assert html.count('value="2026-06-07 00:00:00"') == 2

    out = run_page(tmp_path, html, 'invoice', "emit('message', press('generatePDF()')[0]);", before="$('invoice_date').value = ''; $('delivery_date').value = '';")

    assert out['message'] == ''


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_a_text_of_several_lines_stays_one_until_somebody_edits_it(world, tmp_path, kind):
    """Das Feld „Bezeichnung“ ist einzeilig und ließe jeden Umbruch weg („Beratungvor Ort“): Es zeigt stattdessen Leerzeichen, und ungeändert geht der Text so zurück, wie er da
    ist. Erst eine Eingabe macht eine Zeile daraus; wer sie zurücknimmt, hat wieder den alten Text."""
    doc_id = document(world, kind)
    stored = 'Beratung \r\nvor Ort\n– "Etage 2" & <Hof>'
    run_sql(world.db, 'UPDATE InvoiceItems SET Description = ? WHERE InvoiceId = ? AND Position = 1', stored, doc_id)
    html, save_call = page_of(kind, world, doc_id), 'saveInvoice()' if kind == 'invoice' else 'saveQuote()'
    assert Dom(html).one('input', **{'class': 'item-description', 'data-text': stored})['value'] == 'Beratung vor Ort – "Etage 2" & <Hof>'

    out = run_page(tmp_path, html, kind, f"""
        var field = rows()[0].querySelector('.item-description'), shown = field.value;
        var described = function (text) {{ if (text !== undefined) type(field, text); sent.length = 0; docSending = false; press({save_call!r}); return sent[0].body.items[0].description; }};
        emit('untouched', press({actions(kind, doc_id)[0]!r})[0]);
        emit('descriptions', [described(), described('Beratung vor Ort!'), described(shown)]);""")

    assert out['untouched'] == ''                                             # ohne eine Eingabe ist nichts ungespeichert
    assert out['descriptions'] == [stored, 'Beratung vor Ort!', stored]


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_after_saving_nothing_is_unsaved_any_more(world, tmp_path, kind):
    doc_id = document(world, kind)
    call, save_call = actions(kind, doc_id)[0], 'saveInvoice()' if kind == 'invoice' else 'saveQuote()'

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, f"""
        (async function () {{
            type(rows()[0].querySelector('.item-price'), '7');
            emit('requests', press('{save_call}')[1]); await settle();
            emit('saved', [message(), window.location.href]); emit('next', press('{call}')[0]);
        }})();""", answer={'success': True, 'invoice_id': doc_id, 'quote_id': doc_id, 'warning': 'Das Dokument ist entfernt.'})

    assert out['requests'] == [f'/{kind}/save']
    assert out['saved'] == ['Das Dokument ist entfernt.', '']                                 # der Hinweis bleibt stehen, geladen wird danach
    assert out['next'] == ''


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('typed', [False, True])
def test_the_page_reloads_after_the_note_unless_somebody_goes_on_typing(world, tmp_path, kind, typed):
    doc_id = document(world, kind)

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, f"""
        (async function () {{
            {'saveInvoice()' if kind == 'invoice' else 'saveQuote()'}; await settle();
            if ({json.dumps(typed)}) type(rows()[0].querySelector('.item-price'), '8');
            emit('target', later(4000));
        }})();""", answer={'success': True, 'invoice_id': doc_id, 'quote_id': doc_id, 'warning': 'Das Dokument ist entfernt.'})

    assert out['target'] == ('' if typed else f'/{kind}?id={doc_id}')


@NO_NODE
def test_a_new_invoice_saved_twice_before_the_reload_stays_one_invoice(world, tmp_path):
    """Die vorgeschlagene Nummer war vergeben, der Hinweis steht noch da: Wer jetzt weiterschreibt und speichert, ändert die eben angelegte Rechnung."""
    out = run_page(tmp_path, PageInvoice(world.db, {}, None), 'invoice', f"""
        $('customer_select').value = '{world.cust}'; fire($('customer_select'), 'change'); $('delivery_date').value = '2026-06-01'; $('invoice_date').value = '2026-06-07';
        $('invoice_number').value = '26R199'; type(rows()[0].querySelector('.item-description'), 'Beratung');
        (async function () {{
            saveInvoice(); await settle();
            type(rows()[0].querySelector('.item-price'), '8'); emit('target', later(3500)); saveInvoice(); await settle();
            emit('ids', sent.map(function (s) {{ return s.body.invoiceId || null; }})); emit('number', $('invoice_number').value);
        }})();""", answer={'success': True, 'invoice_id': 77, 'invoice_number': '26R200'})

    assert out['target'] == '' and out['ids'] == [None, 77] and out['number'] == '26R200'


@NO_NODE
def test_a_new_quote_shows_the_number_it_really_got(world, tmp_path):
    out = run_page(tmp_path, page_of('quote', world), 'quote', f"""
        $('customer_select').value = '{world.cust}'; fire($('customer_select'), 'change'); $('quote_date').value = '2026-06-07';
        $('quote_number').value = '26A199'; type(rows()[0].querySelector('.item-description'), 'Beratung');
        (async function () {{
            saveQuote(); await settle(); emit('saved', [message(), $('quote_number').value, $('quote_id').value]); emit('target', later(3500));
        }})();""", answer={'success': True, 'quote_id': 77, 'quote_number': '26A200'})

    assert out['saved'] == ['Gespeichert mit der Angebotsnummer 26A200 (der Vorschlag 26A199 war inzwischen vergeben).', '26A200', '77'] and out['target'] == '/quote?id=77'


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_blanks_around_a_typed_number_are_not_reported_as_another_number(world, tmp_path, kind):
    answer = {'invoice': {'success': True, 'invoice_id': 77, 'invoice_number': '26X050'}, 'quote': {'success': True, 'quote_id': 77}}[kind]
    out = run_page(tmp_path, page_of(kind, world), kind, f"""
        $('customer_select').value = '{world.cust}'; fire($('customer_select'), 'change'); $('{kind}_date').value = '2026-06-07'; $('delivery_date').value = '2026-06-01';
        $('{kind}_number').value = ' 26X050 '; type(rows()[0].querySelector('.item-description'), 'Beratung');
        (async function () {{ {'saveInvoice()' if kind == 'invoice' else 'saveQuote()'}; await settle(); emit('saved', [sent[0].body.{kind}Number, message(), window.location.href]); }})();""",
                   answer=answer)

    assert out['saved'] == ['26X050', '', f'/{kind}?id=77']


NOT_SAVED_YET = 'Was seit dem Speichern geändert wurde, ist noch nicht gespeichert.'


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('note', ['', 'Das Dokument ist entfernt.'], ids=['ohne-Hinweis', 'mit-Hinweis'])
def test_what_somebody_types_while_the_server_saves_is_not_taken_for_saved(world, tmp_path, kind, note):
    doc_id = document(world, kind)

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, f"""
        (async function () {{
            type(rows()[0].querySelector('.item-price'), '7'); {'saveInvoice()' if kind == 'invoice' else 'saveQuote()'};       // die Anfrage läuft …
            type(rows()[0].querySelector('.item-price'), '8'); await settle();
            emit('saved', [message(), window.location.href, waiting.filter(function (w) {{ return w[1] === 4000; }}).length]);
            emit('next', press('{actions(kind, doc_id)[0]}')[0]);
        }})();""", answer={'success': True, 'invoice_id': doc_id, 'quote_id': doc_id, **({'warning': note} if note else {})})

    assert out['saved'] == [f'{note} {NOT_SAVED_YET}'.strip(), '', 0]                          # die Seite lädt nicht neu: Die Eingabe bliebe nicht erhalten
    assert out['next'] == UNSAVED


@NO_NODE
def test_a_second_correction_sends_only_what_changed_since_the_first(world, tmp_path):
    doc_id = document(world, status='sent')

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', """
        (async function () {
            type($('order_number'), 'B-99'); saveInvoice(); await settle();
            type($('payment_terms'), 'Danke'); saveInvoice(); await settle();
            emit('bodies', sent.map(function (s) { return s.body; }));
        })();""", answer={'success': True, 'invoice_id': doc_id, 'documentVersion': 2})

    assert out['bodies'] == [{'invoiceId': doc_id, 'documentVersion': 1, 'orderNumber': 'B-99'}, {'invoiceId': doc_id, 'documentVersion': 2, 'paymentTerms': 'Danke'}]


@NO_NODE
def test_a_removed_document_is_no_longer_offered(world, tmp_path):
    doc_id = document(world)

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', f"""
        (async function () {{
            emit('before', press('downloadPDF()')[1]); saveInvoice(); await settle(); emit('after', press('downloadPDF()'));
            emit('flags', [$('pdf_exists').value, $('xml_exists').value]);
        }})();""", before="$('pdf_exists').value = 'true'; $('xml_exists').value = 'true';",
                   answer={'success': True, 'invoice_id': doc_id, 'warning': 'Das bisherige PDF ist entfernt.', 'documentRemoved': True})

    assert out['before'] == [f'/invoice/pdf_download?id={doc_id}', f'/invoice/xml_download?id={doc_id}']
    assert out['after'][1] == [] and 'PDF' in out['after'][0] and out['flags'] == ['false', 'false']


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_the_clock_of_an_earlier_message_does_not_hide_a_later_one(world, tmp_path, kind):
    out = run_page(tmp_path, page_of(kind, world), kind, f"""
        var bar = $('{IDS[kind]}'), all = function () {{ waiting.splice(0).forEach(function (w) {{ w[0](); }}); return [message(), bar.style.display]; }};
        showMessage('gespeichert', 'success'); showMessage('abgelehnt', 'error'); emit('error', all());
        showMessage('fertig', 'info'); emit('info', all());""")

    assert out['error'][0] == 'abgelehnt' and out['error'][1] != 'none' and out['info'] == ['fertig', 'none']


@NO_NODE
def test_a_sent_invoice_waits_with_the_word_of_its_button(world, tmp_path):
    doc_id = document(world, status='sent')
    calls = actions('invoice', doc_id, 'sent')

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', "type($('order_number'), 'B-99');" + pressed(calls))

    assert out['pressed'] == [[UNSAVED.replace('„Speichern“', '„Berichtigen“'), [], []]] * len(calls)


@NO_NODE
def test_the_list_converts_another_quote_while_the_mask_has_changes(world, tmp_path):
    """Das Symbol der Liste ruft dieselbe Funktion: Ungespeichert ist nur das Angebot in der Maske."""
    other, doc_id = document(world, 'quote', number='26A101'), document(world, 'quote', number='26A102')

    out = run_page(tmp_path, page_of('quote', world, doc_id), 'quote',
                   f"type(rows()[0].querySelector('.item-price'), '7'); convertQuote({other}); emit('other', calls.slice()); calls.length = 0;"
                   f"convertQuote({doc_id}); emit('own', calls.slice());")

    assert out['other'] == ['/quote/convert'] and out['own'] == []


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_the_document_symbols_of_the_list_wait_only_for_the_document_in_the_mask(world, tmp_path, kind):
    other, doc_id = document(world, kind, number='26X101'), document(world, kind, number='26X102')
    call = 'downloadInvoiceDocs({}, true, true)' if kind == 'invoice' else 'handleQuotePDF({}, true)'
    route = '/invoice/pdf_download' if kind == 'invoice' else '/quote/pdf_generate'

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, f"""
        var used = function (id) {{ calls.length = 0; sent.length = 0; asked.length = 0; eval('{call}'.replace('{{}}', id)); return calls.concat(sent.map(function (s) {{ return s.url; }})); }};
        emit('before', used({doc_id})); type(rows()[0].querySelector('.item-price'), '7');
        emit('own', [used({doc_id}), message()]); emit('other', used({other}));""")

    assert out['before'][0] == f'{route}?id={doc_id}' and out['other'][0] == f'{route}?id={other}'
    assert out['own'] == [[], UNSAVED]


# ── 2. Die Stammdaten haben sich seit dem Speichern geändert ─────────────────

STALE = [
    ('Angaben der eigenen Firma', KINDS, "UPDATE ContactAddresses SET City = 'Neustadt' WHERE ContactID = :own"),
    ('Angaben der eigenen Firma', KINDS, "UPDATE Contacts SET Phone = '030 999' WHERE ID = :own"),
    ('Angaben des Kunden', KINDS, "UPDATE ContactAddresses SET Street = 'Neue Allee 77' WHERE ContactID = :cust"),
    ('Angaben des Kunden', KINDS, "UPDATE CompanyDetails SET TaxID = 'DE987654321' WHERE ContactID = :cust"),
    ('Bankverbindung', ['invoice'], "UPDATE Accounts SET BIC = 'NEUBDE1X' WHERE ID = :bank"),
    ('Leitweg-ID', ['invoice'], f"UPDATE CompanyDetails SET BuyerRouteID = '{ROUTE}' WHERE ContactID = :cust"),
    ('Leistungsdatum', ['invoice'], 'UPDATE Invoices SET DeliveryDate = NULL WHERE ID = :doc'),
    ('Fälligkeit', ['invoice'], 'UPDATE Invoices SET PaymentDueDate = NULL WHERE ID = :doc'),
    ('Angaben der eigenen Firma', KINDS, "UPDATE ContactAddresses SET AddressLine1 = 'Gebäude B' WHERE ContactID = :own"),
    ('Angaben des Kunden', KINDS, "UPDATE ContactAddresses SET AddressLine1 = 'z.Hd. Max Muster' WHERE ContactID = :cust")]
STALE = [(label, kind, statement) for label, kinds, statement in STALE for kind in kinds]


def change_masterdata(world, doc_id, statement):
    names = {'own': world.own, 'cust': world.cust, 'bank': world.bank, 'doc': doc_id}
    run_sql(world.db, re.sub(r':(\w+)', '?', statement), *[names[name] for name in re.findall(r':(\w+)', statement)])


def parts_of(world, doc_id):
    db = world.db
    return outdated_parts(db.get_invoice_by_id(doc_id), db.fetch_contacts('own'), db.fetch_contacts('customer'), db.fetch_accounts())


@pytest.mark.parametrize('label, kind, statement', STALE, ids=[f'{kind}-{index}' for index, (_, kind, _) in enumerate(STALE)])
def test_the_page_names_what_is_not_stored_until_it_is_saved_once(world, label, kind, statement):
    doc_id = document(world, kind)
    assert parts_of(world, doc_id) == [] and 'Noch nicht gespeichert' not in page_of(kind, world, doc_id)

    change_masterdata(world, doc_id, statement)

    html = page_of(kind, world, doc_id)
    assert parts_of(world, doc_id) == [label]
    assert html.count(f'<td class="warnColor">{outdated_text([label])}</td>') == 1
    # einmal speichern, wie es die Maske schickt: Danach ist der Stand der, den sie zeigt
    if kind == 'invoice':
        saved = save(make_payload(world, invoiceId=doc_id, buyerReference=ROUTE if label == 'Leitweg-ID' else None))
    else:
        from tests.test_mixed_tax_mask import quote_payload
        saved = json.loads(handlers.handle_quote_save(json.dumps(quote_payload(world, quoteId=doc_id)).encode()))
    assert saved['success'] is True, saved
    assert parts_of(world, doc_id) == [] and 'Noch nicht gespeichert' not in page_of(kind, world, doc_id)


@pytest.mark.parametrize('label, kind, statement', [
    ('Angaben des Kunden', 'invoice', 'DELETE FROM ContactTypeLinks WHERE ContactID = :cust'), ('Angaben des Kunden', 'quote', 'DELETE FROM ContactTypeLinks WHERE ContactID = :cust'),
    ('Angaben der eigenen Firma', 'invoice', "UPDATE Contacts SET ContactType = 'customer' WHERE ID = :own"), ('Bankverbindung', 'invoice', 'UPDATE Accounts SET IsCash = 1 WHERE ID = :bank')],
    ids=['Kunde-Rechnung', 'Kunde-Angebot', 'Firma', 'Konto'])
def test_a_choice_that_left_the_list_is_named_because_the_mask_shows_none(world, label, kind, statement):
    doc_id = document(world, kind)
    assert parts_of(world, doc_id) == []

    change_masterdata(world, doc_id, statement)

    assert parts_of(world, doc_id) == [label] and outdated_text([label]) in page_of(kind, world, doc_id)


@NO_NODE
def test_a_document_waits_for_that_save_the_other_actions_do_not(world, tmp_path):
    doc_id = document(world)
    change_masterdata(world, doc_id, STALE[4][2])
    text = outdated_text(['Angaben des Kunden'])

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', f"""
        emit('printed', ['generatePDF()', 'downloadPDF()'].map(press));
        $('statusChangeSelect').value = 'sent'; emit('send', press('setInvoiceStatus({doc_id})'));
        $('statusChangeSelect').value = 'finalized'; emit('finalized', press('setInvoiceStatus({doc_id})')); emit('copy', press('copyInvoiceAsNew({doc_id})'));""")

    assert out['printed'] == [[text, [], []]] * 2 and out['send'] == [text, [], []]            # „Versendet“ erzeugt das Dokument
    assert out['finalized'] == ['', ['/invoice/status'], []] and out['copy'] == ['', [f'/invoice?copy_from={doc_id}'], []]


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_once_saved_the_document_waits_no_longer_even_before_the_page_reloads(world, tmp_path, kind):
    doc_id = document(world, kind)
    change_masterdata(world, doc_id, STALE[4][2])
    print_call = actions(kind, doc_id)[0]

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, f"""
        (async function () {{
            emit('before', press('{print_call}')[0]); {'saveInvoice()' if kind == 'invoice' else 'saveQuote()'}; await settle(); emit('after', press('{print_call}')[0]);
        }})();""", answer={'success': True, 'invoice_id': doc_id, 'quote_id': doc_id, 'warning': 'Das Dokument ist entfernt.'})

    assert out['before'] == outdated_text(['Angaben des Kunden']) and out['after'] == ''


@NO_NODE
@pytest.mark.parametrize('status, waits', [('draft', True), ('sent', False), ('accepted', False)])
def test_a_quote_that_already_went_out_is_printed_as_it_is_stored(world, tmp_path, status, waits):
    doc_id = document(world, 'quote', status)
    change_masterdata(world, doc_id, STALE[4][2])
    html = page_of('quote', world, doc_id)

    out = run_page(tmp_path, html, 'quote', "emit('printed', press('generateQuotePDF()'));")

    text = outdated_text(['Angaben des Kunden'])
    assert text in html                                                                       # genannt wird es immer
    assert out['printed'] == ([text, [], []] if waits else ['', [f'/quote/pdf_generate?id={doc_id}'], []])


@pytest.mark.parametrize('status', ['sent', 'overdue', 'partial', 'paid', 'cancelled'])
def test_a_sent_invoice_shows_what_is_stored_so_nothing_is_outdated(world, status):
    doc_id = document(world, status=status)
    for label, kind, statement in STALE:
        if kind == 'invoice':
            change_masterdata(world, doc_id, statement)

    assert 'Noch nicht gespeichert' not in page_of('invoice', world, doc_id)


def test_missing_values_and_missing_contacts_are_no_difference(world):
    """Import und ältere Bestände: NULL statt leer, ein Beleg ohne Kunden, ohne Bankkonto."""
    doc_id = document(world)
    run_sql(world.db, "UPDATE Invoices SET BuyerVATID = NULL, SellerWebsite = NULL, BuyerCountry = NULL, SellerCountry = NULL WHERE ID = ?", doc_id)
    assert parts_of(world, doc_id) == []

    run_sql(world.db, 'UPDATE Invoices SET CustomerId = NULL, BankAccountId = NULL WHERE ID = ?', doc_id)
    assert parts_of(world, doc_id) == ['Angaben des Kunden', 'Bankverbindung']                # gespeichert sind noch die alten Angaben, die Maske zeigt keine
    run_sql(world.db, """UPDATE Invoices SET BuyerName = '', BuyerCompany = '', BuyerStreet = '', BuyerPostalCode = '', BuyerCity = '', BuyerCountry = 'DE',
                         BankName = NULL, BankIBAN = '', BankBIC = NULL WHERE ID = ?""", doc_id)
    assert parts_of(world, doc_id) == []


# ── 3. Leitweg-ID ────────────────────────────────────────────────────────────

ROUTE_FIELD = "[$('buyer_route_id').value, $('buyer_route_id').readOnly]"
PICK = "$('customer_select').value = '{}'; fire($('customer_select'), 'change');"


@NO_NODE
def test_a_leitweg_id_of_the_invoice_stays_when_the_customer_has_none(world, tmp_path):
    doc_id = document(world, buyerReference=ROUTE)
    run_sql(world.db, "UPDATE CompanyDetails SET BuyerRouteID = '991-ABCDE-12' WHERE ContactID = ?", world.cust2)

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', f"""
        emit('loaded', {ROUTE_FIELD}); emit('blocked', press('generatePDF()')[0]);
        {PICK.format(world.cust2)} emit('other', {ROUTE_FIELD});
        {PICK.format(world.cust)} emit('again', {ROUTE_FIELD});
        {PICK.format('')} emit('none', {ROUTE_FIELD});
        {PICK.format(world.cust)} press('saveInvoice()'); emit('stored', sent[0].body.buyerReference);""")

    assert out['loaded'] == [ROUTE, False] and out['blocked'] == ''
    assert out['other'] == ['991-ABCDE-12', True]                                             # die des Kunden gilt und ist nicht änderbar
    assert out['again'] == [ROUTE, False] and out['none'] == ['', True]
    assert out['stored'] == ROUTE


@NO_NODE
def test_the_leitweg_id_of_the_customer_wins_and_the_page_says_that_it_is_not_stored_yet(world, tmp_path):
    doc_id = document(world, buyerReference='alt-1')
    run_sql(world.db, 'UPDATE CompanyDetails SET BuyerRouteID = ? WHERE ContactID = ?', ROUTE, world.cust)

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', f"emit('loaded', {ROUTE_FIELD}); emit('blocked', press('generatePDF()')[0]);")

    assert out['loaded'] == [ROUTE, True] and out['blocked'] == outdated_text(['Leitweg-ID'])


@NO_NODE
def test_a_copy_and_a_new_invoice_start_with_the_right_leitweg_id(world, tmp_path):
    doc_id = document(world, buyerReference=ROUTE)

    copy = run_page(tmp_path, PageInvoice(world.db, {}, None, copy_from=doc_id), 'invoice', f"emit('loaded', {ROUTE_FIELD});")
    new = run_page(tmp_path, PageInvoice(world.db, {}, None), 'invoice', f"emit('loaded', {ROUTE_FIELD}); {PICK.format(world.cust)} emit('chosen', {ROUTE_FIELD});")

    assert copy['loaded'] == [ROUTE, False]
    assert new['loaded'] == ['', True] and new['chosen'] == ['', False]                       # erst der Kunde, dann das Feld


# ── 4. Leere und unvollständige Zeilen ───────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_a_price_without_a_description_stops_the_save_with_a_message(world, tmp_path, kind):
    doc_id = document(world, kind)
    save_call = 'saveInvoice()' if kind == 'invoice' else 'saveQuote()'

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, f"""
        addFreeRow(); type(rows()[2].querySelector('.item-price'), '50'); type(rows()[2].querySelector('.item-description'), '  ');
        emit('saved', press('{save_call}')); emit('rows', rows().length);""")

    message, requests, _ = out['saved']
    assert message == 'Position 3 hat einen Preis, aber keine Bezeichnung – bitte ergänzen oder die Zeile entfernen.'
    assert requests == [] and out['rows'] == 3 and out['focus'] == 'item-description'


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_empty_rows_leave_the_mask_and_the_numbers_close_up(world, tmp_path, kind):
    doc_id = document(world, kind)
    save_call = 'saveInvoice()' if kind == 'invoice' else 'saveQuote()'

    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, f"""
        type(rows()[0].querySelector('.item-description'), ''); type(rows()[0].querySelector('.item-price'), '0');
        addFreeRow(); addFreeRow(); type(rows()[3].querySelector('.item-description'), 'Anfahrt');
        press('{save_call}'); emit('items', sent[0].body.items.map(function (i) {{ return [i.position, i.description]; }}));
        emit('rows', rows().map(function (row) {{ return [row.querySelector('td:first-child').textContent, row.querySelector('.item-description').value]; }}));
        addFreeRow(); emit('next', rows()[2].querySelector('td:first-child').textContent);""")

    assert out['items'] == [[1, 'Material'], [2, 'Anfahrt']]
    assert out['rows'] == [['1', 'Material'], ['2', 'Anfahrt']] and out['next'] == '3'


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_without_any_filled_row_one_stays_and_nothing_is_sent(world, tmp_path, kind):
    out = run_page(tmp_path, page_of(kind, world), kind, f"""
        {PICK.format(world.cust)} $('own_company_select').value = '{world.own}'; type($('{kind}_number'), 'X1'); type($('{kind}_date'), '2026-06-07');
        {"type($('delivery_date'), '2026-06-07');" if kind == 'invoice' else ''}
        addFreeRow(); emit('saved', press('{'saveInvoice()' if kind == 'invoice' else 'saveQuote()'}')); emit('rows', rows().length);""")

    message, requests, _ = out['saved']
    assert 'mindestens eine Position' in message and requests == [] and out['rows'] == 1


# ── 5. Zahlungshinweis, Zahlungsziel, Zahlungsart ────────────────────────────

TERMS = "$('payment_terms').value"


@NO_NODE
def test_the_standard_text_follows_term_and_skonto(world, tmp_path):
    steps = [('payment_term_days', '30', (30, False)), ('payment_term_days', '1', (1, False)), ('payment_term_days', '0', (0, False)),
             ('discount_percentage', '2', (0, False)), ('discount_days', '7', (0, True)), ('payment_term_days', '21', (21, True)),
             ('discount_percentage', '', (21, False)), ('payment_term_days', '', (14, False))]

    out = run_page(tmp_path, page_of('invoice', world, document(world)), 'invoice', f"""
        var texts = [{TERMS}]; {json.dumps(steps)}.forEach(function (step) {{ type($(step[0]), step[1]); texts.push({TERMS}); }}); emit('texts', texts);""")

    assert out['texts'] == [standard_payment_text(14)] + [standard_payment_text(days, skonto) for _, _, (days, skonto) in steps]      # dieselben Worte wie auf dem Dokument


@NO_NODE
@pytest.mark.parametrize('text', ['Zahlbar bis Monatsende.', '', 'Bitte überweisen Sie innerhalb von 14 Tagen ab Rechnungsdatum. Danke!'])
def test_an_own_text_is_never_changed(world, tmp_path, text):
    out = run_page(tmp_path, page_of('invoice', world, document(world, paymentTerms=text)), 'invoice',
                   f"type($('payment_term_days'), '30'); type($('discount_percentage'), '2'); type($('discount_days'), '7'); emit('text', {TERMS});")

    assert out['text'] == text


@pytest.mark.parametrize('stored, due, shown', [
    (None, '2026-07-07', standard_payment_text(30)), (None, None, standard_payment_text(14)), ('', '2026-07-07', ''), ('Danke', '2026-07-07', 'Danke')])
def test_the_page_shows_the_text_the_document_carries(world, stored, due, shown):
    doc_id = document(world)
    run_sql(world.db, 'UPDATE Invoices SET PaymentTerms = ?, PaymentDueDate = ? WHERE ID = ?', stored, due, doc_id)

    html = page_of('invoice', world, doc_id)

    assert re.search(r'<textarea id="payment_terms"[^>]*>(.*?)</textarea>', html, re.S).group(1) == shown


HINTS = [
    ("type($('payment_term_days'), '30')", 'Zahlbar binnen 14 Tagen.', 'Der Zahlungshinweis nennt eine andere Frist als das Zahlungsziel (30 Tage).'),
    ("type($('payment_term_days'), '1')", 'Zahlbar binnen 14 Kalendertagen.', 'Der Zahlungshinweis nennt eine andere Frist als das Zahlungsziel (1 Tag).'),
    ("type($('payment_term_days'), '14')", 'Zahlbar binnen 14 Tagen.', ''),
    ("type($('discount_percentage'), '2'); type($('discount_days'), '7')", 'Binnen 7 Tagen mit Skonto, sonst in 14 Tagen.', ''),
    ("$('payment_means').value = '10'; fire($('payment_means'), 'input')", 'Bitte überweisen.', 'Der Zahlungshinweis bittet um eine Überweisung, die Zahlungsart ist „Bar“.'),
    ("$('payment_means').value = '10'; fire($('payment_means'), 'input')", 'Betrag erhalten.', '')]


@NO_NODE
@pytest.mark.parametrize('step, text, hint', HINTS, ids=range(len(HINTS)))
def test_an_own_text_that_contradicts_term_or_means_gets_a_hint(world, tmp_path, step, text, hint):
    doc_id = document(world, paymentTerms=text)
    show = "[$('payment_terms_hint').textContent, $('payment_terms_hint').hidden]"

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', f"{step}; emit('hint', {show});")
    force_status(world.db, doc_id, 'sent')
    locked = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', f"{step}; emit('hint', {show});")

    assert out['hint'] == [hint, hint == '']
    assert locked['hint'][1] is True                                                          # versendet: Zahlungsziel und Zahlungsart sind fest


@NO_NODE
def test_a_sent_invoice_without_a_due_date_shows_none(world, tmp_path):
    doc_id = document(world, status='sent')
    run_sql(world.db, 'UPDATE Invoices SET PaymentDueDate = NULL WHERE ID = ?', doc_id)

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice',
                   "emit('due', [$('payment_term_days').value, $('payment_due_date').value]); emit('pdf', press('generatePDF()'));")

    assert out['due'] == ['', ''] and out['pdf'] == ['', [f'/invoice/pdf_generate?id={doc_id}'], []]


# ── 6. Der Knopf „PDF“ ───────────────────────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('xml', [True, False], ids=['mit-XRechnung', 'ohne'])
def test_the_document_of_a_sent_invoice_is_fetched_without_a_question(world, tmp_path, xml):
    """Der Server erzeugt es nicht neu – die Frage „Überschreiben?“ führte zu nichts."""
    doc_id = document(world, status='sent')

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', "emit('pressed', press('generatePDF()'));",
                   before=f"$('pdf_exists').value = 'true'; $('xml_exists').value = '{str(xml).lower()}';")

    assert out['pressed'] == ['', [f'/invoice/pdf_download?id={doc_id}'] + [f'/invoice/xml_download?id={doc_id}'] * xml, []]


@NO_NODE
def test_the_document_of_a_draft_is_written_again_only_after_a_question(world, tmp_path):
    doc_id = document(world)

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', "emit('pressed', press('generatePDF()'));", before="$('pdf_exists').value = 'true';")

    assert out['pressed'][1] == [f'/invoice/pdf_generate?id={doc_id}'] and len(out['pressed'][2]) == 1


@NO_NODE
@pytest.mark.parametrize('status, before, written, offered', [('draft', 'false', 'r.xml', True), ('draft', 'true', None, False), ('sent', 'false', 'r.xml', True), ('sent', 'true', None, True)])
def test_after_writing_the_document_the_page_knows_whether_there_is_an_xrechnung(world, tmp_path, status, before, written, offered):
    """Ein Entwurf ohne neue XRechnung hat auch keine alte mehr, eine versendete Rechnung behält ihre."""
    doc_id = document(world, status=status)

    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', "(async function () { press('generatePDF()'); await settle(); emit('next', press('downloadPDF()')[1]); })();",
                   before=f"$('pdf_exists').value = 'false'; $('xml_exists').value = '{before}';", answer={'success': True, 'filename': 'r.pdf', 'xml_filename': written})

    assert out['next'] == [f'/invoice/pdf_download?id={doc_id}'] + [f'/invoice/xml_download?id={doc_id}'] * offered


# ── 7. Das Bankkonto ─────────────────────────────────────────────────────────

def chosen_account(html):
    select = re.search(r'<select id="bank_account_select".*?</select>', html, re.S).group(0)
    return re.findall(r'<option value="(\d*)"[^>]*\bselected\b', select)


def test_a_new_invoice_starts_with_the_only_account_that_has_an_iban(world):
    assert chosen_account(page_of('invoice', world)) in ([], [''])                            # zwei Konten: keines wird geraten
    run_sql(world.db, 'UPDATE Accounts SET Number = NULL WHERE ID = ?', world.bank2)
    assert chosen_account(page_of('invoice', world)) == [str(world.bank)]
    doc_id = document(world, bankAccountId=None)
    assert chosen_account(page_of('invoice', world, doc_id)) in ([], [''])                    # ein gespeicherter Beleg zeigt, was gespeichert ist


NO_ACCOUNT = 'Es ist kein Bankkonto mit IBAN gewählt – das Dokument nennt dem Kunden kein Konto für die Überweisung.'


@NO_NODE
@pytest.mark.parametrize('over, named', [({}, True), ({'paymentMeans': '10'}, False), ({'bankAccountId': 'bank'}, False), ({'items': [item(1, 'Beratung', 0, 19)]}, False)])
def test_a_transfer_without_an_account_is_named_and_asked_before_sending(world, tmp_path, over, named):
    over = {'bankAccountId': None, **over}
    over['bankAccountId'] = world.bank if over['bankAccountId'] == 'bank' else None
    doc_id = document(world, **over)
    html = page_of('invoice', world, doc_id)

    out = run_page(tmp_path, html, 'invoice', f"$('statusChangeSelect').value = 'sent'; emit('sending', press('setInvoiceStatus({doc_id})'));")

    message, requests, asked = out['sending']
    assert (f'<td>Bankverbindung:</td><td>{NO_ACCOUNT}</td>' in html) == named
    assert any(NO_ACCOUNT in question for question in asked) == named and message == '' and requests == ['/invoice/status']


def test_with_a_leitweg_id_the_missing_account_is_named_once(world):
    """Die XRechnung nennt die fehlende IBAN schon als Lücke – dann steht sie nicht ein zweites Mal da."""
    html = page_of('invoice', world, document(world, bankAccountId=None, buyerReference=ROUTE))

    assert 'IBAN' in re.search(r'<td>E-Rechnung:</td><td>(.*?)</td>', html).group(1) and NO_ACCOUNT not in html
