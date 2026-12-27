# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Fälligkeit beim Speichern einer Rechnung: ``Invoices.PaymentDueDate`` ist leer oder ein Kalendertag.

``PaymentDueDate`` (DATE) nimmt in SQLite jeden Wert, auch Text, eine Zahl und einen Wahrheitswert. Das Speichern über das Formular (``handlers._invoice_fields``,
``handlers._check_optional_day``) lässt nur zu, was ein Datum ist:

* **Ein Kalendertag** in der Form ``JJJJ-MM-TT`` steht als Text so da, wie er kam – auch der Schalttag, ein Tag vor dem Rechnungsdatum und das Rechnungsdatum selbst.
* **Leer** (nichts, ``''``, Text nur aus Leerraum) ist „keine Fälligkeit“ und steht so da, wie es kam: nichts als NULL, ``''`` als leerer Text, Leerraum als Leerraum.
* **Alles andere** (``übermorgen``, ``07.06.2026``, ``2026-02-30``, ein Zeitanteil, Leerraum außen, eine Zahl, ein Wahrheitswert, eine Liste) lehnt mit festem Satz ab (400), bevor etwas
  geschrieben oder eine Nummer vergeben ist – bei einer neuen Rechnung wie bei einem Entwurf, der schon da ist; der Satz nennt nie den Wert der Anfrage. Die Prüfung der Form läuft vor der
  Skonto-Prüfung (``_check_skonto`` liest die Fälligkeit); deren Sätze bleiben, wo sie greifen. Eine Fälligkeit vor dem Rechnungsdatum ist erlaubt.
* **Eine eingefrorene Rechnung** wird nicht geprüft: Ihre Fälligkeit geht so, wie sie kommt, in den Vergleich der Sperre – ein Altwert im Bestand lässt sie nicht als geändert erscheinen und
  blockiert keine Berichtigung; geschrieben wird er nie.
* **Die Maske** schickt nur, was durchgeht (das echte Skript der Seite, in Node).

Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import contextlib
import json
import sqlite3

import pytest

import server.handlers as handlers
from export.einvoice_model import (SKONTO_AFTER_DUE_MESSAGE, SKONTO_DAYS_MESSAGE, SKONTO_PAIR_MESSAGE, SKONTO_PERCENT_MESSAGE,
                                   SKONTO_POSITIVE_MESSAGE)
from tests.invoice_world import build_world, columns, make_invoice, make_payload, run_sql, save, save_open, save_raw, snapshot
from tests.test_mixed_tax_mask import NO_NODE, ONE_RATE, make_doc, page_of, run_mask, sent_payload

DUE_MESSAGE = 'Bitte ein gültiges Fälligkeitsdatum angeben oder das Feld leer lassen.'
INVOICE_DATE_MESSAGE = 'Bitte ein gültiges Rechnungsdatum angeben.'
LOCKED_PREFIX = 'Versendete Rechnung: Beträge, Positionen'
INVOICE_DAY = '2026-06-07'                       # das Rechnungsdatum von ``make_payload``
NO_SKONTO = {'discountPercentage': None, 'discountDays': None}            # mit Skonto lässt die Frist keine Fälligkeit am oder vor dem Rechnungsdatum zu


class _Missing:
    """Der Schlüssel fehlt im Formular (feste Darstellung: Test-IDs dürfen sich von Prozess zu Prozess nicht unterscheiden)."""
    def __repr__(self):
        return 'MISSING'


MISSING = _Missing()

