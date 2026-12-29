# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Seite für das Vorsteuer-Datum: ``GET /ustva/input-tax`` und ``POST /ustva/input-tax/set`` (``server/pages_input_tax.py``, ``Database.get_input_tax_review``).

Der Fehlfall dahinter: Die Voranmeldung zählt die Vorsteuer nach dem Vorsteuer-Datum eines Satzes (dem Tag, an dem Leistung und Rechnung vorliegen), nicht nach der Zahlung – und
dieses Datum musste von irgendwo gepflegt werden. Gepflegt wird es nur hier; die Seite der Voranmeldung (``/ustva``) bleibt rein lesend.

Sieben Teile.

* Die reinen Regeln (``db/ustva.py``): der Anmeldezeitraum eines Tages, welcher Satz in die Standardansicht gehört (``needs_review``), welche Sätze die Seite kennt, der Aufbau der Zeilen
  samt Grenze des Abschnitts „Gesetztes Datum an einem Satz, der nicht als Vorsteuer zählt“ (200).
* Die Datenbankschicht (``get_input_tax_review``): eine kleine Welt von Hand gerechnet, die Standardansicht und „alle“, Buchungstext und Beleg-Nr., der Abschnitt mit den Sätzen ohne
  Vorsteuer über alle Zeiträume, eine feste Zahl von Anweisungen, rein lesend – und, über jeden Monat und jedes Quartal der Welt der Voranmeldung, dass die Seite mit deren Zahlen
  übereinstimmt (Kz 66, ``input_other_period``, Hinweis).
* Die Adresse (``read_input_tax_query``): streng wie beim PDF der Voranmeldung, dazu ``alle`` genau ``1``.
* Die Seite: Aufbau, jede Zeile, Vermerke, Datumsfeld und Knöpfe, Abschnitt, feste Texte, Maskierung, Skript, Menümarkierung.
* Die Routen über den echten Server: GET liest nur (kein Cookie, kein Schreiben), POST mit Herkunft und Token, jeder ungültige Body, 404 und 409, der Erfolg samt Wirkung auf die
  Voranmeldung, nie ein Ausnahmetext.
* Der Demo-Modus: das Setzen ist erlaubt (es geht keine Datei ein).
* Der Bank-Editor: Ein behaltener Satz behält sein Datum, ein entfernter verliert es mit dem Satz (Kaskade), ein abgehängter behält es.

