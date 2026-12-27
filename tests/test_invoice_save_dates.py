# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Rechnungsdatum, Leistungsdatum und Angebotsdatum beim Speichern (``handlers._invoice_fields``, ``handlers.handle_quote_save``): Jedes ist ein Kalendertag.

``Invoices.InvoiceDate`` und ``Invoices.DeliveryDate`` (DATE) nehmen in SQLite jeden Wert, auch Text, eine Zahl und einen Wahrheitswert. Das Speichern über das Formular lässt nur zu, was die App überall als Tag liest
(``handlers._check_day``, ``server.period.parse_iso_date`` wie beim Buchungsdatum):

* **Ein Kalendertag** in der Form ``JJJJ-MM-TT`` (Jahr 1900–2200, auch der Schalttag) steht als Text so da, wie er kam.
* **Alles andere** (``übermorgen``, ``07.06.2026``, ``2026-02-30``, ein Zeitanteil, Leerraum, ein Jahr außerhalb, eine Zahl, ein Wahrheitswert, eine Liste, nur Leerraum) lehnt mit festem Satz des Felds ab (400), bevor etwas
  geschrieben oder eine Nummer vergeben ist – bei einer neuen Rechnung wie bei einem Entwurf, der schon da ist; der Satz nennt nie den Wert der Anfrage.
* **Fehlt ein Pflichtdatum ganz** (der Schlüssel, ``null``, ``''``), bleiben die Sätze der Anwesenheitsprüfung (``Pflichtfelder fehlen``, ``Leistungsdatum fehlt …``); sie läuft zuerst.
* **Die Reihenfolge:** Die Form kommt nach der Anwesenheitsprüfung und vor allem, was mit dem Datum rechnet – ``normalize_service_end`` (Ende des Leistungszeitraums), die Fälligkeit und ``_check_skonto``. Deren Sätze bleiben,
  wo sie bei brauchbaren Daten greifen.
* **Eine eingefrorene Rechnung** prüft ihr Rechnungsdatum nicht (gesperrt: der Wert geht roh in den Vergleich der Sperre, ein Altwert blockiert keine Berichtigung); ihr Leistungsdatum prüft die Berichtigung selbst
  (``Database.correct_invoice``).
* **Das Angebot** hat ein Angebotsdatum (Pflicht), „gültig bis“ und ein geplantes Leistungsdatum (beide freiwillig, ``test_quote_save_fields.py``, ``test_quote_service_period.py``).
* **Die Maske** schickt nur, was durchgeht (das echte Skript der Seite, in Node).

Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import contextlib
import json
import sqlite3

import pytest

import server.handlers as handlers
from db.invoice_versions import DELIVERY_DATE_MESSAGE
from db.invoices import PAYMENT_MEANS_INVALID, SERVICE_PERIOD_MESSAGE
from export.einvoice_model import (SKONTO_AFTER_DUE_MESSAGE, SKONTO_DAYS_MESSAGE, SKONTO_PAIR_MESSAGE, SKONTO_PERCENT_MESSAGE, SKONTO_POSITIVE_MESSAGE)
from tests.invoice_world import build_world, columns, make_invoice, make_payload, run_sql, save, save_raw, snapshot
from tests.test_invoice_save_due_date import LOCKED_PREFIX, MISSING, NO_SKONTO
from tests.test_mixed_tax_mask import NO_NODE, ONE_RATE, make_doc, page_of, run_mask, sent_payload
from tests.test_quote_save_fields import make_quote, quote_form, send

INVOICE_MESSAGE = 'Bitte ein gültiges Rechnungsdatum angeben.'
DELIVERY_MESSAGE = 'Bitte ein gültiges Leistungsdatum angeben.'
QUOTE_MESSAGE = 'Bitte ein gültiges Angebotsdatum angeben.'
PRESENCE_MESSAGE = 'Pflichtfelder fehlen'
NO_DELIVERY_MESSAGE = 'Leistungsdatum fehlt – Pflichtangabe nach § 14 UStG (Datum der Lieferung/Leistung).'

