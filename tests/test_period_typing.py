# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Von und Bis der Zeitraum-Zeile: im Kalender gewählt oder getippt, und immer der Zeitraum, den die Seite zeigt.

Ein Browser meldet beim Tippen ``change`` nach jeder Ziffer, mit der das Feld ein gültiges Datum enthält: aus 31.12.2026 wird mit „3“ der 03.12.2026. Geladen wird
darum erst mit Enter oder wenn beide Felder verlassen sind; eine Wahl im Kalender lädt gleich. Die echten Seiten laufen mit ihren Skripten (``tests/page_js.py``).
"""

import pytest

from server import period
from tests.dom_helpers import Dom, script_names
from tests.entry_form_helpers import bank_account, coa
from tests.http_client import get
from tests.page_js import NO_NODE, use_page

YEAR = 'from=2026-01-01&to=2026-12-31'
PAGES = ('/dashboard', '/transactions', '/invoice', '/receipts', '/worktime', '/trips', '/euer', '/bwa', '/susa', '/liquiditaet', '/ustva')
TYPING = ('2026-12-03', '2026-12-30', '2026-03-30', '2026-06-30', '0002-06-30', '0020-06-30', '0202-06-30', '2025-06-30')      # „30062025“ im Feld, Ziffer für Ziffer
BUTTON = "[...document.querySelectorAll('.header3 button')][0]"


@pytest.fixture
def own(auto_login):
    """Ohne eigene Firma führt das Dashboard zur Ersteinrichtung."""
    auto_login.db.insert_contact(contact_type='own', entity_type='company', company_name='Eigene Firma', type_keys=['own'], vat_method='ist')


@pytest.fixture
def use(server_port, own, tmp_path):
    return lambda program, path='/euer', query=YEAR: use_page(tmp_path, server_port, f'{path}?{query}', program)


def typed(field, *values):
    return f"type('{field}', {', '.join(repr(value) for value in values)});"


# ── Die Felder ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize('path', PAGES)
def test_both_fields_take_only_what_the_server_takes(server_port, own, path):
    """Der Browser sagt selbst, was nicht geht – mit denselben Grenzen wie ``parse_iso_date``."""
    dom = Dom(get(server_port, f'{path}?{YEAR}').text)
    for name, value in (('dateFrom', '2026-01-01'), ('dateTo', '2026-12-31')):
        field = dom.one('input', id=name)
        assert (field['type'], field['value'], field['min'], field['max'], 'required' in field) == ('date', value, period.FIRST_DAY, period.LAST_DAY, True)


@pytest.mark.parametrize('value, taken', [(period.FIRST_DAY, True), ('1899-12-31', False), (period.LAST_DAY, True), ('2201-01-01', False)])
def test_the_limits_are_those_of_the_server(value, taken):
    assert (period.parse_iso_date(value) == value) is taken


# ── Tippen ───────────────────────────────────────────────────────────────────

@NO_NODE
def test_typing_loads_nothing_until_enter(use):
    out = use(typed('dateTo', *TYPING) + "out.typing = out.went.length; type('dateFrom', '2025-01-01'); enter('dateFrom');")
    assert out['typing'] == 0 and out['went'] == ['/euer?from=2025-01-01&to=2025-06-30']


@NO_NODE
def test_typing_loads_when_both_fields_are_left(use):
    out = use(typed('dateFrom', '2025-01-01') + "leave('dateFrom', 'dateTo'); out.between = out.went.length;" + typed('dateTo', *TYPING) + "leave('dateTo');")
    assert out['between'] == 0 and out['went'] == ['/euer?from=2025-01-01&to=2025-06-30']


@NO_NODE
def test_the_tab_key_into_a_button_loads_too(use):
    """Mit der Tastatur kommt nach „Bis“ der erste Jahresknopf an die Reihe – gedrückt ist er damit nicht."""
    out = use(f"press({BUTTON}); type('dateTo', '2026-06-30'); leave('dateTo', {BUTTON});")
    assert out['went'] == ['/euer?from=2026-01-01&to=2026-06-30']


@NO_NODE
def test_another_window_leaves_the_fields_alone(use):
    """Wer mitten im Tippen in ein anderes Fenster wechselt, steht danach noch im Feld."""
    out = use("type('dateTo', '2026-06-30'); document.activeElement = $('dateTo'); fire('blur', $('dateTo'), {relatedTarget: null}); out.value = $('dateTo').value;")
    assert out['went'] == [] and out['value'] == '2026-06-30'


@NO_NODE
def test_the_same_period_loads_nothing(use):
    out = use("type('dateTo', '2026-12-03', '2026-12-31'); enter('dateTo'); leave('dateTo');")
    assert out['went'] == [] and 'reported' not in out


# ── Der Kalender ─────────────────────────────────────────────────────────────

@NO_NODE
def test_a_day_chosen_in_the_calendar_loads_at_once(use):
    out = use("press('dateTo'); set('dateTo', '2026-06-30');")
    assert out['went'] == ['/euer?from=2026-01-01&to=2026-06-30']


@NO_NODE
def test_the_calendar_after_typing_loads_at_once(use):
    out = use("type('dateFrom', '2025-01-01'); press('dateTo'); leave('dateFrom', 'dateTo'); out.pressed = out.went.length; set('dateTo', '2025-06-30');")
    assert out['pressed'] == 0 and out['went'] == ['/euer?from=2025-01-01&to=2025-06-30']


@NO_NODE
def test_an_end_before_the_beginning_waits_for_the_other_field(use):
    """Der Server tauscht die beiden sonst: Aus „Bis 30.06.2025“ würde ein Zeitraum bis zum 01.01.2026."""
    out = use("press('dateTo'); set('dateTo', '2025-06-30'); out.half = out.went.length; press('dateFrom'); leave('dateTo', 'dateFrom'); set('dateFrom', '2025-01-01');")
    assert out['half'] == 0 and out['went'] == ['/euer?from=2025-01-01&to=2025-06-30']


# ── Was kein Datum ist ───────────────────────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('value', ['', '0025-06-30', '2201-01-01'], ids=['unvollständig', 'Jahr zweistellig', 'zu spät'])
def test_a_wrong_date_is_said_and_loads_nothing(use, value):
    out = use(f"type('dateTo', '{value}'); enter('dateTo'); out.kept = $('dateTo').value; leave('dateTo'); out.value = $('dateTo').value; out.message = message();")
    assert out['went'] == [] and out['reported'] == ['dateTo'] and out['kept'] == value               # Enter: die Eingabe bleibt stehen, der Browser sagt, was fehlt
    assert out['value'] == '2026-12-31' and out['message'] == period.WRONG_DATE                        # verlassen: Das Feld zeigt wieder den Zeitraum der Seite


# ── Danach etwas anderes gedrückt ────────────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('target', ["document.querySelector('.header3 button')", "document.querySelector('a')", "$('fileInput').parentNode.querySelector('button')"],
                         ids=['Jahresknopf', 'Menü', 'Knopf der Seite'])
def test_a_button_pressed_after_typing_wins(use, target):
    """Lüde die Seite dabei neu, ginge der Klick ins Leere – oder eine Maske, die er abschickt, verlöre ihre Antwort."""
    out = use(f"type('dateTo', '2026-06-30'); press({target}); leave('dateTo'); out.value = $('dateTo').value; out.message = message();", '/transactions')
    assert out['went'] == [] and out['value'] == '2026-12-31' and out['message'] == period.NOT_TAKEN


@NO_NODE
@pytest.mark.parametrize('target, wins', [('.split-row', True), ('.transaction-row:not(.split-row) .split-toggle-icon', True), ('.transaction-row:not(.split-row)', False)],
                         ids=['Zeile', 'Zeichen', 'Zeile ohne Klick'])
def test_a_row_that_unfolds_wins_too(use, auto_login, target, wins):
    db = auto_login.db
    bank = db.insert_booking('2026-03-04', -30, account_id=bank_account(db, 'Zeitraum-Bank', 1800), booking_type='bank', text='Bewegung')
    single = db.insert_booking('2026-03-05', -30, account_id=db.get_booking_by_id(bank)[4], booking_type='bank', text='Einzeln')
    for parent, amount in ((bank, -10), (bank, -20), (single, -30)):
        db.insert_booking('2026-03-04', amount, booking_type='entry', parent_booking_id=parent, coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), text='Satz')
    out = use(f"type('dateTo', '2026-06-30'); press(document.querySelector('{target}')); leave('dateTo'); out.message = message();", '/transactions')
    assert (out['went'] == [] and out['message'] == period.NOT_TAKEN) is wins


@NO_NODE
def test_a_button_pressed_without_typing_says_nothing(use):
    out = use(f"type('dateTo', '2026-12-31'); press({BUTTON}); leave('dateTo'); out.message = message();")
    assert out['went'] == [] and not out.get('message')


@NO_NODE
def test_pressing_elsewhere_loads(use):
    out = use("type('dateTo', '2026-06-30'); press('txSearch'); leave('dateTo', 'txSearch');", '/transactions')
    assert out['went'] == ['/transactions?from=2026-01-01&to=2026-06-30']


# ── Jede Seite ───────────────────────────────────────────────────────────────

@NO_NODE
@pytest.mark.parametrize('path, extra', [*((path, '') for path in PAGES if path not in ('/worktime', '/trips')), ('/bwa', '&variant=jahr'), ('/invoice', '&status=paid&search=A%26B'),
                                         ('/ustva', '&art=quartal'), ('/worktime', '&person=1'), ('/trips', '&person=1')])
def test_every_page_keeps_its_choice(use, path, extra):
    out = use("type('dateTo', '2026-06-30'); enter('dateTo');", path, YEAR + extra)
    (address,) = out['went']
    assert address.startswith(f'{path}?from=2026-01-01&to=2026-06-30')
    for part in filter(None, extra.split('&')):
        if not part.startswith('person='):                                  # ohne Personen zeigt die Seite keine
            assert part in address.split('&')


def test_the_script_stands_in_the_row_only():
    """Von/Bis bedient EINE Stelle: das Skript der Zeile, einmal je Seite."""
    row = period.period_filter_widget('2026-01-01', '2026-12-31', '/euer')
    assert script_names(row) == ['period'] and 'data-change' not in row
