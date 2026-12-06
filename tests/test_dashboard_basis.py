# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die drei Grundlagen der Zahlen des Dashboards (``server/pages_dashboard.py``: ``BASES``; Regel ``docs/regeln/auswertungen.md``).

* ``valid_basis``: ein Schlüssel oder ein ``Basis`` ist diese Grundlage, alles andere ``DEFAULT_BASIS`` (= ``GELD``), nie ein Fehler.
* ``GELD`` ändert nichts: dieselbe Seite wie ohne Angabe oder mit einem ungültigen Wert.
* ``EUER``: Einnahmen und Ausgaben der EÜR (Ausgaben samt „Sonstige Ausgaben“), Privat aus den Kontobewegungen; Monate, Vorjahr und
  Jahre rechnen sich aus denselben Zeilen wie die EÜR. Ein Anlagekauf zählt über die Abschreibung, nicht mit dem Kaufpreis.
* ``BWA``: Erlöse, Kosten und der Rest bis zum Ergebnis, je Monat gleich den Zeilen der Auswertung.
* Texte: kein „Privat“, „Saldo“ oder „Zahlungseingänge“ dort, wo sie nicht stimmen; kein „Überschuss“ außer in
  „Einnahmenüberschussrechnung“; der Hinweis über den Kästen nur auf ``EUER`` und ``BWA``.
* Jede Ansicht auf jeder Grundlage rendert in jedem Randfall, rein lesend und maskiert; die Seite liest je Zeitraum einmal.
* Die Mobile Startseite folgt der Grundlage.
* Die Einstellung: Handler, gespeicherter Müll, gelöschte Tabelle, ``set_settings``, HTTP.