#: Echte Kalendertage: ein gewöhnlicher, der Schalttag (2024, 2028, 2000 – nicht 1900 und 2100), der erste und der letzte Tag des Fensters 1900–2200, Jahresanfang und -ende
VALID_DAYS = ['2026-06-07', '2024-02-29', '2028-02-29', '2000-02-29', '1900-01-01', '2200-12-31', '2026-01-01', '2026-12-31']
#: Kein Kalendertag in der Form ``JJJJ-MM-TT`` im Fenster 1900–2200: ein Wort, deutsche Schreibweise, Tage und Monate, die es nicht gibt (auch der 29.02. in 1900 und 2100), Zeitanteil, Leerraum
#: außen oder allein, ``fromisoformat`` liest auch ``20260607`` und ``2026-W23-7``, andere Ziffern, Jahr 0, Jahre außerhalb des Fensters, Wahrheitswerte, Zahlen, Listen und Objekte
UNUSABLE_DAYS = ['übermorgen', '07.06.2026', '2026-02-30', '2026-13-01', '2026-06-07T00:00', ' 2026-06-07', '1899-12-31', '2201-01-01', 20260607, True, [],
                 '2026-06-07 ', '2026-06-07\n', '2026-6-7', '20260607', '2026-W23-7', '２０２６-０６-０７', '0000-01-01', '9999-12-31', '1900-02-29', '2100-02-29', 'NaN-NaN-NaN',
                 '  ', ' ', False, 0, 1.5, {}, {'day': '2026-06-07'}]
LOCKED = ['sent', 'overdue', 'paid']


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    world = build_world(tmp_db)
    tmp_db.insert_number_range('invoice', 2026, 'R', current_number=0)
    tmp_db.insert_number_range('quote', 2026, 'A', current_number=0)
    return world


@pytest.fixture
def two_quotes(world):
    """Zwei Angebote (die IDs 1 und 2): Wer das falsche trifft, fällt auf."""
    return make_quote(world, '26A101'), make_quote(world, '26A102')


def invoice_form(world, **over):
    """Das Formular einer neuen Rechnung ohne Skonto, mit dem Vorschlag der Nummer (``numberSuggestion``): Das Speichern vergibt die Nummer aus dem Kreis – ein abgelehntes Speichern darf den Zähler
    nicht anfassen. ``MISSING``: der Schlüssel fehlt."""
    payload = make_payload(world, numberSuggestion='26R100', **{**NO_SKONTO, **over})
    return {key: value for key, value in payload.items() if value is not MISSING}


def cells(db, doc_id):
    """``(typeof, Wert)`` von Rechnungs- und Leistungsdatum, flach: ``(typeof, Wert, typeof, Wert)`` – direkt per SQL gelesen (bei einem Angebot ist das Angebotsdatum das erste Paar)."""
    with contextlib.closing(sqlite3.connect(db.db_name)) as con:
        return con.execute('SELECT typeof(InvoiceDate), InvoiceDate, typeof(DeliveryDate), DeliveryDate FROM Invoices WHERE ID = ?', (doc_id,)).fetchone()


# ── Rechnungsdatum ────────────────────────────────────────────────────────────

@pytest.mark.parametrize('day', VALID_DAYS)
def test_a_calendar_day_is_stored_as_the_invoice_date_it_came_as(world, day):
    answer = save(make_payload(world, invoiceDate=day, **NO_SKONTO))

    assert answer['success'] is True
    assert cells(world.db, answer['invoice_id'])[:2] == ('text', day)


@pytest.mark.parametrize('day', VALID_DAYS)
@pytest.mark.parametrize('status', ['draft', 'finalized'])
def test_a_calendar_day_is_stored_as_the_invoice_date_when_an_open_invoice_is_saved_again(world, status, day):
    invoice_id = make_invoice(world, status)

    answer = save(make_payload(world, invoiceId=invoice_id, invoiceDate=day, **NO_SKONTO))

    assert answer == {'success': True, 'invoice_id': invoice_id}
    assert cells(world.db, invoice_id)[:2] == ('text', day)


