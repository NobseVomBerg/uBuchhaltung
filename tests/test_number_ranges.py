# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Nummernkreise: Keine versendete Nummer kommt zweimal, und das Formular der Stammdaten überschreibt nichts still.

* **Vergabe** (``Database.allocate_document_number``): Fehlt der Kreis des Jahres, zählt eine Vorlage ohne Jahreszahl im jüngsten Kreis weiter;
  sonst entsteht ein Kreis, der hinter der größten Nummer beginnt, die es zu seiner Vorlage schon gibt. Eine Nummer, unter der schon eine Rechnung
  versendet war, vergibt kein Kreis noch einmal – auch nicht, wenn die Rechnung gelöscht und der Zähler zurückgesetzt ist. Der Vorschlag der Maske
  (``peek_next_number``) ist in jedem Fall die Nummer, die das Speichern vergibt.
* **Formular** (``/masterdata/numberranges``): Der Zähler wird nur geschrieben, wenn der Nutzer ihn geändert hat und er noch so steht, wie die Seite
  ihn zeigte. Einen Kreis, den es schon gibt, meldet die Seite. Von mehreren Kreisen eines Jahres nennt sie den, aus dem die Nummern kommen.

Alle Namen und Nummern sind erfundene Testwerte.
"""
import datetime
import json
import os
import random
import re
from urllib.parse import parse_qs, urlsplit

import pytest

import server.handlers as handlers
import userctx
from db.numbering import NumberRangeError, NumberRangeExists
from server.pages_invoice import PageInvoice
from server.pages_masterdata import PageNumberRanges
from tests.document_helpers import write_file
from tests.dom_helpers import Dom
from tests.invoice_world import build_world, columns, force_status, make_payload, protocol, query_rows, run_sql, save, set_invoice_status

PAGE = '/masterdata/numberranges'
NO_YEAR = 'RE-{nnn}'


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    return build_world(tmp_db)


def save_new(w, kind, number, suggestion, day):
    """Ein neuer Beleg, wie die Maske ihn schickt. Returns ``(ID, Nummer)`` – die Nummer aus der Datenbank."""
    if kind == 'invoice':
        resp = save(make_payload(w, invoiceNumber=number, numberSuggestion=suggestion, invoiceDate=day, deliveryDate=day, dueDate=None,
                                 discountPercentage=None, discountDays=None))
        assert resp['success'] is True, resp
        document_id = resp['invoice_id']
        assert resp['invoice_number'] == columns(w.db, document_id)['InvoiceNumber']
    else:
        items = make_payload(w)['items']
        resp = json.loads(handlers.handle_quote_save(json.dumps({
            'quoteNumber': number, 'numberSuggestion': suggestion, 'quoteDate': day, 'customerId': w.cust, 'ownCompanyId': w.own, 'taxRate': 0.19,
            'items': items}).encode()))
        assert resp['success'] is True, resp
        document_id = resp['quote_id']
    return document_id, columns(w.db, document_id)['InvoiceNumber']


def new(w, kind='invoice', year=2026):
    """Ein neuer Beleg mit dem Vorschlag der Maske – und der Vorschlag ist die Nummer, die er bekommt."""
    proposal = w.db.peek_next_number(kind, year)[0]
    document_id, number = save_new(w, kind, proposal, proposal, f'{year}-06-07')
    assert number == proposal
    return document_id, number


def delete_sent(w, invoice_id):
    """Eine versendete Rechnung zurückholen und löschen."""
    force_status(w.db, invoice_id, 'sent')
    assert set_invoice_status(invoice_id, 'draft')[0] == 200
    assert handlers.handle_delete_invoice(w.db, invoice_id) == (303, '/invoice')


def ranges(db, kind='invoice'):
    """Die Kreise als ``(Jahr, Buchstabe, Zähler)``, jüngstes Jahr zuerst."""
    return [(r[2], r[3], r[5]) for r in db.fetch_number_ranges(kind)]


def range_id(db, kind='invoice'):
    return db.fetch_number_ranges(kind)[0][0]


# ── Vergabe: kein Kreis für das Jahr ─────────────────────────────────────────

@pytest.mark.parametrize('kind', ['invoice', 'quote'])
def test_a_template_without_a_year_goes_on_counting_after_new_year(world, kind):
    """Ein zweiter Kreis vergäbe dieselben Nummern noch einmal: RE-003 war versendet und ist gelöscht, die erste Rechnung im Januar heißt RE-007."""
    db = world.db
    db.insert_number_range(kind, 2026, 'R', number_format=NO_YEAR)
    ids = [new(world, kind)[0] for _ in range(6)]
    if kind == 'invoice':
        delete_sent(world, ids[2])
    else:
        db.delete_quote(ids[2])
    assert new(world, kind, 2027)[1] == 'RE-007'
    assert new(world, kind, 2026)[1] == 'RE-008'
    assert ranges(db, kind) == [(2026, 'R', 8)]


def test_every_other_way_to_a_new_invoice_goes_on_counting_too(world):
    """Umwandeln, Stornieren und Ersetzen vergeben ihre Nummer an derselben Stelle – hier im nächsten Jahr."""
    db = world.db
    next_year = datetime.date.today().year + 1
    db.insert_number_range('invoice', next_year - 1, 'R', number_format=NO_YEAR, current_number=6)
    quote_id = save_new(world, 'quote', 'ANG-1', None, f'{next_year}-01-05')[0]
    converted = db.convert_quote_to_invoice(quote_id, today=datetime.date(next_year, 1, 5))
    assert columns(db, converted)['InvoiceNumber'] == 'RE-007'
    force_status(db, converted, 'sent')
    cancelled = db.cancel_invoice(converted, f'{next_year}-01-06', 'anna', today=datetime.date(next_year, 1, 6))
    assert cancelled.ok, cancelled.message
    assert query_rows(db, 'SELECT InvoiceNumber FROM Invoices WHERE CancelsInvoiceId = ?', converted) == [{'InvoiceNumber': 'RE-008'}]
    replaced = db.create_replacement_draft(converted, 'anna', today=datetime.date(next_year, 1, 6))
    assert replaced.ok and replaced.invoice_number == 'RE-009'
    assert ranges(db) == [(next_year - 1, 'R', 9)]


def move_to_next_year(w):
    """Im Januar stellt der Nutzer den Kreis auf das neue Jahr um, statt einen neuen anzulegen."""
    row = w.db.get_number_range_by_id(range_id(w.db))
    form = {'id': [str(row[0])], 'type': ['invoice'], 'year': ['2027'], 'letter': ['R'], 'prefix': [''], 'number_format': [row[7]],
            'current_number': ['0'], 'loaded_number': [str(row[5])], 'description': ['']}
    assert handlers.handle_update_number_range(w.db, form) == (303, PAGE)


@pytest.mark.parametrize('deleted, expected', [
    pytest.param(2, '26R006', id='eine mittlere: 26R003 war versendet'),
    pytest.param(4, '26R006', id='die letzte: 26R005 war versendet')])
def test_a_late_invoice_of_the_old_year_starts_behind_every_number_that_was_sent(world, deleted, expected):
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    ids = [new(world)[0] for _ in range(5)]
    delete_sent(world, ids[deleted])
    move_to_next_year(world)
    assert new(world)[1] == expected
    assert ranges(db) == [(2027, 'R', 0), (2026, 'R', 6)]
    assert new(world, year=2027)[1] == '27R001'


def test_a_range_that_comes_back_fills_no_gap_below_a_number_that_was_sent(world):
    """26R004 war nie versendet, 26R005 schon – beide sind gelöscht: Weiter geht es hinter der 26R005, wie im alten Kreis."""
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    ids = [new(world)[0] for _ in range(5)]
    db.delete_draft_invoice(ids[3])
    delete_sent(world, ids[4])
    move_to_next_year(world)
    assert new(world)[1] == '26R006'


@pytest.mark.parametrize('kind', ['invoice', 'quote'])
def test_the_range_of_a_new_year_keeps_letter_suffix_and_template(world, kind):
    db = world.db
    db.insert_number_range(kind, 2026, 'F', '_X', 17, 'Firma', '{l}{yyyy}-{nn}{s}')
    assert [new(world, kind, 2027)[1] for _ in range(2)] == ['F2027-01_X', 'F2027-02_X']
    assert [tuple(r[1:]) for r in db.fetch_number_ranges(kind)] == [
        (kind, 2027, 'F', '_X', 2, '', '{l}{yyyy}-{nn}{s}'), (kind, 2026, 'F', '_X', 17, 'Firma', '{l}{yyyy}-{nn}{s}')]


def test_a_deleted_draft_that_was_never_sent_still_gives_the_last_number_back(world):
    """Wie im laufenden Kreis: Die Nummer kennt niemand, sie kommt wieder."""
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    ids = [new(world)[0] for _ in range(5)]
    for status in ('finalized', 'draft'):
        assert set_invoice_status(ids[4], status)[0] == 200                      # steht im Protokoll, war aber nie versendet
    db.delete_draft_invoice(ids[4])
    move_to_next_year(world)
    assert new(world)[1] == '26R005'


def test_a_deleted_range_comes_back_behind_its_numbers(world):
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    ids = [new(world)[0] for _ in range(4)]
    db.delete_draft_invoice(ids[1])
    db.delete_number_range(range_id(db))
    assert new(world)[1] == '26R005' and ranges(db) == [(2026, 'R', 5)]


def test_numbers_typed_by_hand_count_when_the_range_starts(world):
    db = world.db
    save_new(world, 'invoice', '26R017', None, '2026-03-04')                     # eine eigene Nummer legt keinen Kreis an
    assert ranges(db) == []
    assert new(world)[1] == '26R018' and ranges(db) == [(2026, 'R', 18)]


# ── Vergabe: eine versendete Nummer kommt nie wieder ─────────────────────────

@pytest.mark.parametrize('kind', ['invoice', 'quote'])
def test_a_number_that_was_sent_is_skipped_although_the_counter_was_set_back(world, kind):
    db = world.db
    db.insert_number_range('invoice', 2026, 'R', current_number=2)
    invoice_id, number = new(world)
    assert number == '26R003'
    delete_sent(world, invoice_id)
    if kind == 'invoice':
        db.update_number_range(range_id(db), 2026, 'R', current_number=1)
    else:
        db.insert_number_range('quote', 2026, 'R', current_number=1)             # Angebote mit demselben Buchstaben: Die Nummern teilen sich die Tabelle
    assert [new(world, kind)[1] for _ in range(2)] == ['26R002', '26R004']


def test_a_sent_invoice_that_is_simply_gone_keeps_its_number(world):
    """Über die SQL-Konsole gelöscht, ohne sie vorher zurückzuholen: Das Protokoll kennt den Versand."""
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    invoice_id = new(world)[0]
    assert set_invoice_status(invoice_id, 'sent')[0] == 200
    run_sql(db, 'DELETE FROM Invoices WHERE ID = ?', invoice_id)
    db.update_number_range(range_id(db), 2026, 'R', current_number=0)
    assert new(world)[1] == '26R002'


def test_a_corrected_invoice_counts_as_sent_too(world):
    """Eine Berichtigung gibt es nur an einer versendeten Rechnung."""
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    run_sql(db, "INSERT INTO InvoiceCorrections (InvoiceID, InvoiceNumber, Version, Action, Field) VALUES (77, '26R001', 2, 'correct', 'OrderNumber')")
    assert new(world)[1] == '26R002'


def test_a_number_with_blanks_from_an_old_stock_is_taken(world):
    """Auf dem Papier ist „ 26R001 “ die 26R001."""
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    first = new(world)[0]
    run_sql(db, "UPDATE Invoices SET InvoiceNumber = ' 26R001\u00a0' WHERE ID = ?", first)
    db.update_number_range(range_id(db), 2026, 'R', current_number=0)
    assert new(world)[1] == '26R002'


@pytest.mark.parametrize('deleted', [False, True], ids=['vorhanden', 'versendet und gelöscht'])
def test_a_number_typed_in_small_letters_is_the_same_number(world, deleted):
    """Neben einer „26r001“ vergibt der Kreis keine 26R001: Auf dem Papier wäre es dieselbe (wie bei den Belegen)."""
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    typed = save_new(world, 'invoice', '26r001', None, '2026-06-07')
    assert typed[1] == '26r001' and ranges(db) == [(2026, 'R', 0)]
    if deleted:
        delete_sent(world, typed[0])
    assert new(world)[1] == '26R002'


@pytest.mark.parametrize('template, letter, suffix, typed, expected', [
    ('{l}-{nnn}', 'Ä', '', 'ä-001', 'Ä-002'), ('{yy}{l}{nnn}', 'Ü', '', '26ü001', '26Ü002'), ('{s}-{nnn}', 'R', 'BÜRO', 'Büro-001', 'BÜRO-002'), ('{yy}{l}{nnn}{s}', 'R', '_Ö', '26r001_ö', '26R002_Ö')])
def test_the_spelling_does_not_count_for_umlauts_either(world, template, letter, suffix, typed, expected):
    db = world.db
    db.insert_number_range('invoice', 2026, letter, suffix, 0, '', template)
    save_new(world, 'invoice', typed, None, '2026-06-07')
    assert new(world)[1] == expected


def test_a_draft_whose_sending_only_the_folder_knows_leaves_its_number_in_the_protocol(world):
    """Ein Bestand aus 2.1.2 kennt keinen Statuswechsel, nur die Datei in „Fassungen“: Beim Löschen kommt die Zeile nach – sonst wäre die Nummer spurlos."""
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    invoice_id, number = new(world)
    write_file(os.path.join(userctx.DATA_ROOT, 'invoices', '2026', 'Fassungen', str(invoice_id), 'alt.pdf'))
    assert handlers.handle_delete_invoice(db, invoice_id) == (303, '/invoice')
    assert [(r['InvoiceNumber'], r['Field'], r['OldValue'], r['NewValue']) for r in protocol(db, invoice_id)] == [(number, 'Status', 'sent', 'draft')]
    db.update_number_range(range_id(db), 2026, 'R', current_number=0)
    assert new(world)[1] == '26R002'


def test_a_number_typed_by_the_user_stays_his_decision(world):
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    invoice_id, number = new(world)
    delete_sent(world, invoice_id)
    assert save_new(world, 'invoice', number, db.peek_next_number('invoice', 2026)[0], '2026-06-07')[1] == number


@pytest.mark.parametrize('seed', range(6))
def test_whatever_happens_to_ranges_and_invoices_no_sent_number_comes_again(world, seed):
    """Zufällige Folgen aus Anlegen, Versenden, Zurückholen, Löschen und Umbauen der Kreise: Der Vorschlag ist immer die vergebene Nummer (``new``), und keine
    versendete kommt wieder."""
    db, rng, sent = world.db, random.Random(seed), set()
    templates = ['{yy}{l}{nnn}{s}', NO_YEAR, '{yyyy}-{n}', '{l}{nn}{s}']
    for _ in range(60):
        kind, year = rng.choice(['invoice', 'invoice', 'quote']), rng.choice([2025, 2026, 2027])
        rows = db.fetch_number_ranges(kind)
        invoices = query_rows(db, "SELECT ID, InvoiceNumber FROM Invoices WHERE DocumentType IS NOT 'quote'")
        step = rng.randrange(9)
        if step <= 3:
            number = new(world, kind, year)[1]
            assert number not in sent, (number, sorted(sent))
        elif step <= 5 and invoices:
            chosen = rng.choice(invoices)
            sent.add(chosen['InvoiceNumber'])
            delete_sent(world, chosen['ID'])
        elif step == 6 and rows:
            db.delete_number_range(rng.choice(rows)[0])
        else:
            letter, suffix, count, fmt = rng.choice('RA'), rng.choice(['', '_X']), rng.randrange(4), rng.choice(templates)
            try:
                if step == 7 and rows:
                    db.update_number_range(rng.choice(rows)[0], year, letter, suffix, count, '', fmt)
                else:
                    db.insert_number_range(kind, year, letter, suffix, count, '', fmt)
            except NumberRangeExists:
                pass


# ── der Vorschlag der Maske ──────────────────────────────────────────────────

def shown_number(db):
    """Das Feld „Rechnungs-Nr.“ und der mitgeschickte Vorschlag einer neuen Rechnung."""
    dom = Dom(PageInvoice(db, {}, None))
    return dom.one('input', id='invoice_number')['value'], dom.one('input', id='number_suggestion')['value']


def test_the_mask_shows_the_number_the_save_hands_out_without_a_range_for_the_year(world):
    db, year = world.db, datetime.date.today().year
    short = str(year)[2:]
    assert shown_number(db) == (f'{short}R001',) * 2 and ranges(db) == []        # ohne jeden Kreis: Ansehen legt keinen an
    db.insert_number_range('invoice', year - 1, 'F', current_number=17)
    assert shown_number(db) == (f'{short}F001',) * 2
    assert new(world, year=year)[1] == f'{short}F001'
    assert ranges(db) == [(year, 'F', 1), (year - 1, 'F', 17)]


HINT = 'Der Nummernkreis liefert keine Nummer'


@pytest.mark.parametrize('years_ago', [0, 1])
def test_the_mask_says_when_the_range_gives_no_number(world, years_ago):
    db, year = world.db, datetime.date.today().year - years_ago
    db.insert_number_range('invoice', year, 'R')
    assert HINT not in PageInvoice(db, {}, None)
    run_sql(db, "UPDATE NumberRanges SET NumberFormat = '{yy}{l}'")
    assert shown_number(db) == ('', '') and HINT in PageInvoice(db, {}, None)


# ── sehr große Nummern ───────────────────────────────────────────────────────

@pytest.mark.parametrize('digits', ['1000000000', str(2 ** 63 - 1), '9' * 20, '9' * 5000], ids=len)
def test_a_huge_own_number_is_saved_but_does_not_move_the_counter(world, digits):
    """Größer als im Formular der Kreise erlaubt, gilt eine laufende Nummer als Text – sonst scheitert danach jede Rechnung des Jahres."""
    db = world.db
    db.insert_number_range('invoice', 2026, 'R', current_number=5)
    invoice_id, number = save_new(world, 'invoice', f'26R{digits}', None, '2026-06-07')
    assert number == f'26R{digits}' and ranges(db) == [(2026, 'R', 5)]
    db.delete_draft_invoice(invoice_id)
    assert ranges(db) == [(2026, 'R', 5)] and new(world)[1] == '26R006'
    save_new(world, 'invoice', '26R999999999', None, '2026-06-07')                # die größte, die zählt
    assert ranges(db) == [(2026, 'R', 999999999)]


@pytest.mark.parametrize('kind', ['invoice', 'quote'])
def test_the_greatest_number_that_counts_leaves_the_range_of_its_year_a_beginning(world, kind):
    """Ohne Kreis stünde der neue sonst schon am Ende – und auf der Seite gäbe es keinen, den man berichtigen kann."""
    db = world.db
    db.insert_number_range(kind, 2026, 'R')
    for number in ('27R999999999', '27R004'):
        save_new(world, kind, number, None, '2027-01-05')
    assert new(world, kind, 2027)[1] == '27R005' and ranges(db, kind) == [(2027, 'R', 5), (2026, 'R', 0)]


@pytest.mark.parametrize('stored', ['999999999', str(2 ** 63 - 1), '9.3e18', '5.5', "'abc'"])
@pytest.mark.parametrize('kind, noun', [('invoice', 'Rechnungsnummer'), ('quote', 'Angebotsnummer')])
def test_a_counter_at_its_end_is_named_and_can_be_repaired(world, kind, noun, stored):
    db = world.db
    db.insert_number_range(kind, 2026, 'R')
    run_sql(db, f'UPDATE NumberRanges SET CurrentNumber = {stored}')
    assert db.peek_next_number(kind, 2026)[0] is None
    with db.transaction() as tx, pytest.raises(NumberRangeError, match=f'keine {noun}.*Zählerstand'):
        db.allocate_document_number(tx.conn, kind, '2026-06-07')
    form = {'id': [str(range_id(db, kind))], 'type': [kind], 'year': ['2026'], 'letter': ['R'], 'prefix': [''], 'number_format': ['{yy}{l}{nnn}{s}'],
            'current_number': ['5'], 'loaded_number': [Dom(PageNumberRanges(db, range_id(db, kind))).one('input', name='loaded_number')['value']]}
    assert handlers.handle_update_number_range(db, form) == (303, PAGE)
    assert new(world, kind)[1] == '26R006'


@pytest.mark.parametrize('stored', ['9.3e18', '5.5', "'abc'"])
def test_the_page_shows_a_receipt_range_whose_counter_is_no_whole_number(world, stored):
    db = world.db
    db.insert_number_range('receipt_company', 2026, 'B')
    run_sql(db, f'UPDATE NumberRanges SET CurrentNumber = {stored}')
    assert overview(db)[0] == {(2026, 'B'): '–'} and 'Nummernkreis bearbeiten' in PageNumberRanges(db, range_id(db, 'receipt_company'))
    assert db.peek_next_number('receipt_company', 2026) == (None, range_id(db, 'receipt_company'))
    assert take_receipts(db, 1) == ['']                                           # der Beleg hat dann keine Nummer, der Upload sagt es dazu


# ── das Formular: der Zähler ─────────────────────────────────────────────────

def form_of(db, rid, **changes):
    """Das Formular „Nummernkreis bearbeiten“, wie die Seite es zeigt – mit den Änderungen des Nutzers."""
    dom = Dom(PageNumberRanges(db, rid))
    fields = {a['name']: [a.get('value', '')] for a in dom.all('input') if a.get('name') and a['name'] != 'csrf_token'}
    return {**fields, **{name: [value] for name, value in changes.items()}}


def take_receipts(db, count):
    with db.transaction() as tx:
        return [db.take_receipt_number(tx.conn, '2026-05-01') for _ in range(count)]


def error_of(location):
    parts = urlsplit(location)
    return parts.path, {key: value[0] for key, value in parse_qs(parts.query).items()}


def test_an_older_form_does_not_set_the_counter_back(world):
    """Der Kreis steht in einem Fenster offen, im zweiten entstehen drei Belege – dann speichert das erste nur eine neue Beschreibung."""
    db = world.db
    db.insert_number_range('receipt_company', 2026, 'B', current_number=10)
    rid = range_id(db, 'receipt_company')
    form = form_of(db, rid, description='Belege Firma')
    assert take_receipts(db, 3) == ['26B011', '26B012', '26B013']
    assert handlers.handle_update_number_range(db, form) == (303, PAGE)
    row = db.get_number_range_by_id(rid)
    assert (row[5], row[6]) == (13, 'Belege Firma') and take_receipts(db, 1) == ['26B014']


def test_a_counter_the_user_changed_is_written(world):
    db = world.db
    db.insert_number_range('receipt_company', 2026, 'B', current_number=10)
    rid = range_id(db, 'receipt_company')
    for typed, expected in (('20', 20), ('3', 3), ('0', 0), ('007', 7)):
        assert handlers.handle_update_number_range(db, form_of(db, rid, current_number=typed)) == (303, PAGE)
        assert ranges(db, 'receipt_company') == [(2026, 'B', expected)]


def test_an_emptied_counter_is_no_zero(world):
    """Null setzte den Zähler still zurück, und die Belege bekämen ihre Nummern noch einmal."""
    db = world.db
    db.insert_number_range('receipt_company', 2026, 'B', current_number=10)
    rid = range_id(db, 'receipt_company')
    form = form_of(db, rid, current_number=' ')
    del_form = {name: value for name, value in form.items() if name != 'current_number'}
    for sent in (form, del_form):
        code, location = handlers.handle_update_number_range(db, sent)
        assert (code, *error_of(location)) == (303, f'{PAGE}/edit', {'id': str(rid), 'err': 'Bitte einen gültigen Zählerstand angeben.'})
        assert ranges(db, 'receipt_company') == [(2026, 'B', 10)]


def test_a_changed_counter_on_an_older_form_is_refused_and_the_page_shows_the_new_one(world):
    db = world.db
    db.insert_number_range('receipt_company', 2026, 'B', current_number=10)
    rid = range_id(db, 'receipt_company')
    form = form_of(db, rid, current_number='11', description='neu')
    take_receipts(db, 3)
    before = db.get_number_range_by_id(rid)
    code, location = handlers.handle_update_number_range(db, form)
    path, query = error_of(location)
    assert (code, path, query['id']) == (303, f'{PAGE}/edit', str(rid))
    assert query['err'] == 'Der Zählerstand hat sich inzwischen geändert (jetzt 13). Bitte die Seite neu laden – nichts wurde gespeichert.'
    assert db.get_number_range_by_id(rid) == before
    assert Dom(PageNumberRanges(db, rid)).one('input', name='current_number')['value'] == '13'


def test_a_range_deleted_in_another_window_is_reported(world):
    db = world.db
    db.insert_number_range('invoice', 2026, 'R', current_number=10)
    form = form_of(db, range_id(db), description='neu')
    db.delete_number_range(range_id(db))
    code, location = handlers.handle_update_number_range(db, form)
    assert (code, *error_of(location)) == (303, PAGE, {'err': 'Diesen Nummernkreis gibt es nicht mehr. Es ist nichts gespeichert.'})
    assert db.fetch_number_ranges() == []


def test_a_form_without_the_loaded_counter_writes_what_it_says(world):
    db = world.db
    db.insert_number_range('invoice', 2026, 'R', current_number=10)
    form = form_of(db, range_id(db), current_number='4')
    del form['loaded_number']
    assert handlers.handle_update_number_range(db, form) == (303, PAGE) and ranges(db) == [(2026, 'R', 4)]


# ── das Formular: ein Kreis, den es schon gibt ───────────────────────────────

def add_form(**changes):
    form = {'type': 'invoice', 'year': '2026', 'letter': 'R', 'prefix': '', 'number_format': '{yy}{l}{nnn}{s}', 'current_number': '0', 'description': ''}
    return {name: [value] for name, value in {**form, **changes}.items()}


EXISTS = 'Diesen Nummernkreis gibt es schon (2026, Buchstabe R). Es ist nichts gespeichert.'


def test_a_range_that_exists_is_reported_and_opened(world):
    db = world.db
    assert handlers.handle_add_number_range(db, add_form(current_number='7')) == (303, PAGE)
    before = db.fetch_number_ranges()
    code, location = handlers.handle_add_number_range(db, add_form(letter='r', number_format=NO_YEAR, current_number='100'))
    assert (code, *error_of(location)) == (303, f'{PAGE}/edit', {'id': str(before[0][0]), 'err': EXISTS})
    assert db.fetch_number_ranges() == before


def test_changing_a_range_into_one_that_exists_is_reported(world):
    db = world.db
    for letter, suffix in (('R', '_A'), ('S', '')):
        handlers.handle_add_number_range(db, add_form(letter=letter, prefix=suffix))
    before = db.fetch_number_ranges()
    rid = next(r[0] for r in before if r[3] == 'S')
    code, location = handlers.handle_update_number_range(db, form_of(db, rid, letter='R', prefix='_a', description='umbenannt'))
    path, query = error_of(location)
    assert (code, path, query['id']) == (303, f'{PAGE}/edit', str(rid))
    assert query['err'] == EXISTS.replace('R)', 'R, Suffix _A)') and db.fetch_number_ranges() == before


def test_the_database_layer_raises_instead_of_printing(tmp_db, capsys):
    tmp_db.insert_number_range('invoice', 2026, 'R', current_number=7)
    tmp_db.insert_number_range('invoice', 2026, 'S')
    first, second = (r[0] for r in tmp_db.fetch_number_ranges('invoice'))
    with pytest.raises(NumberRangeExists) as added:
        tmp_db.insert_number_range('invoice', 2026, 'R')
    with pytest.raises(NumberRangeExists) as changed:
        tmp_db.update_number_range(second, 2026, 'R')
    assert added.value.range_id == changed.value.range_id == first and capsys.readouterr().out == ''
    assert ranges(tmp_db) == [(2026, 'R', 7), (2026, 'S', 0)]


# ── die Übersicht ────────────────────────────────────────────────────────────

def overview(db):
    """Die Tabellen der Seite als Text: ``{(Jahr, Buchstabe): Nächste Nr.}``, dazu die Hinweiszeilen."""
    html = PageNumberRanges(db).split('gridLeftCol')[1]
    rows = {}
    for cells in (re.findall(r'<td[^>]*>(.*?)</td>', row, re.S) for row in re.findall(r'<tr>(.*?)</tr>', html, re.S)):
        if cells:
            plain = [re.sub(r'<[^>]+>', '', cell) for cell in cells]
            rows[(int(plain[1]), plain[2] + plain[3])] = plain[6]
    return rows, [re.sub(r'<[^>]+>', '', p) for p in re.findall(r'<p class="hint">(.*?)</p>', html, re.S)]


def test_the_page_names_the_range_the_numbers_come_from(world):
    db = world.db
    db.insert_number_range('invoice', 2026, 'R', current_number=5)
    db.insert_number_range('invoice', 2025, 'R', current_number=9)
    assert overview(db) == ({(2026, 'R'): '26R006', (2025, 'R'): '25R010'}, [])
    db.insert_number_range('invoice', 2026, 'G', description='Gutschriften')
    assert overview(db) == (
        {(2026, 'G'): '26G001', (2026, 'R'): 'keine neuen Nummern', (2025, 'R'): '25R010'},
        ['Für 2026 gibt es mehrere Kreise: Neue Nummern kommen aus dem Kreis „G“.'])
    assert new(world)[1] == '26G001'
    in_use, resting = (PageNumberRanges(db, r[0]) for r in db.fetch_number_ranges('invoice')[:2])
    assert 'Nächste Nummer wird sein: <strong>26G002</strong>' in in_use and 'keine neuen Nummern.' not in in_use
    assert 'Aus diesem Kreis kommen keine neuen Nummern.' in resting and 'Nächste Nummer wird sein' not in resting


def test_the_page_tells_apart_ranges_that_differ_by_their_suffix(world):
    db = world.db
    db.insert_number_range('quote', 2026, 'A', prefix='_X')
    db.insert_number_range('quote', 2026, 'A', prefix='_B')
    assert overview(db) == ({(2026, 'A_B'): '26A001_B', (2026, 'A_X'): 'keine neuen Nummern'},
                            ['Für 2026 gibt es mehrere Kreise: Neue Nummern kommen aus dem Kreis „A_B“.'])
    assert new(world, 'quote')[1] == '26A001_B'


def test_the_page_says_that_a_receipt_stays_in_its_series(world):
    """Neue Belege nummeriert nur einer der Kreise; ein Beleg, der das Jahr wechselt, bekommt seine Nummer trotzdem aus seinem."""
    db = world.db
    for year, letter, count in ((2025, 'C', 0), (2026, 'B', 0), (2026, 'C', 0)):
        db.insert_number_range('receipt_company', year, letter, current_number=count)
    assert overview(db) == (
        {(2026, 'B'): '26B001', (2026, 'C'): 'keine neuen Belege', (2025, 'C'): '25C001'},
        ['Für 2026 gibt es mehrere Kreise: Neue Belege bekommen ihre Nummer aus dem Kreis „B“. Wechselt ein Beleg das Jahr, bleibt er in seiner Reihe.'])
    resting = next(r[0] for r in db.fetch_number_ranges('receipt_company') if (r[2], r[3]) == (2026, 'C'))
    assert 'Neue Belege bekommen ihre Nummer nicht aus diesem Kreis.' in PageNumberRanges(db, resting)
    db.insert_receipt('25C001', '2025-05-01', 'Quittung.pdf', '', '')
    (receipt_id,) = query_rows(db, 'SELECT ID FROM Documents')[0].values()
    db.update_number_range(next(r[0] for r in db.fetch_number_ranges('receipt_company') if r[2] == 2025), 2025, 'C', current_number=1)
    assert db.update_receipt(receipt_id, '25C001', '2026-05-01', 'Quittung.pdf', '').number == '26C001'
    assert take_receipts(db, 1) == ['26B001']


def test_several_ranges_for_receipts_of_categories_are_no_matter_of_which_one_counts(world):
    """Aus ihnen vergibt die App keine Nummern: Je Kategorie darf es einen geben, ohne Hinweis."""
    db = world.db
    for letter in 'KT':
        db.insert_number_range('receipt_category', 2026, letter)
    assert overview(db) == ({(2026, 'K'): '26K001', (2026, 'T'): '26T001'}, [])


def test_the_page_shows_the_number_that_really_comes_next(world):
    """Eine schon belegte Nummer wird übersprungen – auch in der Übersicht und im Formular; liefert der Kreis keine, steht dort ein Strich."""
    db = world.db
    db.insert_number_range('invoice', 2026, 'R')
    new(world), new(world)
    db.update_number_range(range_id(db), 2026, 'R', current_number=0)
    assert overview(db)[0] == {(2026, 'R'): '26R003'}
    assert 'Nächste Nummer wird sein: <strong>26R003</strong>' in PageNumberRanges(db, range_id(db))
    run_sql(db, "UPDATE NumberRanges SET NumberFormat = '{yy}{l}'")
    assert overview(db)[0] == {(2026, 'R'): '–'}
    assert 'Nächste Nummer wird sein' not in PageNumberRanges(db, range_id(db))
