# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Das Zahlungsziel 0 („sofort fällig“) der Rechnungsmaske (``server/pages_invoice.py``).

Ein Zahlungsziel von 0 Tagen ist erlaubt: Die Fälligkeit ist dann das Rechnungsdatum. Der Server nimmt sie an (``handlers._invoice_fields`` liest nur ``dueDate``) und schreibt das
Zahlungsziel beim Bearbeiten als Tage zwischen Rechnungsdatum und Fälligkeit ins Feld; die Maske zeigt und sendet dieselbe Fälligkeit: ``readPaymentTermDays`` liest das Feld – eine lesbare
ganze Zahl, auch 0, bleibt, ein leeres oder unlesbares Feld ist 14 (die Vorgabe der Maske) –, und die Anzeige (``updatePaymentDueDate``) und das Speichern (``saveInvoice``, der Rückfall bei
geleerter Fälligkeit) rechnen beide über ``dueDateAfter``. Die rechnet in UTC, weil ``new Date('JJJJ-MM-TT')`` Mitternacht UTC ist: mit Ortszeit ergäbe ein Zahlungsziel 0 westlich von UTC den
Vortag und ein Ziel über den Beginn der Sommerzeit des Ortes einen Tag zu früh.

Geprüft wird in drei Schichten:

* der Server: eine Fälligkeit am Rechnungsdatum wird gespeichert, ein Skonto dazu lehnt die Skonto-Regel ab, die Seiten (Bearbeiten, versendete Rechnung, Kopie, Ersatzrechnung) zeigen die 0 im Feld,
  PDF und E-Rechnung tragen die Fälligkeit;
* die Maske in Node (das Skript der Seite, das echte), in mehreren Zeitzonen des Browsers: eingetippt 0 zeigt und sendet das Rechnungsdatum, ein leeres Feld ist 14 Tage, Monats- und Jahreswechsel,
  Ziele über den Beginn und das Ende der Sommerzeit, Anzeige und Rückfall liefern für jeden Tag dasselbe Datum wie die Kalenderrechnung, eine geladene Rechnung behält Zahlungsziel und Fälligkeit
  beim Speichern;
* statisch: nur ``readPaymentTermDays`` liest das Feld und kennt keine ``||``-Vorgabe, ``dueDateAfter`` rechnet nie in Ortszeit, und beide Wege gehen darüber.