#: Echte Kalendertage: das Rechnungsdatum, ein Tag davor, ein Schalttag davor und danach, das Jahresende – die Fälligkeit darf vor dem Rechnungsdatum liegen
VALID_DAYS = ['2026-06-21', INVOICE_DAY, '2026-06-01', '2024-02-29', '2028-02-29', '2026-12-31']
#: Leer: was die Maske und andere Clients für „keine Fälligkeit“ schicken, mit dem, was in der Spalte steht (``(typeof, Wert)``) – nichts und ``null`` als NULL, Text als Text, wie er kam
EMPTY_FORMS = [(MISSING, ('null', None)), (None, ('null', None)), ('', ('text', '')), ('  ', ('text', '  ')), (' \t\n ', ('text', ' \t\n ')), ('\u00a0', ('text', '\u00a0'))]
#: Kein Kalendertag in der Form ``JJJJ-MM-TT``: ein Wort, deutsche Schreibweise, Tage und Monate, die es nicht gibt, Zeitanteil, Leerraum außen, ``fromisoformat`` liest auch ``20260607`` und
#: ``2026-W23-7``, andere Ziffern, Jahr 0, Wahrheitswerte, Zahlen, Listen und Objekte
UNUSABLE_DAYS = ['übermorgen', '07.06.2026', '2026-02-30', '2026-13-01', '2026-06-07T00:00', ' 2026-06-07', 20260607, True, [], 'NaN-NaN-NaN',
                 '2026-06-07 ', '2026-06-07\n', '2026-6-7', '20260607', '2026-W23-7', '２０２６-０６-０７', '0000-01-01', False, 0, 1.5, {}, {'day': '2026-06-07'}]
EMPTY_IDS = [repr(empty) for empty, _cell in EMPTY_FORMS]
LOCKED = ['sent', 'overdue', 'paid']


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    world = build_world(tmp_db)
    tmp_db.insert_number_range('invoice', 2026, 'R', current_number=0)
    return world