Alle Namen, Nummern und Beträge sind erfundene Testwerte; ein „heute“ steht nie als Konstante da (die Seite bekommt ein festes ``today``).
"""
import datetime
import html as html_lib
import json
import re
import shutil
import subprocess
from contextlib import closing
from decimal import Decimal
from types import SimpleNamespace

import pytest

from db import Database, ustva
from db.input_tax_dates import INPUT_TAX_DATE_ENTRY_ONLY, INPUT_TAX_DATE_GONE, INPUT_TAX_DATE_INVALID
from db.ustva import (DOCUMENT_AFTER_PAYMENT, DOCUMENT_TOO_OLD, DOCUMENT_UNREADABLE, DOCUMENTS_DIFFER, IDLE_NOT_AN_ENTRY, IDLE_NOT_INPUT_TAX, IDLE_PARENT_WITHOUT_ACCOUNT, IDLE_RESOLVED, IDLE_STANDALONE,
                      INPUT_OTHER_PERIOD, KZ_66, ORIGIN_DOCUMENT, ORIGIN_OWN, ORIGIN_SET, PAYMENT_UNREADABLE, SET_ROWS_MAX, SOURCE_STANDALONE, UNASSIGNED_REASONS,
                      USTVA_OPEN_PERIOD_TEXT, USTVA_SOLL_TEXT, USTVA_UNSET_TEXT, SetDateRow, build_input_tax_review, idle_reason, in_period, input_elsewhere,
                      input_tax_entries, input_tax_slot, is_input_tax_entry, needs_review, select_review_entries, set_date_row, ustva_period)
from server import app as server_app
from server.handlers import INPUT_TAX_DATE_FAILED
from server.pages import Footer, Header1, Header2, Header3
from server.pages_bwa import reports_submenu
from server.pages_input_tax import (INPUT_TAX_ALL_LABEL, INPUT_TAX_BACK_LABEL, INPUT_TAX_COLUMNS, INPUT_TAX_INTRO, INPUT_TAX_NONE_ALL_TEXT,
                                    INPUT_TAX_NONE_REVIEW_TEXT, INPUT_TAX_REFUSED_NOTES, INPUT_TAX_REVIEW_LABEL, INPUT_TAX_SET_PATH, INPUT_TAX_SHOWN_TEXT, INPUT_TAX_UNREADABLE_DATE, SET_ROWS_COLUMNS,
                                    SET_ROWS_HEADING, SET_ROWS_MORE_TEXT, SET_ROWS_REASONS, SET_ROWS_TEXT, TEXT_MAX, InputTaxQuery, PageInputTax, read_input_tax_query, review_address)
from server.pages_ustva import INPUT_TAX_PATH, INVALID_PERIOD_ERROR
from tests import installation
from tests.dom_helpers import assert_same_structure, call, calls, Dom, footer_function, script_file, script_names
from tests.entry_form_helpers import query
from tests.entry_form_roundtrip import add_row, drop_row, open_form, submit
from tests.http_client import FOREIGN_ORIGIN, get, own_origin, send
from tests.installation import dump, tree
from tests.js_dom import MINI_DOM_JS
from tests.liquidity_helpers import two_banks
from tests.shortcuts import input_tax_dates
from tests.susa_helpers import account_id, coa, raw, raw_entry
from tests.test_receipt_upload import demo_site
from tests.test_ustva import (BRANDS, FIXED, HOSTILE, bank_with_child, cash_expense, entry, every_period, expense, input_date_world, kz_66, minor, own_company, receipt, tables_of,
                              visible_text)

ROUTE = '/ustva/input-tax/set'
BAD_REQUEST = {'success': False, 'error': 'Ungültige Anfrage.'}
NODE = shutil.which('node')
NO_NODE = pytest.mark.skipif(NODE is None, reason='Node.js nicht installiert – die statischen Prüfungen der Seite decken das Wichtigste ab')


@pytest.fixture
def login(auto_login):
    """Wie ``auto_login``, die Datenbank hat die zwei Bankkonten „Probe-Giro“ und „Probe-Zweit“ neben der Kasse."""
    two_banks(auto_login.db)
    return auto_login


@pytest.fixture
def db(tmp_db):
    """Eine leere Datenbank mit den zwei Bankkonten „Probe-Giro“ (1800) und „Probe-Zweit“ (1810) neben der Kasse (1600)."""
    two_banks(tmp_db)
    return tmp_db


# ═══ Hilfen ═══════════════════════════════════════════════════════════════════
def vorsteuer(rate=0.19, **fields):
    """Ein Satz mit 19,00 € Vorsteuer für die reinen Regeln (``entry`` aus ``test_ustva.py``: Quelle ``euer``, Datum im März 2026)."""
    return entry('purpose_first', 6815, 1800, '-119.00', '-19.00', rate, **fields)


def review_world(db):
    """März 2026, 19 % Vorsteuer (gebucht −119,00 € mit −19,00 €, wo nichts anderes steht), jeder Satz unter einer Bankbewegung auf „Probe-Giro“; ``{Name: Satz-ID}``.

    * ``plain`` bezahlt am 14.3., nichts gesetzt, kein Beleg: zählt im März – nichts zu prüfen. ``document`` am 10.3., Beleg vom 20.2.: zählt im Februar.
    * ``set`` am 11.3., gesetzt auf den 2.4.: zählt im April. ``differ`` am 12.3., zwei Belege (1.2. und 2.2.): verschieden, es zählt das Datum des Satzes. ``late`` am 13.3., Beleg
      vom 20.3.: nach der Zahlung, es zählt das Datum des Satzes.
    * ``rate`` am 16.3. mit 5,5 % Steuer, gesetzt auf den 2.3.: zählt im März, aber unter „Nicht zugeordnet“ (Vorsteuer zu einem anderen Steuersatz).
    * ``away``: Kasse am 5.1., gesetzt auf den 6.1. – gehört zum Januar. ``untaxed`` am 15.3. ohne Steuer und ``revenue`` (ein Erlös) am 20.3., beiden ist ein Datum gesetzt: Es hat keine
      Wirkung."""
    ids = {}
    _bank, ids['plain'] = expense(db, '2026-03-14', text='Probe Papier', document_number='ER-14')
    _bank, ids['document'] = expense(db, '2026-03-10', text='Probe Büro', document_number='ER-10')
    receipt(db, 'R-1', '2026-02-20', ids['document'])
    _bank, ids['set'] = expense(db, '2026-03-11', text='Probe Software')
    db.set_input_tax_date(ids['set'], '2026-04-02')
    _bank, ids['differ'] = expense(db, '2026-03-12', text='Probe Porto')
    receipt(db, 'R-2', '2026-02-01', ids['differ'])
    receipt(db, 'R-3', '2026-02-02', ids['differ'])
    _bank, ids['late'] = expense(db, '2026-03-13', text='Probe Strom')
    receipt(db, 'R-4', '2026-03-20', ids['late'])
    _bank, ids['rate'] = expense(db, '2026-03-16', gross='-105.50', tax='-5.50', rate=0.055, text='Probe Ausland')
    db.set_input_tax_date(ids['rate'], '2026-03-02')
    ids['away'] = cash_expense(db, '2026-01-05')
    db.set_input_tax_date(ids['away'], '2026-01-06')
    _bank, ids['untaxed'] = expense(db, '2026-03-15', tax='0', rate=0, text='Probe ohne Steuer')
    db.set_input_tax_date(ids['untaxed'], '2026-03-01')
    _bank, ids['revenue'] = bank_with_child(db, '2026-03-20', '119.00', '2026-03-20', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'), text='Probe Erlös')
    db.set_input_tax_date(ids['revenue'], '2026-03-05')
    return ids


def by_booking(review):
    return {row.booking_id: row for row in review.rows}


def review_page(db, year, month, kind, all_rows=False, today=FIXED):
    return PageInputTax(db, InputTaxQuery(year, month, kind, all_rows), today)


def review_rows(page):
    """Die Zeilen der Tabelle der Sätze (ohne Kopf; leer, wenn es sie nicht gibt): die Zellen mit „ | “ verbunden, wie ``tables_of`` sie liest."""
    return next((table[1:] for table in tables_of(page) if table[0] == ' | '.join(INPUT_TAX_COLUMNS)), [])


def set_rows_of(page):
    """Die Zeilen der Tabelle des Abschnitts „Gesetztes Datum an einem Satz, der hier nicht als Vorsteuer zählt“ (ohne Kopf; leer, wenn es sie nicht gibt)."""
    return next((table[1:] for table in tables_of(page) if table[0] == ' | '.join(SET_ROWS_COLUMNS)), [])


def cells(row):
    return row.split(' | ')


def shown_ids(page):
    return [int(attrs['data-ustva-id']) for tag, attrs in Dom(page).tags if tag == 'tr' and 'data-ustva-id' in attrs]


# ═══ Die reinen Regeln ════════════════════════════════════════════════════════
@pytest.mark.parametrize('day, kind, expected', [
    ('2026-03-15', 'monat', (2026, 3)), ('2026-03-15', 'quartal', (2026, 3)), ('2026-01-01', 'quartal', (2026, 3)), ('2026-04-01', 'quartal', (2026, 6)),
    ('2026-12-31', 'quartal', (2026, 12)), ('2026-12-31', 'monat', (2026, 12)), ('2026-02-30', 'monat', None), ('2026-3-15', 'monat', None), ('', 'monat', None),
    (None, 'quartal', None), ('x', 'monat', None), (' 2026-03-15', 'monat', None), ('2026-03-15 ', 'quartal', None), (20260315, 'monat', None)])
def test_the_period_of_a_day_is_its_month_or_the_last_month_of_its_quarter(day, kind, expected):
    assert input_tax_slot(day, kind) == expected


@pytest.mark.parametrize('case, kind, item, expected', [
    ('hier bezahlt und gezählt', 'monat', dict(parent_date='2026-03-10', input_date='2026-03-10', input_origin='own'), False),
    ('anderer Monat, Belegdatum', 'monat', dict(parent_date='2026-03-10', input_date='2026-02-20', input_origin='document'), True),
    ('anderer Monat, Datum des Satzes', 'monat', dict(parent_date='2026-03-31', entry_date='2026-04-01', input_date='2026-04-01', input_origin='own'), True),
    ('gesetzt, aber derselbe Monat', 'monat', dict(parent_date='2026-03-10', input_date='2026-03-12', input_origin='set'), True),
    ('Belegdatum nicht lesbar', 'monat', dict(parent_date='2026-03-10', input_date='2026-03-10', input_origin='own', document_refused='document_unreadable'), True),
    ('Belege verschieden', 'monat', dict(parent_date='2026-03-10', input_date='2026-03-10', input_origin='own', document_refused='documents_differ'), True),
    ('Beleg nach der Zahlung', 'monat', dict(parent_date='2026-03-10', input_date='2026-03-10', input_origin='own', document_refused='document_after_payment'), True),
    ('Beleg zu alt', 'monat', dict(parent_date='2026-03-10', input_date='2026-03-10', input_origin='own', document_refused='document_too_old'), True),
    ('Zahlungsdatum nicht lesbar', 'monat', dict(parent_date='2026-03-10', input_date='2026-03-10', input_origin='own', document_refused='payment_unreadable'), True),
    ('derselbe Monat, anderes Datum', 'monat', dict(parent_date='2026-03-02', input_date='2026-03-30', input_origin='document'), False),
    ('im Quartal derselbe Zeitraum', 'quartal', dict(parent_date='2026-01-05', input_date='2026-03-20', input_origin='document'), False),
    ('im Monat nicht', 'monat', dict(parent_date='2026-01-05', input_date='2026-03-20', input_origin='document'), True),
    ('Quartalsgrenze', 'quartal', dict(parent_date='2026-03-31', entry_date='2026-04-01', input_date='2026-04-01', input_origin='own'), True),
    ('Zahlung ohne Datum', 'monat', dict(parent_date='', input_date='2026-03-02', input_origin='document'), True),
    ('Vorsteuer-Datum ohne Kalendertag', 'monat', dict(parent_date='2026-03-10', input_date='2026-03-1x', input_origin='own'), True),
    ('beides ohne Kalendertag', 'quartal', dict(parent_date='', input_date='', input_origin='own'), True),
])
def test_an_entry_belongs_in_the_default_view_when_it_is_set_refused_or_paid_in_another_period(case, kind, item, expected):
    assert needs_review(vorsteuer(**item), kind) is expected, case


def test_the_page_knows_the_entries_with_input_tax_that_the_voranmeldung_counts_or_names_and_no_other():
    items = [vorsteuer(booking_id=1), vorsteuer(booking_id=2, source='other_date'), vorsteuer(booking_id=3, source='input_date'),
             vorsteuer(booking_id=4, source='standalone'),                                                                    # no_bank: sein Datum hätte keine Wirkung
             entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, booking_id=5),                                       # ein Erlös
             entry('purpose_first', 6815, 1800, '-119.00', '0', 0.19, booking_id=6),                                         # ohne Steuer
             entry('mirror_coa', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=7),                                       # ein Spiegel
             entry('transfer', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=8),                                         # eine Umbuchung
             entry('purpose_first', 6815, 1800, None, '-19.00', 0.19, booking_id=9),                                         # nicht lesbar
             vorsteuer(booking_id=10, rate=0.055)]                                                                           # ein Grund der Vorsteuer, aber Vorsteuer
    assert [item.booking_id for item in input_tax_entries(items)] == [1, 2, 3, 10]


def test_the_selection_keeps_the_default_view_to_what_is_to_check_and_counts_all():
    items = [vorsteuer(booking_id=1, parent_date='2026-03-10', input_date='2026-03-10', input_origin='own'),
             vorsteuer(booking_id=2, parent_date='2026-03-10', input_date='2026-02-20', input_origin='document'),
             vorsteuer(booking_id=3, source='standalone')]
    assert ([item.booking_id for item in select_review_entries(items, 'monat', False)[0]], select_review_entries(items, 'monat', False)[1]) == ([2], 2)
    assert ([item.booking_id for item in select_review_entries(items, 'monat', True)[0]], select_review_entries(items, 'monat', True)[1]) == ([1, 2], 2)
    assert select_review_entries([], 'monat', True) == ([], 0)


def test_a_row_names_the_payment_the_input_date_with_its_origin_the_period_it_counts_in_and_where_the_voranmeldung_puts_it():
    names = {6815: 'Bürobedarf'}
    items = [vorsteuer(booking_id=2, parent_date='2026-03-10', input_date='2026-02-20', input_origin='document', document_dates=('2026-02-20',)),
             vorsteuer(booking_id=1, parent_date='2026-03-10', input_date='2026-03-10', input_origin='own', document_refused='documents_differ',
                       document_dates=('2026-02-01', '2026-02-02')),
             vorsteuer(booking_id=3, parent_date='2026-03-12', input_date='2026-03-02', input_origin='set', set_date='2026-03-02', rate=0.055),
             vorsteuer(booking_id=4, parent_date='2026-03-09', input_date='2026-03-0x', input_origin='own'),
             vorsteuer(booking_id=5, parent_date='2026-03-08', input_date='abc', input_origin='own')]
    review = build_input_tax_review(2026, 3, 'monat', True, items, 5, names, {1: ('Probe', 'ER-1')}, [])
    assert [row.booking_id for row in review.rows] == [5, 4, 1, 2, 3]                               # nach dem Tag der Zahlung, bei demselben Tag nach der ID
    document, differ, set_row, unreadable = by_booking(review)[2], by_booking(review)[1], by_booking(review)[3], by_booking(review)[4]
    assert (document.payment_date, document.input_date, document.origin, document.counts_in, document.target) == ('2026-03-10', '2026-02-20', ORIGIN_DOCUMENT, 'Februar 2026',
                                                                                                                       INPUT_OTHER_PERIOD)
    assert (differ.counts_in, differ.refused, differ.target, differ.text, differ.document_number) == ('März 2026', DOCUMENTS_DIFFER, KZ_66, 'Probe', 'ER-1')
    assert (set_row.origin, set_row.set_date, set_row.target) == (ORIGIN_SET, '2026-03-02', 'input_other_rate')
    assert (unreadable.counts_in, unreadable.target) == ('März 2026', KZ_66)                        # kein Kalendertag, aber die Voranmeldung zählt den Satz hier (Textvergleich)
    assert (by_booking(review)[5].counts_in, by_booking(review)[5].target) == (None, INPUT_OTHER_PERIOD)       # kein Kalendertag und nicht hier: in keinem Zeitraum
    assert (document.account, document.account_name, document.amount, document.tax, document.text, document.document_number) == (6815, 'Bürobedarf', -minor('119.00'),
                                                                                                                                -minor('19.00'), '', '')
    quarter = build_input_tax_review(2026, 3, 'quartal', True, items[:1], 1, names, {}, [])
    assert (quarter.date_from, quarter.date_to, quarter.rows[0].counts_in, quarter.rows[0].target) == ('2026-01-01', '2026-03-31', '1. Quartal 2026', KZ_66)
    with pytest.raises(ValueError):
        build_input_tax_review(2026, 4, 'quartal', True, [], 0, {}, {}, [])


def test_the_section_for_dates_without_effect_keeps_the_first_200_and_counts_the_rest():
    rows = [SetDateRow(number, '2026-01-02', f'2026-02-{1 + number % 28:02d}', 6815, 'Bürobedarf', None, '', '', IDLE_NOT_INPUT_TAX) for number in range(1, 206)]
    review = build_input_tax_review(2026, 3, 'monat', False, [], 0, {}, {}, rows)
    assert SET_ROWS_MAX == 200 and len(review.set_rows) == 200 and review.set_more == 5
    assert [(row.entry_date, row.booking_id) for row in review.set_rows] == sorted((row.entry_date, row.booking_id) for row in rows)[:200]      # nach dem Datum des Satzes, dann der ID
    assert build_input_tax_review(2026, 3, 'monat', False, [], 0, {}, {}, rows[:200]).set_more == 0
    assert build_input_tax_review(2026, 3, 'monat', False, [], 0, {}, {}, []).set_rows == ()


def test_a_set_date_has_a_row_only_when_it_has_no_effect():
    names = {6815: 'Bürobedarf', 4400: 'Erlöse'}
    assert set_date_row(vorsteuer(booking_id=1, set_date='2026-03-02'), names) is None
    untaxed = entry('purpose_first', 6815, 1800, '-119.00', '0', 0.19, booking_id=2, set_date='2026-03-02')
    revenue = entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, booking_id=3, set_date='2026-03-03')
    assert set_date_row(untaxed, names, 'Text', 'Nr') == SetDateRow(2, '2026-03-02', '2026-03-10', 6815, 'Bürobedarf', -minor('119.00'), 'Text', 'Nr', IDLE_NOT_INPUT_TAX)
    assert set_date_row(revenue, names) == SetDateRow(3, '2026-03-03', '2026-03-10', 4400, 'Erlöse', minor('119.00'), '', '', IDLE_NOT_INPUT_TAX)
    transfer = set_date_row(entry('transfer', 6815, 1800, '-1.00', '-0.19', 0.19, booking_id=4, set_date='2026-03-04'), {})
    assert (transfer.account, transfer.reason) == (1800, IDLE_NOT_INPUT_TAX)                                      # bei einer Umbuchung das Gegenkonto


@pytest.mark.parametrize('case, item, flags, expected', [
    ('ein Satz unter einer Bankbewegung', vorsteuer(), {}, None),
    ('ein Satz, den nur das Datum in den Zeitraum bringt', vorsteuer(source='input_date'), {}, None),
    ('ein Kind mit anderem Datum als seine Bankbewegung', vorsteuer(source='other_date'), {}, None),
    ('ein anderer Satz der Vorsteuer', vorsteuer(0.055), {}, None),
    ('eigenständig ohne Kasse', vorsteuer(source='standalone'), {}, IDLE_STANDALONE),
    ('erledigt', vorsteuer(), dict(resolved=True), IDLE_RESOLVED),
    ('Eltern ohne Konto', vorsteuer(), dict(parent_without_account=True), IDLE_PARENT_WITHOUT_ACCOUNT),
    ('eine Bankbewegung', vorsteuer(), dict(not_an_entry=True), IDLE_NOT_AN_ENTRY),
    ('ohne Steuer', entry('purpose_first', 6815, 1800, '-119.00', '0', 0.19), {}, IDLE_NOT_INPUT_TAX),
    ('ein Erlös', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19), {}, IDLE_NOT_INPUT_TAX),
    ('eine Umbuchung', entry('transfer', 6815, 6850, '-119.00', '-19.00', 0.19), {}, IDLE_NOT_INPUT_TAX),
    ('ein Spiegel', entry('mirror_coa', 6815, 1800, '-119.00', '-19.00', 0.19), {}, IDLE_NOT_INPUT_TAX),
    ('Betrag nicht lesbar', entry('purpose_first', 6815, 1800, None, '-19.00', 0.19), {}, IDLE_NOT_INPUT_TAX),
    # die Reihenfolge der Gründe: keine Zeile eines Buchungssatzes, keine Vorsteuer, erledigt, Eltern ohne Konto, eigenständig
    ('Bankbewegung vor allem', entry('purpose_first', 6815, 1800, '-119.00', '0', 0.19, source='standalone'), dict(not_an_entry=True, resolved=True, parent_without_account=True), IDLE_NOT_AN_ENTRY),
    ('keine Vorsteuer vor erledigt', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, source='standalone'), dict(resolved=True, parent_without_account=True), IDLE_NOT_INPUT_TAX),
    ('erledigt vor Eltern ohne Konto', vorsteuer(source='standalone'), dict(resolved=True, parent_without_account=True), IDLE_RESOLVED),
    ('Eltern ohne Konto vor eigenständig', vorsteuer(source='standalone'), dict(parent_without_account=True), IDLE_PARENT_WITHOUT_ACCOUNT),
])
def test_the_reason_why_a_set_date_has_no_effect_is_one_of_five_in_a_fixed_order(case, item, flags, expected):
    assert idle_reason(item, **flags) == expected, case
    assert (set_date_row(item, {}, **flags) is None) == (expected is None), case
    assert SOURCE_STANDALONE == 'standalone' and set(SET_ROWS_REASONS) == {IDLE_NOT_AN_ENTRY, IDLE_NOT_INPUT_TAX, IDLE_RESOLVED, IDLE_PARENT_WITHOUT_ACCOUNT, IDLE_STANDALONE}


# ═══ Die Datenbankschicht ═════════════════════════════════════════════════════
def test_march_shows_the_entries_to_check_in_the_order_of_their_payment_with_everything_the_page_needs(db):
    ids = review_world(db)
    review = db.get_input_tax_review(2026, 3, 'monat')
    assert (review.year, review.month, review.kind, review.date_from, review.date_to, review.all_rows) == (2026, 3, 'monat', '2026-03-01', '2026-03-31', False)
    assert [row.booking_id for row in review.rows] == [ids[name] for name in ('document', 'set', 'differ', 'late', 'rate')] and review.total == 6      # ``plain`` zählt, steht nicht da
    got = {name: (row.payment_date, row.entry_date, row.account, row.account_name, row.amount, row.tax, row.document_dates, row.set_date, row.input_date, row.origin, row.refused,
                  row.counts_in, row.target, row.text, row.document_number)
           for name in ('document', 'set', 'differ', 'late', 'rate') for row in [by_booking(review)[ids[name]]]}
    gross, tax = -minor('119.00'), -minor('19.00')
    assert got == {
        'document': ('2026-03-10', '2026-03-10', 6815, 'Bürobedarf', gross, tax, ('2026-02-20',), None, '2026-02-20', ORIGIN_DOCUMENT, None, 'Februar 2026', INPUT_OTHER_PERIOD,
                     'Probe Büro', 'ER-10'),
        'set': ('2026-03-11', '2026-03-11', 6815, 'Bürobedarf', gross, tax, (), '2026-04-02', '2026-04-02', ORIGIN_SET, None, 'April 2026', INPUT_OTHER_PERIOD, 'Probe Software', ''),
        'differ': ('2026-03-12', '2026-03-12', 6815, 'Bürobedarf', gross, tax, ('2026-02-01', '2026-02-02'), None, '2026-03-12', ORIGIN_OWN, DOCUMENTS_DIFFER, 'März 2026', KZ_66,
                   'Probe Porto', ''),
        'late': ('2026-03-13', '2026-03-13', 6815, 'Bürobedarf', gross, tax, ('2026-03-20',), None, '2026-03-13', ORIGIN_OWN, DOCUMENT_AFTER_PAYMENT, 'März 2026', KZ_66,
                 'Probe Strom', ''),
        'rate': ('2026-03-16', '2026-03-16', 6815, 'Bürobedarf', -minor('105.50'), -minor('5.50'), (), '2026-03-02', '2026-03-02', ORIGIN_SET, None, 'März 2026', 'input_other_rate',
                 'Probe Ausland', '')}


def test_all_shows_every_entry_with_input_tax_that_the_period_reads(db):
    ids = review_world(db)
    review = db.get_input_tax_review(2026, 3, 'monat', True)
    assert review.all_rows is True and review.total == 6
    assert [row.booking_id for row in review.rows] == [ids[name] for name in ('document', 'set', 'differ', 'late', 'plain', 'rate')]
    plain = by_booking(review)[ids['plain']]
    assert (plain.origin, plain.counts_in, plain.target, plain.refused, plain.text, plain.document_number) == (ORIGIN_OWN, 'März 2026', KZ_66, None, 'Probe Papier', 'ER-14')
    january = db.get_input_tax_review(2026, 1, 'monat')                                  # die Kasse: Datum im Januar, gesetzt auf den 6.1. – gezählt im Januar
    assert [(row.booking_id, row.origin, row.target, row.counts_in) for row in january.rows] == [(ids['away'], ORIGIN_SET, KZ_66, 'Januar 2026')]
    february = db.get_input_tax_review(2026, 2, 'monat')                                   # der Satz mit dem Beleg vom 20.2., im März bezahlt, zählt im Februar
    assert [(row.booking_id, row.target, row.counts_in) for row in february.rows] == [(ids['document'], KZ_66, 'Februar 2026')] and february.total == 1
    assert db.get_input_tax_review(2026, 5, 'monat').rows == () and db.get_input_tax_review(2026, 5, 'monat').total == 0


def test_an_entry_the_period_reads_only_for_its_input_date_stands_there_with_the_payment_of_its_bank_movement(db):
    """Bezahlt im Januar, Beleg vom 15.12.2025: Der Dezember liest den Satz nur wegen des Belegs; die Zahlung steht trotzdem in der Zeile."""
    _bank, child = expense(db, '2026-01-10', text='Probe Dezember')
    receipt(db, 'R-5', '2025-12-15', child)
    december = db.get_input_tax_review(2025, 12, 'monat')
    [row] = december.rows
    assert (row.booking_id, row.payment_date, row.entry_date, row.input_date, row.origin, row.target, row.counts_in) == (child, '2026-01-10', '2026-01-10', '2025-12-15', ORIGIN_DOCUMENT,
                                                                                                                       KZ_66, 'Dezember 2025')
    [january_row] = db.get_input_tax_review(2026, 1, 'monat').rows
    assert (january_row.booking_id, january_row.target, january_row.counts_in) == (child, INPUT_OTHER_PERIOD, 'Dezember 2025')          # im Januar bezahlt, im Dezember gezählt


def test_an_entry_whose_set_date_lies_elsewhere_and_whom_the_period_does_not_read_is_not_listed_there(db):
    """Ein Satz, dessen gesetztes Datum nicht im Zeitraum liegt und den der Zeitraum auch sonst nicht liest, steht dort nicht: Er steht im Zeitraum seiner Zahlung (``input_other_period``)
    und im Zeitraum seines Datums (Kz 66)."""
    _bank, child = expense(db, '2026-03-10')
    db.set_input_tax_date(child, '2026-06-20')
    assert [db.get_input_tax_review(2026, month, 'monat').rows != () for month in range(1, 13)] == [False, False, True, False, False, True, False, False, False, False, False, False]
    assert [row.target for row in db.get_input_tax_review(2026, 3, 'monat').rows] == [INPUT_OTHER_PERIOD]
    assert [row.target for row in db.get_input_tax_review(2026, 6, 'monat').rows] == [KZ_66]


@pytest.mark.parametrize('days, counts', [(0, True), (365, True), (366, True), (367, False), (800, False)])
def test_a_receipt_up_to_366_days_before_the_payment_moves_the_input_tax_and_an_older_one_is_named_on_the_page(db, days, counts):
    """Bezahlt am 10.3.2026: Ein Beleg bis 366 Tage davor (9.3.2025) bestimmt das Vorsteuer-Datum, ein älterer gilt nicht – der Satz zählt nach seinem Datum und steht in der Standardansicht, mit dem
    Vermerk „Belegdatum mehr als ein Jahr vor der Zahlung – nicht übernommen“."""
    own_company(db)
    document = (datetime.date(2026, 3, 10) - datetime.timedelta(days=days)).isoformat()
    _bank, child = expense(db, '2026-03-10')
    receipt(db, 'R-40', document, child)
    review = db.get_input_tax_review(2026, 3, 'monat', True)
    [row] = review.rows
    default = {item.booking_id for item in db.get_input_tax_review(2026, 3, 'monat').rows}
    page = review_page(db, 2026, 3, 'monat')
    note = INPUT_TAX_REFUSED_NOTES[DOCUMENT_TOO_OLD]
    if counts:
        assert (row.origin, row.input_date, row.refused, row.document_dates) == (ORIGIN_DOCUMENT, document, None, (document,))
        assert (row.counts_in, row.target) == (('März 2026', KZ_66) if days == 0 else ('März 2025', INPUT_OTHER_PERIOD)) and (child in default) is (days != 0) and note not in page
        assert (kz_66(db.get_ustva(2026, 3, 'monat')), kz_66(db.get_ustva(2025, 3, 'monat'))) == ((minor('19.00'), 0) if days == 0 else (0, minor('19.00')))
    else:
        assert (row.origin, row.input_date, row.refused, row.document_dates) == (ORIGIN_OWN, '2026-03-10', DOCUMENT_TOO_OLD, (document,))
        assert (row.counts_in, row.target) == ('März 2026', KZ_66) and child in default and note in page
        assert (kz_66(db.get_ustva(2026, 3, 'monat')), db.get_ustva(2025, 3, 'monat').read_count) == (minor('19.00'), 0)


@pytest.mark.parametrize('value, refused, origin', [
    ('0026-03-05', DOCUMENT_UNREADABLE, ORIGIN_OWN), ('1899-12-31', DOCUMENT_UNREADABLE, ORIGIN_OWN), ('2201-01-01', DOCUMENT_UNREADABLE, ORIGIN_OWN),
    ('2026-02-30', DOCUMENT_UNREADABLE, ORIGIN_OWN), (' 2026-02-20', DOCUMENT_UNREADABLE, ORIGIN_OWN), ('2026-3-05', DOCUMENT_UNREADABLE, ORIGIN_OWN), (None, DOCUMENT_UNREADABLE, ORIGIN_OWN),
    ('2062-03-05', DOCUMENT_AFTER_PAYMENT, ORIGIN_OWN), ('2005-03-05', DOCUMENT_TOO_OLD, ORIGIN_OWN), ('1900-01-01', DOCUMENT_TOO_OLD, ORIGIN_OWN), ('2026-02-20', None, ORIGIN_DOCUMENT)])
def test_a_receipt_date_in_the_wrong_form_or_with_a_mistyped_year_never_moves_the_input_tax_by_itself(db, value, refused, origin):
    """Ein Datum außerhalb von 1900 bis 2200, in einer anderen Form oder ohne Datum ist kein Belegdatum: Der Satz zählt nach seinem Datum, nennt ``DOCUMENT_UNREADABLE`` und die Spalte der
    Belegdaten sagt „nicht lesbar“; ein vertipptes Jahr – 2062, 2005 – ist ein Datum und wird nicht übernommen (nach der Zahlung, zu alt)."""
    _bank, child = expense(db, '2026-03-10')
    receipt_id = receipt(db, 'R-43', '2026-02-20', child)
    raw(db, 'UPDATE Documents SET Date = ? WHERE ID = ?', value, receipt_id)
    [row] = db.get_input_tax_review(2026, 3, 'monat', True).rows
    assert (row.origin, row.refused) == (origin, refused)
    assert row.input_date == ('2026-02-20' if origin == ORIGIN_DOCUMENT else '2026-03-10')
    assert row.document_dates == {DOCUMENT_UNREADABLE: (None,), None: ('2026-02-20',)}.get(refused, (value,))


def test_a_receipt_without_a_readable_date_stands_in_the_default_view_with_its_note_and_the_column_says_so(db):
    """Ein Beleg ohne lesbares Datum: Der Satz zählt nach seinem eigenen Datum – hier wie die Zahlung im März, sonst stünde er nicht in der Standardansicht – und steht trotzdem in ihr, mit dem
    Vermerk; die Spalte „Belegdatum“ nennt neben einem lesbaren Datum auch den Beleg, den sie nicht lesen kann."""
    own_company(db)
    _bank, child = expense(db, '2026-03-10', text='Probe Papier')
    receipt_id = receipt(db, 'R-44', '2026-03-10', child)
    raw(db, "UPDATE Documents SET Date = '2026-3-05' WHERE ID = ?", receipt_id)
    [row] = db.get_input_tax_review(2026, 3, 'monat').rows
    assert (row.refused, row.origin, row.input_date, row.document_dates, row.counts_in, row.target) == (DOCUMENT_UNREADABLE, ORIGIN_OWN, '2026-03-10', (None,), 'März 2026', KZ_66)
    assert INPUT_TAX_REFUSED_NOTES[DOCUMENT_UNREADABLE] == 'Belegdatum nicht lesbar – nicht übernommen' and INPUT_TAX_UNREADABLE_DATE == 'nicht lesbar'
    assert review_rows(review_page(db, 2026, 3, 'monat')) == [
        '10.03.2026 | 10.03.2026 | Probe Papier |  | 6815 Bürobedarf | -119,00 | -19,00 | nicht lesbar | 10.03.2026 (Datum des Satzes) | März 2026 | Belegdatum nicht lesbar – nicht übernommen | Speichern']
    readable = receipt(db, 'R-45', '2026-03-10', child)
    assert readable and [item.document_dates for item in db.get_input_tax_review(2026, 3, 'monat').rows] == [('2026-03-10', None)]
    assert review_rows(review_page(db, 2026, 3, 'monat'))[0].split(' | ')[7] == '10.03.2026, nicht lesbar'
    raw(db, "UPDATE Documents SET Date = '2026-03-09' WHERE ID = ?", receipt_id)                       # beide lesbar, aber verschieden: nun gilt DOCUMENTS_DIFFER
    assert [item.refused for item in db.get_input_tax_review(2026, 3, 'monat', True).rows] == [DOCUMENTS_DIFFER]


def test_a_receipt_without_a_readable_date_on_the_entry_does_not_hand_over_to_the_receipts_of_the_bank_movement(db):
    """Die Seite zeigt dasselbe wie die Voranmeldung: Hat der Satz Belege, aber keinen mit lesbarem Datum, bleibt es dabei – der lesbare Beleg der Bankbewegung ändert nichts. Hat der Satz keinen
    Beleg, gilt der der Bankbewegung."""
    bank, child = expense(db, '2026-03-10')
    own = receipt(db, 'R-46', '2026-02-01', child)
    receipt(db, 'R-47', '2026-02-20', bank)
    raw(db, "UPDATE Documents SET Date = 'x' WHERE ID = ?", own)
    [row] = db.get_input_tax_review(2026, 3, 'monat', True).rows
    assert (row.refused, row.origin, row.input_date, row.document_dates, row.counts_in) == (DOCUMENT_UNREADABLE, ORIGIN_OWN, '2026-03-10', (None,), 'März 2026')
    assert db.get_ustva(2026, 2, 'monat').read_count == 0 and kz_66(db.get_ustva(2026, 3, 'monat')) == minor('19.00')
    raw(db, 'DELETE FROM BookingDocuments WHERE Booking_ID = ?', child)
    [row] = db.get_input_tax_review(2026, 3, 'monat', True).rows
    assert (row.refused, row.origin, row.input_date, row.document_dates, row.counts_in) == (None, ORIGIN_DOCUMENT, '2026-02-20', ('2026-02-20',), 'Februar 2026')


def test_a_payment_without_a_readable_date_leaves_the_receipt_aside_and_is_named_on_the_page(db):
    own_company(db)
    bank, child = expense(db, '2026-03-10')
    receipt(db, 'R-41', '2026-02-20', child)
    raw(db, "UPDATE Bookings SET DateBooking = '2026-03-1x' WHERE ID = ?", bank)                  # ein Datum, das sich nicht lesen lässt (kein Kalendertag)
    [row] = db.get_input_tax_review(2026, 3, 'monat').rows
    assert (row.payment_date, row.origin, row.refused, row.input_date, row.document_dates, row.counts_in, row.target) == (
        '2026-03-1x', ORIGIN_OWN, PAYMENT_UNREADABLE, '2026-03-10', ('2026-02-20',), 'März 2026', KZ_66)
    page = review_page(db, 2026, 3, 'monat')
    assert INPUT_TAX_REFUSED_NOTES[PAYMENT_UNREADABLE] == 'Zahlungsdatum nicht lesbar – Belegdatum nicht übernommen' and html_lib.escape(INPUT_TAX_REFUSED_NOTES[PAYMENT_UNREADABLE]) in page
    assert kz_66(db.get_ustva(2026, 3, 'monat')) == minor('19.00') and db.get_ustva(2026, 2, 'monat').read_count == 0                # der Satz zählt nach seinem Datum


def test_every_reason_a_receipt_date_is_refused_has_its_note_in_the_words_of_the_page():
    assert INPUT_TAX_REFUSED_NOTES == {
        DOCUMENT_UNREADABLE: 'Belegdatum nicht lesbar – nicht übernommen',
        DOCUMENTS_DIFFER: 'Belege mit verschiedenen Daten – nicht übernommen', DOCUMENT_AFTER_PAYMENT: 'Belegdatum nach der Zahlung – nicht übernommen',
        DOCUMENT_TOO_OLD: 'Belegdatum mehr als ein Jahr vor der Zahlung – nicht übernommen', PAYMENT_UNREADABLE: 'Zahlungsdatum nicht lesbar – Belegdatum nicht übernommen'}


def test_the_quarter_compares_the_payment_and_the_date_by_quarter(db):
    _bank, child = expense(db, '2026-03-10')
    receipt(db, 'R-6', '2026-01-20', child)                                               # Januar, bezahlt im März: im Quartal derselbe Zeitraum
    assert db.get_input_tax_review(2026, 3, 'quartal').rows == () and db.get_input_tax_review(2026, 3, 'quartal').total == 1
    [row] = db.get_input_tax_review(2026, 3, 'quartal', True).rows
    assert (row.counts_in, row.target, row.input_date) == ('1. Quartal 2026', KZ_66, '2026-01-20')
    assert [row.counts_in for row in db.get_input_tax_review(2026, 3, 'monat').rows] == ['Januar 2026']


def test_the_section_for_dates_without_effect_lists_the_entries_that_are_no_input_tax_over_every_period(db):
    ids = review_world(db)
    cash_booking = db.insert_booking('2026-09-01', Decimal('-10.00'), coa_id=coa(db, 6815), counter_coa_id=coa(db, 1600), booking_type='entry', entry_form='purpose_first',
                                     text='Probe Kasse', document_number='K-1')                          # ein Satz ohne Steuer in einem ganz anderen Monat
    db.set_input_tax_date(cash_booking, '2026-08-30')
    for month in (3, 9, 12):                                                                    # in jedem Zeitraum dieselbe Liste: Sie hängt nicht vom Zeitraum ab
        review = db.get_input_tax_review(2026, month, 'monat')
        assert [(row.booking_id, row.set_date, row.entry_date, row.account, row.account_name, row.amount, row.text, row.document_number, row.reason) for row in review.set_rows] == [
            (ids['untaxed'], '2026-03-01', '2026-03-15', 6815, 'Bürobedarf', -minor('119.00'), 'Probe ohne Steuer', '', IDLE_NOT_INPUT_TAX),
            (ids['revenue'], '2026-03-05', '2026-03-20', 4400, 'Erlöse 19% USt', minor('119.00'), 'Probe Erlös', '', IDLE_NOT_INPUT_TAX),
            (cash_booking, '2026-08-30', '2026-09-01', 6815, 'Bürobedarf', -minor('10.00'), 'Probe Kasse', 'K-1', IDLE_NOT_INPUT_TAX)], month
        assert review.set_more == 0
    listed = {row.booking_id for row in db.get_input_tax_review(2026, 3, 'monat').set_rows}
    assert not listed & {ids[name] for name in ('plain', 'document', 'set', 'differ', 'late', 'rate', 'away')}          # ein Satz, dem das Datum etwas bringt, steht dort nicht


def idle_world(db):
    """Sätze mit gesetztem Datum, die einen mit Wirkung, die anderen ohne; ``{Name: Satz-ID}``. März 2026, 19 % Vorsteuer (−119,00 € mit −19,00 €), jedem Satz ist ein Datum im April gesetzt.

    * Mit Wirkung: ``child`` unter einer Bankbewegung auf „Probe-Giro“, ``cash`` auf der Kasse.
    * Ohne: ``untaxed`` (keine Steuer), ``revenue`` (ein Erlös), ``transfer`` (eine Umbuchung) – kein Satz mit Vorsteuer; ``resolved`` (Status); ``loose`` (Kind einer Bankbewegung ohne eigenes
      Konto); ``standalone`` (ohne Bankbewegung und ohne Kasse, wie ein vom Bank-Editor abgehängter Satz); ``bank`` (eine Zeile an einer Bankbewegung – nur über die SQL-Konsole möglich)."""
    ids = {}
    _bank, ids['child'] = expense(db, '2026-03-10', text='Probe Kind')
    ids['cash'] = cash_expense(db, '2026-03-11')
    _bank, ids['untaxed'] = expense(db, '2026-03-12', tax='0', rate=0, text='Probe ohne Steuer')
    _bank, ids['revenue'] = bank_with_child(db, '2026-03-13', '119.00', '2026-03-13', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'), text='Probe Erlös')
    ids['transfer'] = raw_entry(db, '2026-03-14', 6815, 6850, -minor('10.00'), form='transfer', rate=0.19, tax=-minor('1.90'))
    _bank, ids['resolved'] = expense(db, '2026-03-15', text='Probe erledigt')
    raw(db, "UPDATE Bookings SET Status = 'resolved' WHERE ID = ?", ids['resolved'])
    loose = db.insert_booking('2026-03-16', Decimal('-119.00'), account_id=None, booking_type='bank')                   # eine Bankbewegung ohne eigenes Konto
    ids['loose'] = db.insert_booking('2026-03-16', Decimal('-119.00'), coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), booking_type='entry', parent_booking_id=loose,
                                     entry_form='purpose_first', tax_rate=0.19, tax_amount=Decimal('-19.00'), text='Probe Eltern ohne Konto')
    ids['standalone'] = raw_entry(db, '2026-03-17', 6815, 1800, -minor('119.00'), form='purpose_first', rate=0.19, tax=-minor('19.00'))
    ids['bank'] = db.insert_booking('2026-03-18', Decimal('-5.00'), account_id=account_id(db, 'Probe-Giro'), booking_type='bank')
    for number, name in enumerate(('child', 'cash', 'untaxed', 'revenue', 'transfer', 'resolved', 'loose', 'standalone'), start=1):
        db.set_input_tax_date(ids[name], f'2026-04-{number:02d}')
    raw(db, "INSERT INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, '2026-04-09')", ids['bank'])
    return ids


IDLE_REASONS = {'untaxed': IDLE_NOT_INPUT_TAX, 'revenue': IDLE_NOT_INPUT_TAX, 'transfer': IDLE_NOT_INPUT_TAX, 'resolved': IDLE_RESOLVED, 'loose': IDLE_PARENT_WITHOUT_ACCOUNT,
                'standalone': IDLE_STANDALONE, 'bank': IDLE_NOT_AN_ENTRY}


def effective_set_dates(db):
    """Die Sätze, deren gesetztes Datum die Voranmeldung in irgendeinem Monat von 2025 bis 2027 anwendet – eigene Probe über ``_ustva_read``: Der Satz steht dort mit seinem gesetzten Datum als
    Vorsteuer-Datum, trägt Vorsteuer, ist nicht eigenständig ohne Kasse (Quelle ``standalone``) und zählt dort (das Datum liegt im Zeitraum)."""
    found = set()
    for year in (2025, 2026, 2027):
        for month in range(1, 13):
            span = ustva_period(year, month, 'monat')
            connection = db._get_connection()
            try:
                read = db._ustva_read(connection.cursor(), *span)
            finally:
                connection.close()
            found |= {item.booking_id for item in read.entries
                      if item.input_origin == ORIGIN_SET and item.source != SOURCE_STANDALONE and is_input_tax_entry(item) and in_period(item.input_date, *span)}
    return found


def all_set_dates(db):
    return {row[0] for row in query(db, 'SELECT Booking_ID FROM BookingTaxDates')}


def test_the_section_lists_every_set_date_the_voranmeldung_does_not_apply_with_its_reason(db):
    """Ein gesetztes Datum ist nie unsichtbar: Der Abschnitt nennt jeden Satz, dessen Datum die Voranmeldung in keinem Zeitraum anwendet – kein Satz mit Vorsteuer, erledigt, an einer Bankbewegung ohne
    eigenes Konto, eigenständig ohne Kasse (etwa ein vom Bank-Editor abgehängter), dazu die Zeile an einer Bankbewegung –, und nur diese."""
    ids = idle_world(db)
    review = db.get_input_tax_review(2026, 3, 'monat')
    assert {row.booking_id: row.reason for row in review.set_rows} == {ids[name]: reason for name, reason in IDLE_REASONS.items()} and review.set_more == 0
    assert effective_set_dates(db) == {ids['child'], ids['cash']}                                        # die beiden anderen wirken: Kz 66 im April
    assert (kz_66(db.get_ustva(2026, 4, 'monat')), db.get_ustva(2026, 4, 'monat').read_count) == (2 * minor('19.00'), 2)
    assert [row.booking_id for row in review.set_rows] == [ids[name] for name in ('untaxed', 'revenue', 'transfer', 'resolved', 'loose', 'standalone', 'bank')]     # nach dem Datum des Satzes
    bank = next(row for row in review.set_rows if row.booking_id == ids['bank'])
    assert (bank.set_date, bank.entry_date, bank.amount, bank.reason) == ('2026-04-09', '2026-03-18', -minor('5.00'), IDLE_NOT_AN_ENTRY)


@pytest.mark.parametrize('world', [idle_world, input_date_world, review_world], ids=lambda world: world.__name__)
def test_what_the_section_lists_is_exactly_what_no_month_applies(db, world):
    """Die Probe über ``_ustva_read`` (``effective_set_dates``) an den Welten mit gesetzten Daten (die der Gründe, die mit allen Fällen der Tabelle und die der Seite): Der Abschnitt ist genau der
    Rest – ein Datum, das in keinem Monat wirkt, steht dort, ein Datum, das wirkt, nicht."""
    world(db)
    listed = {row.booking_id for row in db.get_input_tax_review(2026, 3, 'monat').set_rows}
    assert effective_set_dates(db) and listed and listed == all_set_dates(db) - effective_set_dates(db)


def test_the_set_date_of_an_entry_that_stands_alone_without_a_cash_account_is_listed_and_works_again_when_it_is_assigned(db):
    """E9 der kleinen Welt: eigenständig ohne Kasse, gesetzt auf den 10.2. – die Voranmeldung nennt den Satz immer ``no_bank``: Das Datum steht im Abschnitt (Grund: ohne Bankbewegung und ohne Kasse).
    Wird der Satz einer Bankbewegung auf einem eigenen Konto zugeordnet, wirkt das Datum von selbst, und die Zeile entfällt."""
    ids = input_date_world(db)
    assert not [row for year, month, kind in every_period(2026) for row in db.get_input_tax_review(year, month, kind, True).rows if row.booking_id == ids['E9']]     # keine Zeile der Tabelle
    assert {row.booking_id: row.reason for row in db.get_input_tax_review(2026, 3, 'monat').set_rows} == {ids['E9']: IDLE_STANDALONE}
    assert ids['E9'] not in effective_set_dates(db) and kz_66(db.get_ustva(2026, 2, 'monat')) == 2 * minor('19.00') and db.get_ustva(2026, 2, 'monat').recon_difference == 0
    bank = db.insert_booking('2026-03-12', Decimal('-119.00'), account_id=account_id(db, 'Probe-Giro'), booking_type='bank')
    db.update_booking_fields(ids['E9'], parent_booking_id=bank)
    assert db.get_input_tax_review(2026, 3, 'monat').set_rows == () and ids['E9'] in effective_set_dates(db)
    assert kz_66(db.get_ustva(2026, 2, 'monat')) == 3 * minor('19.00')                                    # E9 zählt jetzt im Februar (gesetzt auf den 10.2.)


def test_the_section_ignores_a_value_that_is_no_date(db):
    """Ein Wert, der kein ISO-Datum ist, gilt als nicht gesetzt (streng gelesen): Er hat keine Wirkung und steht nicht da – ein neues Datum ersetzt ihn."""
    ids = review_world(db)
    raw(db, 'UPDATE BookingTaxDates SET InputTaxDate = ? WHERE Booking_ID = ?', '2026-02-31', ids['untaxed'])
    assert [row.booking_id for row in db.get_input_tax_review(2026, 3, 'monat').set_rows] == [ids['revenue']]
    assert db.set_input_tax_date(ids['untaxed'], '2026-03-01') and [row.booking_id for row in db.get_input_tax_review(2026, 3, 'monat').set_rows] == [ids['untaxed'], ids['revenue']]


def test_the_texts_come_from_the_entry_and_a_value_that_is_no_utf8_text_never_breaks_the_page(db):
    own_company(db)
    ids = review_world(db)
    raw(db, "UPDATE Bookings SET Text = CAST(X'4DFF4D' AS BLOB), DocumentNumber = 12345 WHERE ID = ?", ids['document'])
    review = db.get_input_tax_review(2026, 3, 'monat')
    row = by_booking(review)[ids['document']]
    assert row.text == 'M�M' and row.document_number == '12345'
    assert 'M�M' in review_page(db, 2026, 3, 'monat')


def test_an_entry_without_a_text_has_empty_ones(db):
    _bank, child = expense(db, '2026-03-10')
    receipt(db, 'R-7', '2026-02-20', child)
    raw(db, 'UPDATE Bookings SET Text = NULL, DocumentNumber = NULL WHERE ID = ?', child)
    [row] = db.get_input_tax_review(2026, 3, 'monat').rows
    assert (row.text, row.document_number) == ('', '')


def test_the_review_runs_a_fixed_number_of_statements_however_many_entries_there_are(db, monkeypatch):
    """Kein N+1: dieselbe Zahl Anweisungen für einen Satz wie für viele – mit Belegen, gesetzten Daten, Sätzen ohne Vorsteuer und Texten."""
    seen = []
    original = Database._get_connection

    def traced(self):
        conn = original(self)
        conn.set_trace_callback(seen.append)
        return conn
    monkeypatch.setattr(Database, '_get_connection', traced)
    _bank, first = expense(db, '2026-03-10', text='Probe 1')
    receipt(db, 'R-8', '2026-02-20', first)
    db.set_input_tax_date(expense(db, '2026-03-11', tax='0', rate=0)[1], '2026-03-01')
    seen.clear()
    db.get_input_tax_review(2026, 3, 'monat', True)
    few = len(seen)
    for number in range(40):
        _bank, child = expense(db, f'2026-03-{10 + number % 15:02d}', text=f'Probe {number}')
        receipt(db, f'R-9-{number}', '2026-02-20', child)
        db.set_input_tax_date(expense(db, '2026-03-20', tax='0', rate=0)[1], '2026-03-02')
    seen.clear()
    review = db.get_input_tax_review(2026, 3, 'monat', True)
    assert len(review.rows) == 41 and len(review.set_rows) == 41 and len(seen) == few
    assert few < 40


def test_the_review_writes_nothing(db):
    review_world(db)
    before = dump(db.db_name)
    for year, month, kind in every_period(2026):
        for all_rows in (False, True):
            db.get_input_tax_review(year, month, kind, all_rows)
    assert dump(db.db_name) == before


@pytest.mark.parametrize('arguments', [(2026, 13, 'monat'), (2026, 0, 'monat'), (0, 3, 'monat'), (10000, 3, 'monat'), (2026, 3, 'jahr'), (2026, 4, 'quartal'), (2026, 3, None)])
def test_a_period_out_of_range_is_refused_before_anything_is_read(db, arguments):
    with pytest.raises(ValueError):
        db.get_input_tax_review(*arguments)


# ═══ Die Seite und die Voranmeldung zeigen dieselben Sätze ════════════════════
def test_the_review_and_the_voranmeldung_agree_in_every_month_and_quarter_of_the_world(db):
    """Über jeden Monat und jedes Quartal der kleinen Welt mit allen Fällen (``input_date_world``): Kennzahl 66 ist die Vorsteuer der Zeilen, die dort zählen, die Zeilen unter
    ``input_other_period`` sind die des Grundes, und der Hinweis der Voranmeldung zählt genau die Zeilen, die hier zählen, nicht gesetzt sind und anderswo bezahlt wurden – alle
    stehen in der Standardansicht. Jeder Satz mit Vorsteuer steht über das Jahr genau einmal als Zeile, die in Kz 66 zählt."""
    ids = input_date_world(db)
    counted = {}
    for year, month, kind in every_period(2026):
        report = db.get_ustva(year, month, kind)
        review = db.get_input_tax_review(year, month, kind, True)
        where = (month, kind)
        assert -sum(row.tax for row in review.rows if row.target == KZ_66) == kz_66(report), where
        assert len([row for row in review.rows if row.target == INPUT_OTHER_PERIOD]) == sum(group.count for group in report.unassigned if group.key == INPUT_OTHER_PERIOD), where
        span = (report.date_from, report.date_to)
        hinted = [row for row in review.rows if row.target != INPUT_OTHER_PERIOD and row.origin != ORIGIN_SET and not in_period(row.payment_date, *span)]
        assert (len(hinted), -sum(row.tax for row in hinted)) == (report.input_hint_count, report.input_hint_tax), where
        elsewhere = [row for row in review.rows if row.target == INPUT_OTHER_PERIOD]
        assert (len(elsewhere), -sum(row.tax for row in elsewhere)) == input_elsewhere(report), where                  # der zweite Hinweis: dieselben Sätze wie die Zeilen unter ``input_other_period``
        default = {row.booking_id for row in db.get_input_tax_review(year, month, kind).rows}
        assert {row.booking_id for row in hinted} <= default <= {row.booking_id for row in review.rows} and review.total == len(review.rows), where
        for row in review.rows:
            assert row.counts_in is not None
            if row.target == KZ_66:
                counted.setdefault(row.booking_id, []).append((month, kind))
    by_name = {booking: name for name, booking in ids.items()}
    months = {by_name[booking]: [month for month, kind in places if kind == 'monat'] for booking, places in counted.items()}
    assert len(months) == 13 and all(len(places) == 1 for places in months.values()) and 'E9' not in months and 'E15' not in months
    assert months['E2'] == [3] and months['E8'] == [1] and months['E5'] == [11] and months['E7'] == [12] and months['E13'] == [10]                     # dort, wo sie zählen


# ═══ Die Adresse ══════════════════════════════════════════════════════════════
def qs(**fields):
    return {name: value if isinstance(value, list) else [value] for name, value in fields.items()}


@pytest.mark.parametrize('query, expected', [
    (qs(year='2026', month='3'), InputTaxQuery(2026, 3, 'monat', False)), (qs(year='2026', month='03'), InputTaxQuery(2026, 3, 'monat', False)),
    (qs(year='2026', month='3', art='monat'), InputTaxQuery(2026, 3, 'monat', False)), (qs(year='2026', month='12', art='quartal'), InputTaxQuery(2026, 12, 'quartal', False)),
    (qs(year='2026', month='3', alle='1'), InputTaxQuery(2026, 3, 'monat', True)), (qs(year='2026', month='6', art='quartal', alle='1'), InputTaxQuery(2026, 6, 'quartal', True)),
])
def test_the_address_is_read_like_the_one_of_the_pdf_with_alle_exactly_one(query, expected):
    assert read_input_tax_query(query) == (expected, None)


@pytest.mark.parametrize('query', [
    qs(), qs(year='2026'), qs(month='3'), qs(year='2026', month='13'), qs(year='1899', month='3'), qs(year=['2026', '2026'], month='3'), qs(year='2026', month=['3', '3']),
    qs(year='2026', month='3', art='x'), qs(year='2026', month='3', art='Quartal'), qs(year='2026', month='3', art=['monat', 'monat']), qs(year='2026', month='2', art='quartal'),
    qs(year='2026', month='3', alle='0'), qs(year='2026', month='3', alle='2'), qs(year='2026', month='3', alle='true'), qs(year='2026', month='3', alle='01'),
    qs(year='2026', month='3', alle=' 1'), qs(year='2026', month='3', alle=['1', '1']), qs(year='2026', month='3', alle=['1', '0']), qs(year='2026', month='3', alle='１'),
])
def test_the_address_refuses_what_it_cannot_read_and_never_corrects_it(query):
    assert read_input_tax_query(query) == (None, INVALID_PERIOD_ERROR) and INVALID_PERIOD_ERROR == 'Ungültiger Zeitraum.'


@pytest.mark.parametrize('kind, all_rows, expected', [
    ('monat', False, '/ustva/input-tax?year=2026&month=3&art=monat'), ('quartal', True, '/ustva/input-tax?year=2026&month=3&art=quartal&alle=1'),
    ('<x>&"', False, '/ustva/input-tax?year=2026&month=3&art=%3Cx%3E%26%22'), ('a b/c', True, '/ustva/input-tax?year=2026&month=3&art=a%20b%2Fc&alle=1')])
def test_the_address_of_the_page_encodes_every_value(kind, all_rows, expected):
    assert review_address(InputTaxQuery(2026, 3, kind), all_rows) == expected and INPUT_TAX_PATH == '/ustva/input-tax' and INPUT_TAX_SET_PATH == ROUTE


# ═══ Die Seite ════════════════════════════════════════════════════════════════
def test_the_page_names_the_period_explains_the_date_and_links_back_and_to_all(db):
    own_company(db)
    review_world(db)
    page = review_page(db, 2026, 3, 'monat')
    assert 'Umsatzsteuer-Voranmeldung – Vorsteuer-Datum – März 2026 (01.03.2026 – 31.03.2026)' in page
    assert f'<p class="hint">{html_lib.escape(INPUT_TAX_INTRO, quote=True)}</p>' in page
    back = f'<a href="/ustva?from=2026-03-01&amp;to=2026-03-31&amp;art=monat">{INPUT_TAX_BACK_LABEL}</a>'
    toggle = f'<a href="/ustva/input-tax?year=2026&amp;month=3&amp;art=monat&amp;alle=1">{INPUT_TAX_ALL_LABEL}</a>'
    assert f'<div class="rowWithObjects">{back}{toggle}</div>' in page
    assert INPUT_TAX_REVIEW_LABEL not in page
    assert html_lib.escape(INPUT_TAX_SHOWN_TEXT.format(shown=5, total=6)) in page
    quarter = review_page(db, 2026, 3, 'quartal', True)
    assert '1. Quartal 2026 (01.01.2026 – 31.03.2026)' in quarter and '<a href="/ustva?from=2026-01-01&amp;to=2026-03-31&amp;art=quartal">' in quarter
    assert f'<a href="/ustva/input-tax?year=2026&amp;month=3&amp;art=quartal">{INPUT_TAX_REVIEW_LABEL}</a>' in quarter and INPUT_TAX_ALL_LABEL not in quarter


def test_the_text_of_the_page_explains_the_date_in_four_sentences_with_the_down_payment_and_the_effect_on_earlier_periods_without_tax_advice_or_brand():
    assert INPUT_TAX_INTRO.count('. ') + 1 == 4 and INPUT_TAX_INTRO.endswith('.')
    for part in ('Tag, an dem die Leistung erbracht ist und die Rechnung vorliegt', 'EÜR bleibt bei der Zahlung',
                 'Bei einer Zahlung vor der Leistung (Anzahlung) gilt der Tag, an dem Rechnung und Zahlung vorliegen – bitte das Datum dann setzen.',
                 'Ein gesetztes Datum, ein nachträglich verknüpfter oder umdatierter Beleg ändert auch die Zahlen früherer Zeiträume der Voranmeldung.'):
        assert part in INPUT_TAX_INTRO
    for text in (INPUT_TAX_INTRO, INPUT_TAX_BACK_LABEL, INPUT_TAX_ALL_LABEL, INPUT_TAX_REVIEW_LABEL, INPUT_TAX_NONE_ALL_TEXT, INPUT_TAX_NONE_REVIEW_TEXT, SET_ROWS_HEADING, SET_ROWS_TEXT,
                 *INPUT_TAX_COLUMNS, *SET_ROWS_COLUMNS):
        assert not [brand for brand in BRANDS if brand.lower() in text.lower()] and 'Steuerberat' not in text


def test_the_table_has_one_row_per_entry_with_the_payment_the_input_date_its_origin_and_where_it_counts(db):
    own_company(db)
    review_world(db)
    table = tables_of(review_page(db, 2026, 3, 'monat'))[0]
    assert table[0] == ' | '.join(INPUT_TAX_COLUMNS)
    assert table[1:] == [
        '10.03.2026 | 10.03.2026 | Probe Büro | ER-10 | 6815 Bürobedarf | -119,00 | -19,00 | 20.02.2026 | 20.02.2026 (Belegdatum) | Februar 2026 |  | Speichern',
        '11.03.2026 | 11.03.2026 | Probe Software |  | 6815 Bürobedarf | -119,00 | -19,00 | – | 02.04.2026 (gesetzt) | April 2026 |  | SpeichernZurücksetzen',
        '12.03.2026 | 12.03.2026 | Probe Porto |  | 6815 Bürobedarf | -119,00 | -19,00 | 01.02.2026, 02.02.2026 | 12.03.2026 (Datum des Satzes) | März 2026 | '
        'Belege mit verschiedenen Daten – nicht übernommen | Speichern',
        '13.03.2026 | 13.03.2026 | Probe Strom |  | 6815 Bürobedarf | -119,00 | -19,00 | 20.03.2026 | 13.03.2026 (Datum des Satzes) | März 2026 | '
        'Belegdatum nach der Zahlung – nicht übernommen | Speichern',
        '16.03.2026 | 16.03.2026 | Probe Ausland |  | 6815 Bürobedarf | -105,50 | -5,50 | – | 02.03.2026 (gesetzt) | März 2026 | '
        f'Steht unter „Nicht zugeordnet“: {UNASSIGNED_REASONS["input_other_rate"]} | SpeichernZurücksetzen']


def test_the_view_with_all_entries_adds_the_ones_with_nothing_to_check(db):
    own_company(db)
    ids = review_world(db)
    page = review_page(db, 2026, 3, 'monat', True)
    assert shown_ids(page)[:6] == [ids[name] for name in ('document', 'set', 'differ', 'late', 'plain', 'rate')]
    assert '14.03.2026 | 14.03.2026 | Probe Papier | ER-14 | 6815 Bürobedarf | -119,00 | -19,00 | – | 14.03.2026 (Datum des Satzes) | März 2026 |  | Speichern' in tables_of(page)[0]
    assert html_lib.escape(INPUT_TAX_SHOWN_TEXT.format(shown=6, total=6)) in page


def test_every_row_carries_the_id_of_its_entry_a_date_field_with_the_set_date_and_the_reset_only_where_a_date_is_set(db):
    own_company(db)
    ids = review_world(db)
    page = review_page(db, 2026, 3, 'monat')
    dom = Dom(page[page.index('<div class="rectRounded">'):page.index('<div id="app_confirm"')])                 # ohne den Dialog der Fußzeile (er hat ein Datumsfeld)
    rows = [attrs for tag, attrs in dom.tags if tag == 'tr' and 'data-ustva-id' in attrs]
    assert [int(attrs['data-ustva-id']) for attrs in rows] == [ids[name] for name in ('document', 'set', 'differ', 'late', 'rate')] + [ids['untaxed'], ids['revenue']]
    fields = [attrs for tag, attrs in dom.tags if tag == 'input']
    assert [attrs.get('value') for attrs in fields] == [None, '2026-04-02', None, None, '2026-03-02']                     # nur in den Zeilen mit Satz zum Prüfen, mit dem gesetzten Datum
    assert all(attrs['type'] == 'date' and attrs['min'] == '1900-01-01' and attrs['max'] == '2200-12-31' and attrs['aria-label'] == 'Vorsteuer-Datum' for attrs in fields)
    buttons = [(attrs['class'], call(attrs)) for tag, attrs in dom.tags if tag == 'button']
    assert buttons.count(('coloredButton bg-green btn-sm', 'ustvaInputSet(this, false)')) == 5
    assert buttons.count(('coloredButton bg-gray btn-sm', 'ustvaInputSet(this, true)')) == 4                      # zwei Zeilen mit gesetztem Datum, dazu der Abschnitt mit zwei Sätzen
    assert {attrs['type'] for tag, attrs in dom.tags if tag == 'button'} == {'button'}


def test_the_section_for_dates_without_effect_names_the_entries_the_reason_and_offers_only_the_reset(db):
    own_company(db)
    review_world(db)
    page = review_page(db, 2026, 3, 'monat')
    assert f'<h4>{SET_ROWS_HEADING}</h4><p class="hint">{html_lib.escape(SET_ROWS_TEXT, quote=True)}</p>' in page and SET_ROWS_HEADING == 'Gesetztes Datum, das derzeit nicht wirkt'
    heading, *rows = tables_of(page)[1]
    assert heading == ' | '.join(SET_ROWS_COLUMNS) and SET_ROWS_COLUMNS[-2:] == ('Grund', '')
    reason = SET_ROWS_REASONS[IDLE_NOT_INPUT_TAX]
    assert rows == [f'15.03.2026 | Probe ohne Steuer |  | 6815 Bürobedarf | -119,00 | 01.03.2026 | {reason} | Zurücksetzen',
                    f'20.03.2026 | Probe Erlös |  | 4400 Erlöse 19% USt | 119,00 | 05.03.2026 | {reason} | Zurücksetzen']
    section = page[(start := page.index(f'<h4>{SET_ROWS_HEADING}</h4>')):page.index('<script', start)]
    assert 'type="date"' not in section and calls(section) == ['ustvaInputSet(this, true)'] * 2


def test_the_section_names_every_reason_in_its_own_words_and_a_bank_movement_has_no_button(db):
    own_company(db)
    ids = idle_world(db)
    page = review_page(db, 2026, 3, 'monat')
    rows = set_rows_of(page)
    assert shown_ids(page) == [ids[name] for name in ('child', 'cash', 'untaxed', 'revenue', 'transfer', 'resolved', 'loose', 'standalone', 'bank')]     # erst die zwei Sätze der Tabelle, dann der Abschnitt
    by_reason = {cells(row)[-2]: cells(row)[-1] for row in rows}
    assert set(by_reason) == {SET_ROWS_REASONS[reason] for reason in IDLE_REASONS.values()}
    assert {by_reason[SET_ROWS_REASONS[reason]] for reason in (IDLE_NOT_INPUT_TAX, IDLE_RESOLVED, IDLE_PARENT_WITHOUT_ACCOUNT, IDLE_STANDALONE)} == {'Zurücksetzen'}
    assert by_reason[SET_ROWS_REASONS[IDLE_NOT_AN_ENTRY]] == ''                                           # ein Datum an einer Bankbewegung lässt sich nicht zurücksetzen: kein Knopf
    section = page[(start := page.index(f'<h4>{SET_ROWS_HEADING}</h4>')):page.index('<script', start)]
    assert calls(section) == ['ustvaInputSet(this, true)'] * 6 and section.count('<tr data-ustva-id=') == 7
    for text in SET_ROWS_REASONS.values():
        assert not [brand for brand in BRANDS if brand.lower() in text.lower()] and 'Steuerberat' not in text


def test_the_section_says_how_many_more_there_are(db, monkeypatch):
    own_company(db)
    for number in range(5):
        db.set_input_tax_date(expense(db, f'2026-03-{10 + number}', tax='0', rate=0)[1], '2026-03-01')
    monkeypatch.setattr(ustva, 'SET_ROWS_MAX', 3)
    page = review_page(db, 2026, 3, 'monat')
    assert len(tables_of(page)[0]) == 4 and f'<p class="hint">{SET_ROWS_MORE_TEXT.format(count=2)}</p>' in page and SET_ROWS_MORE_TEXT == 'und {count} weitere'
    monkeypatch.setattr(ustva, 'SET_ROWS_MAX', 5)
    assert 'weitere' not in review_page(db, 2026, 3, 'monat')


def test_without_rows_the_page_says_so_and_has_no_table_and_no_section(db):
    own_company(db)
    empty = review_page(db, 2026, 3, 'monat')
    assert f'<p>{INPUT_TAX_NONE_ALL_TEXT}</p>' in empty and '<table' not in empty and SET_ROWS_HEADING not in empty and 'ustvaInputSet' not in empty.split('<script>')[0]
    _bank, child = expense(db, '2026-03-10')
    nothing_to_check = review_page(db, 2026, 3, 'monat')                                     # ein Satz, der im Monat bezahlt und gezählt ist
    assert f'<p>{INPUT_TAX_NONE_REVIEW_TEXT}</p>' in nothing_to_check and '<table' not in nothing_to_check
    assert INPUT_TAX_NONE_REVIEW_TEXT not in review_page(db, 2026, 3, 'monat', True) and len(review_rows(review_page(db, 2026, 3, 'monat', True))) == 1
    assert child in shown_ids(review_page(db, 2026, 3, 'monat', True))


def test_the_open_period_is_named_only_while_it_runs(db):
    own_company(db)
    assert USTVA_OPEN_PERIOD_TEXT in review_page(db, 2026, 11, 'monat') and USTVA_OPEN_PERIOD_TEXT in review_page(db, 2026, 12, 'quartal')
    assert USTVA_OPEN_PERIOD_TEXT not in review_page(db, 2026, 10, 'monat') and USTVA_OPEN_PERIOD_TEXT not in review_page(db, 2026, 3, 'monat')


@pytest.mark.parametrize('method, text, other', [('soll', USTVA_SOLL_TEXT, USTVA_UNSET_TEXT), (None, USTVA_UNSET_TEXT, USTVA_SOLL_TEXT)])
def test_without_ist_taxation_the_page_shows_the_fixed_sentence_of_the_voranmeldung_and_reads_nothing(db, monkeypatch, method, text, other):
    review_world(db)
    if method:
        own_company(db, method)

    def refused(*args, **kwargs):
        raise AssertionError('get_input_tax_review darf nicht laufen')
    monkeypatch.setattr(Database, 'get_input_tax_review', refused)
    page = review_page(db, 2026, 3, 'monat')
    assert f'<p class="hint warnColor">{html_lib.escape(text, quote=True)}</p>' in page and html_lib.escape(other, quote=True) not in page
    assert '<table' not in page and 'data-ustva-id' not in page and 'ustvaInputSet' not in page and INPUT_TAX_INTRO not in page
    assert '<a href="/ustva?from=2026-03-01&amp;to=2026-03-31&amp;art=monat">' in page and page.endswith(Footer())


def test_the_page_has_no_menu_entry_of_its_own_and_the_same_marks_as_the_voranmeldung(db):
    own_company(db)
    page = review_page(db, 2026, 3, 'monat')
    assert page.startswith(Header1('bwa') + Header2(reports_submenu('ustva')) + Header3())
    assert '<span class="activePage">Auswertungen</span>' in page and '<span class="activePage">USt-Voranmeldung</span>' in page and page.count('class="activePage"') == 2
    assert page.index('<span class="activePage">Auswertungen</span>') < page.index('<span class="activePage">USt-Voranmeldung</span>') < page.index("<div class='header3'>&nbsp;</div>")
    for others in (Header1('bwa'), Header1('dashboard'), reports_submenu('bwa'), reports_submenu('ustva')):
        assert INPUT_TAX_PATH not in others                                                    # kein Menüpunkt: erreichbar nur über den Link der Voranmeldung


def test_a_text_is_cut_to_60_characters_with_its_blanks_joined(db):
    own_company(db)
    _bank, child = expense(db, '2026-03-10', text='A' * 100, document_number='  B  \n C ' + 'x' * 70)
    receipt(db, 'R-10', '2026-02-20', child)
    [row] = review_rows(review_page(db, 2026, 3, 'monat'))
    text, number = cells(row)[2:4]
    assert text == 'A' * (TEXT_MAX - 1) + '…' and len(text) == TEXT_MAX == 60
    assert number == 'B C ' + 'x' * (TEXT_MAX - 5) + '…' and len(number) == 60
    assert cells(review_rows(review_page(db, 2026, 3, 'monat'))[0])[2] == text
    raw(db, 'UPDATE Bookings SET Text = ? WHERE ID = ?', 'B' * 60, child)
    assert cells(review_rows(review_page(db, 2026, 3, 'monat'))[0])[2] == 'B' * 60                       # genau 60 bleiben ganz


def test_every_stored_value_is_escaped_and_does_not_change_the_page(tmp_path):
    """Buchungstext, Beleg-Nr. und Kontoname mit Markup stehen als Text da – in der Tabelle und im Abschnitt mit den Sätzen ohne Vorsteuer – und ändern den Aufbau der Seite nicht."""
    pages = {}
    for kind, value in (('hostile', HOSTILE), ('benign', 'Harmloser Text')):
        database = Database(db_name=str(tmp_path / f'{kind}.db'))
        two_banks(database)
        own_company(database)
        _bank, child = expense(database, '2026-03-10', text=value, document_number=value)
        receipt(database, 'R-11', '2026-02-20', child)
        _bank, untaxed = expense(database, '2026-03-12', tax='0', rate=0, text=value, document_number=value)
        database.set_input_tax_date(untaxed, '2026-02-21')
        raw(database, 'UPDATE ChartOfAccounts SET Name = ? WHERE AccountNumber = 6815', value)
        pages[kind] = review_page(database, 2026, 3, 'monat')
    assert HOSTILE not in pages['hostile'] and '<script>alert(1)</script>' not in pages['hostile']
    assert pages['hostile'].count(html_lib.escape(HOSTILE, quote=True)) == 6                  # je Tabelle Buchungstext, Beleg-Nr. und Konto
    assert_same_structure(pages['hostile'], pages['benign'])
    [row] = review_rows(pages['hostile'])
    assert cells(row)[2:5] == [HOSTILE, HOSTILE, f'6815 {HOSTILE}']
    assert cells(tables_of(pages['hostile'])[1][1])[1:4] == [HOSTILE, HOSTILE, f'6815 {HOSTILE}']


def test_the_script_has_only_var_and_function_with_the_prefix_ustva_and_sets_the_date_by_post(db):
    own_company(db)
    review_world(db)
    page = review_page(db, 2026, 3, 'monat')
    scripts = Dom(page).scripts
    script = scripts[0]                                                                         # die Seite hat keine Menüzeile mit Skript
    assert script_names(page) == ['input_tax', 'app'] and len(scripts) == 2 and 'ustvaInputSet' not in scripts[1]
    assert json.loads(re.search(r'var USTVA_INPUT_DATA = (.*?);\n', script, re.S).group(1)) == {'set': ROUTE}
    for forbidden in ('const ', 'let ', '=>', 'innerHTML', 'outerHTML', 'insertAdjacentHTML', 'eval(', 'document.write', 'XMLHttpRequest'):
        assert forbidden not in script, forbidden
    assert re.findall(r'^function (\w+)\(', script, flags=re.M) == ['ustvaInputBusy', 'ustvaInputSet']
    assert re.findall(r'^var (\w+)', script, flags=re.M) == ['USTVA_INPUT_DATA']
    assert "method: 'POST'" in script and 'fetch(USTVA_INPUT_DATA.set,' in script and 'location.reload()' in script and 'JSON.stringify({bookingId: Number(row.dataset.ustvaId), date: date})' in script
    assert "closest('tr')" in script and "appMsg(" in script and 'textContent' not in script.replace('appMsg', '')
    own = page[page.index('<div class="rectRounded">'):page.index('<div id="app_confirm"')]
    assert ' style=' not in own and ROUTE not in re.sub(r'<script\b.*?</script>', '', page, flags=re.S)       # die Adresse der Route steht nur im Skriptblock
    assert not [brand for brand in BRANDS if brand.lower() in visible_text(page).lower()]


# Das Skript der Seite läuft in Node (``vm``, ohne Browser) gegen das kleine DOM aus ``tests/js_dom.py``: eine Zeile von Hand gebaut (``data-ustva-id``, Datumsfeld, zwei Knöpfe), ``fetch``, ``appMsg`` und
# ``location.reload`` als Attrappen. Ohne Node laufen nur die statischen Prüfungen.
HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const [, , sourceFile, scenarioFile] = process.argv;
const scenario = JSON.parse(fs.readFileSync(scenarioFile, 'utf8'));
const messages = [], calls = [], out = {reloads: 0};
const document = miniPage([]);
function make(tag, attributes) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}
const row = make('tr', {'data-ustva-id': String(scenario.id)});
const field = make('input', {type: 'date'});
field.value = scenario.value || '';
const save = make('button', {type: 'button'}), reset = make('button', {type: 'button'});
row.append(...(scenario.no_field ? [save, reset] : [field, save, reset]));
document.body.append(row);
const sandbox = {
  document, save, reset, console,
  location: {reload() { out.reloads += 1; }},
  appMsg: (text, kind) => messages.push([text, kind]),
  fetch: (url, init) => {
    calls.push({url, method: init.method, headers: init.headers, body: JSON.parse(init.body)});
    out.busy = [save.disabled, reset.disabled];                           // während die Anfrage läuft
    if (scenario.network_error) return Promise.reject(new Error('offline'));
    return Promise.resolve({status: scenario.status, text: () => Promise.resolve(scenario.answer)});
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(sourceFile, 'utf8'), sandbox);
(async () => {
  vm.runInContext(scenario.action, sandbox);
  await new Promise(resolve => setTimeout(resolve, 50));
  out.messages = messages;
  out.calls = calls;
  out.disabled = [save.disabled, reset.disabled];
  console.log(JSON.stringify(out));
})();
"""


