# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die ID und „gültig bis“ beim Speichern eines Angebots (``handlers.handle_quote_save``).

* **``quoteId``** liest das Speichern streng wie ``/invoice/save`` die ``invoiceId`` (``handlers._document_id``): Fehlt sie oder ist sie ``null``, ist es ein neues Angebot; sonst gilt eine
  ganze Zahl – als Zahl, als ganzzahliger Bruch (``2.0``) oder als Text in Normalform (``'2'``) –, und die Antwort trägt sie als Zahl. Alles andere (``true``, ``1.5``, ``'01'``, ``' 1'``,
  ``'1.0'``, eine Liste, ``''``) lehnt mit festem Satz ab (400), bevor etwas geschrieben ist: Die Datenbank fände das Angebot 1 auch damit, und die Antwort gäbe den Wert der Anfrage zurück.
  Eine 0 und eine negative Zahl sind ganze Zahlen: Sie treffen kein Angebot („Angebot nicht gefunden.“, nichts geschrieben).
* **``validUntil``** ist leer (nichts, ``null``, ``''``, Text nur aus Leerraum: steht so da, wie es kam) oder ein Kalendertag ``JJJJ-MM-TT``; alles andere lehnt mit festem Satz ab (400), bevor
  etwas geschrieben oder eine Nummer vergeben ist – dieselbe Regel wie für die Fälligkeit der Rechnung (``test_invoice_save_due_date.py``).
* **Die Maske** schickt nur, was durchgeht: ``quoteId`` als Zahl (beim Bearbeiten, sonst gar nicht) und ``validUntil`` als Kalendertag oder ``null`` (das echte Skript der Seite, in Node).

Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import contextlib
import json
import sqlite3

import pytest

import server.handlers as handlers
from tests.invoice_world import build_world, snapshot
from tests.test_invoice_save_due_date import EMPTY_FORMS, EMPTY_IDS, MISSING, UNUSABLE_DAYS, VALID_DAYS
from tests.test_mixed_tax_mask import NO_NODE, ONE_RATE, make_doc, page_of, run_mask, sent_payload

ID_MESSAGE = 'Ungültige Angebots-ID'
VALID_UNTIL_MESSAGE = 'Bitte ein gültiges Datum für „gültig bis“ angeben oder das Feld leer lassen.'
NOT_FOUND_MESSAGE = 'Angebot nicht gefunden.'

#: Keine ganze Zahl in einer der erlaubten Formen: Wahrheitswerte, Brüche, Ziffern nicht in Normalform (führende Null, Leerraum, Vorzeichen, Nachkomma, Exponent, andere Ziffern),
#: Listen und Objekte, leerer Text, Text, nicht endliche Zahlen und mehr Ziffern, als Python in eine Zahl wandelt
UNUSABLE_IDS = [True, False, 1.5, '01', ' 1', '1 ', '+1', '1.0', '1e0', '\u0661', [1], [], {}, {'id': 1}, '', ' ', 'abc', float('inf'), float('nan'), '9' * 5000]
UNUSABLE_ID_NAMES = [text if len(text) <= 30 else f'{text[:12]}...{len(text)}Zeichen' for text in map(repr, UNUSABLE_IDS)]            # feste, kurze Test-IDs


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    world = build_world(tmp_db)
    tmp_db.insert_number_range('quote', 2026, 'A', current_number=0)
    return world


def quote_form(world, **over):
    """Das Formular eines Angebots mit einer Position, mit dem Vorschlag der Nummer (``numberSuggestion``): Das Speichern vergibt die Nummer aus dem Kreis."""
    payload = {'quoteNumber': '26A100', 'numberSuggestion': '26A100', 'quoteDate': '2026-06-07', 'customerId': world.cust, 'ownCompanyId': world.own, 'validUntil': '2026-07-07',
               'taxRate': 0.19, 'status': 'draft',
               'items': [{'position': 1, 'quantity': 1, 'unit': 'C62', 'description': 'Beratung', 'unitPrice': 100.0, 'taxRate': 19}]}
    payload.update(over)
    return {key: value for key, value in payload.items() if value is not MISSING}


def send(payload):
    """Speichern wie die Route: ``(Antwort als Dict, Statuscode)`` – ohne ``status`` am Body ist es 200."""
    raw = handlers.handle_quote_save(json.dumps(payload).encode())
    return json.loads(raw), getattr(raw, 'status', 200)


def make_quote(world, number, **over):
    """Ein Angebot anlegen und seine ID liefern (eigene Nummer, nicht der Vorschlag)."""
    answer, status = send(quote_form(world, quoteNumber=number, numberSuggestion=None, **over))
    assert answer['success'] is True and status == 200, answer
    return answer['quote_id']