Alle Namen, Nummern und Beträge sind erfunden.
"""
import dataclasses
import html as html_lib
import re
import sqlite3
from contextlib import closing
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

import pytest

import auth
from demo import seed as demo_seed
import userctx
from db import Database
from db.bwa import BwaSummary, summary as bwa_summary
from db.euer import euer_statement
from db.reporting import bank_skr_numbers
from db.settings import SETTING_DASHBOARD_BASIS, SETTING_DASHBOARD_VIEW
from money import fmt_eur, from_minor, to_minor
from server.handlers import handle_add_transaction, handle_set_dashboard_view
from server.pages_dashboard import (
    BASES, BASIS_CHANGE_NOTE, BASIS_FILTER_NOTE, BASIS_POSITIVE_NOTE, OTHER_PAYMENTS, BWA, DEFAULT_BASIS, EUER, GELD, VIEW_INVALID, VIEW_SAVED, VIEWS, Basis, PageDashboard, Pots,
    load_dashboard_data, previous_period, stored_basis, stored_view, valid_basis,
)
from server.pages_masterdata import PageMasterData
from server.pages_mobile import PageMobileHome
from tests.document_helpers import make_books
from tests.entry_form_helpers import D1, D2, bank_account, cash_account_id, coa, execute
from tests.http_client import get, post

TODAY = date(2026, 6, 15)
DEMO_TODAY = date(2026, 11, 3)
HOSTILE = '<img src=x onerror=alert(1)>'
NUMBERS = sorted(VIEWS)
PATH = '/masterdata/dashboard-view'
NOTE_OPEN = '<a class="dashInfo"'                     # das Info-Zeichen eines Kastens: Der Hinweis zur Grundlage ist sein Hinweistext


def dump(db):
    with closing(sqlite3.connect(db.db_name)) as conn:
        return list(conn.iterdump())


def body(content):
    """Der Inhalt einer Ansicht: vom Raster bis vor das Skript der Kontenauswahl."""
    start = content.index('<div class="grid4Cols gridMain dashView')
    return content[start:content.index('<script>', start)]


def without_info(content):
    """Der Inhalt ohne die Info-Zeichen der Kästen (ihr Hinweistext nennt Wörter, die sonst nirgends stehen sollen)."""
    return re.sub(re.escape(NOTE_OPEN) + '.*?</a>', '', body(content), flags=re.S)


def before_the_euer_box(content):
    """Der Inhalt ohne die Info-Zeichen und ohne den EÜR-Kasten (er hat seine eigenen Spalten und Wörter)."""
    return without_info(content).split('<h3>Einnahmen&uuml;berschussrechnung')[0]


# ── Bestände ────────────────────────────────────────────────────────────────────────────────────────────────────────

def _tax(gross, rate):
    return (Decimal(gross) * rate / (100 + rate)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def mask(db, account, number, gross, day, rate=None):
    form = {'transaction_id': ['0'], 'date': [day], 'amount': [gross], 'currency': ['EUR'], 'account': [str(account)],
            'coa_id': [str(coa(db, number))]}
    if rate:
        form.update({'tax_rate': [str(rate)], 'tax_amount': [str(_tax(gross, rate))]})
    assert handle_add_transaction(db, form)[0] == 303


def standalone(db, number, counter, amount, day, account_id=None):
    return db.insert_booking(day, Decimal(amount), account_id=account_id, coa_id=coa(db, number), counter_coa_id=coa(db, counter),
                             booking_type='entry')


def giro_child(db, giro, number, counter, amount, day):
    """Eine Bankbewegung mit EINEM Buchungssatz (Konto, Gegenkonto)."""
    bank = db.insert_booking(day, Decimal(amount), account_id=giro, booking_type='bank')
    db.insert_booking(day, Decimal(amount), coa_id=coa(db, number), counter_coa_id=coa(db, counter), booking_type='entry',
                      parent_booking_id=bank)


def build_small(db):
    """Ein kleiner Bestand über zwei Jahre: Eingänge mit 19 % und 7 %, Ausgaben, Privatentnahme, AfA, Kassensatz, dazu Zahlungen auf
    einem Konto unter „Sonstige Ausgaben“ (3160: Tilgungen in beiden Jahren)."""
    giro, tages, kasse = bank_account(db, 'Giro-Eins', 1800), bank_account(db, 'Tages-Zwei', 1810), cash_account_id(db)
    mask(db, giro, 4400, '119.00', '2025-02-10', 19)
    mask(db, giro, 6815, '-59.50', '2025-03-05', 19)
    mask(db, giro, 2100, '-100.00', '2025-11-20')
    mask(db, giro, 4400, '1190.00', '2026-01-15', 19)
    mask(db, tages, 4300, '107.00', '2026-02-03', 7)
    mask(db, giro, 6815, '-238.00', '2026-02-17', 19)
    mask(db, giro, 2100, '-150.00', '2026-03-05')
    mask(db, giro, 6815, '-75.00', '2026-05-02')
    standalone(db, 6220, 520, '600.00', '2026-06-30')                      # AfA
    standalone(db, 6815, 1600, '-12.00', '2026-04-09')                     # Satz auf der Kasse
    mask(db, giro, 1810, '-100.00', '2026-03-02')                          # Spiegel zwischen eigenen Konten
    mask(db, tages, 1800, '100.00', '2026-03-03')
    mask(db, giro, 3160, '-40.00', '2025-06-10')                           # nicht im Ergebnis der EÜR: eigene Zeile
    mask(db, giro, 3160, '-40.00', '2026-04-10')
    mask(db, giro, 3160, '-40.00', '2026-05-11')
    return SimpleNamespace(db=db, giro=giro, tages=tages, kasse=kasse)


def _module_db(tmp_path_factory, name):
    root = tmp_path_factory.mktemp(name)
    patch = pytest.MonkeyPatch()
    patch.setattr(userctx, 'DATA_ROOT', str(root / 'data'))
    patch.setattr(auth, 'AUTH_DB', str(root / 'data' / 'auth.db'))
    userctx._mode_cache.clear()
    return root, patch


@pytest.fixture(scope='module')
def small(tmp_path_factory):
    root, patch = _module_db(tmp_path_factory, 'basis_small')
    try:
        world = build_small(Database(str(root / 'small.db')))
    finally:
        patch.undo()
        userctx._mode_cache.clear()
    return world


@pytest.fixture(scope='module')
def empty(tmp_path_factory):
    root, patch = _module_db(tmp_path_factory, 'basis_empty')
    try:
        db = Database(str(root / 'empty.db'))
    finally:
        patch.undo()
        userctx._mode_cache.clear()
    return db


@pytest.fixture(scope='module')
def demo_db(tmp_path_factory):
    root, patch = _module_db(tmp_path_factory, 'basis_demo')
    try:
        db = Database(str(root / 'demo.db'))
        db.load_test_seed_data(include_invoices=False, include_dated=False)
        demo_seed.load_demo_scenario(db, today=DEMO_TODAY, profile='test')
    finally:
        patch.undo()
        userctx._mode_cache.clear()
    return db


# ── valid_basis ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_default_basis_is_the_money_movements():
    assert DEFAULT_BASIS is GELD and set(BASES) == {'geld', 'euer', 'bwa'}
    assert all(BASES[key].key == key for key in BASES) and BASES['geld'] is GELD and BASES['euer'] is EUER and BASES['bwa'] is BWA


@pytest.mark.parametrize('basis', [GELD, EUER, BWA], ids=lambda basis: basis.key)
def test_a_key_and_a_basis_object_are_that_basis(basis):
    assert valid_basis(basis.key) is basis and valid_basis(basis) is basis


def test_any_basis_object_is_returned_as_it_is():
    own = dataclasses.replace(EUER, key='eigen')

    assert valid_basis(own) is own


@pytest.mark.parametrize('value', [None, '', 'GELD', 'Euer', ' euer', 'euer ', 'euer\n', 1, 0, True, False, 1.5, b'euer', ['euer'], ('euer',),
                                   {'euer': 1}, HOSTILE, 'x' * 500, object()])
def test_anything_else_is_the_default_basis(value):
    assert valid_basis(value) is DEFAULT_BASIS


# ── GELD ändert nichts ──────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('view', NUMBERS)
@pytest.mark.parametrize('filtered', [False, True], ids=['alle-Konten', 'ein-Konto'])
def test_the_money_basis_changes_nothing_on_the_page(small, view, filtered):
    accounts = [small.giro] if filtered else None
    plain = PageDashboard(small.db, D1, D2, accounts, view=view, today=TODAY)

    for basis in (None, 'geld', GELD, 'unsinn', HOSTILE, 7):
        assert PageDashboard(small.db, D1, D2, accounts, view=view, today=TODAY, basis=basis) == plain, basis
    assert NOTE_OPEN not in plain


def test_the_data_without_a_basis_is_the_money_movements(small):
    data = load_dashboard_data(small.db, D1, D2, None, TODAY)

    assert data.basis is GELD and data.basis_total is None and data.total.balance == to_minor(Decimal(data.totals['balance']))
    assert load_dashboard_data(small.db, D1, D2, None, TODAY, basis='geld').basis_total is None
    assert load_dashboard_data(small.db, D1, D2, None, TODAY, basis='unsinn').basis is GELD


# ── EUER und BWA gegen die Auswertungen ─────────────────────────────────────────────────────────────────────────────

def spans_of(date_from, date_to):
    """Die Monate eines Zeitraums als ``(von, bis)``, an den Rändern beschnitten."""
    year, number = int(date_from[:4]), int(date_from[5:7])
    out = []
    while (year, number) <= (int(date_to[:4]), int(date_to[5:7])):
        first = f'{year:04d}-{number:02d}-01'
        last = f'{year:04d}-{number:02d}-{(date(year + (number == 12), number % 12 + 1, 1) - date.resolution).day:02d}'
        out.append((max(first, date_from), min(last, date_to)))
        year, number = (year + 1, 1) if number == 12 else (year, number + 1)
    return out


def euer_pots(db, first, last, ids, banks, private):
    statement = euer_statement(db.get_euer_data(first, last, ids), banks)
    return Pots(statement.income_sum, statement.expense_sum, private, statement.other_sum)


def the_euer_basis_equals_the_euer(db, date_from, date_to, ids, today):
    banks = bank_skr_numbers(db.fetch_accounts())
    data = load_dashboard_data(db, date_from, date_to, ids, today, basis=EUER)
    geld = load_dashboard_data(db, date_from, date_to, ids, today, basis=GELD)
    statement = euer_statement(db.get_euer_data(date_from, date_to, ids), banks)

    assert data.basis is EUER and data.total == data.basis_total
    assert data.total.income == data.statement.income_sum == statement.income_sum
    assert data.total.expense == data.statement.expense_sum and data.total.operating == data.statement.result
    assert data.total.private == geld.total.private and data.total.transfers == data.statement.other_sum
    assert len(data.months) == len(spans_of(date_from, date_to))
    for (label, pots), (_, cash), (first, last) in zip(data.months, geld.months, spans_of(date_from, date_to)):
        assert pots == euer_pots(db, first, last, ids, banks, cash.private), (label, first, last)
    for key in ('income', 'expense', 'private', 'transfers'):
        assert sum(getattr(pots, key) for _, pots in data.months) == getattr(data.total, key), key

    earlier = previous_period(date_from, date_to)
    assert (data.prev_total is None) == (geld.prev_total is None) and (data.prev_months is None) == (geld.prev_months is None)
    if data.prev_months is not None:
        assert data.prev_total == euer_pots(db, *earlier, ids, banks, geld.prev_total.private)
        for (_, pots), (_, cash), (first, last) in zip(data.prev_months, geld.prev_months, spans_of(*earlier)):
            assert pots == euer_pots(db, first, last, ids, banks, cash.private), (first, last)
        for key in ('income', 'expense', 'private', 'transfers'):
            assert sum(getattr(pots, key) for _, pots in data.prev_months) == getattr(data.prev_total, key), key
    cash_years = dict(geld.years)
    assert data.years
    for year, pots in data.years:
        assert pots == euer_pots(db, f'{year}-01-01', f'{year}-12-31', ids, banks, cash_years.get(year, Pots()).private), year
    return data


@pytest.mark.parametrize('case', ['Jahr', 'Konto', 'Jahreswechsel', 'mehrere-Jahre', 'Teilmonat', 'Tag'])
def test_the_euer_basis_is_the_euer_of_the_small_stock(small, case):
    date_from, date_to, ids = {
        'Jahr': (D1, D2, None), 'Konto': (D1, D2, [small.giro]), 'Jahreswechsel': ('2025-07-01', '2026-06-30', None),
        'mehrere-Jahre': ('2024-01-01', '2026-12-31', None), 'Teilmonat': ('2026-02-10', '2026-03-20', None),
        'Tag': ('2026-02-17', '2026-02-17', None)}[case]

    data = the_euer_basis_equals_the_euer(small.db, date_from, date_to, ids, TODAY)

    if case == 'Jahr':
        assert data.total.income == to_minor(Decimal('1297.00'))      # brutto wie die EÜR: 1190 + 107


@pytest.mark.parametrize('ids', [None, 'alle'], ids=['ohne-Filter', 'alle-Konten'])
def test_the_euer_basis_is_the_euer_of_the_demo_stock(demo_db, ids):
    accounts = None if ids is None else [row[0] for row in demo_db.fetch_accounts()]

    the_euer_basis_equals_the_euer(demo_db, D1, D2, accounts, DEMO_TODAY)


def test_the_owner_case_a_bought_asset_counts_with_its_depreciation_only(tmp_db):
    """Anlage über die Bank gekauft (30.000), Abschreibung 5.000: auf den Geldbewegungen stehen die 30.000 in den Ausgaben, auf der EÜR
    nur die 5.000. Ein Jahr mit nur einer Abschreibung steht auf der EÜR in den Jahren, auf den Geldbewegungen nicht."""
    giro = bank_account(tmp_db, 'Giro-Eins', 1800)
    mask(tmp_db, giro, 4400, '1190.00', '2026-01-15', 19)
    giro_child(tmp_db, giro, 520, 1800, '-30000.00', '2026-02-10')
    standalone(tmp_db, 6220, 520, '5000.00', '2026-12-31')
    standalone(tmp_db, 6220, 520, '700.00', '2027-12-31')                   # ein Jahr nur mit AfA, kein Geldfluss

    geld = load_dashboard_data(tmp_db, D1, D2, None, TODAY, basis=GELD)
    euer = load_dashboard_data(tmp_db, D1, D2, None, TODAY, basis=EUER)

    assert geld.total.expense == to_minor(Decimal('-30000.00')) and euer.total.expense == to_minor(Decimal('-5000.00'))
    assert euer.total.income == geld.total.income == to_minor(Decimal('1190.00'))
    assert [year for year, _ in geld.years] == [2026] and [year for year, _ in euer.years] == [2026, 2027]
    assert dict(euer.years)[2027] == Pots(0, to_minor(Decimal('-700.00')), 0, 0)
    assert '-30.000,00' in body(PageDashboard(tmp_db, D1, D2, view=2, today=TODAY, basis=GELD))
    assert '-30.000,00' not in body(PageDashboard(tmp_db, D1, D2, view=2, today=TODAY, basis=EUER))


@pytest.mark.parametrize('which', ['klein', 'demo'])
def test_the_bwa_basis_is_the_bwa_per_month(small, demo_db, which):
    db, today, year = (small.db, TODAY, 2026) if which == 'klein' else (demo_db, DEMO_TODAY, 2026)

    data = load_dashboard_data(db, D1, D2, None, today, basis=BWA)

    assert data.basis is BWA and len(data.months) == 12 and data.total.transfers == 0
    assert data.total.balance == data.statement.result
    for number, (label, pots) in enumerate(data.months, 1):
        report = db.get_bwa(year, number, 'jahr')
        assert pots.income == report.line('total_revenue').values['month'], label
        assert -pots.expense == report.line('total_costs').values['month'], label
        assert pots.balance == report.line('result').values['month'], label
        assert pots.transfers == 0
    assert any(pots.income for _, pots in data.months)
    if data.prev_months is not None:
        for number, (label, pots) in enumerate(data.prev_months, 1):
            report = db.get_bwa(year - 1, number, 'jahr')
            assert (pots.income, -pots.expense, pots.balance) == tuple(
                report.line(key).values['month'] for key in ('total_revenue', 'total_costs', 'result')), label


def test_the_bwa_summary_adds_up_and_empty_rows_give_nothing(small):
    banks = bank_skr_numbers(small.db.fetch_accounts())
    for first, last in spans_of(D1, D2) + [(D1, D2)]:
        figures = bwa_summary(small.db.get_euer_data(first, last), banks)
        assert figures.revenue - figures.costs + figures.rest == figures.result, (first, last)
    year = bwa_summary(small.db.get_euer_data(D1, D2), banks)
    assert year.result == euer_statement(small.db.get_euer_data(D1, D2), banks).result and year.revenue > 0
    assert bwa_summary([], banks) == BwaSummary(0, 0, 0) and bwa_summary([], banks).rest == 0
    assert bwa_summary([], set()) == BwaSummary(0, 0, 0)


# ── Texte ───────────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('view', NUMBERS)
@pytest.mark.parametrize('filtered', [False, True], ids=['alle-Konten', 'ein-Konto'])
def test_the_bwa_speaks_of_no_withdrawals_and_no_balance(small, view, filtered):
    content = before_the_euer_box(PageDashboard(small.db, D1, D2, [small.giro] if filtered else None, view=view, today=TODAY, basis=BWA))

    for word in ('Privat', 'ntnahme', 'ntnommen', 'Saldo', 'Zahlungseing'):
        assert word not in content, word
    assert 'Ergebnis' in content and 'Erlöse' in content


@pytest.mark.parametrize('view', NUMBERS)
def test_the_euer_basis_speaks_of_no_payments_received_and_no_balance(small, view):
    content = before_the_euer_box(PageDashboard(small.db, D1, D2, view=view, today=TODAY, basis=EUER))

    assert 'Zahlungseing' not in content and 'Saldo' not in content
    assert 'Privatentnahmen' in content and 'Betriebseinnahmen' in content


@pytest.mark.parametrize('view', NUMBERS)
@pytest.mark.parametrize('basis', [GELD, EUER, BWA], ids=lambda basis: basis.key)
def test_nothing_is_called_a_surplus_but_the_euer_itself(small, view, basis):
    content = body(PageDashboard(small.db, D1, D2, view=view, today=TODAY, basis=basis))
    content = content.replace('Einnahmenüberschussrechnung', '').replace('Einnahmen&uuml;berschussrechnung', '')

    assert 'Überschuss' not in content and '&Uuml;berschuss' not in content and 'berschuss:' not in content


@pytest.mark.parametrize('view', NUMBERS)
@pytest.mark.parametrize('basis', [GELD, EUER, BWA], ids=lambda basis: basis.key)
def test_the_note_on_the_basis_is_the_tooltip_of_an_info_sign_in_the_boxes_for_euer_and_bwa_only(small, view, basis):
    """Kein Absatz über den Kästen: Der Hinweis zur Grundlage steht als Hinweistext eines Info-Zeichens oben rechts in jedem Kasten, dessen
    Zahlen von der Grundlage abhängen – nicht im EÜR-Kasten, und auf den Kontobewegungen gar nicht. Ein Klick führt zu den Stammdaten."""
    whole = PageDashboard(small.db, D1, D2, view=view, today=TODAY, basis=basis)
    page, filtered = body(whole), body(PageDashboard(small.db, D1, D2, [small.giro], view=view, today=TODAY, basis=basis))

    assert '<p class="hint box4">' not in whole and 'Grundlage: ' not in without_info(whole)
    if basis is GELD:
        assert NOTE_OPEN not in page and NOTE_OPEN not in filtered and 'dashInfo' not in whole
        return

    def sign(note):
        shown = html_lib.escape(f'{note} {BASIS_CHANGE_NOTE}')
        return f'{NOTE_OPEN} href="/masterdata" title="{shown}" aria-label="{shown}">i</a></h3>'

    boxes = [box for box in page.split('<div class="rectRounded')[1:] if '<h3>' in box]
    own = [box for box in boxes if '<h3>Einnahmen&uuml;berschussrechnung' not in box and 'Noch keine Bewegungen' not in box]
    assert len(own) >= 2 and page.count(NOTE_OPEN) == page.count(sign(basis.note)) == len(own)
    assert all(box.count(sign(basis.note)) == 1 for box in own)                              # jeder solche Kasten trägt genau eins
    assert html_lib.escape(BASIS_FILTER_NOTE) not in page
    assert filtered.count(sign(basis.note + ' ' + BASIS_FILTER_NOTE)) == filtered.count(NOTE_OPEN) >= 2


@pytest.mark.parametrize('view', NUMBERS)
@pytest.mark.parametrize('basis', [GELD, EUER, BWA], ids=lambda basis: basis.key)
def test_the_overview_names_its_basis_in_the_heading(small, view, basis):
    """Die Übersicht (in der Ansicht „Monatstabelle“ die Tabelle nach Monaten) sagt in ihrer Überschrift, woraus sie rechnet."""
    page = without_info(PageDashboard(small.db, D1, D2, view=view, today=TODAY, basis=basis))
    label = {'geld': 'Geldbewegungen', 'euer': 'E&Uuml;R', 'bwa': 'BWA'}[basis.key]
    suffix = ' nach Monaten' if view == 2 else ''

    assert page.count(f'<h3>&Uuml;bersicht 2026{suffix} &ndash; {label}</h3>') == 1 and page.count('<h3>&Uuml;bersicht') == 1


def test_the_other_payments_get_a_line_in_all_years_of_the_lines_view_only(tmp_db):
    """Die sonstigen Zahlungen der Grundlage EÜR bekommen eine eigene Linie – nur in „Alle Jahre“ der Ansicht „Linien mit Vorjahr“, nur
    mit einem Wert, und nie auf einer anderen Grundlage (die Überträge der Kontobewegungen bleiben ohne Linie)."""
    giro, tages = bank_account(tmp_db, 'Giro-Acht', 1800), bank_account(tmp_db, 'Tages-Neun', 1810)
    mask(tmp_db, giro, 4400, '1190.00', '2025-02-10', 19)
    mask(tmp_db, giro, 4400, '595.00', '2026-02-10', 19)
    mask(tmp_db, giro, 1810, '-70.00', '2026-03-02')                      # ein Übertrag ohne Gegenseite: vierter Topf der Kontobewegungen

    def years_box(basis, view=4):
        page = body(PageDashboard(tmp_db, D1, D2, view=view, today=TODAY, basis=basis))
        box = page[page.index('<h3>Alle Jahre'):]
        return box[:box.index('</div></div></div>')]

    key = f'<span><i class="dashKey dashKey-line {EUER.moved_css}"></i>{EUER.moved_short}</span>'
    assert EUER.moved_css == 'dashNeutral' and GELD.moved_css == BWA.moved_css == ''
    assert key not in years_box(EUER) and years_box(EUER).count('<polyline class="dashLine ') == 3     # ohne Wert keine vierte Linie

    mask(tmp_db, giro, 3160, '-500.00', '2025-05-05')
    mask(tmp_db, giro, 3160, '-300.00', '2026-04-02')
    box = years_box(EUER)

    assert box.count(key) == 1 and box.count('<polyline class="dashLine ') == 4
    assert box.count(f'<polyline class="dashLine {EUER.moved_css}"') == 1
    for basis in (GELD, BWA):
        assert years_box(basis).count('<polyline class="dashLine ') == 3 and 'dashKey-line dashNeutral' not in years_box(basis)
    for view in (1, 2, 3):
        page = PageDashboard(tmp_db, D1, D2, view=view, today=TODAY, basis=EUER)
        assert key not in page and f'<polyline class="dashLine {EUER.moved_css}"' not in page.split('<h3>Alle Jahre')[-1]


def test_the_small_stock_carries_other_payments_so_the_comparisons_above_see_them(small):
    data = load_dashboard_data(small.db, D1, D2, None, TODAY, basis=EUER)

    assert data.statement.other_sum == to_minor('-80.00') == data.total.transfers
    assert data.prev_total.transfers == to_minor('-40.00')
    assert [pots.transfers for _, pots in data.months][3:5] == [to_minor('-40.00')] * 2


def test_a_loan_paid_out_is_neither_income_nor_less_expense_but_a_line_of_its_own(tmp_db):
    """Ein Zufluss auf einem Konto unter „Sonstige Ausgaben“ (ein ausgezahltes Darlehen auf 3160) und seine Tilgung: Einnahmen und
    Ausgaben bleiben die der EÜR, die Zwischensumme ihr Ergebnis; der Saldo der sonstigen Konten steht mit Vorzeichen in der eigenen
    Zeile – in jeder Ansicht, gedämpft und ohne Balken – und zählt in der Summe mit. Auf den anderen Grundlagen gibt es die Zeile nicht."""
    giro = bank_account(tmp_db, 'Giro-Drei', 1800)
    mask(tmp_db, giro, 4400, '1190.00', '2026-01-15', 19)
    mask(tmp_db, giro, 6815, '-119.00', '2026-02-17', 19)
    row = html_lib.escape(OTHER_PAYMENTS)
    assert row not in without_info(PageDashboard(tmp_db, D1, D2, today=TODAY, basis=EUER))

    mask(tmp_db, giro, 3160, '5000.00', '2026-03-02')
    mask(tmp_db, giro, 3160, '-300.00', '2026-04-02')
    data = load_dashboard_data(tmp_db, D1, D2, None, TODAY, basis=EUER)
    statement = data.statement

    assert statement.other_sum == to_minor('4700.00') == data.total.transfers
    assert data.total.income == statement.income_sum == to_minor('1190.00')
    assert data.total.expense == statement.expense_sum == to_minor('-119.00') and data.total.operating == statement.result
    assert data.total.balance == statement.result + data.total.private + to_minor('4700.00')
    assert [pots.transfers for _, pots in data.months][2:4] == [to_minor('5000.00'), to_minor('-300.00')]
    assert all(pots.income >= 0 >= pots.expense for _, pots in data.months)
    for view in NUMBERS:
        page = PageDashboard(tmp_db, D1, D2, view=view, today=TODAY, basis=EUER)
        boxes = without_info(page)
        assert row in boxes and 'Ergebnis der EÜR' in boxes
        assert EUER.balance in boxes or EUER.balance.replace('ü', '&uuml;') in boxes
        assert 'bertr&auml;ge zwischen' not in boxes and 'Überträge zwischen' not in boxes
        assert html_lib.escape(BASIS_POSITIVE_NOTE.format(name=EUER.short[1])) not in page
        for basis in (GELD, BWA):
            assert OTHER_PAYMENTS not in PageDashboard(tmp_db, D1, D2, view=view, today=TODAY, basis=basis)


def test_the_other_payments_carry_their_own_name_wherever_the_fourth_pot_stands(tmp_db):
    """Hinweistext der Diagramme, Spalte in „Alle Jahre“, Legende der Ansicht „Monatstabelle“, Kennzahl der mobilen Startseite: überall
    der Name der Grundlage, nirgends „Überträge“ – und die Zeilen von „Alle Jahre“ gehen mit der Spalte auf."""
    giro = bank_account(tmp_db, 'Giro-Fünf', 1800)
    mask(tmp_db, giro, 4400, '1190.00', '2026-01-15', 19)
    mask(tmp_db, giro, 2100, '-200.00', '2026-02-03')
    mask(tmp_db, giro, 3160, '5000.00', '2026-03-02')
    mask(tmp_db, giro, 3160, '-300.00', '2026-04-02')
    data = load_dashboard_data(tmp_db, D1, D2, None, TODAY, basis=EUER)

    lines = PageDashboard(tmp_db, D1, D2, view=4, today=TODAY, basis=EUER)
    assert f'{EUER.moved_short}: ' in lines and 'Überträge: ' not in lines and '&Uuml;bertr' not in lines

    table = PageDashboard(tmp_db, D1, D2, view=2, today=TODAY, basis=EUER)
    years = table[table.index('<h3>Alle Jahre'):]
    years = years[:years.index('</table>')]
    assert f'<th class="num hint">{EUER.moved_short}</th>' in years and 'bertr' not in table
    assert html_lib.escape(EUER.taken_moved) in table and 'entnommen und übertragen' not in table
    year, pots = data.years[-1]
    assert year == 2026 and pots.operating + pots.private + pots.transfers == pots.balance and pots.transfers == to_minor('4700.00')
    row = years[years.index('<td>2026'):]
    row = row[:row.index('</tr>')]
    shown = [int(cell.replace('.', '').replace('−', '-')) for cell in re.findall(r'<td class="num[^"]*">(-?[0-9.]+)', row)]
    assert shown == [1190, 0, 1190, -200, 4700, 5690], shown             # Einnahmen, Ausgaben, Ergebnis, Privat, Sonstige, Summe

    tmp_db.set_setting(SETTING_DASHBOARD_BASIS, 'euer')
    mobile = PageMobileHome(tmp_db, 2026, TODAY)
    assert html_lib.escape(OTHER_PAYMENTS) in mobile and 'Ergebnis der EÜR' in mobile and 'bertr' not in mobile
    assert EUER.balance.replace('ü', '&uuml;') in mobile and 'Saldo' not in mobile


@pytest.mark.parametrize('basis', [GELD, EUER], ids=lambda basis: basis.key)
def test_the_previous_year_column_adds_up_when_only_that_year_carries_the_fourth_pot(tmp_db, basis):
    """Nur das Vorjahr trägt einen Wert im vierten Topf (ein dort fertig getilgtes Darlehen; auf den Kontobewegungen ein Übertrag):
    Übersicht mit Vorjahr und Monatstabelle zeigen die Zeile trotzdem – sonst erklärte nichts den Unterschied in der Spalte „Vorjahr“."""
    giro, tages = bank_account(tmp_db, 'Giro-Sechs', 1800), bank_account(tmp_db, 'Tages-Sieben', 1810)
    mask(tmp_db, giro, 4400, '1190.00', '2025-02-10', 19)
    mask(tmp_db, giro, 3160, '-500.00', '2025-05-05')
    mask(tmp_db, giro, 1810, '-70.00', '2025-06-02')                      # ein Übertrag, dessen Gegenseite fehlt: bleibt als Übertrag stehen
    mask(tmp_db, giro, 4400, '595.00', '2026-02-10', 19)
    data = load_dashboard_data(tmp_db, D1, D2, None, TODAY, basis=basis)

    assert data.month_sum.transfers == 0 and data.prev_month_sum.transfers != 0
    for view in (1, 2):
        page = PageDashboard(tmp_db, D1, D2, view=view, today=TODAY, basis=basis)
        assert page.count('<tr class="dashTransfers">') == 1, view
        assert fmt_eur(from_minor(data.prev_month_sum.transfers)) in page[page.index('<tr class="dashTransfers">'):].split('</tr>')[0]


def test_expenses_above_zero_are_explained_and_nothing_is_reinterpreted(tmp_db):
    """Mehr erstattet als ausgegeben: Der zweite Topf liegt über null, die Zahl bleibt die der Auswertung, und der Hinweis sagt es –
    mit dem Namen des Topfes auf der Grundlage. Auf der Grundlage der Kontobewegungen gibt es den Hinweis nicht."""
    giro = bank_account(tmp_db, 'Giro-Vier', 1800)
    mask(tmp_db, giro, 4400, '1190.00', '2026-01-15', 19)
    mask(tmp_db, giro, 6815, '-119.00', '2026-02-17', 19)
    for basis in (EUER, BWA):
        assert html_lib.escape(BASIS_POSITIVE_NOTE.format(name=basis.short[1])) not in PageDashboard(tmp_db, D1, D2, today=TODAY, basis=basis)

    mask(tmp_db, giro, 6815, '238.00', '2026-03-10', 19)                   # eine Erstattung, größer als die Ausgabe
    data = load_dashboard_data(tmp_db, D1, D2, None, TODAY, basis=EUER)

    assert data.total.expense == data.statement.expense_sum > 0
    for view in NUMBERS:
        for basis in (EUER, BWA):
            explained = html_lib.escape(BASIS_POSITIVE_NOTE.format(name=basis.short[1]))
            assert PageDashboard(tmp_db, D1, D2, view=view, today=TODAY, basis=basis).count(f'{explained} ') >= 2     # im Hinweistext jedes Info-Zeichens
        assert 'erstattet worden als ausgegeben' not in PageDashboard(tmp_db, D1, D2, view=view, today=TODAY, basis=GELD)


# ── jede Ansicht auf jeder Grundlage ────────────────────────────────────────────────────────────────────────────────

SCENARIOS = {
    'leer': ('empty', D1, D2, False), 'gefuellt': ('small', D1, D2, False), 'mehrere-Jahre': ('small', '2023-01-01', '2026-12-31', False),
    'Tag': ('small', '2026-02-17', '2026-02-17', False), 'Konto': ('small', D1, D2, True),
}


@pytest.mark.parametrize('view', NUMBERS)
@pytest.mark.parametrize('basis', [GELD, EUER, BWA], ids=lambda basis: basis.key)
@pytest.mark.parametrize('scenario', list(SCENARIOS))
def test_every_view_on_every_basis_renders_and_changes_nothing(small, empty, view, basis, scenario):
    which, date_from, date_to, filtered = SCENARIOS[scenario]
    db = small.db if which == 'small' else empty
    before = dump(db)

    content = PageDashboard(db, date_from, date_to, [small.giro] if filtered and which == 'small' else None, view=view, today=TODAY,
                            basis=basis)

    assert dump(db) == before and f'dashView{view}"' in content
    assert content.count('<svg') == content.count('</svg>') and content.count('<div') == content.count('</div>')
    assert 'NaN' not in content and 'Traceback' not in content


@pytest.mark.parametrize('view', NUMBERS)
@pytest.mark.parametrize('basis', [GELD, EUER, BWA], ids=lambda basis: basis.key)
def test_a_hostile_name_never_stands_raw_in_any_page(tmp_db, view, basis):
    world = build_small(tmp_db)
    execute(tmp_db, 'UPDATE Accounts SET Name = ? WHERE ID = ?', (HOSTILE, world.giro))
    execute(tmp_db, 'UPDATE ChartOfAccounts SET Name = ? WHERE AccountNumber IN (4400, 6815)', (HOSTILE,))

    content = PageDashboard(tmp_db, D1, D2, [world.giro], view=view, today=TODAY, basis=basis)

    assert HOSTILE not in content and '&lt;img src=x onerror=alert(1)&gt;' in content


@pytest.mark.parametrize('view, runs', [(1, 2), (2, 3), (3, 3), (4, 3)])
@pytest.mark.parametrize('basis', [EUER, BWA], ids=lambda basis: basis.key)
def test_the_page_reads_the_euer_once_per_period_and_never_by_single_months(small, monkeypatch, view, runs, basis):
    spans, singles = [], []
    original, single = Database.get_euer_data_spans, Database.get_euer_data
    monkeypatch.setattr(Database, 'get_euer_data_spans',
                        lambda self, *args, **kwargs: spans.append(args) or original(self, *args, **kwargs))
    monkeypatch.setattr(Database, 'get_euer_data', lambda self, *args, **kwargs: singles.append(args) or single(self, *args, **kwargs))

    PageDashboard(small.db, D1, D2, view=view, today=TODAY, basis=basis)

    assert 1 <= len(spans) <= runs and singles == []


def test_the_money_basis_reads_the_euer_of_the_period_once_and_no_spans(small, monkeypatch):
    spans, singles = [], []
    original, single = Database.get_euer_data_spans, Database.get_euer_data
    monkeypatch.setattr(Database, 'get_euer_data_spans', lambda self, *args, **kwargs: spans.append(args) or original(self, *args, **kwargs))
    monkeypatch.setattr(Database, 'get_euer_data', lambda self, *args, **kwargs: singles.append(args) or single(self, *args, **kwargs))

    PageDashboard(small.db, D1, D2, view=4, today=TODAY, basis=GELD)

    assert spans == [] and len(singles) == 1


# ── die mobile Startseite ───────────────────────────────────────────────────────────────────────────────────────────

def test_the_mobile_home_follows_the_basis(tmp_db):
    build_small(tmp_db)
    plain = PageMobileHome(tmp_db, 2026, TODAY)
    assert 'Saldo' in plain and 'Privatentnahmen' in plain and plain.count('<h1>Kennzahlen &ndash; Geldbewegungen</h1>') == 1

    tmp_db.set_setting(SETTING_DASHBOARD_BASIS, 'geld')
    assert PageMobileHome(tmp_db, 2026, TODAY) == plain

    tmp_db.set_setting(SETTING_DASHBOARD_BASIS, 'bwa')
    page = PageMobileHome(tmp_db, 2026, TODAY)
    assert 'Ergebnis' in page and 'Privatentnahmen' not in page and 'Saldo' not in page and page != plain
    assert page.count('<h1>Kennzahlen &ndash; BWA</h1>') == 1 and 'Geldbewegungen' not in page

    tmp_db.set_setting(SETTING_DASHBOARD_BASIS, 'euer')
    page = PageMobileHome(tmp_db, 2026, TODAY)
    assert 'Privatentnahmen' in page and 'Zahlungseing' not in page and 'Saldo' not in page
    assert html_lib.escape(OTHER_PAYMENTS) in page and 'Ergebnis der EÜR' in page          # der Testbestand trägt Zahlungen auf 3160
    assert page.count('<h1>Kennzahlen &ndash; EÜR</h1>') == 1 and page.count('<h1>') == 1


# ── die Einstellung ─────────────────────────────────────────────────────────────────────────────────────────────────

def chosen(content, name):
    """Der Wert der vorbelegten Option der Auswahl ``name`` in den Stammdaten (genau eine)."""
    box = content[content.index(f'<select name="{name}"'):]
    box = box[:box.index('</select>')]
    assert box.count(' selected>') == 1
    return box[:box.index(' selected>')].rsplit('<option value="', 1)[1].split('"', 1)[0]


def test_view_and_basis_are_stored_together_and_shown_as_chosen(tmp_db):
    assert stored_basis(tmp_db) is GELD and chosen(PageMasterData(tmp_db), 'basis') == 'geld'

    assert handle_set_dashboard_view(tmp_db, {'view': ['2'], 'basis': ['euer']}) == (303, f'/masterdata?msg={VIEW_SAVED}')

    assert tmp_db.get_setting(SETTING_DASHBOARD_VIEW) == '2' and tmp_db.get_setting(SETTING_DASHBOARD_BASIS) == 'euer'
    assert stored_basis(tmp_db) is EUER and stored_view(tmp_db) == 2
    page = PageMasterData(tmp_db)
    assert chosen(page, 'basis') == 'euer' and chosen(page, 'view') == '2' and page.count('id="dashboardBasis"') == 1
    box = page[page.index('<select name="basis"'):]
    assert box[:box.index('</select>')].count('<option value="') == len(BASES)


@pytest.mark.parametrize('key', sorted(BASES))
def test_every_basis_can_be_stored(tmp_db, key):
    assert handle_set_dashboard_view(tmp_db, {'view': ['3'], 'basis': [key]}) == (303, f'/masterdata?msg={VIEW_SAVED}')

    assert stored_basis(tmp_db) is BASES[key] and chosen(PageMasterData(tmp_db), 'basis') == key


@pytest.mark.parametrize('basis', ['', 'EUER', 'x', HOSTILE, 'geld ', ' bwa', '0', 'euer\n'])
def test_an_invalid_basis_writes_nothing_not_even_the_view(tmp_db, basis):
    handle_set_dashboard_view(tmp_db, {'view': ['3'], 'basis': ['bwa']})
    before = dump(tmp_db)

    assert handle_set_dashboard_view(tmp_db, {'view': ['1'], 'basis': [basis]}) == (303, f'/masterdata?msg={VIEW_INVALID}')

    assert dump(tmp_db) == before and stored_view(tmp_db) == 3 and stored_basis(tmp_db) is BWA


@pytest.mark.parametrize('view', ['0', '5', 'x', '', HOSTILE])
def test_an_invalid_view_with_a_valid_basis_writes_nothing(tmp_db, view):
    handle_set_dashboard_view(tmp_db, {'view': ['3'], 'basis': ['bwa']})
    before = dump(tmp_db)

    assert handle_set_dashboard_view(tmp_db, {'view': [view], 'basis': ['euer']}) == (303, f'/masterdata?msg={VIEW_INVALID}')

    assert dump(tmp_db) == before and stored_basis(tmp_db) is BWA


def test_a_form_without_a_basis_changes_only_the_view(tmp_db):
    handle_set_dashboard_view(tmp_db, {'view': ['3'], 'basis': ['bwa']})

    assert handle_set_dashboard_view(tmp_db, {'view': ['1']}) == (303, f'/masterdata?msg={VIEW_SAVED}')

    assert stored_view(tmp_db) == 1 and stored_basis(tmp_db) is BWA


@pytest.mark.parametrize('stored', [HOSTILE, 7, 2.5, b'euer', b'\xff\xfe', '', 'x' * 500, 'EUER', ' euer', 'euer\n', 'unsinn'])
def test_a_stored_value_that_came_past_the_application_is_the_money_basis(tmp_db, stored):
    build_small(tmp_db)
    execute(tmp_db, 'INSERT OR REPLACE INTO Settings (Name, Value) VALUES (?, ?)', (SETTING_DASHBOARD_BASIS, stored))

    assert stored_basis(tmp_db) is GELD
    dashboard = PageDashboard(tmp_db, D1, D2, view=stored_view(tmp_db), today=TODAY, basis=stored_basis(tmp_db))
    masterdata = PageMasterData(tmp_db)
    assert NOTE_OPEN not in dashboard and chosen(masterdata, 'basis') == 'geld'
    for content in (dashboard, masterdata):
        assert HOSTILE not in content


@pytest.mark.parametrize('damage', ['DROP TABLE Settings', 'ALTER TABLE Settings RENAME COLUMN Value TO Wert',
                                    'ALTER TABLE Settings RENAME TO Einstellungen'])
def test_a_missing_settings_table_is_the_money_basis_without_an_error(tmp_db, damage, capsys):
    execute(tmp_db, damage)

    assert stored_basis(tmp_db) is GELD
    assert NOTE_OPEN not in PageDashboard(tmp_db, D1, D2, today=TODAY, basis=stored_basis(tmp_db))
    assert chosen(PageMasterData(tmp_db), 'basis') == 'geld'
    assert 'OperationalError' in capsys.readouterr().err


def test_set_settings_writes_all_values_or_none(tmp_db):
    tmp_db.set_settings({SETTING_DASHBOARD_VIEW: '2', SETTING_DASHBOARD_BASIS: 'bwa'})
    assert (tmp_db.get_setting(SETTING_DASHBOARD_VIEW), tmp_db.get_setting(SETTING_DASHBOARD_BASIS)) == ('2', 'bwa')
    before = dump(tmp_db)

    for bad in ({SETTING_DASHBOARD_VIEW: '4', SETTING_DASHBOARD_BASIS: ''}, {SETTING_DASHBOARD_VIEW: '4', SETTING_DASHBOARD_BASIS: 'x\ny'},
                {SETTING_DASHBOARD_VIEW: '4', SETTING_DASHBOARD_BASIS: 7}, {SETTING_DASHBOARD_VIEW: '4', SETTING_DASHBOARD_BASIS: 'x' * 201},
                {SETTING_DASHBOARD_VIEW: '4', 'unbekannt': 'x'}, {'unbekannt': 'x', SETTING_DASHBOARD_VIEW: '4'},
                {SETTING_DASHBOARD_VIEW: '4', 5: 'x'}):
        with pytest.raises(ValueError):
            tmp_db.set_settings(bad)
        assert dump(tmp_db) == before, bad


def test_set_settings_deletes_with_none_and_an_empty_dict_writes_nothing(tmp_db):
    tmp_db.set_settings({SETTING_DASHBOARD_VIEW: '2', SETTING_DASHBOARD_BASIS: 'bwa'})
    before = dump(tmp_db)

    tmp_db.set_settings({})
    assert dump(tmp_db) == before

    tmp_db.set_settings({SETTING_DASHBOARD_BASIS: None, SETTING_DASHBOARD_VIEW: '3'})
    assert tmp_db.get_setting(SETTING_DASHBOARD_BASIS) is None and tmp_db.get_setting(SETTING_DASHBOARD_VIEW) == '3'
    assert stored_basis(tmp_db) is GELD


# ── über HTTP ───────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def books(auto_login):
    return make_books(auto_login)


def test_the_choice_reaches_the_dashboard_and_the_mobile_home(server_port, books):
    assert NOTE_OPEN not in get(server_port, '/dashboard').text

    response = post(server_port, PATH, form={'view': '2', 'basis': 'bwa'}, csrf=books.csrf)

    assert response.status == 303 and response.headers['Location'] == f'/masterdata?msg={VIEW_SAVED}'
    assert books.db.get_setting(SETTING_DASHBOARD_BASIS) == 'bwa'
    dashboard = get(server_port, '/dashboard')
    assert dashboard.status == 200 and html_lib.escape(BWA.note) in dashboard.text and 'dashView2"' in dashboard.text
    mobile = get(server_port, '/m')
    assert mobile.status == 200 and 'Ergebnis' in mobile.text and 'Privatentnahmen' not in mobile.text
    assert chosen(get(server_port, '/masterdata').text, 'basis') == 'bwa'


def test_without_a_token_the_basis_stays(server_port, books):
    before = dump(books.db)

    response = post(server_port, PATH, form={'view': '2', 'basis': 'bwa'})

    assert response.status == 403 and dump(books.db) == before
    assert NOTE_OPEN not in get(server_port, '/dashboard').text


@pytest.mark.parametrize('basis', ['', 'EUER', 'x', HOSTILE])
def test_an_invalid_basis_changes_nothing_over_http(server_port, books, basis):
    before = dump(books.db)

    response = post(server_port, PATH, form={'view': '2', 'basis': basis}, csrf=books.csrf)

    assert response.status == 303 and response.headers['Location'] == f'/masterdata?msg={VIEW_INVALID}'
    assert HOSTILE not in response.headers['Location'] and dump(books.db) == before