def run_script(tmp_path, **scenario):
    """Führt das Skript der Seite mit einem Szenario aus: ``id`` (der Satz der Zeile), ``value`` (das Datumsfeld), ``no_field`` (eine Zeile ohne Feld, wie im Abschnitt mit den Sätzen ohne Vorsteuer),
    ``action`` (der Aufruf; ``save`` und ``reset`` sind die Knöpfe), ``status`` und ``answer`` (die Antwort des Servers als Text) oder ``network_error``. Ergebnis: ``calls``, ``messages``,
    ``reloads``, ``busy`` (die Knöpfe, während die Anfrage lief) und ``disabled`` (danach)."""
    harness, script, data = (tmp_path / name for name in ('harness.js', 'page.js', 'scenario.json'))
    harness.write_text(MINI_DOM_JS + HARNESS, encoding='utf-8')
    script.write_text(footer_function('appErrorText') + script_file('input_tax', set='/ustva/input-tax/set'), encoding='utf-8')
    data.write_text(json.dumps(scenario), encoding='utf-8')
    done = subprocess.run([NODE, str(harness), str(script), str(data)], capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def posted(booking_id, date):
    return [{'url': ROUTE, 'method': 'POST', 'headers': {'Content-Type': 'application/json'}, 'body': {'bookingId': booking_id, 'date': date}}]


@NO_NODE
def test_the_script_posts_the_id_of_the_row_and_the_date_of_the_field_and_reloads_when_it_worked(tmp_path):
    done = run_script(tmp_path, id=12, value='2026-02-03', action='ustvaInputSet(save, false)', status=200, answer=json.dumps({'success': True, 'changed': True}))
    assert (done['calls'], done['reloads'], done['messages']) == (posted(12, '2026-02-03'), 1, [])
    assert done['busy'] == [True, True] and done['disabled'] == [True, True]                  # beide Knöpfe sind gesperrt, solange die Seite neu lädt: kein zweiter Klick


@NO_NODE
def test_the_reset_posts_null_whatever_the_field_holds_and_needs_no_field(tmp_path):
    shown = run_script(tmp_path, id=7, value='2026-04-02', action='ustvaInputSet(reset, true)', status=200, answer=json.dumps({'success': True, 'changed': True}))
    assert (shown['calls'], shown['reloads']) == (posted(7, None), 1)
    without = run_script(tmp_path, id=8, no_field=True, action='ustvaInputSet(reset, true)', status=200, answer=json.dumps({'success': True, 'changed': False}))
    assert (without['calls'], without['reloads']) == (posted(8, None), 1)


@NO_NODE
@pytest.mark.parametrize('extra', [dict(value=''), dict(no_field=True)])
def test_saving_without_a_date_says_so_and_sends_nothing(tmp_path, extra):
    done = run_script(tmp_path, id=12, action='ustvaInputSet(save, false)', status=200, answer='{}', **extra)
    assert (done['calls'], done['reloads'], done['messages'], done['disabled']) == ([], 0, [['Bitte ein Datum eintragen.', 'error']], [False, False])


@NO_NODE
@pytest.mark.parametrize('status, answer, message', [
    (404, json.dumps({'success': False, 'error': INPUT_TAX_DATE_GONE}), INPUT_TAX_DATE_GONE),
    (400, json.dumps({'success': False, 'error': INPUT_TAX_DATE_INVALID}), INPUT_TAX_DATE_INVALID),
    (500, json.dumps({'success': False, 'error': INPUT_TAX_DATE_FAILED}), INPUT_TAX_DATE_FAILED),
    (200, json.dumps({'success': False}), 'Der Server hat die Anfrage abgelehnt (Status 200).'),
    (403, 'Anfrage von fremder Herkunft', 'Der Server hat die Anfrage abgelehnt (Status 403).'),
    (200, '', 'Der Server hat die Anfrage abgelehnt (Status 200).'),
    (200, json.dumps({'success': 'true'}), 'Der Server hat die Anfrage abgelehnt (Status 200).'),
    (400, json.dumps({'success': False, 'error': '<img src=x onerror=alert(1)>'}), '<img src=x onerror=alert(1)>'),
])
def test_a_refusal_stays_a_message_at_the_edge_and_frees_the_buttons_again(tmp_path, status, answer, message):
    done = run_script(tmp_path, id=12, value='2026-02-03', action='ustvaInputSet(save, false)', status=status, answer=answer)
    assert (done['calls'], done['reloads'], done['messages'], done['busy'], done['disabled']) == (posted(12, '2026-02-03'), 0, [[message, 'error']], [True, True], [False, False])


@NO_NODE
def test_a_lost_connection_is_a_message_and_frees_the_buttons_again(tmp_path):
    done = run_script(tmp_path, id=12, value='2026-02-03', action='ustvaInputSet(save, false)', network_error=True)
    assert (done['reloads'], done['messages'], done['disabled']) == (0, [['Die Verbindung zum Server ist fehlgeschlagen.', 'error']], [False, False])


def test_the_message_at_the_edge_is_shown_as_text_never_as_markup():
    """Die Meldung des Servers geht an ``appMsg`` der Fußzeile: Sie setzt den Text über ``textContent`` (der Test oben zeigt, dass das Skript der Seite sie unverändert übergibt)."""
    assert 'bar.textContent = text;' in footer_function('appMsg') and 'innerHTML' not in footer_function('appMsg')
    script = script_file('input_tax')
    assert "if (!date) { appMsg('Bitte ein Datum eintragen.', 'error'); return; }" in script and 'var date = null;' in script


def test_the_page_changes_nothing_and_reads_the_period_from_the_address_only(db):
    own_company(db)
    review_world(db)
    before = dump(db.db_name)
    for year, month, kind in every_period(2026):
        for all_rows in (False, True):
            assert review_page(db, year, month, kind, all_rows).count('<h3>') == 1
    assert dump(db.db_name) == before


# ═══ Die Route der Seite (GET) ════════════════════════════════════════════════
def test_the_routes_are_in_the_right_sets():
    """Die Seite ist ein GET in keiner Menge; das Setzen ist eine JSON-Route, die nur per POST antwortet."""
    for name in ('_ACTION_PATHS', '_GENERATE_PATHS', '_JSON_PATHS', '_POST_ONLY_JSON_PATHS', '_SEARCH_PATHS', '_UPLOAD_PATHS', '_LOCK_FREE_ROUTES', '_JSON_ANSWER_ROUTES'):
        assert INPUT_TAX_PATH not in getattr(server_app, name), name
    assert ROUTE in server_app._JSON_PATHS and ROUTE in server_app._POST_ONLY_JSON_PATHS and ROUTE in server_app._JSON_ANSWER_ROUTES
    for name in ('_ACTION_PATHS', '_GENERATE_PATHS', '_SEARCH_PATHS', '_UPLOAD_PATHS', '_LOCK_FREE_ROUTES'):
        assert ROUTE not in getattr(server_app, name), name


def test_the_page_answers_with_html_without_a_cookie_and_from_no_cache(server_port, login):
    own_company(login.db)
    review_world(login.db)
    response = get(server_port, '/ustva/input-tax?year=2026&month=3')
    assert response.status == 200 and response.headers['Content-Type'].startswith('text/html')
    assert response.headers.get('Set-Cookie') is None and response.headers.get_all('Cache-Control') == ['no-cache']
    assert 'Umsatzsteuer-Voranmeldung – Vorsteuer-Datum – März 2026' in response.text and len(review_rows(response.text)) == 5
    quarter = get(server_port, '/ustva/input-tax?year=2026&month=3&art=quartal&alle=1&from=2026-01-01&to=2026-01-31')       # ``from``/``to`` zählen hier nicht: kein Cookie
    assert quarter.status == 200 and '1. Quartal 2026' in quarter.text and quarter.headers.get('Set-Cookie') is None


@pytest.mark.parametrize('query', [
    '', 'year=2026', 'month=3', 'year=2026&month=13', 'year=2026&month=2&art=quartal', 'year=2026&month=3&art=x', 'year=2026&month=3&alle=0', 'year=2026&month=3&alle=true',
    'year=2026&month=3&alle=1&alle=1', 'year=2026&year=2025&month=3', 'year=2026&month=3&art=monat&art=quartal', 'from=2026-03-01&to=2026-03-31', 'year=x&month=3'])
def test_an_address_the_page_cannot_read_is_a_plain_400_and_changes_nothing(server_port, login, query):
    own_company(login.db)
    before = dump(login.db.db_name), tree(installation.userctx.DATA_ROOT)
    response = get(server_port, '/ustva/input-tax' + ('?' + query if query else ''))
    assert (response.status, response.text) == (400, 'Ungültiger Zeitraum.') and response.headers['Content-Type'] == 'text/plain; charset=utf-8'
    assert response.headers.get('Set-Cookie') is None and (dump(login.db.db_name), tree(installation.userctx.DATA_ROOT)) == before


def test_the_page_and_the_link_of_the_voranmeldung_lead_to_each_other(server_port, login):
    """Der Link der Voranmeldung führt zur Seite desselben Zeitraums, deren Link zurück zeigt auf die Voranmeldung desselben Zeitraums."""
    db = login.db
    own_company(db)
    _bank, child = expense(db, '2026-01-10')
    receipt(db, 'R-12', '2025-12-15', child)
    december = get(server_port, '/ustva?from=2025-12-01&to=2025-12-31')
    link = html_lib.unescape(re.search(r'<a href="(/ustva/input-tax\?[^"]*)">', december.text).group(1))
    assert link == '/ustva/input-tax?year=2025&month=12&art=monat'
    page = get(server_port, link)
    assert page.status == 200 and 'Dezember 2025 (01.12.2025 – 31.12.2025)' in page.text and shown_ids(page.text) == [child]
    back = html_lib.unescape(re.search(rf'<a href="([^"]*)">{INPUT_TAX_BACK_LABEL}</a>', page.text).group(1))
    again = get(server_port, back)
    assert again.status == 200 and 'Umsatzsteuer-Voranmeldung – Dezember 2025 (01.12.2025 – 31.12.2025)' in again.text
    quarter = get(server_port, '/ustva?from=2025-10-01&to=2025-12-31')
    quarter_link = html_lib.unescape(re.search(r'<a href="(/ustva/input-tax\?[^"]*)">', quarter.text).group(1))
    assert quarter_link == '/ustva/input-tax?year=2025&month=12&art=quartal'
    quarter_back = html_lib.unescape(re.search(rf'<a href="([^"]*)">{INPUT_TAX_BACK_LABEL}</a>', get(server_port, quarter_link).text).group(1))
    assert 'Umsatzsteuer-Voranmeldung – 4. Quartal 2025' in get(server_port, quarter_back).text


def test_without_ist_taxation_the_route_shows_the_sentence_and_no_row(server_port, login):
    review_world(login.db)
    own_company(login.db, 'soll')
    response = get(server_port, '/ustva/input-tax?year=2026&month=3')
    assert response.status == 200 and html_lib.escape(USTVA_SOLL_TEXT, quote=True) in response.text and 'data-ustva-id' not in response.text


def test_the_pages_write_nothing_into_the_books_and_the_data_folder(server_port, login):
    """Die Seite ist ein GET, der nur liest: Datenbank und Datenordner sind danach unverändert, kein Cookie."""
    own_company(login.db)
    review_world(login.db)
    before_db, before_tree = dump(login.db.db_name), tree(installation.userctx.DATA_ROOT)
    for query in ('year=2026&month=3', 'year=2026&month=3&alle=1', 'year=2026&month=3&art=quartal', 'year=2026&month=12&art=quartal&alle=1', 'year=2026&month=1', 'year=2025&month=12'):
        response = get(server_port, f'/ustva/input-tax?{query}')
        assert response.status == 200 and response.headers.get('Set-Cookie') is None, query
    assert dump(login.db.db_name) == before_db and tree(installation.userctx.DATA_ROOT) == before_tree


def test_a_text_with_markup_stays_escaped_over_the_server_too(server_port, login):
    own_company(login.db)
    _bank, child = expense(login.db, '2026-03-10', text=HOSTILE)
    login.db.set_input_tax_date(child, '2026-02-10')
    page = get(server_port, '/ustva/input-tax?year=2026&month=3').text
    assert HOSTILE not in page and html_lib.escape(HOSTILE, quote=True) in page


# ═══ Die Route zum Setzen (POST) ══════════════════════════════════════════════
def set_date(port, login, payload, headers=None):
    """``POST /ustva/input-tax/set`` wie die Seite: eigene Herkunft, Token als Header; ``payload`` ein Objekt oder fertiger Text; ein Header mit ``None`` entfällt."""
    body = payload if isinstance(payload, (str, bytes)) else json.dumps(payload)
    sent = {'Origin': own_origin(port), 'Content-Type': 'application/json', 'X-CSRF-Token': login.csrf, **(headers or {})}
    return send(port, 'POST', ROUTE, {name: value for name, value in sent.items() if value is not None}, body)


def answer(response):
    assert response.headers['Content-Type'].startswith('application/json')
    return json.loads(response.text)


def stored(db, booking_id):
    return input_tax_dates(db).get(booking_id)


def table_rows(db):
    with closing(db._get_connection()) as conn:
        return conn.execute('SELECT Booking_ID, InputTaxDate FROM BookingTaxDates ORDER BY Booking_ID').fetchall()


@pytest.fixture
def one_entry(login):
    """Ein Satz mit Vorsteuer und die Bankbewegung darüber."""
    bank, child = expense(login.db, '2026-03-10')
    return SimpleNamespace(child=child, bank=bank, db=login.db)


def test_a_get_is_405_and_sets_nothing(server_port, login, one_entry):
    for path in (ROUTE, f'{ROUTE}?bookingId={one_entry.child}&date=2026-02-01'):
        response = get(server_port, path)
        assert response.status == 405 and response.headers['Allow'] == 'POST'
    assert table_rows(one_entry.db) == []


@pytest.mark.parametrize('headers, status, text', [
    pytest.param({'Origin': FOREIGN_ORIGIN}, 403, 'fremder Herkunft', id='fremder-Origin'),
    pytest.param({'Sec-Fetch-Site': 'cross-site'}, 403, 'fremder Herkunft', id='cross-site'),
    pytest.param({'X-CSRF-Token': None}, 403, 'Sicherheits-Token', id='Token-fehlt'),
    pytest.param({'X-CSRF-Token': 'falsch'}, 403, 'Sicherheits-Token', id='Token-falsch'),
])
def test_a_request_from_a_foreign_page_or_without_a_token_sets_nothing(server_port, login, one_entry, headers, status, text):
    response = set_date(server_port, login, {'bookingId': one_entry.child, 'date': '2026-02-01'}, headers)
    assert response.status == status and text in response.text
    assert table_rows(one_entry.db) == []


@pytest.mark.parametrize('payload', [b'{', b'', b'[]', b'[1, 2]', b'"text"', b'null', b'42', b'\xff\xfe\x00{}'])
def test_a_body_that_is_no_json_object_is_the_400_of_every_json_route(server_port, login, one_entry, payload):
    response = set_date(server_port, login, payload)
    assert (response.status, answer(response)) == (400, BAD_REQUEST)
    assert table_rows(one_entry.db) == []


BAD_IDS = [None, 0, -1, 1.5, 1.0, '1.0', '01', ' 1', '1 ', '', 'abc', True, False, [1], {'a': 1}, 2 ** 63, '9223372036854775808', 10 ** 30, '１']


@pytest.mark.parametrize('booking_id', BAD_IDS, ids=repr)
def test_an_id_that_is_no_positive_whole_number_is_a_400_and_sets_nothing(server_port, login, one_entry, booking_id):
    response = set_date(server_port, login, {'bookingId': booking_id, 'date': '2026-02-01'})
    assert (response.status, answer(response)) == (400, BAD_REQUEST)
    assert table_rows(one_entry.db) == []


def test_a_request_without_an_id_or_without_a_date_is_a_400_and_sets_nothing(server_port, login, one_entry):
    for payload in ({'date': '2026-02-01'}, {'bookingId': one_entry.child}, {}, {'booking_id': one_entry.child, 'date': '2026-02-01'}):
        response = set_date(server_port, login, payload)
        assert (response.status, answer(response)) == (400, BAD_REQUEST), payload
    assert table_rows(one_entry.db) == []


@pytest.mark.parametrize('date', [5, 1.5, True, False, [], ['2026-02-01'], {}, {'a': 1}], ids=repr)
def test_a_date_that_is_neither_null_nor_text_is_a_400_before_anything_happens(server_port, login, one_entry, date):
    response = set_date(server_port, login, {'bookingId': one_entry.child, 'date': date})
    assert (response.status, answer(response)) == (400, BAD_REQUEST)
    assert table_rows(one_entry.db) == []


@pytest.mark.parametrize('date', ['2026-02-30', ' 2026-02-01', '2026-02-01 ', '2026-2-1', '2026/02/01', '01.02.2026', '1899-12-31', '2201-01-01', '', 'heute', '2026-02-01T00:00',
                                  '2026-13-01', '２０２６-０２-０１', '2026-02-01\n', '0000-00-00'])
def test_a_text_that_is_no_calendar_day_is_a_400_with_the_fixed_sentence_and_sets_nothing(server_port, login, one_entry, date):
    response = set_date(server_port, login, {'bookingId': one_entry.child, 'date': date})
    assert (response.status, answer(response)) == (400, {'success': False, 'error': INPUT_TAX_DATE_INVALID}) and INPUT_TAX_DATE_INVALID == 'Ungültiges Datum.'
    assert table_rows(one_entry.db) == []


def test_an_entry_that_does_not_exist_is_a_404_and_a_bank_movement_a_409_with_the_fixed_sentences(server_port, login, one_entry):
    for date in ('2026-02-01', None):
        missing = set_date(server_port, login, {'bookingId': 99999, 'date': date})
        assert (missing.status, answer(missing)) == (404, {'success': False, 'error': INPUT_TAX_DATE_GONE}), date
        movement = set_date(server_port, login, {'bookingId': one_entry.bank, 'date': date})
        assert (movement.status, answer(movement)) == (409, {'success': False, 'error': INPUT_TAX_DATE_ENTRY_ONLY}), date
    assert (INPUT_TAX_DATE_GONE, INPUT_TAX_DATE_ENTRY_ONLY) == ('Diesen Buchungssatz gibt es nicht (mehr).', 'Ein Vorsteuer-Datum gibt es nur an einem Buchungssatz.')
    assert table_rows(one_entry.db) == []


def test_setting_replacing_and_resetting_a_date_answers_whether_it_changed_something(server_port, login, one_entry):
    db, child = one_entry.db, one_entry.child
    steps = [('2026-02-03', True, '2026-02-03'), ('2026-02-03', False, '2026-02-03'), ('2026-04-10', True, '2026-04-10'), (None, True, None), (None, False, None)]
    for date, changed, now in steps:
        response = set_date(server_port, login, {'bookingId': child, 'date': date})
        assert (response.status, answer(response)) == (200, {'success': True, 'changed': changed}), date
        assert stored(db, child) == now and table_rows(db) == ([] if now is None else [(child, now)])


def test_an_id_as_digits_in_a_text_is_accepted_like_on_every_json_route(server_port, login, one_entry):
    response = set_date(server_port, login, {'bookingId': str(one_entry.child), 'date': '2026-02-03'})
    assert (response.status, answer(response)) == (200, {'success': True, 'changed': True}) and stored(one_entry.db, one_entry.child) == '2026-02-03'


def test_a_date_set_through_the_route_moves_the_input_tax_and_the_page_shows_it(server_port, login, one_entry):
    db, child = one_entry.db, one_entry.child
    own_company(db)
    assert kz_66(db.get_ustva(2026, 3, 'monat')) == minor('19.00') and review_rows(get(server_port, '/ustva/input-tax?year=2026&month=3').text) == []
    assert set_date(server_port, login, {'bookingId': child, 'date': '2026-02-03'}).status == 200
    assert (kz_66(db.get_ustva(2026, 2, 'monat')), kz_66(db.get_ustva(2026, 3, 'monat'))) == (minor('19.00'), 0)
    march = get(server_port, '/ustva/input-tax?year=2026&month=3').text
    assert review_rows(march) == ['10.03.2026 | 10.03.2026 |  |  | 6815 Bürobedarf | -119,00 | -19,00 | – | 03.02.2026 (gesetzt) | Februar 2026 |  | SpeichernZurücksetzen']
    assert [row for row in tables_of(march)[0][1:] if 'Februar 2026' in row] and shown_ids(march) == [child]
    assert set_date(server_port, login, {'bookingId': child, 'date': None}).status == 200
    assert kz_66(db.get_ustva(2026, 3, 'monat')) == minor('19.00') and review_rows(get(server_port, '/ustva/input-tax?year=2026&month=3').text) == []


def test_the_page_and_the_route_never_change_a_booking(server_port, login, one_entry):
    """Geschrieben wird nur eine Zeile von ``BookingTaxDates`` – Bankbewegung und Satz bleiben, wie sie sind."""
    with closing(one_entry.db._get_connection()) as conn:
        before = conn.execute('SELECT * FROM Bookings ORDER BY ID').fetchall()
    for payload in ({'bookingId': one_entry.child, 'date': '2026-02-03'}, {'bookingId': one_entry.child, 'date': None}, {'bookingId': one_entry.bank, 'date': '2026-02-03'}):
        set_date(server_port, login, payload)
    with closing(one_entry.db._get_connection()) as conn:
        assert conn.execute('SELECT * FROM Bookings ORDER BY ID').fetchall() == before


def test_an_unexpected_error_is_a_500_with_the_fixed_sentence_and_the_full_error_goes_to_the_log(server_port, login, one_entry, monkeypatch, capsys):
    def broken(self, *args, **kwargs):
        raise RuntimeError('geheimer Pfad /srv/ubuch/buch.db ist kaputt')
    monkeypatch.setattr(Database, 'set_input_tax_date', broken)
    response = set_date(server_port, login, {'bookingId': one_entry.child, 'date': '2026-02-03'})
    assert (response.status, answer(response)) == (500, {'success': False, 'error': INPUT_TAX_DATE_FAILED}) and INPUT_TAX_DATE_FAILED == 'Das Vorsteuer-Datum ließ sich nicht speichern.'
    assert 'geheimer Pfad' not in response.text and '/srv/' not in response.text and 'RuntimeError' not in response.text
    assert 'geheimer Pfad /srv/ubuch/buch.db ist kaputt' in capsys.readouterr().err                # der volle Fehler steht im Server-Log
    assert table_rows(one_entry.db) == []


def test_a_value_error_of_the_database_layer_never_shows_its_text(server_port, login, one_entry, monkeypatch):
    def broken(self, *args, **kwargs):
        raise ValueError('Ausnahmetext mit /srv/pfad')
    monkeypatch.setattr(Database, 'set_input_tax_date', broken)
    response = set_date(server_port, login, {'bookingId': one_entry.child, 'date': '2026-02-03'})
    assert (response.status, answer(response)) == (400, {'success': False, 'error': INPUT_TAX_DATE_INVALID}) and 'Ausnahmetext' not in response.text


def test_the_answers_carry_no_id_no_date_and_no_path(server_port, login, one_entry):
    for payload in ({'bookingId': 99999, 'date': '2026-02-03'}, {'bookingId': one_entry.bank, 'date': '2026-02-03'}, {'bookingId': one_entry.child, 'date': '2026-02-30'}):
        text = set_date(server_port, login, payload).text
        assert '99999' not in text and '2026-02' not in text and '/' not in text.replace('\\/', '') and 'Traceback' not in text


# ═══ Der Demo-Modus ═══════════════════════════════════════════════════════════
def test_in_demo_mode_the_route_works_like_anywhere_since_no_file_is_involved(server_port, monkeypatch):
    """Das Setzen schreibt nur eine Zeile in die Datenbank des Besuchers (wie das Verknüpfen eines Belegs); es geht keine Datei ein – der Demo-Modus sperrt es nicht."""
    login = SimpleNamespace(csrf=demo_site(monkeypatch))
    db = installation.open_db('demo')
    two_banks(db)
    own_company(db)
    _bank, child = expense(db, '2026-03-10')
    response = set_date(server_port, login, {'bookingId': child, 'date': '2026-02-03'})
    assert (response.status, answer(response)) == (200, {'success': True, 'changed': True}) and input_tax_dates(db).get(child) == '2026-02-03'
    page = get(server_port, '/ustva/input-tax?year=2026&month=3')
    assert page.status == 200 and 'demoBanner' in page.text and 'SpeichernZurücksetzen' in ' | '.join(' | '.join(rows) for rows in tables_of(page.text))
    assert answer(set_date(server_port, login, {'bookingId': child, 'date': None})) == {'success': True, 'changed': True}


# ═══ Der Bank-Editor ══════════════════════════════════════════════════════════
def editor_world(db):
    """Eine Bankbewegung mit drei Sätzen, denen je ein Vorsteuer-Datum gesetzt ist: ``kept`` (bleibt im Editor), ``removed`` (die Zeile entfällt) und ``imported`` (trägt eine Klammer der
    Quelle: Entfernt wird er nur von der Bankbewegung abgehängt); ``(Bankbewegung, kept, removed, imported)``."""
    bank = db.insert_booking('2026-03-10', Decimal('-357.00'), account_id=account_id(db, 'Probe-Giro'), booking_type='bank', recipient_client='Probe Lieferant', text='Sammelzahlung')

    def child(text):
        return db.insert_booking('2026-03-10', Decimal('-119.00'), coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), booking_type='entry', parent_booking_id=bank,
                                 entry_form='purpose_first', tax_rate=0.19, tax_amount=Decimal('-19.00'), text=text, document_number=f'ER-{text}')
    kept, removed, imported = child('Bleibt'), child('Entfällt'), child('Importiert')
    raw(db, "UPDATE Bookings SET SourceGroup = 'QUELLE-1' WHERE ID = ?", imported)
    for number, booking in enumerate((kept, removed, imported)):
        db.set_input_tax_date(booking, f'2026-02-0{number + 1}')
    return bank, kept, removed, imported


