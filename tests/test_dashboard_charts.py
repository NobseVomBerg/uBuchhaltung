# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Diagramme und Kontenwahl des Dashboards.

* Keine Säule verdeckt eine andere, und nichts liegt außerhalb der Achse – auch wenn in einem Monat mehr erstattet als ausgegeben oder mehr zurückgezahlt als eingenommen
  wurde: Was über null liegt, steht aufeinander nach oben, was darunter liegt, nach unten.
* Ohne ein Konto lädt die Seite nicht: Die Adresse hieße „alle“, und jedes Häkchen stünde wieder da.

Alle Namen und Beträge sind erfunden.
"""
import itertools
import re
from decimal import Decimal
from pathlib import Path

import pytest

from server.pages_dashboard import PageDashboard, Plot
from tests.entry_form_helpers import D1, D2, bank_account
from tests.page_js import NO_NODE, use_page
from tests.test_dashboard_views import NUMBERS, TODAY, mask, w  # noqa: F401 – ``w`` ist eine Fixture

NUMBER = r'(-?[\d.]+)'
YEAR = f'from={D1}&to={D2}'

# Je Fall die Buchungen ``(Konto, Betrag, Tag)``: 4400 Erlös, 6400 Versicherung, 2100 Entnahme, 2180 Einlage
CASES = {
    'gewöhnlich': [(4400, '1190.00', '2026-05-04'), (6400, '-300.00', '2026-05-05'), (2100, '-500.00', '2026-05-06')],
    'mehr erstattet als ausgegeben': [(4400, '1190.00', '2026-05-04'), (6400, '950.00', '2026-05-05'), (2100, '-500.00', '2026-05-06')],
    'mehr zurückgezahlt als eingenommen': [(4400, '-1190.00', '2026-05-04'), (6400, '-300.00', '2026-05-05'), (2180, '700.00', '2026-05-06')],
    'alles über null': [(4400, '1190.00', '2026-05-04'), (6400, '950.00', '2026-05-05'), (2180, '700.00', '2026-05-06')],
    'alles unter null': [(4400, '-1190.00', '2026-05-04'), (6400, '-300.00', '2026-05-05'), (2100, '-500.00', '2026-05-06')],
}


def plots(html):
    """Je Diagramm ``(Titel, oberste und unterste Achsenlinie, Säulen, Punkte)``: Säulen als ``(links, oben, rechts, unten, Farbe)``, Punkte als ``(x, y)``."""
    found = []
    for title, body in re.findall(r'<svg class="dashPlot"[^>]*aria-label="([^"]*)"[^>]*>(.*?)</svg>', html, re.S):
        grid = [float(y) for y in re.findall(rf'<line class="dash(?:Zero|Grid)"[^>]*y1="{NUMBER}"', body)]
        bars = [(float(x), float(y), float(x) + float(width), float(y) + float(height), css) for css, x, y, width, height in
                re.findall(rf'<rect class="dashFill (\w+)" x="{NUMBER}" y="{NUMBER}" width="{NUMBER}" height="{NUMBER}"', body)]
        points = [tuple(map(float, point.split(','))) for line in re.findall(r'<polyline[^>]*points="([^"]*)"', body) for point in line.split()]
        points += [(float(x), float(y)) for x, y in re.findall(rf'<line class="dash(?:Dot|Mark)[^"]*" x1="{NUMBER}" y1="{NUMBER}"', body)]
        found.append((title, min(grid), max(grid), bars, points))
    return found


def fill(w, case):
    """Der Fall im Jahr und, dreimal so hoch, im Vorjahr: seine Striche und „Alle Jahre“."""
    for year, factor in (('2026', 1), ('2025', 3)):
        for number, amount, day in CASES[case]:
            mask(w, w.giro, number, str(Decimal(amount) * factor), day.replace('2026', year))


@pytest.mark.parametrize('basis', ['geld', 'euer', 'bwa'])
@pytest.mark.parametrize('case', CASES)
def test_nothing_covers_anything_and_nothing_leaves_the_axis(w, case, basis):
    fill(w, case)

    drawn = 0
    for view in NUMBERS:
        for title, top, bottom, bars, points in plots(PageDashboard(w.db, D1, D2, view=view, basis=basis, today=TODAY)):
            for left, high, right, low, css in bars:
                assert top - 0.2 <= high and low <= bottom + 0.2, (view, title, css)
            for x, y in points:
                assert top - 0.2 <= y <= bottom + 0.2, (view, title, x, y)
            for one, other in itertools.combinations(bars, 2):
                across, along = min(one[2], other[2]) - max(one[0], other[0]), min(one[3], other[3]) - max(one[1], other[1])
                assert across < 0.2 or along < 0.2, (view, title, one, other)
            drawn += len(bars)
    assert drawn >= 6


@pytest.mark.parametrize('case', CASES)
def test_every_pot_is_drawn_once_and_as_high_as_its_amount(w, case):
    """Je Monat steht der Topf auf der Seite seines Vorzeichens; unter „Alle Jahre“ stehen Ausgaben und Entnahmen nach oben, eine Erstattung darüber hinaus nach unten."""
    fill(w, case)
    amounts = {css: float(amount) for css, (_, amount, _) in zip(('dashIn', 'dashOut', 'dashPriv'), CASES[case])}
    for view, wanted, years, below in ((1, 'Einnahmen und Ausgaben je Monat', (1,), [css for css, amount in amounts.items() if amount < 0]),
                                       (3, 'Alle Jahre', (3, 1), [css for css, sign in (('dashIn', -1), ('dashOut', 1)) if amounts[css] * sign > 0])):
        page = PageDashboard(w.db, D1, D2, view=view, basis='euer', today=TODAY)
        svg = dict(re.findall(r'<svg class="dashPlot"[^>]*aria-label="([^"]*)"[^>]*>(.*?)</svg>', page, re.S))[wanted]
        zero = float(re.search(rf'<line class="dashZero"[^>]*y1="{NUMBER}"', svg).group(1))
        bars = [(css, float(y) - zero, float(height)) for css, y, height in re.findall(rf'<rect class="dashFill (\w+)" x="[^"]*" y="{NUMBER}" width="[^"]*" height="{NUMBER}"', svg)]
        assert sorted(css for css, _, _ in bars) == sorted([*amounts] * len(years)), wanted
        assert sorted({css for css, top, _ in bars if top > -0.2}) == sorted(below), wanted
        per_euro = [(height + 2 * (min(abs(top), abs(top + height)) > 0.2)) / abs(amounts[css]) / years[index // 3]                 # zwei Pixel Abstand zum Teil darunter
                    for index, (css, top, height) in enumerate(bars)]
        assert max(per_euro) - min(per_euro) < 0.02 * max(per_euro), (wanted, per_euro)


def test_a_column_grows_away_from_zero_on_both_sides():
    parts = ((100, 'a'), (50, 'b'), (-30, 'c'), (0, 'd'), (-20, 'e'))
    plot = Plot(Plot.ends(parts), 1)
    bars = re.findall(rf'<rect class="dashFill (\w)" x="{NUMBER}" y="{NUMBER}" width="{NUMBER}" height="{NUMBER}"', plot.stack(0, parts))
    assert Plot.ends(parts) == (150, -50) and [bar[0] for bar in bars] == ['a', 'b', 'c', 'e']
    a, b, c, e = [(round(float(y), 1), round(float(y) + float(height), 1)) for _, _, y, _, height in bars]
    zero = round(plot.y(0), 1)
    assert a[1] == zero == c[0] and b[1] == round(a[0] - 2, 1) and e[0] == round(c[1] + 2, 1)         # zwei Pixel Abstand zwischen den Teilen


def test_an_amount_and_its_currency_stay_on_one_line(w):
    """Der EÜR-Kasten der Ansicht „Linien“ steht neben den Diagrammen: Wird es eng, bricht der Kontoname um, nie der Betrag vor dem Euro-Zeichen."""
    assert re.search(r'class="[^"]*\bdashView4\b', PageDashboard(w.db, D1, D2, view=4, today=TODAY))
    css = (Path(__file__).resolve().parent.parent / 'static' / 'buch.css').read_text(encoding='utf-8')
    rule = re.search(r'^\.dashView4 \.box2 td:last-child\s*\{([^}]*)\}', css, re.M)
    assert rule and 'white-space: nowrap' in rule.group(1)


# ── Die Kontenwahl ───────────────────────────────────────────────────────────

@pytest.fixture
def dashboard(server_port, auto_login, tmp_path):
    auto_login.db.insert_contact(contact_type='own', entity_type='company', company_name='Eigene Firma', type_keys=['own'])
    one, two = (bank_account(auto_login.db, name, number) for name, number in (('Giro', 1800), ('Zweitkonto', 1810)))
    tick = "const tick = (id, on) => { $(id).checked = on; fire('change', $(id)); }, boxes = () => document.querySelectorAll('input[id^=\"dacct_\"]').map(box => box.checked);"
    return lambda program, query=YEAR: use_page(tmp_path, server_port, f'/dashboard?{query}', tick + program.replace('ONE', f'dacct_{one}').replace('TWO', f'dacct_{two}')), one, two


@NO_NODE
def test_without_an_account_the_page_waits_for_one(dashboard):
    use, one, _ = dashboard
    out = use("tick('account_all', false); out.none = [boxes(), out.went.length, message()]; tick('ONE', true);")
    assert set(out['none'][0]) == {False} and out['none'][1:] == [0, 'Bitte mindestens ein Konto wählen.']
    assert out['went'] == [f'/dashboard?{YEAR}&acct={one}']


@NO_NODE
def test_the_last_account_cannot_go(dashboard):
    use, one, two = dashboard
    out = use("tick('ONE', false); out.none = out.went.length; tick('TWO', true);", f'{YEAR}&acct={one}')
    assert out['none'] == 0 and out['went'] == [f'/dashboard?{YEAR}&acct={two}']


@NO_NODE
def test_all_accounts_need_no_number(dashboard):
    use, one, _ = dashboard
    assert use("tick('account_all', true);", f'{YEAR}&acct={one}')['went'] == [f'/dashboard?{YEAR}']
