# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Maske rechts (ein Drittel der Seite, ``.grid2Cols``) bleibt in ihrer Spalte, und die Liste links behält ihre Knöpfe im Blick.

Der Fehlfall: Das Raster der Kontakttypen und Rollen hatte drei feste Spalten, der AfA-Plan sieben Spalten und das Formular „AfA buchen“ in der letzten davon.
Beides ragte aus dem Kasten und schob die ganze Seite in die Breite; in der Kontaktliste lagen Stift und Papierkorb bei schmalem Fenster außerhalb der Spalte.

Geprüft wird, was sich ohne Browser prüfen lässt: Aufbau der Tabellen, Klassen und die Regeln im Stylesheet. Die Maße selbst sind im Browser gemessen – ab
1280 Pixeln, so breit sieht ein 1920er Laptop mit 150 % Skalierung die Seite.
"""
import os
import re

import pytest

from server.pages import Header1
from server.pages_assets import PageAssets, PageAssetView
from server.pages_contacts import PageContacts
from server.pages_masterdata import PageSkr
from tests.dom_helpers import Dom, form_fields, script_file
from tests.test_depreciation_booking import _coa, this_year
from tests.test_document_page_layout import css, rule

PLAN_COLUMNS = 6


@pytest.fixture
def plan(tmp_db):
    """Eine Anlage mit einem vergangenen, dem laufenden und zwei künftigen Jahren; die Seite dazu."""
    first = this_year() - 1
    asset = tmp_db.insert_asset('Plan Probe', f'{first}-01-10', 2400.0, 4, coa_id=_coa(tmp_db, 500))
    html = PageAssetView(tmp_db, asset)
    return asset, first, html, html[html.index('<h3>AfA-Plan</h3>'):html.index('Erweiterungen / Nachkäufe')]


# ── Raster der Kontakttypen und Rollen ───────────────────────────────────────
@pytest.mark.parametrize('name, width', [('.check-grid', '7em'), ('.check-grid-wide', '11.5em')])
def test_the_checkbox_grid_has_as_many_columns_as_fit(name, width):
    assert f'grid-template-columns: repeat(auto-fill, minmax({width}, 1fr))' in rule(name)
    assert 'repeat(3,' not in rule(name)


@pytest.mark.parametrize('entity, grids', [('company', ['check-grid']), ('person', ['check-grid', 'check-grid-wide'])])
def test_the_contact_form_uses_the_grid_of_the_stylesheet(tmp_db, entity, grids):
    boxes = [box for box in Dom(PageContacts(tmp_db, new_entity_type=entity)).all('div') if (box.get('class') or '').startswith('check-grid')]
    assert [box['class'] for box in boxes] == grids and not any('style' in box for box in boxes)


# ── AfA-Plan ─────────────────────────────────────────────────────────────────
def test_the_plan_is_a_compact_table_that_scrolls_in_its_box_if_it_must(plan):
    _asset, _first, _html, block = plan
    assert '<div class="tableScroll"><table class="reportTable planTable">' in block and '</table></div></div>' in block
    head = re.search(r'<tr>(<th.*?)</tr>', block).group(1)
    assert head.count('<th') == PLAN_COLUMNS and 'style=' not in head and '<th class="num planWide">Buchwert Anfang</th>' in head
    assert 'overflow-x: auto' in rule('.tableScroll')
    assert 'padding-left: 5px' in rule('.planTable > * > tr > td, .planTable > * > tr > th')
    # Buchwert Anfang ist der Buchwert Ende des Vorjahrs: Er weicht, wo der Platz fehlt
    assert '@media (max-width: 1700px) { .planTable .planWide { display: none; } }' in css()


def test_amounts_of_the_plan_stay_in_one_line(plan):
    _asset, first, _html, block = plan
    row = re.search(rf'<tr><td>{first}</td>.*?</tr>', block, re.S).group(0)
    assert re.findall(r'<td class="num[^"]*">([^<]*)</td>', row) == ['2.400,00 €', '600,00 €', '1.800,00 €']
    assert 'white-space: nowrap' in rule('.bwaTable th.num, .bwaTable td.num, .reportTable th.num, .reportTable td.num')


def test_the_booking_form_of_a_year_opens_below_its_row_over_the_whole_width(plan):
    asset, first, html, block = plan
    for year in (first, first + 1):                                                       # das vergangene und das laufende Jahr
        year_row, form_row = re.search(rf'(<tr><td>{year}</td>.*?</tr>)(<tr.*?</form>\s*</div></td></tr>)', block, re.S).groups()
        assert 'AfA buchen</button>' in year_row and '<form' not in year_row and '<select' not in year_row
        # der Knopf bleibt stehen und klappt auf und zu: Nach „Abbrechen“ lässt sich das Formular wieder öffnen
        assert f"var f = document.getElementById('depr_form_{asset}_{year}'); f.style.display = f.style.display === 'none' ? 'block' : 'none';" in year_row
        assert re.match(rf'<tr class="planForm"><td colspan="{PLAN_COLUMNS}"><div id="depr_form_{asset}_{year}" style="display:none">', form_row)
        assert 'width:' not in form_row                                                    # die Felder nehmen die Breite der Maske
    assert block.count('class="planForm"') == 2                                           # künftige Jahre bucht niemand
    assert html.count(f'action="/assets/depreciate"') == 2


def test_a_booked_year_has_no_form_row(plan, tmp_db):
    asset, first, _html, _block = plan
    from tests.test_depreciation_booking import _book
    _book(tmp_db, asset, first)
    block = PageAssetView(tmp_db, asset)
    assert f'depr_form_{asset}_{first}' not in block and block.count('class="planForm"') == 1
    assert re.search(rf'<tr class="row-ok"><td>{first}</td>', block)


def test_the_booking_form_still_sends_every_field(plan):
    asset, first, _html, block = plan
    one = block[block.index(f'id="depr_form_{asset}_{first}"') - 5:]
    fields = form_fields(one[:one.index('</form>') + 7], '/assets/depreciate')
    assert set(fields) == {'asset_id', 'year', 'asset_coa_id', 'coa_id', 'description'}
    assert (fields['asset_id'], fields['year']) == ([str(asset)], [str(first)])


def test_extensions_and_preview_use_the_same_table(tmp_db):
    asset = tmp_db.insert_asset('Hauptanlage', f'{this_year()}-01-10', 2400.0, 4, coa_id=_coa(tmp_db, 500))
    tmp_db.insert_asset('Erweiterung', f'{this_year()}-02-10', 600.0, 4, coa_id=_coa(tmp_db, 500), parent_id=asset)
    html = PageAssetView(tmp_db, asset)
    extensions = html[html.index('Erweiterungen / Nachkäufe'):html.index('id="sell_form"')]
    assert '<div class="tableScroll"><table class="reportTable planTable">' in extensions and '<td class="num">600,00 €</td>' in extensions
    preview = html[html.index('id="afa_preview"'):html.index('id="afa_table"')]
    assert '<div class="tableScroll"><table class="reportTable planTable">' in preview and '<th class="num planWide">AK/Buchwert</th>' in preview
    assert "cell.className = column === 1 ? 'num planWide' : 'num';" in script_file('assets')              # die Zeilen legt das Skript an
    for block in (extensions, preview):
        assert 'border="1"' not in block and 'border-collapse' not in block


# ── Kontaktliste ─────────────────────────────────────────────────────────────
def test_the_contact_list_is_compact_and_an_address_may_break_at_the_at_sign(tmp_db):
    tmp_db.insert_contact(contact_type='customer', entity_type='company', company_name='Beispiel <GmbH>', email='rechnung<b>@beispiel-kunde.example.com', country='DE',
                          type_keys=['customer'])
    html = PageContacts(tmp_db)
    assert '<table class="compactList">' in html
    assert '<td>rechnung&lt;b&gt;@<wbr>beispiel-kunde.example.com</td>' in html           # maskiert, und umbrechen darf nur die Anzeige
    assert 'padding-left: 5px' in rule('.compactList td, .compactList th')
    last = rule('.compactList td:last-child')                                              # Stift und Papierkorb: nebeneinander, und beim Rollen immer zu sehen
    assert 'white-space: nowrap' in last and 'position: sticky; right: 0' in last and 'background-color: inherit' in last


def test_the_list_of_accounts_is_compact_too(tmp_db):
    assert '<table class="compactList">\n            <tr><th>ID</th><th>SKR-Nr.</th>' in PageSkr(tmp_db)


def test_the_asset_list_lets_the_state_of_a_year_break_under_its_amount(tmp_db):
    tmp_db.insert_asset('Anlage', f'{this_year()}-01-10', 1800.0, 3, coa_id=_coa(tmp_db, 500))
    page = PageAssets(tmp_db)
    assert "<table class='docList compactList'>" in page
    row = re.search(r"<td class='num docStatus'>(.*?)</td>", page).group(1)
    assert row.startswith("<span class='nowrap'>600,00 €</span> <span ") and '● offen' in row
    assert 'white-space: nowrap' in rule('.nowrap')


# ── Stylesheet ───────────────────────────────────────────────────────────────
def test_every_length_in_the_stylesheets_has_a_unit():
    """„margin-top: 8“ übergeht der Browser: Der Abstand ist dann der voreingestellte. Eine 0 braucht keine Einheit."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static')
    for name in ('buch.css', 'mobil.css'):
        with open(os.path.join(path, name), encoding='utf-8') as handle:
            sheet = re.sub(r'/\*.*?\*/', '', handle.read(), flags=re.S)
        lengths = re.findall(r'(?<![-\w])((?:margin|padding|border-radius|width|height|min-width|max-width|min-height|max-height|top|right|bottom|left|gap|font-size)(?:-\w+)?):([^;}]*)', sheet)
        assert len(lengths) > 20
        assert [f'{name}: {prop}:{value}' for prop, value in lengths if re.search(r'(?<![\w.#(-])-?[1-9][\d.]*(?![\w.%])', value)] == []


def test_the_active_page_is_marked_by_a_class():
    assert 'color: #F48' in rule('.activePage') and '<span class="activePage">Stammdaten</span>' in Header1('masterdata')