def cells(db, quote_id):
    """``(typeof, Wert)`` von ``ValidUntil`` und der Einleitung, direkt per SQL gelesen."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT typeof(ValidUntil), ValidUntil, IntroText FROM Invoices WHERE ID = ?', (quote_id,)).fetchone()


@pytest.fixture
def two_quotes(world):
    """Zwei Angebote (die IDs 1 und 2): Wer das falsche trifft, fällt auf."""
    return make_quote(world, '26A101'), make_quote(world, '26A102')


# ── quoteId: nur eine ganze Zahl in einer der drei Formen ──────────────────────

@pytest.mark.parametrize('form', [2, 2.0, '2'], ids=repr)
def test_a_whole_number_in_any_of_the_three_forms_updates_that_quote_and_the_answer_carries_the_integer(world, two_quotes, form):
    first, second = two_quotes
    assert (first, second) == (1, 2)

    answer, status = send(quote_form(world, quoteId=form, quoteNumber='26A102', numberSuggestion=None, introText='neu'))

    assert (answer, status) == ({'success': True, 'quote_id': 2}, 200)
    assert type(answer['quote_id']) is int
    assert cells(world.db, 2)[2] == 'neu'                      # das richtige Angebot ...
    assert cells(world.db, 1)[2] is None                       # ... und nur dieses


@pytest.mark.parametrize('absent', [MISSING, None], ids=repr)
def test_a_missing_or_null_id_is_a_new_quote(world, two_quotes, absent):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, quoteId=absent))

    assert status == 200 and answer['success'] is True and type(answer['quote_id']) is int and answer['quote_id'] == 3
    assert snapshot(world.db) != before
    assert cells(world.db, 1)[2] is None and cells(world.db, 2)[2] is None


@pytest.mark.parametrize('form', UNUSABLE_IDS, ids=UNUSABLE_ID_NAMES)
def test_an_id_in_any_other_form_is_refused_and_nothing_is_changed_or_created(world, two_quotes, form):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, quoteId=form, quoteNumber='26A101', numberSuggestion=None, introText='neu'))

    assert (answer, status) == ({'success': False, 'error': ID_MESSAGE}, 400)
    assert snapshot(world.db) == before                       # kein Angebot geändert oder angelegt, kein Zähler berührt


def test_an_id_in_the_wrong_form_does_not_come_back_in_the_answer(world, two_quotes):
    answer, _status = send(quote_form(world, quoteId='GEHEIMER-WERT-4711'))

    assert answer == {'success': False, 'error': ID_MESSAGE}


@pytest.mark.parametrize('number', [0, -1, -2 ** 40], ids=repr)
def test_zero_and_a_negative_number_are_whole_numbers_that_find_no_quote(world, two_quotes, number):
    """Dieselbe Lesart wie bei der Rechnung (``_document_id``): Die Zahl ist eine ID, es gibt nur kein Angebot dazu."""
    before = snapshot(world.db)

    answer, status = send(quote_form(world, quoteId=number, quoteNumber='26A101', numberSuggestion=None, introText='neu'))

    assert (answer, status) == ({'success': False, 'error': NOT_FOUND_MESSAGE}, 200)
    assert snapshot(world.db) == before


def test_an_id_in_a_valid_form_that_matches_no_quote_finds_none(world, two_quotes):
    """Die Zahl ist eine ID; ob es ein Angebot dazu gibt, entscheidet die Datenbank (auch eine Rechnung ist keines, ``test_document_type.py``)."""
    before = snapshot(world.db)

    answer, status = send(quote_form(world, quoteId=99999, quoteNumber='26A101', numberSuggestion=None))

    assert (answer, status) == ({'success': False, 'error': NOT_FOUND_MESSAGE}, 200)
    assert snapshot(world.db) == before


# ── validUntil: leer oder ein Kalendertag ──────────────────────────────────────

@pytest.mark.parametrize('day', VALID_DAYS)
def test_a_calendar_day_is_stored_as_the_text_it_came_as(world, day):
    answer, status = send(quote_form(world, validUntil=day))

    assert status == 200 and answer['success'] is True
    assert cells(world.db, answer['quote_id'])[:2] == ('text', day)


@pytest.mark.parametrize('day', VALID_DAYS)
def test_a_calendar_day_is_stored_when_a_quote_is_saved_again(world, two_quotes, day):
    answer, status = send(quote_form(world, quoteId=2, quoteNumber='26A102', numberSuggestion=None, validUntil=day))

    assert (answer, status) == ({'success': True, 'quote_id': 2}, 200)
    assert cells(world.db, 2)[:2] == ('text', day)


@pytest.mark.parametrize('empty, cell', EMPTY_FORMS, ids=EMPTY_IDS)
def test_an_empty_valid_until_is_stored_as_it_came(world, empty, cell):
    answer, status = send(quote_form(world, validUntil=empty))

    assert status == 200 and answer['success'] is True
    assert cells(world.db, answer['quote_id'])[:2] == cell


@pytest.mark.parametrize('empty, cell', EMPTY_FORMS, ids=EMPTY_IDS)
def test_an_empty_valid_until_is_stored_as_it_came_when_a_quote_is_saved_again(world, two_quotes, empty, cell):
    answer, status = send(quote_form(world, quoteId=2, quoteNumber='26A102', numberSuggestion=None, validUntil=empty))

    assert (answer, status) == ({'success': True, 'quote_id': 2}, 200)
    assert cells(world.db, 2)[:2] == cell


@pytest.mark.parametrize('day', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_valid_until_is_refused_and_nothing_is_created(world, two_quotes, day):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, validUntil=day))

    assert (answer, status) == ({'success': False, 'error': VALID_UNTIL_MESSAGE}, 400)
    assert snapshot(world.db) == before                       # auch keine Angebotsnummer verbraucht: der Zähler des Kreises steht, wo er stand


@pytest.mark.parametrize('day', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_valid_until_leaves_an_existing_quote_as_it_is(world, two_quotes, day):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, quoteId=2, quoteNumber='26A102', numberSuggestion=None, validUntil=day, introText='neu'))

    assert (answer, status) == ({'success': False, 'error': VALID_UNTIL_MESSAGE}, 400)
    assert snapshot(world.db) == before


def test_a_refused_save_does_not_use_up_the_number_and_the_next_one_gets_it(world):
    assert send(quote_form(world, validUntil='übermorgen'))[1] == 400

    answer, status = send(quote_form(world, validUntil='2026-07-07'))

    assert status == 200 and answer['success'] is True
    with contextlib.closing(sqlite3.connect(world.db.db_name)) as con:
        assert con.execute('SELECT InvoiceNumber FROM Invoices WHERE ID = ?', (answer['quote_id'],)).fetchone() == ('26A001',)


def test_the_sentence_never_names_the_value_of_the_request(world):
    answer, _status = send(quote_form(world, validUntil='GEHEIMER-WERT-4711'))

    assert answer == {'success': False, 'error': VALID_UNTIL_MESSAGE}


# ── Die Maske schickt nur, was durchgeht ───────────────────────────────────────

@NO_NODE
def test_the_id_the_mask_sends_when_editing_goes_through_and_the_answer_carries_it_as_a_number(world, tmp_path):
    make_quote(world, '26A101')
    quote_id = make_doc('quote', world, ONE_RATE, mixed=False, number='26A102')

    payload = sent_payload(run_mask(tmp_path, page_of('quote', world, quote_id), 'quote', 'saveQuote();'), 'quote')

    assert type(payload['quoteId']) is int and payload['quoteId'] == quote_id               # ``parseInt`` des Felds: eine Zahl im JSON, nie Text
    answer, status = send(payload)
    assert (answer, status) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert type(answer['quote_id']) is int


@NO_NODE
def test_the_mask_sends_no_id_for_a_new_quote(world, tmp_path):
    quote_id = make_doc('quote', world, ONE_RATE, mixed=False, number='26A101')
    program = f"$('quote_id').value = ''; $('mask_id').value = '{'a' * 32}'; $('quote_number').value = '26A200'; saveQuote();"     # wie die Seite eines neuen Angebots

    payload = sent_payload(run_mask(tmp_path, page_of('quote', world, quote_id), 'quote', program), 'quote')

    assert 'quoteId' not in payload
    answer, status = send(payload)
    assert status == 200 and answer['success'] is True and answer['quote_id'] != quote_id and type(answer['quote_id']) is int


@NO_NODE
def test_the_valid_until_of_a_loaded_quote_goes_through(world, tmp_path):
    quote_id = make_doc('quote', world, ONE_RATE, mixed=False, validUntil='2026-07-07')

    payload = sent_payload(run_mask(tmp_path, page_of('quote', world, quote_id), 'quote', 'saveQuote();'), 'quote')

    assert payload['validUntil'] == '2026-07-07'
    assert send(payload) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert cells(world.db, quote_id)[:2] == ('text', '2026-07-07')


@NO_NODE
def test_a_cleared_valid_until_goes_through_as_null(world, tmp_path):
    quote_id = make_doc('quote', world, ONE_RATE, mixed=False, validUntil='2026-07-07')

    payload = sent_payload(run_mask(tmp_path, page_of('quote', world, quote_id), 'quote', "$('valid_until').value = ''; saveQuote();"), 'quote')

    assert payload['validUntil'] is None                                                    # ``value || null``
    assert send(payload) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert cells(world.db, quote_id)[:2] == ('null', None)