@pytest.mark.parametrize('day', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_invoice_date_is_refused_and_nothing_is_created(world, day):
    before = snapshot(world.db)

    raw = save_raw(invoice_form(world, invoiceDate=day))

    assert json.loads(raw) == {'success': False, 'error': INVOICE_MESSAGE}
    assert raw.status == 400
    assert world.db.fetch_invoices() == []
    assert snapshot(world.db) == before                      # auch keine Rechnungsnummer verbraucht: der Zähler des Kreises steht, wo er stand


@pytest.mark.parametrize('day', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_invoice_date_leaves_an_existing_draft_as_it_is(world, day):
    invoice_id = make_invoice(world, 'draft')
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, invoiceDate=day, paymentTerms='Zahlbar sofort', **NO_SKONTO))

    assert json.loads(raw) == {'success': False, 'error': INVOICE_MESSAGE}
    assert raw.status == 400
    assert snapshot(world.db) == before


def test_an_unusable_invoice_date_leaves_a_finalized_invoice_as_it_is_too(world):
    invoice_id = make_invoice(world, 'finalized')
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, invoiceDate='übermorgen', paymentTerms='Zahlbar sofort', **NO_SKONTO))

    assert json.loads(raw) == {'success': False, 'error': INVOICE_MESSAGE} and raw.status == 400
    assert snapshot(world.db) == before


@pytest.mark.parametrize('empty', [MISSING, None, ''], ids=repr)
def test_a_missing_invoice_date_keeps_the_sentence_of_the_presence_check(world, empty):
    before = snapshot(world.db)

    raw = save_raw(invoice_form(world, invoiceDate=empty))

    assert json.loads(raw) == {'success': False, 'error': PRESENCE_MESSAGE} and raw.status == 200
    assert snapshot(world.db) == before


# ── Leistungsdatum ────────────────────────────────────────────────────────────

@pytest.mark.parametrize('day', VALID_DAYS)
def test_a_calendar_day_is_stored_as_the_delivery_date_it_came_as(world, day):
    answer = save(make_payload(world, deliveryDate=day, **NO_SKONTO))

    assert answer['success'] is True
    assert cells(world.db, answer['invoice_id'])[2:] == ('text', day)


@pytest.mark.parametrize('day', VALID_DAYS)
@pytest.mark.parametrize('status', ['draft', 'finalized'])
def test_a_calendar_day_is_stored_as_the_delivery_date_when_an_open_invoice_is_saved_again(world, status, day):
    invoice_id = make_invoice(world, status)

    answer = save(make_payload(world, invoiceId=invoice_id, deliveryDate=day, **NO_SKONTO))

    assert answer == {'success': True, 'invoice_id': invoice_id}
    assert cells(world.db, invoice_id)[2:] == ('text', day)


@pytest.mark.parametrize('day', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_delivery_date_is_refused_and_nothing_is_created(world, day):
    before = snapshot(world.db)

    raw = save_raw(invoice_form(world, deliveryDate=day))

    assert json.loads(raw) == {'success': False, 'error': DELIVERY_MESSAGE}
    assert raw.status == 400
    assert world.db.fetch_invoices() == []
    assert snapshot(world.db) == before


@pytest.mark.parametrize('day', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_delivery_date_leaves_an_existing_draft_as_it_is(world, day):
    invoice_id = make_invoice(world, 'draft')
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, deliveryDate=day, paymentTerms='Zahlbar sofort', **NO_SKONTO))

    assert json.loads(raw) == {'success': False, 'error': DELIVERY_MESSAGE}
    assert raw.status == 400
    assert snapshot(world.db) == before


def test_an_unusable_delivery_date_leaves_a_finalized_invoice_as_it_is_too(world):
    invoice_id = make_invoice(world, 'finalized')
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, deliveryDate='übermorgen', paymentTerms='Zahlbar sofort', **NO_SKONTO))

    assert json.loads(raw) == {'success': False, 'error': DELIVERY_MESSAGE} and raw.status == 400
    assert snapshot(world.db) == before


@pytest.mark.parametrize('empty', [MISSING, None, ''], ids=repr)
def test_a_missing_delivery_date_keeps_the_sentence_of_the_presence_check(world, empty):
    before = snapshot(world.db)

    raw = save_raw(invoice_form(world, deliveryDate=empty))

    assert json.loads(raw) == {'success': False, 'error': NO_DELIVERY_MESSAGE} and raw.status == 200
    assert snapshot(world.db) == before


