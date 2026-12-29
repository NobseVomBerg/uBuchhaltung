# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die vier Ansichten des Dashboards (``server/pages_dashboard.py``, ``VIEWS``).

* Jede Ansicht zeigt die Zahlen von ``get_dashboard_many``; der Saldo steht nie allein – davor steht „Übrig vor Entnahmen“ (Eingänge
  abzüglich Betriebsausgaben), dann die Privatentnahmen.
* Die Zeile „Überträge zwischen eigenen Konten“: nur bei Wert, als ``.dashTransfers``, ohne Balken – in jeder Ansicht.
* Rein lesend: Nach dem Aufruf jeder Ansicht ist die Datenbank Zeile für Zeile dieselbe.
* EIN Lauf über die Datenbank: der Zeitraum, das Vorjahr und – außer in Ansicht 1 – alle Jahre; der Bestand wird dafür höchstens
  einmal gelesen.
* Randfälle ohne Fehler: leerer Bestand, ein Zeitraum ohne Bewegung, ein einzelner Tag, mehrere Jahre (ohne Vorjahr), ein Zeitraum
  über den Jahreswechsel; ein laufendes Jahr wird nie in Prozent gegen ein ganzes gerechnet.
* Jeder Wert aus der Datenbank steht maskiert da; die neuen Kästen tragen kein ``style``-Attribut (Styles nur in ``buch.css``).
* Ein ungültiger Wert für die Ansicht ist die Standardansicht, nie ein Fehler. Die Vorschau-Adressen gibt es nicht mehr.

