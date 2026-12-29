# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der geplante Leistungszeitraum eines Angebots: ``Invoices.DeliveryDate`` (Beginn bzw. Leistungsdatum) und ``Invoices.ServiceDateEnd`` (Ende) – beide freiwillig.

* **Speichern** (``handlers.handle_quote_save``): Fehlt ein Wert oder ist er leer, steht NULL da. Sonst gilt für den Beginn nur ein Kalendertag (``DELIVERY_DATE_INVALID``) und
  für das Ende dieselbe Prüfung wie bei der Rechnung (``normalize_service_end``): Ein Ende am Beginn wird NULL; ein Ende vor dem Beginn, ein Ende, das kein Datum ist, und ein Ende ohne Beginn lehnen
  ab (400), bevor etwas geschrieben oder eine Nummer vergeben ist. Aktualisieren ändert und leert beide.
* **Die Maske** hat die Felder „Leistung:“ und „bis:“ unter „gültig bis“, vorbelegt aus dem gespeicherten Angebot und nie gesperrt (wie „gültig bis“); ihr Skript schickt beide Schlüssel (leer: ``null``)
  und lässt ein Ende ohne Beginn oder vor dem Beginn nicht ab (das echte Skript der Seite, in Node); ein Ende am Beginn schickt es wie die Rechnungsmaske, der Server macht daraus NULL.
* **Das PDF** nennt den Zeitraum wie das Rechnungs-PDF in zwei Zeilen („Leistungszeitraum:“ mit dem Beginn, darunter „bis“ mit dem Ende), ein einzelnes Datum als „Leistungsdatum:“, sonst nichts.
* **Angebot → Rechnung** (``convert_quote_to_invoice``): Trägt das Angebot einen Beginn, übernimmt die Rechnung Beginn und Ende; sonst bleibt das Rechnungsdatum, ohne Ende. Ein gespeichertes Ende
  ohne gültigen Beginn wird nicht übernommen.
* **Sonst nichts:** Die Datenbank-Abfrage des DATEV-Exports liest die Daten nur bei Rechnungen.

Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import contextlib
import datetime
import io
import json
import sqlite3

import pdfplumber
import pytest

import server.handlers as handlers
import userctx
from db.invoices import SERVICE_PERIOD_MESSAGE, SERVICE_PERIOD_START_MESSAGE
from export import pdf_document
from export.pdf_quote import generate_quote_pdf
from server.pages import script_json
from server.pages_quote import PageQuote
from tests.document_helpers import add_contacts, add_document, set_column
from tests.dom_helpers import assert_same_structure, data_line, Dom
from tests.invoice_world import build_world, columns, snapshot
from tests.test_invoice_save_due_date import MISSING, UNUSABLE_DAYS
from tests.test_mixed_tax_mask import NO_NODE, run_mask, sent_payload
from tests.test_pdf_header_block import header_rows
from tests.test_quote_save_fields import make_quote, quote_form, send

USER = 'anna'
START, END = '2026-08-03', '2026-08-28'                  # der geplante Zeitraum
DAY = datetime.date(2026, 6, 9)                          # der Tag der Umwandlung (``today=``)
NOTHING = ('null', None, 'null', None)                   # ``stored`` eines Angebots ohne Zeitraum
DELIVERY_DATE_MESSAGE = 'Bitte ein gültiges Leistungsdatum angeben.'
DELIVERY_TITLE = 'Geplantes Datum der Leistung bzw. Beginn des Leistungszeitraums – leer, wenn noch offen'
END_TITLE = 'Ende des Leistungszeitraums – leer, wenn die Leistung an einem Tag erbracht wird'
#: Ein leerer Beginn: nichts, ``null``, ``''`` und Text nur aus Leerraum – alles ist „kein Beginn“ und steht als NULL da
EMPTY_START = [MISSING, None, '', '  ', ' \t\n ', '\u00a0']