def test_saving_the_editor_unchanged_or_changed_keeps_the_date_of_every_row_it_keeps(db):
    """Der Editor schreibt jede vorhandene Zeile per UPDATE auf ihre ID (``_write_split_rows_in``), er löscht keine und legt sie nicht neu an: Das Datum bleibt."""
    bank, kept, removed, imported = editor_world(db)
    before = table_rows(db)
    post, _options = open_form(db, bank)
    submit(db, post)                                                                            # unverändert gespeichert
    assert table_rows(db) == before
    changed, _options = open_form(db, bank)
    row = changed['split_id'].index(str(kept))
    changed['split_text'][row], changed['split_docnr'][row], changed['split_amount'][row] = 'Geändert', 'ER-NEU', '-130.00'
    changed['text'] = ['Neuer Verwendungszweck']
    submit(db, changed)
    assert table_rows(db) == before and db.get_booking_by_id(kept)[15] == 'Geändert'            # der Satz ist geändert, sein Datum bleibt
    assert db.get_input_tax_review(2026, 3, 'monat').set_rows == () and effective_set_dates(db) == {kept, removed, imported}      # alle drei Daten wirken: Die Sätze hängen an der Bankbewegung
    assert [row[0] for row in db.get_child_bookings_for_bank(bank)] == [kept, removed, imported]  # dieselben IDs: nichts wurde gelöscht und neu angelegt


