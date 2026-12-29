# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Masken von Rechnung und Angebot beim Ausfüllen: Beträge wie beim Speichern, Artikelsuche mit der Tastatur, Datum und Fälligkeit, Feldnamen (``ROWS_JS`` und
``SAVED_STATE_JS`` in ``server/pages_invoice.py``).

Geprüft wird in Node mit der DOM-Attrappe aus ``test_mixed_tax_mask.py`` am Skript der ausgelieferten Seite. Ohne Node überspringen sich diese Tests. Alle Namen, Nummern
und Preise sind erfundene Testwerte.
"""
import json
import random
import re
from decimal import Decimal

import pytest

import server.handlers as handlers
from server.handlers import recompute_invoice_totals
from tests.dom_helpers import calls
from tests.test_article_marks import BOOK, CONSULTING, TRAINING, add_articles
from tests.test_document_mask_saved import document, run_page
from tests.test_mixed_tax_mask import KINDS, NO_NODE, SAVE_FUNCTION, item, make_doc, page_of, run_mask, stylesheet
from tests.test_tax_entries_mask import e, entries, world        # noqa: F401 (Fixtures)

FAKE_NOW = """
var RealDate = Date;
Date = class extends RealDate { constructor(...given) { super(...(given.length ? given : [%s])); } };
"""


def euro(text):
    """„1.765,04 €“ als Zahl."""
    return Decimal(re.sub(r'[^0-9,\-]', '', text.replace('\u2212', '-')).replace(',', '.'))


# ── 1. Die Beträge der Maske sind die, die der Server speichert ──────────────

def typed_documents(entries):
    """Belege, wie jemand sie eintippt: ``(Wahl im Kopf, [(Menge, Preis, Wahl der Zeile), …])`` als Texte der Felder. Vorn Fälle, bei denen eine Rechnung mit Kommazahlen um einen
    Cent danebenliegt, dahinter viele weitere – jeder Lauf nimmt dieselben. 19 % kommt je Beleg ohne Eintrag oder mit einem (der rundet die Steuer einmal statt zweimal)."""
    documents = [('19', [('15.25', '115.74', '19')]), ('19', [('1.1', '2.05', '7'), ('3', '1.005', '19')]), ('7', [('0.35', '4.1', '19')]),
                 ('19', [('2.505', '1.99', '7'), ('0.015', '0.33', '19')]), ('19', [('', '10', '19')]), ('19', [('0', '10', '7')]), ('19', [('2', '', '19')]), ('7', [('3', '0.335', '19')]), ('19', [('1', '-0.125', '7'), ('1', '-1.005', '19')]),
                 (e(entries.reduced), [('1', '10.09', e(entries.reduced))])]
    dice = random.Random(191)
    for _ in range(400):
        choices = [dice.choice(['19', e(entries.special)]), '7', e(entries.free), e(entries.reduced)]
        rows = [(str(Decimal(dice.randrange(1, 400000)).scaleb(-dice.choice([0, 1, 2, 2, 3, 4]))),
                 str(Decimal(dice.randrange(-2000, 4000000)).scaleb(-dice.choice([0, 2, 2, 2, 3, 4, 5]))), dice.choice(choices))
                for _ in range(dice.randrange(1, 4))]
        documents.append((dice.choice(choices), rows))
    return documents


@NO_NODE
@pytest.mark.parametrize('mixed', [False, True], ids=['ein Satz', 'Satz je Position'])
@pytest.mark.parametrize('kind', KINDS)
def test_the_mask_shows_to_the_cent_what_the_server_stores(world, entries, tmp_path, kind, mixed):        # noqa: F811
    doc_id = make_doc(kind, world, [item(1, 'Beratung', 100.0, 19)], mixed=False)
    documents = typed_documents(entries)
    program = f"""
        tick('mixed_tax', {json.dumps(mixed)});
        var shown = [], text = function (id) {{ return $(id).textContent; }};
        {json.dumps(documents)}.forEach(function (typed) {{
            while (rows().length < typed[1].length) addFreeRow();
            while (rows().length > typed[1].length) removeRow(rows()[0].querySelector('button'));
            $('tax_choice').value = typed[0]; fire($('tax_choice'), 'change');
            typed[1].forEach(function (fields, i) {{
                rows()[i].querySelector('.item-description').value = 'Position';
                type(rows()[i].querySelector('.item-quantity'), fields[0]);
                type(rows()[i].querySelector('.item-price'), fields[1]);
                choose(rows()[i], fields[2]);
            }});
            sent.length = 0; docSending = false;                    // die Antwort auf das vorige Speichern kommt hier nie
            {SAVE_FUNCTION[kind]}();
            shown.push({{net: text('sum_net'), tax: text('tax_amount'), gross: text('sum_gross'), rates: snap().rateRows,
                        rows: rows().map(function (row) {{ return row.querySelector('.item-total').textContent; }}), data: sent[0].body || sent[0]}});
        }});
        emit('shown', shown); sent.length = 0;"""

    out = run_mask(tmp_path, page_of(kind, world, doc_id), kind, program)

    assert len(out['shown']) == len(documents) and out['messages'] == []
    for shown in out['shown']:
        data = shown['data']
        _head, _mixed, rates, snapshots = handlers._tax_fields(world.db, data, data['items'])
        net, tax, gross, lines = recompute_invoice_totals([{**row, 'taxRate': rate} for row, rate in zip(data['items'], rates)], Decimal(0), snapshots)
        seen = (euro(shown['net']), sum(euro(row[1]) for row in shown['rates']) if mixed else euro(shown['tax']), euro(shown['gross']), [euro(row) for row in shown['rows']])
        assert seen == (net, tax, gross, lines), data['items']
        if kind == 'invoice':                                                            # und genau diese Beträge schickt sie mit
            assert [Decimal(str(data[key])) for key in ('netAmount', 'taxAmount', 'grossAmount')] == [net, tax, gross]
            assert [Decimal(str(row['totalPrice'])) for row in data['items']] == lines


# ── 2. Die Artikelsuche mit Pfeiltasten, Eingabe und Esc ─────────────────────

SEARCH = """
var field = $('articleComboInput'), dropdown = $('articleDropdown'), stopped;
var key = function (name) { stopped = false; searchKey({key: name, preventDefault: function () { stopped = true; }}); return stopped; };
var hits = function () { return dropdown.style.display === 'none' ? null : dropdown.children.map(function (o) { return o.querySelector('strong').textContent; }); };
var marked = function () { return dropdown.children.filter(function (o) { return o.classList.contains('article-option-active'); }).map(function (o) { return o.querySelector('strong').textContent; }); };
var descriptions = function () { return rows().map(function (row) { return row.querySelector('.item-description').value; }); };
"""


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_the_arrow_keys_choose_an_article_and_enter_takes_it(world, tmp_path, kind):
    add_articles(world, CONSULTING, TRAINING, BOOK)
    html = page_of(kind, world)
    assert calls(html, 'keydown') == ['searchKey(event)']
    out = run_page(tmp_path, html, kind, SEARCH + """
        type(field, 'u');
        emit('typed', [hits(), marked()]);
        key('ArrowDown'); var second = marked();
        key('ArrowDown'); var third = marked();
        key('ArrowDown'); var first = marked();                         // hinter dem letzten kommt der erste
        key('ArrowUp'); var last = marked();                            // und davor der letzte
        emit('moved', [second, third, first, last]);
        emit('taken', [key('Enter'), descriptions(), hits(), field.value]);
        type(field, 'schul'); key('Enter');
        emit('next', descriptions());""")

    assert out['typed'] == [['Beratung', 'Schulung', 'Fachbuch'], ['Beratung']]          # der erste Treffer ist vorgewählt
    assert out['moved'] == [['Schulung'], ['Fachbuch'], ['Beratung'], ['Fachbuch']]
    assert out['taken'] == [True, ['', 'Fachbuch'], None, '']
    assert out['next'] == ['', 'Fachbuch', 'Schulung']


@NO_NODE
def test_enter_takes_nothing_nobody_has_chosen_and_escape_closes_the_list(world, tmp_path):
    add_articles(world, CONSULTING, TRAINING)
    out = run_page(tmp_path, page_of('invoice', world), 'invoice', SEARCH + """
        fire(field, 'focus');                                           // nur hineingeklickt: die ganze Liste, aber kein Treffer vorgewählt
        emit('focused', [hits(), marked(), key('Enter'), descriptions()]);
        key('ArrowUp'); emit('up', marked());
        emit('closed', [key('Escape'), hits(), key('Escape')]);         // die zweite Taste gehört wieder dem Browser
        key('Enter'); emit('afterwards', descriptions());               // die geschlossene Liste gibt nichts her
        key('ArrowDown'); emit('opened', [hits(), marked()]);           // der Pfeil öffnet sie wieder, mit dem ersten Treffer
        key('ArrowDown'); key('Escape'); key('ArrowUp'); emit('reopened', marked());
        type(field, 'gibt es nicht'); key('ArrowDown'); key('Enter');
        emit('nothing', [hits(), marked(), descriptions()]);
        emit('letter', key('a'));
        type(field, ''); fire(field, 'blur');                            // die Liste bleibt noch, bis ein Klick auf einen Treffer angekommen wäre
        emit('left', [hits(), later(150), hits()]);""")

    assert out['left'] == [['Beratung', 'Schulung'], '', None]
    assert out['focused'] == [['Beratung', 'Schulung'], [], True, ['']]
    assert out['up'] == ['Schulung']
    assert out['closed'] == [True, None, False]
    assert out['afterwards'] == ['']
    assert out['opened'] == [['Beratung', 'Schulung'], ['Beratung']] and out['reopened'] == ['Schulung']
    assert out['nothing'] == [None, [], ['']]
    assert out['letter'] is False


@NO_NODE
def test_a_hit_names_unit_price_and_rate_as_the_mask_writes_them(world, tmp_path):
    add_articles(world, CONSULTING, ('Büste <Gips>', 'Stk.', 1234.5, 5.5), ('Spende', 'Stk.', 10, 0))
    out = run_page(tmp_path, page_of('invoice', world), 'invoice', SEARCH + """
        filterArticles('');
        emit('texts', dropdown.children.map(function (o) { return [o.querySelector('strong').textContent, o.querySelector('.article-option-meta').textContent]; }));
        fire(dropdown.children[1], 'mousedown');                        // mit der Maus gewählt
        emit('taken', [descriptions(), hits()]);""")

    assert out['texts'] == [['Beratung', 'Std. · 85,00 € · 19 %'], ['Büste <Gips>', 'Stk. · 1.234,50 € · 5,5 %'], ['Spende', 'Stk. · 10,00 € · 0 %']]
    assert out['taken'] == [['', 'Büste <Gips>'], None]


def test_the_chosen_hit_is_visible_on_the_white_sheet():
    """Das Blatt färbt alles darauf weiß (``.invoice-container *``, ``!important``): Die Farbe des Treffers braucht dasselbe Gewicht, steht danach und gilt auch für den Text darin."""
    css = stylesheet()
    rule = re.search(r'\.article-option\.article-option-active, \.article-option\.article-option-active \*\s*\{ background-color: #[0-9a-f]{6} !important; \}', css)
    assert rule and rule.start() > css.index('.invoice-container *')
    assert css.index('.article-option:hover') < rule.start()                                  # unter der Maus bleibt der vorgewählte Treffer erkennbar
    assert re.search(r'\.invoice-container \.warnColor\s*\{ color: #[0-9a-f]{6} !important; \}', css)       # ebenso die Hinweise auf dem Blatt


# ── 3. Datum von heute und Fälligkeit ────────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('zone, day', [('Europe/Berlin', '2027-01-01'), ('UTC', '2026-12-31'), ('Pacific/Kiritimati', '2027-01-01'), ('America/Los_Angeles', '2026-12-31')])
def test_a_new_document_carries_the_calendar_day_of_the_user(world, tmp_path, kind, zone, day):
    """Kurz nach Mitternacht ist der Tag in UTC noch der von gestern – am 1. Januar läge der Beleg im falschen Jahr."""
    dates = ['invoice_date', 'delivery_date'] if kind == 'invoice' else ['quote_date']
    out = run_page(tmp_path, page_of(kind, world), kind, f"emit('dates', {json.dumps(dates)}.map(function (id) {{ return $(id).value; }}));",
                   before=FAKE_NOW % 'RealDate.UTC(2026, 11, 31, 23, 30)', zone=zone)

    assert out['dates'] == [day] * len(dates)


@NO_NODE
def test_a_due_date_typed_by_hand_stays_and_the_term_follows_it(world, tmp_path):
    doc_id = document(world, invoiceDate='2026-06-07', deliveryDate='2026-06-07', dueDate='2026-06-21')
    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', """
        var due = $('payment_due_date'), term = $('payment_term_days'), date = $('invoice_date');
        var state = function () { return [date.value, term.value, due.value]; };
        var moveDate = function (day) { date.value = day; fire(date, 'change'); };
        emit('loaded', state());
        moveDate('2026-06-10'); emit('moved', state());                                     // ohne Eintrag von Hand: Rechnungsdatum + Zahlungsziel
        type(due, '2026-07-10'); emit('typed', [state(), $('payment_terms').value.match(/innerhalb von \\d+ Tagen/)[0]]);
        moveDate('2026-06-30'); emit('kept', state());                                      // die Fälligkeit bleibt, das Ziel folgt
        type(term, '7'); emit('term', state());                                             // wer ein Ziel einträgt, lässt wieder rechnen
        moveDate('2026-07-01'); emit('again', state());
        type(due, '2026-07-31'); type(due, ''); emit('cleared', state());                   // geleert bleibt sie leer, solange jemand tippt
        moveDate('2026-07-02'); emit('filled', state());""")

    assert out['loaded'] == ['2026-06-07', '14', '2026-06-21']
    assert out['moved'] == ['2026-06-10', '14', '2026-06-24']
    assert out['typed'] == [['2026-06-10', '30', '2026-07-10'], 'innerhalb von 30 Tagen']
    assert out['kept'] == ['2026-06-30', '10', '2026-07-10']
    assert out['term'] == ['2026-06-30', '7', '2026-07-07']
    assert out['again'] == ['2026-07-01', '7', '2026-07-08']
    assert out['cleared'] == ['2026-07-01', '30', '']
    assert out['filled'] == ['2026-07-02', '30', '2026-08-01']


@NO_NODE
def test_a_due_date_before_the_invoice_date_is_named_and_asked_about_but_never_adjusted(world, tmp_path):
    """Nichts wird still zurechtgerückt: Das Ziel ist dann negativ, der Zahlungshinweis sagt „sofort“. Das Feld steht bei den Zusatzdaten, die zugeklappt sind – die Maske
    sagt es darum unter dem Zahlungshinweis, fragt vor dem Speichern und klappt sie auf."""
    html = page_of('invoice', world, document(world, invoiceDate='2026-06-07', deliveryDate='2026-06-07', dueDate='2026-06-21'))
    assert html.count('<div id="xrechnung_fields" style="display: none;">') == 1             # das liest die Attrappe nicht
    out = run_page(tmp_path, html, 'invoice', """
        $('xrechnung_fields').style.display = 'none';
        var due = $('payment_due_date'), date = $('invoice_date'), box = $('payment_terms_hint'), yes = appConfirm;
        var hint = function () { return box.hidden ? null : box.textContent; }, fields = function () { return $('xrechnung_fields').style.display; };
        type(due, '2026-06-20'); emit('before', [hint(), fields()]);
        date.value = '2026-07-01'; fire(date, 'change');                                    // erst die Fälligkeit, dann ein späteres Rechnungsdatum
        emit('state', [$('payment_term_days').value, due.value, / sofort /.test($('payment_terms').value), hint(), fields()]);
        appConfirm = function (text) { asked.push(text); };                                 // „Abbrechen“
        emit('refused', press('saveInvoice()')); emit('open', fields());
        appConfirm = yes; emit('agreed', press('saveInvoice()')); emit('saved', [sent[0].body.dueDate, fields()]);
        type(due, ''); emit('cleared', hint()); type(due, '2026-06-30'); emit('again', hint());
        type(due, '2026-07-01'); emit('same', [hint(), press('saveInvoice()')[2]]);
        type($('payment_term_days'), '-3'); emit('negative', [due.value, hint(), press('saveInvoice()')[2]]);""")

    early, question = 'Die Fälligkeit liegt vor dem Rechnungsdatum.', 'Die Fälligkeit %s liegt vor dem Rechnungsdatum. Trotzdem speichern?'
    assert out['before'] == [None, 'none'] and out['state'] == ['-11', '2026-06-20', True, early, 'none']
    assert out['refused'] == ['', [], [question % '20.06.2026']] and out['open'] == 'block'
    assert out['agreed'] == ['', ['/invoice/save'], [question % '20.06.2026']] and out['saved'] == ['2026-06-20', 'block']
    assert out['cleared'] is None and out['again'] == early and out['same'] == [None, []]
    assert out['negative'] == ['2026-06-28', early, [question % '28.06.2026']]


# ── 4. Nach „Zurück“ im Browser: jede Eingabe in ihr Feld, und alles rechnet damit ──

@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_every_field_has_a_name_of_its_own_and_hidden_ones_have_none(world, tmp_path, kind):
    """Der Browser setzt frühere Eingaben nach dem Namen wieder ein, ohne einen nach der Reihenfolge – nach einer eingefügten Zeile landeten sie im falschen Feld."""
    doc_id = document(world, kind)
    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, """
        addFreeRow(); removeRow(rows()[0].querySelector('button')); addFreeRow();
        var named = [], unnamed = [], hidden = [], box = '.invoice-container ';
        document.querySelectorAll(box + 'input').concat(document.querySelectorAll(box + 'select'), document.querySelectorAll(box + 'textarea')).forEach(function (field) {
            var name = field.getAttribute('name');
            if (field.getAttribute('type') === 'hidden') hidden.push([field.id, name]); else if (name) named.push(name); else unnamed.push(field.id || field.className);
        });
        emit('names', named); emit('unnamed', unnamed); emit('hidden', hidden);
        emit('rows', rows().map(function (row) { return row.querySelector('.item-price').getAttribute('name'); }));""")

    assert len(out['names']) == len(set(out['names'])) and {'customer_select', f'{kind}_number', f'{kind}_date', 'tax_choice', 'show_tax', 'mixed_tax'} <= set(out['names'])
    assert out['unnamed'] == ['articleComboInput']                       # die Suche ist keine Angabe des Belegs
    assert out['hidden'] == [['tax_rate', None]]                         # ein verborgenes Feld füllt die Seite, nicht der Browser
    assert out['rows'] == ['row2_price', 'row3_price', 'row4_price']     # die Nummer der entfernten Zeile kommt nicht wieder


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_totals_and_address_follow_the_values_the_browser_puts_back(world, tmp_path, kind):
    doc_id = document(world, kind)
    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, """
        var shown = function () { return [$('sum_net').textContent, $('customer_address_display').textContent.split('\\n')[0], $('customer_number').value]; };
        emit('before', shown());
        rows()[0].querySelector('.item-price').value = '200'; $('customer_select').value = '4';           // so setzt der Browser sie ein: ohne Ereignis, nach den Skripten
        pageshow(); emit('after', shown());""")

    assert out['before'][0] == '150,50 €'
    assert out['after'][0].startswith('250,50') and out['after'][1:] != out['before'][1:]


@NO_NODE
def test_a_route_id_put_back_by_the_browser_stays(world, tmp_path):
    doc_id = document(world)
    out = run_page(tmp_path, page_of('invoice', world, doc_id), 'invoice', """
        $('buyer_route_id').value = '04011000-1234512345-35'; pageshow();
        emit('route', $('buyer_route_id').value);
        $('buyer_route_id').value = ''; pageshow(); emit('cleared', $('buyer_route_id').value);""")

    assert out['route'] == '04011000-1234512345-35' and out['cleared'] == ''


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_without_values_put_back_nothing_is_recalculated(world, tmp_path, kind):
    """Eine unveränderte Seite – oder eine, die der Browser samt Skript aufgehoben hat – bleibt, wie sie ist."""
    doc_id = document(world, kind)
    out = run_page(tmp_path, page_of(kind, world, doc_id), kind, """
        var calls = 0; docRefresh = function () { calls++; };
        pageshow(); emit('untouched', calls);
        type(rows()[0].querySelector('.item-price'), '7'); pageshow(); emit('changed', calls);""")

    assert (out['untouched'], out['changed']) == (0, 1)
