# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Umsatzsteuer-Voranmeldung (2.10.5, Stufe 1): die Kennzahlen 81, 86, 66 und 83 aus den Buchungen – Seite ``/ustva`` (das PDF: ``test_ustva_pdf.py``).

Acht Teile.

* Die reinen Regeln (``db/ustva.py``): ``assign`` mit je einem Fall für jede Zeile der Zuordnungstabelle (Vorprüfung, T1–T11, Z1–Z16, R1–R7, Herkunft
  und Datum, dazu die Grenze von zwei Cent zwischen Steuer und Netto × Satz), die Rundung der Bemessungsgrundlage an EINER Stelle, Zeitraum, Bezeichnung und
  Dateiname, ``build_ustva`` mit von Hand gebauten Sätzen.
* Das Vorsteuer-Datum: ``input_tax_date`` (gesetzt, Belege, Satz), ``is_input_tax_entry``, die Fälle von ``assign`` je Zeile der Tabelle in ``docs/regeln/auswertungen.md``, die
  Abstimmung (Vorsteuer hier in Kz 66, in der EÜR anderswo, und umgekehrt – B nur für Sätze, die ohne die Datumsregel in Kz 66 stünden) und der Hinweis – von Hand gerechnet –, die Grenzen des
  Belegdatums (Jahr 1900 bis 2200, höchstens 366 Tage vor der Zahlung) und eine kleine Welt mit allen Fällen über jeden Monat.
* Die Steuer des Vordrucks (``Figure.form_tax``, Kz 83): volle Euro × Satz, ganzzahlig und an EINER Stelle (``FORM_RATES``); von Hand gerechnete Fälle, die
  gebuchte Steuer daneben (``tax``, gebuchte Umsatzsteuer, Rundungsdifferenz) und eine Eigenschaft über alle Bestände der Invarianten.
* **Die Invarianten** (Pflicht, **nicht lockern**): In der SuSa-Welt, in zufälligen Beständen (Seeds 1–5) und im Demobestand steht jeder gelesene Satz in
  genau einer Kennzahl, einem Grund unter „Nicht zugeordnet“ oder bei „neutral“; Betrag und Steuer gehen dabei weder verloren noch doppelt ein, und keine
  Steuer steht bei „neutral“. Die Zahl der Sätze wird mit eigener SQL gegengezählt (die EÜR, die Ergänzungen (a) und (b) und die Sätze, die nur ihr Vorsteuer-Datum
  in den Zeitraum bringt); die Abstimmung geht mit den beiden Verschiebungen der Vorsteuer auf.
* Feste Werte der SuSa-Welt (von Hand gerechnet), Wartekonten, Skonto, das Datum der Bankbewegung, jeder Grund unter „Nicht zugeordnet“; dazu Sätze auf Steuerkonten,
  Vorsteuer zu anderen Sätzen, die Höhe der Steuer (Wege der App), die Forderung als einziger ausgeblendeter eigenständiger Satz, Bankbewegungen, deren Sätze nicht ihren
  Betrag ergeben, und die Abstimmung, wenn die EÜR keine ganze Zahl liefert.
* ``get_euer_data`` ist durch das Herausziehen von ``_euer_entries``/``_euer_totals`` (und des Kassenumfangs ``_euer_cash_scope``) unverändert (SHA-256 am Stand VOR dem
  Umbau – ändert sich ein Wert, ist der Code zu ändern, nie der Schnappschuss).
* Die Seite: Ist-Versteuerung, Soll und „nicht festgelegt“, Aufbau, Maskierung, Skript.
* Adresse, Route, Diagnose-MCP: streng gelesen, kein Cookie beim PDF, nichts geschrieben, in keiner Aktionsmenge.