Die Tests mit Node überspringen sich ohne Node. Alle Namen, Adressen und Nummern sind erfundene Testwerte.
"""
import datetime
import json
import pathlib
import re
import xml.etree.ElementTree as ET

import pytest

import server.handlers as handlers
from export.cii_invoice import NS as CII_NS
from export.einvoice_model import SKONTO_AFTER_DUE_MESSAGE
from export.invoice_files import generate_invoice_documents
from server.pages_invoice import PageInvoice
from tests.dom_helpers import Dom
from tests.invoice_world import build_world, columns, force_status, make_payload, save
from tests.test_invoice_quantity_zero import CBC, RAM, embedded_cii
from tests.test_mixed_tax_mask import NO_NODE, ONE_RATE, extract_function, make_doc, page_of, page_script, run_mask, sent_payload

USER = 'anna'
DAY = datetime.date(2026, 8, 1)                  # der Tag, den Stornierung und Ersatzrechnung als „heute“ nehmen – fest, nie die Uhr
INVOICE_DAY = '2026-06-07'                       # das Rechnungsdatum von ``make_payload``
NO_SKONTO = {'discountPercentage': None, 'discountDays': None}            # mit Skonto lässt die Frist keine Fälligkeit am Rechnungsdatum zu
UDT = '{' + CII_NS['udt'] + '}'


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: tmp_db)
    world = build_world(tmp_db)
    tmp_db.insert_number_range('invoice', 2026, 'R', current_number=0)
    return world


# ── Hilfen ───────────────────────────────────────────────────────────────────

def invoice_with_due(world, due):
    """Eine Rechnung (Rechnungsdatum ``INVOICE_DAY``, ohne Skonto) mit dieser Fälligkeit über den Speicherweg der Maske anlegen."""
    return make_doc('invoice', world, ONE_RATE, mixed=False, dueDate=due, **NO_SKONTO)


def term_fields(html):
    """Was die Seite in die Felder schreibt: ``(value von „Zahlungsziel“, value von „Fälligkeitsdatum“)``."""
    dom = Dom(html)
    return dom.one('input', id='payment_term_days')['value'], dom.one('input', id='payment_due_date')['value']


# ── 1. Der Server ────────────────────────────────────────────────────────────

def test_a_due_date_at_the_invoice_date_is_saved_as_it_is(world):
    invoice_id = invoice_with_due(world, INVOICE_DAY)

    row = columns(world.db, invoice_id)
    assert (row['InvoiceDate'], row['PaymentDueDate']) == (INVOICE_DAY, INVOICE_DAY)


@pytest.mark.parametrize('percent, days', [(2, 7), (2, 1), (0.5, 365)])
def test_a_skonto_with_a_due_date_at_the_invoice_date_is_refused_by_the_skonto_rule(world, percent, days):
    answer = save(make_payload(world, dueDate=INVOICE_DAY, discountPercentage=percent, discountDays=days))

    assert answer == {'success': False, 'error': SKONTO_AFTER_DUE_MESSAGE}
    assert world.db.fetch_invoices() == []


@pytest.mark.parametrize('due, term', [(INVOICE_DAY, '0'), ('2026-06-21', '14'), ('2026-07-07', '30'), (None, '14')])
def test_the_edit_page_shows_the_term_as_the_days_from_the_invoice_date_to_the_due_date(world, due, term):
    invoice_id = invoice_with_due(world, due)

    assert term_fields(page_of('invoice', world, invoice_id)) == (term, due or '')        # ohne Fälligkeit: die Vorgabe, die Fälligkeit rechnet die Maske


def test_a_new_invoice_starts_with_the_default_term_of_14_days(world):
    assert term_fields(page_of('invoice', world)) == ('14', '')


def test_a_sent_invoice_shows_the_zero_too_in_a_locked_field(world):
    invoice_id = invoice_with_due(world, INVOICE_DAY)
    force_status(world.db, invoice_id, 'sent')

    html = page_of('invoice', world, invoice_id)

    assert term_fields(html) == ('0', INVOICE_DAY)
    assert 'disabled' in Dom(html).one('input', id='payment_term_days')


def test_a_copy_of_an_invoice_carries_the_term_over_and_leaves_the_due_date_to_the_mask(world):
    invoice_id = invoice_with_due(world, INVOICE_DAY)

    html = PageInvoice(world.db, {}, copy_from=invoice_id)

    assert 'Kopie von 26R100' in html                                        # das Formular einer Kopie, nicht das leere
    assert term_fields(html) == ('0', '')                                    # das Fälligkeitsdatum der Quelle ist verbraucht: Die Maske rechnet es aus dem neuen Rechnungsdatum


@pytest.mark.parametrize('due, term, replacement_due', [(INVOICE_DAY, '0', DAY.isoformat()), ('2026-06-21', '14', '2026-08-15')])
def test_the_replacement_invoice_keeps_the_term_and_starts_it_at_its_own_invoice_date(world, due, term, replacement_due):
    db = world.db
    invoice_id = invoice_with_due(world, due)
    force_status(db, invoice_id, 'sent')
    storno = db.cancel_invoice(invoice_id, '2026-07-01', USER, today=DAY)
    assert storno.ok is True, storno.message
    replacement = db.create_replacement_draft(invoice_id, USER, today=DAY)
    assert replacement.ok is True, replacement.message

    row = columns(db, replacement.invoice_id)
    assert (row['InvoiceDate'], row['PaymentDueDate']) == (DAY.isoformat(), replacement_due)
    assert term_fields(page_of('invoice', world, replacement.invoice_id)) == (term, replacement_due)


def cii_due_date(xml):
    """Die Fälligkeit der CII (Factur-X): ``ram:SpecifiedTradePaymentTerms/ram:DueDateDateTime``."""
    return ET.fromstring(xml).find(f'.//{RAM}SpecifiedTradePaymentTerms/{RAM}DueDateDateTime/{UDT}DateTimeString').text


@pytest.mark.parametrize('due, in_cii, in_ubl', [(INVOICE_DAY, '20260607', '2026-06-07'), ('2026-06-21', '20260621', '2026-06-21')])
def test_the_pdf_and_the_e_invoice_carry_a_due_date_at_the_invoice_date_like_any_other(world, due, in_cii, in_ubl):
    invoice_id = invoice_with_due(world, due)

    result = generate_invoice_documents(world.db, invoice_id, with_xml=True)

    assert result['error'] is None, result                                    # nichts fehlt, auch durch die 0 nicht
    assert pathlib.Path(result['pdf_path']).read_bytes().startswith(b'%PDF')
    assert cii_due_date(embedded_cii(result['pdf_path'])) == in_cii           # CII im PDF
    assert ET.parse(result['xml_path']).getroot().find(f'{CBC}DueDate').text == in_ubl     # UBL


# ── 2. Die Maske ─────────────────────────────────────────────────────────────

# Die Zeitzonen des Browsers: Berlin (Sommerzeit), UTC, Los Angeles (westlich von UTC, Sommerzeit), Sydney (Sommerzeit auf der Südhalbkugel: Beginn im Oktober), eine sehr westliche (UTC−11) und eine
# sehr östliche (UTC+14)
ZONES = ['Europe/Berlin', 'UTC', 'America/Los_Angeles', 'Australia/Sydney', 'Pacific/Pago_Pago', 'Pacific/Kiritimati']

# ``(Rechnungsdatum, was ins Zahlungsziel getippt wird, die Fälligkeit, die die Maske zeigt und sendet, die gesendeten Tage)``. Ein Zahlenfeld liefert im Browser nur eine Zahl oder nichts;
# die Attrappe gibt den Text weiter – ``2.5`` liest ``parseInt`` als 2, eine negative Zahl bleibt, wie sie ist.
TERM_CASES = [
    ('2026-08-01', '0', '2026-08-01', 0),                                     # sofort fällig: die Fälligkeit ist das Rechnungsdatum
    ('2026-12-31', '0', '2026-12-31', 0),                                     # auch am Jahresende
    ('2028-02-29', '0', '2028-02-29', 0),                                     # und am Schalttag
    ('2026-03-29', '0', '2026-03-29', 0),                                     # und an den Tagen der Zeitumstellung in Europa und den USA
    ('2026-10-25', '0', '2026-10-25', 0),
    ('2026-03-08', '0', '2026-03-08', 0),
    ('2026-11-01', '0', '2026-11-01', 0),
    ('2026-08-01', '', '2026-08-15', 14),                                     # leer: die Vorgabe der Maske, 14 Tage
    ('2026-08-01', 'abc', '2026-08-15', 14),                                  # unlesbar ebenso
    ('2026-08-01', '14', '2026-08-15', 14),
    ('2026-08-01', '30', '2026-08-31', 30),
    ('2026-01-25', '30', '2026-02-24', 30),                                   # Monatswechsel
    ('2026-12-20', '30', '2027-01-19', 30),                                   # Jahreswechsel
    ('2026-12-31', '1', '2027-01-01', 1),
    ('2028-02-28', '1', '2028-02-29', 1),                                     # Schaltjahr
    ('2028-02-28', '2', '2028-03-01', 2),
    ('2026-08-10', '-5', '2026-08-05', -5),                                   # eine negative Zahl bleibt, wie sie ist
    ('2026-08-10', '2.5', '2026-08-12', 2),                                   # eine Kommazahl wird abgeschnitten
]
# Ziele über eine Zeitumstellung – ein Tag bleibt ein Tag. Sommerzeit 2026: Europa 29.3. bis 25.10., USA 8.3. bis 1.11., Sydney 5.4. (Ende) und 4.10. (Beginn)
OVER_CLOCK_CHANGES = [
    ('2026-03-01', '14', '2026-03-15', 14),                                   # über den Beginn in den USA
    ('2026-03-16', '14', '2026-03-30', 14),                                   # über den Beginn in Europa
    ('2026-03-30', '14', '2026-04-13', 14),                                   # über das Ende in Sydney
    ('2026-09-28', '14', '2026-10-12', 14),                                   # über den Beginn in Sydney (Oktober)
    ('2026-10-10', '30', '2026-11-09', 30),                                   # über das Ende in Europa und den USA (Oktober/November)
    ('2026-10-20', '14', '2026-11-03', 14),
    ('2026-01-01', '365', '2027-01-01', 365),                                 # über beide
]


def term_mask(tmp_path, html, program, zone):
    """Die Maske der Rechnung in Node (``run_mask``) in der Zeitzone ``zone`` des Browsers, dazu ``updatePaymentDueDate`` samt dem, was die Seite beim Laden damit tut
    (zwei Zuhörer und die erste Berechnung – die Zeilen stehen im Skript der Seite, ``term_mask`` prüft es)."""
    _dom, main, _mix = page_script(html, 'invoice')
    wiring = ("document.getElementById('invoice_date').addEventListener('change', updatePaymentDueDate);",
              "document.getElementById('payment_term_days').addEventListener('input', updatePaymentDueDate);",
              'updatePaymentDueDate();')
    for line in wiring:
        assert line in main, line
    return run_mask(tmp_path, html, 'invoice', extract_function(main, 'updatePaymentDueDate') + '\n' + '\n'.join(wiring) + '\n' + program, zone=zone)


def typing_program(cases):
    """Zu jedem Fall das Rechnungsdatum setzen und das Zahlungsziel eintippen (wie ein Nutzer: erst das Datum, dann die Tage), lesen, was die Maske als Fälligkeit zeigt, und speichern."""
    return ("var shown = []; " + json.dumps([[day, text] for day, text, *_ in cases])
            + ".forEach(function (c) { $('invoice_date').value = c[0]; fire($('invoice_date'), 'change'); type($('payment_term_days'), c[1]); "
              "shown.push($('payment_due_date').value); saveInvoice(); }); emit('shown', shown);")


def clearing_program(cases):
    """Zu jedem Fall Rechnungsdatum und Zahlungsziel setzen, die Fälligkeit leeren (der Nutzer hat das Feld gelöscht) und speichern: Die Maske rechnet sie dann beim Speichern."""
    return (json.dumps([[day, text] for day, text, *_ in cases])
            + ".forEach(function (c) { $('invoice_date').value = c[0]; $('payment_term_days').value = c[1]; $('payment_due_date').value = ''; saveInvoice(); });")


@NO_NODE
@pytest.mark.parametrize('zone', ZONES)
def test_what_is_typed_into_the_term_is_shown_and_sent_as_the_same_due_date(world, tmp_path, zone):
    cases = TERM_CASES + OVER_CLOCK_CHANGES
    html = page_of('invoice', world, invoice_with_due(world, '2026-06-21'))

    out = term_mask(tmp_path, html, typing_program(cases), zone)

    assert len(out['sent']) == len(cases), out['messages']
    assert out['shown'] == [due for _day, _text, due, _days in cases]
    assert [(sent['dueDate'], sent['paymentTermsDays']) for sent in out['sent']] == [(due, days) for _day, _text, due, days in cases]


@NO_NODE
@pytest.mark.parametrize('zone', ZONES)
def test_with_the_due_date_cleared_the_mask_computes_the_same_due_date_when_saving(world, tmp_path, zone):
    cases = TERM_CASES + OVER_CLOCK_CHANGES
    html = page_of('invoice', world, invoice_with_due(world, '2026-06-21'))

    out = term_mask(tmp_path, html, clearing_program(cases), zone)

    assert len(out['sent']) == len(cases), out['messages']
    assert [(sent['dueDate'], sent['paymentTermsDays']) for sent in out['sent']] == [(due, days) for _day, _text, due, days in cases]


# Jeder Tag von 2026 und die Tage um den Schalttag 2028, mit drei Zielen – feste Daten, nie die Uhr
SWEEP_DAYS = [(datetime.date(2026, 1, 1) + datetime.timedelta(days=n)).isoformat() for n in range(365)] + ['2028-02-27', '2028-02-28', '2028-02-29', '2028-03-01']
SWEEP_TERMS = ['0', '14', '30']


@NO_NODE
@pytest.mark.parametrize('zone', ZONES)
def test_the_display_and_the_save_give_the_same_due_date_for_every_day_and_it_is_the_calendar_date(world, tmp_path, zone):
    cases = [[day, term] for day in SWEEP_DAYS for term in SWEEP_TERMS]
    html = page_of('invoice', world, invoice_with_due(world, '2026-06-21'))
    program = ("var shown = []; " + json.dumps(cases)
               + ".forEach(function (c) { $('invoice_date').value = c[0]; fire($('invoice_date'), 'change'); type($('payment_term_days'), c[1]); "
                 "shown.push($('payment_due_date').value); $('payment_due_date').value = ''; saveInvoice(); }); emit('shown', shown);")

    out = term_mask(tmp_path, html, program, zone)

    expected = [(datetime.date.fromisoformat(day) + datetime.timedelta(days=int(term))).isoformat() for day, term in cases]
    assert len(out['sent']) == len(cases), out['messages']
    assert out['shown'] == expected                                           # die Anzeige
    assert [sent['dueDate'] for sent in out['sent']] == expected              # und der Rückfall beim Speichern (die Fälligkeit war geleert): dasselbe Datum


@NO_NODE
def test_a_term_too_large_to_compute_leaves_the_due_date_empty_and_nothing_with_nan_is_sent(world, tmp_path):
    html = page_of('invoice', world, invoice_with_due(world, '2026-06-21'))
    program = "$('invoice_date').value = '2026-08-01'; type($('payment_term_days'), '99999999999'); emit('shown', $('payment_due_date').value); saveInvoice();"

    out = term_mask(tmp_path, html, program, 'Europe/Berlin')

    assert out['shown'] == ''
    assert sent_payload(out, 'invoice')['dueDate'] == ''                       # nie ``NaN-NaN-NaN``: Was sich nicht rechnen lässt, bleibt leer


@NO_NODE
@pytest.mark.parametrize('zone', ZONES)
@pytest.mark.parametrize('due, term', [(INVOICE_DAY, '0'), ('2026-06-21', '14')])
def test_an_invoice_keeps_its_term_and_due_date_when_the_mask_loads_and_saves_it_unchanged(world, tmp_path, zone, due, term):
    invoice_id = invoice_with_due(world, due)

    out = term_mask(tmp_path, page_of('invoice', world, invoice_id), "emit('shown', [$('payment_term_days').value, $('payment_due_date').value]); saveInvoice();", zone)

    assert out['shown'] == [term, due]                                        # die Berechnung beim Laden ändert die gespeicherte Fälligkeit nicht
    payload = sent_payload(out, 'invoice')
    assert (payload['dueDate'], payload['paymentTermsDays']) == (due, int(term))
    answer = json.loads(handlers.handle_invoice_save(json.dumps(payload).encode()))
    assert answer['success'] is True, answer
    assert columns(world.db, invoice_id)['PaymentDueDate'] == due


@NO_NODE
def test_a_sent_invoice_shows_its_stored_due_date_not_a_recomputed_one(world, tmp_path):
    invoice_id = invoice_with_due(world, INVOICE_DAY)
    force_status(world.db, invoice_id, 'sent')

    out = term_mask(tmp_path, page_of('invoice', world, invoice_id), "emit('shown', [$('payment_term_days').value, $('payment_due_date').value]);", 'Europe/Berlin')

    assert out['shown'] == ['0', INVOICE_DAY]


@NO_NODE
def test_the_copy_of_an_invoice_with_a_term_of_zero_is_due_on_its_new_invoice_date(world, tmp_path):
    invoice_id = invoice_with_due(world, INVOICE_DAY)
    program = ("emit('loaded', [$('payment_term_days').value, $('payment_due_date').value === $('invoice_date').value]); "
               "$('invoice_date').value = '2026-08-01'; fire($('invoice_date'), 'change'); emit('changed', $('payment_due_date').value);")

    out = term_mask(tmp_path, PageInvoice(world.db, {}, copy_from=invoice_id), program, 'Europe/Berlin')

    assert out['loaded'] == ['0', True]                                       # beim Laden: das Datum der Kopie, nicht 14 Tage danach
    assert out['changed'] == '2026-08-01'


# ── 3. Statisch ──────────────────────────────────────────────────────────────

def test_only_the_reader_of_the_term_touches_the_field_and_the_display_and_the_save_both_use_it(world):
    _dom, main, _mix = page_script(page_of('invoice', world), 'invoice')

    assert '||' not in extract_function(main, 'readPaymentTermDays')           # ``|| 14`` machte aus 0 die Vorgabe
    assert main.count("document.getElementById('payment_term_days').value") == 1              # nur die Lesefunktion liest das Feld
    assert 'readPaymentTermDays()' in extract_function(main, 'updatePaymentDueDate')          # die Anzeige
    assert 'readPaymentTermDays()' in extract_function(main, 'saveInvoice')                   # und das Speichern


def test_the_display_and_the_save_compute_the_due_date_in_one_place_and_never_in_local_time(world):
    _dom, main, _mix = page_script(page_of('invoice', world), 'invoice')

    computing = extract_function(main, 'dueDateAfter')
    assert 'setUTCDate' in computing and 'getUTCFullYear' in computing
    assert not re.search(r'\.(get|set)(Date|Month|FullYear|Day)\(', computing)           # Ortszeit ergäbe 0 Tage westlich von UTC den Vortag
    for name in ('updatePaymentDueDate', 'saveInvoice'):
        body = extract_function(main, name)
        assert 'dueDateAfter(' in body, name                                                  # beide Wege rechnen darüber ...
        assert not re.search(r'\.(get|set)Date\(|toISOString', body), name                    # ... und nicht selbst in Ortszeit