Alle Namen, Nummern und Beträge sind erfunden.
"""
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from db import Database
from money import fmt_eur, to_minor
from server.handlers import handle_add_transaction
from server.pages_dashboard import (
    DEFAULT_VIEW, VIEWS, PageDashboard, Plot, _nice_ticks, load_dashboard_data, pct_change, previous_period, valid_view,
)
from tests.document_helpers import make_books
from tests.dom_helpers import calls, script_file, script_names
from tests.entry_form_helpers import D1, D2, bank_account, cash_account_id, coa, execute
from tests.http_client import get
from tests.shortcuts import dashboard

TODAY = date(2026, 6, 15)
HOSTILE = '<img src=x onerror=alert(1)>'
NUMBERS = sorted(VIEWS)


# ── die reinen Funktionen ────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('value, expected', [
    (1, 1), (2, 2), (3, 3), (4, 4), ('1', 1), (' 3 ', 3), ('04', 4),
    (None, DEFAULT_VIEW), ('', DEFAULT_VIEW), (0, DEFAULT_VIEW), (5, DEFAULT_VIEW), (-1, DEFAULT_VIEW), ('1x', DEFAULT_VIEW),
    ('١', DEFAULT_VIEW), ('1.0', DEFAULT_VIEW), (1.0, DEFAULT_VIEW), (True, DEFAULT_VIEW), ('1' * 40, DEFAULT_VIEW),
    (HOSTILE, DEFAULT_VIEW), (b'1', DEFAULT_VIEW), ([1], DEFAULT_VIEW),
])
def test_anything_but_the_number_of_a_view_is_the_default_view(value, expected):
    assert valid_view(value) == expected and DEFAULT_VIEW in VIEWS


@pytest.mark.parametrize('period, expected', [
    (('2026-01-01', '2026-12-31'), ('2025-01-01', '2025-12-31')),
    (('2024-02-01', '2024-02-29'), ('2023-02-01', '2023-02-28')),            # Monatsletzter bleibt Monatsletzter
    (('2025-02-01', '2025-02-28'), ('2024-02-01', '2024-02-29')),
    (('2024-02-29', '2024-03-15'), ('2023-02-28', '2023-03-15')),
    (('2025-07-01', '2026-06-30'), ('2024-07-01', '2025-06-30')),            # über den Jahreswechsel, zwölf Monate
    (('2025-01-01', '2026-01-01'), None),                                    # dreizehn Kalendermonate
    (('2023-01-01', '2025-12-31'), None),
    (('2026-12-31', '2026-01-01'), None),
    (('0001-01-01', '0001-12-31'), None),
    (('kein Datum', '2026-12-31'), None), ((None, None), None),
])
def test_the_previous_period_is_the_same_span_one_year_earlier(period, expected):
    assert previous_period(*period) == expected


@pytest.mark.parametrize('current, earlier, expected', [
    (110, 100, '+10,0 %'), (90, 100, '−10,0 %'), (-120, -100, '+20,0 %'), (-100, -100, '±0,0 %'),
    (0, 100, '−100,0 %'),
    (100, 0, ''), (0, 0, ''),                    # kein Vorjahreswert: leer
    (-50, 100, ''), (50, -100, ''),              # Vorzeichenwechsel: leer
    (100000, 1, ''),                             # über 1000 %: keine Aussage
])
def test_the_change_is_empty_where_a_percentage_says_nothing(current, earlier, expected):
    assert pct_change(current, earlier) == expected


@pytest.mark.parametrize('current, earlier, pot, total', [
    (-120, -100, '+20,0 %', '−20,0 %'),       # Ausgaben wuchsen um ein Fünftel – ein Saldo wurde um ein Fünftel schlechter
    (-15000, -10000, '+50,0 %', '−50,0 %'),
    (-50, -100, '−50,0 %', '+50,0 %'),
    (110, 100, '+10,0 %', '+10,0 %'),              # über null lesen sich beide gleich
    (50, -100, '', ''), (100, 0, '', ''),
])
def test_a_total_is_measured_by_its_value_and_a_pot_by_its_size(current, earlier, pot, total):
    assert pct_change(current, earlier) == pot and pct_change(current, earlier, total=True) == total


@pytest.mark.parametrize('current, earlier, expected', [
    (112250, 100000, '+12,3 %'),            # genau 12,25 %: kaufmännisch aufgerundet, nicht zur geraden Ziffer
    (112150, 100000, '+12,2 %'),            # genau 12,15 %
    (87750, 100000, '−12,3 %'),        # genau −12,25 %
    (100050, 100000, '+0,1 %'),             # genau 0,05 %
    (100049, 100000, '±0,0 %'), (99951, 100000, '±0,0 %'),
])
def test_the_change_is_rounded_half_up(current, earlier, expected):
    assert pct_change(current, earlier) == expected


@pytest.mark.parametrize('high, labels', [
    (9.5, ['0,00', '2,50', '5,00', '7,50', '10,00']),        # Linien zwischen ganzen Euro: mit Cent, jede Zahl einmal
    (0.4, ['0,00', '0,10', '0,20', '0,30', '0,40']),
    (29878.5, ['0', '10.000', '20.000', '30.000']),          # sonst ohne Cent
])
def test_the_axis_never_shows_the_same_number_twice(high, labels):
    axis = Plot([0, high], 1).render('', [], [], 'Achse')
    shown = [part.split('<')[0] for part in axis.split('<svg class="dashPlot"')[0].split('">')[1:] if '</text>' in part]

    assert shown == labels and len(set(shown)) == len(shown)


@pytest.mark.parametrize('low, high', [(0, 0), (0, 29878.5), (-30100, 29878), (-5, -1), (3, 7), (0, 0.004), (-1e9, 1e9)])
def test_the_axis_always_holds_zero_and_both_ends(low, high):
    ticks = _nice_ticks(low, high)

    assert 0 in ticks and ticks == sorted(ticks) and 3 <= len(ticks) <= 12
    assert ticks[0] <= min(low, 0) and ticks[-1] >= max(high, 0)


def test_a_plot_without_values_or_columns_still_renders():
    plot = Plot([], 0)

    assert plot.line([], 'dashIn') == '' and plot.area([], [], 'dashIn') == ''
    assert '<svg class="dashPlot"' in plot.render('', [], [], HOSTILE) and HOSTILE not in plot.render('', [], [], HOSTILE)


# ── die Seite ────────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def w(tmp_db):
    giro = bank_account(tmp_db, 'Giro-Eins', 1800)
    tages = bank_account(tmp_db, 'Tages-Zwei', 1810)
    return SimpleNamespace(db=tmp_db, giro=giro, tages=tages, kasse=cash_account_id(tmp_db))


def mask(w, account, coa_number, amount, day):
    """Eine Bankbewegung über die Buchungsmaske mit ihrem Buchungssatz."""
    form = {'transaction_id': ['0'], 'date': [day], 'amount': [amount], 'currency': ['EUR'],
            'account': [str(account)], 'coa_id': [str(coa(w.db, coa_number))]}
    assert handle_add_transaction(w.db, form)[0] == 303


def fill(w):
    """Zwei Jahre mit Eingängen, Ausgaben, einer Privatentnahme und einem Übertrag aufs Tagesgeld (nur eine Seite gewählt bleibt er übrig)."""
    for day, amount, number in (('2025-02-10', '800.00', 4400), ('2025-03-05', '-250.00', 6815), ('2025-11-20', '-100.00', 2100),
                                ('2026-01-15', '1200.00', 4400), ('2026-02-03', '-300.50', 6815), ('2026-02-17', '-150.00', 2100),
                                ('2026-04-09', '640.25', 4400), ('2026-05-02', '-75.00', 6815)):
        mask(w, w.giro, number, amount, day)
    mask(w, w.giro, 1810, '-100.00', '2026-03-02')
    mask(w, w.tages, 1800, '100.00', '2026-03-03')


def page(db, view, date_from=D1, date_to=D2, accounts=None, today=TODAY):
    return PageDashboard(db, date_from, date_to, accounts, view=view, today=today)


def body(html):
    """Der Inhalt einer Ansicht: vom Raster bis vor das Skript der Kontenauswahl."""
    start = html.index('<div class="grid4Cols gridMain dashView')
    return html[start:html.index('<script', start)]


def new_boxes(html):
    """Der Inhalt ohne den EÜR-Kasten der Ansicht „Linien“ (der steht Zeichen für Zeichen wie bisher da, mit seinen ``style``-Attributen)."""
    content = body(html)
    return content[:content.index('<h3>Einnahmen&uuml;berschussrechnung')] if 'dashView4' in content else content


def dump(db):
    with closing(sqlite3.connect(db.db_name)) as conn:
        return list(conn.iterdump())


@pytest.mark.parametrize('view', NUMBERS)
def test_a_view_shows_the_figures_of_the_dashboard(w, view):
    fill(w)
    totals, _ = dashboard(w.db, D1, D2)

    html = body(page(w.db, view))

    assert totals['income'] == pytest.approx(1840.25) and totals['expense'] == pytest.approx(-375.50)
    for key in ('income', 'expense', 'private', 'balance'):
        assert fmt_eur(totals[key]) in html, key
    assert f'dashView{view}"' in html


def test_the_page_without_a_view_is_the_default_view_and_so_is_an_invalid_one(w):
    fill(w)
    default = PageDashboard(w.db, D1, D2, today=TODAY)

    assert f'dashView{DEFAULT_VIEW}"' in default
    for value in (None, 0, 9, 'x', HOSTILE):
        assert PageDashboard(w.db, D1, D2, view=value, today=TODAY) == default
    assert HOSTILE not in default


@pytest.mark.parametrize('view', NUMBERS)
def test_every_view_says_how_many_movements_are_still_open(w, view):
    """Die Zahl der Bankbuchungen und der offenen (ohne Buchungssatz) – genau einmal je Seite."""
    fill(w)
    w.db.insert_booking('2026-06-01', Decimal('12.00'), account_id=w.giro, booking_type='bank')      # ohne Satz: offen
    totals, _ = dashboard(w.db, D1, D2)

    html = body(page(w.db, view))

    assert totals['unlinked_count'] == 1
    assert html.count(f'{totals["bank_count"]} {"Buchungen" if view == 4 else "Bankbuchungen"}, 1 offen') == 1


@pytest.mark.parametrize('view', NUMBERS)
def test_the_balance_never_stands_without_what_was_left_before_withdrawals(w, view):
    """Eingänge 1.840,25 − Ausgaben 375,50 = 1.464,75 vor Entnahmen; nach 150,00 Entnahme bleibt der Saldo 1.314,75."""
    fill(w)

    html = body(page(w.db, view))

    assert 'Übrig vor Entnahmen' in html and '1.464,75 €' in html and '1.314,75 €' in html
    assert html.index('Übrig vor Entnahmen') < html.rindex('<strong>Saldo</strong>')
    if view != 2:                                           # Übersicht bzw. Treppe: Zwischensumme vor den Privatentnahmen
        overview = html[html.index('&Uuml;bersicht'):]
        overview = overview[:overview.index('</table>')]
        assert overview.index('Betriebsausgaben') < overview.index('dashSubtotal') < overview.index('Privatentnahmen')
    else:                                                   # Monatstabelle und alle Jahre
        assert '<th class="num">vor Entnahmen</th><th class="num">Privat</th><th class="num">Saldo</th>' in html
        row = html[html.index('<tr class="dashSubtotal">'):]
        assert row[:row.index('</tr>')].count('<td class="num') == 12 + 2       # zwölf Monate, Summe, Vorjahr


@pytest.mark.parametrize('view', NUMBERS)
def test_the_transfers_row_is_only_there_with_a_value_and_carries_no_bar(w, view):
    fill(w)

    both = body(page(w.db, view))
    giro_only = body(page(w.db, view, accounts=[w.giro]))

    assert 'dashTransfers' not in both and 'zwischen eigenen Konten' not in both
    assert giro_only.count('<tr class="dashTransfers">') == 1
    row = giro_only[giro_only.index('<tr class="dashTransfers">'):]
    row = row[:row.index('</tr>')]
    assert '&Uuml;bertr&auml;ge zwischen eigenen Konten' in row or 'Überträge zwischen eigenen Konten' in row
    assert '-100,00 €' in row and '<svg' not in row
    following = giro_only[giro_only.index('<tr class="dashTransfers">') + len(row):]
    assert not following.startswith('</tr><tr class="dashStep">')              # auch die Treppe: kein Balken darunter
    assert giro_only.index('dashTransfers') < giro_only.rindex('<strong>Saldo</strong>')


def test_the_data_of_the_dashboard_adds_up(w):
    fill(w)

    data = load_dashboard_data(w.db, D1, D2, None, TODAY)

    assert [year for year, _ in data.years] == [2025, 2026]
    assert data.years[0][1].income == to_minor(Decimal('800.00')) and data.years[0][1].private == to_minor(Decimal('-100.00'))
    assert data.month_sum == data.total and data.total.balance == to_minor(Decimal('1314.75'))
    assert data.total.operating == to_minor(Decimal('1464.75'))
    assert data.prev_total == data.years[0][1] and len(data.prev_months) == len(data.months) == 12
    assert data.running and data.year == '2026' and data.prev_year == '2025'
    assert load_dashboard_data(w.db, D1, D2, None, TODAY, history=False).years == ()


@pytest.mark.parametrize('view, periods', [(1, 2), (2, 3), (3, 3), (4, 3)])
def test_the_page_reads_everything_in_one_run_and_the_stock_at_most_once(w, monkeypatch, view, periods):
    """Der Zeitraum, das Vorjahr und – wo die Ansicht „Alle Jahre“ zeigt – der Verlauf gehen in EINEN Aufruf; die Übertragsrechnung
    liest den ganzen Bestand dafür einmal, nicht je Zeitraum."""
    fill(w)
    w.db.insert_booking('2026-06-01', Decimal('12.00'), account_id=w.giro, booking_type='bank')      # ohne Satz: Bestand nötig
    w.db.insert_booking('2025-06-01', Decimal('12.00'), account_id=w.giro, booking_type='bank')
    runs, stock = [], []
    many, settle = Database.get_dashboard_many, Database._settle_stock
    monkeypatch.setattr(Database, 'get_dashboard_many',
                        lambda self, wanted, account_ids=None: runs.append(list(wanted)) or many(self, wanted, account_ids))
    monkeypatch.setattr(Database, '_settle_stock', lambda self, cursor: stock.append(1) or settle(self, cursor))

    page(w.db, view)

    assert len(runs) == 1 and len(runs[0]) == periods and runs[0][:2] == [(D1, D2), ('2025-01-01', '2025-12-31')]
    assert stock == [1]


def test_several_periods_in_one_run_are_what_single_runs_give(w):
    fill(w)
    w.db.insert_booking('2026-06-01', Decimal('12.00'), account_id=w.giro, booking_type='bank')
    periods = [(D1, D2), ('2025-01-01', '2025-12-31'), ('1990-01-01', '2027-12-31'), ('2026-02-01', '2026-02-28'),
               ('kein Datum', D2), (D2, D1)]

    for accounts in (None, [w.giro], [w.tages, w.kasse], [987654]):
        assert w.db.get_dashboard_many(periods, accounts) == [dashboard(w.db, *period, accounts) for period in periods]
    assert w.db.get_dashboard_many([], None) == []


def test_the_lines_of_a_running_year_end_at_the_current_month(w):
    fill(w)

    running = load_dashboard_data(w.db, D1, D2, None, TODAY)
    lines = body(page(w.db, 4))
    income = lines[lines.index('<polyline class="dashLine dashIn"'):]
    mask(w, w.giro, 4400, '50.00', '2026-09-01')                             # schon gebucht, Datum nach heute

    assert running.past == 6 and len(income[:income.index('/>')].split('points="')[1].split()) == 6
    assert load_dashboard_data(w.db, D1, D2, None, TODAY).past == 9
    assert load_dashboard_data(w.db, D1, D2, None, date(2027, 3, 1)).past == 12
    assert load_dashboard_data(w.db, D1, D2, None, date(2025, 3, 1)).past == 9   # Zeitraum in der Zukunft: so weit wie gebucht
    assert load_dashboard_data(w.db, '2027-01-01', '2027-12-31', None, TODAY).past == 0


@pytest.mark.parametrize('view', NUMBERS)
@pytest.mark.parametrize('period', [
    (D1, D2), ('2026-02-01', '2026-02-28'), ('2024-02-29', '2024-02-29'), ('2023-01-01', '2026-12-31'),
    ('2025-07-01', '2026-06-30'), ('2019-01-01', '2019-12-31'), ('1980-01-01', '1980-12-31'),
], ids=['Jahr', 'Monat', 'Tag', 'vier-Jahre', 'Jahreswechsel', 'leeres-Jahr', 'vor-dem-Verlauf'])
@pytest.mark.parametrize('filled', [False, True], ids=['leer', 'gebucht'])
def test_every_period_renders_and_changes_nothing(w, view, period, filled):
    if filled:
        fill(w)
    before = dump(w.db)

    html = page(w.db, view, *period)
    filtered = page(w.db, view, *period, accounts=[w.tages, w.kasse])

    assert dump(w.db) == before
    for content in (html, filtered):
        assert f'dashView{view}"' in content and 'style=' not in new_boxes(content)
        assert content.count('<svg') == content.count('</svg>') and content.count('<div') == content.count('</div>')
        assert 'NaN' not in content and 'inf' not in body(content).lower().replace('info', '')
    if not filled and view != 1:                            # Ansicht 1 zeigt den Verlauf über alle Jahre nicht
        assert 'Noch keine Bewegungen.' in html


def test_a_period_of_several_years_says_that_the_previous_year_is_missing(w):
    fill(w)

    long = body(page(w.db, 4, '2025-01-01', '2026-12-31'))
    year = body(page(w.db, 4))

    assert 'Vorjahr nur f&uuml;r Zeitr&auml;ume bis zw&ouml;lf Monate.' in long and 'dashLinePrev' not in long
    assert 'Vorjahr nur' not in year and 'dashLinePrev' in year and 'Zahlungseingänge 2025' in year


@pytest.mark.parametrize('view', NUMBERS)
def test_a_running_period_shows_the_previous_year_without_a_percentage(w, view):
    fill(w)

    running = body(page(w.db, view))
    closed = body(page(w.db, view, today=date(2027, 1, 2)))

    assert ' %' not in running                         # nirgends ein angefangenes Jahr gegen ein ganzes gerechnet
    assert 'Vorjahr gesamt' not in running + closed       # überall schlicht „Vorjahr“
    if view in (1, 3):                                      # Kennzahlen mit Vergleichszeile
        assert '<div class="dashKpiSub">Vorjahr 800,00 €</div>' in running
        assert 'Vorjahr 800,00 € &middot; +130,0 %' in closed
    if view in (1, 2):                                      # Tabellen mit Vorjahresspalte
        assert '<th class="num">Vorjahr</th>' in running and '<td class="num">800,00 €</td>' in running
        assert '<th class="num">&plusmn;</th>' not in running and '<th class="num">Ver&auml;nderung</th>' not in running
        assert '<th class="num">Vorjahr</th>' in closed and '<td class="num">+130,0 %</td>' in closed
    if view == 4:
        assert ' %' not in closed
    if view == 2:                                           # alle Jahre: das laufende ist gekennzeichnet
        assert '<td>2026 (laufend)</td>' in running and '(laufend)' not in closed
    if view in (3, 4):
        assert '<span>2026*</span>' in running and '* laufendes Jahr' in running
        assert '<span>2026</span>' in closed and 'laufendes Jahr' not in closed


def test_a_net_private_deposit_is_not_dropped_from_the_year_columns(w):
    mask(w, w.giro, 2180, '500.00', '2026-02-02')           # Privateinlage: privat über null

    data = load_dashboard_data(w.db, D1, D2, None, TODAY)
    html = body(page(w.db, 3))
    years = html[html.index('aria-label="Alle Jahre"'):]

    assert data.total.private == to_minor(Decimal('500.00')) and data.total.income == 0
    assert years[:years.index('</svg>')].count('<rect class="dashFill dashPriv"') == 1


@pytest.mark.parametrize('view', NUMBERS)
def test_every_value_from_the_database_is_escaped(w, view):
    fill(w)
    execute(w.db, 'UPDATE Accounts SET Name = ? WHERE ID = ?', (HOSTILE, w.giro))
    execute(w.db, 'UPDATE ChartOfAccounts SET Name = ? WHERE AccountNumber IN (4400, 6815)', (HOSTILE,))

    html = page(w.db, view, accounts=[w.giro])

    assert HOSTILE not in html
    assert html.count('&lt;img src=x onerror=alert(1)&gt;') >= 3          # Kontenauswahl, Erlös- und Aufwandskonto der EÜR


@pytest.mark.parametrize('view', NUMBERS)
def test_the_account_choice_and_the_year_buttons_stay_on_the_dashboard(w, view):
    html = page(w.db, view, accounts=[w.giro])

    assert "let url = '/dashboard?from=' + f + '&to=' + t;" in script_file('dashboard') and script_names(html).count('dashboard') == 1
    assert f"appGo('/dashboard?from=2026-01-01&to=2026-12-31&acct={w.giro}')" in calls(html)
    assert 'dashboard-entwurf' not in html and 'Entwurf' not in html


def month_cells(html, label):
    """Die Zellen einer Zeile der Monatstabelle als Zahlen (ohne Tausenderpunkte), ohne Summe und Vorjahr."""
    row = html[html.index(label):]
    row = row[:row.index('</tr>')]
    return [int(cell.split('>', 1)[1].split('<', 1)[0].replace('.', '')) for cell in row.split(' title="')[1:13]]


def test_transfers_that_cancel_over_the_period_still_stand_in_their_months(w):
    """Im Januar 1.000 aufs Tagesgeld, im Februar zurück: Über das Jahr bleibt nichts – in der Monatstabelle steht die Zeile
    trotzdem, sonst ergäben die Zeilen des Januars seinen Saldo nicht. Die Übersicht der anderen Ansichten zeigt sie nicht."""
    mask(w, w.giro, 4400, '500.00', '2026-01-10')
    mask(w, w.giro, 1810, '-1000.00', '2026-01-20')
    mask(w, w.giro, 1810, '1000.00', '2026-02-20')

    table = body(page(w.db, 2, accounts=[w.giro]))
    lines = body(page(w.db, 4, accounts=[w.giro]))

    assert table.count('<tr class="dashTransfers">') == 1 and 'dashTransfers' not in lines
    transfers, balance = month_cells(table, '<tr class="dashTransfers">'), month_cells(table, '<tr class="bwaSum">')
    left = month_cells(table, '<tr class="dashSubtotal">')
    assert transfers[:3] == [-1000, 1000, 0] and left[:3] == [500, 0, 0] and balance[:3] == [-500, 1000, 0]
    assert 'entnommen und übertragen' in table


def test_the_columns_of_a_year_add_up_to_its_balance(w):
    """„Alle Jahre“ der Monatstabelle: Trägt ein Jahr einen Übertrag (hier: nur das Girokonto gewählt), steht er in einer eigenen
    Spalte – übrig vor Entnahmen, Privat und Überträge ergeben den Saldo. Ohne Übertrag gibt es die Spalte nicht."""
    fill(w)

    both = body(page(w.db, 2))
    giro_only = body(page(w.db, 2, accounts=[w.giro]))
    data = load_dashboard_data(w.db, D1, D2, [w.giro], TODAY)

    assert '<th class="num hint">&Uuml;bertr&auml;ge</th>' not in both and 'entnommen und übertragen' not in both
    assert '<th class="num hint">&Uuml;bertr&auml;ge</th><th class="num">Saldo</th>' in giro_only
    row = giro_only[giro_only.index('<td>2026 (laufend)</td>'):]
    assert '<td class="num hint">-100</td>' in row[:row.index('</tr>')]
    for _year, pots in data.years:
        assert pots.operating + pots.private + pots.transfers == pots.balance
    assert dict(data.years)[2026].transfers == to_minor(Decimal('-100.00'))


@pytest.mark.parametrize('view', NUMBERS)
def test_no_view_calls_a_figure_of_the_account_movements_a_surplus(w, view):
    """„Überschuss“ klänge nach dem Ergebnis der EÜR: Die Zahlen aus den Kontobewegungen heißen, was sie sind."""
    fill(w)

    html = new_boxes(page(w.db, view))

    assert 'Überschuss' not in html and 'berschuss:' not in html
    if view == 3:
        assert 'Nach Entnahmen übrig' in html and 'Nach Entnahmen übrig: 1.314,75 €' in html


# ── die Route ────────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def books(auto_login):
    return make_books(auto_login)


@pytest.mark.parametrize('path', ['/dashboard-entwurf/1', '/dashboard-entwurf/4', '/dashboard-entwurf/', '/dashboard-entwurf'])
def test_the_preview_addresses_are_gone(server_port, books, path):
    response = get(server_port, path)

    assert response.status == 404 and 'dashView' not in response.text


def test_the_about_page_no_longer_links_a_preview(server_port, books):
    about = get(server_port, '/about')

    assert about.status == 200 and 'Entwurf' not in about.text and 'dashboard-entwurf' not in about.text


def test_the_dashboard_route_reads_only(server_port, books):
    before = dump(books.db)

    for path in ('/dashboard', '/', '/dashboard?from=2025-01-01&to=2025-12-31&acct=1&acct=x'):
        response = get(server_port, path)
        assert response.status == 200 and f'dashView{DEFAULT_VIEW}"' in response.text, path
    assert dump(books.db) == before