@pytest.fixture
def world(tmp_db, monkeypatch, tmp_path):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    monkeypatch.chdir(tmp_path)
    userctx.set_user(USER)
    world = build_world(tmp_db)
    tmp_db.insert_number_range('quote', 2026, 'A', current_number=0)
    tmp_db.insert_number_range('invoice', 2026, 'R', current_number=0)
    return world


@pytest.fixture
def two_quotes(world):
    """Zwei Angebote (die IDs 1 und 2): Wer das falsche trifft, fällt auf."""
    return make_quote(world, '26A101'), make_quote(world, '26A102')


def stored(db, quote_id):
    """``(typeof, Wert)`` von Leistungsdatum und Ende des Zeitraums, flach – direkt per SQL gelesen."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT typeof(DeliveryDate), DeliveryDate, typeof(ServiceDateEnd), ServiceDateEnd FROM Invoices WHERE ID = ?', (quote_id,)).fetchone()


def resend(world, quote_id, **over):
    """Dasselbe Angebot noch einmal speichern, wie es die Maske beim Bearbeiten tut (eigene Nummer, kein Vorschlag)."""
    number = columns(world.db, quote_id)['InvoiceNumber']
    return send(quote_form(world, quoteId=quote_id, quoteNumber=number, numberSuggestion=None, **over))


# ── Speichern ─────────────────────────────────────────────────────────────────

def test_a_quote_saved_without_the_fields_keeps_both_columns_null(world):
    answer, status = send(quote_form(world))

    assert status == 200 and answer['success'] is True
    assert stored(world.db, answer['quote_id']) == NOTHING


def test_a_start_alone_is_stored_as_the_planned_service_date(world):
    answer, status = send(quote_form(world, deliveryDate=START))

    assert status == 200 and answer['success'] is True
    assert stored(world.db, answer['quote_id']) == ('text', START, 'null', None)


def test_a_start_and_an_end_are_stored_as_the_planned_period(world):
    answer, status = send(quote_form(world, deliveryDate=START, serviceDateEnd=END))

    assert status == 200 and answer['success'] is True
    assert stored(world.db, answer['quote_id']) == ('text', START, 'text', END)


def test_an_end_on_the_start_day_is_no_period_and_stored_as_null_like_for_an_invoice(world):
    answer, status = send(quote_form(world, deliveryDate=START, serviceDateEnd=START))

    assert status == 200 and answer['success'] is True
    assert stored(world.db, answer['quote_id']) == ('text', START, 'null', None)


@pytest.mark.parametrize('empty', EMPTY_START, ids=repr)
def test_an_empty_start_is_stored_as_null(world, empty):
    answer, status = send(quote_form(world, deliveryDate=empty))

    assert status == 200 and answer['success'] is True
    assert stored(world.db, answer['quote_id']) == NOTHING


@pytest.mark.parametrize('empty', [MISSING, None, ''], ids=repr)
def test_an_empty_end_is_stored_as_null(world, empty):
    answer, status = send(quote_form(world, deliveryDate=START, serviceDateEnd=empty))

    assert status == 200 and answer['success'] is True
    assert stored(world.db, answer['quote_id']) == ('text', START, 'null', None)


def test_an_end_before_the_start_is_refused_and_nothing_is_written(world, two_quotes):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, deliveryDate=END, serviceDateEnd=START))

    assert (answer, status) == ({'success': False, 'error': SERVICE_PERIOD_MESSAGE}, 400)
    assert snapshot(world.db) == before                       # kein Angebot angelegt, der Zähler des Kreises steht, wo er stand


@pytest.mark.parametrize('start', [MISSING, None, '', '  '], ids=repr)
def test_an_end_without_a_start_is_refused_and_nothing_is_written(world, two_quotes, start):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, deliveryDate=start, serviceDateEnd=END))

    assert (answer, status) == ({'success': False, 'error': SERVICE_PERIOD_START_MESSAGE}, 400)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('day', UNUSABLE_DAYS, ids=repr)
def test_a_start_that_is_no_calendar_day_is_refused_and_nothing_is_written(world, two_quotes, day):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, deliveryDate=day))

    assert (answer, status) == ({'success': False, 'error': DELIVERY_DATE_MESSAGE}, 400)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('end', ['abc', '2026-02-30', '28.08.2026', '2026-8-28', ' 2026-08-28', '2026-08-28T00:00', 20260828, True, ['2026-08-28']], ids=repr)
def test_an_end_that_is_no_date_is_refused_and_nothing_is_written(world, two_quotes, end):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, deliveryDate=START, serviceDateEnd=end))

    assert (answer, status) == ({'success': False, 'error': SERVICE_PERIOD_MESSAGE}, 400)
    assert snapshot(world.db) == before


def test_the_start_is_checked_before_the_end(world):
    answer, status = send(quote_form(world, deliveryDate='übermorgen', serviceDateEnd='abc'))

    assert (answer, status) == ({'success': False, 'error': DELIVERY_DATE_MESSAGE}, 400)


def test_the_presence_check_of_the_quote_runs_before_the_form_of_the_period(world, two_quotes):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, quoteDate=MISSING, deliveryDate='übermorgen', serviceDateEnd=END))

    assert (answer, status) == ({'success': False, 'error': 'Pflichtfelder fehlen'}, 200)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('over', [{'deliveryDate': 'GEHEIMER-WERT-4711'}, {'deliveryDate': START, 'serviceDateEnd': 'GEHEIMER-WERT-4711'}], ids=['Beginn', 'Ende'])
def test_the_sentences_never_name_the_value_of_the_request(world, over):
    answer, _status = send(quote_form(world, **over))

    assert answer['success'] is False and 'GEHEIMER-WERT' not in answer['error']


def test_a_refused_save_does_not_use_up_the_number_and_the_next_one_gets_it(world):
    assert send(quote_form(world, deliveryDate=END, serviceDateEnd=START))[1] == 400

    answer, status = send(quote_form(world, deliveryDate=START, serviceDateEnd=END))

    assert status == 200 and answer['success'] is True
    assert columns(world.db, answer['quote_id'])['InvoiceNumber'] == '26A001'


def test_saving_again_changes_both_fields(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)

    answer, status = resend(world, quote_id, deliveryDate='2026-09-01', serviceDateEnd='2026-09-30')

    assert (answer, status) == ({'success': True, 'quote_id': quote_id}, 200)
    assert stored(world.db, quote_id) == ('text', '2026-09-01', 'text', '2026-09-30')


def test_saving_again_without_an_end_clears_the_end_and_keeps_the_start(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)

    resend(world, quote_id, deliveryDate=START, serviceDateEnd=None)

    assert stored(world.db, quote_id) == ('text', START, 'null', None)


@pytest.mark.parametrize('empty', [None, '', MISSING], ids=repr)
def test_saving_again_with_empty_fields_clears_both(world, empty):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)
    assert stored(world.db, quote_id) == ('text', START, 'text', END)

    answer, status = resend(world, quote_id, deliveryDate=empty, serviceDateEnd=empty)

    assert (answer, status) == ({'success': True, 'quote_id': quote_id}, 200)
    assert stored(world.db, quote_id) == NOTHING


@pytest.mark.parametrize('over, sentence', [
    ({'deliveryDate': 'übermorgen'}, DELIVERY_DATE_MESSAGE),
    ({'deliveryDate': END, 'serviceDateEnd': START}, SERVICE_PERIOD_MESSAGE),
    ({'deliveryDate': None, 'serviceDateEnd': END}, SERVICE_PERIOD_START_MESSAGE),
], ids=['Beginn-kein-Tag', 'Ende-vor-Beginn', 'Ende-ohne-Beginn'])
def test_a_refused_update_leaves_the_quote_as_it_is(world, over, sentence):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)
    before = snapshot(world.db)

    answer, status = resend(world, quote_id, introText='neu', **over)

    assert (answer, status) == ({'success': False, 'error': sentence}, 400)
    assert snapshot(world.db) == before
    assert stored(world.db, quote_id) == ('text', START, 'text', END)


def test_insert_invoice_writes_both_keys_for_a_quote(tmp_db):
    own, customer = add_contacts(tmp_db)

    quote_id = add_document(tmp_db, '26A001', 'quote', own, customer, delivery_date=START, service_date_end=END)

    assert stored(tmp_db, quote_id) == ('text', START, 'text', END)
    plain = add_document(tmp_db, '26A002', 'quote', own, customer, delivery_date=None)
    assert stored(tmp_db, plain) == NOTHING


# ── Die Maske ─────────────────────────────────────────────────────────────────

def test_the_form_has_both_fields_under_valid_until_and_empty_for_a_new_quote(world):
    html = PageQuote(world.db, {}, None)

    dom = Dom(html)
    for field in ('delivery_date', 'service_date_end'):
        attributes = dom.one('input', id=field)
        assert attributes['type'] == 'date' and attributes.get('value', '') == '' and 'disabled' not in attributes
    assert html.index('id="valid_until"') < html.index('id="delivery_date"') < html.index('id="service_date_end"') < html.index('id="quote_number"')
    assert dom.one('td', title=DELIVERY_TITLE) == {'title': DELIVERY_TITLE} and dom.one('td', title=END_TITLE) == {'title': END_TITLE}
    assert 'Leistung:</td>' in html and 'bis:</td>' in html


def test_the_form_shows_the_stored_period(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)

    dom = Dom(PageQuote(world.db, {}, quote_id))

    assert dom.one('input', id='delivery_date')['value'] == START and dom.one('input', id='service_date_end')['value'] == END


def test_a_quote_without_a_period_shows_both_fields_empty(world):
    quote_id = make_quote(world, '26A101')

    dom = Dom(PageQuote(world.db, {}, quote_id))

    assert dom.one('input', id='delivery_date').get('value', '') == '' and dom.one('input', id='service_date_end').get('value', '') == ''


@pytest.mark.parametrize('status', ['draft', 'sent', 'accepted', 'rejected', 'converted'])
def test_the_fields_are_open_in_every_status_like_valid_until(world, status):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)
    set_column(world.db, quote_id, 'Status', status)

    dom = Dom(PageQuote(world.db, {}, quote_id))

    for field in ('valid_until', 'delivery_date', 'service_date_end'):
        attributes = dom.one('input', id=field)
        assert 'disabled' not in attributes and 'readonly' not in attributes, field


def test_a_hostile_stored_period_does_not_change_the_structure_of_the_form(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)
    benign = PageQuote(world.db, {}, quote_id)
    hostile_value = '"><img src=x onerror=alert(1)><script>alert(2)</script>'
    set_column(world.db, quote_id, 'DeliveryDate', hostile_value)
    set_column(world.db, quote_id, 'ServiceDateEnd', hostile_value)

    hostile = PageQuote(world.db, {}, quote_id)

    assert_same_structure(hostile, benign)
    assert '<img src=x' not in hostile and '<script>alert(2)' not in hostile
    dom = Dom(hostile)
    assert dom.one('input', id='delivery_date')['value'] == hostile_value and dom.one('input', id='service_date_end')['value'] == hostile_value


def test_the_script_names_both_values_in_the_payload_and_checks_the_period_with_the_text_of_the_server(world):
    quote_id = make_quote(world, '26A101')
    script = next(s for s in Dom(PageQuote(world.db, {}, quote_id)).scripts if 'function saveQuote()' in s)

    assert "const deliveryDate = document.getElementById('delivery_date').value;" in script
    assert "const serviceDateEnd = document.getElementById('service_date_end').value;" in script
    assert 'deliveryDate: deliveryDate || null,' in script and 'serviceDateEnd: serviceDateEnd || null,' in script
    assert 'showMessage(QUOTE_DATA.servicePeriodMessage' in script and script_json(SERVICE_PERIOD_MESSAGE) in data_line(script)


@NO_NODE
def test_the_mask_sends_both_values_of_a_loaded_quote_and_the_server_keeps_them(world, tmp_path):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)

    payload = sent_payload(run_mask(tmp_path, PageQuote(world.db, {}, quote_id), 'quote', 'saveQuote();'), 'quote')

    assert (payload['deliveryDate'], payload['serviceDateEnd']) == (START, END)
    assert send(payload) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert stored(world.db, quote_id) == ('text', START, 'text', END)


@NO_NODE
def test_the_mask_sends_null_for_empty_fields_and_the_server_keeps_null(world, tmp_path):
    quote_id = make_quote(world, '26A101')

    payload = sent_payload(run_mask(tmp_path, PageQuote(world.db, {}, quote_id), 'quote', 'saveQuote();'), 'quote')

    assert payload['deliveryDate'] is None and payload['serviceDateEnd'] is None             # ``value || null``
    assert send(payload) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert stored(world.db, quote_id) == NOTHING


@NO_NODE
def test_the_mask_sends_cleared_fields_as_null_and_the_server_clears_the_columns(world, tmp_path):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)
    program = "$('delivery_date').value = ''; $('service_date_end').value = ''; saveQuote();"

    payload = sent_payload(run_mask(tmp_path, PageQuote(world.db, {}, quote_id), 'quote', program), 'quote')

    assert payload['deliveryDate'] is None and payload['serviceDateEnd'] is None
    assert send(payload) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert stored(world.db, quote_id) == NOTHING


@NO_NODE
def test_the_mask_sends_a_start_alone(world, tmp_path):
    quote_id = make_quote(world, '26A101')
    program = f"$('delivery_date').value = '{START}'; saveQuote();"

    payload = sent_payload(run_mask(tmp_path, PageQuote(world.db, {}, quote_id), 'quote', program), 'quote')

    assert payload['deliveryDate'] == START and payload['serviceDateEnd'] is None
    assert send(payload) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert stored(world.db, quote_id) == ('text', START, 'null', None)


@NO_NODE
def test_the_mask_sends_an_end_on_the_start_day_like_the_invoice_mask_and_the_server_makes_null_of_it(world, tmp_path):
    quote_id = make_quote(world, '26A101')
    program = f"$('delivery_date').value = '{START}'; $('service_date_end').value = '{START}'; saveQuote();"

    payload = sent_payload(run_mask(tmp_path, PageQuote(world.db, {}, quote_id), 'quote', program), 'quote')

    assert (payload['deliveryDate'], payload['serviceDateEnd']) == (START, START)
    assert send(payload) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert stored(world.db, quote_id) == ('text', START, 'null', None)


@NO_NODE
@pytest.mark.parametrize('start, end', [(START, '2026-08-02'), ('', END)], ids=['Ende-vor-Beginn', 'Ende-ohne-Beginn'])
def test_the_mask_does_not_send_an_end_before_the_start_or_without_one(world, tmp_path, start, end):
    quote_id = make_quote(world, '26A101')
    program = ("$('service_date_end').focus = function () { emit('focused', 'service_date_end'); };"
               f"$('delivery_date').value = {json.dumps(start)}; $('service_date_end').value = {json.dumps(end)}; saveQuote();")

    out = run_mask(tmp_path, PageQuote(world.db, {}, quote_id), 'quote', program)

    assert out['messages'] == [[SERVICE_PERIOD_MESSAGE, 'error']] and out['sent'] == [] and out['focused'] == 'service_date_end'


# ── Das PDF ───────────────────────────────────────────────────────────────────

def pdf_of(world, quote_id):
    pdf, _path = generate_quote_pdf(world.db, quote_id)
    assert pdf
    return pdf


def header(pdf):
    return [(label, value) for label, value, _end, _start in header_rows(pdf)]


def test_the_pdf_header_names_start_and_end_in_two_rows_in_iso_format(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)

    rows = header_rows(pdf_of(world, quote_id))

    assert [(label, value) for label, value, _, _ in rows] == [
        ('Datum:', '2026-06-07'), ('gültig bis:', '2026-07-07'), ('Leistungszeitraum:', START), ('', f'bis {END}'), ('Angebots-Nr.:', '26A101'), ('Kunden-Nr.:', 'K-100')]
    for label, _value, label_end, value_start in rows:
        assert label_end <= pdf_document.META_VALUE_X - 5, label                                  # keine Bezeichnung läuft in ihren Wert
        assert value_start >= pdf_document.META_VALUE_X - 1


def test_the_pdf_text_names_the_period_once(world):
    pdf = pdf_of(world, make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END))
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        text = document.pages[0].extract_text()

    assert text.count('Leistungszeitraum:') == 1 and f'bis {END}' in text and 'Leistungsdatum:' not in text


def test_the_pdf_header_names_a_start_alone_as_the_service_date(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START)

    assert header(pdf_of(world, quote_id)) == [
        ('Datum:', '2026-06-07'), ('gültig bis:', '2026-07-07'), ('Leistungsdatum:', START), ('Angebots-Nr.:', '26A101'), ('Kunden-Nr.:', 'K-100')]


def test_the_pdf_header_without_a_start_has_no_row_for_it(world):
    quote_id = make_quote(world, '26A101')

    assert header(pdf_of(world, quote_id)) == [('Datum:', '2026-06-07'), ('gültig bis:', '2026-07-07'), ('Angebots-Nr.:', '26A101'), ('Kunden-Nr.:', 'K-100')]


@pytest.mark.parametrize('stored_end', ['abc', '2026-02-30', START, '2026-08-02', ''], ids=['Text', 'kein-Tag', 'gleicher-Tag', 'vor-Beginn', 'leer'])
def test_an_end_that_makes_no_period_is_ignored_by_the_pdf(world, stored_end):
    """Was der Server nie schreibt (die SQL-Konsole kann es): Es gilt der Beginn allein, wie bei der Rechnung."""
    quote_id = make_quote(world, '26A101', deliveryDate=START)
    set_column(world.db, quote_id, 'ServiceDateEnd', stored_end)

    assert ('Leistungsdatum:', START) in header(pdf_of(world, quote_id))
    assert 'Leistungszeitraum:' not in [label for label, _value in header(pdf_of(world, quote_id))]


@pytest.mark.parametrize('stored_start', ['07.06.2026', '2026-02-30', 'bald', ' 2026-08-03'], ids=['deutsch', 'kein-Tag', 'Text', 'Leerraum'])
def test_a_start_that_is_no_calendar_day_is_not_printed(world, stored_start):
    """Was der Server nie schreibt (die SQL-Konsole kann es): Das PDF druckt nur einen Kalendertag – wie die Umwandlung ihn liest."""
    quote_id = make_quote(world, '26A101')
    set_column(world.db, quote_id, 'DeliveryDate', stored_start)

    assert header(pdf_of(world, quote_id)) == [('Datum:', '2026-06-07'), ('gültig bis:', '2026-07-07'), ('Angebots-Nr.:', '26A101'), ('Kunden-Nr.:', 'K-100')]


def test_an_end_without_a_start_is_not_printed(world):
    quote_id = make_quote(world, '26A101')
    set_column(world.db, quote_id, 'ServiceDateEnd', END)                    # nur über SQL denkbar

    assert header(pdf_of(world, quote_id)) == [('Datum:', '2026-06-07'), ('gültig bis:', '2026-07-07'), ('Angebots-Nr.:', '26A101'), ('Kunden-Nr.:', 'K-100')]


def test_the_longest_header_stays_above_the_title_and_the_table(world):
    pdf = pdf_of(world, make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END))
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        words = document.pages[0].extract_words()

    right = [w for w in words if w['x0'] >= pdf_document.META_LABEL_X - 1]
    title = next(w for w in right if w['text'] == 'Angebot')
    block = [w for w in right if w['top'] < title['top'] and w is not title]
    assert len(block) >= 10 and max(w['bottom'] for w in block) <= title['top']
    assert next(w for w in words if w['text'] == 'Pos.')['top'] >= title['bottom']
    assert max(w['x1'] for w in block) <= pdf_document.RIGHT


# ── Angebot → Rechnung ────────────────────────────────────────────────────────

def convert(world, quote_id):
    invoice_id = world.db.convert_quote_to_invoice(quote_id, today=DAY)
    assert invoice_id
    return columns(world.db, invoice_id)


def test_the_invoice_takes_start_and_end_of_the_quote(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)

    invoice = convert(world, quote_id)

    assert (invoice['DeliveryDate'], invoice['ServiceDateEnd']) == (START, END)
    assert invoice['InvoiceDate'] == DAY.isoformat() and invoice['DocumentType'] == 'invoice' and invoice['SourceQuoteId'] == quote_id


def test_the_invoice_takes_a_start_alone(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START)

    invoice = convert(world, quote_id)

    assert (invoice['DeliveryDate'], invoice['ServiceDateEnd']) == (START, None)


def test_the_invoice_of_a_quote_without_a_period_gets_the_invoice_date_and_no_end(world):
    quote_id = make_quote(world, '26A101')

    invoice = convert(world, quote_id)

    assert (invoice['DeliveryDate'], invoice['ServiceDateEnd']) == (DAY.isoformat(), None)


def test_the_invoice_of_a_quote_with_an_end_on_the_start_day_has_no_end(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=START)

    invoice = convert(world, quote_id)

    assert (invoice['DeliveryDate'], invoice['ServiceDateEnd']) == (START, None)


@pytest.mark.parametrize('start', [None, '', 'abc', '2026-02-30', '03.08.2026'], ids=['NULL', 'leer', 'Text', 'kein-Tag', 'deutsch'])
def test_an_end_without_a_valid_start_is_not_taken_over(world, start):
    """Nur über Altbestand oder die SQL-Konsole denkbar: Die Rechnung bekommt das Rechnungsdatum und kein Ende."""
    quote_id = make_quote(world, '26A101')
    set_column(world.db, quote_id, 'DeliveryDate', start)
    set_column(world.db, quote_id, 'ServiceDateEnd', END)

    invoice = convert(world, quote_id)

    assert (invoice['DeliveryDate'], invoice['ServiceDateEnd']) == (DAY.isoformat(), None)


@pytest.mark.parametrize('stored_end', ['abc', '2026-02-30', '2026-08-02'], ids=['Text', 'kein-Tag', 'vor-Beginn'])
def test_an_end_that_makes_no_period_is_not_taken_over_but_the_start_is(world, stored_end):
    quote_id = make_quote(world, '26A101', deliveryDate=START)
    set_column(world.db, quote_id, 'ServiceDateEnd', stored_end)

    invoice = convert(world, quote_id)

    assert (invoice['DeliveryDate'], invoice['ServiceDateEnd']) == (START, None)


def test_the_converted_invoice_can_be_saved_again_with_the_period(world):
    quote_id = make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)
    invoice_id = world.db.convert_quote_to_invoice(quote_id, today=DAY)

    answer = json.loads(handlers.handle_invoice_save(json.dumps({
        'invoiceId': invoice_id, 'invoiceNumber': columns(world.db, invoice_id)['InvoiceNumber'], 'invoiceDate': DAY.isoformat(), 'deliveryDate': START,
        'serviceDateEnd': END, 'customerId': world.cust, 'ownCompanyId': world.own, 'taxRate': 0.19,
        'items': [{'position': 1, 'quantity': 1, 'unit': 'C62', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19}]}).encode()))

    assert answer == {'success': True, 'invoice_id': invoice_id}
    invoice = columns(world.db, invoice_id)
    assert (invoice['DeliveryDate'], invoice['ServiceDateEnd']) == (START, END)


# ── Sonst nichts ──────────────────────────────────────────────────────────────

def test_the_datev_query_does_not_read_the_dates_of_a_quote(world):
    make_quote(world, '26A101', deliveryDate=START, serviceDateEnd=END)

    assert world.db.get_datev_invoice_data() == {}