# ── Die Anwesenheitsprüfung läuft zuerst, dann die Form; beide vor allem, was mit dem Datum rechnet ───

@pytest.mark.parametrize('over, sentence', [
    ({'invoiceDate': MISSING, 'deliveryDate': 'übermorgen'}, PRESENCE_MESSAGE),
    ({'invoiceDate': 'übermorgen', 'deliveryDate': MISSING}, NO_DELIVERY_MESSAGE),
    ({'invoiceDate': 'übermorgen', 'deliveryDate': None}, NO_DELIVERY_MESSAGE),
    ({'invoiceDate': 'übermorgen', 'items': []}, 'Mindestens eine Position erforderlich'),
], ids=repr)
def test_the_presence_check_runs_before_the_form_of_the_dates(world, over, sentence):
    before = snapshot(world.db)

    raw = save_raw(invoice_form(world, **over))

    assert json.loads(raw) == {'success': False, 'error': sentence} and raw.status == 200
    assert snapshot(world.db) == before


# Mit Skonto, Ende des Leistungszeitraums, Zahlungsart oder Fälligkeit daneben ändert sich der Satz nicht: Die Form der beiden Daten wird zuerst geprüft (das Formular von ``make_payload`` trägt 2 % in 7 Tagen).
# ``_check_skonto`` und ``normalize_service_end`` sagten dazu früher etwas anderes, oder – bei einem Datum weit hinter dem Kalender – ``skonto_until`` nichts.
@pytest.mark.parametrize('over, sentence', [
    ({'invoiceDate': 'übermorgen'}, INVOICE_MESSAGE),
    ({'invoiceDate': '07.06.2026', 'dueDate': None}, INVOICE_MESSAGE),
    ({'invoiceDate': '2026-13-45'}, INVOICE_MESSAGE),
    ({'invoiceDate': '9999-12-30', 'dueDate': '9999-12-31'}, INVOICE_MESSAGE),
    ({'invoiceDate': 'übermorgen', 'discountPercentage': 2.333}, INVOICE_MESSAGE),
    ({'invoiceDate': 'übermorgen', 'discountDays': 400}, INVOICE_MESSAGE),
    ({'invoiceDate': 'übermorgen', 'dueDate': 'übermorgen'}, INVOICE_MESSAGE),
    ({'invoiceDate': 'übermorgen', 'paymentMeans': '99'}, INVOICE_MESSAGE),
    ({'invoiceDate': 'übermorgen', 'deliveryDate': 'abc'}, INVOICE_MESSAGE),                  # beide unbrauchbar: das Rechnungsdatum zuerst
    ({'deliveryDate': 'abc', 'serviceDateEnd': '2026-06-30'}, DELIVERY_MESSAGE),              # früher: „Ein Leistungszeitraum braucht das Leistungsdatum als Beginn.“
    ({'deliveryDate': 'abc', 'serviceDateEnd': 'xyz'}, DELIVERY_MESSAGE),
    ({'deliveryDate': 'abc', 'paymentMeans': '99'}, DELIVERY_MESSAGE),
    ({'deliveryDate': 'abc', 'dueDate': 'übermorgen'}, DELIVERY_MESSAGE),
    ({'deliveryDate': 'abc', 'discountPercentage': 2.333}, DELIVERY_MESSAGE),
    ({'deliveryDate': 'abc', 'discountDays': 400}, DELIVERY_MESSAGE),
], ids=repr)
def test_the_form_of_the_dates_is_checked_before_everything_that_computes_with_them(world, over, sentence):
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, numberSuggestion='26R100', **over))

    assert json.loads(raw) == {'success': False, 'error': sentence} and raw.status == 400
    assert world.db.fetch_invoices() == []
    assert snapshot(world.db) == before


FREE_ITEM = {'position': 1, 'quantity': 1, 'unit': 'C62', 'description': 'Gratisprobe', 'unitPrice': 0, 'taxRate': 19}


