# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Zahlen der Anlagenliste (``Database.asset_figures``): dieselben wie an der einzelnen Anlage, aber für alle über EINE Verbindung.

Eine Verbindung zu öffnen kostet mehr als jede Abfrage darüber. Öffnete die Liste je Anlage eigene, bräuchte sie mit hundert Anlagen spürbar länger als mit fünf.

Alle Namen und Beträge sind erfunden.
"""
import random

import pytest

from db import Database
from server.pages_assets import PageAssets
from tests.entry_form_helpers import coa, execute

METHODS = ('linear', 'degressive')


def mixed_stock(db, seed, count=14):
    """Anlagen, wie sie über Jahre zusammenkommen: gebuchte und importierte Jahre, gelöschte Buchungen, Erweiterungen, Abgänge, unlesbare Angaben."""
    chance = random.Random(seed)
    account, expense = coa(db, 520), coa(db, 6220)
    for number in range(count):
        year = chance.randint(2015, 2026)
        asset = db.insert_asset(f'Anlage {number}', f'{year}-{chance.randint(1, 12):02d}-{chance.randint(1, 28):02d}', chance.choice([350.0, 799.99, 1234.56, 20000.0, 98765.43]), chance.randint(1, 13),
                                depreciation_method=chance.choice(METHODS), coa_id=account)
        plan = db.depreciation_plan(asset)
        for entry in plan[:chance.randint(0, 4)]:
            if chance.random() < .3:                                              # aus einem Import: gebucht, ohne Buchung
                execute(db, "INSERT INTO AssetDepreciations (Asset_ID, Year, DepreciationAmount, BookValue, Status) VALUES (?, ?, ?, ?, 'booked')", (asset, entry['year'], 1000000 + number, 0))
            elif next(row['bookable'] for row in db.depreciation_plan(asset) if row['year'] == entry['year']):
                booking = db.book_depreciation(asset, entry['year'], coa_id_expense=expense)
                if chance.random() < .2:                                          # der Nutzer hat den Betrag geändert
                    execute(db, 'UPDATE Bookings SET Amount = Amount + 10000 WHERE ID = ?', (booking,))
        latest = year
        if chance.random() < .3:
            latest = year + chance.randint(0, 3)
            db.insert_asset(f'Erweiterung {number}', f'{latest}-12-30', 500.0, 5, parent_id=asset)
        if chance.random() < .25:
            db.sell_asset(asset, f'{chance.randint(latest + 1, latest + 4)}-06-30', 100.0)
        if chance.random() < .1:
            execute(db, 'UPDATE Assets SET PurchaseDate = ? WHERE ID = ?', ('unbekannt', asset))


@pytest.mark.parametrize('seed', range(12))
def test_the_figures_of_the_list_are_those_of_each_asset(tmp_db, seed):
    mixed_stock(tmp_db, seed)
    assets = tmp_db.fetch_assets()
    figures = tmp_db.asset_figures(assets)
    assert len(figures) == len(assets) >= 14
    for (asset_id, *_), (cost, plan, book_value) in zip(assets, figures):
        assert (cost, plan, book_value) == (tmp_db.acquisition_cost(asset_id), tmp_db.depreciation_plan(asset_id), tmp_db.get_book_value_at_date(asset_id))
        assert {entry['year'] for entry in plan if entry['booked']} == tmp_db.get_booked_depreciation_years(asset_id)       # die Liste liest „gebucht“ aus dem Plan


def test_the_list_opens_as_many_connections_for_twenty_assets_as_for_two(tmp_db, monkeypatch):
    opened, real = [], Database._get_connection
    monkeypatch.setattr(Database, '_get_connection', lambda self: opened.append(1) or real(self))

    def connections():
        opened.clear()
        PageAssets(tmp_db)
        return len(opened)

    mixed_stock(tmp_db, 1, count=2)
    few = connections()
    mixed_stock(tmp_db, 2, count=20)
    assert connections() == few