def due_cell(db, invoice_id):
    """``(typeof, Wert)`` der Fälligkeit, direkt per SQL gelesen."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT typeof(PaymentDueDate), PaymentDueDate FROM Invoices WHERE ID = ?', (invoice_id,)).fetchone()


def new_form(world, **over):
    """Das Formular einer neuen Rechnung ohne Skonto, mit dem Vorschlag der Nummer (``numberSuggestion``): Das Speichern vergibt die Nummer aus dem Kreis – ein abgelehntes Speichern darf den Zähler nicht anfassen."""
    return make_payload(world, numberSuggestion='26R100', **{**NO_SKONTO, **over})


def with_due(payload, due):
    """``due`` als Fälligkeit des Formulars; ``MISSING``: der Schlüssel fehlt."""
    payload = dict(payload)
    if due is MISSING:
        del payload['dueDate']
    else:
        payload['dueDate'] = due
    return payload


# ── Ein Kalendertag steht da, wie er kam ──────────────────────────────────────

@pytest.mark.parametrize('day', VALID_DAYS)
def test_a_calendar_day_is_stored_as_the_text_it_came_as(world, day):
    answer = save(new_form(world, dueDate=day))

    assert answer['success'] is True
    assert due_cell(world.db, answer['invoice_id']) == ('text', day)


@pytest.mark.parametrize('day', VALID_DAYS)
@pytest.mark.parametrize('status', ['draft', 'finalized'])
def test_a_calendar_day_is_stored_when_an_open_invoice_is_saved_again(world, status, day):
    invoice_id = make_invoice(world, status)

    answer = save(make_payload(world, invoiceId=invoice_id, dueDate=day, **NO_SKONTO))

    assert answer == {'success': True, 'invoice_id': invoice_id}
    assert due_cell(world.db, invoice_id) == ('text', day)


def test_the_two_ends_of_the_calendar_are_days_too(world):
    """Die Form und der Kalender entscheiden, kein Jahresfenster (``server.period.parse_iso_date`` kennt eines): ``test_invoice_skonto.py`` braucht ``9999-12-31`` als Fälligkeit, damit die Skonto-Prüfung ihren Satz sagt."""
    for day in ('0001-01-01', '9999-12-31'):
        answer = save(new_form(world, dueDate=day, invoiceNumber=f'N-{day[:4]}'))

        assert answer['success'] is True
        assert due_cell(world.db, answer['invoice_id']) == ('text', day)


# ── Leer bleibt leer, wie es kam ──────────────────────────────────────────────

@pytest.mark.parametrize('empty, cell', EMPTY_FORMS, ids=EMPTY_IDS)
def test_an_empty_due_date_is_stored_as_it_came(world, empty, cell):
    answer = save(with_due(new_form(world), empty))

    assert answer['success'] is True
    assert due_cell(world.db, answer['invoice_id']) == cell


@pytest.mark.parametrize('empty, cell', EMPTY_FORMS, ids=EMPTY_IDS)
def test_an_empty_due_date_is_stored_as_it_came_when_an_open_invoice_is_saved_again(world, empty, cell):
    invoice_id = make_invoice(world, 'draft')

    answer = save(with_due(make_payload(world, invoiceId=invoice_id, **NO_SKONTO), empty))

    assert answer == {'success': True, 'invoice_id': invoice_id}
    assert due_cell(world.db, invoice_id) == cell


@pytest.mark.parametrize('empty', [MISSING, None, '', '  '], ids=repr)
def test_without_a_due_date_there_is_nothing_for_the_skonto_to_compare_with(world, empty):
    answer = save(with_due(make_payload(world, numberSuggestion='26R100'), empty))        # Formular mit 2 % in 7 Tagen

    assert answer['success'] is True


# ── Alles andere lehnt ab, bevor etwas geschrieben ist ─────────────────────────

@pytest.mark.parametrize('due', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_due_date_is_refused_and_nothing_is_created(world, due):
    before = snapshot(world.db)

    raw = save_raw(new_form(world, dueDate=due))

    assert json.loads(raw) == {'success': False, 'error': DUE_MESSAGE}
    assert raw.status == 400
    assert world.db.fetch_invoices() == []
    assert snapshot(world.db) == before                      # auch keine Rechnungsnummer verbraucht: der Zähler des Kreises steht, wo er stand


@pytest.mark.parametrize('due', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_due_date_leaves_an_existing_draft_as_it_is(world, due):
    invoice_id = make_invoice(world, 'draft')
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, dueDate=due, paymentTerms='Zahlbar sofort', **NO_SKONTO))

    assert json.loads(raw) == {'success': False, 'error': DUE_MESSAGE}
    assert raw.status == 400
    assert snapshot(world.db) == before


def test_an_unusable_due_date_leaves_a_finalized_invoice_as_it_is_too(world):
    invoice_id = make_invoice(world, 'finalized')
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, dueDate='übermorgen', paymentTerms='Zahlbar sofort', **NO_SKONTO))

    assert json.loads(raw) == {'success': False, 'error': DUE_MESSAGE} and raw.status == 400
    assert snapshot(world.db) == before


def test_a_refused_save_does_not_use_up_the_number_and_the_next_one_gets_it(world):
    """Die Gegenprobe zu den Tests oben: Der Vorschlag der Nummer wird beim Speichern vergeben – ein abgelehntes Speichern lässt ihn für das nächste."""
    assert save_raw(new_form(world, dueDate='übermorgen')).status == 400

    first = save(new_form(world, dueDate='2026-06-21'))

    assert first['success'] is True and first['invoice_number'] == '26R001'


def test_the_sentence_never_names_the_value_of_the_request(world):
    answer = save(new_form(world, dueDate='GEHEIMER-WERT-4711'))

    assert answer == {'success': False, 'error': DUE_MESSAGE}
    assert '4711' not in json.dumps(answer)


# ── Die Form kommt vor der Skonto-Prüfung, deren Sätze bleiben ─────────────────

# ``_check_skonto`` läse ``2026-06-07T00:00`` bis zum zehnten Zeichen und lehnte mit „Die Skontofrist endet nach der Fälligkeit.“ ab; ein unbrauchbares Skonto daneben
# änderte den Satz ebenso: Die Form der Fälligkeit wird zuerst geprüft
@pytest.mark.parametrize('over', [
    {'dueDate': '2026-06-07T00:00'},                                          # Formular mit 2 % in 7 Tagen: die Frist endet am 14.06.
    {'dueDate': 'übermorgen', 'discountPercentage': 2.333},                   # unbrauchbares Skonto daneben
    {'dueDate': '07.06.2026', 'discountDays': 400},
], ids=repr)
def test_an_unusable_due_date_is_refused_with_its_own_sentence_whatever_the_skonto_says(world, over):
    raw = save_raw(make_payload(world, numberSuggestion='26R100', **over))

    assert json.loads(raw) == {'success': False, 'error': DUE_MESSAGE} and raw.status == 400
    assert world.db.fetch_invoices() == []


def test_an_unusable_invoice_date_next_to_an_unusable_due_date_is_refused_with_the_sentence_of_the_invoice_date(world):
    """Das Rechnungsdatum wird vor der Fälligkeit geprüft (``test_invoice_save_dates.py``)."""
    raw = save_raw(make_payload(world, numberSuggestion='26R100', dueDate=20260607, invoiceDate='übermorgen'))

    assert json.loads(raw) == {'success': False, 'error': INVOICE_DATE_MESSAGE} and raw.status == 400
    assert world.db.fetch_invoices() == []


FREE_ITEM = {'position': 1, 'quantity': 1, 'unit': 'C62', 'description': 'Gratisprobe', 'unitPrice': 0, 'taxRate': 19}


@pytest.mark.parametrize('over, sentence', [
    ({'dueDate': '2026-06-10'}, SKONTO_AFTER_DUE_MESSAGE),                    # Formular mit 2 % in 7 Tagen: die Frist endet am 14.06., nach der Fälligkeit
    ({'dueDate': INVOICE_DAY}, SKONTO_AFTER_DUE_MESSAGE),
    ({'dueDate': '2026-06-13'}, SKONTO_AFTER_DUE_MESSAGE),
    ({'dueDate': '2026-06-21', 'discountPercentage': 2.333}, SKONTO_PERCENT_MESSAGE),
    ({'dueDate': '2026-06-21', 'discountDays': 400}, SKONTO_DAYS_MESSAGE),
    ({'dueDate': '2026-06-21', 'discountDays': None}, SKONTO_PAIR_MESSAGE),
    ({'dueDate': '2026-06-21', 'items': [FREE_ITEM]}, SKONTO_POSITIVE_MESSAGE),
], ids=repr)
def test_the_sentences_of_the_skonto_check_stay_where_they_apply(world, over, sentence):
    raw = save_raw(make_payload(world, numberSuggestion='26R100', **over))

    assert json.loads(raw) == {'success': False, 'error': sentence} and raw.status == 200
    assert world.db.fetch_invoices() == []


@pytest.mark.parametrize('over', [
    {'dueDate': None, 'invoiceDate': 'übermorgen'},                           # Formular mit 2 % in 7 Tagen: ohne ein Rechnungsdatum, aus dem sich die Frist rechnen lässt
    {'dueDate': '2026-06-21', 'invoiceDate': '07.06.2026'},
], ids=repr)
def test_an_unusable_invoice_date_next_to_a_skonto_is_refused_by_the_form_check_not_by_the_skonto_check(world, over):
    raw = save_raw(make_payload(world, numberSuggestion='26R100', **over))

    assert json.loads(raw) == {'success': False, 'error': INVOICE_DATE_MESSAGE} and raw.status == 400
    assert world.db.fetch_invoices() == []


def test_a_skonto_that_ends_on_the_due_date_is_saved(world):
    answer = save(make_payload(world, numberSuggestion='26R100', dueDate='2026-06-14'))              # 7 Tage ab dem 07.06.

    assert answer['success'] is True and due_cell(world.db, answer['invoice_id']) == ('text', '2026-06-14')


# ── Eine eingefrorene Rechnung wird nicht geprüft ──────────────────────────────

#: Altbestand: nur die SQL-Konsole oder eine zurückgespielte Sicherung schreibt so etwas; der Zeitanteil und die Zahl stehen, wie die Spalte sie nimmt
OLD_VALUES = ['übermorgen', '07.06.2026', '2026-02-30', '2026-06-21T00:00:00', ' 2026-06-21', '', 20260621]


@pytest.mark.parametrize('status', LOCKED)
@pytest.mark.parametrize('old', OLD_VALUES, ids=repr)
def test_a_sent_invoice_with_an_old_unusable_due_date_is_still_corrected(world, status, old):
    invoice_id = make_invoice(world, status)
    run_sql(world.db, 'UPDATE Invoices SET PaymentDueDate = ? WHERE ID = ?', old, invoice_id)
    stored = due_cell(world.db, invoice_id)

    # das Formular schickt den gespeicherten Wert unverändert zurück und ändert nur den Zahlungshinweis
    answer = save(make_payload(world, invoiceId=invoice_id, documentVersion=1, dueDate=old, paymentTerms='Zahlbar sofort'))

    assert answer == {'success': True, 'invoice_id': invoice_id, 'documentVersion': 2}
    assert due_cell(world.db, invoice_id) == stored                         # geschrieben wird die Fälligkeit nie
    assert columns(world.db, invoice_id)['PaymentTerms'] == 'Zahlbar sofort'


@pytest.mark.parametrize('old', OLD_VALUES, ids=repr)
def test_a_sent_invoice_sent_back_unchanged_does_not_count_as_changed(world, old):
    invoice_id = make_invoice(world, 'sent')
    run_sql(world.db, 'UPDATE Invoices SET PaymentDueDate = ? WHERE ID = ?', old, invoice_id)
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, dueDate=old))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id} and raw.status == 200
    assert snapshot(world.db) == before                                     # weder Fassung noch Protokoll


@pytest.mark.parametrize('due', ['2026-07-01', 'übermorgen', True, [], None], ids=repr)
def test_a_changed_due_date_of_a_sent_invoice_is_refused_by_the_lock_not_by_the_check(world, due):
    invoice_id = make_invoice(world, 'sent')
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, documentVersion=1, dueDate=due))

    answer = json.loads(raw)
    assert raw.status == 409 and answer['success'] is False
    assert answer['error'].startswith(LOCKED_PREFIX) and DUE_MESSAGE not in answer['error']
    assert snapshot(world.db) == before


def test_the_open_fields_of_a_sent_invoice_never_read_the_due_date(world):
    """Die Maske schickt für eine versendete Rechnung nur die änderbaren Felder: Eine Fälligkeit daneben bleibt ungelesen."""
    invoice_id = make_invoice(world, 'sent')
    stored = due_cell(world.db, invoice_id)

    answer = save_open(world, invoice_id, paymentTerms='Zahlbar sofort', dueDate='übermorgen')

    assert answer == {'success': True, 'invoice_id': invoice_id, 'documentVersion': 2}
    assert due_cell(world.db, invoice_id) == stored


# ── Die Maske schickt nur, was durchgeht ───────────────────────────────────────

@NO_NODE
def test_the_due_date_of_a_loaded_invoice_goes_through(world, tmp_path):
    invoice_id = make_doc('invoice', world, ONE_RATE, mixed=False, dueDate='2026-06-21')

    payload = sent_payload(run_mask(tmp_path, page_of('invoice', world, invoice_id), 'invoice', 'saveInvoice();'), 'invoice')

    assert payload['dueDate'] == '2026-06-21'
    assert json.loads(handlers.handle_invoice_save(json.dumps(payload).encode())) == {
        'success': True, 'invoice_id': invoice_id, 'loadedState': world.db.invoice_state(invoice_id)}
    assert due_cell(world.db, invoice_id) == ('text', '2026-06-21')


@NO_NODE
def test_the_due_date_the_mask_computes_when_the_field_is_cleared_goes_through(world, tmp_path):
    invoice_id = make_doc('invoice', world, ONE_RATE, mixed=False, dueDate='2026-06-21')

    payload = sent_payload(run_mask(tmp_path, page_of('invoice', world, invoice_id), 'invoice', "$('payment_due_date').value = ''; saveInvoice();"), 'invoice')

    assert payload['dueDate'] == '2026-06-21'                                # Rechnungsdatum plus das Zahlungsziel der Maske
    assert json.loads(handlers.handle_invoice_save(json.dumps(payload).encode())) == {
        'success': True, 'invoice_id': invoice_id, 'loadedState': world.db.invoice_state(invoice_id)}
    assert due_cell(world.db, invoice_id) == ('text', '2026-06-21')


@NO_NODE
def test_the_empty_due_date_the_mask_sends_for_a_term_it_cannot_compute_goes_through_as_it_came(world, tmp_path):
    invoice_id = make_doc('invoice', world, ONE_RATE, mixed=False, dueDate='2026-06-21')
    program = "$('payment_due_date').value = ''; $('payment_term_days').value = '99999999999'; saveInvoice();"

    payload = sent_payload(run_mask(tmp_path, page_of('invoice', world, invoice_id), 'invoice', program), 'invoice')

    assert payload['dueDate'] == ''                                          # nie ``NaN-NaN-NaN``: Was sich nicht rechnen lässt, bleibt leer
    assert json.loads(handlers.handle_invoice_save(json.dumps(payload).encode())) == {
        'success': True, 'invoice_id': invoice_id, 'loadedState': world.db.invoice_state(invoice_id)}
    assert due_cell(world.db, invoice_id) == ('text', '')