@pytest.mark.parametrize('over, sentence', [
    ({'dueDate': '2026-06-10'}, SKONTO_AFTER_DUE_MESSAGE),                    # Formular mit 2 % in 7 Tagen: die Frist endet am 14.06., nach der Fälligkeit
    ({'dueDate': '2026-06-07'}, SKONTO_AFTER_DUE_MESSAGE),
    ({'discountPercentage': 2.333}, SKONTO_PERCENT_MESSAGE),
    ({'discountDays': 400}, SKONTO_DAYS_MESSAGE),
    ({'discountDays': None}, SKONTO_PAIR_MESSAGE),
    ({'items': [FREE_ITEM]}, SKONTO_POSITIVE_MESSAGE),
], ids=repr)
def test_the_sentences_of_the_skonto_check_stay_where_they_apply_with_usable_dates(world, over, sentence):
    raw = save_raw(make_payload(world, numberSuggestion='26R100', invoiceDate='2026-06-07', deliveryDate='2026-06-05', **over))

    assert json.loads(raw) == {'success': False, 'error': sentence} and raw.status == 200
    assert world.db.fetch_invoices() == []


def test_a_skonto_that_fits_is_saved_with_usable_dates(world):
    answer = save(make_payload(world, numberSuggestion='26R100', invoiceDate='2024-02-29', deliveryDate='2024-02-28', dueDate='2024-03-14'))     # 7 Tage ab dem Schalttag: 07.03.

    assert answer['success'] is True


@pytest.mark.parametrize('over, sentence', [
    ({'serviceDateEnd': '2026-06-04'}, SERVICE_PERIOD_MESSAGE),               # das Leistungsdatum von ``make_payload`` ist der 05.06.
    ({'serviceDateEnd': 'xyz'}, SERVICE_PERIOD_MESSAGE),
    ({'paymentMeans': '99'}, PAYMENT_MEANS_INVALID),
], ids=repr)
def test_the_sentences_of_the_period_and_the_payment_means_stay_with_usable_dates(world, over, sentence):
    raw = save_raw(invoice_form(world, **over))

    assert json.loads(raw) == {'success': False, 'error': sentence} and raw.status == 400
    assert world.db.fetch_invoices() == []


def test_a_period_with_usable_dates_is_saved(world):
    answer = save(invoice_form(world, serviceDateEnd='2026-06-30'))

    assert answer['success'] is True


def test_the_sentences_never_name_the_value_of_the_request(world):
    for field, message in (('invoiceDate', INVOICE_MESSAGE), ('deliveryDate', DELIVERY_MESSAGE)):
        answer = save(invoice_form(world, **{field: 'GEHEIMER-WERT-4711'}))

        assert answer == {'success': False, 'error': message}
        assert '4711' not in json.dumps(answer)


def test_a_refused_save_does_not_use_up_the_number_and_the_next_one_gets_it(world):
    """Die Gegenprobe zu den Tests oben: Der Vorschlag der Nummer wird beim Speichern vergeben – ein abgelehntes Speichern lässt ihn für das nächste."""
    assert save_raw(invoice_form(world, invoiceDate='übermorgen')).status == 400
    assert save_raw(invoice_form(world, deliveryDate='übermorgen')).status == 400

    first = save(invoice_form(world))

    assert first['success'] is True and first['invoice_number'] == '26R001'


# ── Eine eingefrorene Rechnung ────────────────────────────────────────────────

#: Altbestand: nur die SQL-Konsole oder eine zurückgespielte Sicherung schreibt so etwas; der Zeitanteil und die Zahl stehen, wie die Spalte sie nimmt
OLD_VALUES = ['übermorgen', '07.06.2026', '2026-02-30', '2026-06-07T00:00:00', ' 2026-06-07', 20260607]