Alle Namen, Nummern und Beträge sind erfundene Testwerte; ein „heute“ steht nie als Konstante da (die Seite bekommt ein festes ``today``).
"""
import calendar
import dataclasses
import datetime
import hashlib
import html as html_lib
import importlib.util
import json
import re
import sqlite3
import sys
from contextlib import closing
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

import auth
from demo import seed as demo_seed
import userctx
from db import Database, ustva
from db.invoice_payments import PAYMENT_MARK
from db.ustva import (DOCUMENT_AFTER_PAYMENT, DOCUMENT_MAX_AGE_DAYS, DOCUMENT_TOO_OLD, DOCUMENT_UNREADABLE, DOCUMENTS_DIFFER, FORM_RATES, INPUT_OTHER_PERIOD, INPUT_TAX_RATES, KZ_66, KZ_81, KZ_86, LABEL_INPUT_SHIFT_IN,
                      LABEL_INPUT_SHIFT_OUT, LABEL_ROUNDING_DIFFERENCE, LABEL_VAT_BOOKED, LABEL_VAT_TOTAL, NEUTRAL, ORIGIN_DOCUMENT, ORIGIN_OWN, ORIGIN_SET, PAYMENT_UNREADABLE,
                      RATE_81, RATE_86, RECON_COLUMNS, RECON_UNKNOWN, SOURCE_INPUT_DATE, TAX_ACCOUNT_NUMBERS, TAX_TOLERANCE_MINOR, UNASSIGNED_REASONS, UNBALANCED_LABEL,
                      UNREADABLE, USTVA_DATE_TEXT, USTVA_FOOTER, USTVA_HINT_TEXT, USTVA_INPUT_ELSEWHERE_TEXT, USTVA_INPUT_LINK_LABEL, USTVA_INPUT_SHIFT_TEXT, USTVA_NOT_SHOWN_TEXT,
                      USTVA_OPEN_PERIOD_TEXT, USTVA_PDF_NOT_IST_TEXT, USTVA_RECON_TEXT, USTVA_ROUNDING_TEXT, USTVA_SIGN_TEXT, USTVA_SMALL_BUSINESS_TEXT,
                      USTVA_SOLL_TEXT, USTVA_UNASSIGNED_TEXT, USTVA_UNSET_TEXT, Assignment, InputTaxDate, UstvaEntry, assign, build_ustva, document_dates_of,
                      format_recon, format_whole, input_tax_date, is_calendar_quarter, is_input_tax_entry, period_label, quarter_end_month, tax_on_whole_euros,
                      ustva_filename, ustva_period, whole_euros)
from money import FACTOR, from_minor, to_minor
from server.pages import Header1
from server.pages_bwa import REPORT_PAGES, reports_submenu
from server.pages_ustva import INPUT_TAX_PATH, INVALID_PERIOD_ERROR, PageUstva, UstvaQuery, input_tax_address, read_kind, read_ustva_pdf_query
from server.period import MONTHS_ALWAYS, period_filter_widget
from tests import susa_helpers as helpers
from tests.dom_helpers import Dom, assert_same_structure
from tests.http_client import get
from tests.installation import dump, tree
from tests.liquidity_helpers import random_books, two_banks
from tests.susa_helpers import account_id, coa, mask, minor, paid_invoice, raw, raw_bank, raw_entry
from tests.test_period_menu_row import header3
from tests.test_skonto_mixed_booking import mixed_invoice
from tests.test_skonto_reports import invoice_of, pay as pay_invoice

FIXED = datetime.date(2026, 11, 3)                # ein fester Tag, nie die Uhr (tests/test_clock_at_import.py)
PERIOD = ('2026-03-01', '2026-03-31')
BRANDS = ('DATEV', 'WISO', 'ELSTER')
HOSTILE = '<script>alert(1)</script>"\'&x'
TOOL_PATH = Path(__file__).resolve().parent.parent / 'tools' / 'mcp_ubuchhaltung.py'
WAITING = (4340, 4345, 4405)
INPUT_REASONS = ('tax_without_rate', 'input_other_rate', 'rate_tax_mismatch')            # die Gründe der Vorsteuer neben Kz 66 (die Wege Z9 bis Z11)
RECON_HEAD = ' | '.join(RECON_COLUMNS)                                                      # die Kopfzeile der Abstimmung, wie ``tables_of`` sie liest


# ═══ Hilfen ═══════════════════════════════════════════════════════════════════
def entry(form, coa_number, counter_number, amount, tax='0', rate=None, **fields):
    """Ein Satz für ``assign``: Beträge in Euro als Text (``None`` = nicht lesbar), Quelle ``euer``, Datum im März 2026."""
    values = {'booking_id': 1, 'source': 'euer', 'entry_date': '2026-03-10', 'parent_date': None, 'asset_transfer': False}
    values.update(fields)
    return UstvaEntry(form=form, coa_number=coa_number, counter_number=counter_number, rate=rate, **values,
                      amount=None if amount is None else minor(amount), tax=None if tax is None else minor(tax))


def expect(target, account, base, tax):
    """Die erwartete Zuordnung, Beträge in Euro als Text."""
    return Assignment(target, account, minor(base), minor(tax))


def numbers_of(value):
    """Alle Zahlen eines Berichts (verschachtelte Datenklassen, Tupel), ohne Texte und Wahrheitswerte."""
    found = []

    def walk(item):
        if dataclasses.is_dataclass(item):
            for field in dataclasses.fields(item):
                walk(getattr(item, field.name))
        elif isinstance(item, (tuple, list)):
            for part in item:
                walk(part)
        elif not isinstance(item, (str, bool)) and item is not None:
            found.append(item)
    walk(value)
    return found


def check_invariants(report, where=''):
    """Die Invarianten – Pflicht, nicht lockern: Jeder gelesene Satz steht in genau einer Kennzahl, einem Grund (auch ``unreadable``) oder bei ``neutral``;
    Betrag und Steuer der lesbaren Sätze gehen ohne Rest und nicht doppelt ein (die Basis von Kz 66 steht als −Netto: eine Ausgabe ist dort positiv);
    bei ``neutral`` steht nie eine Steuer; und: ``unreadable_count`` ist die Zahl des Grundes ``unreadable`` (er steht in ``unassigned``, damit die Seite
    ihn nennt – eine zweite Zählung daneben gäbe es doppelt)."""
    def count(figure):
        return sum(line.count for line in figure.accounts)
    figure_81, figure_86 = report.figures
    placed = count(figure_81) + count(figure_86) + count(report.input_tax) + sum(group.count for group in report.unassigned) + report.neutral_count
    assert placed == report.read_count, (where, 'Zahl', placed, report.read_count)
    net = figure_81.base + figure_86.base - report.input_tax.base + report.unassigned_net + report.neutral_net
    assert net == report.read_net, (where, 'Netto', net, report.read_net)
    tax = figure_81.tax + figure_86.tax - report.input_tax.tax + report.unassigned_tax + report.neutral_tax
    assert tax == report.read_tax, (where, 'Steuer', tax, report.read_tax)
    assert report.neutral_tax == 0, (where, 'neutral trägt Steuer')
    unreadable = [group.count for group in report.unassigned if group.key == UNREADABLE]
    assert report.unreadable_count == (unreadable[0] if unreadable else 0), where
    # Gruppen und Konten: die Anzahl, das Netto und die Steuer eines Grundes sind die Summen seiner Konten
    for group in report.unassigned:
        assert group.count == sum(line.count for line in group.accounts) and group.net == sum(line.base for line in group.accounts), (where, group.key)
        assert group.tax == sum(line.tax for line in group.accounts), (where, group.key)
    for figure in (figure_81, figure_86, report.input_tax):
        assert figure.base == sum(line.base for line in figure.accounts) and figure.tax == sum(line.tax for line in figure.accounts), (where, figure.key)
    assert report.vat_total == figure_81.tax + figure_86.tax                                       # die gebuchte Steuer: die Invarianten rechnen mit ``Figure.tax``
    assert report.form_vat_total == figure_81.form_tax + figure_86.form_tax and report.rounding_difference == report.vat_total - report.form_vat_total
    assert report.prepayment == report.form_vat_total - report.input_tax.tax and report.input_tax.form_tax == report.input_tax.tax     # Kz 83 aus der Steuer des Vordrucks
    assert report.recon_page == report.vat_total - report.input_tax.tax                           # die Abstimmung mit der EÜR bleibt bei der gebuchten Steuer
    assert (report.recon_euer is None) == (report.recon_difference is None), where                # die Abstimmung steht ganz da oder gar nicht
    # die EÜR zählt die Vorsteuer mit der Zahlung, die Seite nach dem Vorsteuer-Datum: in Kz 66 hier, in der EÜR anderswo (A) wird addiert, in der EÜR hier, in Kz 66 anderswo (B) abgezogen;
    # ohne beide ist es die frühere Form (gebuchte Steuer der Kennzahlen minus EÜR)
    assert report.recon_euer is None or report.recon_difference == report.recon_page + report.input_shift_in - report.input_shift_out - report.recon_euer, where
    assert report.recon_euer is None or (report.input_shift_in, report.input_shift_out) != (0, 0) or report.recon_difference == report.recon_page - report.recon_euer, where
    shifted = [group for group in report.unassigned if group.key == INPUT_OTHER_PERIOD]
    assert report.input_shift_out == 0 or shifted, (where, 'B ohne Sätze unter input_other_period')
    assert report.input_shift_in == 0 or count(report.input_tax) > 0, (where, 'A ohne Sätze in Kz 66')
    carries_input_tax = count(report.input_tax) + sum(group.count for group in report.unassigned if group.key in INPUT_REASONS)
    assert 0 <= report.input_hint_count <= carries_input_tax and (report.input_hint_count > 0 or report.input_hint_tax == 0), (where, 'Hinweis')
    assert all(isinstance(number, int) and not isinstance(number, bool) for number in numbers_of(report)), (where, 'nicht nur ganze Zahlen')


def every_period(year):
    """Jeden Monat und jedes Quartal eines Jahres als ``(Jahr, Monat, Art)``."""
    return [(year, month, 'monat') for month in range(1, 13)] + [(year, month, 'quartal') for month in (3, 6, 9, 12)]


def in_places(report):
    """Der Bericht als einfache Werte (Euro als Text): ``{Kz: (Basis, Steuer)}``, die Gründe ``[(Grund, Anzahl, Netto, Steuer)]``."""
    def euro(value):
        return str(from_minor(value))
    result = {figure.kz: (euro(figure.base), euro(figure.tax)) for figure in (*report.figures, report.input_tax)}
    result['groups'] = [(group.key, group.count, euro(group.net), euro(group.tax)) for group in report.unassigned]
    return result


def bank_with_child(db, bank_date, bank_amount, child_date, child_amount, number, counter=1800, form='purpose_first', account='Probe-Giro', **extra):
    """Eine Bankbewegung auf ``account`` mit EINEM Satz darunter (Kontonummern; Beträge in Euro als Text); ``(Bankbewegung, Satz)`` als IDs."""
    bank = db.insert_booking(bank_date, Decimal(bank_amount), account_id=account_id(db, account), booking_type='bank')
    child = db.insert_booking(child_date, Decimal(child_amount), coa_id=coa(db, number), counter_coa_id=coa(db, counter), booking_type='entry',
                              parent_booking_id=bank, entry_form=form, **extra)
    return bank, child


def own_company(db, vat_method='ist', name='Eigene Firma GmbH'):
    """Die eigene Firma mit ihrer Besteuerungsart."""
    return db.insert_contact(contact_type='own', entity_type='company', display_name=name, company_name=name, vat_method=vat_method)


@pytest.fixture
def db(tmp_db):
    """Eine leere Datenbank mit den zwei Bankkonten „Probe-Giro“ (1800) und „Probe-Zweit“ (1810) neben der Kasse (1600)."""
    two_banks(tmp_db)
    return tmp_db


@pytest.fixture(scope='module')
def worlds(tmp_path_factory):
    """Die SuSa-Welt, die zufälligen Bestände (Seeds 1–5) und der Demobestand, einmal gebaut; die Datenwurzel liegt unter ``tmp_path_factory`` – nichts
    landet im echten data/ (``pytest.MonkeyPatch.context``, weil eine modulweite Fixture den ``monkeypatch`` je Test nicht nutzen darf). In der SuSa-Welt
    ist die Besteuerungsart der eigenen Firma Ist-Versteuerung (für die Seite)."""
    root = tmp_path_factory.mktemp('ustva_worlds')
    built = {}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(userctx, 'DATA_ROOT', str(root / 'data'))
        patch.setattr(auth, 'AUTH_DB', str(root / 'data' / 'auth.db'))
        userctx._mode_cache.clear()
        built['susa'] = helpers.build_susa_world(Database(str(root / 'susa.db'))).db
        own_company(built['susa'])
        for seed in (1, 2, 3, 4, 5):
            built[f'random{seed}'] = Database(str(root / f'random{seed}.db'))
            random_books(built[f'random{seed}'], seed)
        demo = Database(str(root / 'demo.db'))
        demo.load_test_seed_data(include_invoices=False, include_dated=False)
        demo_seed.load_demo_scenario(demo, today=FIXED, profile='test')
        built['demo'] = demo
    userctx._mode_cache.clear()
    return built


WORLD_NAMES = ['susa', 'random1', 'random2', 'random3', 'random4', 'random5', 'demo']


# ═══ Die Zuordnung eines Satzes ═══════════════════════════════════════════════
# (Kennung, Satz, erwartete Zuordnung): Beträge in Euro, Netto = Betrag − Steuer. Jede Zeile der Tabellen in ``docs/regeln/auswertungen.md`` hat mindestens einen Fall.
ASSIGNMENTS = [
    # Vorprüfung
    ('V-unreadable-amount', entry('purpose_first', 4400, 1800, None, '19.00', 0.19), Assignment(UNREADABLE, None, 0, 0)),
    ('V-unreadable-tax', entry('purpose_first', 4400, 1800, '119.00', None, 0.19), Assignment(UNREADABLE, None, 0, 0)),
    ('V-zero-and-zero', entry('purpose_first', 4400, 1800, '0', '0', 0.19), expect(NEUTRAL, None, '0', '0')),
    ('V-tax-without-amount', entry('purpose_first', 4400, 1800, '0', '19.00', 0.19), expect('rate_tax_mismatch', 4400, '-19.00', '19.00')),
    # Spiegel und Umbuchungen
    ('T1-mirror-coa', entry('mirror_coa', 1800, 1810, '-500.00'), expect(NEUTRAL, None, '-500.00', '0')),
    ('T1-mirror-counter', entry('mirror_counter', 1800, 1810, '500.00'), expect(NEUTRAL, None, '500.00', '0')),
    ('T1-mirror-legacy', entry('mirror_legacy', 1810, 1800, '12.00'), expect(NEUTRAL, None, '12.00', '0')),
    ('T2-mirror-with-tax', entry('mirror_counter', 1800, 1810, '-500.00', '-95.00', 0.19), expect('tax_other', 1810, '-405.00', '-95.00')),
    ('T3-waiting-4405-to-4400', entry('transfer', 4405, 4400, '119.00', '19.00', 0.19), expect(KZ_81, 4400, '100.00', '19.00')),
    ('T3-waiting-4345-to-4300', entry('transfer', 4345, 4300, '107.00', '7.00', 0.07), expect(KZ_86, 4300, '100.00', '7.00')),
    ('T3-debtor-side', entry('transfer', 10000, 4400, '119.00', '19.00', 0.19), expect(KZ_81, 4400, '100.00', '19.00')),
    ('T3-4340-to-4185', entry('transfer', 4340, 4185, '100.00'), expect('account_4185', 4185, '100.00', '0')),
    ('T3-4340-to-4184', entry('transfer', 4340, 4184, '100.00'), expect('zero_rate', 4184, '100.00', '0')),
    ('T3-other-rate', entry('transfer', 4405, 4400, '116.00', '16.00', 0.16), expect('other_rate', 4400, '100.00', '16.00')),
    # Die zurückgenommene Zahlungsumbuchung „Erlöskonto an Wartekonto“: dieselbe Buchung wie „Wartekonto an Erlöskonto“ mit umgekehrtem Vorzeichen – sie mindert
    ('T4-reversal-reduces-81', entry('transfer', 4400, 4405, '119.00', '19.00', 0.19), expect(KZ_81, 4400, '-100.00', '-19.00')),
    ('T4-reversal-reduces-86', entry('transfer', 4300, 4345, '107.00', '7.00', 0.07), expect(KZ_86, 4300, '-100.00', '-7.00')),
    ('T4-reversal-with-a-negative-amount-is-a-payment', entry('transfer', 4400, 4405, '-119.00', '-19.00', 0.19), expect(KZ_81, 4400, '100.00', '19.00')),
    ('T4-reversal-other-rate', entry('transfer', 4400, 4405, '116.00', '16.00', 0.16), expect('other_rate', 4400, '-100.00', '-16.00')),
    ('T4-reversal-without-tax', entry('transfer', 4184, 4340, '100.00'), expect('zero_rate', 4184, '-100.00', '0')),
    ('T4-reversal-tax-does-not-fit', entry('transfer', 4400, 4405, '119.00', '10.00', 0.19), expect('rate_tax_mismatch', 4400, '-109.00', '-10.00')),
    ('T4-reversal-in-another-period', entry('transfer', 4400, 4405, '119.00', '19.00', 0.19, parent_date='2026-04-02'), expect('other_date', 4400, '-100.00', '-19.00')),
    ('T4-revenue-to-debtor-stays', entry('transfer', 4400, 10000, '119.00', '19.00', 0.19), expect('transfer_other', 4400, '100.00', '19.00')),
    ('T4-asset-sale-to-waiting-stays', entry('transfer', 6885, 4405, '119.00', '19.00', 0.19), expect('transfer_other', 6885, '100.00', '19.00')),
    ('T5-chain-without-tax', entry('transfer', 10000, 4405, '119.00'), expect(NEUTRAL, None, '119.00', '0')),
    ('T6-chain-with-tax', entry('transfer', 10000, 4405, '119.00', '19.00', 0.19), expect('transfer_other', 4405, '100.00', '19.00')),
    ('T7-asset-transfer', entry('transfer', 6220, 520, '400.00', asset_transfer=True), expect(NEUTRAL, None, '400.00', '0')),
    ('T8-asset-transfer-with-tax', entry('transfer', 6220, 520, '400.00', '64.00', 0.16, asset_transfer=True), expect('transfer_other', 520, '336.00', '64.00')),
    ('T8-trade-in-of-an-asset', entry('transfer', 520, 4845, '11900.00', '1900.00', 0.19, asset_transfer=True), expect('transfer_other', 4845, '10000.00', '1900.00')),
    ('T8-trade-in-with-the-revenue-account-first', entry('transfer', 4845, 520, '-11900.00', '-1900.00', 0.19, asset_transfer=True),
     expect('transfer_other', 520, '-10000.00', '-1900.00')),
    ('T8-an-entry-of-the-depreciation-plan-is-no-payment-of-an-invoice', entry('transfer', 4405, 4400, '119.00', '19.00', 0.19, asset_transfer=True),
     expect('transfer_other', 4400, '100.00', '19.00')),
    ('T8-tax-without-a-rate', entry('transfer', 520, 4845, '11900.00', '1900.00', asset_transfer=True), expect('transfer_other', 4845, '10000.00', '1900.00')),
    # Die AfA alter Form (Aufwandskonto, kein Gegenkonto) ist keine Zahlung: ohne Steuer neutral, mit Steuer nie Vorsteuer – auch nicht nach einem Vorsteuer-Datum
    ('T7-depreciation-without-a-counter-account', entry('purpose_first', 6220, None, '-600.00', asset_transfer=True), expect(NEUTRAL, None, '-600.00', '0')),
    ('T8-depreciation-without-a-counter-account', entry('purpose_first', 6220, None, '-119.00', '-19.00', 0.19, asset_transfer=True, input_date='2026-04-05', input_origin='set'),
     expect('transfer_other', 6220, '-100.00', '-19.00')),
    # Privat an Erlöskonto mit Steuer (der Privatanteil einer Zahlung): nach den Erlösregeln; ohne Steuer, in der Gegenrichtung und gegen jedes andere Konto bleibt es beim Grund
    ('T9-private-to-revenue-with-tax', entry('transfer', 2100, 4645, '119.00', '19.00', 0.19), expect(KZ_81, 4645, '100.00', '19.00')),
    ('T9-private-to-revenue-at-7-percent', entry('transfer', 2100, 4630, '107.00', '7.00', 0.07), expect(KZ_86, 4630, '100.00', '7.00')),
    ('T9-private-to-revenue-other-rate', entry('transfer', 2100, 4645, '116.00', '16.00', 0.16), expect('other_rate', 4645, '100.00', '16.00')),
    ('T9-private-to-revenue-tax-without-rate', entry('transfer', 2100, 4645, '119.00', '19.00'), expect('tax_without_rate', 4645, '100.00', '19.00')),
    ('T9-private-to-revenue-without-tax', entry('transfer', 2100, 4645, '100.00', '0', 0.19), expect('private_transfer', 4645, '100.00', '0')),
    ('T9-private-to-revenue-in-another-period', entry('transfer', 2100, 4645, '119.00', '19.00', 0.19, parent_date='2026-04-02'), expect('other_date', 4645, '100.00', '19.00')),
    ('T9-revenue-to-private-with-tax', entry('transfer', 4645, 2100, '-119.00', '-19.00', 0.19), expect('private_transfer', 4645, '-100.00', '-19.00')),
    ('T9-private-to-expense-with-tax', entry('transfer', 2100, 6815, '119.00', '19.00', 0.19), expect('private_transfer', 6815, '100.00', '19.00')),
    ('T9-private-to-asset-sale-with-tax', entry('transfer', 2100, 6885, '119.00', '19.00', 0.19), expect('private_transfer', 6885, '100.00', '19.00')),
    ('T9-loss-to-private', entry('transfer', 6815, 2100, '-50.00'), expect('private_transfer', 6815, '-50.00', '0')),
    ('T10-tax', entry('transfer', 3150, 3160, '100.00', '19.00', 0.19), expect('transfer_other', 3160, '81.00', '19.00')),
    ('T10-sales-on-the-coa-side', entry('transfer', 4400, 3150, '-100.00'), expect('transfer_other', 3150, '-100.00', '0')),
    ('T10-sales-on-the-counter-side', entry('transfer', 3150, 4300, '-100.00'), expect('transfer_other', 4300, '-100.00', '0')),
    ('T10-no-counter', entry('transfer', 4400, None, '-100.00'), expect('transfer_other', 4400, '-100.00', '0')),
    ('T10-the-same-account-twice', entry('transfer', 4400, 4400, '119.00', '19.00', 0.19), expect('transfer_other', 4400, '100.00', '19.00')),        # ein Satz einer Quelle
    ('T11-plain-transfer', entry('transfer', 3150, 3160, '100.00'), expect(NEUTRAL, None, '100.00', '0')),
    # Zahlungen
    ('Z1-no-account-first', entry('purpose_first', None, 1800, '50.00'), expect('no_account', None, '50.00', '0')),
    ('Z1-no-account-second', entry('liquid_first', 1800, None, '-50.00', '-8.00'), expect('no_account', None, '-42.00', '-8.00')),
    ('Z2-waiting-4405', entry('purpose_first', 4405, 1800, '119.00', '19.00', 0.19), expect('waiting', 4405, '100.00', '19.00')),
    ('Z2-waiting-4340', entry('liquid_first', 1800, 4340, '100.00'), expect('waiting', 4340, '100.00', '0')),
    ('Z2-waiting-4345', entry('purpose_first', 4345, 1800, '107.00', '7.00', 0.07), expect('waiting', 4345, '100.00', '7.00')),
    ('Z3-debtor', entry('liquid_first', 1800, 10000, '119.00'), expect(NEUTRAL, None, '119.00', '0')),
    ('Z4-debtor-with-tax', entry('purpose_first', 10000, 1800, '119.00', '19.00', 0.19), expect('tax_other', 10000, '100.00', '19.00')),
    ('Z6-private', entry('liquid_first', 1800, 2100, '-80.00'), expect(NEUTRAL, None, '-80.00', '0')),
    ('Z7-private-with-tax', entry('purpose_first', 2100, 1800, '-119.00', '-19.00', 0.19), expect('private_tax', 2100, '-100.00', '-19.00')),
    ('Z8-expense-without-tax', entry('purpose_first', 6815, 1800, '-50.00'), expect(NEUTRAL, None, '-50.00', '0')),
    ('Z8-asset-without-tax', entry('purpose_first', 520, 1800, '-1000.00'), expect(NEUTRAL, None, '-1000.00', '0')),
    ('Z9-tax-without-rate', entry('purpose_first', 6815, 1800, '-58.00', '-8.00'), expect('tax_without_rate', 6815, '-50.00', '-8.00')),
    ('Z10-input-tax-at-5-5-percent', entry('purpose_first', 6815, 1800, '-105.50', '-5.50', 0.055), expect('input_other_rate', 6815, '-100.00', '-5.50')),
    ('Z10-input-tax-at-20-percent', entry('purpose_first', 6815, 1800, '-120.00', '-20.00', 0.2), expect('input_other_rate', 6815, '-100.00', '-20.00')),
    ('Z10-input-tax-at-15-percent', entry('purpose_first', 6815, 1800, '-115.00', '-15.00', 0.15), expect('input_other_rate', 6815, '-100.00', '-15.00')),
    ('Z10-refund-at-another-rate', entry('purpose_first', 6815, 1800, '23.00', '3.00', 0.15), expect('input_other_rate', 6815, '20.00', '3.00')),
    ('Z11-signs-differ', entry('purpose_first', 6815, 1800, '-119.00', '19.00', 0.19), expect('rate_tax_mismatch', 6815, '-138.00', '19.00')),
    ('Z11-tiny-amount-opposite-signs', entry('purpose_first', 6815, 1800, '-0.04', '0.01', 0.19), expect('rate_tax_mismatch', 6815, '-0.05', '0.01')),
    ('Z11-input-tax-too-low', entry('purpose_first', 6815, 1800, '-119.00', '-7.00', 0.19), expect('rate_tax_mismatch', 6815, '-112.00', '-7.00')),
    ('Z11-input-tax-equals-the-amount', entry('purpose_first', 6815, 1800, '-19.00', '-19.00', 0.19), expect('rate_tax_mismatch', 6815, '0', '-19.00')),
    ('Z11-input-tax-of-7-percent-too-high', entry('purpose_first', 6850, 1800, '-107.00', '-17.00', 0.07), expect('rate_tax_mismatch', 6850, '-90.00', '-17.00')),
    ('Z11-input-tax-3-cents-more', entry('purpose_first', 6815, 1800, '-119.03', '-19.03', 0.19), expect('rate_tax_mismatch', 6815, '-100.00', '-19.03')),
    ('Z11-input-tax-3-cents-less', entry('purpose_first', 6815, 1800, '-118.97', '-18.97', 0.19), expect('rate_tax_mismatch', 6815, '-100.00', '-18.97')),
    ('Z11-input-tax-of-7-percent-3-cents-more', entry('purpose_first', 6850, 1800, '-107.03', '-7.03', 0.07), expect('rate_tax_mismatch', 6850, '-100.00', '-7.03')),
    ('Z11-input-tax-just-over-2-cents', entry('purpose_first', 6815, 1800, '-119.0201', '-19.0201', 0.19), expect('rate_tax_mismatch', 6815, '-100.00', '-19.0201')),
    ('Z11-input-tax-at-16-percent-too-low', entry('purpose_first', 6815, 1800, '-116.00', '-7.00', 0.16), expect('rate_tax_mismatch', 6815, '-109.00', '-7.00')),
    ('Z11-input-tax-at-16-percent-signs-differ', entry('purpose_first', 6815, 1800, '-116.00', '16.00', 0.16), expect('rate_tax_mismatch', 6815, '-132.00', '16.00')),
    ('Z11-input-tax-at-16-percent-3-cents-more', entry('purpose_first', 6815, 1800, '-116.03', '-16.03', 0.16), expect('rate_tax_mismatch', 6815, '-100.00', '-16.03')),
    ('Z11-input-tax-at-5-percent-too-high-money-first', entry('liquid_first', 1800, 6850, '-105.00', '-9.00', 5), expect('rate_tax_mismatch', 6850, '-96.00', '-9.00')),
    ('Z11-asset-purchase-at-16-percent-too-low', entry('purpose_first', 520, 1800, '-1160.00', '-60.00', 0.16), expect('rate_tax_mismatch', 520, '-1100.00', '-60.00')),
    ('Z12-input-tax', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19), expect(KZ_66, 6815, '100.00', '19.00')),
    ('Z12-input-tax-money-first', entry('liquid_first', 1800, 6850, '-53.50', '-3.50', 0.07), expect(KZ_66, 6850, '50.00', '3.50')),
    ('Z12-input-tax-at-16-percent', entry('purpose_first', 6815, 1800, '-116.00', '-16.00', 0.16), expect(KZ_66, 6815, '100.00', '16.00')),
    ('Z12-input-tax-at-5-percent-money-first', entry('liquid_first', 1800, 6850, '-105.00', '-5.00', 5), expect(KZ_66, 6850, '100.00', '5.00')),
    ('Z12-asset-purchase', entry('purpose_first', 520, 1800, '-1190.00', '-190.00', 19), expect(KZ_66, 520, '1000.00', '190.00')),
    ('Z12-asset-purchase-at-16-percent', entry('purpose_first', 520, 1800, '-1160.00', '-160.00', 0.16), expect(KZ_66, 520, '1000.00', '160.00')),
    ('Z12-refund-reduces', entry('purpose_first', 6815, 1800, '23.80', '3.80', 0.19), expect(KZ_66, 6815, '-20.00', '-3.80')),
    ('Z12-refund-at-16-percent', entry('purpose_first', 6815, 1800, '23.20', '3.20', 0.16), expect(KZ_66, 6815, '-20.00', '-3.20')),
    ('Z12-refund-at-5-percent', entry('purpose_first', 6850, 1800, '21.00', '1.00', 5), expect(KZ_66, 6850, '-20.00', '-1.00')),
    ('Z12-input-tax-at-16-percent-2-cents-more', entry('purpose_first', 6815, 1800, '-116.02', '-16.02', 0.16), expect(KZ_66, 6815, '100.00', '16.02')),
    ('Z12-input-tax-2-cents-more', entry('purpose_first', 6815, 1800, '-119.02', '-19.02', 0.19), expect(KZ_66, 6815, '100.00', '19.02')),
    ('Z12-input-tax-2-cents-less', entry('purpose_first', 6815, 1800, '-118.98', '-18.98', 0.19), expect(KZ_66, 6815, '100.00', '18.98')),
    ('Z12-input-tax-of-7-percent-2-cents-more', entry('purpose_first', 6850, 1800, '-107.02', '-7.02', 0.07), expect(KZ_66, 6850, '100.00', '7.02')),
    ('Z12-input-tax-just-under-2-cents', entry('purpose_first', 6815, 1800, '-119.0199', '-19.0199', 0.19), expect(KZ_66, 6815, '100.00', '19.0199')),
    ('Z12-refund-2-cents-more', entry('purpose_first', 6815, 1800, '119.02', '19.02', 0.19), expect(KZ_66, 6815, '-100.00', '-19.02')),
    ('Z13-tax-account-1406', entry('purpose_first', 1406, 1800, '-19.00'), expect('tax_account', 1406, '-19.00', '0')),
    ('Z13-tax-account-1401-money-first', entry('liquid_first', 1800, 1401, '-7.00'), expect('tax_account', 1401, '-7.00', '0')),
    ('Z13-tax-account-3806', entry('purpose_first', 3806, 1800, '19.00'), expect('tax_account', 3806, '19.00', '0')),
    ('Z13-tax-account-3801-money-first', entry('liquid_first', 1800, 3801, '7.00'), expect('tax_account', 3801, '7.00', '0')),
    ('Z13-tax-account-with-tax', entry('purpose_first', 3801, 1800, '7.00', '0.49', 0.07), expect('tax_account', 3801, '6.51', '0.49')),
    ('Z14-other-account', entry('purpose_first', 3150, 1800, '5000.00'), expect(NEUTRAL, None, '5000.00', '0')),
    ('Z14-money-account', entry('purpose_first', 1810, 1800, '10.00'), expect(NEUTRAL, None, '10.00', '0')),
    ('Z14-settlement-account-3820', entry('purpose_first', 3820, 1800, '-500.00'), expect(NEUTRAL, None, '-500.00', '0')),          # Zahllast: kein Steuerkonto der Liste
    ('Z14-settlement-account-3830', entry('liquid_first', 1800, 3830, '-500.00'), expect(NEUTRAL, None, '-500.00', '0')),
    ('V-zero-and-zero-on-a-tax-account', entry('purpose_first', 1406, 1800, '0', '0'), expect(NEUTRAL, None, '0', '0')),
    ('Z15-other-account-with-tax', entry('purpose_first', 3150, 1800, '5010.00', '10.00', 0.19), expect('tax_other', 3150, '5000.00', '10.00')),
    ('Z15-account-above-7999', entry('purpose_first', 8000, 1800, '119.00', '19.00', 0.19), expect('tax_other', 8000, '100.00', '19.00')),
    ('Z15-tax-account-with-tax-but-without-an-amount', entry('purpose_first', 1406, 1800, '0', '19.00', 0.19), expect('tax_other', 1406, '-19.00', '19.00')),
    ('Z15-settlement-account-with-tax', entry('purpose_first', 3820, 1800, '-119.00', '-19.00', 0.19), expect('tax_other', 3820, '-100.00', '-19.00')),
    ('Z16-the-revenue-stands-since-the-receivable', entry('purpose_first', 4400, 4400, '119.00', '19.00', 0.19), expect('booked_before', 4400, '100.00', '19.00')),
    ('Z16-without-tax', entry('purpose_first', 4185, 4185, '119.00'), expect('booked_before', 4185, '119.00', '0')),
    ('Z16-taken-back', entry('purpose_first', 4400, 4400, '-119.00', '-19.00', 0.19), expect('booked_before', 4400, '-100.00', '-19.00')),
    ('Z16-in-another-period', entry('purpose_first', 4400, 4400, '119.00', '19.00', 0.19, parent_date='2026-04-02'), expect('other_date', 4400, '100.00', '19.00')),
    ('Z16-on-an-expense-account-is-no-input-tax', entry('purpose_first', 6300, 6300, '119.00', '19.00', 0.19, input_date='2026-04-20'), expect('booked_before', 6300, '100.00', '19.00')),
    ('Z16-only-an-account-of-the-result', entry('purpose_first', 1800, 1800, '119.00'), expect(NEUTRAL, None, '119.00', '0')),
    # Erlöse
    ('R1-4185-without-tax', entry('purpose_first', 4185, 1800, '50.00'), expect('account_4185', 4185, '50.00', '0')),
    ('R1-4185-with-19-percent', entry('purpose_first', 4185, 1800, '119.00', '19.00', 0.19), expect('account_4185', 4185, '100.00', '19.00')),
    ('R2-tax-without-rate', entry('purpose_first', 4400, 1800, '105.00', '5.00'), expect('tax_without_rate', 4400, '100.00', '5.00')),
    ('R3-4120', entry('purpose_first', 4120, 1800, '30.00'), expect('zero_rate', 4120, '30.00', '0')),
    ('R3-4184', entry('purpose_first', 4184, 1800, '40.00', rate=-1), expect('zero_rate', 4184, '40.00', '0')),
    ('R3-4730', entry('purpose_first', 4730, 1800, '-2.00'), expect('zero_rate', 4730, '-2.00', '0')),
    ('R3-4100', entry('purpose_first', 4100, 1800, '10.00', rate=0), expect('zero_rate', 4100, '10.00', '0')),
    ('R4-16-percent', entry('purpose_first', 4400, 1800, '116.00', '16.00', 0.16), expect('other_rate', 4400, '100.00', '16.00')),
    ('R4-5-percent', entry('purpose_first', 4400, 1800, '105.00', '5.00', 5), expect('other_rate', 4400, '100.00', '5.00')),
    ('R4-5-5-percent', entry('purpose_first', 4400, 1800, '105.50', '5.50', 0.055), expect('other_rate', 4400, '100.00', '5.50')),
    ('R4-16-percent-refund', entry('purpose_first', 4400, 1800, '-116.00', '-16.00', 0.16), expect('other_rate', 4400, '-100.00', '-16.00')),          # nur die Vorsteuer zählt 16 und 5 %
    ('R4-5-percent-money-first', entry('liquid_first', 1800, 4300, '105.00', '5.00', 5), expect('other_rate', 4300, '100.00', '5.00')),
    ('R4-16-percent-does-not-fit-its-tax', entry('purpose_first', 4400, 1800, '116.00', '7.00', 0.16), expect('other_rate', 4400, '109.00', '7.00')),
    ('R5-19-percent-without-tax', entry('purpose_first', 4400, 1800, '119.00', '0', 0.19), expect('rate_tax_mismatch', 4400, '119.00', '0')),
    ('R5-19-percent-opposite-signs', entry('purpose_first', 4400, 1800, '119.00', '-19.00', 0.19), expect('rate_tax_mismatch', 4400, '138.00', '-19.00')),
    ('R5-7-percent-without-tax', entry('purpose_first', 4300, 1800, '107.00', '0', 0.07), expect('rate_tax_mismatch', 4300, '107.00', '0')),
    ('R5-tiny-amount-without-tax', entry('purpose_first', 4400, 1800, '0.10', '0', 0.19), expect('rate_tax_mismatch', 4400, '0.10', '0')),            # unter der Grenze von zwei Cent
    ('R5-tiny-amount-opposite-signs', entry('purpose_first', 4400, 1800, '0.04', '-0.01', 0.19), expect('rate_tax_mismatch', 4400, '0.05', '-0.01')),
    ('R5-19-percent-tax-too-low', entry('purpose_first', 4400, 1800, '119.00', '7.00', 0.19), expect('rate_tax_mismatch', 4400, '112.00', '7.00')),
    ('R5-19-percent-amount-equals-tax', entry('purpose_first', 4400, 1800, '19.00', '19.00', 0.19), expect('rate_tax_mismatch', 4400, '0', '19.00')),
    ('R5-7-percent-tax-too-high', entry('purpose_first', 4300, 1800, '107.00', '17.00', 0.07), expect('rate_tax_mismatch', 4300, '90.00', '17.00')),
    ('R5-refund-tax-too-low', entry('purpose_first', 4400, 1800, '-119.00', '-7.00', 0.19), expect('rate_tax_mismatch', 4400, '-112.00', '-7.00')),
    ('R5-19-percent-3-cents-more', entry('purpose_first', 4400, 1800, '119.03', '19.03', 0.19), expect('rate_tax_mismatch', 4400, '100.00', '19.03')),
    ('R5-19-percent-3-cents-less', entry('purpose_first', 4400, 1800, '118.97', '18.97', 0.19), expect('rate_tax_mismatch', 4400, '100.00', '18.97')),
    ('R5-7-percent-3-cents-more', entry('purpose_first', 4300, 1800, '107.03', '7.03', 0.07), expect('rate_tax_mismatch', 4300, '100.00', '7.03')),
    ('R5-19-percent-just-over-2-cents', entry('purpose_first', 4400, 1800, '119.0201', '19.0201', 0.19), expect('rate_tax_mismatch', 4400, '100.00', '19.0201')),
    ('R5-chain-tax-does-not-fit', entry('transfer', 4405, 4400, '119.00', '7.00', 0.19), expect('rate_tax_mismatch', 4400, '112.00', '7.00')),
    ('R6-4400', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19), expect(KZ_81, 4400, '100.00', '19.00')),
    ('R6-rate-as-percent', entry('purpose_first', 4400, 1800, '119.00', '19.00', 19), expect(KZ_81, 4400, '100.00', '19.00')),
    ('R6-granted-discount-4736', entry('purpose_first', 4736, 1800, '-2.38', '-0.38', 0.19), expect(KZ_81, 4736, '-2.00', '-0.38')),
    ('R6-refund', entry('purpose_first', 4400, 1800, '-119.00', '-19.00', 0.19), expect(KZ_81, 4400, '-100.00', '-19.00')),
    ('R6-19-percent-2-cents-more', entry('purpose_first', 4400, 1800, '119.02', '19.02', 0.19), expect(KZ_81, 4400, '100.00', '19.02')),
    ('R6-19-percent-2-cents-less', entry('purpose_first', 4400, 1800, '118.98', '18.98', 0.19), expect(KZ_81, 4400, '100.00', '18.98')),
    ('R6-19-percent-just-under-2-cents', entry('purpose_first', 4400, 1800, '119.0199', '19.0199', 0.19), expect(KZ_81, 4400, '100.00', '19.0199')),
    ('R6-refund-2-cents-more', entry('purpose_first', 4400, 1800, '-119.02', '-19.02', 0.19), expect(KZ_81, 4400, '-100.00', '-19.02')),
    ('R6-chain-with-rounded-tax', entry('transfer', 4405, 4400, '119.02', '19.02', 0.19), expect(KZ_81, 4400, '100.00', '19.02')),
    ('R6-4640', entry('purpose_first', 4640, 1800, '119.00', '19.00', 0.19), expect(KZ_81, 4640, '100.00', '19.00')),
    ('R6-4845', entry('purpose_first', 4845, 1800, '119.00', '19.00', 0.19), expect(KZ_81, 4845, '100.00', '19.00')),
    ('R6-6885-sale-of-an-asset', entry('purpose_first', 6885, 1800, '119.00', '19.00', 0.19), expect(KZ_81, 6885, '100.00', '19.00')),
    ('R7-4300', entry('purpose_first', 4300, 1800, '107.00', '7.00', 0.07), expect(KZ_86, 4300, '100.00', '7.00')),
    ('R7-7-percent-2-cents-more', entry('purpose_first', 4300, 1800, '107.02', '7.02', 0.07), expect(KZ_86, 4300, '100.00', '7.02')),
    ('R7-7-percent-2-cents-less', entry('purpose_first', 4300, 1800, '106.98', '6.98', 0.07), expect(KZ_86, 4300, '100.00', '6.98')),
    ('R7-4731', entry('liquid_first', 1800, 4731, '-1.07', '-0.07', 0.07), expect(KZ_86, 4731, '-1.00', '-0.07')),
    # Herkunft und Datum
    ('S-standalone-revenue', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, source='standalone'), expect('no_bank', 4400, '100.00', '19.00')),
    ('S-standalone-input-tax-is-not-negated', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, source='standalone'),
     expect('no_bank', 6815, '-100.00', '-19.00')),
    ('S-standalone-private-transfer', entry('transfer', 2100, 4645, '119.00', '19.00', 0.19, source='standalone'), expect('private_transfer', 4645, '100.00', '19.00')),
    ('S-standalone-private-transfer-wins-over-the-chain', entry('transfer', 2100, 4405, '119.00', '19.00', 0.19, source='standalone'),
     expect('private_transfer', 4405, '100.00', '19.00')),
    ('S-standalone-chain-with-revenue', entry('transfer', 4405, 4400, '119.00', '19.00', 0.19, source='standalone'), expect('no_bank', 4400, '100.00', '19.00')),
    ('S-standalone-reversal', entry('transfer', 4400, 4405, '119.00', '19.00', 0.19, source='standalone'), expect('no_bank', 4400, '-100.00', '-19.00')),
    ('S-standalone-neutral-stays', entry('purpose_first', 6815, 1800, '-50.00', source='standalone'), expect(NEUTRAL, None, '-50.00', '0')),
    ('S-standalone-tax-account', entry('purpose_first', 1406, 1800, '-19.00', source='standalone'), expect('no_bank', 1406, '-19.00', '0')),
    ('S-standalone-input-other-rate', entry('purpose_first', 6815, 1800, '-120.00', '-20.00', 0.2, source='standalone'), expect('no_bank', 6815, '-100.00', '-20.00')),
    ('D-other-date-source', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, source='other_date', entry_date='2026-04-02'),
     expect('other_date', 4400, '100.00', '19.00')),
    ('D-other-date-input-tax-counts-by-its-own-date', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, source='other_date'),
     expect(KZ_66, 6815, '100.00', '19.00')),                                                   # ohne Vorsteuer-Datum: das Datum des Satzes, hier im Zeitraum
    ('D-other-date-input-tax-of-another-period-is-no-input-date', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, source='other_date', entry_date='2026-04-02'),
     expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('D-other-date-neutral-stays', entry('purpose_first', 6815, 1800, '-50.00', source='other_date'), expect(NEUTRAL, None, '-50.00', '0')),
    ('D-movement-before', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, parent_date='2026-02-28'), expect('other_date', 4400, '100.00', '19.00')),
    ('D-movement-after', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, parent_date='2026-04-01'), expect('other_date', 4400, '100.00', '19.00')),
    ('D-movement-on-the-first-day', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, parent_date='2026-03-01'), expect(KZ_81, 4400, '100.00', '19.00')),
    ('D-movement-on-the-last-day', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, parent_date='2026-03-31'), expect(KZ_81, 4400, '100.00', '19.00')),
    ('D-other-day-inside-the-period-counts', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, parent_date='2026-03-31', entry_date='2026-03-02'),
     expect(KZ_81, 4400, '100.00', '19.00')),
    ('D-no-date-of-the-movement-counts', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, parent_date=None), expect(KZ_81, 4400, '100.00', '19.00')),
    ('D-movement-neutral-stays', entry('purpose_first', 6815, 1800, '-50.00', parent_date='2026-04-01'), expect(NEUTRAL, None, '-50.00', '0')),
    ('D-movement-tax-account', entry('purpose_first', 1406, 1800, '-19.00', parent_date='2026-04-01'), expect('other_date', 1406, '-19.00', '0')),
    ('D-movement-without-a-real-date', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, parent_date=''), expect('other_date', 4400, '100.00', '19.00')),
    # Vorsteuer-Datum (jede Zeile der Tabelle in ``docs/regeln/auswertungen.md``; Bank = Datum der Bankbewegung, Datum = das des Satzes, M = ``input_date``). Zeitraum: März 2026.
    ('M-bank-in-date-in-m-in', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, parent_date='2026-03-10', input_date='2026-03-10', input_origin='own'),
     expect(KZ_66, 6815, '100.00', '19.00')),
    ('M-bank-in-date-in-m-out-by-a-document', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, parent_date='2026-03-10', input_date='2026-02-20',
                                                    input_origin='document'), expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('M-bank-in-date-in-m-out-by-a-set-date', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, parent_date='2026-03-10', input_date='2026-04-01',
                                                    input_origin='set'), expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('M-bank-in-date-out-m-own-out', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, source='other_date', parent_date='2026-03-31', entry_date='2026-04-02',
                                           input_date='2026-04-02', input_origin='own'), expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('M-bank-in-date-out-m-in-by-a-set-date', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, source='other_date', parent_date='2026-03-31',
                                                    entry_date='2026-04-02', input_date='2026-03-30', input_origin='set'), expect(KZ_66, 6815, '100.00', '19.00')),
    ('M-bank-out-date-in-m-own-in', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, parent_date='2026-02-27', input_date='2026-03-10', input_origin='own'),
     expect(KZ_66, 6815, '100.00', '19.00')),
    ('M-bank-out-date-in-m-out', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, parent_date='2026-04-01', input_date='2026-04-15', input_origin='document'),
     expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('M-bank-out-date-out-m-in', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, source='input_date', parent_date='2026-01-10', entry_date='2026-01-10',
                                       input_date='2026-03-12', input_origin='document'), expect(KZ_66, 6815, '100.00', '19.00')),
    ('M-cash-date-in-m-in', entry('liquid_first', 1600, 6815, '-119.00', '-19.00', 0.19, input_date='2026-03-02', input_origin='set'), expect(KZ_66, 6815, '100.00', '19.00')),
    ('M-cash-date-in-m-out', entry('liquid_first', 1600, 6815, '-119.00', '-19.00', 0.19, input_date='2026-02-02', input_origin='set'),
     expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('M-cash-date-out-m-in', entry('liquid_first', 1600, 6815, '-119.00', '-19.00', 0.19, source='input_date', entry_date='2026-02-01', input_date='2026-03-02',
                                   input_origin='document'), expect(KZ_66, 6815, '100.00', '19.00')),
    ('M-standalone-without-cash-ignores-m', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, source='standalone', input_date='2026-03-12', input_origin='set'),
     expect('no_bank', 6815, '-100.00', '-19.00')),
    ('M-standalone-without-cash-ignores-m-outside', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, source='standalone', input_date='2026-04-12',
                                                          input_origin='set'), expect('no_bank', 6815, '-100.00', '-19.00')),
    ('M-without-an-input-date-the-date-of-the-entry-counts', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, entry_date='2026-04-02'),
     expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('M-without-any-date-the-entry-is-in-no-period', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, entry_date=None), expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('M-the-period-of-m-includes-its-first-and-its-last-day', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, input_date='2026-03-01', input_origin='set'),
     expect(KZ_66, 6815, '100.00', '19.00')),
    ('M-the-last-day', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, input_date='2026-03-31', input_origin='set'), expect(KZ_66, 6815, '100.00', '19.00')),
    ('M-the-day-before', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, input_date='2026-02-28', input_origin='set'),
     expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('M-the-day-after', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, input_date='2026-04-01', input_origin='set'),
     expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-19.00')),
    ('M-money-first', entry('liquid_first', 1800, 6850, '-53.50', '-3.50', 0.07, input_date='2026-01-05', input_origin='document'), expect(INPUT_OTHER_PERIOD, 6850, '-50.00', '-3.50')),
    ('M-asset-purchase', entry('purpose_first', 520, 1800, '-1190.00', '-190.00', 0.19, input_date='2026-05-05', input_origin='document'),
     expect(INPUT_OTHER_PERIOD, 520, '-1000.00', '-190.00')),
    ('M-refund-moves-too', entry('purpose_first', 6815, 1800, '23.80', '3.80', 0.19, input_date='2026-02-05', input_origin='document'), expect(INPUT_OTHER_PERIOD, 6815, '20.00', '3.80')),
    ('M-refund-in-the-period', entry('purpose_first', 6815, 1800, '23.80', '3.80', 0.19, input_date='2026-03-05', input_origin='document'), expect(KZ_66, 6815, '-20.00', '-3.80')),
    ('M-another-rate-in-the-period-stays-its-reason', entry('purpose_first', 6815, 1800, '-120.00', '-20.00', 0.2, input_date='2026-03-05', input_origin='set'),
     expect('input_other_rate', 6815, '-100.00', '-20.00')),
    ('M-another-rate-outside-moves', entry('purpose_first', 6815, 1800, '-120.00', '-20.00', 0.2, input_date='2026-04-05', input_origin='set'),
     expect(INPUT_OTHER_PERIOD, 6815, '-100.00', '-20.00')),
    ('M-tax-without-rate-outside-moves', entry('purpose_first', 6815, 1800, '-58.00', '-8.00', input_date='2026-04-05', input_origin='set'),
     expect(INPUT_OTHER_PERIOD, 6815, '-50.00', '-8.00')),
    ('M-tax-without-rate-in-the-period-stays', entry('purpose_first', 6815, 1800, '-58.00', '-8.00', input_date='2026-03-05', input_origin='set'),
     expect('tax_without_rate', 6815, '-50.00', '-8.00')),
    ('M-a-tax-that-does-not-fit-outside-moves', entry('purpose_first', 6815, 1800, '-119.00', '-7.00', 0.19, input_date='2026-04-05', input_origin='set'),
     expect(INPUT_OTHER_PERIOD, 6815, '-112.00', '-7.00')),
    ('M-a-tax-that-does-not-fit-in-the-period-stays', entry('purpose_first', 6815, 1800, '-119.00', '-7.00', 0.19, input_date='2026-03-05', input_origin='set'),
     expect('rate_tax_mismatch', 6815, '-112.00', '-7.00')),
    ('M-revenue-ignores-the-input-date', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, input_date='2026-04-05', input_origin='set'), expect(KZ_81, 4400, '100.00', '19.00')),
    ('M-revenue-outside-by-its-bank-movement-stays-other-date', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, parent_date='2026-04-01', input_date='2026-03-05',
                                                                    input_origin='set'), expect('other_date', 4400, '100.00', '19.00')),
    ('M-private-ignores-the-input-date', entry('purpose_first', 2100, 1800, '-119.00', '-19.00', 0.19, input_date='2026-04-05', input_origin='set'),
     expect('private_tax', 2100, '-100.00', '-19.00')),
    ('M-no-tax-is-no-input-tax', entry('purpose_first', 6815, 1800, '-50.00', input_date='2026-04-05', input_origin='set'), expect(NEUTRAL, None, '-50.00', '0')),
    ('M-an-unreadable-amount-stays-unreadable', entry('purpose_first', 6815, 1800, None, '-19.00', 0.19, input_date='2026-04-05', input_origin='set'), Assignment(UNREADABLE, None, 0, 0)),
    ('M-an-unreadable-tax-stays-unreadable', entry('purpose_first', 6815, 1800, '-119.00', None, 0.19, input_date='2026-04-05', input_origin='set'), Assignment(UNREADABLE, None, 0, 0)),
    ('M-a-transfer-is-no-input-tax', entry('transfer', 6815, 6850, '-119.00', '-19.00', 0.19, input_date='2026-04-05', input_origin='set'), expect('transfer_other', 6850, '-100.00', '-19.00')),
    ('M-a-mirror-is-no-input-tax', entry('mirror_counter', 1800, 1810, '-500.00', '-95.00', 0.19, input_date='2026-04-05', input_origin='set'), expect('tax_other', 1810, '-405.00', '-95.00')),
]


@pytest.mark.parametrize('case, item, expected', ASSIGNMENTS, ids=[case[0] for case in ASSIGNMENTS])
def test_assign_places_every_row_of_the_table(case, item, expected):
    assert assign(item, *PERIOD) == expected


def test_every_target_of_the_table_is_reached_by_a_case():
    """Jede Kennzahl, jeder Grund und ``neutral`` kommt in der Tabelle vor – kein Grund ist tot."""
    reached = {expected.target for _case, _item, expected in ASSIGNMENTS}
    assert reached == {KZ_81, KZ_86, KZ_66, NEUTRAL, *UNASSIGNED_REASONS}
    assert len({case for case, _item, _expected in ASSIGNMENTS}) == len(ASSIGNMENTS)


def test_the_reasons_stand_in_the_order_of_the_display_and_a_nonreadable_amount_is_the_last():
    assert list(UNASSIGNED_REASONS) == ['zero_rate', 'other_rate', 'input_other_rate', 'account_4185', 'tax_without_rate', 'rate_tax_mismatch', 'private_tax',
                                        'other_date', 'input_other_period', 'private_transfer', 'no_bank', 'booked_before', 'transfer_other', 'tax_other', 'tax_account', 'waiting',
                                        'no_account', 'unreadable']
    assert UNASSIGNED_REASONS['account_4185'] == 'Erlöse auf Konto 4185' and UNASSIGNED_REASONS['unreadable'] == 'Betrag nicht lesbar'
    assert INPUT_OTHER_PERIOD == 'input_other_period' and UNASSIGNED_REASONS[INPUT_OTHER_PERIOD] == 'Vorsteuer mit Vorsteuer-Datum in einem anderen Zeitraum (steht dort)'
    assert UNASSIGNED_REASONS['input_other_rate'] == 'Vorsteuer zu einem anderen Steuersatz'
    assert UNASSIGNED_REASONS['tax_account'] == 'Satz direkt auf einem Steuerkonto'
    assert UNBALANCED_LABEL == 'Bankbewegungen, deren Buchungssätze nicht den Betrag ergeben'
    assert UNREADABLE == 'unreadable' and ustva.WAITING_NUMBERS == frozenset(WAITING)


def test_the_tax_accounts_are_the_ones_of_the_susa_and_the_tolerance_is_two_cents():
    """Als Steuerkonto zählen die Konten, auf denen die Summen- und Saldenliste die Steuer bucht (``susa.TAX_ACCOUNTS``) – nicht die Zahllast- und Finanzamtskonten.
    Die Grenze zwischen gebuchter Steuer und Netto × Satz sind zwei Cent in Minor Units (``money.SCALE`` = 4 Stellen)."""
    from db import susa
    assert TAX_ACCOUNT_NUMBERS == frozenset({1401, 1406, 3801, 3806})
    assert TAX_ACCOUNT_NUMBERS == {number for by_rate in susa.TAX_ACCOUNTS.values() for number in by_rate.values()}
    assert TAX_ACCOUNT_NUMBERS.isdisjoint({3800, 3802, 3804, 3820, 3830, 3840, 3841})
    assert TAX_TOLERANCE_MINOR == minor('0.02') == 200


def test_the_input_tax_counts_the_rates_with_a_fixed_input_tax_account_and_the_revenue_only_19_and_7_percent():
    """Kz 66 zählt die Sätze, für die die Summen- und Saldenliste ein festes Vorsteuerkonto hat (19, 16, 7 und 5 %: ``INPUT_TAX_RATES``, aus ``susa.TAX_ACCOUNTS``
    abgeleitet); jeder andere Satz ist ``input_other_rate``. Bei den Erlösen gelten nur 19 und 7 % (``FORM_RATES``, daraus ``RATE_81`` und ``RATE_86``) – 16 und
    5 % sind dort ``other_rate``."""
    from db import susa
    assert INPUT_TAX_RATES == frozenset({19.0, 16.0, 7.0, 5.0}) == frozenset(susa.TAX_ACCOUNTS[susa.TAX_INPUT])
    assert FORM_RATES == {KZ_81: 19, KZ_86: 7} and (RATE_81, RATE_86) == (19.0, 7.0) and all(type(rate) is int for rate in FORM_RATES.values())
    for percent, input_target, revenue_target in [(19, KZ_66, KZ_81), (16, KZ_66, 'other_rate'), (7, KZ_66, KZ_86), (5, KZ_66, 'other_rate'),
                                                  (5.5, 'input_other_rate', 'other_rate'), (15, 'input_other_rate', 'other_rate'), (20, 'input_other_rate', 'other_rate'),
                                                  (25, 'input_other_rate', 'other_rate'), (0.5, 'input_other_rate', 'other_rate')]:
        tax = Decimal(str(percent))                                         # die Steuer zu 100,00 € netto, in Euro
        gross, rate = f'{100 + tax:.2f}', percent / 100
        assert assign(entry('purpose_first', 6815, 1800, f'-{gross}', f'-{tax:.2f}', rate), *PERIOD).target == input_target, percent
        assert assign(entry('purpose_first', 4400, 1800, gross, f'{tax:.2f}', rate), *PERIOD).target == revenue_target, percent


@pytest.mark.parametrize('rate', [0.19, 19, 19.0, 0.1900001])
def test_a_rate_of_19_percent_counts_whatever_way_it_is_stored(rate):
    assert assign(entry('purpose_first', 4400, 1800, '119.00', '19.00', rate), *PERIOD).target == KZ_81


@pytest.mark.parametrize('rate', [None, 0, '', 'x', -1, float('nan'), float('inf')])
def test_no_readable_rate_is_no_rate(rate):
    assert assign(entry('purpose_first', 4400, 1800, '5.00', '5.00', rate), *PERIOD).target == 'tax_without_rate'
    assert assign(entry('purpose_first', 4400, 1800, '5.00', '0', rate), *PERIOD).target == 'zero_rate'


@pytest.mark.parametrize('amount, tax, rate, fits', [
    ('119.00', '19.00', 0.19, True), ('119.02', '19.02', 0.19, True), ('118.98', '18.98', 0.19, True), ('119.0200', '19.0200', 0.19, True),
    ('119.0201', '19.0201', 0.19, False), ('118.9799', '18.9799', 0.19, False), ('119.03', '19.03', 0.19, False), ('118.97', '18.97', 0.19, False),
    ('107.00', '7.00', 0.07, True), ('107.02', '7.02', 0.07, True), ('106.98', '6.98', 0.07, True),
    ('107.03', '7.03', 0.07, False), ('106.97', '6.97', 0.07, False),
    ('119.00', '7.00', 0.19, False), ('19.00', '19.00', 0.19, False), ('107.00', '17.00', 0.07, False),
    ('0.10', '0.02', 0.19, True), ('0.05', '0.01', 0.19, True),
])
def test_the_tax_must_fit_net_times_rate_within_two_cents_for_revenue_and_input_tax_alike(amount, tax, rate, fits):
    """Netto = Betrag − Steuer; die gebuchte Steuer weicht von Netto × Satz höchstens um zwei Cent ab (genau auf die Minor Unit) – bei Erlös (Kz 81/86) und bei
    Vorsteuer (Kz 66), je als Zahlung und als Erstattung; sonst steht der Satz unter ``rate_tax_mismatch``. Die Beträge stehen ohne Vorzeichen da."""
    revenue_account, expense_account, figure = (4400, 6815, KZ_81) if rate == 0.19 else (4300, 6850, KZ_86)
    flip = lambda text: f'-{text}'          # noqa: E731
    cases = [(entry('purpose_first', revenue_account, 1800, amount, tax, rate), figure),
             (entry('purpose_first', revenue_account, 1800, flip(amount), flip(tax), rate), figure),
             (entry('purpose_first', expense_account, 1800, flip(amount), flip(tax), rate), KZ_66),
             (entry('purpose_first', expense_account, 1800, amount, tax, rate), KZ_66)]
    for item, target in cases:
        assert assign(item, *PERIOD).target == (target if fits else 'rate_tax_mismatch'), (item.coa_number, item.amount, item.tax)


# ═══ Rundung der Bemessungsgrundlage ══════════════════════════════════════════
def test_the_base_is_cut_to_whole_euros_toward_zero_and_the_cents_of_the_tax_stay():
    assert whole_euros(minor('12345.6789')) == minor('12345') and whole_euros(minor('-12.99')) == minor('-12')
    assert whole_euros(minor('0.99')) == 0 and whole_euros(minor('-0.99')) == 0 and whole_euros(minor('100.00')) == minor('100.00')
    assert format_whole(minor('12345.6789')) == '12.345' and format_whole(minor('-12.99')) == '-12' and format_whole(minor('-0.50')) == '0'
    report = build_ustva(2026, 3, 'monat', [entry('purpose_first', 4400, 1800, '120.18', '19.19', 0.19)], {}, 0, 0, (0, 0))
    figure = report.figures[0]
    assert (figure.base, figure.base_whole, figure.tax) == (minor('100.99'), minor('100.00'), minor('19.19'))      # die gebuchte Steuer bleibt, wie sie ist
    assert figure.form_tax == minor('19.00')                                                                      # die Steuer des Vordrucks: aus den vollen Euro


def test_the_direction_of_the_rounding_is_set_in_exactly_one_place(monkeypatch):
    """``BASE_ROUNDING`` ist die EINE Stelle: Ändert man sie, ändern sich ``whole_euros``, ``format_whole`` und die ganzen Euro im Bericht – und was der Vordruck
    daraus rechnet (``form_tax``, ``form_vat_total``, ``rounding_difference``, Kz 83) –, sonst nichts."""
    items = [entry('purpose_first', 4400, 1800, '120.18', '19.19', 0.19)]
    before = build_ustva(2026, 3, 'monat', items, {}, 0, 0, (0, 0))
    monkeypatch.setattr(ustva, 'BASE_ROUNDING', ROUND_HALF_UP)
    assert whole_euros(minor('12345.6789')) == minor('12346') and format_whole(minor('12345.6789')) == '12.346'
    after = build_ustva(2026, 3, 'monat', items, {}, 0, 0, (0, 0))
    assert after.figures[0].base_whole == minor('101.00') and before.figures[0].base_whole == minor('100.00')
    assert after.figures[0].form_tax == minor('19.19') and before.figures[0].form_tax == minor('19.00')
    assert (after.form_vat_total, after.rounding_difference, after.prepayment) == (minor('19.19'), 0, minor('19.19'))
    assert (before.form_vat_total, before.rounding_difference, before.prepayment) == (minor('19.00'), minor('0.19'), minor('19.00'))
    restored = dataclasses.replace(after.figures[0], base_whole=before.figures[0].base_whole, form_tax=before.figures[0].form_tax)
    assert restored == before.figures[0]                                                                              # nichts anderes ändert sich
    assert dataclasses.replace(after, figures=(restored, after.figures[1]), form_vat_total=before.form_vat_total, rounding_difference=before.rounding_difference,
                               prepayment=before.prepayment) == before


def test_the_whole_euros_come_from_the_sum_never_from_each_account():
    """Zwei Konten mit 100,60 € ergeben 201 € (aus der Summe 201,20 €), nicht 200 € – und die Steuer des Vordrucks 38,19 € (201 € zu 19 %), gebucht sind 38,22 €."""
    items = [entry('purpose_first', 4400, 1800, '119.71', '19.11', 0.19), entry('purpose_first', 4640, 1800, '119.71', '19.11', 0.19)]
    figure = build_ustva(2026, 3, 'monat', items, {}, 0, 0, (0, 0)).figures[0]
    assert [line.base for line in figure.accounts] == [minor('100.60')] * 2 and figure.base == minor('201.20') and figure.base_whole == minor('201.00')
    assert (figure.form_tax, figure.tax) == (minor('38.19'), minor('38.22'))


# ═══ Die Steuer des Vordrucks (form_tax, Kz 83) ═══════════════════════════════
@pytest.mark.parametrize('whole, rate, expected', [
    ('1000', 19, '190.00'), ('899', 19, '170.81'), ('10', 7, '0.70'), ('-100', 19, '-19.00'), ('-1', 7, '-0.07'), ('0', 19, '0.00'), ('1', 19, '0.19'), ('1', 7, '0.07'),
    ('99999999999', 19, '18999999999.81'), ('-99999999999', 7, '-6999999999.93'),
])
def test_the_tax_of_the_form_is_the_whole_euros_times_the_rate_without_any_rounding(whole, rate, expected):
    """Volle Euro × 19 bzw. 7 % sind immer ein ganzer Cent-Betrag: Die Division durch 100 geht auf, es wird nie gerundet (auch nicht bei sehr großen und negativen
    Beträgen)."""
    assert tax_on_whole_euros(minor(whole), rate) == minor(expected)


@pytest.mark.parametrize('not_whole', [minor('10.50'), minor('10.01'), minor('0.99'), 1, 5000])
def test_the_tax_of_the_form_is_never_rounded_and_a_base_that_is_no_whole_euro_is_refused(not_whole):
    for rate in FORM_RATES.values():
        with pytest.raises(ValueError):
            tax_on_whole_euros(not_whole, rate)


def test_the_figures_show_the_tax_of_the_form_and_the_booked_tax_stays_beside_it():
    """Netto 1.000,49 € zu 19 % (gebucht 190,09 €): Die Basis in vollen Euro ist 1.000,00 €, die Steuer des Vordrucks 190,00 €, gebucht sind 190,09 € – die
    Rundungsdifferenz ist 0,09 €. Kz 83 ist die Steuer des Vordrucks abzüglich der Vorsteuer (19,00 €); die Abstimmung rechnet mit der gebuchten Steuer."""
    items = [entry('purpose_first', 4400, 1800, '1190.58', '190.09', 0.19), entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19)]
    report = build_ustva(2026, 3, 'monat', items, {}, 0, 0, (0, 0))
    figure_81, figure_86 = report.figures
    assert (figure_81.base, figure_81.base_whole, figure_81.form_tax, figure_81.tax) == (minor('1000.49'), minor('1000.00'), minor('190.00'), minor('190.09'))
    assert (figure_86.base, figure_86.base_whole, figure_86.form_tax, figure_86.tax) == (0, 0, 0, 0)
    assert (report.vat_total, report.form_vat_total, report.rounding_difference) == (minor('190.09'), minor('190.00'), minor('0.09'))
    assert (report.input_tax.tax, report.input_tax.form_tax) == (minor('19.00'), minor('19.00'))
    assert report.prepayment == minor('190.00') - minor('19.00') == minor('171.00') and report.recon_page == minor('171.09')
    assert [(line.base, line.tax) for line in figure_81.accounts] == [(minor('1000.49'), minor('190.09'))]               # das Konto zeigt die gebuchte Steuer
    check_invariants(report)


def test_a_credit_note_and_the_input_tax_give_the_figures_of_the_form_and_the_difference():
    """Dazu eine Gutschrift über −100,50 € netto (Steuer −19,10 €) und 21,57 € Vorsteuer: Basis 899,99 €, in vollen Euro 899,00 €; Steuer des Vordrucks 170,81 €,
    gebucht 170,99 €, Differenz 0,18 €; Kz 83 = 170,81 € − 21,57 € = 149,24 €."""
    items = [entry('purpose_first', 4400, 1800, '1190.58', '190.09', 0.19), entry('purpose_first', 4400, 1800, '-119.60', '-19.10', 0.19),
             entry('purpose_first', 6815, 1800, '-135.10', '-21.57', 0.19)]
    report = build_ustva(2026, 3, 'monat', items, {}, 0, 0, (0, 0))
    figure_81 = report.figures[0]
    assert (figure_81.base, figure_81.base_whole, figure_81.form_tax, figure_81.tax) == (minor('899.99'), minor('899.00'), minor('170.81'), minor('170.99'))
    assert (report.form_vat_total, report.vat_total, report.rounding_difference) == (minor('170.81'), minor('170.99'), minor('0.18'))
    assert report.input_tax.tax == minor('21.57') and report.prepayment == minor('149.24')
    check_invariants(report)


@pytest.mark.parametrize('number, amount, tax, rate, whole, form_tax', [
    (4300, '11.76', '0.77', 0.07, '10.00', '0.70'),               # Netto 10,99 € zu 7 %: 10 € → 0,70 € (gebucht 0,77 €)
    (4400, '-119.60', '-19.10', 0.19, '-100.00', '-19.00'),       # negative Basis −100,50 € → −100 € (zur Null hin) → −19,00 €
    (4300, '-10.70', '-0.70', 0.07, '-10.00', '-0.70'),
    (4400, '1.07', '0.17', 0.19, '0.00', '0.00'),                 # Basis unter 1 € (0,90 €): keine Steuer
    (4400, '-1.07', '-0.17', 0.19, '0.00', '0.00'),               # ebenso negativ: zur Null hin, nicht auf −1 €
    (4400, '1.18', '0.19', 0.19, '0.00', '0.00'),                 # Netto 0,99 €
    (4400, '1.19', '0.19', 0.19, '1.00', '0.19'),                 # Netto 1,00 €
    (4300, '1.07', '0.07', 0.07, '1.00', '0.07'),
])
def test_the_form_computes_the_tax_of_81_and_86_from_the_whole_euros_of_the_base(number, amount, tax, rate, whole, form_tax):
    report = build_ustva(2026, 3, 'monat', [entry('purpose_first', number, 1800, amount, tax, rate)], {}, 0, 0, (0, 0))
    by_kz = {item.kz: item for item in report.figures}
    used, other = by_kz['81' if number == 4400 else '86'], by_kz['86' if number == 4400 else '81']
    assert (used.base_whole, used.form_tax, used.tax) == (minor(whole), minor(form_tax), minor(tax))
    assert (other.base, other.form_tax, other.tax) == (0, 0, 0)
    assert report.form_vat_total == minor(form_tax) and report.vat_total == minor(tax) and report.rounding_difference == minor(tax) - minor(form_tax)
    assert report.prepayment == minor(form_tax)
    check_invariants(report)


def test_the_input_tax_stays_as_booked_to_the_cent_and_the_rate_of_the_form_does_not_touch_it():
    """Kz 66 hat keinen Satz im Vordruck und keine vollen Euro: ``form_tax`` ist die gebuchte Steuer, auf den Cent – auch bei 16 und 5 %."""
    items = [entry('purpose_first', 6815, 1800, '-135.10', '-21.57', 0.19), entry('purpose_first', 6815, 1800, '-116.00', '-16.00', 0.16),
             entry('liquid_first', 1800, 6850, '-105.00', '-5.00', 5), entry('purpose_first', 6850, 1800, '-53.50', '-3.50', 0.07)]
    report = build_ustva(2026, 3, 'monat', items, {}, 0, 0, (0, 0))
    assert (report.input_tax.tax, report.input_tax.form_tax, report.input_tax.base_whole) == (minor('46.07'), minor('46.07'), 0)
    assert report.unassigned == () and report.prepayment == -minor('46.07') and (report.form_vat_total, report.rounding_difference) == (0, 0)
    check_invariants(report)


# ═══ Zeitraum, Bezeichnung, Dateiname ═════════════════════════════════════════
@pytest.mark.parametrize('year, month, kind, expected', [
    (2026, 3, 'monat', ('2026-03-01', '2026-03-31')), (2026, 4, 'monat', ('2026-04-01', '2026-04-30')), (2024, 2, 'monat', ('2024-02-01', '2024-02-29')),
    (2026, 2, 'monat', ('2026-02-01', '2026-02-28')), (2100, 2, 'monat', ('2100-02-01', '2100-02-28')), (2000, 2, 'monat', ('2000-02-01', '2000-02-29')),
    (2026, 12, 'monat', ('2026-12-01', '2026-12-31')), (1, 1, 'monat', ('0001-01-01', '0001-01-31')), (9999, 12, 'monat', ('9999-12-01', '9999-12-31')),
    (2026, 3, 'quartal', ('2026-01-01', '2026-03-31')), (2026, 6, 'quartal', ('2026-04-01', '2026-06-30')),
    (2026, 9, 'quartal', ('2026-07-01', '2026-09-30')), (2026, 12, 'quartal', ('2026-10-01', '2026-12-31')),
])
def test_the_period_of_a_month_or_a_quarter(year, month, kind, expected):
    assert ustva_period(year, month, kind) == expected


@pytest.mark.parametrize('year, month, kind', [
    (0, 3, 'monat'), (10000, 3, 'monat'), (-1, 3, 'monat'), ('2026', 3, 'monat'), (2026.0, 3, 'monat'), (None, 3, 'monat'),
    (2026, 0, 'monat'), (2026, 13, 'monat'), (2026, -1, 'monat'), (2026, '3', 'monat'), (2026, None, 'monat'),
    (2026, 3, 'x'), (2026, 3, None), (2026, 3, 'Monat'), (2026, 3, ''), (2026, 3, 'jahr'),
    (2026, 1, 'quartal'), (2026, 2, 'quartal'), (2026, 4, 'quartal'), (2026, 5, 'quartal'), (2026, 8, 'quartal'), (2026, 10, 'quartal'), (2026, 11, 'quartal'),
])
def test_a_period_out_of_range_is_refused(year, month, kind):
    for function in (ustva_period, period_label, ustva_filename):
        with pytest.raises(ValueError):
            function(year, month, kind)


def test_the_quarter_of_a_month():
    assert [quarter_end_month(month) for month in range(1, 13)] == [3] * 3 + [6] * 3 + [9] * 3 + [12] * 3


@pytest.mark.parametrize('first, last, expected', [
    ('2026-01-01', '2026-03-31', True), ('2026-04-01', '2026-06-30', True), ('2026-07-01', '2026-09-30', True), ('2026-10-01', '2026-12-31', True),
    ('2024-01-01', '2024-03-31', True), ('2024-04-01', '2024-06-30', True),
    ('2026-01-01', '2026-03-30', False), ('2026-01-02', '2026-03-31', False), ('2026-02-01', '2026-04-30', False), ('2026-01-01', '2026-02-28', False),
    ('2026-03-01', '2026-03-31', False), ('2026-01-01', '2026-12-31', False), ('2025-10-01', '2026-03-31', False), ('2026-04-01', '2026-06-29', False),
    ('2026-03-31', '2026-01-01', False), ('2026-01-01', '2026-01-01', False),
    ('2026-1-1', '2026-3-31', False), ('20260101', '20260331', False), ('2026-13-01', '2026-15-31', False), ('2026-02-30', '2026-04-30', False),
    ('', '', False), (None, None, False), (5, 6, False), ('x', 'y', False), ('0000-01-01', '0000-03-31', False),
])
def test_a_calendar_quarter_is_exactly_one_quarter_of_one_year(first, last, expected):
    assert is_calendar_quarter(first, last) is expected


def test_the_label_and_the_file_name():
    assert period_label(2026, 3, 'monat') == 'März 2026' and period_label(2026, 12, 'monat') == 'Dezember 2026'
    assert [period_label(2026, month, 'quartal') for month in (3, 6, 9, 12)] == ['1. Quartal 2026', '2. Quartal 2026', '3. Quartal 2026', '4. Quartal 2026']
    assert ustva_filename(2026, 3, 'monat') == 'USt-Voranmeldung_2026-03.pdf' and ustva_filename(2026, 12, 'monat') == 'USt-Voranmeldung_2026-12.pdf'
    assert [ustva_filename(2026, month, 'quartal') for month in (3, 6, 9, 12)] == [f'USt-Voranmeldung_2026-Q{number}.pdf' for number in (1, 2, 3, 4)]


# ═══ build_ustva mit von Hand gebauten Sätzen ═════════════════════════════════
def test_an_empty_report_has_the_figures_81_and_86_and_no_unassigned_group():
    report = build_ustva(2026, 3, 'monat', [], {}, 0, 0, (0, 0))
    assert [(figure.key, figure.kz, figure.base, figure.base_whole, figure.tax, figure.accounts) for figure in report.figures] == [
        ('kz81', '81', 0, 0, 0, ()), ('kz86', '86', 0, 0, 0, ())]
    assert (report.input_tax.key, report.input_tax.kz, report.input_tax.tax, report.input_tax.base_whole) == ('kz66', '66', 0, 0)
    assert report.unassigned == () and (report.vat_total, report.prepayment, report.recon_page, report.recon_euer, report.recon_difference) == (0, 0, 0, 0, 0)
    assert (report.read_count, report.neutral_count, report.unreadable_count, report.unbooked_count) == (0, 0, 0, 0) and not report.has_small_business
    assert (report.year, report.month, report.kind, report.date_from, report.date_to) == (2026, 3, 'monat', '2026-03-01', '2026-03-31')
    check_invariants(report)


def test_the_report_of_a_quarter_names_its_period_and_a_wrong_one_is_refused():
    report = build_ustva(2026, 6, 'quartal', [], {}, 0, 0, (0, 0))
    assert (report.date_from, report.date_to, report.kind, report.month) == ('2026-04-01', '2026-06-30', 'quartal', 6)
    for arguments in ((2026, 5, 'quartal'), (2026, 13, 'monat'), (2026, 3, 'x')):
        with pytest.raises(ValueError):
            build_ustva(*arguments, [], {}, 0, 0, (0, 0))


MIXED = [
    entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19), entry('purpose_first', 4640, 1800, '59.50', '9.50', 0.19),
    entry('liquid_first', 1800, 4300, '107.00', '7.00', 0.07),
    entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19), entry('purpose_first', 520, 1800, '-1190.00', '-190.00', 0.19),
    entry('purpose_first', 6815, 1800, '-21.42', '-3.42', 0.19, booking_id=9),
    entry('purpose_first', 4400, 1800, '116.00', '16.00', 0.16), entry('purpose_first', 4185, 1800, '50.00'), entry('purpose_first', 4184, 1800, '40.00'),
    entry('purpose_first', 4120, 1800, '30.00'), entry('purpose_first', 2100, 1800, '-119.00', '-19.00', 0.19),
    entry('purpose_first', 4405, 1800, '10.00'), entry('purpose_first', None, 1800, '1.00'), entry('purpose_first', 4400, 1800, None, '1.00'),
    entry('transfer', 2100, 4645, '119.00', '19.00', 0.19, source='standalone'), entry('purpose_first', 4400, 1800, '1.19', '0.19', 0.19, source='other_date'),
    entry('mirror_coa', 1800, 1810, '-100.00'), entry('purpose_first', 6815, 1800, '-1.00'),
    entry('purpose_first', 1406, 1800, '-19.00'), entry('purpose_first', 6815, 1800, '-120.00', '-20.00', 0.2),
]
NAMES = {4400: 'Erlöse 19% USt', 4640: 'Erlöse 4640', 4300: 'Erlöse 7% USt', 6815: 'Bürobedarf', 520: 'Anlage', 4185: 'Erlöse ohne Steuer'}


def test_the_sums_are_whole_numbers_and_every_entry_stands_in_one_place():
    report = build_ustva(2026, 3, 'monat', MIXED, NAMES, minor('33.00'), minor('-100.00'), (minor('12.34'), 2))
    check_invariants(report, 'MIXED')
    figure_81, figure_86 = report.figures
    assert (figure_81.base, figure_81.tax, figure_86.base, figure_86.tax) == (minor('150.00'), minor('28.50'), minor('100.00'), minor('7.00'))
    assert (report.input_tax.tax, report.input_tax.base) == (minor('212.42'), minor('1118.00'))                  # 19 + 190 + 3,42; 100 + 1000 + 18 (eine Ausgabe ist positiv)
    assert report.read_count == len(MIXED) and report.unreadable_count == 1 and report.neutral_count == 2


def test_a_reversal_goes_into_the_read_sums_from_the_side_of_the_revenue_account():
    """Die zurückgenommene Zahlungsumbuchung zählt in den Summen der gelesenen Sätze wie in der Kennzahl – von der Seite des Erlöskontos (``revenue_side``): Die Invarianten
    halten, ein Paar aus Zahlung und Rücknahme ergibt in beiden 0, und die Rücknahme allein steht in beiden mit Minuszeichen."""
    pair = [entry('transfer', 4405, 4400, '119.00', '19.00', 0.19), entry('transfer', 4400, 4405, '119.00', '19.00', 0.19, booking_id=2)]
    report = build_ustva(2026, 3, 'monat', pair, NAMES, 0, 0, (0, 0))
    check_invariants(report, 'Paar')
    assert (report.read_count, report.read_net, report.read_tax, report.figures[0].base, report.figures[0].tax, report.unassigned) == (2, 0, 0, 0, 0, ())
    alone = build_ustva(2026, 3, 'monat', pair[1:], NAMES, minor('-19.00'), 0, (0, 0))
    check_invariants(alone, 'Rücknahme')
    assert (alone.read_net, alone.read_tax, alone.figures[0].base, alone.figures[0].tax) == (minor('-100.00'), minor('-19.00'), minor('-100.00'), minor('-19.00'))
    assert (alone.recon_page, alone.recon_euer, alone.recon_difference) == (minor('-19.00'), minor('-19.00'), 0)
    other_rate = build_ustva(2026, 3, 'monat', [entry('transfer', 4400, 4405, '116.00', '16.00', 0.16)], NAMES, 0, 0, (0, 0))
    check_invariants(other_rate, 'anderer Satz')
    assert groups_of(other_rate) == {'other_rate': (1, minor('-100.00'), minor('-16.00'))} and other_rate.read_net == minor('-100.00')


def test_the_groups_stand_in_the_order_of_the_reasons_and_only_with_entries():
    report = build_ustva(2026, 3, 'monat', list(reversed(MIXED)), NAMES, 0, 0, (0, 0))
    keys = [group.key for group in report.unassigned]
    assert keys == [key for key in UNASSIGNED_REASONS if key in keys] and len(keys) == len(set(keys))
    assert set(keys) == {'zero_rate', 'other_rate', 'input_other_rate', 'account_4185', 'private_tax', 'other_date', 'private_transfer', 'tax_account', 'waiting',
                         'no_account', 'unreadable'}
    assert all(group.count > 0 and group.label == UNASSIGNED_REASONS[group.key] for group in report.unassigned)
    check_invariants(report, 'reversed')


def test_the_accounts_are_sorted_by_number_with_the_ones_without_a_number_last():
    items = [entry('purpose_first', 4640, 1800, '119.00', '19.00', 0.19), entry('purpose_first', None, 1800, '1.00'), entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19),
             entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19), entry('purpose_first', 4399, 1800, '119.00', '19.00', 0.19)]
    report = build_ustva(2026, 3, 'monat', items, {4400: 'A', 4399: 'B'}, 0, 0, (0, 0))
    assert [(line.number, line.name, line.count) for line in report.figures[0].accounts] == [(4399, 'B', 1), (4400, 'A', 2), (4640, '', 1)]
    assert [(line.number, line.count) for line in report.unassigned[0].accounts] == [(None, 1)] and report.unassigned[0].key == 'no_account'


def test_the_small_business_note_depends_on_account_4184_with_no_tax_only():
    def has(*items):
        return build_ustva(2026, 3, 'monat', list(items), {}, 0, 0, (0, 0)).has_small_business
    assert has(entry('purpose_first', 4184, 1800, '40.00'))
    assert not has(entry('purpose_first', 4185, 1800, '40.00')) and not has(entry('purpose_first', 4120, 1800, '40.00')) and not has()
    assert not has(entry('purpose_first', 4184, 1800, '40.00', '4.00'))                       # mit Steuer ohne Satz: ein anderer Grund
    assert not has(entry('purpose_first', 4184, 1800, '119.00', '19.00', 0.19, source='standalone'))


def test_the_reconciliation_compares_the_tax_of_the_figures_with_the_euer_and_the_bank_line_stays_outside_the_invariants():
    items = [entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19), entry('purpose_first', 6815, 1800, '-59.50', '-9.50', 0.19)]
    report = build_ustva(2026, 3, 'monat', items, {}, minor('19.00'), minor('-9.50'), (minor('-77.00'), 3))
    assert (report.recon_page, report.recon_euer, report.recon_difference) == (minor('9.50'), minor('9.50'), 0)
    assert (report.unbooked_count, report.unbooked_amount) == (3, minor('-77.00')) and report.unassigned == ()      # die Bewegungen ohne Satz sind kein Satz
    check_invariants(report)
    other = build_ustva(2026, 3, 'monat', items, {}, minor('35.00'), minor('-9.50'), (0, 0))
    assert other.recon_euer == minor('25.50') and other.recon_difference == minor('-16.00')


# ═══ Die Invarianten (Pflicht, nicht lockern) ═════════════════════════════════
def input_date_entries_by_sql(db, span):
    """Die Sätze mit Vorsteuer, die nur ihr Vorsteuer-Datum in den Zeitraum bringt – eigene SQL, ohne die Auswahl der App zu kopieren: Weder ihr Datum noch das ihrer Bankbewegung
    liegt im Zeitraum (dort liest sie die EÜR bzw. die Ergänzung (a)); es ist ein Buchungssatz mit Steuer ≠ 0, nicht ``resolved``, in der Form Zahlung, mit einem Zweckkonto
    5000–7999 ohne 6884–6892 oder 1–999 (nach der Kontonummer, bei ``purpose_first`` das Konto, sonst das Gegenkonto); ein Kind einer Bankbewegung auf einem eigenen Konto oder ein
    eigenständiger Satz auf einer Kasse bzw. 1460; und sein Vorsteuer-Datum – das gesetzte, sonst das EINE Datum seiner Belege (``receipt`` oder ``invoice``: EINE Ebene, die des Satzes, hat er
    keinen, die seiner Bankbewegung), wenn JEDER Beleg der Ebene ein lesbares Datum hat (Text ``JJJJ-MM-TT``, ein Kalendertag, Jahr 1900 bis 2200 – ein Beleg ohne lesbares Datum, auch ohne
    Datum, lässt das ganze Belegdatum entfallen) und es nicht nach der Zahlung und nicht mehr als 366 Tage davor liegt, sonst sein Datum – liegt im Zeitraum. Die ID jedes Satzes."""
    purpose = "(CASE e.EntryForm WHEN 'purpose_first' THEN c.AccountNumber ELSE k.AccountNumber END)"
    readable = ("typeof(d.Date) = 'text' AND d.Date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' AND date(d.Date) = d.Date "
                "AND d.Date BETWEEN '1900-01-01' AND '2200-12-31'")
    documents = ("SELECT MIN(d.Date) FROM BookingDocuments bd JOIN Documents d ON d.ID = bd.Document_ID WHERE bd.Booking_ID = {owner} "
                 f"AND bd.RelationType IN ('receipt', 'invoice') HAVING COUNT(*) = SUM({readable}) AND MIN(d.Date) = MAX(d.Date) "
                 "AND MIN(d.Date) <= COALESCE(p.DateBooking, e.DateBooking) "
                 "AND julianday(COALESCE(p.DateBooking, e.DateBooking)) - julianday(MIN(d.Date)) <= 366")
    has_documents = "EXISTS (SELECT 1 FROM BookingDocuments bd WHERE bd.Booking_ID = {owner} AND bd.RelationType IN ('receipt', 'invoice'))"
    moment = ("COALESCE(t.InputTaxDate, CASE WHEN " + has_documents.format(owner='e.ID') + " THEN (" + documents.format(owner='e.ID') + ") "
              "ELSE (" + documents.format(owner='e.ParentBooking_ID') + ") END, e.DateBooking)")
    cash = "(SELECT SKRAccount FROM Accounts WHERE IsCash = 1)"
    with closing(sqlite3.connect(db.db_name)) as con:
        return [row[0] for row in con.execute(
            "SELECT e.ID FROM Bookings e LEFT JOIN Bookings p ON p.ID = e.ParentBooking_ID LEFT JOIN BookingTaxDates t ON t.Booking_ID = e.ID "
            "LEFT JOIN ChartOfAccounts c ON c.ID = e.COA_ID LEFT JOIN ChartOfAccounts k ON k.ID = e.CounterCOA_ID "
            "WHERE e.BookingType = 'entry' AND (e.Status IS NULL OR e.Status != 'resolved') AND COALESCE(e.TaxAmount, 0) <> 0 "
            "AND e.EntryForm IN ('purpose_first', 'liquid_first') "
            f"AND ({purpose} BETWEEN 1 AND 999 OR ({purpose} BETWEEN 5000 AND 7999 AND {purpose} NOT BETWEEN 6884 AND 6892)) "
            "AND ((e.ParentBooking_ID IS NOT NULL AND p.Account_ID IN (SELECT ID FROM Accounts)) "
            f"OR (e.ParentBooking_ID IS NULL AND (e.Account_ID IN (SELECT ID FROM Accounts WHERE IsCash = 1) OR c.AccountNumber IN {cash} OR k.AccountNumber IN {cash} "
            "OR c.AccountNumber = 1460 OR k.AccountNumber = 1460))) "
            "AND NOT (e.DateBooking BETWEEN :first AND :last) AND NOT COALESCE(p.DateBooking BETWEEN :first AND :last, 0) "
            f"AND {moment} BETWEEN :first AND :last", {'first': span[0], 'last': span[1]})]


def counted_by_sql(db, report):
    """Die Zahl der Sätze, die der Bericht gelesen haben muss – gegengezählt mit eigener SQL über die Kontonummern, ohne die Filter der App zu kopieren: die Sätze der EÜR
    (``_euer_entries``), dazu (a) die Kinder einer Bankbewegung im Zeitraum mit eigenem Datum außerhalb, (b) die eigenständigen Sätze im Zeitraum, die nicht schon in
    der EÜR stehen – bis auf die Forderung einer Rechnung und die Gegenbuchung ihrer Stornorechnung (eine Umbuchung zwischen einem Debitor, 10000 bis 69999, und einem
    Wartekonto, 4340, 4345 oder 4405) – und (e) die Sätze mit Vorsteuer, die nur ihr Vorsteuer-Datum in den Zeitraum bringt (``input_date_entries_by_sql``)."""
    span = (report.date_from, report.date_to)
    connection = db._get_connection()
    try:
        in_euer = set(db._euer_entries(connection.cursor(), *span).entries)
    finally:
        connection.close()
    with closing(sqlite3.connect(db.db_name)) as con:
        other_date = con.execute(
            "SELECT COUNT(*) FROM Bookings e JOIN Bookings p ON p.ID = e.ParentBooking_ID WHERE e.BookingType = 'entry' "
            "AND p.DateBooking BETWEEN ? AND ? AND NOT (e.DateBooking BETWEEN ? AND ?) AND (e.Status IS NULL OR e.Status != 'resolved')", [*span, *span]).fetchone()[0]
        standalone = [row[0] for row in con.execute(
            "SELECT e.ID FROM Bookings e LEFT JOIN ChartOfAccounts c ON c.ID = e.COA_ID LEFT JOIN ChartOfAccounts k ON k.ID = e.CounterCOA_ID "
            "WHERE e.BookingType = 'entry' AND e.ParentBooking_ID IS NULL AND e.DateBooking BETWEEN ? AND ? AND (e.Status IS NULL OR e.Status != 'resolved') "
            "AND NOT (e.EntryForm = 'transfer' AND ((c.AccountNumber BETWEEN 10000 AND 69999 AND k.AccountNumber IN (4340, 4345, 4405)) "
            "OR (k.AccountNumber BETWEEN 10000 AND 69999 AND c.AccountNumber IN (4340, 4345, 4405))))", span)]
    return len(in_euer) + other_date + len([booking_id for booking_id in standalone if booking_id not in in_euer]) + len(input_date_entries_by_sql(db, span))


@pytest.mark.parametrize('name', WORLD_NAMES)
def test_every_entry_stands_in_exactly_one_place_in_every_month_and_quarter(worlds, name):
    """Die Invarianten in der SuSa-Welt, den zufälligen Beständen (Seeds 1–5) und im Demobestand, für jeden Monat und jedes Quartal 2026 (im Demobestand auch
    2025): Zahl, Netto und Steuer gehen ohne Rest ein, ``neutral`` trägt nie Steuer, und die Zahl der gelesenen Sätze stimmt mit der eigenen SQL überein."""
    db = worlds[name]
    for year in (2025, 2026) if name == 'demo' else (2026,):
        for year_, month, kind in every_period(year):
            report = db.get_ustva(year_, month, kind)
            check_invariants(report, (name, year_, month, kind))
            assert report.read_count == counted_by_sql(db, report), (name, year_, month, kind)
            assert report.unreadable_count == 0                                                       # alle Bestände entstehen über Wege der App


@pytest.mark.parametrize('name', WORLD_NAMES)
def test_what_the_app_books_never_lands_in_the_reasons_for_tax_accounts_rates_and_amounts_and_the_unbalanced_ones_are_those_of_the_split_check(worlds, name):
    """In denselben Beständen und Zeiträumen: Was die App selbst bucht, trifft nie ``rate_tax_mismatch`` (die Steuer passt zu Netto × Satz auf zwei Cent), ``input_other_rate``
    oder ``tax_account``; Zahl und Summe der unstimmigen Bankbewegungen sind die der Prüfung der Splits (``find_unbalanced_splits``) über denselben Zeitraum."""
    db = worlds[name]
    for year in (2025, 2026) if name == 'demo' else (2026,):
        for year_, month, kind in every_period(year):
            report = db.get_ustva(year_, month, kind)
            assert not {'rate_tax_mismatch', 'input_other_rate', 'tax_account'} & {group.key for group in report.unassigned}, (name, year_, month, kind)
            unbalanced = db.find_unbalanced_splits(report.date_from, report.date_to)
            assert (report.unbalanced_count, report.unbalanced_amount) == (len(unbalanced), sum(abs(to_minor(row[3])) for row in unbalanced)), (name, year_, month, kind)


@pytest.mark.parametrize('name', WORLD_NAMES)
def test_the_tax_of_the_form_is_the_whole_euros_times_the_rate_in_every_month_and_quarter_and_the_difference_stays_within_the_tolerance(worlds, name):
    """In denselben Beständen und Zeiträumen wie die Invarianten: ``form_tax`` von 81 und 86 ist genau ``base_whole`` × 19 bzw. 7 % (ein ganzer Cent-Betrag, die Basis
    in vollen Euro zur Null hin), bei 66 die gebuchte Steuer; Kz 83 ist die Steuer des Vordrucks abzüglich Vorsteuer, die Rundungsdifferenz gebucht abzüglich Formular.
    Die Differenz bleibt unter der Toleranz der Zuordnung: Die Basis weicht je Satz um weniger als einen vollen Euro ab (unter 0,19 € + 0,07 €), dazu höchstens zwei Cent
    je Satz in 81 und 86 (``TAX_TOLERANCE_MINOR``)."""
    db = worlds[name]
    percent = {'81': 19, '86': 7}                                                  # unabhängig von ``FORM_RATES``
    for year in (2025, 2026) if name == 'demo' else (2026,):
        for year_, month, kind in every_period(year):
            report = db.get_ustva(year_, month, kind)
            where = (name, year_, month, kind)
            for figure in report.figures:
                expected = Decimal(figure.base_whole) * percent[figure.kz] / 100
                assert expected == expected.to_integral_value() and figure.form_tax == expected, where
                assert figure.form_tax % (FACTOR // 100) == 0 and figure.base_whole % FACTOR == 0 and abs(figure.base - figure.base_whole) < FACTOR, where
                assert abs(figure.base_whole) <= abs(figure.base), where             # zur Null hin
            assert report.input_tax.form_tax == report.input_tax.tax, where
            assert report.prepayment == report.form_vat_total - report.input_tax.tax, where
            assert report.rounding_difference == report.vat_total - report.form_vat_total, where
            entries = sum(line.count for figure in report.figures for line in figure.accounts)
            assert abs(report.rounding_difference) < minor('0.26') + TAX_TOLERANCE_MINOR * entries, where


def test_the_literal_form_of_the_count_with_the_unreadable_entries_in_its_own_term_holds_where_there_are_none(worlds):
    """Wo es keinen nicht lesbaren Satz gibt, ist die Zählung auch so zu schreiben: Kennzahlen + Gründe + neutral + ``unreadable_count`` = gelesen."""
    report = worlds['susa'].get_ustva(2026, 3, 'quartal')
    placed = sum(line.count for figure in (*report.figures, report.input_tax) for line in figure.accounts) + sum(group.count for group in report.unassigned)
    assert placed + report.neutral_count + report.unreadable_count == report.read_count == 13


@pytest.mark.parametrize('arguments', [(2026, 13, 'monat'), (2026, 0, 'monat'), (0, 3, 'monat'), (10000, 3, 'monat'), (2026, 2, 'quartal'), (2026, 3, 'x'), ('2026', 3, 'monat')])
def test_a_period_out_of_range_is_refused_before_anything_is_read(db, arguments):
    with pytest.raises(ValueError):
        db.get_ustva(*arguments)


def test_a_book_without_any_account_has_no_bank_line_and_no_exception(tmp_db):
    """Ohne ein einziges Konto (auch ohne Kasse) gibt es keine Bankbewegung, die ohne Satz sein könnte – der Bericht ist leer, ohne Fehler."""
    raw(tmp_db, 'DELETE FROM Accounts')
    report = tmp_db.get_ustva(2026, 3, 'monat')
    assert (report.unbooked_count, report.unbooked_amount, report.read_count) == (0, 0, 0)
    check_invariants(report)


def test_the_report_changes_nothing_in_the_books(worlds):
    db = worlds['susa']
    before = dump(db.db_name)
    for year, month, kind in every_period(2026):
        db.get_ustva(year, month, kind)
    assert dump(db.db_name) == before


# ═══ Feste Werte der SuSa-Welt (von Hand gerechnet) ═══════════════════════════
def test_the_first_quarter_of_the_susa_world_in_fixed_values(worlds):
    """1. Quartal 2026: 81 (400,00 €: drei Zahlungen zu 19 %, 76,00 €), 86 (100,00 €, 7,00 €), Vorsteuer 21,57 €, Vorauszahlung 61,43 €; nichts unter „Nicht
    zugeordnet“, die Abstimmung geht auf. Gegen ``get_euer_data`` bestätigt: Umsatzsteuer 83,00 €, Vorsteuer −21,57 €."""
    report = worlds['susa'].get_ustva(2026, 3, 'quartal')
    figure_81, figure_86 = report.figures
    assert (figure_81.base, figure_81.base_whole, figure_81.tax) == (minor('400.00'), minor('400.00'), minor('76.00'))
    assert (figure_86.base, figure_86.base_whole, figure_86.tax) == (minor('100.00'), minor('100.00'), minor('7.00'))
    assert report.input_tax.tax == minor('21.57') and report.vat_total == minor('83.00') and report.prepayment == minor('61.43')
    assert (figure_81.form_tax, figure_86.form_tax, report.form_vat_total, report.rounding_difference) == (minor('76.00'), minor('7.00'), minor('83.00'), 0)     # volle Euro: dasselbe
    assert [(line.number, line.name, line.count, line.base, line.tax) for line in figure_81.accounts] == [(4400, 'Erlöse 19% USt', 3, minor('400.00'), minor('76.00'))]
    assert [(line.number, line.count, line.tax) for line in report.input_tax.accounts] == [
        (6805, 1, minor('1.92')), (6815, 3, minor('16.15')), (6850, 1, minor('3.50'))]
    assert report.unassigned == () and (report.unbooked_count, report.unbooked_amount) == (0, 0)
    assert (report.recon_page, report.recon_euer, report.recon_difference) == (minor('61.43'), minor('61.43'), 0)
    euer = {number: to_minor(total) for number, _name, total in worlds['susa'].get_euer_data('2026-01-01', '2026-03-31')}
    assert euer[3806] == minor('83.00') and euer[1406] + euer[1401] == minor('-21.57')                 # die Quelle der Handrechnung


def test_march_of_the_susa_world_in_fixed_values(worlds):
    report = worlds['susa'].get_ustva(2026, 3, 'monat')
    figure_81, figure_86 = report.figures
    assert (figure_81.base, figure_81.tax, figure_86.base, figure_86.tax) == (minor('100.00'), minor('19.00'), 0, 0)
    assert report.input_tax.tax == minor('0.95') and report.prepayment == minor('18.05') and report.unassigned == ()
    assert (report.recon_page, report.recon_difference) == (minor('18.05'), 0)


@pytest.mark.parametrize('year, month, kind, expected', [
    (2026, 1, 'monat', {'81': ('300.0000', '57.0000'), '86': ('0.0000', '0.0000'), '66': ('0.0000', '0.0000')}),
    (2026, 2, 'monat', {'81': ('0.0000', '0.0000'), '86': ('100.0000', '7.0000'), '66': ('140.0800', '20.6200')}),
    (2026, 4, 'monat', {'81': ('0.0000', '0.0000'), '86': ('100.0000', '7.0000'), '66': ('0.0000', '0.0000')}),
    (2026, 6, 'monat', {'81': ('-100.0000', '-19.0000'), '86': ('0.0000', '0.0000'), '66': ('0.0000', '0.0000')}),
    (2026, 3, 'quartal', {'81': ('400.0000', '76.0000'), '86': ('100.0000', '7.0000'), '66': ('145.0800', '21.5700')}),
    (2025, 3, 'monat', {'81': ('100.0000', '19.0000'), '86': ('0.0000', '0.0000'), '66': ('50.0000', '9.5000')}),
])
def test_other_periods_of_the_susa_world(worlds, year, month, kind, expected):
    """Januar: die Zahlung der Rechnung vom Dezember 2025 (200,00 €) und die Einnahme vom 20.1.; Juni: die Erstattung der stornierten Rechnung steht
    negativ in 81; die Erlöse der Rechnung vom März, im April gezahlt, stehen im April."""
    result = in_places(worlds['susa'].get_ustva(year, month, kind))
    assert {key: result[key] for key in ('81', '86', '66')} == expected and result['groups'] == []


def test_the_unbooked_bank_movement_and_the_covered_transfers_of_the_susa_world(worlds):
    """August: eine Bankbewegung ohne Satz (119,00 €) – genannt, aber in keiner Kennzahl; die Überträge vom Juli (Spiegel auf beiden Seiten, satzlose Gegenseite) stehen
    dort nicht (das Dashboard zählt sie als Übertrag)."""
    july, august = worlds['susa'].get_ustva(2026, 7, 'monat'), worlds['susa'].get_ustva(2026, 8, 'monat')
    assert (july.unbooked_count, july.unbooked_amount) == (0, 0) and july.neutral_count == 3
    assert (august.unbooked_count, august.unbooked_amount) == (1, minor('119.00')) and august.read_count == 0 and august.unassigned == ()
    assert worlds['susa'].get_ustva(2026, 9, 'quartal').unbooked_count == 1 and worlds['susa'].get_ustva(2026, 6, 'quartal').unbooked_count == 0


# ═══ Wartekonten ══════════════════════════════════════════════════════════════
def accounts_in_figures(report):
    return {line.number for figure in (*report.figures, report.input_tax) for line in figure.accounts}


def test_the_waiting_accounts_never_stand_in_a_figure(db):
    """Eine bezahlte Rechnung zu 19, 7 und 0 %: Die Umsatzsteuer entsteht mit der Umbuchung auf das Erlöskonto bei der Zahlung – 4405, 4345 und 4340 stehen in keiner
    Kennzahl (und die Zahlung ist kein Posten unter „Nicht zugeordnet“)."""
    paid_invoice(db, 'R-19', 119.00, '2026-03-05', '2026-03-20', 'Probe-Giro')
    paid_invoice(db, 'R-7', 107.00, '2026-03-06', '2026-03-21', 'Probe-Giro', rate=0.07)
    paid_invoice(db, 'R-0', 100.00, '2026-03-07', '2026-03-22', 'Probe-Giro', rate=0.0)
    report = db.get_ustva(2026, 3, 'monat')
    check_invariants(report)
    assert accounts_in_figures(report).isdisjoint(WAITING)
    assert [(figure.base, figure.tax) for figure in report.figures] == [(minor('100.00'), minor('19.00')), (minor('100.00'), minor('7.00'))]
    assert [(group.key, group.count, group.net, group.tax) for group in report.unassigned] == [('account_4185', 1, minor('100.00'), 0)]       # die Rechnung ohne Steuer: 4185
    assert (report.read_count, report.neutral_count, report.recon_difference) == (6, 3, 0)          # je Zahlung der Erlös und „Bank an Debitor“; die Forderungen nicht


def test_a_raw_payment_on_a_waiting_account_is_a_reason_not_a_figure(db):
    giro = account_id(db, 'Probe-Giro')
    bank = raw_bank(db, '2026-03-12', giro, minor('119.00'))
    raw_entry(db, '2026-03-12', 4405, 1800, minor('119.00'), form='purpose_first', parent=bank, rate=0.19, tax=minor('19.00'))
    report = db.get_ustva(2026, 3, 'monat')
    assert in_places(report)['groups'] == [('waiting', 1, str(from_minor(minor('100.00'))), str(from_minor(minor('19.00'))))]
    assert accounts_in_figures(report) == set() and report.unassigned[0].accounts[0].number == 4405
    check_invariants(report)


def test_an_open_receivable_is_read_nowhere_and_is_no_item(db):
    """Die Forderung „10000 an 4405“ einer versendeten Rechnung bewegt kein Geld; sonst stünde jede offene Rechnung unter „Nicht zugeordnet“."""
    before = db.get_ustva(2026, 3, 'monat')
    invoice_id = helpers.invoice(db, 'R-OFFEN', 119.00, '2026-03-05')
    assert db.ensure_receivable_booking(invoice_id) is not None
    report = db.get_ustva(2026, 3, 'monat')
    assert report.read_count == before.read_count == 0 and report.unassigned == () and report.neutral_count == 0
    with closing(sqlite3.connect(db.db_name)) as con:           # die Forderung gibt es, sie steht im März – und ist eine Umbuchung der Kette
        row = con.execute("SELECT EntryForm, DateBooking FROM Bookings WHERE BookingType = 'entry'").fetchall()
    assert row == [('transfer', '2026-03-05')]


# ═══ Skonto ═══════════════════════════════════════════════════════════════════
def test_a_granted_discount_reduces_figure_81_through_its_own_account(db):
    """Rechnung 119,00 €, gezahlt 116,62 € mit Skonto (der Weg der App): 81 hat 98,00 € Basis und 18,62 € Steuer; 4736 steht im Detail mit −2,00 € und −0,38 €."""
    invoice_id = invoice_of(db, 'SK-1', 119.0, day='2026-03-03')
    pay_invoice(db, invoice_id, '116.62', '2026-03-20', skonto=True)
    report = db.get_ustva(2026, 3, 'monat')
    figure = report.figures[0]
    assert (figure.base, figure.base_whole, figure.tax) == (minor('98.00'), minor('98.00'), minor('18.62'))
    assert [(line.number, line.base, line.tax) for line in figure.accounts] == [(4400, minor('100.00'), minor('19.00')), (4736, minor('-2.00'), minor('-0.38'))]
    assert report.unassigned == () and accounts_in_figures(report).isdisjoint(WAITING) and report.recon_difference == 0
    check_invariants(report)


def test_a_granted_discount_at_7_percent_reduces_figure_86(db):
    invoice_id = invoice_of(db, 'SK-7', 107.0, rate=0.07, day='2026-03-03')
    pay_invoice(db, invoice_id, '104.86', '2026-03-20', skonto=True)
    report = db.get_ustva(2026, 3, 'monat')
    assert [(line.number, line.base, line.tax) for line in report.figures[1].accounts] == [(4300, minor('100.00'), minor('7.00')), (4731, minor('-2.00'), minor('-0.14'))]
    assert (report.figures[1].base, report.figures[1].tax) == (minor('98.00'), minor('6.86')) and report.figures[0].base == 0 and report.unassigned == ()


def test_a_discount_without_tax_is_a_zero_rate_item(db):
    invoice_id = invoice_of(db, 'SK-0', 100.0, rate=0.0, day='2026-03-03')
    pay_invoice(db, invoice_id, '98.00', '2026-03-20', skonto=True)
    report = db.get_ustva(2026, 3, 'monat')
    groups = {group.key: group for group in report.unassigned}
    assert set(groups) == {'account_4185', 'zero_rate'} and [(line.number, line.base) for line in groups['zero_rate'].accounts] == [(4730, minor('-2.00'))]
    assert (groups['account_4185'].net, groups['account_4185'].tax) == (minor('100.00'), 0) and report.figures[0].base == 0
    check_invariants(report)


def test_a_received_discount_or_a_refund_reduces_the_input_tax(db):
    mask(db, 'Probe-Giro', 6815, '-119.00', '2026-03-05', '19', '-19.00')
    mask(db, 'Probe-Giro', 6815, '23.80', '2026-03-12', '19', '3.80')
    report = db.get_ustva(2026, 3, 'monat')
    assert (report.input_tax.base, report.input_tax.tax) == (minor('80.00'), minor('15.20')) and report.prepayment == -minor('15.20')
    assert [(line.number, line.count, line.base, line.tax) for line in report.input_tax.accounts] == [(6815, 2, minor('80.00'), minor('15.20'))]
    check_invariants(report)


# ═══ Das Datum der Bankbewegung ═══════════════════════════════════════════════
def test_an_entry_dated_after_its_bank_movement_stands_under_other_date_in_both_months(db):
    """Bankbewegung am 31.3. mit einem Satz „4400“ vom 2.4.: im März (Bewegung im Zeitraum, Satz außerhalb) und im April (Satz im Zeitraum, Bewegung außerhalb)
    unter ``other_date``, in keiner Kennzahl – und in beiden Quartalen ebenso."""
    bank_with_child(db, '2026-03-31', '119.00', '2026-04-02', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    for month, kind in ((3, 'monat'), (4, 'monat'), (3, 'quartal'), (6, 'quartal')):
        report = db.get_ustva(2026, month, kind)
        assert [(group.key, group.count, group.net, group.tax) for group in report.unassigned] == [('other_date', 1, minor('100.00'), minor('19.00'))], (month, kind)
        assert report.figures[0].base == 0 and report.figures[0].accounts == () and report.read_count == 1, (month, kind)
        check_invariants(report, (month, kind))
    assert db.get_ustva(2026, 3, 'monat').recon_euer == 0 and db.get_ustva(2026, 4, 'monat').recon_euer == minor('19.00')    # die EÜR liest ihn nur im April


def test_both_dates_in_the_period_count_normally(db):
    bank_with_child(db, '2026-03-31', '119.00', '2026-03-30', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    bank_with_child(db, '2026-01-31', '119.00', '2026-02-02', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    march, quarter = db.get_ustva(2026, 3, 'monat'), db.get_ustva(2026, 3, 'quartal')
    assert (march.figures[0].base, march.figures[0].tax) == (minor('100.00'), minor('19.00')) and march.unassigned == ()
    assert (quarter.figures[0].base, quarter.figures[0].tax, quarter.figures[0].accounts[0].count) == (minor('200.00'), minor('38.00'), 2) and quarter.unassigned == ()
    assert [group.key for group in db.get_ustva(2026, 1, 'monat').unassigned] == ['other_date'] and [group.key for group in db.get_ustva(2026, 2, 'monat').unassigned] == ['other_date']
    assert march.recon_difference == 0 and quarter.recon_difference == 0


# ═══ Das Vorsteuer-Datum (reine Regeln) ═══════════════════════════════════════
# (Kennung, gesetztes Datum, Daten der Belege, Datum des Satzes, Zahlungsdatum, erwartet)
INPUT_DATES = [
    ('set-date-wins-over-everything', '2026-02-01', ['2026-01-15'], '2026-03-10', '2026-03-10', InputTaxDate('2026-02-01', ORIGIN_SET)),
    ('set-date-counts-after-the-payment-too', '2026-05-01', [], '2026-03-10', '2026-03-10', InputTaxDate('2026-05-01', ORIGIN_SET)),
    ('one-document', None, ['2026-01-15'], '2026-03-10', '2026-03-10', InputTaxDate('2026-01-15', ORIGIN_DOCUMENT)),
    ('several-documents-of-one-day', None, ['2026-01-15', '2026-01-15', '2026-01-15'], '2026-03-10', '2026-03-10', InputTaxDate('2026-01-15', ORIGIN_DOCUMENT)),
    ('document-on-the-day-of-the-payment', None, ['2026-03-10'], '2026-03-12', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_DOCUMENT)),
    ('document-365-days-before', None, ['2025-03-10'], '2026-03-10', '2026-03-10', InputTaxDate('2025-03-10', ORIGIN_DOCUMENT)),
    ('document-366-days-before', None, ['2025-03-09'], '2026-03-10', '2026-03-10', InputTaxDate('2025-03-09', ORIGIN_DOCUMENT)),
    ('document-367-days-before-is-too-old', None, ['2025-03-08'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_TOO_OLD)),
    ('document-366-days-before-across-a-leap-day', None, ['2023-03-10'], '2024-03-10', '2024-03-10', InputTaxDate('2023-03-10', ORIGIN_DOCUMENT)),
    ('document-367-days-before-across-a-leap-day-is-too-old', None, ['2023-03-09'], '2024-03-10', '2024-03-10', InputTaxDate('2024-03-10', ORIGIN_OWN, DOCUMENT_TOO_OLD)),
    ('document-two-years-before-is-too-old', None, ['2024-03-10'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_TOO_OLD)),
    ('a-mistyped-year-far-back-is-too-old', None, ['2005-03-10'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_TOO_OLD)),
    ('a-mistyped-year-ahead-is-after-the-payment', None, ['2062-03-10'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_AFTER_PAYMENT)),
    ('the-oldest-year-still-readable-is-too-old', None, ['1900-01-01'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_TOO_OLD)),
    ('a-document-without-a-date-is-unreadable-and-named', None, [None], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('a-document-of-the-year-0026-is-unreadable', None, ['0026-03-05'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('a-document-of-the-year-1899-is-unreadable', None, ['1899-12-31'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('a-document-of-the-year-2201-is-unreadable', None, ['2201-01-01'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('a-document-of-the-year-0026-beside-a-readable-one-stops-the-document-date', None, ['0026-03-05', '2026-01-15'], '2026-03-10', '2026-03-10',
     InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('a-document-two-years-and-one-in-time-differ', None, ['2024-03-10', '2026-01-15'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENTS_DIFFER)),
    ('the-age-is-measured-from-the-payment-not-from-the-entry', None, ['2025-03-08'], '2025-03-09', '2026-03-10', InputTaxDate('2025-03-09', ORIGIN_OWN, DOCUMENT_TOO_OLD)),
    ('a-set-date-has-no-age-limit', '2020-01-01', ['2026-02-01'], '2026-03-10', '2026-03-10', InputTaxDate('2020-01-01', ORIGIN_SET)),
    ('a-set-date-outside-1900-to-2200-is-no-set-date', '1899-12-31', ['2026-01-15'], '2026-03-10', '2026-03-10', InputTaxDate('2026-01-15', ORIGIN_DOCUMENT)),
    ('documents-differ', None, ['2026-01-15', '2026-01-16'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENTS_DIFFER)),
    ('documents-differ-and-one-is-after-the-payment', None, ['2026-01-15', '2026-03-11'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENTS_DIFFER)),
    ('document-the-day-after-the-payment', None, ['2026-03-11'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_AFTER_PAYMENT)),
    ('document-a-year-after-the-payment', None, ['2027-03-10'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_AFTER_PAYMENT)),
    ('no-documents', None, [], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN)),
    ('only-unreadable-documents-give-no-date-and-are-named',
     None, ['x', '', None, 5, 2026.5, '2026-02-30', '2026-01-15 ', ' 2026-01-15', '15.01.2026', '2026-1-5', b'2026-01-15', '2026-01-15T10:00', '0026-01-15', '1899-12-31'], '2026-03-10', '2026-03-10',
     InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('each-kind-of-unreadable-document-is-named-alone-too', None, ['2026-1-5'], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('an-unreadable-date-beside-a-readable-one-stops-the-document-date', None, ['x', '2026-01-15', None], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('an-unreadable-document-beside-an-equal-readable-one-stops-it-too', None, ['2026-01-15', '2026-01-15', None], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('an-unreadable-document-is-named-before-differing-ones', None, ['2026-01-15', '2026-01-16', None], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('an-unreadable-document-is-named-before-one-after-the-payment', None, ['2026-03-11', None], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('an-unreadable-document-is-named-before-an-unreadable-payment', None, ['2026-01-15', None], '2026-03-10', None, InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('only-an-unreadable-document-and-an-unreadable-payment-name-the-document', None, [None], '2026-03-10', '', InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENT_UNREADABLE)),
    ('a-set-date-wins-over-an-unreadable-document', '2026-02-01', [None, '2026-01-15'], '2026-03-10', '2026-03-10', InputTaxDate('2026-02-01', ORIGIN_SET)),
    ('an-unreadable-set-date-is-no-set-date', 'x', ['2026-01-15'], '2026-03-10', '2026-03-10', InputTaxDate('2026-01-15', ORIGIN_DOCUMENT)),
    ('a-set-date-that-is-no-day-is-no-set-date', '2026-02-30', [], '2026-03-10', '2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN)),
    ('a-payment-without-a-readable-date-cannot-be-checked', None, ['2026-01-15'], '2026-03-10', '', InputTaxDate('2026-03-10', ORIGIN_OWN, PAYMENT_UNREADABLE)),
    ('a-payment-without-a-date-cannot-be-checked', None, ['2026-01-15'], '2026-03-10', None, InputTaxDate('2026-03-10', ORIGIN_OWN, PAYMENT_UNREADABLE)),
    ('a-payment-that-is-no-day-cannot-be-checked', None, ['2026-01-15'], '2026-03-10', '2026-02-30', InputTaxDate('2026-03-10', ORIGIN_OWN, PAYMENT_UNREADABLE)),
    ('a-payment-of-the-year-0026-cannot-be-checked', None, ['2026-01-15'], '2026-03-10', '0026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, PAYMENT_UNREADABLE)),
    ('a-payment-with-blanks-cannot-be-checked', None, ['2026-01-15'], '2026-03-10', ' 2026-03-10', InputTaxDate('2026-03-10', ORIGIN_OWN, PAYMENT_UNREADABLE)),
    ('an-unreadable-payment-gives-no-reason-without-a-document', None, [], '2026-03-10', None, InputTaxDate('2026-03-10', ORIGIN_OWN)),
    ('differing-documents-are-named-before-an-unreadable-payment', None, ['2026-01-15', '2026-01-16'], '2026-03-10', None, InputTaxDate('2026-03-10', ORIGIN_OWN, DOCUMENTS_DIFFER)),
    ('the-date-of-the-entry-comes-as-it-is', None, [], '2026-03-10T10:00', '2026-03-10', InputTaxDate('2026-03-10T10:00', ORIGIN_OWN)),
    ('the-set-date-needs-no-payment-date', '2026-02-01', [], '2026-03-10', None, InputTaxDate('2026-02-01', ORIGIN_SET)),
]


@pytest.mark.parametrize('case, set_date, documents, entry_date, paid, expected', INPUT_DATES, ids=[case[0] for case in INPUT_DATES])
def test_the_input_tax_date_is_the_set_date_then_the_one_date_of_the_documents_then_the_date_of_the_entry(case, set_date, documents, entry_date, paid, expected):
    """EINE Stelle: das gesetzte Datum (ohne Grenze); sonst das Datum der Belege, wenn JEDER betrachtete Beleg ein lesbares Datum hat (Kalendertag im Jahr 1900 bis 2200 in der Form des gesetzten
    Datums), alle gleich sind und das Datum weder nach der Zahlung noch mehr als ``DOCUMENT_MAX_AGE_DAYS`` Tage davor liegt; sonst das Datum des Satzes – mit der Herkunft und, wenn ein Belegdatum
    nicht galt, dem Grund (ein Beleg ohne lesbares Datum, verschiedene Daten, nach der Zahlung, zu alt, Zahlungsdatum nicht lesbar). Ein Beleg ohne lesbares Datum wird vor allem anderen genannt."""
    result = input_tax_date(set_date, documents, entry_date, paid)
    assert result == expected and isinstance(result, InputTaxDate)
    assert (result.date, result.origin, result.refused) == tuple(expected) + (None,) * (3 - len(expected))
    assert (result.refused is not None) <= (result.origin == ORIGIN_OWN)                    # ein Grund nur, wenn das Datum des Satzes gilt


@pytest.mark.parametrize('own, parent, expected', [
    (['2026-01-15'], ['2026-02-01'], ('2026-01-15',)),                         # hat der Satz Belege, zählen nur sie
    ([], ['2026-02-01'], ('2026-02-01',)),                                      # sonst die Belege seiner Bankbewegung
    (['x', None], ['2026-02-01'], (None,)),                                     # eigene Belege ohne lesbares Datum: bei ihnen bleibt es, die der Bankbewegung treten nicht an ihre Stelle
    ([], [], ()), ((), (), ()), (['x'], ['y', None], (None,)), ([], ['y'], (None,)),
    (['2026-01-16', '2026-01-15', '2026-01-16'], [], ('2026-01-15', '2026-01-16')),     # jedes Datum einmal, nach Datum geordnet
    (['2026-01-15', '2026-01-16'], ['2026-01-20'], ('2026-01-15', '2026-01-16')),       # verschiedene eigene Daten: nie die der Bankbewegung dazu
    (['x', '2026-01-15'], ['2026-02-01'], ('2026-01-15', None)),                # ein Beleg ohne lesbares Datum bleibt sichtbar (ein einziges ``None`` am Ende)
    (['0026-03-05'], ['2026-02-01'], (None,)),                                  # ein Datum außerhalb von 1900 bis 2200 ist unlesbar
    (['1899-12-31', '2201-01-01'], [], (None,)), (['0026-03-05', '2026-01-15'], [], ('2026-01-15', None)),
    ([], ['2026-02-01', None, 'x'], ('2026-02-01', None)),                      # dieselbe Regel auf der Ebene der Bankbewegung
    (['2026-01-15', '2026-01-15'], ['x'], ('2026-01-15',)),                     # die unlesbaren der Bankbewegung zählen nicht, wenn der Satz lesbare Belege hat
    (('2026-01-15',), ('x',), ('2026-01-15',)),
])
def test_the_documents_of_the_entry_come_first_and_the_ones_of_its_bank_movement_only_when_it_has_none(own, parent, expected):
    """EINE Ebene: die Belege des Satzes, hat er keinen, die seiner Bankbewegung – auch wenn die des Satzes unlesbar sind. Ein Beleg ohne lesbares Datum steht als ``None`` da."""
    assert document_dates_of(own, parent) == expected


def test_the_age_limit_is_one_year_with_a_leap_day_and_the_boundary_is_exact():
    """``DOCUMENT_MAX_AGE_DAYS`` = 366; über den Zeitraum zweier Jahre gerechnet: 365, 366 und 367 Tage vor der Zahlung gelten, gelten nicht – an jedem Zahlungstag eines Schaltjahres und eines Jahres ohne."""
    assert DOCUMENT_MAX_AGE_DAYS == 366
    for paid in (datetime.date(2026, 3, 10), datetime.date(2024, 3, 10), datetime.date(2024, 2, 29), datetime.date(2025, 12, 31), datetime.date(2000, 1, 1)):
        for days, counts in ((0, True), (1, True), (365, True), (366, True), (367, False), (368, False), (800, False)):
            document = (paid - datetime.timedelta(days=days)).isoformat()
            result = input_tax_date(None, [document], '2099-01-01', paid.isoformat())
            assert (result.origin, result.refused, result.date) == ((ORIGIN_DOCUMENT, None, document) if counts else (ORIGIN_OWN, DOCUMENT_TOO_OLD, '2099-01-01')), (paid, days)
        after = (paid + datetime.timedelta(days=1)).isoformat()
        assert input_tax_date(None, [after], '2099-01-01', paid.isoformat()) == InputTaxDate('2099-01-01', ORIGIN_OWN, DOCUMENT_AFTER_PAYMENT)


# (Satz, ist Vorsteuer?) – die Wege Z9 bis Z12: Betrag und Steuer lesbar, Steuer ≠ 0, nicht Spiegel oder Umbuchung, Zweckkonto Aufwand oder Anlage
INPUT_TAX_ENTRIES = [
    ('expense', entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19), True),
    ('expense-money-first', entry('liquid_first', 1800, 6850, '-53.50', '-3.50', 0.07), True),
    ('asset', entry('purpose_first', 520, 1800, '-1190.00', '-190.00', 0.19), True),
    ('refund', entry('purpose_first', 6815, 1800, '23.80', '3.80', 0.19), True),
    ('another-rate', entry('purpose_first', 6815, 1800, '-120.00', '-20.00', 0.2), True),
    ('tax-without-rate', entry('purpose_first', 6815, 1800, '-58.00', '-8.00'), True),
    ('tax-that-does-not-fit', entry('purpose_first', 6815, 1800, '-119.00', '-7.00', 0.19), True),
    ('tax-without-an-amount', entry('purpose_first', 6815, 1800, '0', '-19.00', 0.19), True),
    ('without-tax', entry('purpose_first', 6815, 1800, '-50.00'), False),
    ('unreadable-amount', entry('purpose_first', 6815, 1800, None, '-19.00', 0.19), False),
    ('unreadable-tax', entry('purpose_first', 6815, 1800, '-119.00', None, 0.19), False),
    ('revenue', entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19), False),
    ('revenue-from-an-asset-sale', entry('purpose_first', 6885, 1800, '119.00', '19.00', 0.19), False),
    ('private', entry('purpose_first', 2100, 1800, '-119.00', '-19.00', 0.19), False),
    ('waiting-account', entry('purpose_first', 4405, 1800, '119.00', '19.00', 0.19), False),
    ('debtor', entry('purpose_first', 10000, 1800, '119.00', '19.00', 0.19), False),
    ('tax-account', entry('purpose_first', 1406, 1800, '-19.00', '-19.00', 0.19), False),
    ('other-account', entry('purpose_first', 3150, 1800, '5010.00', '10.00', 0.19), False),
    ('without-a-purpose-account', entry('purpose_first', None, 1800, '-119.00', '-19.00', 0.19), False),
    ('transfer', entry('transfer', 6815, 6850, '-119.00', '-19.00', 0.19), False),
    ('asset-transfer', entry('transfer', 6220, 520, '400.00', '64.00', 0.16, asset_transfer=True), False),
    ('depreciation-without-a-counter-account', entry('purpose_first', 6220, None, '-119.00', '-19.00', 0.19, asset_transfer=True), False),
    ('mirror', entry('mirror_counter', 1800, 1810, '-500.00', '-95.00', 0.19), False),
    ('mirror-legacy', entry('mirror_legacy', 1810, 1800, '12.00', '1.00', 0.19), False),
]


@pytest.mark.parametrize('case, item, expected', INPUT_TAX_ENTRIES, ids=[case[0] for case in INPUT_TAX_ENTRIES])
def test_an_entry_carries_input_tax_when_it_is_a_payment_on_an_expense_or_asset_account_with_a_readable_tax(case, item, expected):
    assert is_input_tax_entry(item) is expected


def test_the_entries_with_input_tax_are_exactly_the_ones_on_the_ways_z9_to_z12_of_the_table():
    """Jeder Fall der Tabelle, der nicht eigenständig ist: ``is_input_tax_entry`` gilt genau dort, wo ``assign`` auf einem Aufwands- oder Anlagekonto Kz 66 oder einen Grund der
    Vorsteuer (``tax_without_rate``, ``input_other_rate``, ``rate_tax_mismatch``) – oder, außerhalb des Vorsteuer-Datums, ``input_other_period`` – gibt."""
    on_the_ways = (KZ_66, *INPUT_REASONS, INPUT_OTHER_PERIOD)
    checked = 0
    for case, item, expected in ASSIGNMENTS:
        if item.source == 'standalone' or expected.target == UNREADABLE:
            continue
        way = expected.target in on_the_ways and expected.account is not None and ustva.datev_keys.is_expense_or_asset_number(expected.account)
        assert is_input_tax_entry(item) is way, case
        checked += 1
    assert checked > 150


# ═══ Das Vorsteuer-Datum in der Voranmeldung (von Hand gerechnet) ═════════════
def receipt(db, number, date, booking_id, kind='receipt'):
    """Ein Beleg (nur die Angaben, ohne Datei) zum Datum ``date``, an die Buchung ``booking_id`` geknüpft; ``Documents.ID``."""
    db.insert_receipt(number=number, date=date, filename=f'{number}.pdf', path='', info='Probebeleg')
    receipt_id = db.get_receipt_by_number(number)[0]
    db.link_booking_to_document(booking_id, receipt_id, kind)
    return receipt_id


def expense(db, paid, own=None, gross='-119.00', tax='-19.00', number=6815, rate=0.19, **extra):
    """Eine Ausgabe mit Vorsteuer (Standard: 119,00 € mit 19,00 €) unter einer Bankbewegung auf „Probe-Giro“ am Tag ``paid``; der Satz trägt ``own`` als eigenes Datum (sonst ``paid``).
    ``(Bankbewegung, Satz)`` als IDs."""
    return bank_with_child(db, paid, gross, own or paid, gross, number, tax_rate=rate, tax_amount=Decimal(tax), **extra)


def cash_expense(db, day, gross='-119.00', tax='-19.00', number=6815, counter=1600):
    """Ein eigenständiger Satz „Aufwand an Kasse“ (``counter`` 1460: „Aufwand an Verrechnung“) ohne Bankbewegung; seine ID."""
    return db.insert_booking(day, Decimal(gross), coa_id=coa(db, number), counter_coa_id=coa(db, counter), booking_type='entry', tax_rate=0.19, tax_amount=Decimal(tax),
                             document_number='KS')


def kz_66(report):
    return report.input_tax.tax


def test_input_tax_counted_in_december_and_paid_in_january_stands_once_and_both_reconciliations_close(db):
    """Von Hand: Eine Ausgabe über 119,00 € mit 19,00 € Vorsteuer, der Beleg ist vom 15.12.2025, bezahlt am 10.1.2026.

    * Dezember: Kz 66 = 19,00 €; die EÜR kennt den Satz dort nicht. Gebuchte Steuer der Kennzahlen (81 + 86 − 66) = −19,00 €, dazu A = 19,00 € (hier gezählt, anderswo bezahlt), B =
      0,00 €, gegen die EÜR 0,00 € – Abweichung −19,00 + 19,00 − 0,00 − 0,00 = 0,00 €.
    * Januar: Kz 66 = 0,00 €; die EÜR hat die Vorsteuer (−19,00 €), B = 19,00 € (hier bezahlt, anderswo gezählt): 0,00 + 0,00 − 19,00 − (−19,00) = 0,00 €. Der Satz steht dort
      unter „Vorsteuer mit Vorsteuer-Datum in einem anderen Zeitraum“, in keiner Kennzahl."""
    _bank, child = expense(db, '2026-01-10')
    receipt(db, 'B-1', '2025-12-15', child)
    december, january = db.get_ustva(2025, 12, 'monat'), db.get_ustva(2026, 1, 'monat')
    assert (kz_66(december), december.input_shift_in, december.input_shift_out) == (minor('19.00'), minor('19.00'), 0)
    assert (december.recon_page, december.recon_euer, december.recon_difference) == (-minor('19.00'), 0, 0)
    assert december.unassigned == () and december.read_count == 1 and (december.input_hint_count, december.input_hint_tax) == (1, minor('19.00'))
    assert [(line.number, line.count, line.base, line.tax) for line in december.input_tax.accounts] == [(6815, 1, minor('100.00'), minor('19.00'))]
    assert (kz_66(january), january.input_shift_in, january.input_shift_out) == (0, 0, minor('19.00'))
    assert (january.recon_page, january.recon_euer, january.recon_difference) == (0, -minor('19.00'), 0)
    assert [(group.key, group.count, group.net, group.tax) for group in january.unassigned] == [('input_other_period', 1, -minor('100.00'), -minor('19.00'))]
    assert january.read_count == 1 and (january.input_hint_count, january.input_hint_tax) == (0, 0) and january.input_tax.accounts == ()
    for report in (december, january):
        check_invariants(report)
        assert report.read_count == counted_by_sql(db, report)
    quarter_4, quarter_1 = db.get_ustva(2025, 12, 'quartal'), db.get_ustva(2026, 3, 'quartal')                  # im Quartal: Dezember im vierten, Januar im ersten
    assert (kz_66(quarter_4), quarter_4.input_shift_in, quarter_4.recon_difference) == (minor('19.00'), minor('19.00'), 0)
    assert (kz_66(quarter_1), quarter_1.input_shift_out, quarter_1.recon_difference) == (0, minor('19.00'), 0)
    check_invariants(quarter_4)
    check_invariants(quarter_1)


def test_a_set_date_moves_the_input_tax_and_resetting_it_brings_it_back(db):
    _bank, child = expense(db, '2026-03-10')
    assert db.set_input_tax_date(child, '2026-02-03')
    february, march = db.get_ustva(2026, 2, 'monat'), db.get_ustva(2026, 3, 'monat')
    assert (kz_66(february), february.input_shift_in, february.input_shift_out, february.recon_difference) == (minor('19.00'), minor('19.00'), 0, 0)
    assert february.input_hint_count == 0                                                               # ein gesetztes Datum ist keine Vermutung: kein Hinweis
    assert (kz_66(march), march.input_shift_in, march.input_shift_out, march.recon_difference) == (0, 0, minor('19.00'), 0)
    assert [(group.key, group.count) for group in march.unassigned] == [('input_other_period', 1)]
    assert db.set_input_tax_date(child, None)
    february, march = db.get_ustva(2026, 2, 'monat'), db.get_ustva(2026, 3, 'monat')
    assert (kz_66(march), march.unassigned, march.input_shift_in, march.input_shift_out, march.input_hint_count) == (minor('19.00'), (), 0, 0, 0)
    assert february.read_count == 0 and kz_66(february) == 0


# (Grund unter „Nicht zugeordnet“, Satz, Brutto, Steuer) – die Vorsteuer, die ohne die Regel des Vorsteuer-Datums nicht in Kz 66 stünde (die Wege Z9 bis Z11)
INPUT_TAX_REASON_CASES = [
    ('input_other_rate', 0.2, '-120.00', '-20.00'),
    ('tax_without_rate', None, '-58.00', '-8.00'),
    ('rate_tax_mismatch', 0.19, '-119.00', '-7.00'),
]


@pytest.mark.parametrize('reason, rate, gross, tax', INPUT_TAX_REASON_CASES, ids=[case[0] for case in INPUT_TAX_REASON_CASES])
def test_input_tax_that_never_counts_in_kz_66_stays_a_deviation_where_the_euer_has_it(db, reason, rate, gross, tax):
    """120,00 € mit 20,00 € zu 20 % (ebenso ohne Satz und mit einer Steuer, die nicht zum Satz passt), bezahlt am 10.3., gesetzt auf den 20.4.: Im März liest die EÜR die Vorsteuer (−20,00 €), die
    Seite zählt sie dort nicht (``input_other_period``), und im April steht sie unter ihrem Grund der Vorsteuer – in Kennzahl 66 nirgends. B bleibt deshalb 0, und der März zeigt die Abweichung
    +20,00 € (die EÜR hat, was keine Kennzahl hat); im April ist sie 0 (die EÜR liest den Satz dort nicht, A ist 0, weil er nicht in Kz 66 steht)."""
    _bank, child = expense(db, '2026-03-10', gross=gross, tax=tax, rate=rate)
    db.set_input_tax_date(child, '2026-04-20')
    paid = -minor(tax)
    for kind, march_month, april_month in (('monat', 3, 4), ('quartal', 3, 6)):
        march, april = db.get_ustva(2026, march_month, kind), db.get_ustva(2026, april_month, kind)
        if kind == 'monat':
            assert [(group.key, group.count, group.tax) for group in march.unassigned] == [('input_other_period', 1, minor(tax))]
            assert (kz_66(march), march.input_shift_in, march.input_shift_out, march.recon_page, march.recon_euer, march.recon_difference) == (0, 0, 0, 0, minor(tax), paid)
            assert (kz_66(april), april.input_shift_in, april.input_shift_out, april.recon_page, april.recon_euer, april.recon_difference) == (0, 0, 0, 0, 0, 0)
            assert [(group.key, group.count, group.tax) for group in april.unassigned] == [(reason, 1, minor(tax))]
        else:                                                                                  # im Quartal liegen der 10.3. und der 20.4. in verschiedenen Quartalen
            assert (march.recon_difference, april.recon_difference) == (paid, 0) and kz_66(march) == kz_66(april) == 0
        for report in (march, april):
            check_invariants(report, (kind, reason))
            assert report.read_count == counted_by_sql(db, report) == 1


def test_input_tax_at_19_percent_counted_in_another_period_is_taken_out_where_it_is_paid_and_in_where_it_counts(db):
    """Der Gegenfall: 119,00 € mit 19,00 € zu 19 %, bezahlt am 10.3., gesetzt auf den 20.4. Im März B = 19,00 € (die EÜR hat sie, Kz 66 erst im April): Abweichung 0,00 €; im April Kz 66 = 19,00 €,
    A = 19,00 €, Abweichung 0,00 €."""
    _bank, child = expense(db, '2026-03-10')
    db.set_input_tax_date(child, '2026-04-20')
    march, april = db.get_ustva(2026, 3, 'monat'), db.get_ustva(2026, 4, 'monat')
    assert (kz_66(march), march.input_shift_in, march.input_shift_out, march.recon_page, march.recon_euer, march.recon_difference) == (0, 0, minor('19.00'), 0, -minor('19.00'), 0)
    assert (kz_66(april), april.input_shift_in, april.input_shift_out, april.recon_page, april.recon_euer, april.recon_difference) == (minor('19.00'), minor('19.00'), 0, -minor('19.00'), 0, 0)
    assert [(group.key, group.count) for group in march.unassigned] == [('input_other_period', 1)] and april.unassigned == ()
    for report in (march, april):
        check_invariants(report)
        assert report.read_count == counted_by_sql(db, report) == 1


def test_a_valid_rate_other_than_19_percent_is_taken_out_like_19_percent(db):
    for rate, gross, tax in ((0.16, '-116.00', '-16.00'), (0.07, '-107.00', '-7.00'), (0.05, '-105.00', '-5.00')):
        _bank, child = expense(db, '2026-03-10', gross=gross, tax=tax, rate=rate)
        db.set_input_tax_date(child, '2026-04-20')
    march, april = db.get_ustva(2026, 3, 'monat'), db.get_ustva(2026, 4, 'monat')
    assert (march.input_shift_out, march.recon_difference, april.input_shift_in, april.recon_difference) == (minor('28.00'), 0, minor('28.00'), 0)
    assert kz_66(april) == minor('28.00') and kz_66(march) == 0


def test_the_deviation_of_input_tax_under_a_reason_is_the_same_in_the_euer_period_whatever_the_date(db):
    """Ein Satz zu 20 %, den die EÜR im März liest, steht unter „Nicht zugeordnet“ (im März mit seinem eigenen Datum, im April mit dem gesetzten) und ist im März eine Abweichung von 20,00 € –
    ob ohne Datum, mit einem im März oder mit einem im April: Das Datum verbirgt ihn nicht (vor der Änderung hätte B ihn herausgerechnet)."""
    _bank, child = expense(db, '2026-03-10', gross='-120.00', tax='-20.00', rate=0.2)
    for date, march_group in ((None, 'input_other_rate'), ('2026-03-25', 'input_other_rate'), ('2026-04-20', 'input_other_period'), (None, 'input_other_rate')):
        db.set_input_tax_date(child, date)
        march = db.get_ustva(2026, 3, 'monat')
        assert (march.recon_difference, march.input_shift_in, march.input_shift_out) == (minor('20.00'), 0, 0), date
        assert [group.key for group in march.unassigned] == [march_group], date
        check_invariants(march, date)
    db.set_input_tax_date(child, '2026-04-20')
    assert [group.key for group in db.get_ustva(2026, 4, 'monat').unassigned] == ['input_other_rate'] and db.get_ustva(2026, 4, 'monat').recon_difference == 0
    db.set_input_tax_date(child, None)
    assert db.get_ustva(2026, 4, 'monat').read_count == 0


@pytest.mark.parametrize('where', ['entry', 'bank'])
@pytest.mark.parametrize('kind', ['receipt', 'invoice'])
def test_the_date_of_a_receipt_of_the_entry_or_of_its_bank_movement_moves_the_input_tax(db, where, kind):
    bank, child = expense(db, '2026-03-10')
    receipt(db, 'B-2', '2026-02-20', child if where == 'entry' else bank, kind)
    february, march = db.get_ustva(2026, 2, 'monat'), db.get_ustva(2026, 3, 'monat')
    assert (kz_66(february), february.input_shift_in, february.recon_difference, february.input_hint_count) == (minor('19.00'), minor('19.00'), 0, 1)
    assert (kz_66(march), march.input_shift_out, march.recon_difference) == (0, minor('19.00'), 0) and [group.key for group in march.unassigned] == ['input_other_period']


@pytest.mark.parametrize('kind', ['contract', 'other', None])
def test_a_document_that_is_neither_a_receipt_nor_an_invoice_never_moves_the_input_tax(db, kind):
    bank, child = expense(db, '2026-03-10')
    receipt_id = receipt(db, 'B-3', '2026-02-20', child, 'receipt')
    raw(db, 'UPDATE BookingDocuments SET RelationType = ? WHERE Document_ID = ?', kind, receipt_id)
    march = db.get_ustva(2026, 3, 'monat')
    assert (kz_66(march), march.unassigned, march.input_shift_out, march.recon_difference) == (minor('19.00'), (), 0, 0)
    assert db.get_ustva(2026, 2, 'monat').read_count == 0


def test_the_documents_of_the_entry_decide_before_the_ones_of_its_bank_movement(db):
    bank, child = expense(db, '2026-03-10')
    receipt(db, 'B-4', '2026-02-20', bank)
    receipt(db, 'B-5', '2026-01-15', child)
    assert (kz_66(db.get_ustva(2026, 1, 'monat')), db.get_ustva(2026, 2, 'monat').read_count, kz_66(db.get_ustva(2026, 3, 'monat'))) == (minor('19.00'), 0, 0)
    receipt(db, 'B-6', '2026-01-16', child)                          # die Belege des Satzes weichen jetzt voneinander ab: sein Datum zählt – nicht das der Bankbewegung
    assert (db.get_ustva(2026, 1, 'monat').read_count, db.get_ustva(2026, 2, 'monat').read_count, kz_66(db.get_ustva(2026, 3, 'monat'))) == (0, 0, minor('19.00'))


def read_entry(db, booking_id, month=3):
    """Der Satz ``booking_id`` so, wie ``_ustva_read`` ihn für den Monat (2026) liefert."""
    connection = db._get_connection()
    try:
        read = db._ustva_read(connection.cursor(), *ustva_period(2026, month, 'monat'))
    finally:
        connection.close()
    return {item.booking_id: item for item in read.entries}[booking_id]


@pytest.mark.parametrize('unreadable', [None, 'x', '', '2026-02-30', '2026-2-20', ' 2026-02-20', '20.02.2026', '0026-02-20', 20260220, 2026.5])
def test_a_receipt_of_the_entry_without_a_readable_date_keeps_the_entry_at_its_own_date_and_the_ones_of_the_bank_movement_do_not_step_in(db, unreadable):
    """Hat der Satz einen Beleg, dessen Datum sich nicht lesen lässt, zählt die Vorsteuer nach dem Datum des Satzes (``DOCUMENT_UNREADABLE``) – auch wenn die Bankbewegung einen Beleg mit lesbarem Datum hat."""
    bank, child = expense(db, '2026-03-10')
    own = receipt(db, 'B-7', '2026-01-01', child)
    receipt(db, 'B-8', '2026-02-20', bank)
    raw(db, 'UPDATE Documents SET Date = ? WHERE ID = ?', unreadable, own)
    assert (kz_66(db.get_ustva(2026, 2, 'monat')), kz_66(db.get_ustva(2026, 3, 'monat')), db.get_ustva(2026, 1, 'monat').read_count, db.get_ustva(2026, 2, 'monat').read_count) == (0, minor('19.00'), 0, 0)
    item = read_entry(db, child)
    assert (item.input_date, item.input_origin, item.document_dates, item.document_refused) == ('2026-03-10', ORIGIN_OWN, (None,), DOCUMENT_UNREADABLE)


# (Kennung, Belege des Satzes, Belege seiner Bankbewegung, Monat, in dem die Vorsteuer zählt) – Zahlung am 10.3.2026; ``None`` und ``'x'``: nicht lesbar (``None`` = ohne Datum)
RECEIPT_LEVELS = [
    ('one-readable-receipt', ['2026-01-15'], [], 1),
    ('two-readable-receipts-of-one-day', ['2026-01-15', '2026-01-15'], [], 1),
    ('an-unreadable-receipt-beside-a-readable-one', ['2026-01-15', 'x'], [], 3),
    ('a-receipt-without-a-date-beside-a-readable-one', ['2026-01-15', None], [], 3),
    ('a-receipt-in-the-wrong-form', ['2026-1-15'], [], 3),
    ('a-receipt-of-the-year-0026', ['0026-01-15'], [], 3),
    ('only-unreadable-receipts-of-the-entry-and-a-readable-one-of-the-bank-movement', ['x'], ['2026-02-20'], 3),
    ('a-receipt-without-a-date-of-the-entry-and-a-readable-one-of-the-bank-movement', [None], ['2026-02-20'], 3),
    ('a-readable-receipt-of-the-bank-movement', [], ['2026-02-20'], 2),
    ('an-unreadable-receipt-beside-a-readable-one-of-the-bank-movement', [], ['2026-02-20', 'x'], 3),
    ('only-an-unreadable-receipt-of-the-bank-movement', [], ['x'], 3),
    ('a-readable-receipt-of-the-entry-and-an-unreadable-one-of-the-bank-movement', ['2026-01-15'], ['x'], 1),
    ('differing-receipts-of-the-entry', ['2026-01-15', '2026-01-16'], [], 3),
    ('a-receipt-more-than-a-year-before', ['2025-03-08'], [], 3),
    ('a-receipt-after-the-payment', ['2026-04-02'], [], 3),
]


@pytest.mark.parametrize('case, own, parent, month', RECEIPT_LEVELS, ids=[case[0] for case in RECEIPT_LEVELS])
def test_the_input_tax_counts_in_the_month_the_receipt_level_gives_and_the_sql_count_agrees(db, case, own, parent, month):
    """Die Ebene der Belege (der Satz, sonst seine Bankbewegung) und die Lesbarkeit jedes Belegs entscheiden den Monat – und die eigene SQL der Invarianten zählt dieselben Sätze."""
    bank, child = expense(db, '2026-03-10')
    for owner, dates in ((child, own), (bank, parent)):
        for number, date in enumerate(dates):
            receipt_id = receipt(db, f'L-{case}-{owner}-{number}', '2026-01-01' if date in (None, 'x', '2026-1-15', '0026-01-15') else date, owner)
            if date in (None, 'x', '2026-1-15', '0026-01-15'):
                raw(db, 'UPDATE Documents SET Date = ? WHERE ID = ?', date, receipt_id)
    for counted in range(1, 5):
        report = db.get_ustva(2026, counted, 'monat')
        assert kz_66(report) == (minor('19.00') if counted == month else 0), (case, counted)
        assert report.read_count == counted_by_sql(db, report) == (1 if counted in (month, 3) else 0), (case, counted)
        check_invariants(report, (case, counted))


def test_an_unreadable_receipt_beside_a_readable_one_of_the_entry_stops_the_receipt_date_and_a_set_date_wins(db):
    """Die vorsichtige Seite: Ein einziger Beleg ohne lesbares Datum genügt – er kann der maßgebliche sein. Ein gesetztes Datum gilt trotzdem."""
    _bank, child = expense(db, '2026-03-10')
    receipt(db, 'B-23', '2026-02-20', child)
    unreadable = receipt(db, 'B-24', '2026-02-20', child)
    raw(db, "UPDATE Documents SET Date = 'x' WHERE ID = ?", unreadable)
    item = read_entry(db, child)
    assert (item.input_date, item.input_origin, item.document_dates, item.document_refused) == ('2026-03-10', ORIGIN_OWN, ('2026-02-20', None), DOCUMENT_UNREADABLE)
    assert (kz_66(db.get_ustva(2026, 3, 'monat')), db.get_ustva(2026, 2, 'monat').read_count) == (minor('19.00'), 0)
    db.set_input_tax_date(child, '2026-02-15')
    item = read_entry(db, child, 2)
    assert (item.input_date, item.input_origin, item.document_dates, item.document_refused) == ('2026-02-15', ORIGIN_SET, ('2026-02-20', None), None)


def test_the_receipts_of_the_bank_movement_are_one_level_too_and_an_unreadable_one_stops_them(db):
    """Hat der Satz keinen Beleg, gelten die Belege seiner Bankbewegung – mit derselben Regel: ein Beleg ohne lesbares Datum genügt für ``DOCUMENT_UNREADABLE``."""
    bank, child = expense(db, '2026-03-10')
    receipt(db, 'B-25', '2026-02-20', bank)
    unreadable = receipt(db, 'B-26', '2026-02-20', bank)
    raw(db, 'UPDATE Documents SET Date = NULL WHERE ID = ?', unreadable)
    item = read_entry(db, child)
    assert (item.input_date, item.input_origin, item.document_dates, item.document_refused) == ('2026-03-10', ORIGIN_OWN, ('2026-02-20', None), DOCUMENT_UNREADABLE)
    assert (kz_66(db.get_ustva(2026, 3, 'monat')), db.get_ustva(2026, 2, 'monat').read_count) == (minor('19.00'), 0)


def test_an_unreadable_receipt_of_the_bank_movement_does_not_count_when_the_entry_has_a_readable_one_of_its_own(db):
    bank, child = expense(db, '2026-03-10')
    receipt(db, 'B-27', '2026-01-15', child)
    unreadable = receipt(db, 'B-28', '2026-02-20', bank)
    raw(db, "UPDATE Documents SET Date = 'x' WHERE ID = ?", unreadable)
    item = read_entry(db, child, 1)
    assert (item.input_date, item.input_origin, item.document_dates, item.document_refused) == ('2026-01-15', ORIGIN_DOCUMENT, ('2026-01-15',), None)


def test_a_receipt_date_that_is_not_utf8_never_breaks_the_report(db):
    """Ein Text, der kein UTF-8 ist, liegt (als Text verglichen) im März und wird gelesen – er gilt als kein Datum (``DOCUMENT_UNREADABLE``), der Satz bleibt bei seiner Zahlung."""
    _bank, child = expense(db, '2026-03-10')
    receipt_id = receipt(db, 'B-9', '2026-02-20', child)
    raw(db, 'UPDATE Documents SET Date = CAST(? AS TEXT) WHERE ID = ?', b'2026-03-05\xff', receipt_id)
    with closing(sqlite3.connect(db.db_name)) as con, pytest.raises(sqlite3.OperationalError):
        con.execute('SELECT Date FROM Documents WHERE ID = ?', (receipt_id,)).fetchall()                          # ein einfaches Lesen kann den Text nicht decodieren
    march = db.get_ustva(2026, 3, 'monat')
    assert kz_66(march) == minor('19.00') and march.unassigned == () and db.get_ustva(2026, 2, 'monat').read_count == 0
    assert (read_entry(db, child).document_dates, read_entry(db, child).document_refused) == ((None,), DOCUMENT_UNREADABLE)


def test_receipts_of_different_days_leave_the_input_tax_at_the_date_of_the_entry(db):
    _bank, child = expense(db, '2026-03-10')
    receipt(db, 'B-10', '2026-01-15', child)
    receipt(db, 'B-11', '2026-02-20', child)
    assert kz_66(db.get_ustva(2026, 3, 'monat')) == minor('19.00') and db.get_ustva(2026, 1, 'monat').read_count == db.get_ustva(2026, 2, 'monat').read_count == 0


def test_a_receipt_dated_after_the_payment_never_moves_the_input_tax_backwards_and_one_of_the_same_day_counts(db):
    """``Documents.Date`` kann der Tag des Uploads sein: Ein Datum nach der Zahlung verschiebt die Vorsteuer nie von selbst."""
    _bank, child = expense(db, '2026-03-10')
    receipt(db, 'B-12', '2026-04-02', child)
    assert (kz_66(db.get_ustva(2026, 3, 'monat')), db.get_ustva(2026, 4, 'monat').read_count) == (minor('19.00'), 0)
    _bank, other = expense(db, '2026-03-12')
    receipt(db, 'B-13', '2026-03-12', other)                                                                # am Tag der Zahlung: gilt, bleibt im März
    assert kz_66(db.get_ustva(2026, 3, 'monat')) == minor('38.00')


def test_a_receipt_between_the_movement_and_the_date_of_a_later_entry_is_checked_against_the_movement(db):
    """Die Zahlung ist die Bankbewegung (25.3.), nicht das spätere Datum des Satzes (5.4.): Ein Beleg vom 30.3. liegt vor dem Datum des Satzes, aber nach der Zahlung – er gilt nicht.
    Der Satz zählt mit seinem Datum im April; im März steht er nur als Ergänzung (a) unter „Vorsteuer mit Vorsteuer-Datum in einem anderen Zeitraum“."""
    _bank, child = expense(db, '2026-03-25', own='2026-04-05')
    receipt(db, 'B-14', '2026-03-30', child)
    march, april = db.get_ustva(2026, 3, 'monat'), db.get_ustva(2026, 4, 'monat')
    assert (kz_66(march), [group.key for group in march.unassigned], march.input_shift_in, march.input_shift_out, march.recon_difference) == (0, ['input_other_period'], 0, 0, 0)
    assert (kz_66(april), april.input_shift_in, april.input_hint_count, april.recon_difference) == (minor('19.00'), 0, 1, 0)


def test_revenue_and_an_entry_without_input_tax_never_follow_a_receipt_or_a_set_date(db):
    """Erlöse zählen mit der Zahlung; was keine Vorsteuer trägt, zählt nicht nach einem Vorsteuer-Datum."""
    _bank, revenue = bank_with_child(db, '2026-03-10', '119.00', '2026-03-10', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    _bank, plain = bank_with_child(db, '2026-03-11', '-50.00', '2026-03-11', '-50.00', 6815)
    _bank, other = bank_with_child(db, '2026-03-12', '-119.00', '2026-03-12', '-119.00', 2100, tax_rate=0.19, tax_amount=Decimal('-19.00'))
    for booking_id in (revenue, plain, other):
        receipt(db, f'B-15-{booking_id}', '2026-02-01', booking_id)
        db.set_input_tax_date(booking_id, '2026-02-01')
    march, february = db.get_ustva(2026, 3, 'monat'), db.get_ustva(2026, 2, 'monat')
    assert (march.figures[0].tax, march.neutral_count, [group.key for group in march.unassigned]) == (minor('19.00'), 1, ['private_tax'])
    assert (february.read_count, february.input_shift_in, february.input_hint_count) == (0, 0, 0) and march.input_shift_out == 0
    check_invariants(march)
    check_invariants(february)


def test_a_refund_follows_its_input_date_too(db):
    _bank, refund = expense(db, '2026-03-12', gross='23.80', tax='3.80')
    receipt(db, 'B-16', '2026-02-05', refund)
    february, march = db.get_ustva(2026, 2, 'monat'), db.get_ustva(2026, 3, 'monat')
    assert (kz_66(february), february.input_shift_in, february.recon_difference, february.input_hint_tax) == (-minor('3.80'), -minor('3.80'), 0, -minor('3.80'))
    assert (kz_66(march), march.input_shift_out, march.recon_difference) == (0, -minor('3.80'), 0)


def test_a_standalone_entry_without_a_cash_account_never_counts_by_its_input_date(db):
    """Ein eigenständiger Satz ohne Kasse bleibt „Satz ohne Bankbewegung, den die EÜR nicht zählt“ – sein Vorsteuer-Datum ändert daran nichts, und er wird nie zusätzlich gelesen."""
    booking = raw_entry(db, '2026-03-12', 6815, 1800, -minor('119.00'), form='purpose_first', rate=0.19, tax=-minor('19.00'))
    db.set_input_tax_date(booking, '2026-02-10')
    march, february = db.get_ustva(2026, 3, 'monat'), db.get_ustva(2026, 2, 'monat')
    assert groups_of(march) == {'no_bank': (1, -minor('100.00'), -minor('19.00'))} and kz_66(march) == 0
    assert february.read_count == 0 and (march.input_shift_in, march.input_shift_out) == (0, 0)
    check_invariants(march)


@pytest.mark.parametrize('counter', [1600, 1460], ids=['Kasse', 'Verrechnungskonto'])
def test_a_standalone_cash_entry_counts_by_its_input_date_where_the_euer_reads_it_by_its_date(db, counter):
    """Eine Kassenbuchung (und „Aufwand an Verrechnung“, 1460: ein Zahlungskonto wie die Kasse) steht in der EÜR mit ihrem Datum: Die Seite zählt ihre Vorsteuer im Zeitraum ihres
    Vorsteuer-Datums."""
    booking = cash_expense(db, '2026-03-10', counter=counter)
    receipt(db, 'B-17', '2026-02-20', booking)
    february, march = db.get_ustva(2026, 2, 'monat'), db.get_ustva(2026, 3, 'monat')
    assert (kz_66(february), february.input_shift_in, february.recon_difference, february.input_hint_count) == (minor('19.00'), minor('19.00'), 0, 1)
    assert (kz_66(march), march.input_shift_out, march.recon_difference) == (0, minor('19.00'), 0) and [group.key for group in march.unassigned] == ['input_other_period']
    for report in (february, march):
        check_invariants(report)
        assert report.read_count == counted_by_sql(db, report)
    db.set_input_tax_date(booking, '2026-04-04')                                                            # gesetzt: das gesetzte Datum gilt, nicht der Beleg
    april = db.get_ustva(2026, 4, 'monat')
    assert (kz_66(april), april.input_shift_in, april.input_hint_count) == (minor('19.00'), minor('19.00'), 0) and db.get_ustva(2026, 2, 'monat').read_count == 0
    check_invariants(april)
    assert april.read_count == counted_by_sql(db, april) == 1


def test_a_resolved_entry_and_a_child_of_a_movement_without_an_own_account_are_never_read_for_their_input_date(db):
    _bank, resolved = expense(db, '2026-03-10')
    raw(db, "UPDATE Bookings SET Status = 'resolved' WHERE ID = ?", resolved)
    db.set_input_tax_date(resolved, '2026-02-10')
    loose = db.insert_booking('2026-03-11', Decimal('-119.00'), account_id=None, booking_type='bank')                   # eine Bankbewegung ohne eigenes Konto
    child = db.insert_booking('2026-03-11', Decimal('-119.00'), coa_id=coa(db, 6815), counter_coa_id=coa(db, 1800), booking_type='entry', parent_booking_id=loose,
                              entry_form='purpose_first', tax_rate=0.19, tax_amount=Decimal('-19.00'))
    db.set_input_tax_date(child, '2026-02-11')
    assert (db.get_ustva(2026, 2, 'monat').read_count, db.get_ustva(2026, 3, 'monat').read_count) == (0, 0)


def test_the_read_gives_the_review_page_everything_it_shows(db):
    """``Database._ustva_read``: je Satz sein Vorsteuer-Datum mit Herkunft, dem gesetzten Datum, den Belegdaten und – wenn ein Belegdatum nicht galt – dem Grund; dazu die gesetzten Daten
    (ganz) und die Namen der Konten."""
    _bank, by_document = expense(db, '2026-03-10')
    receipt(db, 'B-18', '2026-02-20', by_document)
    _bank, by_set = expense(db, '2026-03-11')
    db.set_input_tax_date(by_set, '2026-04-02')
    _bank, differing = expense(db, '2026-03-12')
    receipt(db, 'B-19', '2026-02-01', differing)
    receipt(db, 'B-20', '2026-02-02', differing)
    _bank, late = expense(db, '2026-03-13')
    receipt(db, 'B-21', '2026-03-20', late)
    _bank, plain = expense(db, '2026-03-14')
    away = cash_expense(db, '2026-01-05')                                                                  # nicht im März: kein Satz der Seite
    db.set_input_tax_date(away, '2026-01-06')
    connection = db._get_connection()
    try:
        read = db._ustva_read(connection.cursor(), '2026-03-01', '2026-03-31')
    finally:
        connection.close()
    by_id = {entry.booking_id: entry for entry in read.entries}
    assert set(by_id) == {by_document, by_set, differing, late, plain} and all(entry.source == 'euer' for entry in by_id.values())
    got = {name: (by_id[booking].input_date, by_id[booking].input_origin, by_id[booking].set_date, by_id[booking].document_dates, by_id[booking].document_refused,
                  by_id[booking].payment_date, by_id[booking].entry_date)
           for name, booking in (('document', by_document), ('set', by_set), ('differ', differing), ('late', late), ('plain', plain))}
    assert got == {
        'document': ('2026-02-20', ORIGIN_DOCUMENT, None, ('2026-02-20',), None, '2026-03-10', '2026-03-10'),
        'set': ('2026-04-02', ORIGIN_SET, '2026-04-02', (), None, '2026-03-11', '2026-03-11'),
        'differ': ('2026-03-12', ORIGIN_OWN, None, ('2026-02-01', '2026-02-02'), DOCUMENTS_DIFFER, '2026-03-12', '2026-03-12'),
        'late': ('2026-03-13', ORIGIN_OWN, None, ('2026-03-20',), DOCUMENT_AFTER_PAYMENT, '2026-03-13', '2026-03-13'),
        'plain': ('2026-03-14', ORIGIN_OWN, None, (), None, '2026-03-14', '2026-03-14')}
    assert read.set_dates == {by_set: '2026-04-02', away: '2026-01-06'} and read.names[6815] == 'Bürobedarf' and read.euer.input_tax_minor == -5 * minor('19.00')
    assert all(isinstance(entry.document_dates, tuple) for entry in read.entries)


def test_an_entry_read_only_for_its_input_date_comes_with_that_source_and_the_payment_of_its_bank_movement(db):
    _bank, child = expense(db, '2026-01-10')
    receipt(db, 'B-22', '2025-12-15', child)
    connection = db._get_connection()
    try:
        [item] = db._ustva_read(connection.cursor(), '2025-12-01', '2025-12-31').entries
    finally:
        connection.close()
    assert (item.booking_id, item.source, item.input_origin, item.input_date, item.payment_date, item.entry_date, item.parent_date) == (
        child, SOURCE_INPUT_DATE, ORIGIN_DOCUMENT, '2025-12-15', '2026-01-10', '2026-01-10', '2026-01-10')
    assert (item.coa_number, item.counter_number, item.amount, item.tax, item.form) == (6815, 1800, -minor('119.00'), -minor('19.00'), 'purpose_first')


def test_reading_the_input_dates_runs_a_fixed_number_of_statements_however_many_entries_there_are(db, monkeypatch):
    """Kein N+1: dieselbe Zahl Anweisungen für einen Satz wie für viele – mit Belegen, gesetzten Daten, Kassensätzen und Kindern einer Bankbewegung."""
    seen = []
    original = Database._get_connection

    def traced(self):
        conn = original(self)
        conn.set_trace_callback(seen.append)
        return conn
    monkeypatch.setattr(Database, '_get_connection', traced)
    _bank, first = expense(db, '2026-03-10')
    receipt(db, 'B-23', '2026-02-20', first)
    seen.clear()
    db.get_ustva(2026, 2, 'monat')
    few = len(seen)
    for number in range(40):
        _bank, child = expense(db, f'2026-03-{10 + number % 15:02d}')
        receipt(db, f'B-24-{number}', '2026-02-20', child)
        db.set_input_tax_date(cash_expense(db, '2026-03-20'), '2026-02-21')
    seen.clear()
    report = db.get_ustva(2026, 2, 'monat')
    assert report.read_count == 81 and len(seen) == few
    assert few < 40                                                                                         # die Voranmeldung liest in wenigen Anweisungen


def test_reading_the_input_dates_writes_nothing(db):
    _bank, child = expense(db, '2026-03-10')
    receipt(db, 'B-25', '2026-02-20', child)
    db.set_input_tax_date(child, '2026-01-10')
    before = dump(db.db_name)
    for year, month, kind in every_period(2026):
        db.get_ustva(year, month, kind)
    assert dump(db.db_name) == before


# ═══ build_ustva: die beiden Verschiebungen der Vorsteuer und der Hinweis ═════
def test_the_shifts_of_the_input_tax_and_the_hint_follow_the_source_and_the_dates_of_the_entries():
    """Von Hand, März 2026: (1) bezahlt und gezählt im März, (2) im Januar bezahlt (Quelle ``input_date``), im März gezählt – A, Hinweis; (3) im März bezahlt, im April gezählt – B;
    (4) Kind mit Bankbewegung am 31.3. und Satz vom 2.4. (Quelle ``other_date``), im April gezählt – weder A noch B. Kz 66 = 19,00 + 9,50 = 28,50 €; die EÜR hat (1) und (3):
    Umsatzsteuer 0, Vorsteuer −19,00 − 3,80 = −22,80 €. Abweichung: −28,50 + A 9,50 − B 3,80 − (−22,80) = 0."""
    items = [entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=1, parent_date='2026-03-10', input_date='2026-03-10', input_origin='own'),
             entry('purpose_first', 6815, 1800, '-59.50', '-9.50', 0.19, booking_id=2, source='input_date', parent_date='2026-01-10', entry_date='2026-01-10',
                   input_date='2026-03-12', input_origin='document'),
             entry('purpose_first', 6815, 1800, '-23.80', '-3.80', 0.19, booking_id=3, parent_date='2026-03-20', input_date='2026-04-02', input_origin='document'),
             entry('purpose_first', 6815, 1800, '-11.90', '-1.90', 0.19, booking_id=4, source='other_date', parent_date='2026-03-31', entry_date='2026-04-02',
                   input_date='2026-04-02', input_origin='own')]
    report = build_ustva(2026, 3, 'monat', items, {}, 0, -minor('22.80'), (0, 0))
    assert report.input_tax.tax == minor('28.50') and [(group.key, group.count, group.tax) for group in report.unassigned] == [('input_other_period', 2, -minor('5.70'))]
    assert (report.input_shift_in, report.input_shift_out) == (minor('9.50'), minor('3.80'))                # 4 ist Quelle other_date und steht in keinem von beiden
    assert (report.recon_page, report.recon_euer, report.recon_difference) == (-minor('28.50'), -minor('22.80'), 0)
    assert (report.input_hint_count, report.input_hint_tax) == (1, minor('9.50'))                          # nur 2: gezählt, nicht gesetzt, bezahlt in einem anderen Zeitraum
    check_invariants(report)


def test_the_hint_counts_what_counts_here_without_a_set_date_and_paid_elsewhere_and_nothing_else():
    paid_elsewhere = dict(parent_date='2026-02-10')
    items = [
        entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=1, **paid_elsewhere, input_date='2026-03-02', input_origin='own'),            # gezählt, nicht gesetzt: ja
        entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=2, **paid_elsewhere, input_date='2026-03-02', input_origin='document'),       # ja
        entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=3, **paid_elsewhere, input_date='2026-03-02', input_origin='set'),            # gesetzt: nein
        entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=4, parent_date='2026-03-02', input_date='2026-03-02', input_origin='own'),   # hier bezahlt: nein
        entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=5, **paid_elsewhere, input_date='2026-04-02', input_origin='document'),       # anderswo gezählt: nein
        entry('purpose_first', 6815, 1800, '-120.00', '-20.00', 0.2, booking_id=6, **paid_elsewhere, input_date='2026-03-02', input_origin='document'),        # ein Grund der Vorsteuer: ja
        entry('purpose_first', 6815, 1800, '-58.00', '-8.00', booking_id=7, **paid_elsewhere, input_date='2026-03-02', input_origin='own'),                    # ja
        entry('purpose_first', 6815, 1800, '-119.00', '-7.00', 0.19, booking_id=8, **paid_elsewhere, input_date='2026-03-02', input_origin='own'),            # ja
        entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=9, source='standalone', **paid_elsewhere, input_date='2026-03-02', input_origin='own'),   # no_bank: nein
        entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19, booking_id=10, parent_date='2026-02-10', input_date='2026-03-02', input_origin='own'),     # Erlös: nein
        entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=11, parent_date='', input_date='2026-03-02', input_origin='document'),        # Zahlung ohne Datum: ja
        entry('purpose_first', 6815, 1800, '23.80', '3.80', 0.19, booking_id=12, **paid_elsewhere, input_date='2026-03-02', input_origin='document'),         # Erstattung: ja, negativ
    ]
    report = build_ustva(2026, 3, 'monat', items, {}, 0, 0, (0, 0))
    assert (report.input_hint_count, report.input_hint_tax) == (7, minor('88.20'))                         # 19,00 + 19,00 + 20,00 + 8,00 + 7,00 + 19,00 − 3,80
    assert build_ustva(2026, 3, 'monat', [], {}, 0, 0, (0, 0)).input_hint_count == 0
    check_invariants(report)


@pytest.mark.parametrize('euer_input, expected', [(-minor('3.80'), 0), (-minor('1.00'), -minor('2.80')), (0.5, None)])
def test_the_reconciliation_difference_is_the_page_plus_a_minus_b_minus_the_euer(euer_input, expected):
    """Kz 66 = 9,50 € (Quelle ``input_date``, A = 9,50 €), 3,80 € stehen unter ``input_other_period`` (die EÜR liest sie, B = 3,80 €): Seite −9,50 €, dazu 9,50 − 3,80, gegen die EÜR
    −3,80 € ergibt 0; gegen −1,00 € ergibt es −2,80 €; liefert die EÜR keine ganze Zahl, bleibt die Abweichung offen."""
    items = [entry('purpose_first', 6815, 1800, '-59.50', '-9.50', 0.19, source='input_date', parent_date='2026-01-10', entry_date='2026-01-10', input_date='2026-03-12',
                   input_origin='document'),
             entry('purpose_first', 6815, 1800, '-23.80', '-3.80', 0.19, parent_date='2026-03-20', input_date='2026-04-02', input_origin='document')]
    report = build_ustva(2026, 3, 'monat', items, {}, 0, euer_input, (0, 0))
    assert (report.input_shift_in, report.input_shift_out, report.recon_page) == (minor('9.50'), minor('3.80'), -minor('9.50')) and report.recon_difference == expected
    check_invariants(report)


def test_value_b_counts_only_what_would_be_in_kz_66_without_the_date_rule_and_value_a_only_what_is_in_it():
    """B (die EÜR liest den Satz hier, er zählt anderswo): nur, wenn er ohne die Regel des Vorsteuer-Datums in Kz 66 stünde – 19, 16, 7 und 5 %; ein Satz zu einem anderen Satz, ohne Satz oder mit einer
    Steuer, die nicht zum Satz passt, ist weder in A noch in B (er steht in Kz 66 nirgends, die EÜR hat ihn hier: Abweichung). A (Kz 66 hier, die EÜR liest den Satz hier nicht): nur Sätze, die
    tatsächlich in Kz 66 stehen – nicht ein Satz unter einem Grund der Vorsteuer."""
    elsewhere = dict(parent_date='2026-03-10', input_date='2026-04-20', input_origin='set')
    items = [entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=1, **elsewhere),                                               # B: 19,00
             entry('purpose_first', 6815, 1800, '-116.00', '-16.00', 0.16, booking_id=2, **elsewhere),                                               # B: 16,00
             entry('purpose_first', 6815, 1800, '-107.00', '-7.00', 0.07, booking_id=3, **elsewhere),                                                # B: 7,00
             entry('purpose_first', 6815, 1800, '-105.00', '-5.00', 0.05, booking_id=4, **elsewhere),                                                # B: 5,00
             entry('purpose_first', 6815, 1800, '23.80', '3.80', 0.19, booking_id=5, **elsewhere),                                                   # eine Erstattung: B −3,80
             entry('purpose_first', 6815, 1800, '-120.00', '-20.00', 0.2, booking_id=6, **elsewhere),                                                # ein anderer Satz: nicht in B
             entry('purpose_first', 6815, 1800, '-58.00', '-8.00', booking_id=7, **elsewhere),                                                       # ohne Satz: nicht in B
             entry('purpose_first', 6815, 1800, '-119.00', '-7.00', 0.19, booking_id=8, **elsewhere),                                                # Steuer passt nicht: nicht in B
             entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=9, source='other_date', **elsewhere)]                         # die EÜR liest ihn hier nicht: nicht in B
    report = build_ustva(2026, 3, 'monat', items, {}, 0, -minor('19.00') - minor('16.00') - minor('7.00') - minor('5.00') + minor('3.80') - minor('20.00') - minor('8.00')
                         - minor('7.00'), (0, 0))
    assert [(group.key, group.count) for group in report.unassigned] == [('input_other_period', 9)]
    assert (report.input_shift_in, report.input_shift_out) == (0, minor('19.00') + minor('16.00') + minor('7.00') + minor('5.00') - minor('3.80'))
    assert report.recon_difference == report.recon_page + report.input_shift_in - report.input_shift_out - report.recon_euer == minor('20.00') + minor('8.00') + minor('7.00')    # die drei Abweichungen
    check_invariants(report)
    here = dict(parent_date='2026-01-10', entry_date='2026-01-10', input_date='2026-03-12', input_origin='document')
    inside = [entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=1, source='input_date', **here),                                # in Kz 66: A 19,00
              entry('purpose_first', 6815, 1800, '-120.00', '-20.00', 0.2, booking_id=2, source='input_date', **here),                                # unter einem Grund: nicht in A
              entry('purpose_first', 6815, 1800, '-58.00', '-8.00', booking_id=3, source='input_date', **here),                                      # ebenso
              entry('purpose_first', 6815, 1800, '-119.00', '-19.00', 0.19, booking_id=4, source='other_date', **here)]                              # (a): in Kz 66, A 19,00
    report = build_ustva(2026, 3, 'monat', inside, {}, 0, 0, (0, 0))
    assert (report.input_shift_in, report.input_shift_out, kz_66(report)) == (2 * minor('19.00'), 0, 2 * minor('19.00'))
    assert sorted(group.key for group in report.unassigned) == ['input_other_rate', 'tax_without_rate']
    assert report.recon_difference == report.recon_page + report.input_shift_in - report.input_shift_out - report.recon_euer == 0                          # die EÜR liest diese Sätze hier nicht
    check_invariants(report)


# ═══ Eine kleine Welt mit allen Fällen der Tabelle ════════════════════════════
def input_date_world(db):
    """2026, 19 % Vorsteuer (gebucht −119,00 € mit −19,00 €, wo nichts anderes steht): jede Zeile der Tabelle in ``docs/regeln/auswertungen.md`` mindestens einmal; ``{Name: Satz-ID}``.
    Zahlung = Bankbewegung (bei der Kasse das Datum des Satzes), M = das Vorsteuer-Datum.

    * E1 bezahlt und gezählt im März. E2 bezahlt am 10.4., Beleg vom 20.3.: M im März. E3 Bankbewegung 29.5., Satz vom 2.6., gesetzt 28.5.: M im Mai.
    * E4 Bankbewegung 30.7., Satz vom 3.8., nichts gesetzt: M ist das Datum des Satzes (August). E5 bezahlt am 15.9., gesetzt 20.11.
    * E6 Kasse am 5.10. E7 Kasse am 20.10., gesetzt 1.12. E8 Kasse am 20.2., Beleg vom 25.1.
    * E9 eigenständig ohne Kasse am 12.3., gesetzt 10.2. – nie zusätzlich gelesen. E10 Erstattung (+23,80 €, +3,80 €) am 15.6., Beleg vom 10.5.
    * E11 bezahlt am 12.2., zwei Belege (5.1. und 20.1.): verschieden, es zählt das Datum des Satzes. E12 bezahlt am 14.2., Beleg vom 1.3.: nach der Zahlung, es zählt das Datum des Satzes.
    * E13 Anlage 520 (1.190,00 € mit 190,00 €) bezahlt am 10.11., Beleg vom 12.10. E14 „Aufwand an Verrechnung“ (1460) am 4.4., gesetzt 2.5. E15 Erlös am 20.3. mit einem Beleg
      vom 1.2. – Erlöse zählen mit der Zahlung."""
    ids = {}

    def book(name, bank_date, own=None, **fields):
        _bank, child = expense(db, bank_date, own=own, **fields)
        ids[name] = child
        return child

    book('E1', '2026-03-10')
    receipt(db, 'W-2', '2026-03-20', book('E2', '2026-04-10'))
    db.set_input_tax_date(book('E3', '2026-05-29', own='2026-06-02'), '2026-05-28')
    book('E4', '2026-07-30', own='2026-08-03')
    db.set_input_tax_date(book('E5', '2026-09-15'), '2026-11-20')
    ids['E6'] = cash_expense(db, '2026-10-05')
    ids['E7'] = cash_expense(db, '2026-10-20')
    db.set_input_tax_date(ids['E7'], '2026-12-01')
    ids['E8'] = cash_expense(db, '2026-02-20')
    receipt(db, 'W-8', '2026-01-25', ids['E8'])
    ids['E9'] = raw_entry(db, '2026-03-12', 6815, 1800, -minor('119.00'), form='purpose_first', rate=0.19, tax=-minor('19.00'))
    db.set_input_tax_date(ids['E9'], '2026-02-10')
    receipt(db, 'W-10', '2026-05-10', book('E10', '2026-06-15', gross='23.80', tax='3.80'))
    first = book('E11', '2026-02-12')
    receipt(db, 'W-11a', '2026-01-05', first)
    receipt(db, 'W-11b', '2026-01-20', first)
    receipt(db, 'W-12', '2026-03-01', book('E12', '2026-02-14'))
    receipt(db, 'W-13', '2026-10-12', book('E13', '2026-11-10', gross='-1190.00', tax='-190.00', number=520))
    ids['E14'] = cash_expense(db, '2026-04-04', counter=1460)
    db.set_input_tax_date(ids['E14'], '2026-05-02')
    _bank, ids['E15'] = bank_with_child(db, '2026-03-20', '119.00', '2026-03-20', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    receipt(db, 'W-15', '2026-02-01', ids['E15'])
    return ids


# Monat → (Kz 66, A, B, Hinweis: Zahl, Hinweis: Vorsteuer, Sätze unter input_other_period, gelesene Sätze) in Euro – von Hand aus den Fällen der Welt gerechnet
WORLD_MONTHS = {
    1: ('19.00', '19.00', '0', 1, '19.00', 0, 1),                  # E8 (Beleg vom 25.1., Kasse im Februar)
    2: ('38.00', '0', '19.00', 0, '0', 1, 3),                      # E11, E12 bleiben; E8 zählt im Januar
    3: ('38.00', '19.00', '0', 1, '19.00', 0, 4),                  # E1 und E2 (bezahlt im April); dazu E9 (ohne Kasse) und der Erlös E15
    4: ('0', '0', '38.00', 0, '0', 2, 2),                          # E2 und E14 sind hier bezahlt, zählen im März bzw. Mai
    5: ('34.20', '34.20', '0', 1, '-3.80', 0, 3),                  # E3 (gesetzt, Ergänzung (a)), E14 (gesetzt) und die Erstattung E10 (Beleg vom 10.5.): 19,00 + 19,00 − 3,80
    6: ('0', '0', '15.20', 0, '0', 2, 2),                          # E3 und E10 sind hier bezahlt, zählen im Mai
    7: ('0', '0', '0', 0, '0', 1, 1),                              # E4: nur die Bankbewegung (Ergänzung (a)), das Datum des Satzes liegt im August
    8: ('19.00', '0', '0', 1, '19.00', 0, 1),                      # E4 mit dem Datum des Satzes, bezahlt im Juli
    9: ('0', '0', '19.00', 0, '0', 1, 1),                          # E5 ist hier bezahlt, gesetzt auf November
    10: ('209.00', '190.00', '19.00', 1, '190.00', 1, 3),          # E6, E13 (Beleg vom 12.10., bezahlt im November); E7 zählt im Dezember
    11: ('19.00', '19.00', '190.00', 0, '0', 1, 2),                # E5 (gesetzt); E13 ist hier bezahlt
    12: ('19.00', '19.00', '0', 0, '0', 0, 1),                     # E7 (gesetzt)
}


def test_receipts_365_366_and_367_days_before_the_payment_count_the_input_tax_once_and_every_month_and_quarter_closes(db):
    """Drei Sätze zu 19 %, bezahlt am 10.3.2026, mit Belegen vom 10.3.2025 (365 Tage davor), 9.3.2025 (366) und 8.3.2025 (367): Die ersten beiden zählen im März 2025 (Kz 66, Ergänzung (e), A), der
    dritte nach seinem Datum im März 2026; in jedem Monat und jedem Quartal beider Jahre gehen die Invarianten auf, und die Zahl der gelesenen Sätze stimmt mit der eigenen SQL überein."""
    for number, day in enumerate(('2025-03-10', '2025-03-09', '2025-03-08')):
        _bank, child = expense(db, '2026-03-10')
        receipt(db, f'R-5{number}', day, child)
    totals = {2025: 0, 2026: 0}
    for year in (2025, 2026):
        for year_, month, kind in every_period(year):
            report = db.get_ustva(year_, month, kind)
            check_invariants(report, (year_, month, kind))
            assert report.recon_difference == 0 and report.read_count == counted_by_sql(db, report), (year_, month, kind)
            if kind == 'monat':
                totals[year] += kz_66(report)
    assert totals == {2025: 2 * minor('19.00'), 2026: minor('19.00')}
    assert (db.get_ustva(2025, 3, 'monat').input_shift_in, db.get_ustva(2026, 3, 'monat').input_shift_out) == (2 * minor('19.00'), 2 * minor('19.00'))


def test_the_small_world_with_every_case_of_the_table_counts_each_input_tax_once_over_the_year_and_every_month_closes(db):
    """Jede Zeile der Tabelle: Pro Monat stimmen Kz 66, A, B, der Hinweis, die Sätze unter ``input_other_period`` und die Zahl der gelesenen Sätze mit der Handrechnung überein (und
    mit der eigenen SQL der Gegenzählung); die Abstimmung geht in jedem Monat auf; über das Jahr steht jeder der dreizehn Sätze mit Vorsteuer genau einmal in Kz 66 (395,20 €), und A
    und B heben sich auf (je 300,20 €)."""
    input_date_world(db)
    totals = {'kz66': 0, 'lines': 0, 'a': 0, 'b': 0}
    for month, (kz, shift_in, shift_out, hint_count, hint_tax, moved, read) in WORLD_MONTHS.items():
        report = db.get_ustva(2026, month, 'monat')
        found = (kz_66(report), report.input_shift_in, report.input_shift_out, report.input_hint_count, report.input_hint_tax,
                 sum(group.count for group in report.unassigned if group.key == INPUT_OTHER_PERIOD), report.read_count)
        assert found == (minor(kz), minor(shift_in), minor(shift_out), hint_count, minor(hint_tax), moved, read), month
        check_invariants(report, month)
        assert report.recon_difference == 0 and report.read_count == counted_by_sql(db, report), month
        totals['kz66'] += kz_66(report)
        totals['lines'] += sum(line.count for line in report.input_tax.accounts)
        totals['a'] += report.input_shift_in
        totals['b'] += report.input_shift_out
    assert totals == {'kz66': minor('395.20'), 'lines': 13, 'a': minor('300.20'), 'b': minor('300.20')}
    assert {group.key for group in db.get_ustva(2026, 3, 'monat').unassigned} == {'no_bank'}               # E9: nie nach seinem Vorsteuer-Datum


def test_the_same_world_over_the_quarters_closes_too_and_counts_each_input_tax_once(db):
    input_date_world(db)
    total, lines = 0, 0
    for year, month, kind in every_period(2026)[12:]:
        report = db.get_ustva(year, month, kind)
        check_invariants(report, (month, kind))
        assert report.recon_difference == 0 and report.read_count == counted_by_sql(db, report), (month, kind)
        total += kz_66(report)
        lines += sum(line.count for line in report.input_tax.accounts)
    assert (total, lines) == (minor('395.20'), 13)
    assert (kz_66(db.get_ustva(2026, 3, 'quartal')), db.get_ustva(2026, 3, 'quartal').input_shift_in) == (minor('19.00') * 5, minor('19.00'))       # E1, E2, E8, E11, E12; A: E2


def test_the_world_reads_each_entry_for_its_input_date_only_in_the_period_it_counts_in(db):
    ids = input_date_world(db)
    seen = {}
    for month in range(1, 13):
        connection = db._get_connection()
        try:
            read = db._ustva_read(connection.cursor(), *ustva_period(2026, month, 'monat'))
        finally:
            connection.close()
        for item in read.entries:
            if item.source == SOURCE_INPUT_DATE:
                seen.setdefault(item.booking_id, []).append(month)
    by_name = {booking: name for name, booking in ids.items()}
    assert {by_name[booking]: months for booking, months in seen.items()} == {'E8': [1], 'E2': [3], 'E10': [5], 'E14': [5], 'E13': [10], 'E5': [11], 'E7': [12]}


@pytest.mark.parametrize('name', WORLD_NAMES)
def test_the_susa_the_random_and_the_demo_world_read_no_entry_additionally_and_shift_no_input_tax(worlds, name):
    """In den Beständen ohne gesetzte Daten und mit Belegen vom Tag der Zahlung (SuSa-Welt, Zufall, Demo) bringt das Vorsteuer-Datum nichts in einen anderen Zeitraum: kein Satz wird
    zusätzlich gelesen, ``input_other_period`` bleibt leer, A und B sind 0."""
    db = worlds[name]
    for year in (2025, 2026) if name == 'demo' else (2026,):
        for year_, month, kind in every_period(year):
            report = db.get_ustva(year_, month, kind)
            where = (name, year_, month, kind)
            assert (report.input_shift_in, report.input_shift_out) == (0, 0), where
            assert INPUT_OTHER_PERIOD not in {group.key for group in report.unassigned}, where
            connection = db._get_connection()
            try:
                read = db._ustva_read(connection.cursor(), report.date_from, report.date_to)
            finally:
                connection.close()
            assert SOURCE_INPUT_DATE not in {item.source for item in read.entries} and not input_date_entries_by_sql(db, (report.date_from, report.date_to)), where
            assert read.set_dates == {} and len(read.entries) == report.read_count, where


# ═══ Jeder Grund unter „Nicht zugeordnet“ ═════════════════════════════════════
def reasons_world(db):
    """Ein Monat (März 2026) mit jedem Grund einmal oder mehrmals; ``(Zahl der Sätze insgesamt)``."""
    giro = account_id(db, 'Probe-Giro')
    mask(db, 'Probe-Giro', 4185, '50.00', '2026-03-02')                                           # account_4185, ohne Steuer
    mask(db, 'Probe-Giro', 4185, '119.00', '2026-03-02', '19', '19.00')                           # account_4185, zu 19 %
    mask(db, 'Probe-Giro', 4100, '30.00', '2026-03-03')                                           # zero_rate (4120 gibt es im Kontenrahmen nicht)
    mask(db, 'Probe-Giro', 4184, '40.00', '2026-03-03')                                           # zero_rate, Kleinunternehmer
    mask(db, 'Probe-Giro', 4400, '116.00', '2026-03-04', '16', '16.00')                           # other_rate
    mask(db, 'Probe-Giro', 6815, '-120.00', '2026-03-07', '20', '-20.00')                         # input_other_rate
    mask(db, 'Probe-Giro', 1406, '-19.00', '2026-03-09')                                          # tax_account: direkt auf dem Vorsteuerkonto, ohne Steuerbetrag
    bank = raw_bank(db, '2026-03-05', giro, minor('-58.00'))
    raw_entry(db, '2026-03-05', 6815, 1800, minor('-58.00'), form='purpose_first', parent=bank, tax=minor('-8.00'))        # tax_without_rate
    bank = raw_bank(db, '2026-03-06', giro, minor('119.00'))
    raw_entry(db, '2026-03-06', 4400, 1800, minor('119.00'), form='purpose_first', parent=bank, rate=0.19, tax=0)           # rate_tax_mismatch
    mask(db, 'Probe-Giro', 2100, '-119.00', '2026-03-08', '19', '-19.00')                         # private_tax
    raw_entry(db, '2026-03-09', 2100, 4645, minor('119.00'), form='transfer', rate=0.19, tax=minor('19.00'))               # private_transfer, eigenständig
    bank = raw_bank(db, '2026-03-09', giro, 0)
    raw_entry(db, '2026-03-09', 4645, 2100, minor('-119.00'), form='transfer', parent=bank, rate=0.19, tax=minor('-19.00'))  # private_transfer, als Kind
    raw_entry(db, '2026-03-10', 4400, 1800, minor('119.00'), form='purpose_first', rate=0.19, tax=minor('19.00'))          # no_bank
    raw_bank(db, '2026-03-11', giro, minor('77.00'))                                              # Bankbewegung ohne Satz
    bank = raw_bank(db, '2026-03-12', giro, minor('1.00'))
    raw_entry(db, '2026-03-12', 4400, 1800, 'x', form='purpose_first', parent=bank, rate=0.19, tax=minor('0.19'))           # unreadable, von der EÜR gelesen
    raw_entry(db, '2026-03-12', 4400, 1800, 'x', form='purpose_first')                                                       # unreadable, eigenständig
    bank = raw_bank(db, '2026-03-13', giro, minor('119.00'))
    raw_entry(db, '2026-03-13', 4405, 1800, minor('119.00'), form='purpose_first', parent=bank, rate=0.19, tax=minor('19.00'))  # waiting
    bank = raw_bank(db, '2026-03-14', giro, minor('10.00'))
    raw_entry(db, '2026-03-14', None, 1800, minor('10.00'), form='purpose_first', parent=bank)                               # no_account
    bank = raw_bank(db, '2026-03-15', giro, minor('100.00'))
    raw_entry(db, '2026-03-15', 3150, 1800, minor('105.00'), form='purpose_first', parent=bank, rate=0.19, tax=minor('5.00'))  # tax_other
    bank = raw_bank(db, '2026-03-16', giro, minor('10.00'))
    raw_entry(db, '2026-03-16', 3150, 3160, minor('10.00'), form='transfer', parent=bank, rate=0.19, tax=minor('1.00'))     # transfer_other
    bank = raw_bank(db, '2026-03-18', giro, minor('119.00'))
    raw_entry(db, '2026-03-18', 1800, 10000, minor('119.00'), form='liquid_first', parent=bank)
    raw_entry(db, '2026-03-18', 4400, 4400, minor('119.00'), form='transfer', parent=bank, rate=0.19, tax=minor('19.00'), status=PAYMENT_MARK)       # booked_before
    bank_with_child(db, '2026-03-31', '119.00', '2026-04-02', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))    # other_date
    _bank, child = bank_with_child(db, '2026-03-17', '-119.00', '2026-03-17', '-119.00', 6815, tax_rate=0.19, tax_amount=Decimal('-19.00'))
    assert db.set_input_tax_date(child, '2026-04-20')                                           # input_other_period: bezahlt im März, Vorsteuer-Datum im April


def test_every_reason_names_its_entries_with_count_net_and_tax(db):
    reasons_world(db)
    report = db.get_ustva(2026, 3, 'monat')
    check_invariants(report)
    euro = lambda text: str(from_minor(minor(text)))          # noqa: E731
    assert in_places(report)['groups'] == [
        ('zero_rate', 2, euro('70.00'), euro('0')), ('other_rate', 1, euro('100.00'), euro('16.00')), ('input_other_rate', 1, euro('-100.00'), euro('-20.00')),
        ('account_4185', 2, euro('150.00'), euro('19.00')), ('tax_without_rate', 1, euro('-50.00'), euro('-8.00')),
        ('rate_tax_mismatch', 1, euro('119.00'), euro('0')), ('private_tax', 1, euro('-100.00'), euro('-19.00')),
        ('other_date', 1, euro('100.00'), euro('19.00')), ('input_other_period', 1, euro('-100.00'), euro('-19.00')),
        ('private_transfer', 2, euro('0.00'), euro('0.00')), ('no_bank', 1, euro('100.00'), euro('19.00')), ('booked_before', 1, euro('100.00'), euro('19.00')),
        ('transfer_other', 1, euro('9.00'), euro('1.00')), ('tax_other', 1, euro('100.00'), euro('5.00')), ('tax_account', 1, euro('-19.00'), euro('0')),
        ('waiting', 1, euro('100.00'), euro('19.00')), ('no_account', 1, euro('10.00'), euro('0')), ('unreadable', 2, euro('0'), euro('0'))]
    assert report.has_small_business and (report.unbooked_count, report.unbooked_amount) == (1, minor('77.00'))
    assert (report.unbalanced_count, report.unbalanced_amount) == (2, minor('15.00'))               # 3150 mit 105,00 € unter 100,00 € und eine Umbuchung unter 10,00 €
    assert report.unassigned_net == sum(group.net for group in report.unassigned) and report.unassigned_tax == sum(group.tax for group in report.unassigned)
    assert report.figures[0].base == 0 and report.figures[1].base == 0 and report.input_tax.tax == 0
    assert report.unreadable_count == 2 and report.neutral_count == 1                              # neutral: „Bank an Debitoren“ neben ``booked_before``


def test_the_reasons_name_their_accounts_and_the_private_transfers_their_loss_side(db):
    reasons_world(db)
    groups = {group.key: group for group in db.get_ustva(2026, 3, 'monat').unassigned}
    assert [(line.number, line.count) for line in groups['zero_rate'].accounts] == [(4100, 1), (4184, 1)]
    assert [(line.number, line.count) for line in groups['private_transfer'].accounts] == [(4645, 2)]
    assert [line.number for line in groups['private_tax'].accounts] == [2100] and [line.number for line in groups['waiting'].accounts] == [4405]
    assert [line.number for line in groups['no_account'].accounts] == [None] and [line.number for line in groups['tax_other'].accounts] == [3150]
    assert [line.number for line in groups['transfer_other'].accounts] == [3160] and [line.number for line in groups['no_bank'].accounts] == [4400]
    assert [line.number for line in groups['input_other_rate'].accounts] == [6815] and [line.number for line in groups['tax_account'].accounts] == [1406]
    assert [(line.number, line.count) for line in groups['input_other_period'].accounts] == [(6815, 1)]


def test_a_sale_of_an_asset_on_6885_counts_in_81_and_the_reconciliation_still_adds_up(db):
    """6885 („Erlöse aus Verkäufen … bei Buchverlust“, 19 %) zählt wie im Export für das Steuerbüro als Umsatz (Kz 81). Die EÜR führt dieselbe Steuer als Vorsteuer (+19,00 €
    auf 1406, nicht auf 3806): Die Einordnung weicht ab, die Summe nicht – die Abstimmung zeigt 0,00 €."""
    mask(db, 'Probe-Giro', 6885, '119.00', '2026-03-10', '19', '19.00')
    report = db.get_ustva(2026, 3, 'monat')
    assert [(line.number, line.base, line.tax) for line in report.figures[0].accounts] == [(6885, minor('100.00'), minor('19.00'))] and report.input_tax.tax == 0
    connection = db._get_connection()
    try:
        cursor = connection.cursor()
        totals = db._euer_totals(cursor, db._euer_entries(cursor, '2026-03-01', '2026-03-31'))
    finally:
        connection.close()
    assert (totals.vat_minor, totals.input_tax_minor) == (0, minor('19.00'))
    assert (report.recon_page, report.recon_euer, report.recon_difference) == (minor('19.00'), minor('19.00'), 0)


# ── Umbuchungen zwischen Anlage- und Erfolgskonto mit Steuer: Die EÜR liest die eigenständigen ohne Steuer, die Voranmeldung nennt sie ──
ASSET_TRANSFERS = [                                                                 # Konto, Gegenkonto, Betrag, Steuer, Satz; das Konto unter dem Grund und das Netto
    pytest.param(520, 4845, '11900.00', '1900.00', 0.19, 4845, '10000.00', id='inzahlunggabe'),
    pytest.param(4845, 520, '-11900.00', '-1900.00', 0.19, 520, '-10000.00', id='inzahlunggabe-erloeskonto-vorne'),
    pytest.param(520, 6885, '11900.00', '1900.00', 0.19, 6885, '10000.00', id='inzahlunggabe-bei-buchverlust'),
    pytest.param(520, 4300, '107.00', '7.00', 0.07, 4300, '100.00', id='zu-7-prozent'),
    pytest.param(520, 4845, '11900.00', '1900.00', None, 4845, '10000.00', id='steuer-ohne-satz'),
    pytest.param(6220, 520, '119.00', '19.00', 0.19, 520, '100.00', id='abschreibung-mit-steuer')]


def unassigned_of(report):
    """Die Gründe eines Berichts mit ihren Konten: ``[(Grund, Netto, Steuer, [Kontonummern])]``."""
    return [(group.key, group.net, group.tax, [line.number for line in group.accounts]) for group in report.unassigned]


@pytest.mark.parametrize('under_a_bank_movement', [False, True], ids=['eigenständig', 'unter-einer-bankbewegung'])
@pytest.mark.parametrize('number, counter, amount, tax, rate, account, net', ASSET_TRANSFERS)
def test_a_transfer_between_an_asset_and_a_result_account_with_tax_is_named_wherever_it_stands(db, number, counter, amount, tax, rate, account, net, under_a_bank_movement):
    """Eine Umbuchung zwischen Anlage- und Erfolgskonto mit Steuer – eine Inzahlunggabe „0520 an 4845“ – steht unter „Nicht zugeordnet“, mit Konto, Netto und Steuer, wie
    gebucht: in keiner Kennzahl und nie bei ``neutral``. Die EÜR kennt die Steuer einer eigenständigen nicht (Sektion 3): Dort geht die Abstimmung auf; unter einer Bankbewegung
    liest sie die Steuer mit, und die Abstimmung zeigt sie."""
    parent = raw_bank(db, '2026-03-10', account_id(db, 'Probe-Giro'), 0) if under_a_bank_movement else None
    raw_entry(db, '2026-03-10', number, counter, minor(amount), form='transfer', parent=parent, rate=rate, tax=minor(tax))
    report = db.get_ustva(2026, 3, 'monat')
    check_invariants(report)
    assert unassigned_of(report) == [('transfer_other', minor(net), minor(tax), [account])]
    assert (report.vat_total, report.input_tax.tax, report.neutral_count, report.read_count, report.read_tax) == (0, 0, 0, 1, minor(tax))
    assert report.recon_difference == (-minor(tax) if under_a_bank_movement else 0)
    assert {entry.booking_id: (entry.amount, entry.tax, entry.rate) for entry in read_entries(db, *PERIOD)} == stored_values(db)


@pytest.mark.parametrize('number, counter, rate, tax', [(6220, 520, None, None), (4855, 520, None, None), (520, 4845, None, 0), (520, 4845, 0.19, 0)])
def test_a_transfer_between_an_asset_and_a_result_account_without_tax_stays_neutral(db, number, counter, rate, tax):
    """Die Abschreibung, der Restbuchwert beim Abgang und jede andere Umbuchung dieser Art ohne Steuerbetrag: kein Posten unter „Nicht zugeordnet“."""
    raw_entry(db, '2026-03-10', number, counter, minor('500.00'), form='transfer', rate=rate, tax=tax)
    report = db.get_ustva(2026, 3, 'monat')
    check_invariants(report)
    assert report.unassigned == () and (report.neutral_count, report.neutral_net) == (1, minor('500.00'))


def test_a_tax_that_cannot_be_read_at_a_transfer_between_an_asset_and_a_result_account_is_named(db):
    raw_entry(db, '2026-03-10', 520, 4845, minor('11900.00'), form='transfer', rate=0.19, tax='x')
    report = db.get_ustva(2026, 3, 'monat')
    check_invariants(report)
    assert unassigned_of(report) == [('unreadable', 0, 0, [None])] and report.recon_difference == 0


def planned_depreciation(db, booking_id, year=2026):
    """Eine Planzeile der AfA, die auf den Satz ``booking_id`` verweist (eine Anlage je Planzeile)."""
    asset = db.insert_asset(f'Gerät {booking_id}', '2026-01-10', 1800.0, 3, coa_id=coa(db, 520))
    raw(db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Booking_ID, Status, BookedAt) VALUES (?, ?, 1000000, 17000000, ?, 'posted', '2026-03-31')",
        asset, year, booking_id)


@pytest.mark.parametrize('account', ['Probe-Giro', 'Kasse'])
@pytest.mark.parametrize('set_date', [None, '2026-04-20'])
def test_a_depreciation_of_the_plan_without_a_counter_account_never_counts_as_input_tax(db, account, set_date):
    """Eine AfA alter Form (Aufwandskonto auf einem Bank- oder Kassenkonto, kein Gegenkonto) ist keine Zahlung. Trägt sie eine Steuer, steht sie unter „Nicht zugeordnet“ – nicht in Kz 66,
    nicht auf der Seite für das Vorsteuer-Datum, und ein gesetztes Datum bringt sie in keinen anderen Zeitraum."""
    booking = raw_entry(db, '2026-03-31', 6220, None, minor('-119.00'), rate=0.19, tax=minor('-19.00'), account=account_id(db, account))
    planned_depreciation(db, booking)
    if set_date:
        assert db.set_input_tax_date(booking, set_date)
    march, april = db.get_ustva(2026, 3, 'monat'), db.get_ustva(2026, 4, 'monat')
    for report in (march, april):
        check_invariants(report)
    assert unassigned_of(march) == [('transfer_other', minor('-100.00'), minor('-19.00'), [6220])] and march.recon_difference == 0
    assert april.read_count == 0 and march.input_hint_count == 0
    reviews = [db.get_input_tax_review(2026, month, 'monat', all_rows=True) for month in (3, 4)]
    assert [review.rows for review in reviews] == [(), ()]
    assert [[(row.booking_id, row.reason) for row in review.set_rows] for review in reviews] == [[(booking, 'not_input_tax')] if set_date else []] * 2   # sichtbar: Es wirkt nicht


def test_an_entry_of_the_plan_paid_from_the_cash_account_counts_as_the_payment_the_euer_reads(db):
    """Berührt ein Satz des AfA-Plans die Kasse („6220 an 1600“), liest die EÜR ihn als Kassensatz mit seiner Steuer – die Voranmeldung auch, nach dem Vorsteuer-Datum."""
    booking = raw_entry(db, '2026-03-31', 6220, 1600, minor('-119.00'), rate=0.19, tax=minor('-19.00'))
    planned_depreciation(db, booking)
    assert db.set_input_tax_date(booking, '2026-04-20')
    march, april = db.get_ustva(2026, 3, 'monat'), db.get_ustva(2026, 4, 'monat')
    assert unassigned_of(march) == [('input_other_period', minor('-100.00'), minor('-19.00'), [6220])] and april.input_tax.tax == minor('19.00')
    assert (march.recon_difference, april.recon_difference) == (0, 0) and db.get_input_tax_review(2026, 4, 'monat').set_rows == ()


def stored_values(db):
    """Betrag, Steuerbetrag und Steuersatz jedes Buchungssatzes, wie sie in ``Bookings`` stehen (eine leere Steuer ist 0)."""
    with closing(sqlite3.connect(db.db_name)) as con:
        return {row[0]: row[1:] for row in con.execute("SELECT ID, Amount, COALESCE(TaxAmount, 0), COALESCE(TaxRate, 0) FROM Bookings WHERE BookingType = 'entry'")}


def read_entries(db, first, last):
    """Die Sätze, die die Voranmeldung im Zeitraum liest (``Database._ustva_read``)."""
    with closing(db._get_connection()) as connection:
        return db._ustva_read(connection.cursor(), first, last).entries


@pytest.mark.parametrize('name', WORLD_NAMES)
def test_every_entry_is_read_with_the_amount_the_tax_and_the_rate_of_the_books(worlds, name):
    """Die Invarianten zählen, was gelesen ist. Hier steht dagegen, was gebucht ist: Jeder gelesene Satz trägt Betrag, Steuerbetrag und Steuersatz seiner Buchung – kein Leser lässt etwas
    davon weg."""
    stored = stored_values(worlds[name])
    entries = [entry for year in (2025, 2026) for entry in read_entries(worlds[name], f'{year}-01-01', f'{year}-12-31')]
    assert entries and [(entry.amount, entry.tax, entry.rate) for entry in entries] == [stored[entry.booking_id] for entry in entries]


FORMS = ('purpose_first', 'liquid_first', 'transfer', 'mirror_coa', 'mirror_counter', 'mirror_legacy', None)
NUMBERS = (None, 520, 1406, 1460, 1600, 1800, 1810, 2100, 3150, 3806, 4184, 4185, 4300, 4340, 4345, 4400, 4405, 4645, 4736, 4845, 4855, 6220, 6815, 6885, 10000)


def is_receivable(form, *numbers):
    """Die Forderung einer Rechnung: eine Umbuchung zwischen einem Debitor und einem Wartekonto (ohne Form gilt ein Satz mit zwei Konten, von denen keines ein Geldkonto ist, als eine)."""
    return form in ('transfer', None) and 10000 in numbers and any(number in WAITING for number in numbers)


@pytest.mark.parametrize('under_a_bank_movement', [False, True], ids=['eigenständig', 'unter-einer-bankbewegung'])
def test_no_entry_with_tax_disappears_whatever_its_accounts_and_its_form(db, under_a_bank_movement):
    """Jede Form mit jedem Kontenpaar und 19,00 € Steuer: Der Satz steht in einer Kennzahl oder unter einem Grund, mit seiner Steuer. Nur die eigenständige Forderung einer Rechnung liest die
    Seite nicht – die Steuer entsteht dort erst mit der Zahlung."""
    parent = raw_bank(db, '2026-03-10', account_id(db, 'Probe-Giro'), 0) if under_a_bank_movement else None
    ids = {number: coa(db, number) if number else None for number in NUMBERS}
    if ids[10000] is None:
        db.insert_chart_of_accounts(1, 10000, 'Debitoren', 'Test')
        ids[10000] = coa(db, 10000)
    assert all(ids[number] for number in NUMBERS if number)
    combinations = [(form, number, counter) for form in FORMS for number in NUMBERS for counter in NUMBERS]
    with closing(sqlite3.connect(db.db_name)) as con:
        first = con.execute('SELECT COALESCE(MAX(ID), 0) + 1 FROM Bookings').fetchone()[0]
        con.executemany("INSERT INTO Bookings (ID, DateBooking, COA_ID, CounterCOA_ID, Amount, TaxRate, TaxAmount, BookingType, ParentBooking_ID, EntryForm, Currency) "
                        "VALUES (?, '2026-03-10', ?, ?, 1190000, 0.19, 190000, 'entry', ?, ?, 'EUR')",
                        [(first + index, ids[number], ids[counter], parent, form) for index, (form, number, counter) in enumerate(combinations)])
        con.commit()
    by_id = {first + index: combination for index, combination in enumerate(combinations)}
    entries = read_entries(db, *PERIOD)
    missing = {by_id[booking_id] for booking_id in by_id.keys() - {entry.booking_id for entry in entries}}
    assert missing == (set() if under_a_bank_movement else {combination for combination in combinations if is_receivable(*combination)})
    placed = {by_id[entry.booking_id]: assign(entry, *PERIOD) for entry in entries}
    assert not [combination for combination, place in placed.items() if place.target == NEUTRAL or abs(place.tax) != minor('19.00')]
    check_invariants(db.get_ustva(2026, 3, 'monat'))


@pytest.mark.parametrize('form', FORMS)
def test_no_tax_of_an_entry_of_the_depreciation_plan_disappears_or_counts_as_input_tax(db, form):
    """Dasselbe für die Sätze, auf die eine Planzeile der AfA verweist – die liest die EÜR in jeder Form ohne Steuer. Nur wer ein Kassenkonto oder 1460 berührt, ist auch für die EÜR eine Zahlung."""
    combinations = [(6220, None), (None, 6220), (6220, 520), (520, 6220), (6220, 3150), (6220, 1800), (1800, 6220), (None, None), (4405, 4400), (4400, 4405), (2100, 4645)]
    booked = {}
    for number, counter in combinations:
        booking = raw_entry(db, '2026-03-10', number, counter, minor('119.00'), form=form, rate=0.19, tax=minor('19.00'))
        planned_depreciation(db, booking)
        booked[booking] = (number, counter)
    entries = read_entries(db, *PERIOD)
    assert {entry.booking_id for entry in entries} == set(booked) and all(entry.tax == minor('19.00') for entry in entries)
    places = {booked[entry.booking_id]: assign(entry, *PERIOD).target for entry in entries}
    assert not {NEUTRAL, KZ_66, KZ_81, KZ_86, INPUT_OTHER_PERIOD, *INPUT_REASONS} & set(places.values()), places
    report = db.get_ustva(2026, 3, 'monat')
    check_invariants(report)
    assert report.recon_difference == 0


def test_the_private_share_of_a_payment_counts_in_81_and_the_reconciliation_adds_up(db):
    """Der Privatanteil einer bezahlten Rechnung als Umbuchung „2100 an 4645“ mit 19 % unter der Bankbewegung: Die EÜR führt seine Steuer als Umsatzsteuer, die Seite
    zählt ihn in Kennzahl 81 – nichts steht unter „Nicht zugeordnet“, die Abstimmung zeigt 0,00 €."""
    bank = raw_bank(db, '2026-03-10', account_id(db, 'Probe-Giro'), minor('-119.00'))
    raw_entry(db, '2026-03-10', 6815, 1800, minor('-119.00'), form='purpose_first', parent=bank, rate=0.19, tax=minor('-19.00'))
    raw_entry(db, '2026-03-10', 2100, 4645, minor('23.80'), form='transfer', parent=bank, rate=0.19, tax=minor('3.80'))
    report = db.get_ustva(2026, 3, 'monat')
    check_invariants(report)
    assert [(line.number, line.count, line.base, line.tax) for line in report.figures[0].accounts] == [(4645, 1, minor('20.00'), minor('3.80'))]
    assert (report.figures[1].base, report.input_tax.base, report.input_tax.tax, report.unassigned) == (0, minor('100.00'), minor('19.00'), ())
    assert (report.recon_page, report.recon_euer, report.recon_difference) == (minor('-15.20'), minor('-15.20'), 0)
    assert report.prepayment == minor('-15.20')


def test_a_private_share_without_a_bank_movement_or_in_the_other_direction_stays_a_reason(db):
    """Dieselbe Umbuchung ohne Bankbewegung und ohne Kasse liest die EÜR nicht, und die Steuer von „Erlöskonto an Privat“ führt sie nicht als Umsatzsteuer: Beide bleiben unter
    „Nicht zugeordnet“ – die Seite zählt nur, was auch die EÜR als Umsatzsteuer führt."""
    raw_entry(db, '2026-03-09', 2100, 4645, minor('119.00'), form='transfer', rate=0.19, tax=minor('19.00'))
    bank = raw_bank(db, '2026-03-09', account_id(db, 'Probe-Giro'), 0)
    raw_entry(db, '2026-03-09', 4645, 2100, minor('119.00'), form='transfer', parent=bank, rate=0.19, tax=minor('19.00'))
    report = db.get_ustva(2026, 3, 'monat')
    check_invariants(report)
    assert groups_of(report) == {'private_transfer': (2, minor('200.00'), minor('38.00'))}
    assert (report.figures[0].accounts, report.figures[1].accounts, report.vat_total) == ((), (), 0)


def test_the_tax_of_a_group_in_the_euer_but_not_in_a_figure_shows_up_as_the_difference(db):
    """Die Steuer eines Erlöses zu 16 %: Die EÜR rechnet sie in die Umsatzsteuer, die Seite zu „Erlöse zu einem anderen Steuersatz“ – die Abstimmung zeigt sie."""
    mask(db, 'Probe-Giro', 4400, '119.00', '2026-03-10', '19', '19.00')
    mask(db, 'Probe-Giro', 4400, '116.00', '2026-03-11', '16', '16.00')
    report = db.get_ustva(2026, 3, 'monat')
    assert (report.recon_page, report.recon_euer, report.recon_difference) == (minor('19.00'), minor('35.00'), -minor('16.00'))
    assert report.recon_difference == -report.unassigned_tax


def test_an_unbooked_movement_of_0_00_is_not_counted_and_a_covered_transfer_neither(db):
    giro, zweit = account_id(db, 'Probe-Giro'), account_id(db, 'Probe-Zweit')
    raw_bank(db, '2026-03-02', giro, 0)
    mask(db, 'Probe-Giro', 1810, '-500.00', '2026-03-03')                                           # ein Übertrag mit Spiegel auf beiden Bewegungen
    mask(db, 'Probe-Zweit', 1800, '500.00', '2026-03-03')
    mask(db, 'Probe-Giro', 1810, '-300.00', '2026-03-04')                                           # ein Übertrag mit satzloser Gegenseite
    raw_bank(db, '2026-03-04', zweit, minor('300.00'))
    report = db.get_ustva(2026, 3, 'monat')
    assert (report.unbooked_count, report.unbooked_amount) == (0, 0) and report.unassigned == ()      # die satzlose Gegenseite ist gedeckt, die Bewegung über 0,00 € zählt nicht
    raw_bank(db, '2026-03-05', giro, minor('-12.50'))
    report = db.get_ustva(2026, 3, 'monat')
    assert (report.unbooked_count, report.unbooked_amount) == (1, minor('-12.50'))


def test_a_nonreadable_amount_is_a_reason_and_never_an_exception(db):
    """Text als Betrag (per SQL-Konsole schreibbar): unter einer Bankbewegung – dort bräche die EÜR selbst ab – und eigenständig; ebenso Text als Steuerbetrag, ein
    Bruchteil und Text als Steuersatz. Die Seite nennt den Satz, die Gegenrechnung lässt ihn aus."""
    giro = account_id(db, 'Probe-Giro')
    bank = raw_bank(db, '2026-03-12', giro, minor('1.00'))
    raw_entry(db, '2026-03-12', 4400, None, 'x', form='purpose_first', parent=bank)
    raw_entry(db, '2026-03-13', 4400, None, 'x', form='purpose_first')
    raw_entry(db, '2026-03-14', 4400, 1800, minor('119.00'), form='purpose_first', parent=raw_bank(db, '2026-03-14', giro, 1), tax='y', rate=0.19)
    raw_entry(db, '2026-03-15', 4400, 1800, 1190000.5, form='purpose_first', parent=raw_bank(db, '2026-03-15', giro, 1), rate=0.19, tax=190000)
    raw_entry(db, '2026-03-16', 4400, 1800, minor('119.00'), form='purpose_first', parent=raw_bank(db, '2026-03-16', giro, 1), tax=minor('19.00'), rate='x')
    with pytest.raises(TypeError):
        db.get_euer_data('2026-03-01', '2026-03-31')                              # die EÜR selbst bricht ab – die Voranmeldung nicht
    report = db.get_ustva(2026, 3, 'monat')
    groups = {group.key: group for group in report.unassigned}
    assert groups['unreadable'].count == 4 and (groups['unreadable'].net, groups['unreadable'].tax) == (0, 0) and report.unreadable_count == 4
    assert groups['tax_without_rate'].count == 1 and report.read_count == 5                                 # der Satz mit Text als Steuersatz: ein Steuersatz, der keiner ist
    assert (report.recon_page, report.recon_euer, report.recon_difference) == (0, minor('19.00'), -minor('19.00'))     # der Bruchteil: die EÜR schneidet ihn ab und zählt ihn, die Seite nennt ihn nur
    check_invariants(report)


def test_an_entry_with_a_nonreadable_amount_stays_out_of_the_euer_comparison_only(db):
    """Die Gegenrechnung mit der EÜR lässt einen Satz aus, den die EÜR gar nicht summieren kann; ein lesbarer daneben steht in beiden."""
    giro = account_id(db, 'Probe-Giro')
    mask(db, 'Probe-Giro', 4400, '119.00', '2026-03-10', '19', '19.00')
    raw_entry(db, '2026-03-12', 4400, None, 'x', form='purpose_first', parent=raw_bank(db, '2026-03-12', giro, minor('1.00')))
    report = db.get_ustva(2026, 3, 'monat')
    assert (report.figures[0].tax, report.recon_euer, report.recon_difference, report.unreadable_count) == (minor('19.00'), minor('19.00'), 0, 1)


# ═══ Steuerkonten, Vorsteuer zu anderen Sätzen, die Höhe der Steuer ═══════════
def groups_of(report):
    """Die Gründe unter „Nicht zugeordnet“ als ``{Grund: (Anzahl, Netto, Steuer)}``, Beträge in Minor Units."""
    return {group.key: (group.count, group.net, group.tax) for group in report.unassigned}


def test_a_payment_directly_on_a_tax_account_is_a_reason_even_without_a_tax_amount(db):
    """Die Maske direkt auf 1406 (Vorsteuer) und auf 3806 (Umsatzsteuer): kein Steuerbetrag, aber ein Betrag – das ist kein neutraler Satz, sondern steht mit dem Betrag
    unter „Satz direkt auf einem Steuerkonto“; in keiner Kennzahl."""
    mask(db, 'Probe-Giro', 1406, '-19.00', '2026-03-10')
    mask(db, 'Probe-Giro', 3806, '7.00', '2026-03-11')
    report = db.get_ustva(2026, 3, 'monat')
    assert groups_of(report) == {'tax_account': (2, minor('-12.00'), 0)} and report.neutral_count == 0
    assert [(line.number, line.count, line.base, line.tax) for line in report.unassigned[0].accounts] == [
        (1406, 1, minor('-19.00'), 0), (3806, 1, minor('7.00'), 0)]
    assert report.figures[0].base == 0 and report.figures[1].base == 0 and report.input_tax.tax == 0 and report.read_count == 2
    check_invariants(report)


def test_a_split_with_an_expense_and_a_booking_on_the_input_tax_account_names_the_booking_on_the_account(db):
    """Split 6815 −100,00 € (Aufwand ohne Steuerbetrag, neutral) und 1406 −19,00 € unter einer Bankbewegung über −119,00 €: Der Anteil auf dem Steuerkonto steht unter
    „Nicht zugeordnet“, die Bewegung geht auf."""
    giro = account_id(db, 'Probe-Giro')
    bank = raw_bank(db, '2026-03-10', giro, minor('-119.00'))
    raw_entry(db, '2026-03-10', 6815, 1800, minor('-100.00'), form='purpose_first', parent=bank)
    raw_entry(db, '2026-03-10', 1406, 1800, minor('-19.00'), form='purpose_first', parent=bank)
    report = db.get_ustva(2026, 3, 'monat')
    assert groups_of(report) == {'tax_account': (1, minor('-19.00'), 0)} and report.neutral_count == 1 and report.read_count == 2
    assert [line.number for line in report.unassigned[0].accounts] == [1406]
    assert (report.unbalanced_count, report.unbooked_count) == (0, 0) and report.input_tax.tax == 0
    check_invariants(report)


@pytest.mark.parametrize('number', [3820, 3830, 3841, 3800])
def test_a_payment_on_a_tax_settlement_account_is_no_payment_on_a_tax_account(db, number):
    """Zahllast- und Finanzamtskonten (3820 ff.) gehören nicht zu den Steuerkonten der Liste: Eine Zahlung ans Finanzamt ohne Steuerbetrag bleibt neutral."""
    mask(db, 'Probe-Giro', number, '-500.00', '2026-03-10')
    report = db.get_ustva(2026, 3, 'monat')
    assert report.unassigned == () and (report.read_count, report.neutral_count) == (1, 1)
    check_invariants(report)


def test_input_tax_at_another_rate_is_a_reason_and_never_kz_66(db):
    """20 % und 5,5 % Vorsteuer stehen mit ihrem Betrag unter „Vorsteuer zu einem anderen Steuersatz“ (mit dem Vorzeichen, wie gebucht); Kz 66 bleibt leer, die
    Abstimmung zeigt die Steuer als Abweichung (die EÜR führt sie auf der Vorsteuer)."""
    mask(db, 'Probe-Giro', 6815, '-120.00', '2026-03-05', '20', '-20.00')
    mask(db, 'Probe-Giro', 6850, '-105.50', '2026-03-06', '5.5', '-5.50')
    mask(db, 'Probe-Giro', 6815, '-119.00', '2026-03-07', '19', '-19.00')
    report = db.get_ustva(2026, 3, 'monat')
    assert groups_of(report) == {'input_other_rate': (2, minor('-200.00'), minor('-25.50'))}
    assert (report.input_tax.base, report.input_tax.tax) == (minor('100.00'), minor('19.00')) and report.prepayment == -minor('19.00')
    assert [(line.number, line.base, line.tax) for line in report.unassigned[0].accounts] == [(6815, minor('-100.00'), minor('-20.00')), (6850, minor('-100.00'), minor('-5.50'))]
    assert report.recon_euer == -minor('44.50') and report.recon_difference == minor('25.50') == -report.unassigned_tax
    check_invariants(report)


def test_the_tax_of_an_entry_that_does_not_fit_its_rate_is_a_reason_for_revenue_and_input_tax(db):
    """4400 zu 19 % mit 7,00 € Steuer und ein Satz, dessen Betrag die Steuer ist: Die Seite zählt sie nicht in 81, die Vorsteuer entsprechend nicht in 66."""
    mask(db, 'Probe-Giro', 4400, '119.00', '2026-03-10', '19', '7.00')
    mask(db, 'Probe-Giro', 4400, '19.00', '2026-03-11', '19', '19.00')
    mask(db, 'Probe-Giro', 6815, '-119.00', '2026-03-12', '19', '-7.00')
    mask(db, 'Probe-Giro', 4400, '119.00', '2026-03-13', '19', '19.00')
    report = db.get_ustva(2026, 3, 'monat')
    assert groups_of(report) == {'rate_tax_mismatch': (3, 0, minor('19.00'))}                          # Netto 112,00 + 0,00 − 112,00, Steuer 7,00 + 19,00 − 7,00
    assert [(line.number, line.count, line.base, line.tax) for line in report.unassigned[0].accounts] == [
        (4400, 2, minor('112.00'), minor('26.00')), (6815, 1, -minor('112.00'), -minor('7.00'))]
    assert (report.figures[0].base, report.figures[0].tax) == (minor('100.00'), minor('19.00')) and report.input_tax.tax == 0
    check_invariants(report)


@pytest.mark.parametrize('paid, tax, fits', [('119.02', '19.02', True), ('118.98', '18.98', True), ('119.03', '19.03', False), ('118.97', '18.97', False)])
def test_two_cents_of_rounding_stay_in_kz_81_and_three_do_not(db, paid, tax, fits):
    """Über die Maske: Die Steuer weicht um zwei Cent von Netto × Satz ab (100,00 € netto, 19 %) – das bleibt in 81; bei drei Cent steht der Satz unter „Steuersatz und
    Steuerbetrag passen nicht zusammen“."""
    mask(db, 'Probe-Giro', 4400, paid, '2026-03-10', '19', tax)
    report = db.get_ustva(2026, 3, 'monat')
    if fits:
        assert report.unassigned == () and (report.figures[0].base, report.figures[0].tax) == (minor('100.00'), minor(tax))
    else:
        assert groups_of(report) == {'rate_tax_mismatch': (1, minor('100.00'), minor(tax))} and report.figures[0].base == 0
    check_invariants(report)


def test_partial_payments_discounts_and_several_rates_booked_by_the_app_fit_their_rates(db):
    """Wege der App, die die Steuer anteilig auf den Cent rechnen: eine Teilzahlung vor der schließenden mit Skonto (19 %), dasselbe zu 7 % und eine Rechnung mit zwei Sätzen
    (19 % × 100,00 und 7 % × 50,00), je mit einer Teilzahlung und dem Skonto im Rest. Nichts rutscht unter „Steuersatz und Steuerbetrag passen nicht zusammen“; von Hand
    gerechnet: 81 = 98,00 + 98,00 (Rest nach Skonto) mit 18,62 + 18,62, 86 = 98,00 + 49,00 mit 6,86 + 3,43."""
    full = invoice_of(db, 'TP-19', 119.0, day='2026-03-03')
    pay_invoice(db, full, '33.33', '2026-03-12')
    pay_invoice(db, full, '83.29', '2026-03-20', skonto=True)
    reduced = invoice_of(db, 'TP-07', 107.0, rate=0.07, day='2026-03-04')
    pay_invoice(db, reduced, '33.33', '2026-03-13')
    pay_invoice(db, reduced, '71.53', '2026-03-21', skonto=True)
    mixed = mixed_invoice(db, number='TP-MIX', day='2026-03-05')
    pay_invoice(db, mixed, '100.00', '2026-03-14')
    pay_invoice(db, mixed, '69.05', '2026-03-22', skonto=True)
    report = db.get_ustva(2026, 3, 'monat')
    assert report.unassigned == (), groups_of(report)
    figure_81, figure_86 = report.figures
    assert (figure_81.base, figure_81.tax) == (minor('196.00'), minor('37.24')) and (figure_86.base, figure_86.tax) == (minor('147.00'), minor('10.29'))
    assert report.recon_difference == 0
    check_invariants(report)


# ═══ Eigenständige Sätze: nur die Forderung einer Rechnung ist keiner ════════
def test_only_the_receivable_pair_is_no_standalone_entry_and_every_other_transfer_stays_visible(db):
    """Die Forderung einer Rechnung („10000 an 4405“) und die Gegenbuchung ihrer Stornorechnung (Debitor und Wartekonto, in jeder Richtung, mit und ohne Steuer) bewegen
    kein Geld: Sie sind kein Satz. Jede andere Umbuchung mit Debitor oder Wartekonto bleibt sichtbar – auch „2100 an 4405“ und „6815 an 10000“ mit Steuer."""
    raw_entry(db, '2026-03-10', 10000, 4405, minor('119.00'), form='transfer', rate=0.19, tax=minor('19.00'))              # die Forderung
    raw_entry(db, '2026-03-11', 4405, 10000, minor('-119.00'), form='transfer', rate=0.19, tax=minor('-19.00'))            # die Gegenbuchung
    raw_entry(db, '2026-03-12', 4340, 10000, minor('-50.00'), form='transfer')                                            # dasselbe Paar ohne Steuer
    raw_entry(db, '2026-03-13', 10000, 4345, minor('107.00'), form='transfer', rate=0.07, tax=minor('7.00'))
    hidden = db.get_ustva(2026, 3, 'monat')
    assert (hidden.read_count, hidden.unassigned, hidden.neutral_count) == (0, (), 0)
    raw_entry(db, '2026-03-14', 2100, 4405, minor('119.00'), form='transfer', rate=0.19, tax=minor('19.00'))              # privat an Wartekonto
    raw_entry(db, '2026-03-15', 6815, 10000, minor('-119.00'), form='transfer', rate=0.19, tax=minor('-19.00'))           # Aufwand an Debitor
    raw_entry(db, '2026-03-16', 4340, 4345, minor('10.00'), form='transfer')                                              # Wartekonto an Wartekonto, ohne Steuer
    raw_entry(db, '2026-03-17', 4345, 4405, minor('10.65'), form='transfer', rate=0.07, tax=minor('0.65'))                # Wartekonto an Wartekonto, mit Steuer
    report = db.get_ustva(2026, 3, 'monat')
    assert report.read_count == 4 and report.neutral_count == 1
    assert groups_of(report) == {'private_transfer': (1, minor('100.00'), minor('19.00')), 'no_bank': (2, minor('-90.00'), minor('-18.35'))}
    assert [(line.number, line.count) for line in report.unassigned[1].accounts] == [(4405, 1), (10000, 1)]
    check_invariants(report)
    assert report.read_count == counted_by_sql(db, report)


# ═══ Bankbewegungen, deren Buchungssätze nicht den Betrag ergeben ═════════════
def test_a_bank_movement_whose_entries_do_not_add_up_is_counted_with_its_rest(db):
    """Bankbewegung +238,00 € mit EINEM Kind 4400 (119,00 €, 19 %): Das Kind steht in 81, die fehlenden 119,00 € stehen als Rest unter den unstimmigen Bankbewegungen –
    außerhalb der Invariante, nicht in der Summe „Nicht zugeordnet“."""
    bank, _child = bank_with_child(db, '2026-03-10', '238.00', '2026-03-10', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    report = db.get_ustva(2026, 3, 'monat')
    assert (report.unbalanced_count, report.unbalanced_amount) == (1, minor('119.00'))
    assert (report.figures[0].base, report.figures[0].tax) == (minor('100.00'), minor('19.00')) and report.unassigned == ()
    assert (report.unassigned_net, report.unassigned_tax, report.unbooked_count) == (0, 0, 0)
    check_invariants(report)
    assert [(row[0], row[3]) for row in db.find_unbalanced_splits('2026-03-01', '2026-03-31')] == [(bank, Decimal('119.00'))]      # dieselbe Auswahl und Regel


def test_a_bank_movement_that_adds_up_is_not_counted_and_the_sum_of_the_rests_has_no_sign(db):
    bank_with_child(db, '2026-03-10', '119.00', '2026-03-10', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))                  # geht auf
    bank_with_child(db, '2026-03-11', '300.00', '2026-03-11', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))                  # Rest +181,00
    bank_with_child(db, '2026-03-12', '-100.00', '2026-03-12', '-119.00', 6815, tax_rate=0.19, tax_amount=Decimal('-19.00'))               # Rest −19,00 (der Satz ist mehr)
    report = db.get_ustva(2026, 3, 'monat')
    assert (report.unbalanced_count, report.unbalanced_amount) == (2, minor('200.00'))
    check_invariants(report)


def test_the_unbalanced_bank_movements_follow_the_period_of_the_movement_or_of_one_of_its_entries(db):
    """Wie die Prüfung der Splits: Eine Bankbewegung ist betroffen, wenn sie selbst ODER einer ihrer Sätze im Zeitraum liegt – im März (Bewegung) und im April (Satz), im
    Quartal einmal; eine Bewegung außerhalb mit Sätzen außerhalb nirgends."""
    bank_with_child(db, '2026-03-31', '238.00', '2026-04-02', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    bank_with_child(db, '2025-12-10', '238.00', '2025-12-10', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    counts = {(month, kind): db.get_ustva(2026, month, kind).unbalanced_count for month, kind in ((3, 'monat'), (4, 'monat'), (5, 'monat'), (3, 'quartal'), (6, 'quartal'))}
    assert counts == {(3, 'monat'): 1, (4, 'monat'): 1, (5, 'monat'): 0, (3, 'quartal'): 1, (6, 'quartal'): 1}
    assert db.get_ustva(2025, 12, 'monat').unbalanced_count == 1


def test_an_unreadable_amount_under_a_bank_movement_never_breaks_the_count_of_the_unbalanced_ones(db):
    """Text als Betrag eines Satzes (per SQL-Konsole schreibbar) bricht ``find_unbalanced_splits`` ab – die Voranmeldung nicht: Der Satz steht unter „Betrag nicht
    lesbar“, die lesbaren Sätze derselben Bewegung gehen in die Rechnung ein."""
    giro = account_id(db, 'Probe-Giro')
    bank = raw_bank(db, '2026-03-12', giro, minor('238.00'))
    raw_entry(db, '2026-03-12', 4400, 1800, minor('119.00'), form='purpose_first', parent=bank, rate=0.19, tax=minor('19.00'))
    raw_entry(db, '2026-03-12', 4400, 1800, 'x', form='purpose_first', parent=bank)
    with pytest.raises(TypeError):
        db.find_unbalanced_splits('2026-03-01', '2026-03-31')
    report = db.get_ustva(2026, 3, 'monat')
    assert (report.unbalanced_count, report.unbalanced_amount, report.unreadable_count) == (1, minor('119.00'), 1)
    check_invariants(report)


def test_the_page_names_the_unbalanced_movements_with_the_warning_on_top(db):
    own_company(db)
    bank_with_child(db, '2026-03-10', '238.00', '2026-03-10', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    page = page_of(db, 2026, 3, 'monat')
    rows = tables_of(page)[2]
    assert 'Keine Posten.' not in rows
    assert rows[2:] == [f'{UNBALANCED_LABEL} | 1 | 119,00 | ', 'Summe Nicht zugeordnet |  | 0,00 | 0,00']
    assert html_lib.escape(USTVA_UNASSIGNED_TEXT, quote=True) in page and html_lib.escape(UNBALANCED_LABEL, quote=True) in page
    balanced = page_of(db, 2026, 4, 'monat')
    assert UNBALANCED_LABEL not in balanced and html_lib.escape(USTVA_UNASSIGNED_TEXT, quote=True) not in balanced and 'Keine Posten.' in balanced


# ═══ Die Abstimmung, wenn die EÜR keine ganze Zahl liefert ════════════════════
def test_the_reconciliation_is_left_open_when_the_euer_sum_is_no_whole_number():
    """Eine Kommazahl als Steuerbetrag im Bestand (REAL): Die EÜR summiert sie als Kommazahl, die Seite schneidet sie nicht ab – ``recon_euer`` und
    ``recon_difference`` sind ``None``, ``recon_page`` bleibt."""
    items = [entry('purpose_first', 4400, 1800, '119.00', '19.00', 0.19)]
    for vat, input_tax in ((190000.5, 0), (190000, -95000.5), (190000.0, 0), (190000, -95000.0), (float('nan'), 0)):
        report = build_ustva(2026, 3, 'monat', items, {}, vat, input_tax, (0, 0))
        assert (report.recon_page, report.recon_euer, report.recon_difference) == (minor('19.00'), None, None), (vat, input_tax)
        check_invariants(report)
    whole = build_ustva(2026, 3, 'monat', items, {}, 190000, -95000, (0, 0))
    assert (whole.recon_euer, whole.recon_difference) == (95000, minor('19.00') - 95000)
    assert [format_recon(value) for value in (None, 0, minor('1234.5'), -minor('0.05'))] == [RECON_UNKNOWN, '0,00', '1.234,50', '-0,05'] and RECON_UNKNOWN == '–'


@pytest.mark.parametrize('where', ['vat', 'input_tax'])
def test_a_fractional_tax_amount_in_the_books_gives_a_dash_in_the_reconciliation_on_the_page(db, where):
    """Die Abstimmung steht mit „–“ da, wo die EÜR keine ganze Zahl liefert: bei der Umsatzsteuer (Erlös) und bei der Vorsteuer (Aufwand) mit Steuerbetrag 190000,5 Minor
    Units; der Satz selbst steht unter „Betrag nicht lesbar“."""
    own_company(db)
    giro = account_id(db, 'Probe-Giro')
    number, amount, tax = (4400, minor('119.00'), 190000.5) if where == 'vat' else (6815, -minor('119.00'), -190000.5)
    raw_entry(db, '2026-03-12', number, 1800, amount, form='purpose_first', parent=raw_bank(db, '2026-03-12', giro, amount), rate=0.19, tax=tax)
    report = db.get_ustva(2026, 3, 'monat')
    assert (report.recon_page, report.recon_euer, report.recon_difference, report.unreadable_count) == (0, None, None, 1)
    check_invariants(report)
    reconciliation = tables_of(page_of(db, 2026, 3, 'monat'))[1]
    assert reconciliation == ['Abstimmung', RECON_HEAD, '0,00 | 0,00 | 0,00 | – | –']


def test_the_fixed_texts_of_the_page():
    assert USTVA_SIGN_TEXT == 'Vorzeichen unter „Nicht zugeordnet“ wie gebucht; eine zurückgenommene Zahlung steht dort mit Minuszeichen.'
    assert USTVA_DATE_TEXT == ('Erlöse zählen nach dem Datum der Zahlung (Bankbewegung bzw. Kassenbuchung). Die Vorsteuer zählt nach dem Vorsteuer-Datum: dem gesetzten Datum, '
                               'sonst dem Datum des Belegs, sonst dem Datum des Satzes. Das Datum des Belegs gilt nur, wenn alle verknüpften Belege dasselbe lesbare Datum tragen '
                               'und es höchstens ein Jahr vor und nicht nach der Zahlung liegt. Ein gesetztes Datum, ein nachträglich verknüpfter oder umdatierter Beleg ändert auch die Zahlen '
                               'früherer Zeiträume.')
    assert USTVA_ROUNDING_TEXT == ('Bemessungsgrundlage genau und in vollen Euro ohne Cent. Die Steuer zu 81 und 86 steht so, wie der Vordruck sie aus den vollen Euro '
                                   'rechnet; daraus ergibt sich Kennzahl 83. In den Vordruck gehören die vollen Euro zu 81 und 86 und die Vorsteuer (66). Die gebuchte Umsatzsteuer und '
                                   'die Rundungsdifferenz stehen nur zur Abstimmung darunter, die Konten zeigen die gebuchte Steuer.')
    assert 'gebuchte Steuer' in USTVA_RECON_TEXT and 'EÜR' in USTVA_RECON_TEXT                                  # die Abstimmung vergleicht die GEBUCHTE Steuer mit der EÜR
    assert 'hier in Kennzahl 66 zählt, in der EÜR aber in einem anderen Zeitraum steht' in USTVA_RECON_TEXT                      # und nennt die beiden Verschiebungen der Vorsteuer
    assert 'die EÜR hier hat und die in einem anderen Zeitraum in Kennzahl 66 zählt' in USTVA_RECON_TEXT and 'anderswo' not in USTVA_RECON_TEXT
    assert 'auch durch Vorsteuer, die in einem anderen Zeitraum dort steht' in USTVA_RECON_TEXT and '–' not in USTVA_RECON_TEXT      # ein Satz unter einem Grund der Vorsteuer bleibt eine Abweichung
    assert (LABEL_VAT_TOTAL, LABEL_VAT_BOOKED, LABEL_ROUNDING_DIFFERENCE) == (
        'Umsatzsteuer (81 und 86)', 'Gebuchte Umsatzsteuer (81 und 86)', 'Rundungsdifferenz (gebucht abzüglich Vordruck)')
    assert (LABEL_INPUT_SHIFT_IN, LABEL_INPUT_SHIFT_OUT) == ('Vorsteuer hier gezählt, in der EÜR in einem anderen Zeitraum', 'Vorsteuer in der EÜR hier, gezählt in einem anderen Zeitraum')
    assert RECON_COLUMNS == ('Gebuchte Steuer der Kennzahlen (81 + 86 − 66)', LABEL_INPUT_SHIFT_IN, LABEL_INPUT_SHIFT_OUT, 'Umsatzsteuer abzüglich Vorsteuer laut EÜR', 'Abweichung')
    assert USTVA_INPUT_SHIFT_TEXT.format(count=3, tax='12,34') == ('Vorsteuer, die hier nach dem Datum des Belegs oder des Satzes zählt, obwohl die Zahlung in einem anderen Zeitraum liegt '
                                                                     '(Anzahl der Sätze: 3, zusammen 12,34 € Vorsteuer).')
    assert USTVA_INPUT_ELSEWHERE_TEXT.format(count=2, tax='-3,80') == ('Vorsteuer, die in diesem Zeitraum gebucht oder bezahlt ist, aber nach ihrem Vorsteuer-Datum in einem anderen Zeitraum zählt '
                                                                        '(Anzahl der Sätze: 2, zusammen -3,80 € Vorsteuer). Ist dieser Zeitraum schon abgegeben, bitte prüfen, ob die Vorsteuer dort enthalten ist.')
    assert USTVA_INPUT_LINK_LABEL == 'Vorsteuer-Datum prüfen' and INPUT_TAX_PATH == '/ustva/input-tax'
    assert USTVA_FOOTER == ('Aus den Buchungen dieser App gerechnet: Erlöse nach dem Datum der Zahlung, Vorsteuer nach dem Vorsteuer-Datum.',
                            'Kein amtliches Formular; die App übermittelt nichts. Keine Steuerberatung; ersetzt nicht die Prüfung durch ein Steuerbüro.')


# ═══ get_euer_data ist unverändert ════════════════════════════════════════════
def euer_spans():
    spans = []
    for year in (2025, 2026):
        spans.append((f'{year}-01-01', f'{year}-12-31'))
        spans += [(f'{year}-{month:02d}-01', f'{year}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}') for month in range(1, 13)]
        spans += [(f'{year}-{last - 2:02d}-01', f'{year}-{last:02d}-{calendar.monthrange(year, last)[1]:02d}') for last in (3, 6, 9, 12)]
    return spans


def euer_digest(db):
    """SHA-256 über ``get_euer_data`` für jeden Monat, jedes Quartal und jedes Jahr 2025 und 2026: alle Zeilen, nur die Umbuchungen Anlage ↔ Erfolgskonto, mit dem
    ersten Konto und mit allen Konten als Filter."""
    ids = [account[0] for account in db.fetch_accounts()]
    payload = [[span, db.get_euer_data(*span), db.get_euer_data(*span, only_asset_transfers=True), db.get_euer_data(*span, account_ids=ids[:1]),
                db.get_euer_data(*span, account_ids=ids)] for span in euer_spans()]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


# Genommen am Stand 2.10.4, VOR dem Herausziehen von ``_euer_entries``/``_euer_totals`` aus ``get_euer_data`` (an einem Abzug des Standes, nicht am Arbeitsbaum). Ändert
# sich ein Wert, ist der Code zu ändern, nie der Schnappschuss.
EUER_DIGESTS = {
    'susa': '9ed23ad3f5eb795a5e048972201eec2d04ce5748d38dc0a01cadbc0792ed85ab',
    'random1': '16dc5b2db3141063651b8d770e7c341150dc2f1f8c3c8eb48db93fd9a2d332f2',
    'random2': 'a7cc513580f8885cf7f222f4441f7284f3af53f3a68903b261545683084d3ca4',
    'random3': 'c591891717289ba197cd91847bb0039da8c5e6973de190afb5453ef352fb87b1',
    'random4': '7aef12a94c8207ca0473b751e53e19fc2f2bfa10a683a9e71f0e035613f154f7',
    'random5': 'cd0147e4ba8886341aae53e8ebd7b9211e93de0271fb2d9b028740b86c6f7354',
}


@pytest.mark.parametrize('name', sorted(EUER_DIGESTS))
def test_the_euer_is_unchanged_by_taking_apart_get_euer_data(worlds, name):
    assert euer_digest(worlds[name]) == EUER_DIGESTS[name]


@pytest.mark.parametrize('name', WORLD_NAMES)
def test_the_totals_carry_the_whole_numbers_of_the_euer(worlds, name):
    """``vat_minor`` ist die virtuelle Zeile 3806 der EÜR (hier ist keine echte 3806 bebucht), ``input_tax_minor`` die Summe ihrer Vorsteuerzeilen 1401, 1406 und 1409 –
    als ganze Zahlen, ohne ``float``."""
    db = worlds[name]
    for span in euer_spans()[:15] if name != 'demo' else euer_spans():
        rows = db.get_euer_data(*span)
        connection = db._get_connection()
        try:
            cursor = connection.cursor()
            totals = db._euer_totals(cursor, db._euer_entries(cursor, *span))
        finally:
            connection.close()
        assert isinstance(totals.vat_minor, int) and isinstance(totals.input_tax_minor, int)
        assert totals.vat_minor == sum(to_minor(total) for number, _name, total in rows if number == 3806), (name, span)
        assert totals.input_tax_minor == sum(to_minor(total) for number, _name, total in rows if number in (1401, 1406, 1409)), (name, span)


def test_the_entries_carry_the_dates_and_the_section(db):
    """``_euer_entries`` hängt jedem Satz Sektion und beide Daten an: Kind einer Bankbewegung (1), Satz der Kasse (2), Umbuchung der Abschreibung (3)."""
    bank_with_child(db, '2026-03-31', '119.00', '2026-03-30', '119.00', 4400, tax_rate=0.19, tax_amount=Decimal('19.00'))
    db.insert_booking('2026-03-03', Decimal('-5.95'), coa_id=coa(db, 6815), counter_coa_id=coa(db, 1600), booking_type='entry', tax_rate=0.19, tax_amount=Decimal('-0.95'))
    asset = db.insert_asset('Rechner', '2026-01-02', 1200.0, 3)
    db.book_depreciation(asset, 2026, coa_id_expense=coa(db, 6220), coa_id_asset=coa(db, 520))
    connection = db._get_connection()
    try:
        scan = db._euer_entries(connection.cursor(), '2026-01-01', '2026-12-31')
    finally:
        connection.close()
    found = {(item.section, item.parent_date, item.entry_date) for item in scan.entries.values()}
    assert found == {(1, '2026-03-31', '2026-03-30'), (2, None, '2026-03-03'), (3, None, '2026-12-31')}
    assert scan.liquid_coa_ids and scan.asset_coa_ids and scan.pl_coa_ids and coa(db, 520) in scan.asset_coa_ids and coa(db, 6220) in scan.pl_coa_ids


# ═══ Die Seite ════════════════════════════════════════════════════════════════
def tables_of(page):
    """Die Tabellen der Seite: je Tabelle die Zeilen, die Zellen durch ``|`` getrennt (der sichtbare Text)."""
    result = []
    for table in re.findall(r'<table[^>]*>(.*?)</table>', page, flags=re.S):
        rows = []
        for row in re.findall(r'<tr[^>]*>(.*?)</tr>', table, flags=re.S):
            cells = [html_lib.unescape(re.sub(r'<[^>]+>', '', cell)).strip() for cell in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row, flags=re.S)]
            rows.append(' | '.join(cells))
        result.append(rows)
    return result


def visible_text(page):
    return html_lib.unescape(re.sub(r'<[^>]+>', ' ', re.sub(r'<script>.*?</script>', '', page, flags=re.S)))


def page_of(db, year, month, kind, date_from=None, date_to=None, today=FIXED):
    return PageUstva(db, UstvaQuery(year, month, kind), date_from, date_to, today)


def test_the_page_shows_the_figures_of_a_quarter_the_reconciliation_and_no_item(worlds):
    page = page_of(worlds['susa'], 2026, 3, 'quartal')
    figures, reconciliation, unassigned = tables_of(page)
    assert figures == [
        'Kz | Bezeichnung | Bemessungsgrundlage € | in vollen € | Steuer €',
        '81 | ▶ Steuerpflichtige Umsätze 19 % | 400,00 | 400 | 76,00', ' | 4400 Erlöse 19% USt | 400,00 |  | 76,00',
        '86 | ▶ Steuerpflichtige Umsätze 7 % | 100,00 | 100 | 7,00', ' | 4300 Erlöse 7% USt | 100,00 |  | 7,00',
        ' | Umsatzsteuer (81 und 86) |  |  | 83,00',
        ' | Gebuchte Umsatzsteuer (81 und 86) |  |  | 83,00', ' | Rundungsdifferenz (gebucht abzüglich Vordruck) |  |  | 0,00',
        '66 | ▶ Vorsteuer aus Rechnungen anderer Unternehmer |  |  | 21,57', ' | 6805 Telefon |  |  | 1,92', ' | 6815 Bürobedarf |  |  | 16,15',
        ' | 6850 Sonstiger Betriebsbedarf |  |  | 3,50',
        '83 | Verbleibende Vorauszahlung (Überschuss mit Minus) |  |  | 61,43']
    assert reconciliation == ['Abstimmung', RECON_HEAD, '61,43 | 0,00 | 0,00 | 61,43 | 0,00']
    assert unassigned == ['Nicht zugeordnet', 'Grund | Anzahl | Netto € | Steuer €', 'Keine Posten.', 'Summe Nicht zugeordnet |  | 0,00 | 0,00']
    assert 'Umsatzsteuer-Voranmeldung – 1. Quartal 2026 (01.01.2026 – 31.03.2026)' in page
    for text in (USTVA_HINT_TEXT, USTVA_DATE_TEXT, USTVA_ROUNDING_TEXT, USTVA_NOT_SHOWN_TEXT, USTVA_SIGN_TEXT, USTVA_RECON_TEXT):
        assert html_lib.escape(text, quote=True) in page, text
    for text in (USTVA_OPEN_PERIOD_TEXT, USTVA_UNASSIGNED_TEXT, USTVA_SMALL_BUSINESS_TEXT, USTVA_SOLL_TEXT, USTVA_UNSET_TEXT):
        assert html_lib.escape(text, quote=True) not in page, text


def test_the_page_of_a_month_has_its_title_and_the_empty_figures_stand_there_with_zero(db):
    own_company(db)
    page = page_of(db, 2026, 3, 'monat')
    assert 'Umsatzsteuer-Voranmeldung – März 2026 (01.03.2026 – 31.03.2026)' in page
    figures, _reconciliation, unassigned = tables_of(page)
    assert figures[1:] == ['81 | ▶ Steuerpflichtige Umsätze 19 % | 0,00 | 0 | 0,00', '86 | ▶ Steuerpflichtige Umsätze 7 % | 0,00 | 0 | 0,00',
                           ' | Umsatzsteuer (81 und 86) |  |  | 0,00', ' | Gebuchte Umsatzsteuer (81 und 86) |  |  | 0,00',          # die beiden Zeilen stehen immer da
                           ' | Rundungsdifferenz (gebucht abzüglich Vordruck) |  |  | 0,00', '66 | ▶ Vorsteuer aus Rechnungen anderer Unternehmer |  |  | 0,00',
                           '83 | Verbleibende Vorauszahlung (Überschuss mit Minus) |  |  | 0,00']
    assert unassigned[2:] == ['Keine Posten.', 'Summe Nicht zugeordnet |  | 0,00 | 0,00']


def test_the_page_shows_the_tax_of_the_form_on_the_figures_and_the_booked_tax_on_the_accounts_and_below_the_sum(db):
    """Netto 899,99 € (1.000,49 € abzüglich einer Gutschrift über 100,50 €) zu 19 %, Vorsteuer 21,57 €: Die Zeile von Kz 81 zeigt die Steuer des Vordrucks (899 € × 19 % =
    170,81 €), die Zeile des Kontos darunter die gebuchte (170,99 €). Unter der Summe der Umsatzsteuer (170,81 €) stehen die gebuchte Umsatzsteuer und die
    Rundungsdifferenz (0,18 €), Kz 83 rechnet mit der Steuer des Vordrucks (149,24 €), die Abstimmung mit der gebuchten (149,42 €)."""
    own_company(db)
    mask(db, 'Probe-Giro', 4400, '1190.58', '2026-03-10', '19', '190.09')
    mask(db, 'Probe-Giro', 4400, '-119.60', '2026-03-11', '19', '-19.10')
    mask(db, 'Probe-Giro', 6815, '-135.10', '2026-03-12', '19', '-21.57')
    page = page_of(db, 2026, 3, 'monat')
    figures, reconciliation, unassigned = tables_of(page)
    assert figures[1:] == [
        '81 | ▶ Steuerpflichtige Umsätze 19 % | 899,99 | 899 | 170,81', ' | 4400 Erlöse 19% USt | 899,99 |  | 170,99',
        '86 | ▶ Steuerpflichtige Umsätze 7 % | 0,00 | 0 | 0,00',
        ' | Umsatzsteuer (81 und 86) |  |  | 170,81',
        ' | Gebuchte Umsatzsteuer (81 und 86) |  |  | 170,99', ' | Rundungsdifferenz (gebucht abzüglich Vordruck) |  |  | 0,18',
        '66 | ▶ Vorsteuer aus Rechnungen anderer Unternehmer |  |  | 21,57', ' | 6815 Bürobedarf |  |  | 21,57',
        '83 | Verbleibende Vorauszahlung (Überschuss mit Minus) |  |  | 149,24']
    assert reconciliation == ['Abstimmung', RECON_HEAD, '149,42 | 0,00 | 0,00 | 149,42 | 0,00']
    assert unassigned[2:] == ['Keine Posten.', 'Summe Nicht zugeordnet |  | 0,00 | 0,00']
    table = re.findall(r'<table[^>]*>.*?</table>', page, flags=re.S)[0]
    plain = [row for row in re.findall(r'<tr[^>]*>.*?</tr>', table, flags=re.S) if row.startswith('<tr><td></td>')]
    assert plain == [                                                  # einfache Zeilen: weder aufklappbar noch versteckt, ohne Kennzahl und ohne Konten
        '<tr><td></td><td>Gebuchte Umsatzsteuer (81 und 86)</td><td class="num"></td><td class="num"></td><td class="num">170,99</td></tr>',
        '<tr><td></td><td>Rundungsdifferenz (gebucht abzüglich Vordruck)</td><td class="num"></td><td class="num"></td><td class="num">0,18</td></tr>']
    rows = re.findall(r'<tr[^>]*>.*?</tr>', table, flags=re.S)
    assert rows.index(plain[0]) == rows.index(next(row for row in rows if 'class="bwaSum"' in row)) + 1 and rows.index(plain[1]) == rows.index(plain[0]) + 1


def test_the_page_names_input_tax_paid_in_another_period_with_a_warning_and_a_link_to_the_review_page(db):
    """Dezember 2025: 19,00 € Vorsteuer, bezahlt im Januar, gezählt nach dem Beleg. Der Hinweis (``warnColor``) nennt Zahl und Vorsteuer und führt zur Seite für das Vorsteuer-Datum; dieselbe
    Adresse steht neben dem Knopf zum PDF. Die Abstimmung zeigt A (19,00 €). Im Januar steht der Hinweis auf die Vorsteuer, die anderswo zählt (``input_elsewhere``), mit demselben Link – nicht der
    erste; die Abstimmung zeigt B."""
    own_company(db)
    _bank, child = expense(db, '2026-01-10')
    receipt(db, 'P-1', '2025-12-15', child)
    december, january = page_of(db, 2025, 12, 'monat'), page_of(db, 2026, 1, 'monat')
    link = f'<a href="{INPUT_TAX_PATH}?year=2025&amp;month=12&amp;art=monat">{USTVA_INPUT_LINK_LABEL}</a>'
    hint = html_lib.escape(USTVA_INPUT_SHIFT_TEXT.format(count=1, tax='19,00'), quote=True)
    assert f'<p class="hint warnColor">{hint} {link}</p>' in december and december.count(link) == 2
    assert html_lib.escape(USTVA_INPUT_ELSEWHERE_TEXT.split('{')[0], quote=True) not in december
    assert tables_of(december)[1] == ['Abstimmung', RECON_HEAD, '-19,00 | 19,00 | 0,00 | 0,00 | 0,00']
    assert f'>Alle Konten auf-/zuklappen</button>{link}<form' in december                                 # neben dem Knopf zum PDF
    assert html_lib.escape(USTVA_INPUT_SHIFT_TEXT.format(count=1, tax='19,00'), quote=True) not in january
    january_link = f'<a href="{INPUT_TAX_PATH}?year=2026&amp;month=1&amp;art=monat">{USTVA_INPUT_LINK_LABEL}</a>'
    elsewhere = html_lib.escape(USTVA_INPUT_ELSEWHERE_TEXT.format(count=1, tax='19,00'), quote=True)
    assert f'<p class="hint warnColor">{elsewhere} {january_link}</p>' in january and january.count(january_link) == 2
    assert f'>Alle Konten auf-/zuklappen</button>{january_link}<form' in january
    assert tables_of(january)[1] == ['Abstimmung', RECON_HEAD, '0,00 | 0,00 | 19,00 | -19,00 | 0,00']
    assert [row for row in tables_of(january)[2] if 'anderen Zeitraum (steht dort)' in row] == [
        '▶ Vorsteuer mit Vorsteuer-Datum in einem anderen Zeitraum (steht dort) | 1 | -100,00 | -19,00']


def test_the_page_names_the_input_tax_that_counts_in_another_period_with_count_tax_and_the_link_of_the_review_page(db):
    """Der zweite Hinweis (``warnColor``, ``USTVA_INPUT_ELSEWHERE_TEXT``): Zahl und Vorsteuer (eine Ausgabe positiv, eine Erstattung negativ) der Sätze unter ``input_other_period`` – ob der
    Beleg, ein gesetztes Datum oder das Datum des Satzes (Bankbewegung im Zeitraum) sie anderswohin stellt –, mit dem Link auf die Seite für das Vorsteuer-Datum. In dem Zeitraum, in dem sie zählen,
    steht er nicht; ein gesetztes Datum löst dort auch den ersten Hinweis nicht aus."""
    own_company(db)
    _bank, by_receipt = expense(db, '2026-03-10')
    receipt(db, 'P-2', '2026-02-20', by_receipt)
    _bank, by_set = expense(db, '2026-03-12')
    db.set_input_tax_date(by_set, '2026-04-02')
    _bank, refund = expense(db, '2026-03-14', gross='23.80', tax='3.80')
    db.set_input_tax_date(refund, '2026-04-03')
    _bank, by_own_date = expense(db, '2026-03-31', own='2026-04-02')                                   # die Bankbewegung im März, der Satz vom 2.4.
    expense(db, '2026-03-20')                                                                          # zählt im März: gehört nicht dazu
    march = page_of(db, 2026, 3, 'monat')
    link = f'<a href="{INPUT_TAX_PATH}?year=2026&amp;month=3&amp;art=monat">{USTVA_INPUT_LINK_LABEL}</a>'
    elsewhere = html_lib.escape(USTVA_INPUT_ELSEWHERE_TEXT.format(count=4, tax='53,20'), quote=True)             # 19,00 + 19,00 − 3,80 + 19,00
    assert f'<p class="hint warnColor">{elsewhere} {link}</p>' in march and march.count(link) == 2                 # im Hinweis und neben dem Knopf zum PDF
    assert [group.key for group in db.get_ustva(2026, 3, 'monat').unassigned] == ['input_other_period']
    assert html_lib.escape(USTVA_INPUT_SHIFT_TEXT.split('{')[0], quote=True) not in march
    april = page_of(db, 2026, 4, 'monat')                                                              # dort zählen sie: kein zweiter Hinweis, der erste nur für die ohne gesetztes Datum
    assert html_lib.escape(USTVA_INPUT_ELSEWHERE_TEXT.split('{')[0], quote=True) not in april
    assert html_lib.escape(USTVA_INPUT_SHIFT_TEXT.format(count=1, tax='19,00'), quote=True) in april
    assert html_lib.escape(USTVA_INPUT_SHIFT_TEXT.split('{')[0], quote=True) in page_of(db, 2026, 2, 'monat')


def test_both_hints_stand_side_by_side_when_input_tax_comes_in_and_goes_out_of_a_period(db):
    own_company(db)
    _bank, moves_in = expense(db, '2026-03-05')                                                          # bezahlt im März, der Beleg vom 20.2.
    receipt(db, 'P-3', '2026-02-20', moves_in)
    _bank, moves_out = expense(db, '2026-02-10')                                                         # bezahlt im Februar, gesetzt auf den 2.3.
    db.set_input_tax_date(moves_out, '2026-03-02')
    february = page_of(db, 2026, 2, 'monat')
    link = f'<a href="{INPUT_TAX_PATH}?year=2026&amp;month=2&amp;art=monat">{USTVA_INPUT_LINK_LABEL}</a>'
    first = html_lib.escape(USTVA_INPUT_SHIFT_TEXT.format(count=1, tax='19,00'), quote=True)
    second = html_lib.escape(USTVA_INPUT_ELSEWHERE_TEXT.format(count=1, tax='19,00'), quote=True)
    assert f'<p class="hint warnColor">{first} {link}</p><p class="hint warnColor">{second} {link}</p>' in february


def test_the_review_link_stands_beside_the_pdf_button_for_every_kind_and_the_hint_only_when_there_is_something_to_name(worlds):
    """Der Link zur Seite für das Vorsteuer-Datum steht immer da (Monat und Quartal, mit den Werten der Adresse des PDF), der Hinweis nur bei Sätzen, deren Zahlung in einem anderen
    Zeitraum liegt – die SuSa-Welt hat keinen. Die Seite selbst prüft ``tests/test_input_tax_review.py``: Dieser Test prüft nur die Adresse im Link."""
    for kind, month in (('monat', 3), ('quartal', 3), ('quartal', 12)):
        page = page_of(worlds['susa'], 2026, month, kind)
        link = f'<a href="{INPUT_TAX_PATH}?year=2026&amp;month={month}&amp;art={kind}">{USTVA_INPUT_LINK_LABEL}</a>'
        assert page.count(link) == 1 and f'>Alle Konten auf-/zuklappen</button>{link}<form' in page
        assert html_lib.escape(USTVA_INPUT_SHIFT_TEXT.split('{')[0], quote=True) not in page
        assert html_lib.escape(USTVA_INPUT_ELSEWHERE_TEXT.split('{')[0], quote=True) not in page
    assert page_of(worlds['susa'], 2026, 3, 'quartal').count('/ustva/input-tax') == 1


@pytest.mark.parametrize('kind, expected', [
    ('monat', '/ustva/input-tax?year=2026&month=3&art=monat'), ('quartal', '/ustva/input-tax?year=2026&month=3&art=quartal'),
    ('<x>&"', '/ustva/input-tax?year=2026&month=3&art=%3Cx%3E%26%22'), ('a b/c', '/ustva/input-tax?year=2026&month=3&art=a%20b%2Fc')])
def test_the_address_of_the_review_page_encodes_every_value(kind, expected):
    """Jeder Wert steht kodiert in der Adresse (``quote(…, safe='')``); im HTML-Attribut maskiert die Seite sie ein zweites Mal (``&`` als ``&amp;``)."""
    assert input_tax_address(UstvaQuery(2026, 3, kind)) == expected and INPUT_TAX_PATH == '/ustva/input-tax'


def test_the_two_rows_below_the_sum_of_the_vat_are_escaped(db, monkeypatch):
    """Bezeichnungen und Beträge gehen durch ``_esc`` wie jeder Wert der Seite."""
    import server.pages_ustva as module
    own_company(db)
    monkeypatch.setattr(module, 'LABEL_VAT_BOOKED', HOSTILE)
    monkeypatch.setattr(module, 'LABEL_ROUNDING_DIFFERENCE', HOSTILE)
    page = page_of(db, 2026, 3, 'monat')
    assert HOSTILE not in page and '<script>alert(1)</script>' not in page
    assert page.count(f'<td>{html_lib.escape(HOSTILE, quote=True)}</td>') == 2


def test_the_unassigned_table_lists_every_group_the_bank_line_and_the_sum(db):
    own_company(db)
    reasons_world(db)
    page = page_of(db, 2026, 3, 'monat')
    rows = tables_of(page)[2]
    assert rows[:2] == ['Nicht zugeordnet', 'Grund | Anzahl | Netto € | Steuer €']
    assert 'Keine Posten.' not in rows
    assert rows == [
        'Nicht zugeordnet', 'Grund | Anzahl | Netto € | Steuer €',
        '▶ Erlöse ohne Steuer (0 %, steuerfrei, § 19 oder ohne Satz) | 2 | 70,00 | 0,00', '4100 Steuerfreie Umsätze § 4 Nr. 8 ff. UStG | 1 | 30,00 | 0,00',
        '4184 Steuerfreie Erlöse Kleinunternehmer nach § 19 Abs. 1 UStG | 1 | 40,00 | 0,00',
        '▶ Erlöse zu einem anderen Steuersatz | 1 | 100,00 | 16,00', '4400 Erlöse 19% USt | 1 | 100,00 | 16,00',
        '▶ Vorsteuer zu einem anderen Steuersatz | 1 | -100,00 | -20,00', '6815 Bürobedarf | 1 | -100,00 | -20,00',
        '▶ Erlöse auf Konto 4185 | 2 | 150,00 | 19,00', '4185 Erlöse als Kleinunternehmer nach § 19 Abs. 1 UStG | 2 | 150,00 | 19,00',
        '▶ Steuerbetrag ohne Steuersatz | 1 | -50,00 | -8,00', '6815 Bürobedarf | 1 | -50,00 | -8,00',
        '▶ Steuersatz und Steuerbetrag passen nicht zusammen | 1 | 119,00 | 0,00', '4400 Erlöse 19% USt | 1 | 119,00 | 0,00',
        '▶ Vorsteuer auf Privatkonten | 1 | -100,00 | -19,00', '2100 Privatentnahmen allgemein | 1 | -100,00 | -19,00',
        '▶ Satz mit anderem Datum als seine Bankbewegung (anderer Zeitraum) | 1 | 100,00 | 19,00', '4400 Erlöse 19% USt | 1 | 100,00 | 19,00',
        '▶ Vorsteuer mit Vorsteuer-Datum in einem anderen Zeitraum (steht dort) | 1 | -100,00 | -19,00', '6815 Bürobedarf | 1 | -100,00 | -19,00',
        '▶ Umbuchung Privat ↔ Erfolgskonto ohne Geldfluss | 2 | 0,00 | 0,00',
        '4645 Verwendung von Gegenständen für Zwecke außerhalb des Unternehmens 19 % USt (KFZ-Nutzung) | 2 | 0,00 | 0,00',
        '▶ Satz ohne Bankbewegung, den die EÜR nicht zählt | 1 | 100,00 | 19,00', '4400 Erlöse 19% USt | 1 | 100,00 | 19,00',
        '▶ Zahlung, deren Erlös schon gebucht ist (Umsatzsteuer evtl. schon gemeldet) | 1 | 100,00 | 19,00', '4400 Erlöse 19% USt | 1 | 100,00 | 19,00',
        '▶ Umbuchung, die die Seite nicht zuordnet | 1 | 9,00 | 1,00', '3160 Verbindlichkeiten ggü. Kreditinstituten – 1-5 Jahre | 1 | 9,00 | 1,00',
        '▶ Steuer auf einem Konto ohne Umsatz- oder Vorsteuer | 1 | 100,00 | 5,00', '3150 Verbindlichkeiten gegenüber Kreditinstituten | 1 | 100,00 | 5,00',
        '▶ Satz direkt auf einem Steuerkonto | 1 | -19,00 | 0,00', '1406 Abziehbare Vorsteuer 19% | 1 | -19,00 | 0,00',
        '▶ Satz auf einem Wartekonto (4340, 4345, 4405) | 1 | 100,00 | 19,00', '4405 Erlöse 19% USt noch offen | 1 | 100,00 | 19,00',
        '▶ Satz ohne Konto | 1 | 10,00 | 0,00', '– | 1 | 10,00 | 0,00',
        '▶ Betrag nicht lesbar | 2 | 0,00 | 0,00', '– | 2 | 0,00 | 0,00',
        'Bankbewegungen ohne Buchungssatz | 1 | 77,00 | ',                                       # hinter den Gründen, ohne Steuer
        'Bankbewegungen, deren Buchungssätze nicht den Betrag ergeben | 2 | 15,00 | ',           # dahinter: Zahl und Summe der Reste
        'Summe Nicht zugeordnet |  | 589,00 | 51,00']                                           # ohne die Bankbewegungen: 70 + 100 − 100 + 150 − 50 + 119 − 100 + 100 − 100 + 0 + 100 + 100 + 9 + 100 − 19 + 100 + 10
    for text in (USTVA_UNASSIGNED_TEXT, USTVA_SMALL_BUSINESS_TEXT):
        assert html_lib.escape(text, quote=True) in page
    dom = Dom(page)
    groups = {attrs['data-ustva-parent'] for tag, attrs in dom.tags if tag == 'tr' and 'child-row' in attrs.get('class', '') and attrs['data-ustva-parent'].startswith('n-')}
    assert groups == {f'n-{key}' for key in UNASSIGNED_REASONS}                                      # jeder Grund hat seine Konten zum Aufklappen


def test_a_bank_movement_without_an_entry_alone_is_a_reason_for_the_note_and_not_for_the_sum(db):
    own_company(db)
    raw_bank(db, '2026-03-11', account_id(db, 'Probe-Giro'), minor('77.00'))
    page = page_of(db, 2026, 3, 'monat')
    rows = tables_of(page)[2]
    assert 'Keine Posten.' not in rows and 'Bankbewegungen ohne Buchungssatz | 1 | 77,00 | ' in rows and rows[-1] == 'Summe Nicht zugeordnet |  | 0,00 | 0,00'
    assert html_lib.escape(USTVA_UNASSIGNED_TEXT, quote=True) in page


def test_the_open_period_is_named_only_while_it_runs(db):
    own_company(db)
    note = html_lib.escape(USTVA_OPEN_PERIOD_TEXT, quote=True)
    assert note in page_of(db, 2026, 11, 'monat') and note in page_of(db, 2026, 12, 'quartal') and note in page_of(db, 2026, 12, 'monat')
    assert note not in page_of(db, 2026, 10, 'monat') and note not in page_of(db, 2026, 9, 'quartal') and note not in page_of(db, 2026, 3, 'monat')
    assert note in page_of(db, 2026, 11, 'monat', today=datetime.date(2026, 11, 29)) and note not in page_of(db, 2026, 11, 'monat', today=datetime.date(2026, 11, 30))
    assert note in page_of(db, 2026, 3, 'quartal', today=datetime.date(2026, 3, 30)) and note not in page_of(db, 2026, 3, 'quartal', today=datetime.date(2026, 3, 31))


def test_the_page_shows_the_kind_form_with_the_chosen_value_and_the_pdf_button(db):
    own_company(db)
    for kind in ('monat', 'quartal'):
        page = page_of(db, 2026, 3, kind, '2026-03-01', '2026-03-31')
        dom = Dom(page)
        assert dom.one('form', action='/ustva')['method'] == 'get'
        assert [attrs['name'] for attrs in dom.all('select')] == ['art'] and dom.one('select', name='art')['onchange'] == 'this.form.submit()'
        assert dom.one('input', type='hidden', name='from')['value'] == '2026-03-01' and dom.one('input', type='hidden', name='to')['value'] == '2026-03-31'
        options = [attrs for tag, attrs in dom.tags if tag == 'option']
        assert [attrs['value'] for attrs in options] == ['monat', 'quartal'] and [attrs['value'] for attrs in options if 'selected' in attrs] == [kind]
        assert 'Monat</option>' in page and 'Quartal</option>' in page and 'Anmeldezeitraum' in page and 'Anzeigen' not in page
        assert 'onclick="ustvaPdf()"' in page and 'onclick="ustvaToggleAll()"' in page


def test_without_a_common_period_the_menu_row_holds_the_period_of_the_query(db):
    own_company(db)
    assert header3(page_of(db, 2026, 3, 'quartal')) == period_filter_widget('2026-01-01', '2026-03-31', '/ustva', extra_params={'art': 'quartal'}, months=MONTHS_ALWAYS, today=FIXED)
    assert header3(page_of(db, 2026, 3, 'monat')) == period_filter_widget('2026-03-01', '2026-03-31', '/ustva', extra_params={'art': None}, months=MONTHS_ALWAYS, today=FIXED)


@pytest.mark.parametrize('kind, common', [('monat', ('2026-03-01', '2026-03-31')), ('quartal', ('2026-03-01', '2026-03-31')), ('quartal', ('2026-01-01', '2026-03-31')),
                                          ('monat', ('2026-01-01', '2026-12-31'))])
def test_the_menu_row_is_what_the_one_helper_builds(db, kind, common):
    """Wie auf jeder Seite mit Zeitraum: Der Inhalt von ``.header3`` ist genau das, was ``period_filter_widget`` liefert – mit Monatsknöpfen der Art ``always`` und der
    Art im Zusatzparameter (bei ``monat`` fehlt er); die Auswahl „Anmeldezeitraum“ steht nicht dort, sondern im Inhalt."""
    own_company(db)
    page = page_of(db, 2026, 3, kind, *common)
    row = header3(page)
    assert row == period_filter_widget(*common, '/ustva', extra_params={'art': None if kind == 'monat' else 'quartal'}, months=MONTHS_ALWAYS, today=FIXED)
    for forbidden in ('<form', '<select', '<option', 'coloredButton', 'style=', 'Anzeigen'):
        assert forbidden not in row, forbidden
    assert ('art=quartal' in row) is (kind == 'quartal') and len(re.findall(r'>(\d{4})</button>', row)) == 5
    assert page.index('<form method="get" action="/ustva"') > page.index('<div class="rectRounded">')


def test_the_submenu_lists_the_voranmeldung_as_the_fifth_page(db):
    assert [key for key, _path, _label in REPORT_PAGES] == ['bwa', 'euer', 'susa', 'liquiditaet', 'ustva']
    assert REPORT_PAGES[-1] == ('ustva', '/ustva', 'USt-Voranmeldung')
    assert reports_submenu('ustva') == ('<a href="/bwa">BWA</a> | <a href="/euer">EÜR</a> | <a href="/susa">Summen- und Saldenliste</a> | '
                                        '<a href="/liquiditaet">Liquidität</a> | <span class="activePage">USt-Voranmeldung</span>')
    page = page_of(db, 2026, 3, 'monat')
    assert reports_submenu('ustva') in page and '<span class="activePage">Auswertungen</span>' in Header1('bwa')
    assert page.index('Auswertungen</span>') < page.index('<span class="activePage">USt-Voranmeldung</span>') < page.index("<div class='header3'>")
    for key, _path, _label in REPORT_PAGES[:-1]:
        assert '<span class="activePage">USt-Voranmeldung</span>' not in reports_submenu(key) and '<a href="/ustva">USt-Voranmeldung</a>' in reports_submenu(key)


@pytest.mark.parametrize('method, text, other', [('soll', USTVA_SOLL_TEXT, USTVA_UNSET_TEXT), (None, USTVA_UNSET_TEXT, USTVA_SOLL_TEXT)])
def test_without_ist_taxation_the_page_shows_one_fixed_sentence_and_no_number(db, monkeypatch, method, text, other):
    """Bei Soll-Versteuerung und ohne festgelegte Besteuerungsart steht nur der feste Satz da, dazu der Satz zum Kleinunternehmer; ``get_ustva`` läuft nicht (der
    Test lässt es scheitern), und es gibt keine Tabelle und keinen Knopf zum PDF."""
    if method:
        own_company(db, method)
    mask(db, 'Probe-Giro', 4400, '119.00', '2026-03-10', '19', '19.00')

    def refuse(*args, **kwargs):
        raise AssertionError('get_ustva darf nicht laufen')
    monkeypatch.setattr(Database, 'get_ustva', refuse)
    page = page_of(db, 2026, 3, 'quartal')
    assert html_lib.escape(text, quote=True) in page and html_lib.escape(other, quote=True) not in page
    assert html_lib.escape(USTVA_SMALL_BUSINESS_TEXT, quote=True) in page and 'class="hint warnColor"' in page
    for absent in ('bwaTable', 'reportTable', 'ustvaPdf', 'ustvaToggle', 'USTVA_DATA', '<script>\nvar', '19,00', '100,00', 'Nicht zugeordnet', 'input-tax', USTVA_INPUT_LINK_LABEL):
        assert absent not in page, absent
    assert 'Umsatzsteuer-Voranmeldung – 1. Quartal 2026 (01.01.2026 – 31.03.2026)' in page and reports_submenu('ustva') in page


def test_an_invalid_vat_method_in_the_books_counts_as_not_set(db):
    own_company(db)
    raw(db, "UPDATE Contacts SET VatMethod = 'IST' WHERE ContactType = 'own'")
    page = page_of(db, 2026, 3, 'monat')
    assert html_lib.escape(USTVA_UNSET_TEXT, quote=True) in page and 'bwaTable' not in page


def test_the_small_business_note_stands_with_the_ist_figures_only_when_4184_has_revenue(db):
    own_company(db)
    note = html_lib.escape(USTVA_SMALL_BUSINESS_TEXT, quote=True)
    assert note not in page_of(db, 2026, 3, 'monat')
    mask(db, 'Probe-Giro', 4184, '40.00', '2026-03-03')
    assert note in page_of(db, 2026, 3, 'monat') and note not in page_of(db, 2026, 4, 'monat')


def test_the_page_uses_no_inline_style_and_only_var_and_function(worlds):
    page = page_of(worlds['susa'], 2026, 3, 'quartal')
    own = page[page.index('<div class="rectRounded">'):page.index('<div id="app_confirm"')]
    assert ' style=' not in own and 'innerHTML' not in own
    scripts = Dom(page).scripts
    script = scripts[1]                                                     # hinter dem Skript der Menüzeile (gotoPeriod)
    assert 'gotoPeriod' in scripts[0] and script.startswith('\nvar USTVA_DATA = ')
    for forbidden in ('const ', 'let ', '=>', 'innerHTML', 'eval(', 'BWA_DATA', 'LIQUIDITY_DATA'):
        assert forbidden not in script, forbidden
    assert re.findall(r'^function (\w+)\(', script, flags=re.M) == ['ustvaPdf', 'ustvaSetGroup', 'ustvaToggle', 'ustvaToggleAll']
    assert 'data-ustva-parent' in script and 'ustva-icon-' in script and 'substring(11)' in script and len('ustva-icon-') == 11


def test_the_pdf_address_stands_only_in_the_script_block(worlds):
    for kind, month in (('monat', 3), ('quartal', 3)):
        page = page_of(worlds['susa'], 2026, month, kind)
        assert '/ustva/pdf' not in re.sub(r'<script>.*?</script>', '', page, flags=re.S)
        data = re.search(r'var USTVA_DATA = (.*?);\n', Dom(page).scripts[1], re.S).group(1)
        assert json.loads(data) == {'pdf': f'/ustva/pdf?year=2026&month=3&art={kind}'}


def test_the_accounts_are_closed_at_first_and_belong_to_their_line(worlds):
    dom = Dom(page_of(worlds['susa'], 2026, 3, 'quartal'))
    children = [attrs for tag, attrs in dom.tags if tag == 'tr' and 'child-row' in attrs.get('class', '')]
    assert children and all('hidden' in attrs and attrs['data-ustva-parent'] for attrs in children)
    parents = {attrs['data-ustva-parent'] for attrs in children}
    assert parents == {'kz81', 'kz86', 'kz66'}
    heads = {attrs['onclick'] for tag, attrs in dom.tags if tag == 'tr' and 'group-row' in attrs.get('class', '')}
    assert heads == {f"ustvaToggle('{key}')" for key in parents}
    icons = {attrs['id'] for tag, attrs in dom.tags if tag == 'span' and attrs.get('id', '').startswith('ustva-icon-')}
    assert icons == {f'ustva-icon-{key}' for key in parents}
    assert not [attrs for tag, attrs in dom.tags if tag == 'tr' and ('bwa-parent' in str(attrs) or 'liq-parent' in str(attrs))]


def test_names_with_markup_are_escaped(tmp_path):
    """Ein Kontoname mit Markup steht als Text im Kontendetail (Kz 81, Kz 66 und „Nicht zugeordnet“) – und ändert den Aufbau der Seite nicht."""
    pages = {}
    for kind, name in (('hostile', HOSTILE), ('benign', 'Harmloser Name')):
        database = Database(db_name=str(tmp_path / f'{kind}.db'))
        two_banks(database)
        own_company(database)
        for number in (4400, 6815, 4100):
            raw(database, 'UPDATE ChartOfAccounts SET Name = ? WHERE AccountNumber = ?', name, number)
        mask(database, 'Probe-Giro', 4400, '119.00', '2026-03-10', '19', '19.00')
        mask(database, 'Probe-Giro', 6815, '-59.50', '2026-03-12', '19', '-9.50')
        mask(database, 'Probe-Giro', 4100, '10.00', '2026-03-13')
        pages[kind] = page_of(database, 2026, 3, 'monat')
    assert HOSTILE not in pages['hostile'] and '<script>alert(1)</script>' not in pages['hostile']
    assert html_lib.escape(HOSTILE, quote=True) in pages['hostile']
    assert_same_structure(pages['hostile'], pages['benign'])
    figures, _reconciliation, unassigned = tables_of(pages['hostile'])
    assert f' | 4400 {HOSTILE} | 100,00 |  | 19,00' in figures and f' | 6815 {HOSTILE} |  |  | 9,50' in figures
    assert f'4100 {HOSTILE} | 1 | 10,00 | 0,00' in unassigned


def test_the_page_names_no_brand(worlds):
    for kind in ('monat', 'quartal'):
        text = visible_text(page_of(worlds['susa'], 2026, 3, kind)).lower()
        for brand in BRANDS:
            assert brand.lower() not in text, brand
    for text in (USTVA_SOLL_TEXT, USTVA_UNSET_TEXT, USTVA_PDF_NOT_IST_TEXT, USTVA_ROUNDING_TEXT, USTVA_RECON_TEXT, USTVA_DATE_TEXT, USTVA_INPUT_SHIFT_TEXT, USTVA_INPUT_LINK_LABEL,
                 LABEL_VAT_BOOKED, LABEL_ROUNDING_DIFFERENCE, *USTVA_FOOTER, *RECON_COLUMNS, *UNASSIGNED_REASONS.values()):
        assert not [brand for brand in BRANDS if brand.lower() in text.lower()]


# ═══ Adresse ══════════════════════════════════════════════════════════════════
def qs(**fields):
    return {name: value if isinstance(value, list) else [value] for name, value in fields.items()}


@pytest.mark.parametrize('query, common, expected', [
    (qs(art='quartal'), ('2026-03-01', '2026-03-31'), 'quartal'), (qs(art='monat'), ('2026-01-01', '2026-03-31'), 'monat'),
    (qs(), ('2026-01-01', '2026-03-31'), 'quartal'), (qs(), ('2026-04-01', '2026-06-30'), 'quartal'), (qs(), ('2026-03-01', '2026-03-31'), 'monat'),
    (qs(), ('2026-01-01', '2026-12-31'), 'monat'), (qs(), ('2026-02-01', '2026-04-30'), 'monat'),
    (qs(art='x'), ('2026-01-01', '2026-03-31'), 'quartal'), (qs(art='x'), ('2026-03-01', '2026-03-31'), 'monat'),
    (qs(art=['monat', 'quartal']), ('2026-01-01', '2026-03-31'), 'quartal'), (qs(art=['quartal', 'quartal']), ('2026-03-01', '2026-03-31'), 'monat'),
    (qs(art=''), ('2026-01-01', '2026-03-31'), 'quartal'), (qs(art='Quartal'), ('2026-03-01', '2026-03-31'), 'monat'), (qs(art='QUARTAL'), ('2026-01-01', '2026-03-31'), 'quartal'),
])
def test_the_kind_of_the_page_comes_from_the_address_or_the_period_and_never_complains(query, common, expected):
    assert read_kind(query, *common) == expected


@pytest.mark.parametrize('query, expected', [
    (qs(year='2026', month='3'), UstvaQuery(2026, 3, 'monat')), (qs(year='2026', month='03'), UstvaQuery(2026, 3, 'monat')),
    (qs(year='2026', month='3', art='monat'), UstvaQuery(2026, 3, 'monat')), (qs(year='2026', month='3', art='quartal'), UstvaQuery(2026, 3, 'quartal')),
    (qs(year='2026', month='12', art='quartal'), UstvaQuery(2026, 12, 'quartal')), (qs(year='2026', month='9', art='quartal'), UstvaQuery(2026, 9, 'quartal')),
    (qs(year='2026', month='6', art='quartal'), UstvaQuery(2026, 6, 'quartal')), (qs(year='2026', month='2'), UstvaQuery(2026, 2, 'monat')),
])
def test_the_address_of_the_pdf_is_read_strictly(query, expected):
    assert read_ustva_pdf_query(query) == (expected, None)


@pytest.mark.parametrize('query', [
    qs(), qs(year='2026'), qs(month='3'), qs(year='', month='3'), qs(year='2026', month=''), qs(year='02026', month='3'), qs(year='26', month='3'),
    qs(year='1899', month='3'), qs(year='3000', month='3'), qs(year='2026', month='0'), qs(year='2026', month='13'), qs(year='2026', month='001'),
    qs(year='2026', month='+3'), qs(year='2026', month='1.0'), qs(year='2026', month='-1'), qs(year='2026', month=' 3'), qs(year='２０２６', month='3'),
    qs(year=['2026', '2025'], month='3'), qs(year='2026', month=['3', '4']), qs(year=['2026', '2026'], month='3'),
    qs(year='2026', month='3', art='x'), qs(year='2026', month='3', art=''), qs(year='2026', month='3', art='Quartal'), qs(year='2026', month='3', art=['monat', 'monat']),
    qs(year='2026', month='3', art=['quartal', 'quartal']), qs(year='2026', month='3', art=['monat', 'quartal']),
    qs(year='2026', month='1', art='quartal'), qs(year='2026', month='2', art='quartal'), qs(year='2026', month='4', art='quartal'),
    qs(year='2026', month='5', art='quartal'), qs(year='2026', month='7', art='quartal'), qs(year='2026', month='8', art='quartal'),
    qs(year='2026', month='10', art='quartal'), qs(year='2026', month='11', art='quartal'),
])
def test_the_address_of_the_pdf_refuses_what_it_cannot_read_and_never_corrects_it(query):
    assert read_ustva_pdf_query(query) == (None, INVALID_PERIOD_ERROR) and INVALID_PERIOD_ERROR == 'Ungültiger Zeitraum.'


# ═══ Route ════════════════════════════════════════════════════════════════════
def ist_books(db):
    own_company(db)
    two_banks(db)
    mask(db, 'Probe-Giro', 4400, '119.00', '2026-03-10', '19', '19.00')
    mask(db, 'Probe-Giro', 6815, '-59.50', '2026-03-12', '19', '-9.50')
    mask(db, 'Probe-Giro', 4300, '107.00', '2026-05-12', '7', '7.00')
    mask(db, 'Probe-Giro', 4400, '119.00', '2025-05-12', '19', '19.00')


def test_the_page_answers_for_a_month_with_a_cookie_and_without_an_address_with_none(server_port, auto_login):
    ist_books(auto_login.db)
    response = get(server_port, '/ustva?from=2026-03-01&to=2026-03-31')
    assert response.status == 200 and response.headers['Content-Type'].startswith('text/html')
    assert response.headers.get_all('Set-Cookie') == ['period=2026-03-01..2026-03-31; Path=/; Max-Age=31536000; SameSite=Lax']
    assert response.headers.get_all('Cache-Control') == ['no-cache']
    assert 'Umsatzsteuer-Voranmeldung – März 2026 (01.03.2026 – 31.03.2026)' in response.text and '81 | ' in ' | '.join(' '.join(row) for row in tables_of(response.text))
    bare = get(server_port, '/ustva')
    assert bare.status == 200 and bare.headers.get('Set-Cookie') is None and 'Umsatzsteuer-Voranmeldung – ' in bare.text and 'Der gewählte Zeitraum' not in bare.text


def test_the_kind_decides_between_the_month_and_its_quarter(server_port, auto_login):
    ist_books(auto_login.db)
    quarter = get(server_port, '/ustva?from=2026-03-01&to=2026-03-31&art=quartal')
    assert quarter.status == 200 and 'Umsatzsteuer-Voranmeldung – 1. Quartal 2026 (01.01.2026 – 31.03.2026)' in quarter.text
    assert 'art=quartal' in header3(quarter.text) and quarter.headers.get_all('Set-Cookie') == ['period=2026-03-01..2026-03-31; Path=/; Max-Age=31536000; SameSite=Lax']
    # ein Zeitraum, der kein Kalendermonat ist, zeigt den Monat seines Endes – 2025, damit der laufende Monat ihn nie abschneidet (``period.period_month``)
    month = get(server_port, '/ustva?from=2025-01-01&to=2025-03-31&art=monat')
    assert 'Umsatzsteuer-Voranmeldung – März 2025 (01.03.2025 – 31.03.2025)' in month.text and 'art=' not in header3(month.text)
    # ein Kalenderquartal ohne ``art`` zeigt das Quartal
    derived = get(server_port, '/ustva?from=2025-04-01&to=2025-06-30')
    assert 'Umsatzsteuer-Voranmeldung – 2. Quartal 2025 (01.04.2025 – 30.06.2025)' in derived.text and 'art=quartal' in header3(derived.text)
    for query in ('art=x', 'art=monat&art=quartal', 'art=', 'art=Quartal'):
        page = get(server_port, f'/ustva?from=2026-03-01&to=2026-03-31&{query}')
        assert page.status == 200 and 'Umsatzsteuer-Voranmeldung – März 2026' in page.text and 'ungültig' not in page.text.lower(), query


def test_the_page_and_the_pdf_write_nothing_into_the_books(server_port, auto_login):
    """Die Seite und das PDF sind GET-Routen, die nur lesen: Datenbank und Datenordner sind danach unverändert. Die Seite setzt – wie jede Seite mit Zeitraum – das
    Cookie des gemeinsamen Zeitraums, wenn der aus der Adresse kam; das PDF setzt nie eines. Das ist der Nachweis für die Positivliste des Diagnose-MCP (``/ustva``)."""
    ist_books(auto_login.db)
    before_db, before_tree = dump(auto_login.db.db_name), tree(userctx.DATA_ROOT)
    cookie = ['period=2026-03-01..2026-03-31; Path=/; Max-Age=31536000; SameSite=Lax']
    for path, cookies in (('/ustva', []), ('/ustva?from=2026-03-01&to=2026-03-31', cookie), ('/ustva?from=2026-03-01&to=2026-03-31&art=quartal', cookie),
                          ('/ustva?year=x', []), ('/ustva?year=2026&month=1', []), ('/ustva?from=x&to=y', []), ('/ustva?art=quartal', [])):
        response = get(server_port, path)
        assert response.status == 200, path
        assert (response.headers.get_all('Set-Cookie') or []) == cookies, path
    for path in ('/ustva/pdf?year=2026&month=3', '/ustva/pdf?year=2026&month=3&art=quartal', '/ustva/pdf?year=bad', '/ustva/pdf?year=2026&month=2&art=quartal',
                 '/ustva/pdf?from=2026-03-01&to=2026-03-31'):
        response = get(server_port, path)
        assert response.headers.get('Set-Cookie') is None, path
        assert response.status in (200, 400), path
    assert dump(auto_login.db.db_name) == before_db
    assert tree(userctx.DATA_ROOT) == before_tree


def test_the_routes_are_plain_get_pages_without_an_action_or_json_entry():
    from server import app
    for name in ('_ACTION_PATHS', '_GENERATE_PATHS', '_JSON_PATHS', '_POST_ONLY_JSON_PATHS', '_SEARCH_PATHS', '_UPLOAD_PATHS', '_LOCK_FREE_ROUTES'):
        for route in ('/ustva', '/ustva/pdf', '/ustva/input-tax'):
            assert route not in getattr(app, name), (name, route)


def test_the_pdf_of_a_firm_that_is_not_on_actual_taxation_is_refused(server_port, auto_login):
    db = auto_login.db
    two_banks(db)
    mask(db, 'Probe-Giro', 4400, '119.00', '2026-03-10', '19', '19.00')
    for method in (None, 'soll'):
        if method:
            own_company(db, method)
        response = get(server_port, '/ustva/pdf?year=2026&month=3')
        assert response.status == 400 and response.text == USTVA_PDF_NOT_IST_TEXT == 'Die Umsatzsteuer-Voranmeldung gibt es nur bei Ist-Versteuerung.'
        assert response.headers['Content-Type'] == 'text/plain; charset=utf-8' and response.headers.get('Set-Cookie') is None
        page = get(server_port, '/ustva?from=2026-03-01&to=2026-03-31')
        assert page.status == 200 and 'ustvaPdf' not in page.text
    assert get(server_port, '/ustva/pdf?year=2026&month=13').text == 'Ungültiger Zeitraum.'                  # die Adresse wird zuerst gelesen


# ═══ Diagnose-MCP ═════════════════════════════════════════════════════════════
def _mcp():
    spec = importlib.util.spec_from_file_location('mcp_ubuchhaltung_ustva', TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_mcp_may_read_the_page_but_never_the_pdf():
    """Die Seite schreibt nichts (Nachweis: ``test_the_page_and_the_pdf_write_nothing_into_the_books``), das PDF ist ein Dokument: nur die Seite steht in der Positivliste."""
    mcp = _mcp()
    for path in ('/ustva', '/ustva?art=quartal', '/ustva?from=2026-10-01&to=2026-10-31&art=monat', '/ustva?date_from=2026-10-01&date_to=2026-10-31'):
        assert mcp.check_page_path(path) == path
    assert mcp._PAGE_ALLOWLIST['/ustva'] == frozenset({'art', 'from', 'to', 'date_from', 'date_to'}) and '/ustva/pdf' not in mcp._PAGE_ALLOWLIST
    for path in ('/ustva/pdf?year=2026&month=10', '/ustva/pdf', '/Ustva', '/ustva/', '/ustva?variant=jahr', '/ustva?year=2026&month=3'):
        with pytest.raises(ValueError):
            mcp.check_page_path(path)
