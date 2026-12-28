# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der AfA-Plan nach der Formel (``Database.calculate_depreciation_plan``) und der Höchstsatz der degressiven AfA (``db.assets.degressive_limit``).

* Linear wie degressiv endet der Plan mit dem letzten Monat der Nutzungsdauer (Kaufmonat + 12 × Jahre), das letzte Jahr bekommt den Rest: kein Jahr danach mit einem Cent.
* Degressiv gilt je Jahr der Satz vom Restbuchwert, im Kaufjahr nach Monaten. Sobald der Restbuchwert, verteilt auf die restlichen **Monate**, mindestens so viel ergibt,
  rechnet der Plan linear weiter, und dabei bleibt es.
* Der Satz steht an der Anlage; ohne Angabe sind es 25 %.
* Was schon gebucht ist, bleibt: Ein gebuchtes Jahr aus der Zeit vor dem Wechsel stimmt weiter auf den Cent mit der Formel überein.

Alle Beträge sind erfunden, bis auf das Rechenbeispiel der amtlichen Hinweise zu § 7 EStG (H 7.4).
"""
import random
from fractions import Fraction

import pytest

from db.assets import DEGRESSIVE_DEFAULT_BP, degressive_limit
from money import to_minor
from tests.entry_form_helpers import coa


def _plan(db, price, date, years, method='degressive', rate_bp=None):
    return [(entry['year'], entry['depreciation'], entry['method']) for entry in db.calculate_depreciation_plan(price, date, years, method, rate_bp)]


def _amounts(*args, **kw):
    return [amount for _year, amount, _method in _plan(*args, **kw)]


# ── Beispiele von Hand ───────────────────────────────────────────────────────
def test_the_official_example_with_a_purchase_in_april(tmp_db):
    """60.000 €, April 2024, 6 Jahre, 20 %: Ab 2026 verteilt sich der Rest von 40.800 € auf 51 Monate, 2030 bleiben drei davon."""
    assert _plan(tmp_db, 60000.0, '2024-04-10', 6, rate_bp=2000) == [
        (2024, 9000.0, 'degressiv'), (2025, 10200.0, 'degressiv'), (2026, 9600.0, 'linear'), (2027, 9600.0, 'linear'), (2028, 9600.0, 'linear'), (2029, 9600.0, 'linear'),
        (2030, 2400.0, 'linear')]


@pytest.mark.parametrize('date, amounts', [
    ('2025-12-15', [416.67, 4895.83, 3750.0, 3750.0, 3750.0, 3437.5]),            # 2030: elf Monate
    ('2025-07-01', [2500.0, 4375.0, 3750.0, 3750.0, 3750.0, 1875.0]),             # 2030: sechs Monate
    ('2025-01-02', [5000.0, 3750.0, 3750.0, 3750.0, 3750.0]),                     # ein Kauf im Januar endet nach fünf vollen Jahren
])
def test_the_rest_spreads_over_the_remaining_months(tmp_db, date, amounts):
    assert _amounts(tmp_db, 20000.0, date, 5) == amounts and sum(map(to_minor, amounts)) == to_minor(20000)
    methods = [method for _year, _amount, method in _plan(tmp_db, 20000.0, date, 5)]
    assert methods.index('linear') == (1 if date == '2025-01-02' else 2)          # Januar: 2026 sind beide Beträge gleich hoch, dann gilt schon der lineare


def test_the_rate_of_the_asset_counts(tmp_db):
    """30 % statt 25 %: 2030 sind noch 44 Monate übrig (27,3 % im Jahr, weniger als 30 %), 2031 noch 32 (37,5 %) – erst da wechselt der Plan."""
    plan = _plan(tmp_db, 20000.0, '2025-09-10', 8, rate_bp=3000)
    assert plan[:5] == [(2025, 2000.0, 'degressiv'), (2026, 5400.0, 'degressiv'), (2027, 3780.0, 'degressiv'), (2028, 2646.0, 'degressiv'), (2029, 1852.2, 'degressiv')]
    assert plan[5:] == [(2030, 1296.54, 'degressiv'), (2031, 1134.47, 'linear'), (2032, 1134.47, 'linear'), (2033, 756.32, 'linear')]
    assert _amounts(tmp_db, 20000.0, '2025-09-10', 8)[:2] == [1666.67, 4583.33]   # ohne Angabe 25 %
    assert DEGRESSIVE_DEFAULT_BP == 2500


@pytest.mark.parametrize('rate_bp', [None, 0, -5, 10001])
def test_a_rate_that_is_none_counts_as_25_percent(tmp_db, rate_bp):
    """Leer (Anlagen von früher) oder keiner zwischen 0 und 100 % (SQL-Konsole): 25 %, nie ein Plan ohne Ende."""
    assert _amounts(tmp_db, 20000.0, '2025-07-01', 5, rate_bp=rate_bp) == [2500.0, 4375.0, 3750.0, 3750.0, 3750.0, 1875.0]


def test_a_short_life_is_linear_from_the_start(tmp_db):
    """Drei Jahre sind 33,3 % im Jahr, mehr als jeder degressive Satz: Der Plan ist Jahr für Jahr der lineare."""
    for month in range(1, 13):
        date = f'2026-{month:02d}-15'
        assert _plan(tmp_db, 3000.0, date, 3, rate_bp=3000) == _plan(tmp_db, 3000.0, date, 3, 'linear')


def test_a_linear_plan_ends_with_the_useful_life(tmp_db):
    assert _amounts(tmp_db, 1000.0, '2026-01-10', 3, 'linear') == [333.33, 333.33, 333.34]             # der Cent steht im letzten Jahr, nicht in einem vierten
    assert _amounts(tmp_db, 1000.0, '2026-04-10', 3, 'linear') == [250.0, 333.33, 333.33, 83.34]
    assert _amounts(tmp_db, 2000.0, '2026-01-10', 3, 'linear') == [666.67, 666.67, 666.66]


def test_low_value_assets_and_missing_values_stay_as_they_were(tmp_db):
    assert _plan(tmp_db, 800.0, '2026-05-10', 5) == [(2026, 800.0, 'GWG')] == _plan(tmp_db, 800.0, '2026-05-10', 5, 'linear')
    for values in ((0, '2026-01-01', 5), (None, '2026-01-01', 5), (1000.0, '', 5), (1000.0, None, 5), (1000.0, 'gestern', 5), (1000.0, '2026-01-01', 0), (1000.0, '2026-01-01', None),
                   (1000.0, '2026-01-01', -2), (1000.0, '2026-01-01', 5000)):
        assert _plan(tmp_db, *values) == _plan(tmp_db, *values, 'linear') == []


# ── Jede Anlage ──────────────────────────────────────────────────────────────
def _exact(price, month, years, rate):
    """Die ungerundeten Beträge je Jahr, unabhängig vom Programm gerechnet: ``(Betrag, linear?)``."""
    rest, left, amounts, linear = Fraction(price), 12 * years, [], False
    for index in range(years + 1):
        months = min(left, 13 - month if index == 0 else 12)
        if not months:
            break
        by_months, by_rate = rest * 12 / left, rest * rate
        linear = linear or by_months >= by_rate
        amount = rest * months / left if linear else by_rate * months / 12
        amounts.append((amount, linear))
        rest, left = rest - amount, left - months
    return amounts


@pytest.mark.parametrize('seed', range(4))
def test_any_plan_adds_up_and_follows_the_rule(tmp_db, seed):
    source = random.Random(20600 + seed)
    for _ in range(300):
        cents, month, years = source.randint(80001, 9_000_000), source.randint(1, 12), source.randint(1, 25)
        rate_bp = min(3000, 30000 // years, source.choice([10000, 2000, source.randint(1, 3000)]))
        case = (cents, month, years, rate_bp)
        plan = tmp_db.calculate_depreciation_plan(cents / 100, f'2025-{month:02d}-20', years, 'degressive', rate_bp)
        exact = _exact(Fraction(cents, 100), month, years, Fraction(rate_bp, 10000))

        assert [entry['year'] for entry in plan] == list(range(2025, 2025 + len(exact))), case              # bis zum letzten Monat der Nutzungsdauer, kein Jahr mehr
        assert sum(to_minor(entry['depreciation']) for entry in plan) == cents * 100, case
        for entry, (amount, _linear) in zip(plan, exact):
            assert abs(Fraction(to_minor(entry['depreciation']), 10000) - amount) <= Fraction(years + 1, 100), (case, entry)       # Rundung der Jahre davor
            assert to_minor(entry['book_value_start']) - to_minor(entry['depreciation']) == to_minor(entry['book_value_end']), (case, entry)
        methods = [entry['method'] for entry in plan]
        assert methods == sorted(methods), case                                                              # 'degressiv' vor 'linear': einmal gewechselt, nie zurück
        assert plan[-1]['book_value_end'] == 0.0 and min(entry['depreciation'] for entry in plan) >= 0, case


@pytest.mark.parametrize('rate_bp', [6000, 9999, 10000])
def test_a_plan_ends_early_when_nothing_is_left(tmp_db, rate_bp):
    """Ein Satz weit über jedem Höchstsatz: Der Plan bleibt endlich, kein Betrag ist negativ, die Summe stimmt."""
    for years in (4, 25, 100):
        plan = tmp_db.calculate_depreciation_plan(12345.67, '2026-04-10', years, 'degressive', rate_bp)
        assert 2 <= len(plan) <= years + 1 and min(entry['depreciation'] for entry in plan) >= 0
        assert sum(to_minor(entry['depreciation']) for entry in plan) == to_minor(12345.67) and plan[-1]['book_value_end'] == 0.0


# ── Schon Gebuchtes ──────────────────────────────────────────────────────────
def _former(price, month, years, method):
    """Die Beträge, die das Programm bis 2.15.x plante und buchte."""
    amounts, rest, elapsed = [], price, 0
    while rest > 0.005:
        if method == 'linear':
            amount = price / years if elapsed else price / years * (13 - month) / 12
        else:
            amount = max(rest / max(1, years - elapsed), rest * 0.25)
            amount = amount if elapsed else amount * (13 - month) / 12
        amounts.append(round(min(amount, rest), 2))
        rest, elapsed = round(rest - amounts[-1], 2), elapsed + 1
    return amounts


@pytest.mark.parametrize('method', ['linear', 'degressive'])
def test_the_years_booked_so_far_still_match_the_formula(tmp_db, method):
    """Ein gebuchtes Jahr, das um einen Cent abweicht, machte aus dem degressiven Plan einen linearen (Fortschreibung). Linear stimmt jedes Jahr außer dem letzten, degressiv
    jedes Jahr bis zum Wechsel – bei einem Kauf im Januar auch die danach."""
    source = random.Random(20616)
    for _ in range(1500):
        cents, month, years = source.randint(80001, 9_000_000), source.choice([1, 1, 4, 7, 12]), source.randint(1, 20)
        former = _former(cents / 100, month, years, method)
        plan = tmp_db.calculate_depreciation_plan(cents / 100, f'2025-{month:02d}-20', years, method)
        if method == 'linear' or month == 1:
            same = len(plan) - 1                                                          # das letzte Jahr nimmt den Rest auf
        else:
            same = sum(entry['method'] == 'degressiv' for entry in plan)
        assert [entry['depreciation'] for entry in plan[:same]] == former[:same], (cents, month, years)


def _asset(db, **kw):
    values = {'name': 'Fräse', 'purchase_date': '2025-12-15', 'purchase_price': 20000.0, 'useful_life_years': 5, 'depreciation_method': 'degressive', 'coa_id': coa(db, 520), **kw}
    return db.insert_asset(**values)


def _stored(db, asset):
    return [(entry['year'], entry['depreciation'], entry['booked']) for entry in db.depreciation_plan(asset)]


def test_booked_years_stay_and_only_open_ones_change(db_with_coa):
    db = db_with_coa
    asset = _asset(db)
    for year in (2025, 2026):
        db.book_depreciation(asset, year, coa_id_expense=coa(db, 6220))
    assert _stored(db, asset) == [(2025, 416.67, True), (2026, 4895.83, True), (2027, 3750.0, False), (2028, 3750.0, False), (2029, 3750.0, False), (2030, 3437.5, False)]


def test_a_year_booked_with_the_former_amount_spreads_the_rest_over_the_remaining_months(db_with_coa):
    """Kauf Juli 2023, 2025 mit dem früheren Betrag gebucht (4.375 statt 3.750 €): Er bleibt, der Rest von 8.750 € verteilt sich auf die 30 Monate bis Juni 2028."""
    db = db_with_coa
    asset = _asset(db, purchase_date='2023-07-10')
    with db.transaction() as tx:
        tx.conn.executemany("INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Status) VALUES (?, ?, ?, 0, 'booked')",
                            [(asset, 2023, to_minor(2500)), (asset, 2024, to_minor(4375)), (asset, 2025, to_minor(4375))])
    assert _stored(db, asset) == [(2023, 2500.0, True), (2024, 4375.0, True), (2025, 4375.0, True), (2026, 3500.0, False), (2027, 3500.0, False), (2028, 1750.0, False)]


def test_the_plan_of_an_asset_uses_its_own_rate(db_with_coa):
    db = db_with_coa
    asset = _asset(db, purchase_date='2025-09-10', useful_life_years=8, degressive_rate_bp=3000)
    db.book_depreciation(asset, 2025, coa_id_expense=coa(db, 6220))
    assert _stored(db, asset)[:3] == [(2025, 2000.0, True), (2026, 5400.0, False), (2027, 3780.0, False)]
    row = db.get_asset_by_id(asset)
    db.update_asset(asset, row[2], row[6], row[7], row[8], coa_id=row[5], depreciation_method='degressive', degressive_rate_bp=2500)
    assert _stored(db, asset)[0] == (2025, 2000.0, True) and _stored(db, asset)[1][1] != 5400.0             # gebucht ist gebucht, offen rechnet neu


# ── Der Höchstsatz ───────────────────────────────────────────────────────────
@pytest.mark.parametrize('date, years, limit', [
    ('2020-01-01', 5, 2500), ('2022-12-31', 10, 2500), ('2021-06-15', 11, 2272), ('2021-06-15', 25, 1000),                 # das 2,5-Fache, höchstens 25 %
    ('2023-01-01', 5, 0), ('2024-03-31', 5, 0),
    ('2024-04-01', 5, 2000), ('2024-12-31', 10, 2000), ('2024-07-01', 11, 1818),                                            # das Doppelte, höchstens 20 %
    ('2025-01-01', 5, 0), ('2025-06-30', 5, 0),
    ('2025-07-01', 5, 3000), ('2027-12-31', 10, 3000), ('2026-02-10', 11, 2727), ('2026-02-10', 13, 2307), ('2026-02-10', 20, 1500),        # das Dreifache, höchstens 30 %
    ('2028-01-01', 5, 0),
    ('2019-12-31', 5, None), ('1999-05-05', 5, None),                                                                       # davor kennt die App keine Sätze
    ('', 5, None), (None, 5, None), ('gestern', 5, None), ('2026-02-10', 0, None), ('2026-02-10', None, None), ('2026-02-10', 'fünf', None), ('2026-02-10', -1, None),
])
def test_the_limit_depends_on_the_day_of_purchase_and_the_useful_life(date, years, limit):
    assert degressive_limit(date, years) == limit