@pytest.mark.parametrize('status', LOCKED)
@pytest.mark.parametrize('old', OLD_VALUES, ids=repr)
def test_a_sent_invoice_with_an_old_unusable_invoice_date_is_still_corrected(world, status, old):
    invoice_id = make_invoice(world, status)
    run_sql(world.db, 'UPDATE Invoices SET InvoiceDate = ? WHERE ID = ?', old, invoice_id)
    stored = cells(world.db, invoice_id)

    # das Formular schickt den gespeicherten Wert unverändert zurück und ändert nur den Zahlungshinweis
    answer = save(make_payload(world, invoiceId=invoice_id, documentVersion=1, invoiceDate=old, paymentTerms='Zahlbar sofort'))

    assert answer == {'success': True, 'invoice_id': invoice_id, 'documentVersion': 2}
    assert cells(world.db, invoice_id) == stored                            # geschrieben wird das Rechnungsdatum nie
    assert columns(world.db, invoice_id)['PaymentTerms'] == 'Zahlbar sofort'


@pytest.mark.parametrize('old', OLD_VALUES, ids=repr)
def test_a_sent_invoice_sent_back_unchanged_with_an_old_invoice_date_does_not_count_as_changed(world, old):
    invoice_id = make_invoice(world, 'sent')
    run_sql(world.db, 'UPDATE Invoices SET InvoiceDate = ? WHERE ID = ?', old, invoice_id)
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, invoiceDate=old))

    assert json.loads(raw) == {'success': True, 'invoice_id': invoice_id} and raw.status == 200
    assert snapshot(world.db) == before                                     # weder Fassung noch Protokoll


@pytest.mark.parametrize('day', ['2026-06-08', 'übermorgen', True, [], 20260608], ids=repr)
def test_a_changed_invoice_date_of_a_sent_invoice_is_refused_by_the_lock_not_by_the_check(world, day):
    invoice_id = make_invoice(world, 'sent')
    before = snapshot(world.db)

    raw = save_raw(make_payload(world, invoiceId=invoice_id, documentVersion=1, invoiceDate=day))

    answer = json.loads(raw)
    assert raw.status == 409 and answer['success'] is False
    assert answer['error'].startswith(LOCKED_PREFIX) and INVOICE_MESSAGE not in answer['error']
    assert snapshot(world.db) == before


@pytest.mark.parametrize('status', LOCKED)
def test_a_sent_invoice_with_an_old_unusable_delivery_date_is_still_corrected_when_it_stays_as_it_is(world, status):
    invoice_id = make_invoice(world, status)
    run_sql(world.db, 'UPDATE Invoices SET DeliveryDate = ? WHERE ID = ?', 'übermorgen', invoice_id)

    answer = save(make_payload(world, invoiceId=invoice_id, documentVersion=1, deliveryDate='übermorgen', paymentTerms='Zahlbar sofort'))

    assert answer == {'success': True, 'invoice_id': invoice_id, 'documentVersion': 2}
    assert cells(world.db, invoice_id)[2:] == ('text', 'übermorgen')
    assert columns(world.db, invoice_id)['PaymentTerms'] == 'Zahlbar sofort'


@pytest.mark.parametrize('day', ['übermorgen', '07.06.2026', '2026-02-30', '2201-01-01', 20260607, True, []], ids=repr)
def test_a_changed_unusable_delivery_date_of_a_sent_invoice_is_refused_by_the_correction_itself(world, day):
    """Das Leistungsdatum einer eingefrorenen Rechnung prüft ``Database.correct_invoice`` mit ihrem Satz (400), nicht das Speichern – mit und ohne die Positionen im Formular."""
    invoice_id = make_invoice(world, 'sent')
    before = snapshot(world.db)

    full = save_raw(make_payload(world, invoiceId=invoice_id, documentVersion=1, deliveryDate=day))
    open_fields = save_raw({'invoiceId': invoice_id, 'documentVersion': 1, 'deliveryDate': day})

    for raw in (full, open_fields):
        assert raw.status == 400 and json.loads(raw) == {'success': False, 'error': DELIVERY_DATE_MESSAGE}
    assert snapshot(world.db) == before


@pytest.mark.parametrize('day', ['2024-02-29', '1900-01-01', '2200-12-31'])
def test_a_changed_usable_delivery_date_of_a_sent_invoice_is_a_correction(world, day):
    invoice_id = make_invoice(world, 'sent')

    answer = save(make_payload(world, invoiceId=invoice_id, documentVersion=1, deliveryDate=day))

    assert answer == {'success': True, 'invoice_id': invoice_id, 'documentVersion': 2}
    assert cells(world.db, invoice_id)[2:] == ('text', day)


