# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Anlagen der WISO-Datenbank in einem Bestand, der sie schon kennt – rein, ohne Datenbankzugriff und ohne Uhr.

Der Import läuft mehr als einmal, und dazwischen ändert sich der Bestand: Eine Anlage wird in der App verkauft oder umbenannt, in der Quelle bekommt sie
eine Nummer oder einen anderen Preis. :func:`match_assets` findet zu jeder Anlage der Datei ihre Anlage der App, :func:`merge_asset` sagt, was die Datei an
ihr ändert und was dem Nutzer zu sagen ist. Gelesen und geschrieben wird in ``WisoFdbImportMixin`` (``_link_assets``, ``_insert_wiso_assets``).
"""
from collections import Counter, namedtuple

from db.euer import german_date
from money import format_de, to_minor

#: Eine Anlage der App, wie ``APP_ASSETS_SQL`` sie liest (Beträge in Minor Units); ``has_plan``: Sie hat Planjahre
AppAsset = namedtuple('AppAsset', 'id number name purchased price life sale_date sale_price status has_plan')
APP_ASSETS_SQL = ('SELECT ID, InventoryNumber, Name, PurchaseDate, PurchasePrice, UsefulLifeYears, SaleDate, SalePrice, Status, '
                  'EXISTS (SELECT 1 FROM AssetDepreciations WHERE Asset_ID = Assets.ID) FROM Assets ORDER BY ID')

#: Name und Nutzungsdauer einer Anlage, zu der die Datei keine nennt (beide Spalten sind Pflicht)
DEFAULT_NAME, DEFAULT_LIFE = 'Anlagegut', 1

#: Woran eine Anlage ohne eigene Nummer zu erkennen ist, als Stellen von (Name, Kaufdatum, Preis, Verkaufsdatum): erst alles, dann die ersten drei, dann
#: je zwei von ihnen
_PASSES = ((0, 1, 2, 3), (0, 1, 2), (1, 2), (0, 1), (0, 2))

ASSET_WITHOUT_DATE = 'Ohne Kaufdatum – nicht übernommen.'


def inventory_number(asset):
    """Die Inventarnummer der Anlage der Datei, wie die App sie speichert, oder ``None``."""
    return None if asset.number is None else str(asset.number)


def _identity(name, purchased, price, sold):
    return ' '.join((name or DEFAULT_NAME).split()).casefold(), purchased, price, sold or None


def _in_file(asset):
    return _identity(asset.label, asset.purchase_date, to_minor(asset.purchase_price or 0), asset.sale_date)


def _in_app(row):
    return _identity(row.name, row.purchased, row.price, row.sale_date)


def _same_with_number(there, here):
    """Ist es bei gleicher Nummer dieselbe Anlage? Der Name gleicht sich, oder Kaufdatum und Preis (0 ist kein Preis). Tragen beide keinen Namen – der
    Platzhalter ist keiner –, muss dazu das Datum oder der Preis gleich sein."""
    dated, priced = there[1] == here[1], there[2] == here[2] != 0
    if there[0] == here[0]:
        return dated or priced or here[0] != DEFAULT_NAME.casefold()
    return dated and priced


def match_assets(assets, existing):
    """Zu jeder Anlage der Datei (``WisoAsset``) ihre Anlage der App aus ``existing`` (:data:`AppAsset`, nach ID) oder ``None``; eine Anlage der App dient
    höchstens einer der Datei.

    1. **Name, Kaufdatum und Preis** gleich, und es gibt auf beiden Seiten genau eine solche Anlage – gleich, welche Nummer sie trägt.
    2. **Inventarnummer**, wenn sie in der Datei nur einmal vorkommt, und dazu der Name oder Kaufdatum und Preis. Ein einzelner gleicher Wert genügt nicht:
       Die Nummer kann neu vergeben sein, und die Datei überschriebe eine andere Anlage.
    3. **Mehrere gleiche** (Name, Kaufdatum, Preis): der Reihe nach vergeben, zuerst die mit demselben Verkaufsdatum.
    4. **Zwei dieser drei** gleich (umbenannt, Preis oder Datum berichtigt) – nur, wenn es auf beiden Seiten genau eine solche Anlage gibt.

    3 und 4 nehmen in der App nur Anlagen ohne Nummer (und bei einer in der Datei mehrfach vergebenen auch die mit dieser Nummer)."""
    numbers = [inventory_number(asset) for asset in assets]
    wanted = [_in_file(asset) for asset in assets]
    free = {row.id: row for row in existing}
    found = [None] * len(assets)
    seekers, contents = Counter(here[:3] for here in wanted), {}
    for row in existing:
        contents.setdefault(_in_app(row)[:3], []).append(row)
    for index, here in enumerate(wanted):
        rows = contents.get(here[:3], ())
        if len(rows) == seekers[here[:3]] == 1 and here[2] != 0:
            found[index] = free.pop(rows[0].id)
    counts = Counter(numbers)
    by_number = {row.number: row for row in free.values() if row.number}
    for index, number in enumerate(numbers):
        row = by_number.get(number) if found[index] is None and counts[number] == 1 else None
        if row is not None and _same_with_number(_in_app(row), wanted[index]):
            found[index] = free.pop(row.id)
    for parts in _PASSES:
        keys = {index: tuple(wanted[index][part] for part in parts) for index, row in enumerate(found) if row is None}
        seekers = Counter(keys.values())
        pool = {}
        for row in reversed(list(free.values())):                       # ``pop`` nimmt die mit der kleinsten ID
            there = _in_app(row)
            pool.setdefault((row.number, tuple(there[part] for part in parts)), []).append(row)
        for index, key in keys.items():
            rows = [pool[place] for place in dict.fromkeys(((numbers[index], key), (None, key))) if pool.get(place)]
            if not rows or (len(parts) == 2 and (seekers[key] > 1 or sum(map(len, rows)) > 1 or (2 in parts and wanted[index][2] == 0))):
                continue
            found[index] = free.pop(rows[0].pop().id)
    return found


def equal_assets_left(assets, found, existing):
    """Anlagen der App, die einer Anlage der Datei in Name, Kaufdatum und Preis gleichen, ohne einer zugeordnet zu sein (Kopien aus Importen älterer
    Versionen, von Hand angelegte): ``{Index der Anlage der Datei: Anzahl}``, jede zählt einmal."""
    matched = {row.id for row in found if row is not None}
    left = Counter(_in_app(row)[:3] for row in existing if row.id not in matched)
    counts = ((index, left.pop(_in_file(asset)[:3], 0)) for index, asset in enumerate(assets))
    return {index: count for index, count in counts if count}


def replaced_assets(assets, found, existing):
    """Anlagen der App, deren Inventarnummer in der Datei nur (noch) andere Anlagen tragen: neu vergeben, oder die Anlage ist dort aufgeteilt. Eine Anlage der
    App, deren Nummer die Datei nicht kennt, gehört nicht dazu – der Nutzer führt sie selbst."""
    matched = {row.id for row in found if row is not None}
    numbers = {inventory_number(asset) for asset in assets} - {None}
    return [row for row in existing if row.number in numbers and row.id not in matched]


def sold_only_in_app(asset, row):
    """Das Jahr des Verkaufs, den nur die App kennt, sonst ``None``."""
    year = (row.sale_date or '')[:4] if row is not None and not asset.sale_date else ''
    return int(year) if year.isdecimal() else None


def merge_asset(asset, row):
    """Was die Anlage der Datei an ihrer Anlage der App ändert: ``((Name, PurchaseDate, PurchasePrice, UsefulLifeYears, SaleDate, SalePrice, Status),
    Sätze)``.

    Kaufdatum und Preis führt die Datenbank, soweit sie sie nennt; einen Verkauf trägt sie nach (ein Erlös, den sie nicht nennt, bleibt, ebenso der Status
    „Abgang“). Name, Nummer und Nutzungsdauer der App bleiben und ein Verkauf, den nur sie kennt – außer der Import hat Name oder Nutzungsdauer selbst
    eingesetzt, weil die Datei sie noch nicht nannte: „Anlagegut“, und „1 Jahr“ an einer Anlage ohne Planjahre, die keine Nummer der App trägt. Die Sätze
    nennen jeden ersetzten Wert und jede Abweichung, die bleibt."""
    replaced, notes = [], []

    def take(what, there, here, shown):
        if there != here:
            replaced.append(f'{what} {shown(here)} statt {shown(there)}')
        return here

    number = inventory_number(asset)
    if number and row.number and number != row.number:
        notes.append(f'Inventarnummer in der App {row.number}, in der Datenbank {number} – die der App bleibt.')
    name = take('Name', row.name, asset.label, str) if row.name == DEFAULT_NAME and asset.label else row.name
    purchased = take('Kaufdatum', row.purchased, asset.purchase_date or row.purchased, german_date)
    price = take('Anschaffungswert', row.price, to_minor(asset.purchase_price or 0) or row.price, _euro)
    life = row.life or asset.useful_life_years or DEFAULT_LIFE
    if asset.useful_life_years and life != asset.useful_life_years:
        if life == DEFAULT_LIFE and not row.has_plan and row.number in (None, number):
            life = take('Nutzungsdauer', life, asset.useful_life_years, _years)
        else:
            notes.append(f'Nutzungsdauer in der App {_years(life)}, in der Datenbank {asset.useful_life_years} – die der App bleibt.')
    sale_date, sale_price, status = row.sale_date, row.sale_price, row.status
    if asset.sale_date:
        sale_date = take('Verkauf am', sale_date or asset.sale_date, asset.sale_date, german_date)
        if asset.sale_price is not None:
            proceeds = to_minor(asset.sale_price)
            sale_price = take('Verkaufserlös', proceeds if sale_price is None else sale_price, proceeds, _euro)
        status = status if status == 'scrapped' else 'sold'
    elif sale_date:
        notes.append(f'In der App am {german_date(sale_date)} verkauft, in der Datenbank nicht – der Verkauf bleibt.')
    elif status != 'active':
        notes.append('In der App als abgegangen geführt, in der Datenbank nicht – das bleibt so.')
    if replaced:
        notes.insert(0, f'Aus der Datenbank übernommen: {", ".join(replaced)}.')
    return (name, purchased, price, life, sale_date, sale_price, status), notes


def _euro(minor):
    return f'{format_de(minor)} €'


def _years(count):
    return f'{count} Jahr{"e" if count != 1 else ""}'


def number_taken(number):
    return f'Ohne Inventarnummer angelegt – die {number} trägt schon eine andere Anlage.'


def asset_replaced(number):
    return (f'Steht so nicht (mehr) in der Datenbank, ihre Inventarnummer {number} trägt dort eine andere Anlage – bitte prüfen, ob es sie noch gibt.')


def equal_assets(count):
    if count == 1:
        return ('In der App gibt es eine weitere gleiche Anlage (Name, Kaufdatum, Preis), die nicht in der Datenbank steht – bitte prüfen, ob sie '
                'doppelt ist.')
    return (f'In der App gibt es {count} weitere gleiche Anlagen (Name, Kaufdatum, Preis), die nicht in der Datenbank stehen – bitte prüfen, ob sie '
            'doppelt sind.')


def depreciation_after_sale(sold, years):
    return f'In der App {sold} verkauft – die AfA der Datenbank für {", ".join(map(str, sorted(years)))} ist nicht angelegt.'
