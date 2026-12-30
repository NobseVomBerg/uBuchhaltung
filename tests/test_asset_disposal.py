# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Abgang einer Anlage: Verkauf oder Verschrottung (``Database.sell_asset``, ``POST /assets/sell``).

* Im Abgangsjahr plant die App die AfA bis einschließlich des Abgangsmonats; der Buchwert danach ist der Restbuchwert beim Abgang. Was gebucht ist, bleibt.
* Ohne Erlös heißt der Abgang „Abgang“ (``scrapped``), sonst „Verkauft“ (``sold``). Datum und Erlös stehen an der Anlage und in der Liste und lassen sich berichtigen.
* Vor dem Kauf – auch dem einer Erweiterung – geht keine Anlage ab, und eine abgegangene Hauptanlage bekommt danach keine Erweiterung mehr.
* Als „Aktiv“ gespeichert, ist der Abgang ganz weg – aber nie durch ein Fenster, das ihn nicht kannte. Ein solches ersetzt ihn auch nicht.

Alle Namen und Beträge sind erfunden.
"""
from types import SimpleNamespace

import pytest

from db.core import RecordChanged
from money import to_minor
from tests.entry_form_helpers import coa, execute, query


@pytest.fixture
def world(tmp_db):
    return SimpleNamespace(db=tmp_db, expense=coa(tmp_db, 6220))


def asset_of(world, date='2025-01-10', price=6000.0, years=5, method='linear', **kw):
    return world.db.insert_asset('Drehbank', date, price, years, coa_id=coa(world.db, 520), depreciation_method=method, **kw)


def plan(world, asset):
    return [(entry['year'], entry['depreciation'], entry['book_value_end']) for entry in world.db.depreciation_plan(asset)]


def book(world, asset, *years):
    for year in years:
        world.db.book_depreciation(asset, year, coa_id_expense=world.expense)


# ── Die AfA im Abgangsjahr ───────────────────────────────────────────────────
@pytest.mark.parametrize('sold, amount', [('2027-01-01', 100.0), ('2027-01-31', 100.0), ('2027-03-15', 300.0), ('2027-11-30', 1100.0), ('2027-12-01', 1200.0)])
def test_the_month_of_the_disposal_counts_in_full(world, sold, amount):
    asset = asset_of(world)
    world.db.sell_asset(asset, sold, 100)
    assert plan(world, asset) == [(2025, 1200.0, 4800.0), (2026, 1200.0, 3600.0), (2027, amount, 3600.0 - amount)]


def test_bought_and_sold_in_the_same_year(world):
    asset = asset_of(world, date='2026-03-20')
    world.db.sell_asset(asset, '2026-06-02', 5000)
    assert plan(world, asset) == [(2026, 400.0, 5600.0)]                                       # März bis Juni: vier Monate
    world.db.sell_asset(asset, '2026-03-20', 5000)
    assert plan(world, asset) == [(2026, 100.0, 5900.0)]


def test_a_disposal_in_the_last_year_of_the_useful_life(world):
    """Kauf Juli 2021, fünf Jahre: 2026 läuft bis Juni. Abgang im April: vier von sechs Monaten; ab Juni ist die Anlage ohnehin abgeschrieben."""
    asset = asset_of(world, date='2021-07-01')
    assert plan(world, asset)[-1] == (2026, 600.0, 0.0)
    world.db.sell_asset(asset, '2026-04-10', 100)
    assert plan(world, asset)[-1] == (2026, 400.0, 200.0)
    for sold in ('2026-06-01', '2026-09-30'):
        world.db.sell_asset(asset, sold, 100)
        assert plan(world, asset)[-1] == (2026, 600.0, 0.0)


def test_degressive_depreciation_counts_by_months_as_well(world):
    asset = asset_of(world, date='2025-07-01', price=20000.0, method='degressive')
    world.db.sell_asset(asset, '2026-05-31', 9000)
    assert plan(world, asset) == [(2025, 2500.0, 17500.0), (2026, 1822.92, 15677.08)]            # 4.375,00 × 5/12 = 1.822,9167


def test_a_low_value_asset_is_written_off_in_full(world):
    asset = asset_of(world, date='2026-02-10', price=700.0)
    world.db.sell_asset(asset, '2026-03-01', 50)
    assert plan(world, asset) == [(2026, 700.0, 0.0)]


def test_the_open_year_of_a_deviating_history_counts_by_months(world):
    asset = asset_of(world)
    execute(world.db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Status) VALUES (?, 2025, ?, 0, 'booked')", (asset, to_minor(1000)))
    assert plan(world, asset)[1] == (2026, 1250.0, 3750.0)
    world.db.sell_asset(asset, '2026-04-30', 100)
    assert plan(world, asset) == [(2025, 1000.0, 5000.0), (2026, 416.67, 4583.33)]


def test_a_later_extension_counts_by_months_with_the_rest(world):
    asset = asset_of(world)
    world.db.insert_asset('Futter', '2027-02-01', 900.0, 5, parent_id=asset)
    assert plan(world, asset)[2] == (2027, 1500.0, 3000.0)
    world.db.sell_asset(asset, '2027-08-10', 100)
    assert plan(world, asset)[2] == (2027, 1000.0, 3500.0)


def test_an_amount_after_the_useful_life_stays_whole(world):
    """Eine Erweiterung nach dem Ende der Nutzungsdauer steht ganz in ihrem Jahr, auch wenn die Anlage in ihm abgeht."""
    asset = asset_of(world, date='2020-01-10')
    world.db.insert_asset('Futter', '2026-02-01', 900.0, 5, parent_id=asset)
    world.db.sell_asset(asset, '2026-08-10', 100)
    assert plan(world, asset)[-1] == (2026, 900.0, 0.0)


@pytest.mark.parametrize('legacy', ['2027', '2027.03.01', '2027-13-45'])
def test_a_date_without_a_month_counts_the_whole_year(world, legacy):
    asset = asset_of(world)
    execute(world.db, "UPDATE Assets SET SaleDate = ?, Status = 'sold' WHERE ID = ?", (legacy, asset))
    assert plan(world, asset)[-1] == (2027, 1200.0, 2400.0)


# ── Was gebucht ist, bleibt ──────────────────────────────────────────────────
@pytest.mark.parametrize('source', ['App', 'Import'])
def test_a_year_booked_in_full_before_the_disposal_stays(world, source):
    """Und die Anlage bleibt bei der Formel: 2025 und 2026 fehlen noch und lassen sich buchen."""
    asset = asset_of(world)
    if source == 'App':
        book(world, asset, 2027)
    else:
        execute(world.db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Status) VALUES (?, 2027, ?, 0, 'booked')", (asset, to_minor(1200)))
    world.db.sell_asset(asset, '2027-03-15', 100)
    assert plan(world, asset) == [(2025, 1200.0, 4800.0), (2026, 1200.0, 3600.0), (2027, 1200.0, 2400.0)]
    assert [(entry['bookable'], entry['method']) for entry in world.db.depreciation_plan(asset)] == [(True, 'linear'), (True, 'linear'), (False, 'linear')]


def test_the_book_value_goes_on_from_the_part_of_the_year(world):
    """Ein nach dem Abgang gebuchtes Jahr steht da, wie es in den Büchern steht, und schließt an das anteilige an – das offene dazwischen gibt es nicht mehr."""
    asset = asset_of(world)
    book(world, asset, 2025, 2028)
    world.db.sell_asset(asset, '2026-06-10', 100)
    assert plan(world, asset) == [(2025, 1200.0, 4800.0), (2026, 600.0, 4200.0), (2028, 1200.0, 3000.0)]
    assert [entry['book_value_start'] for entry in world.db.depreciation_plan(asset)] == [6000.0, 4800.0, 4200.0]


def test_the_year_of_the_disposal_is_booked_with_its_part_and_the_years_before_stay_bookable(world):
    asset = asset_of(world)
    world.db.sell_asset(asset, '2027-03-15', 100)
    book(world, asset, 2027)
    assert query(world.db, 'SELECT Amount, DateBooking FROM Bookings') == [(to_minor(300), '2027-12-31')]
    assert query(world.db, 'SELECT DepreciationAmount, BookValue FROM AssetDepreciations') == [(to_minor(300), to_minor(3300))]
    assert plan(world, asset) == [(2025, 1200.0, 4800.0), (2026, 1200.0, 3600.0), (2027, 300.0, 3300.0)]
    assert [entry['bookable'] for entry in world.db.depreciation_plan(asset)] == [True, True, False]
    book(world, asset, 2025, 2026)
    assert plan(world, asset) == [(2025, 1200.0, 4800.0), (2026, 1200.0, 3600.0), (2027, 300.0, 3300.0)]


def test_after_the_booking_is_deleted_the_year_counts_by_months(world):
    asset = asset_of(world)
    book(world, asset, 2027)
    world.db.sell_asset(asset, '2027-03-15', 100)
    (booking,), = query(world.db, 'SELECT ID FROM Bookings')
    world.db.delete_transaction(booking)
    assert plan(world, asset)[-1] == (2027, 300.0, 3300.0)


# ── Status, Datum und Erlös ──────────────────────────────────────────────────
def disposal(world, asset):
    return query(world.db, 'SELECT Status, SaleDate, SalePrice FROM Assets WHERE ID = ?', (asset,))[0]


def test_without_proceeds_the_asset_is_scrapped_and_the_disposal_can_be_corrected(world):
    asset = asset_of(world)
    world.db.sell_asset(asset, '2026-03-15', 0)
    assert disposal(world, asset) == ('scrapped', '2026-03-15', 0)
    world.db.sell_asset(asset, '2026-04-15', 0.01)
    assert disposal(world, asset) == ('sold', '2026-04-15', 100)
    world.db.sell_asset(asset, '2026-04-15', None)
    assert disposal(world, asset) == ('scrapped', '2026-04-15', 0)


def test_a_sale_with_unknown_proceeds_stays_one_when_only_its_date_changes(world):
    """Der Import nennt den Erlös nicht: Ohne Angabe bleibt er unbekannt, eine 0 heißt „kein Erlös“."""
    asset = asset_of(world)
    execute(world.db, "UPDATE Assets SET SaleDate = '2026-03-15', Status = 'sold' WHERE ID = ?", (asset,))
    world.db.sell_asset(asset, '2026-04-15', None)
    assert disposal(world, asset) == ('sold', '2026-04-15', None)
    world.db.sell_asset(asset, '2026-04-15', 0)
    assert disposal(world, asset) == ('scrapped', '2026-04-15', 0)


def test_no_asset_goes_before_its_extension(world):
    """Sonst zählte ihr Betrag in einem Jahr, in dem es die Anlage nicht mehr gab, oder in keinem."""
    asset = asset_of(world)
    world.db.insert_asset('Futter', '2026-10-01', 900.0, 5, parent_id=asset)
    for day in ('2025-12-31', '2026-09-30'):
        with pytest.raises(ValueError, match='^Eine Erweiterung ist erst nach diesem Tag angeschafft – bitte eines der beiden Daten prüfen.$'):
            world.db.sell_asset(asset, day, 100)
    assert disposal(world, asset) == ('active', None, None)
    world.db.sell_asset(asset, '2026-10-01', 100)
    assert disposal(world, asset) == ('sold', '2026-10-01', to_minor(100))


def test_proceeds_can_be_corrected_where_the_dates_already_contradict_each_other(world):
    """Ein Bestand mit einem Abgang vor dem Kauf oder vor einer Erweiterung: Geprüft wird nur ein neues Datum."""
    asset = asset_of(world)
    world.db.insert_asset('Futter', '2026-10-01', 900.0, 5, parent_id=asset)
    for day in ('2024-12-31', '2026-03-15'):
        execute(world.db, "UPDATE Assets SET SaleDate = ?, SalePrice = 0, Status = 'sold' WHERE ID = ?", (day, asset))
        world.db.sell_asset(asset, day, 250)
        assert disposal(world, asset) == ('sold', day, to_minor(250))
        with pytest.raises(ValueError):
            world.db.sell_asset(asset, day[:-1] + '0', 250)


def test_an_older_window_does_not_replace_a_disposal(world):
    asset = asset_of(world)
    state = world.db.record_state('Assets', asset)
    world.db.sell_asset(asset, '2026-06-30', 100, loaded_state=state)
    with pytest.raises(RecordChanged):
        world.db.sell_asset(asset, '2025-06-30', 0, loaded_state=state)
    assert disposal(world, asset) == ('sold', '2026-06-30', to_minor(100))


def test_no_asset_goes_before_it_is_bought(world):
    asset = asset_of(world)
    with pytest.raises(ValueError, match='^Der Abgang liegt vor dem Anschaffungsdatum.$'):
        world.db.sell_asset(asset, '2025-01-09', 100)
    assert disposal(world, asset) == ('active', None, None)
    world.db.sell_asset(asset, '2025-01-10', 100)
    assert disposal(world, asset) == ('sold', '2025-01-10', to_minor(100))


def save(world, asset, status, **kw):
    row = world.db.get_asset_by_id(asset)
    world.db.update_asset(asset, row[2], row[6], row[7], row[8], coa_id=row[5], depreciation_method=row[9], status=status, **kw)


def test_active_again_takes_the_disposal_back(world):
    asset = asset_of(world)
    world.db.sell_asset(asset, '2026-03-15', 100)
    for status in ('sold', 'scrapped'):
        save(world, asset, status)
        assert disposal(world, asset) == (status, '2026-03-15', to_minor(100))
    save(world, asset, 'active')
    assert disposal(world, asset) == ('active', None, None)
    assert [year for year, _amount, _left in plan(world, asset)] == [2025, 2026, 2027, 2028, 2029]


def test_an_active_asset_that_still_has_a_disposal_loses_it_when_saved_as_active(world):
    """Eine Altlast, die ihre Seite nennt (``test_asset_form.py``): Der Plan endet mit dem Abgang, obwohl die Anlage aktiv heißt."""
    asset = asset_of(world)
    execute(world.db, "UPDATE Assets SET SaleDate = '2026-03-15', SalePrice = 5 WHERE ID = ?", (asset,))
    assert [year for year, _amount, _left in plan(world, asset)] == [2025, 2026]
    save(world, asset, 'active')
    assert disposal(world, asset) == ('active', None, None) and [year for year, _amount, _left in plan(world, asset)] == [2025, 2026, 2027, 2028, 2029]


def test_a_mask_from_before_the_disposal_does_not_take_it_back(world):
    asset = asset_of(world)
    state = world.db.record_state('Assets', asset)
    save(world, asset, 'active', loaded_state=state)                                            # unverändert: derselbe Stand
    world.db.sell_asset(asset, '2026-03-15', 100)
    with pytest.raises(RecordChanged):
        save(world, asset, 'active', loaded_state=state)
    assert disposal(world, asset) == ('sold', '2026-03-15', to_minor(100))
    save(world, asset, 'active', loaded_state=world.db.record_state('Assets', asset))
    assert disposal(world, asset) == ('active', None, None) and world.db.record_state('Assets', asset) == state and world.db.record_state('Assets', 99999) is None