def test_a_row_the_user_removes_takes_its_date_with_it_and_an_imported_one_is_only_detached_and_keeps_it(db):
    bank, kept, removed, imported = editor_world(db)
    post, _options = open_form(db, bank)
    submit(db, drop_row(drop_row(post, removed), imported))
    assert table_rows(db) == [(kept, '2026-02-01'), (imported, '2026-02-03')]                     # der entfernte Satz ist gelöscht, sein Datum ging per Kaskade mit
    assert db.get_booking_by_id(removed) is None
    assert [row[0] for row in db.get_child_bookings_for_bank(bank)] == [kept]
    assert query(db, 'SELECT ParentBooking_ID, BookingType FROM Bookings WHERE ID = ?', (imported,)) == [(None, 'entry')]         # abgehängt: ein eigenständiger Satz, nicht gelöscht
    assert input_tax_dates(db).get(imported) == '2026-02-03'
    # der abgehängte Satz ist eigenständig ohne Kasse: Die Voranmeldung nennt ihn ``no_bank``, sein Datum wirkt nicht – es steht im Abschnitt, nicht unsichtbar
    assert [(row.booking_id, row.reason) for row in db.get_input_tax_review(2026, 3, 'monat').set_rows] == [(imported, IDLE_STANDALONE)]
    assert imported not in effective_set_dates(db) and kept in effective_set_dates(db)
    db.update_booking_fields(imported, parent_booking_id=bank)                                    # wieder zugeordnet (der nächste Abgleich tut es): Das Datum wirkt von selbst
    assert db.get_input_tax_review(2026, 3, 'monat').set_rows == () and imported in effective_set_dates(db)


def test_a_new_row_of_the_editor_has_no_date(db):
    bank, kept, removed, imported = editor_world(db)
    post, _options = open_form(db, bank)
    submit(db, add_row(post, split_amount='-10.00', split_coa=str(coa(db, 6815)), split_text='Neu'))
    assert table_rows(db) == [(kept, '2026-02-01'), (removed, '2026-02-02'), (imported, '2026-02-03')]


def test_deleting_an_entry_from_the_list_takes_its_date_with_it(db):
    bank, kept, removed, imported = editor_world(db)
    db.delete_transaction(removed)
    assert table_rows(db) == [(kept, '2026-02-01'), (imported, '2026-02-03')]
    db.delete_transaction(bank)                                                                  # die Bankbewegung nimmt ihre Sätze mit
    assert table_rows(db) == []
