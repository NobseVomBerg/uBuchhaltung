# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Import der WISO-Datenbank in einen Bestand, der die Anlagen schon kennt (``db/wiso_assets.py``, ``docs/regeln/import.md``, „Anlagen“).

Teil 1 – **Was in der App steht, bleibt:** Ein Verkauf, den nur die App kennt, ein eigener Name, eine eigene Nutzungsdauer. Kaufdatum und Preis führt die
Datenbank; jede Änderung daran steht im Ergebnis. AfA nach einem Verkauf, den nur die App kennt, kommt nicht dazu.

Teil 2 – **Jede Anlage der Datei hat genau eine Anlage in der App**, gleich wie oft der Import läuft: über Name, Kaufdatum und Preis, sonst über die
Inventarnummer zusammen mit dem Namen oder mit Kaufdatum und Preis – die Nummer allein sagt nicht, dass es dieselbe ist.

Den Stichtag gibt immer ``today`` vor, nie die Uhr. Alle Namen, Nummern und Beträge sind erfunden.
"""
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace

import pytest

from db.wiso_assets import AppAsset, match_assets, merge_asset
from importers.wiso_fdb import WisoAsset, WisoDatabase
from money import to_minor
from tests.entry_form_helpers import execute, query
from tests.test_wiso_fdb_subaccounts_afa import _afa_bookings, _afa_records, _asset, _book_in_app, _fdb, _one_group, coa, run

JUNE, JANUARY_2027, JANUARY_2028 = '2026-06-30', '2027-01-15', '2028-01-15'                # Stichtage
SOLD = '2026-05-15'
CAR = _asset()                                                         # Dienstwagen, Nummer 1, Kauf 15.03.2024, 6.000 €, vier Jahre
STILL_SOLD = 'Dienstwagen: In der App am 15.05.2026 verkauft, in der Datenbank nicht – der Verkauf bleibt.'
WHOLE_YEAR = ('Dienstwagen: Die App plant die künftige AfA anders als WISO (2026: App 625,00 €, WISO 1.500,00 €). Beim Buchen in der App gilt der Plan der App – bitte '
              'prüfen.')                                               # im Jahr des Verkaufs: die App bis Mai, die Datenbank kennt ihn nicht
GONE = ('Dienstwagen: Steht so nicht (mehr) in der Datenbank, ihre Inventarnummer 1 trägt dort eine andere Anlage – bitte prüfen, ob es sie noch '
        'gibt.')
GROUPS = pytest.mark.parametrize('one_group', [False, True], ids=['eigene-Gruppen', 'eine-Gruppe'])


@pytest.fixture
def db(db_with_coa):
    """Der Kontenrahmen ohne die Anlagen der Beispieldaten."""
    for table in ('AssetDepreciations', 'Assets'):
        execute(db_with_coa, f'DELETE FROM {table}')
    return db_with_coa


def file_with(tmp_path, *assets, name='a.fdb', one_group=False):
    """Eine Datenbank mit diesen Anlagen und den AfA-Sätzen ihres Plans."""
    records = [record for asset in assets for record in _afa_records(asset)]
    return _fdb(tmp_path / name, _one_group(records) if one_group else records, assets=list(assets))


def laptop(number=None, id=9, label='Laptop', price=1200.0, purchase='2024-03-15', **extra):
    """Eine Anlage ohne Inventarnummer mit eigenem kleinem AfA-Plan."""
    return _asset(number=number, id=id, label=label, price=price, purchase=purchase,
                  plan=[('2024-12-31', 250.0, 250.0), ('2025-12-31', 300.0, 550.0), ('2026-12-31', 300.0, 850.0)], **extra)


def same_number(number, *assets):
    return [dict(asset, number=number) for asset in assets]


def assets_of(db):
    """Die Anlagen der App nach ID: (Nummer, Name, Kaufdatum, Preis in Euro)."""
    return [(number, name, date, price / 10000) for number, name, date, price in
            query(db, 'SELECT InventoryNumber, Name, PurchaseDate, PurchasePrice FROM Assets ORDER BY ID')]


def sale_of(db, name='Dienstwagen'):
    return query(db, 'SELECT SaleDate, SalePrice, Status FROM Assets WHERE Name = ?', (name,))[0]


def asset_id(db, name='Dienstwagen'):
    return query(db, 'SELECT ID FROM Assets WHERE Name = ?', (name,))[0][0]


def plan_of(db, name='Dienstwagen'):
    return query(db, 'SELECT Year, Status FROM AssetDepreciations WHERE Asset_ID = ? ORDER BY Year', (asset_id(db, name),))


def dump(db):
    with closing(sqlite3.connect(db.db_name)) as conn:
        return [line for line in conn.iterdump() if 'sqlite_sequence' not in line]      # der Zähler der Planzeilen läuft bei jedem Lauf weiter


# ── Teil 1: Was in der App steht, bleibt ─────────────────────────────────────

def test_an_asset_sold_in_the_app_stays_sold(db, tmp_path):
    path = file_with(tmp_path, CAR)
    run(db, path, today=JUNE)
    db.sell_asset(asset_id(db), SOLD, 4500)

    result = run(db, path, today=JUNE)

    assert sale_of(db) == (SOLD, 45000000, 'sold')
    assert result['asset_warnings'] == [STILL_SOLD, WHOLE_YEAR]
    open_years = [entry['year'] for entry in db.depreciation_plan(asset_id(db)) if entry['bookable']]
    assert open_years == [2026]                                         # nach dem Verkauf ist nichts mehr buchbar
    assert (result['depreciation_plan_mismatches'], result['depreciation_rest_warnings']) == (1, 0)


def test_an_asset_marked_as_gone_in_the_app_stays_gone(db, tmp_path):
    path = file_with(tmp_path, CAR)
    run(db, path, today=JUNE)
    execute(db, "UPDATE Assets SET Status = 'scrapped'")       # die Maske kennt den Status auch ohne Datum

    result = run(db, path, today=JUNE)

    assert sale_of(db) == (None, None, 'scrapped')
    assert 'Dienstwagen: In der App als abgegangen geführt, in der Datenbank nicht – das bleibt so.' in result['asset_warnings']


def test_a_sale_in_the_database_sells_the_asset_in_the_app(db, tmp_path):
    run(db, file_with(tmp_path, CAR), today=JUNE)
    sold = dict(CAR, sale=SOLD, plan=[*CAR['plan'][:2], ('2026-12-31', 625.0, 3375.0)])      # im Jahr des Verkaufs fünf Monate

    result = run(db, file_with(tmp_path, sold, name='sold.fdb'), today=JUNE)

    assert sale_of(db) == (SOLD, None, 'sold')
    assert result['asset_warnings'] == []                               # der gewöhnliche Fortgang, keine Abweichung


@pytest.mark.parametrize('status', ['sold', 'scrapped'])
def test_the_sale_of_the_database_replaces_the_one_of_the_app_and_says_so(db, tmp_path, status):
    run(db, file_with(tmp_path, CAR), today=JUNE)
    db.sell_asset(asset_id(db), SOLD, 4500)
    execute(db, 'UPDATE Assets SET Status = ?', (status,))
    sold = dict(CAR, sale='2026-06-01', plan=[*CAR['plan'][:2], ('2026-12-31', 750.0, 3500.0)])      # im Jahr des Verkaufs sechs Monate
    path = file_with(tmp_path, sold, name='sold.fdb')

    result = run(db, path, today=JUNE)

    assert sale_of(db) == ('2026-06-01', 45000000, status)     # den Erlös nennt die Datenbank nicht: Der von Hand bleibt
    assert result['asset_warnings'] == ['Dienstwagen: Aus der Datenbank übernommen: Verkauf am 01.06.2026 statt 15.05.2026.']
    assert run(db, path, today=JUNE)['asset_warnings'] == []


@GROUPS
def test_the_afa_after_a_sale_in_the_app_is_not_booked(db, tmp_path, one_group):
    path = file_with(tmp_path, CAR, one_group=one_group)
    run(db, path, today=JUNE)
    db.sell_asset(asset_id(db), SOLD, 4500)

    result = run(db, path, today=JANUARY_2028)

    assert [row[0] for row in _afa_bookings(db)] == ['2024-12-31', '2025-12-31', '2026-12-31']      # im Verkaufsjahr wie gehabt
    assert result['asset_warnings'] == [
        'Dienstwagen: In der App 2026 verkauft – die AfA der Datenbank für 2027 ist nicht angelegt.', STILL_SOLD]
    before = dump(db)
    assert run(db, path, today=JANUARY_2028)['asset_warnings'] == result['asset_warnings']
    assert dump(db) == before


def test_the_afa_booked_before_the_sale_was_entered_stays(db, tmp_path):
    path = file_with(tmp_path, CAR)
    run(db, path, today=JANUARY_2028)
    db.sell_asset(asset_id(db), SOLD, 4500)

    result = run(db, path, today=JANUARY_2028)

    assert [row[0][:4] for row in _afa_bookings(db)] == ['2024', '2025', '2026', '2027']
    assert plan_of(db)[3] == (2027, 'booked') and result['asset_warnings'] == [STILL_SOLD]


def test_a_sale_in_the_app_does_not_hold_back_the_afa_of_an_asset_sold_later_in_the_database(db, tmp_path):
    """Kennt die Datenbank selbst einen Verkauf, gilt ihrer – auch für die AfA."""
    run(db, file_with(tmp_path, CAR), today=JUNE)
    db.sell_asset(asset_id(db), SOLD, 4500)
    sold_later = dict(CAR, sale='2027-06-01', plan=CAR['plan'][:4])

    run(db, file_with(tmp_path, sold_later, name='later.fdb'), today=JANUARY_2028)

    assert [row[0][:4] for row in _afa_bookings(db)] == ['2024', '2025', '2026', '2027']
    assert sale_of(db) == ('2027-06-01', 45000000, 'sold')


def test_a_sold_asset_without_a_plan_in_the_database_leaves_no_rest_to_check(db, tmp_path):
    path = file_with(tmp_path, _asset(plan=[]))
    assert run(db, path, today=JUNE)['depreciation_rest_warnings'] == 1         # Vorbedingung: Die App plant Jahre, für die die Datenbank nichts plant
    db.sell_asset(asset_id(db), SOLD, 4500)
    assert run(db, path, today=JUNE)['depreciation_rest_warnings'] == 0


def test_a_name_and_a_useful_life_of_the_app_stay(db, tmp_path):
    path = file_with(tmp_path, CAR)
    run(db, path, today=JUNE)
    execute(db, "UPDATE Assets SET Name = 'Kombi', UsefulLifeYears = 6")

    result = run(db, path, today=JUNE)

    assert query(db, 'SELECT Name, UsefulLifeYears FROM Assets') == [('Kombi', 6)]
    assert result['asset_warnings'][0] == 'Dienstwagen: Nutzungsdauer in der App 6 Jahre, in der Datenbank 4 – die der App bleibt.'


def test_a_new_date_and_price_in_the_database_are_taken_over_and_named(db, tmp_path):
    run(db, file_with(tmp_path, CAR), today=JUNE)
    path = file_with(tmp_path, dict(CAR, purchase='2024-04-01', price=7200.0), name='new.fdb')

    result = run(db, path, today=JUNE)

    assert assets_of(db) == [('1', 'Dienstwagen', '2024-04-01', 7200.0)]
    assert result['asset_warnings'][0] == ('Dienstwagen: Aus der Datenbank übernommen: Kaufdatum 01.04.2024 statt 15.03.2024, '
                                           'Anschaffungswert 7.200,00 € statt 6.000,00 €.')


@contextmanager
def incomplete(monkeypatch, **missing):
    """Die Anlagen der Datei, wie der Leser sie liefert, solange sie in der Quelle unvollständig sind: ohne AfA-Plan und mit diesen Werten."""
    read = WisoDatabase.assets
    with monkeypatch.context() as patch:
        patch.setattr(WisoDatabase, 'assets', lambda self, *args: [replace(asset, depreciations=[], **missing) for asset in read(self, *args)])
        yield


def test_what_the_import_filled_in_for_a_missing_value_is_no_choice_of_the_user(db, tmp_path, monkeypatch):
    """Erst ohne Nutzungsdauer und Namen in der Quelle (der Import setzt „1 Jahr“ und „Anlagegut“), dann vollständig: Die Werte der Quelle kommen nach."""
    path = file_with(tmp_path, CAR)
    with incomplete(monkeypatch, useful_life_years=None, label=''):
        run(db, path, today='2024-06-30')
    assert query(db, 'SELECT Name, UsefulLifeYears FROM Assets') == [('Anlagegut', 1)]                    # Vorbedingung

    result = run(db, path, today=JUNE)

    assert query(db, 'SELECT Name, UsefulLifeYears FROM Assets') == [('Dienstwagen', 4)]
    assert result['asset_warnings'] == ['Dienstwagen: Aus der Datenbank übernommen: Name Dienstwagen statt Anlagegut, Nutzungsdauer 4 Jahre statt 1 Jahr.']
    assert [entry['year'] for entry in db.depreciation_plan(asset_id(db)) if entry['bookable']] == [2026, 2027, 2028]


def test_one_year_chosen_in_the_app_stays(db, tmp_path):
    """Ein Jahr ist auch eine echte Nutzungsdauer: an einer Anlage mit AfA-Plan und an einer, die der Nutzer selbst angelegt hat."""
    db.insert_asset('Laptop', '2024-03-15', 1200, 1)
    path = file_with(tmp_path, CAR, laptop(number=4))
    run(db, path, today=JUNE)
    execute(db, 'UPDATE Assets SET UsefulLifeYears = 1')

    result = run(db, path, today=JUNE)

    assert query(db, 'SELECT UsefulLifeYears FROM Assets') == [(1,), (1,)]
    assert 'Dienstwagen: Nutzungsdauer in der App 1 Jahr, in der Datenbank 4 – die der App bleibt.' in result['asset_warnings']


def test_a_missing_price_does_not_replace_the_one_of_the_app(db, tmp_path, monkeypatch):
    path = file_with(tmp_path, CAR)
    with incomplete(monkeypatch, purchase_price=0.0):
        run(db, path, today='2024-06-30')
        assert assets_of(db) == [('1', 'Dienstwagen', '2024-03-15', 0.0)]                                 # Vorbedingung
        execute(db, 'UPDATE Assets SET PurchasePrice = 60000000')

        result = run(db, path, today='2024-06-30')

    assert assets_of(db) == [('1', 'Dienstwagen', '2024-03-15', 6000.0)]
    assert [line for line in result['asset_warnings'] if 'Anschaffungswert' in line and 'statt' in line] == []


# ── Teil 2: Jede Anlage der Datei hat genau eine Anlage in der App ───────────

def test_an_asset_without_a_number_is_recognised_at_every_run(db, tmp_path):
    path = file_with(tmp_path, laptop())
    run(db, path, today=JUNE)
    before = dump(db)

    for _again in range(2):
        run(db, path, today=JUNE)
        assert dump(db) == before

    assert assets_of(db) == [(None, 'Laptop', '2024-03-15', 1200.0)]
    run(db, path, today=JANUARY_2027)
    assert plan_of(db, 'Laptop') == [(2024, 'booked'), (2025, 'booked'), (2026, 'booked')]


@pytest.mark.parametrize('change,expected', [
    (dict(label='Notebook'), (None, 'Laptop', '2024-03-15', 1200.0)),
    (dict(price=1500.0), (None, 'Laptop', '2024-03-15', 1500.0)),
    (dict(purchase='2024-04-02'), (None, 'Laptop', '2024-04-02', 1200.0)),
], ids=['Name', 'Preis', 'Kaufdatum'])
def test_two_of_name_date_and_price_are_enough_when_they_are_unique(db, tmp_path, change, expected):
    run(db, file_with(tmp_path, laptop()), today=JUNE)

    run(db, file_with(tmp_path, laptop(**change), name='new.fdb'), today=JUNE)

    assert assets_of(db) == [expected]


def test_one_of_name_date_and_price_is_not_enough(db, tmp_path):
    run(db, file_with(tmp_path, laptop()), today=JUNE)

    run(db, file_with(tmp_path, laptop(price=1500.0, purchase='2025-02-01'), name='new.fdb'), today=JUNE)

    assert [row[3] for row in assets_of(db)] == [1200.0, 1500.0]


def test_two_equal_assets_stay_two(db, tmp_path):
    path = file_with(tmp_path, laptop(id=9), laptop(id=10))
    first = run(db, path, today=JUNE)

    result = run(db, path, today=JUNE)

    assert len(assets_of(db)) == 2 and result['asset_warnings'] == first['asset_warnings']
    assert [line for line in result['asset_warnings'] if 'weitere' in line] == []


def test_two_assets_with_the_same_number_both_get_into_the_register(db, tmp_path):
    lathe, mill = same_number(7, _asset(number=1, label='Drehbank', price=9000.0), _asset(number=2, label='Fräse', price=5000.0, purchase='2024-05-02'))
    path = file_with(tmp_path, lathe, mill)

    result = run(db, path, today=JUNE)

    assert assets_of(db) == [('7', 'Drehbank', '2024-03-15', 9000.0), (None, 'Fräse', '2024-05-02', 5000.0)]
    assert 'Fräse: Ohne Inventarnummer angelegt – die 7 trägt schon eine andere Anlage.' in result['asset_warnings']
    before = dump(db)
    again = run(db, path, today=JUNE)
    assert dump(db) == before and [line for line in again['asset_warnings'] if 'angelegt' in line] == []


def test_an_asset_overwritten_by_an_older_import_comes_back(db, tmp_path):
    """Ältere Bestände: Von zwei Anlagen mit derselben Nummer steht nur die zweite da."""
    lathe, mill = same_number(7, _asset(number=1, label='Drehbank', price=9000.0), _asset(number=2, label='Fräse', price=5000.0, purchase='2024-05-02'))
    run(db, file_with(tmp_path, mill), today=JUNE)

    run(db, file_with(tmp_path, lathe, mill, name='both.fdb'), today=JUNE)

    assert assets_of(db) == [('7', 'Fräse', '2024-05-02', 5000.0), (None, 'Drehbank', '2024-03-15', 9000.0)]


def test_copies_left_by_older_imports_are_named_until_they_are_gone(db, tmp_path):
    path = file_with(tmp_path, laptop())
    run(db, path, today=JUNE)
    for _copy in range(2):
        execute(db, "INSERT INTO Assets (Name, PurchaseDate, PurchasePrice, UsefulLifeYears) VALUES ('Laptop', '2024-03-15', 12000000, 4)")

    result = run(db, path, today=JUNE)

    assert len(assets_of(db)) == 3                             # gelöscht wird nichts
    assert result['asset_warnings'][-1] == ('Laptop: In der App gibt es 2 weitere gleiche Anlagen (Name, Kaufdatum, Preis), die nicht in der '
                                            'Datenbank stehen – bitte prüfen, ob sie doppelt sind.')
    for (copy,) in query(db, 'SELECT ID FROM Assets ORDER BY ID LIMIT 2 OFFSET 1'):
        db.delete_asset(copy)
    assert [line for line in run(db, path, today=JUNE)['asset_warnings'] if 'weitere' in line] == []


@pytest.mark.parametrize('number,named', [(4, ['Laptop: Inventarnummer in der App INV-24-001, in der Datenbank 4 – die der App bleibt.']), (None, [])])
def test_an_equal_asset_entered_in_the_app_is_the_same_whatever_its_number(db, tmp_path, number, named):
    """Name, Kaufdatum und Preis gleich, und es gibt nur diese eine: Eine zweite Anlage schriebe dasselbe Gut noch einmal ab."""
    db.insert_asset('Laptop', '2024-03-15', 1200, 3)
    path = file_with(tmp_path, laptop(number=number))

    for _again in range(2):
        result = run(db, path, today=JUNE)
        assert assets_of(db) == [('INV-24-001', 'Laptop', '2024-03-15', 1200.0)]
        assert [line for line in result['asset_warnings'] if 'Inventarnummer in der App' in line] == named


def test_a_number_changed_in_the_app_stays_and_the_afa_does_not_double(db, tmp_path):
    path = file_with(tmp_path, CAR)
    run(db, path, today=JUNE)
    _book_in_app(db, 2026)
    execute(db, "UPDATE Assets SET InventoryNumber = 'A-1'")

    result = run(db, path, today=JANUARY_2027)

    assert assets_of(db) == [('A-1', 'Dienstwagen', '2024-03-15', 6000.0)] and result['depreciation_conflicts'] == 1
    assert [row[0][:4] for row in _afa_bookings(db)] == ['2024', '2025', '2026']


def test_numbers_exchanged_in_the_database_do_not_exchange_the_assets(db, tmp_path):
    """Zwei Anlagen vom selben Tag, in der Quelle die Nummern getauscht: Name, Preis und AfA bleiben, wo sie sind."""
    printer, server = _asset(number=1, id=5, label='Drucker', price=400.0), _asset(number=2, id=6, label='Server', price=8000.0)
    run(db, file_with(tmp_path, printer, server), today=JUNE)
    before = assets_of(db), plan_of(db, 'Drucker'), plan_of(db, 'Server')

    result = run(db, file_with(tmp_path, dict(printer, number=2), dict(server, number=1), name='b.fdb'), today=JUNE)

    assert (assets_of(db), plan_of(db, 'Drucker'), plan_of(db, 'Server')) == before
    assert [line for line in result['asset_warnings'] if 'übernommen' in line] == []
    assert 'Server: Inventarnummer in der App 2, in der Datenbank 1 – die der App bleibt.' in result['asset_warnings']


@pytest.mark.parametrize('change', [dict(price=6000.0, purchase='2025-05-02'), dict(price=900.0)], ids=['gleicher Preis', 'gleicher Tag'])
def test_a_number_given_to_another_asset_with_one_equal_value_overwrites_nothing(db, tmp_path, change):
    run(db, file_with(tmp_path, CAR), today=JUNE)
    cabinet = _asset(**{**dict(number=1, id=8, label='Schrank'), **change})
    result = run(db, file_with(tmp_path, cabinet, name='b.fdb'), today=JUNE)
    assert assets_of(db)[0] == ('1', 'Dienstwagen', '2024-03-15', 6000.0) and assets_of(db)[1][:2] == (None, 'Schrank')
    assert GONE in result['asset_warnings']


def test_an_asset_split_in_the_database_leaves_the_old_one_named(db, tmp_path):
    """Teilverkauf: Aus einer Anlage sind in der Quelle zwei geworden, beide mit ihrer Nummer. Die alte steht weiter in der App, bis der Nutzer sie löscht."""
    whole = _asset(label='Regal', price=1000.0)
    run(db, file_with(tmp_path, whole), today=JUNE)
    path = file_with(tmp_path, dict(whole, price=600.0), dict(whole, id=6, price=400.0, sale='2026-05-01'), name='b.fdb')
    named = ('Regal: Steht so nicht (mehr) in der Datenbank, ihre Inventarnummer 1 trägt dort eine andere Anlage – bitte prüfen, ob es sie noch gibt.')

    for _again in range(2):
        assert named in run(db, path, today=JUNE)['asset_warnings']
        assert [row[3] for row in assets_of(db)] == [1000.0, 600.0, 400.0]
    db.delete_asset(query(db, 'SELECT ID FROM Assets ORDER BY ID')[0][0])
    assert named not in run(db, path, today=JUNE)['asset_warnings']


def test_of_two_equal_assets_the_one_sold_in_the_app_is_the_one_sold_in_the_database(db, tmp_path):
    first, second = laptop(id=9), laptop(id=10)
    run(db, file_with(tmp_path, first, second), today=JUNE)
    db.sell_asset(query(db, 'SELECT ID FROM Assets ORDER BY ID')[0][0], SOLD, 100)

    result = run(db, file_with(tmp_path, first, dict(second, sale=SOLD), name='b.fdb'), today=JUNE)

    assert query(db, 'SELECT SaleDate, Status FROM Assets ORDER BY ID') == [(SOLD, 'sold'), (None, 'active')]
    assert [line for line in result['asset_warnings'] if 'verkauft' in line] == []


def test_a_number_given_later_goes_to_the_asset_that_is_there(db, tmp_path):
    """Die Anlage kam ohne Nummer, die App hat 2026 gebucht: Mit der Nummer ist sie dieselbe, und die AfA 2026 der Datenbank kommt nicht dazu."""
    run(db, file_with(tmp_path, laptop()), today=JUNE)
    db.book_depreciation(asset_id(db, 'Laptop'), 2026, coa_id_expense=coa(db, 6222))
    path = file_with(tmp_path, laptop(number=4), name='numbered.fdb')

    result = run(db, path, today=JANUARY_2027)

    assert assets_of(db) == [('4', 'Laptop', '2024-03-15', 1200.0)]
    assert result['depreciation_conflicts'] == 1
    assert [row[0][:4] for row in _afa_bookings(db)] == ['2024', '2025', '2026']


def test_a_number_that_belongs_to_another_asset_overwrites_nothing(db, tmp_path):
    """In der Quelle gelöscht und die Nummer neu vergeben: Name, Kaufdatum und Preis sind andere, also ist es eine andere Anlage."""
    run(db, file_with(tmp_path, CAR), today=JUNE)
    _book_in_app(db, 2026)
    path = file_with(tmp_path, laptop(number=1, purchase='2025-02-01'), name='reused.fdb')

    result = run(db, path, today=JANUARY_2027)

    assert assets_of(db) == [('1', 'Dienstwagen', '2024-03-15', 6000.0), (None, 'Laptop', '2025-02-01', 1200.0)]
    assert 'Laptop: Ohne Inventarnummer angelegt – die 1 trägt schon eine andere Anlage.' in result['asset_warnings']
    assert GONE in result['asset_warnings']
    assert result['depreciation_conflicts'] == 0                        # die in der App gebuchte AfA gehört zum Dienstwagen
    before = dump(db)
    run(db, path, today=JANUARY_2027)
    assert dump(db) == before


def test_an_asset_without_a_purchase_date_does_not_stop_the_others(db, tmp_path, monkeypatch):
    read = WisoDatabase.assets

    def without_date(self, missing=None):
        return [replace(asset, purchase_date=None) if asset.label == 'Laptop' else asset for asset in read(self, missing)]

    monkeypatch.setattr(WisoDatabase, 'assets', without_date)

    result = run(db, file_with(tmp_path, laptop(number=4), CAR), today=JUNE)

    assert [row[1] for row in assets_of(db)] == ['Dienstwagen']
    assert 'Laptop: Ohne Kaufdatum – nicht übernommen.' in result['asset_warnings']


def test_a_failure_in_the_middle_leaves_the_register_as_it_was(db, tmp_path, monkeypatch):
    run(db, file_with(tmp_path, CAR), today=JUNE)
    before = assets_of(db)
    path = file_with(tmp_path, dict(CAR, price=7200.0), laptop(number=4), name='new.fdb')
    execute(db, "CREATE TRIGGER broken BEFORE INSERT ON Assets BEGIN SELECT RAISE(ABORT, 'Platte voll'); END")

    with pytest.raises(sqlite3.DatabaseError):
        run(db, path, today=JUNE)

    assert assets_of(db) == before


# ── Die Zuordnung allein ─────────────────────────────────────────────────────

def _source(number, name='Laptop', date='2024-03-15', price=1200.0, sold=None):
    return WisoAsset(number=number, label=name, purchase_date=date, purchase_price=price, sale_date=sold)


def _row(id, number=None, name='Laptop', date='2024-03-15', price=1200, sold=None):
    return AppAsset(id, number, name, date, to_minor(price), 3, sold, None, 'sold' if sold else 'active', True)


def _ids(assets, rows):
    return [row.id if row else None for row in match_assets(assets, rows)]


def test_a_number_beats_equal_contents():
    assert _ids([_source(2), _source(1)], [_row(11, '1'), _row(12, '2')]) == [12, 11]


def test_two_assets_without_a_name_are_the_same_only_with_the_same_date_or_price():
    """Beide nennt die Quelle nicht; der Platzhalter der App ist kein gleicher Name. Die Nummer kann neu vergeben sein."""
    old = _row(1, '5', name='Anlagegut')
    assert _ids([_source(5, name='', date='2026-02-01', price=300.0)], [old]) == [None]
    assert _ids([_source(5, name='', price=300.0)], [old]) == _ids([_source(5, name='', date='2026-02-01')], [old]) == [1]
    assert _ids([_source(6, name='', price=400.0), _source(5, name='', price=300.0)], [old, _row(2, '6', name='Anlagegut')]) == [2, 1]
    assert _ids([_source(5, name='Anlagegut', date='2026-02-01', price=300.0)], [old]) == [None]
    assert _ids([_source(5, name='', date='2026-02-01', price=0.0)], [old._replace(price=0)]) == [None]       # 0 ist kein Preis
    assert _ids([_source(5, date='2026-02-01', price=300.0)], [_row(1, '5')]) == [1]           # derselbe Name genügt


def test_an_app_asset_serves_one_asset_of_the_file():
    assert _ids([_source(None), _source(None), _source(None)], [_row(11), _row(12)]) == [11, 12, None]


def test_equal_contents_go_first_whatever_the_order():
    """„Laptop 1.500“ steht vor „Laptop 1.200“: Die Anlage der App mit 1.200 gehört trotzdem der zweiten."""
    assert _ids([_source(None, price=1500.0), _source(None)], [_row(11)]) == [None, 11]


def test_two_of_three_need_one_asset_on_each_side():
    assert _ids([_source(None, name='A'), _source(None, name='B')], [_row(11, name='C')]) == [None, None]
    assert _ids([_source(None, name='A')], [_row(11, name='C'), _row(12, name='D')]) == [None]
    assert _ids([_source(None, name='A')], [_row(11, name='C')]) == [11]


@pytest.mark.parametrize('number', [None, 6])
def test_an_asset_with_another_number_is_taken_only_when_all_three_are_equal_and_unique(number):
    assert _ids([_source(number)], [_row(11, '5')]) == [11]
    for change in (dict(name='Notebook'), dict(date='2024-03-16'), dict(price=1300.0)):
        assert _ids([_source(number, **change)], [_row(11, '5')]) == [None]
    assert _ids([_source(number)], [_row(11, '5'), _row(12, '7')]) == [None]
    assert _ids([_source(number), _source(8)], [_row(11, '5')]) == [None, None]
    assert _ids([_source(number, price=0.0)], [_row(11, '5', price=0)]) == [None]               # kein Preis ist keine Übereinstimmung


def test_a_number_needs_the_name_or_date_and_price():
    for change in (dict(date='2025-01-01', price=1300.0), dict(name='Notebook')):
        assert _ids([_source(5, **change)], [_row(11, '5')]) == [11]
    for change in (dict(name='Schrank', price=900.0), dict(name='Schrank', date='2025-01-01'), dict(name='Schrank', date='2025-01-01', price=1.0)):
        assert _ids([_source(5, **change)], [_row(11, '5')]) == [None]
    assert _ids([_source(5, name='Schrank', price=0.0)], [_row(11, '5', price=0)]) == [None]


def test_a_number_finds_renamed_assets_that_share_date_and_price():
    assert _ids([_source(1, 'Stuhl A'), _source(2, 'Stuhl B')], [_row(5, '2', 'Drehstuhl'), _row(6, '1', 'Hocker')]) == [6, 5]


def test_two_equal_assets_with_one_number_find_the_numbered_one_and_the_other():
    assert _ids([_source(3), _source(3)], [_row(1), _row(2, '3')]) == [2, 1]


def test_a_number_that_two_assets_of_the_file_carry_proves_nothing():
    assert _ids([_source(5), _source(5, name='Fräse')], [_row(11, '5')]) == [11, None]
    assert _ids([_source(5, name='Säge', price=1.0), _source(5, name='Fräse', price=2.0)], [_row(11, '5')]) == [None, None]


def test_equal_assets_without_a_number_go_by_their_sale_first():
    assert _ids([_source(None), _source(None, sold=SOLD)], [_row(11, sold=SOLD), _row(12)]) == [12, 11]
    assert _ids([_source(None), _source(None, sold='2026-01-01')], [_row(11, sold=SOLD), _row(12)]) == [12, 11]


def test_two_of_three_do_not_count_a_missing_price():
    assert _ids([_source(None, name='A', price=0.0)], [_row(11, name='B', price=0)]) == [None]
    assert _ids([_source(None, price=0.0)], [_row(11, price=0)]) == [11]                         # derselbe Stand noch einmal
    assert _ids([_source(None, price=0.0)], [_row(11)]) == [11]


def test_what_the_file_does_not_name_stays():
    values, notes = merge_asset(_source(1, date=None, price=0), _row(5, '1'))
    assert values[:3] == ('Laptop', '2024-03-15', 12000000) and notes == []


@pytest.mark.parametrize('number,has_plan,taken', [('1', False, True), (None, False, True), ('INV-1', False, False), ('1', True, False)])
def test_one_year_is_a_placeholder_only_without_a_plan_and_a_number_of_the_app(number, has_plan, taken):
    row = _row(5, number)._replace(life=1, has_plan=has_plan)
    (*_values, life, _sale_date, _sale_price, _status), _notes = merge_asset(replace(_source(1), useful_life_years=4), row)
    assert life == (4 if taken else 1)


def test_blanks_and_letter_case_of_the_name_do_not_count():
    assert _ids([_source(None, name='LAPTOP  Büro', price=1.0)], [_row(11, name='Laptop büro')]) == [11]


def test_many_equal_assets_are_matched_in_a_moment():
    many = 20000
    found = match_assets([_source(None)] * many, [_row(number) for number in range(many)])
    assert len({row.id for row in found}) == many