# ── Angebotsdatum ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize('day', VALID_DAYS)
def test_a_calendar_day_is_stored_as_the_quote_date_it_came_as(world, day):
    answer, status = send(quote_form(world, quoteDate=day, quoteNumber='26A100', numberSuggestion=None))

    assert status == 200 and answer['success'] is True
    assert cells(world.db, answer['quote_id'])[:2] == ('text', day)


@pytest.mark.parametrize('day', VALID_DAYS)
def test_a_calendar_day_is_stored_as_the_quote_date_when_a_quote_is_saved_again(world, two_quotes, day):
    answer, status = send(quote_form(world, quoteId=2, quoteNumber='26A102', numberSuggestion=None, quoteDate=day))

    assert (answer, status) == ({'success': True, 'quote_id': 2}, 200)
    assert cells(world.db, 2)[:2] == ('text', day)


@pytest.mark.parametrize('day', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_quote_date_is_refused_and_nothing_is_created(world, two_quotes, day):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, quoteDate=day))

    assert (answer, status) == ({'success': False, 'error': QUOTE_MESSAGE}, 400)
    assert snapshot(world.db) == before                       # auch keine Angebotsnummer verbraucht: der Zähler des Kreises steht, wo er stand


@pytest.mark.parametrize('day', UNUSABLE_DAYS, ids=repr)
def test_an_unusable_quote_date_leaves_an_existing_quote_as_it_is(world, two_quotes, day):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, quoteId=2, quoteNumber='26A102', numberSuggestion=None, quoteDate=day, introText='neu'))

    assert (answer, status) == ({'success': False, 'error': QUOTE_MESSAGE}, 400)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('empty', [MISSING, None, ''], ids=repr)
def test_a_missing_quote_date_keeps_the_sentence_of_the_presence_check(world, two_quotes, empty):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, quoteDate=empty))

    assert (answer, status) == ({'success': False, 'error': PRESENCE_MESSAGE}, 200)
    assert snapshot(world.db) == before


@pytest.mark.parametrize('over, sentence', [
    ({'quoteDate': MISSING, 'validUntil': 'übermorgen'}, PRESENCE_MESSAGE),
    ({'quoteDate': 'übermorgen', 'items': []}, 'Mindestens eine Position erforderlich'),
], ids=repr)
def test_the_presence_check_of_the_quote_runs_before_the_form_of_the_dates(world, two_quotes, over, sentence):
    before = snapshot(world.db)

    answer, status = send(quote_form(world, **over))

    assert (answer, status) == ({'success': False, 'error': sentence}, 200)
    assert snapshot(world.db) == before


def test_the_quote_date_is_checked_before_valid_until(world, two_quotes):
    """Zwei unbrauchbare Daten: das Angebotsdatum zuerst; mit brauchbarem Angebotsdatum sagt „gültig bis“ weiter seinen eigenen Satz."""
    both, _status = send(quote_form(world, quoteDate='übermorgen', validUntil='übermorgen'))
    only_valid_until, status = send(quote_form(world, validUntil='übermorgen'))

    assert both == {'success': False, 'error': QUOTE_MESSAGE}
    assert status == 400 and only_valid_until == {'success': False, 'error': 'Bitte ein gültiges Datum für „gültig bis“ angeben oder das Feld leer lassen.'}


@pytest.mark.parametrize('empty', [MISSING, None, '', '  '], ids=repr)
def test_an_empty_valid_until_stays_allowed_next_to_a_usable_quote_date(world, empty):
    """Freiwillig ist beim Angebot nur „gültig bis“ (``test_quote_save_fields.py``): Leer bleibt erlaubt, das Angebotsdatum ist Pflicht."""
    answer, status = send(quote_form(world, quoteDate='2026-06-07', validUntil=empty))

    assert status == 200 and answer['success'] is True


def test_a_quote_checks_a_delivery_date_it_is_given(world, two_quotes):
    """Das geplante Leistungsdatum des Angebots ist freiwillig (``test_quote_service_period.py``); ist eines da, gilt dasselbe wie bei der Rechnung: ein Kalendertag."""
    before = snapshot(world.db)

    answer, status = send(quote_form(world, deliveryDate='übermorgen'))

    assert (answer, status) == ({'success': False, 'error': DELIVERY_MESSAGE}, 400)
    assert snapshot(world.db) == before


def test_the_sentence_of_the_quote_never_names_the_value_of_the_request(world):
    answer, _status = send(quote_form(world, quoteDate='GEHEIMER-WERT-4711'))

    assert answer == {'success': False, 'error': QUOTE_MESSAGE}


def test_a_refused_quote_does_not_use_up_the_number_and_the_next_one_gets_it(world):
    assert send(quote_form(world, quoteDate='übermorgen'))[1] == 400

    answer, status = send(quote_form(world))

    assert status == 200 and answer['success'] is True
    with contextlib.closing(sqlite3.connect(world.db.db_name)) as con:
        assert con.execute('SELECT InvoiceNumber FROM Invoices WHERE ID = ?', (answer['quote_id'],)).fetchone() == ('26A001',)


# ── Die Maske schickt nur, was durchgeht ───────────────────────────────────────

@NO_NODE
def test_the_dates_of_a_loaded_invoice_go_through(world, tmp_path):
    invoice_id = make_doc('invoice', world, ONE_RATE, mixed=False)

    payload = sent_payload(run_mask(tmp_path, page_of('invoice', world, invoice_id), 'invoice', 'saveInvoice();'), 'invoice')

    assert payload['invoiceDate'] == '2026-06-07' and payload['deliveryDate'] == '2026-06-05'
    assert json.loads(handlers.handle_invoice_save(json.dumps(payload).encode())) == {
        'success': True, 'invoice_id': invoice_id, 'loadedState': world.db.invoice_state(invoice_id)}
    assert cells(world.db, invoice_id) == ('text', '2026-06-07', 'text', '2026-06-05')


@NO_NODE
def test_the_dates_the_mask_sends_for_a_leap_day_go_through(world, tmp_path):
    invoice_id = make_doc('invoice', world, ONE_RATE, mixed=False)
    program = "$('invoice_date').value = '2024-02-29'; $('delivery_date').value = '2024-02-29'; saveInvoice();"

    payload = sent_payload(run_mask(tmp_path, page_of('invoice', world, invoice_id), 'invoice', program), 'invoice')

    assert payload['invoiceDate'] == '2024-02-29' and payload['deliveryDate'] == '2024-02-29'
    assert json.loads(handlers.handle_invoice_save(json.dumps(payload).encode())) == {
        'success': True, 'invoice_id': invoice_id, 'loadedState': world.db.invoice_state(invoice_id)}
    assert cells(world.db, invoice_id) == ('text', '2024-02-29', 'text', '2024-02-29')


@NO_NODE
def test_the_date_of_a_loaded_quote_goes_through(world, tmp_path):
    quote_id = make_doc('quote', world, ONE_RATE, mixed=False)

    payload = sent_payload(run_mask(tmp_path, page_of('quote', world, quote_id), 'quote', 'saveQuote();'), 'quote')

    assert payload['quoteDate'] == '2026-06-07'
    assert send(payload) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert cells(world.db, quote_id)[:2] == ('text', '2026-06-07')


@NO_NODE
def test_the_date_the_mask_sends_for_a_quote_on_a_leap_day_goes_through(world, tmp_path):
    quote_id = make_doc('quote', world, ONE_RATE, mixed=False)

    payload = sent_payload(run_mask(tmp_path, page_of('quote', world, quote_id), 'quote', "$('quote_date').value = '2024-02-29'; saveQuote();"), 'quote')

    assert payload['quoteDate'] == '2024-02-29'
    assert send(payload) == ({'success': True, 'quote_id': quote_id, 'loadedState': world.db.invoice_state(quote_id)}, 200)
    assert cells(world.db, quote_id)[:2] == ('text', '2024-02-29')
