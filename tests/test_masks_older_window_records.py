# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Zwei Fenster auf denselben Datensatz der Stammdaten, dieselbe Arbeitszeit oder Fahrt: Das ältere überschreibt nicht, was das neuere gespeichert hat.

Wie bei Buchung, Beleg, Anlage, Rechnung und Angebot (``tests/test_masks_older_window.py``) trägt die Maske den Änderungsstand, den sie zeigt (``loaded_state``,
``Database.record_state``). Steht der Datensatz beim Speichern anders da, ist nichts gespeichert, und ein Satz sagt es – geprüft unter der Schreibsperre.

Die Formulare stammen aus dem HTML der echten Seiten; Arbeitszeit und Fahrt füllt erst das Skript, hier aus denselben Daten (ihr Skript: ``tests/test_masks_script.py``).
Alle Namen und Werte sind erfunden.
"""
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pytest

import server.app
from db import Database, core, trips, worktimes
from db.core import RecordChanged, row_state
from server import handlers
from server.pages_assets import PageAssetCategories, PageAssetCategoryEdit
from server.pages_contacts import PageContactEdit, PageContacts
from server.pages_masterdata import PageArticleEdit, PageArticles, PageBankAccountEdit, PageBankAccounts, PageNumberRanges, PageNumberRangesEdit, PageSkr, PageSkrEdit
from server.pages_tax_rates import PageTaxRates
from server.pages_trips import PageTrips
from server.pages_worktime import PageWorkTimes
from tests.dom_helpers import Dom, form_fields
from tests.entry_form_helpers import coa
from tests.test_masks_older_window import dump, meanwhile, unnoticed_columns, watch_lock

DAY = '2026-03-05'
YEAR = ('2026-01-01', '2026-12-31')


def person(db):
    return next((row[0] for row in db.fetch_contacts(entity_type='person')), None) or db.insert_contact(
        contact_type='own', entity_type='person', first_name='Erika', last_name='Muster', type_keys=['own'])


def number_range(db):
    db.insert_number_range('quote', 2026, 'A', current_number=3, description='Angebote', number_format='{yy}{l}{nnn}{s}')
    return db.fetch_number_ranges('quote')[-1][0]


def tax_rate(db):
    db.insert_tax_rate(label='19 % (Zweitname)', bp=1900, kind='standard', active=True)
    return db.fetch_tax_rates()[-1].id


def category(db):
    db.insert_asset_category(name='Werkzeug', useful_life_years=5, notes='alt')
    return next(row[0] for row in db.fetch_asset_categories() if row[1] == 'Werkzeug')


def bank_account(db):
    assert db.insert_account('Geschäftskonto', 'Papierladen GmbH', 'DE89370400440532013000', '', 'Musterbank', skr_account=1810)
    return next(row[0] for row in db.fetch_accounts() if row[1] == 'Geschäftskonto')


def article(db):
    db.insert_article('Beratung', 'Std.', 90, 19, 'alt')
    return db.fetch_articles()[-1][0]


def worktime(db):
    return db.insert_worktime(person(db), DAY, start_time='08:00', end_time='16:00', pause_minutes=30, location_mode='other', location_city='Musterstadt', note='alt')


def trip(db):
    return db.insert_trip(driver_id=person(db), start_date=DAY, destination='Musterstadt', vehicle='Rad', reason='alt')


def data_of(page, name):
    return json.loads(re.search(rf'<script type="application/json" id="{name}_data">([^<]*)</script>', page)[1])


#: Woraus das Skript die Felder der Maske füllt (``wtLoadEntry``, ``trLoadEntry``)
WORKTIME = dict(id='id', date='date', kind='kind', customer_id='customer', start_time='start', end_time='end', pause_minutes='pause', pause_text='pausetext',
                location_mode='locmode', location_city='loccity', note='note', loaded_state='state')
TRIP = dict(id='id', start_date='startdate', start_time='starttime', end_date='enddate', end_time='endtime', start_point='startpoint', destination='destination',
            vehicle='vehicle', reason='reason', distance_km='km', start_km='startkm', end_km='endkm', document_id='document', loaded_state='state')


def entry_page(db, page, record=None):
    return page(db, person(db), *YEAR, edit_id=record)


def entry_form(db, page, name, fields, record):
    """Die Maske einer Arbeitszeit oder Fahrt, wie die Seite ``…/edit?id=`` sie füllt."""
    loaded = data_of(entry_page(db, page, record), name)['preload']
    return {'person_id': [str(person(db))], 'from': [YEAR[0]], 'to': [YEAR[1]], **{field: [str(loaded[key])] for field, key in fields.items()}}


@dataclass(frozen=True)
class Record:
    """Ein Datensatz mit einer Maske, die ihn ändert. ``newer`` und ``older``: was das neuere und das ältere Fenster ändern – je ein anderes Feld."""
    make: Callable
    table: str
    action: str
    save: Callable
    what: str
    newer: dict
    older: dict
    page: Callable = None
    form: Callable = None
    by_address: bool = False                               # die Ablehnung kommt als ``error=`` in der Adresse statt als 400
    uncounted: list = field(default_factory=list)

    def fields(self, db, record):
        return self.form(db, record) if self.form else form_fields(self.page(db, record), self.action)

    def refused(self, answer):
        """Der Satz der Ablehnung – ``None``, wenn gespeichert ist."""
        status, text = answer
        if self.by_address:
            assert status == 303
            return urllib.parse.parse_qs(urllib.parse.urlsplit(text).query).get('error', [None])[0]
        return None if status == 303 and not re.search('[?&]err(or)?=', text) else text

    @property
    def sentence(self):
        return f'{self.what} wurde inzwischen geändert (zum Beispiel in einem zweiten Fenster). Bitte die Seite neu laden – nichts wurde gespeichert.'


RECORDS = {
    'Kontakt': Record(lambda db: db.insert_contact(company_name='Papierladen GmbH', type_keys=['customer', 'supplier'], city='Musterstadt', email='alt@example.com'),
                      'Contacts', '/masterdata/contacts/update', handlers.handle_update_contact, 'Dieser Kontakt', {'phone': '030 1'}, {'notes': 'neu'}, PageContactEdit),
    'Person': Record(lambda db: db.insert_contact(entity_type='person', first_name='Kim', last_name='Muster', type_keys=['employee'], role_keys=['accounting']),
                     'Contacts', '/masterdata/contacts/update', handlers.handle_update_contact, 'Dieser Kontakt', {'job_title': 'Leitung'}, {'city': 'Musterstadt'}, PageContactEdit),
    'Artikel': Record(article, 'Articles', '/masterdata/articles/update', handlers.handle_update_article, 'Dieser Artikel', {'unit_price': '95'}, {'description': 'neu'}, PageArticleEdit),
    'Konto im Kontenrahmen': Record(lambda db: coa(db, 6815), 'ChartOfAccounts', '/masterdata/skr/update', handlers.handle_update_skr, 'Dieses Konto',
                                    {'private_share_percent': '30'}, {'is_standard': ''}, PageSkrEdit),
    'Zahlungskonto': Record(bank_account, 'Accounts', '/masterdata/bankaccounts/update', handlers.handle_update_bankaccount, 'Dieses Konto',
                            {'iban': 'DE02120300000000202051'}, {'bank_name': 'neu'}, PageBankAccountEdit),
    'Nummernkreis': Record(number_range, 'NumberRanges', '/masterdata/numberranges/update', handlers.handle_update_number_range, 'Dieser Nummernkreis',
                           {'number_format': '{yyyy}{l}{nnn}{s}'}, {'description': 'neu'}, PageNumberRangesEdit, uncounted=['CurrentNumber']),
    'AfA-Kategorie': Record(category, 'AssetCategories', '/asset_categories/update', handlers.handle_update_asset_category, 'Diese Kategorie',
                            {'useful_life_years': '7'}, {'notes': 'neu'}, PageAssetCategoryEdit),
    'Steuersatz': Record(tax_rate, 'TaxRates', '/masterdata/taxrates/update', handlers.handle_update_tax_rate, 'Dieser Steuersatz', {'label': '19 % (Name)'}, {'sort_order': '77'}, PageTaxRates),
    'Arbeitszeit': Record(worktime, 'WorkTimes', '/worktime/update', handlers.handle_update_worktime, 'Dieser Eintrag', {'end_time': '17:00'}, {'note': 'neu'},
                          form=lambda db, record: entry_form(db, PageWorkTimes, 'worktime', WORKTIME, record), by_address=True),
    'Fahrt': Record(trip, 'Trips', '/trips/update', handlers.handle_update_trip, 'Diese Fahrt', {'distance_km': '12'}, {'reason': 'neu'},
                    form=lambda db, record: entry_form(db, PageTrips, 'trips', TRIP, record), by_address=True),
}
MASKS = pytest.mark.parametrize('name', RECORDS)


def changed(form, values):
    """Das Formular mit anderen Werten; ein leerer Wert nimmt den Haken weg."""
    form = {**form, **{name: [value] for name, value in values.items()}}
    return {name: value for name, value in form.items() if value != [''] or name not in values}


@pytest.fixture
def db(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *args, **kwargs: tmp_db)
    return tmp_db


# ── 1. Speichern ─────────────────────────────────────────────────────────────

@MASKS
def test_an_older_window_does_not_overwrite_a_record(db, name, capsys):
    record, stored_id = RECORDS[name], RECORDS[name].make(db)
    older = newer = record.fields(db, stored_id)
    before = dump(db)

    assert record.refused(record.save(db, changed(newer, record.newer))) is None
    stored = dump(db)
    assert stored != before
    capsys.readouterr()
    assert record.refused(record.save(db, changed(older, record.older))) == record.sentence

    assert dump(db) == stored and capsys.readouterr() == ('', '')                      # eine Ablehnung ist kein Fehler im Server-Log
    assert record.refused(record.save(db, changed(record.fields(db, stored_id), record.older))) is None and dump(db) != stored       # neu geöffnet geht es


@MASKS
def test_two_windows_with_the_same_state_both_save(db, name):
    """Abgelehnt wird nur, wo etwas verloren ginge: Hat das andere Fenster nichts geändert, speichert auch das zweite. Dabei gleicht der erste Durchgang aus, was das Speichern
    von selbst vereinheitlicht (leer statt NULL)."""
    record, stored_id = RECORDS[name], RECORDS[name].make(db)
    assert record.refused(record.save(db, record.fields(db, stored_id))) is None
    older = newer = record.fields(db, stored_id)

    assert record.refused(record.save(db, newer)) is None
    before = dump(db)
    assert record.refused(record.save(db, changed(older, record.older))) is None and dump(db) != before


@MASKS
def test_a_form_without_the_state_saves_without_a_comparison(db, name):
    record, stored_id = RECORDS[name], RECORDS[name].make(db)
    form = record.fields(db, stored_id)
    del form['loaded_state']
    assert record.refused(record.save(db, changed(form, record.newer))) is None
    stored = dump(db)
    assert record.refused(record.save(db, changed(form, record.older))) is None and dump(db) != stored


@MASKS
def test_a_state_that_was_never_shown_is_refused(db, name):
    record, stored_id = RECORDS[name], RECORDS[name].make(db)
    form, before = record.fields(db, stored_id), dump(db)
    for wrong in ('0' * 32, 'x'):
        assert record.refused(record.save(db, {**changed(form, record.older), 'loaded_state': [wrong]})) == record.sentence
    assert dump(db) == before


@MASKS
def test_a_record_is_compared_under_the_write_lock(db, monkeypatch, name):
    record, stored_id = RECORDS[name], RECORDS[name].make(db)
    form = record.fields(db, stored_id)
    owner = {'Arbeitszeit': worktimes, 'Fahrt': trips}.get(name)
    locked = watch_lock(monkeypatch, db, owner or Database, 'refuse_older' if owner else 'record_state')
    assert record.refused(record.save(db, changed(form, record.older))) is None and locked == [True]


@MASKS
def test_a_record_that_is_gone_is_reported(db, name):
    """Ein anderes Fenster hat ihn gelöscht: Das Speichern trifft keine Zeile – das ist kein Erfolg."""
    record, stored_id = RECORDS[name], RECORDS[name].make(db)
    form = record.fields(db, stored_id)
    with db.transaction() as tx:
        tx.conn.execute('PRAGMA defer_foreign_keys = ON')
        tx.conn.execute(f'DELETE FROM {record.table} WHERE ID = ?', (stored_id,))
    before = dump(db)
    refused = urllib.parse.unquote(record.refused(record.save(db, changed(form, record.newer))))
    assert re.search('gibt es nicht|existiert nicht', refused) and dump(db) == before, refused


def test_no_mask_that_changes_a_record_is_missing_here():
    """Eine neue Adresse ``…/update`` gehört in ``RECORDS`` – sonst überschriebe ihr älteres Fenster still."""
    routes = set(re.findall(r'self\.path == "(/[\w/]*/update|/update_\w+)"', Path(server.app.__file__).read_text(encoding='utf-8')))
    assert routes == {record.action for record in RECORDS.values()} | {'/assets/update', '/update_receipt'}


# ── 2. Was zum Stand gehört ──────────────────────────────────────────────────

@pytest.mark.parametrize('name', [name for name, record in RECORDS.items() if record.page and record.table != 'Contacts'])
def test_every_column_of_a_record_counts(db, name):
    record, stored_id = RECORDS[name], RECORDS[name].make(db)
    assert unnoticed_columns(db, record.table, 'ID', stored_id, lambda con: db.record_state(record.table, stored_id, con)) == record.uncounted


def test_every_column_of_a_worktime_and_a_trip_counts(db):
    for name, read in (('Arbeitszeit', 'SELECT * FROM WorkTimes'), ('Fahrt', f'SELECT {trips.TRIP_COLUMNS} FROM Trips')):
        stored_id = RECORDS[name].make(db)
        shown = RECORDS[name].fields(db, stored_id)['loaded_state'][0]

        def state(con):
            if con is None:
                return shown
            return row_state(con.execute(f'{read} WHERE ID = ?', (stored_id,)).fetchall())
        assert unnoticed_columns(db, RECORDS[name].table, 'ID', stored_id, state) == []


@pytest.mark.parametrize('name', ['Kontakt', 'Person'])
def test_every_column_of_a_contact_counts(db, name):
    """Der Kontakt steht in sechs Tabellen. Eine zweite Anschrift zeigt die Maske nicht, und das Speichern lässt sie stehen."""
    contact = RECORDS[name].make(db)
    with db.transaction() as tx:
        tx.conn.execute("INSERT INTO ContactAddresses (ContactID, AddressType, City) VALUES (?, 'zweite', 'Musterstadt')", (contact,))
    state = lambda con: db.record_state('Contacts', contact, con)
    details = 'PersonDetails' if name == 'Person' else 'CompanyDetails'
    keys = {'ContactTypeLinks': 'TypeKey', **({'PersonRoles': 'RoleKey'} if name == 'Person' else {})}

    assert unnoticed_columns(db, 'Contacts', 'ID', contact, state) == []
    assert unnoticed_columns(db, details, 'ContactID', contact, state) == []
    before = state(None)
    for table, column in keys.items():
        for change in (f"INSERT INTO {table} (ContactID, {column}) VALUES ({contact}, 'other')", f'DELETE FROM {table} WHERE ContactID = {contact}'):
            with pytest.raises(ZeroDivisionError), db.transaction() as tx:
                tx.conn.execute(change)
                assert state(tx.conn) != before, change
                raise ZeroDivisionError
    for kind, counts in (('main', True), ('zweite', False)):
        with pytest.raises(ZeroDivisionError), db.transaction() as tx:
            tx.conn.execute('UPDATE ContactAddresses SET Street = ? WHERE ContactID = ? AND AddressType = ?', ('Musterweg 1', contact, kind))
            assert (state(tx.conn) != before) is counts, kind
            raise ZeroDivisionError
    assert state(None) == before


def test_a_type_and_a_role_of_the_same_name_are_told_apart(db):
    """Typen und Rollen stehen nacheinander im Stand: Wandert ein Schlüssel von der einen Tabelle in die andere, ist es ein anderer."""
    contact = db.insert_contact(entity_type='person', last_name='Muster', type_keys=['zz'])
    before = db.record_state('Contacts', contact)
    with db.transaction() as tx:
        tx.conn.execute("DELETE FROM ContactTypeLinks WHERE ContactID = ? AND TypeKey = 'zz'", (contact,))
        tx.conn.execute("INSERT INTO PersonRoles (ContactID, RoleKey) VALUES (?, 'zz')", (contact,))
        assert db.record_state('Contacts', contact, tx.conn) != before


@MASKS
def test_the_state_of_a_missing_record_is_none(db, name):
    table = RECORDS[name].table
    if table in core.RECORD_ROWS:
        assert db.record_state(table, 99999) is None and db.record_state(table, None) is None


def test_the_counter_the_app_moves_on_is_no_change(db):
    """Während die Maske offen ist, vergibt die App eine Nummer: Der Zähler gehört nicht zum Stand, und das Speichern dreht ihn nicht zurück."""
    record, stored_id = RECORDS['Nummernkreis'], RECORDS['Nummernkreis'].make(db)
    form = record.fields(db, stored_id)
    with db.transaction() as tx:
        tx.conn.execute('UPDATE NumberRanges SET CurrentNumber = CurrentNumber + 1 WHERE ID = ?', (stored_id,))
    assert record.refused(record.save(db, changed(form, record.older))) is None
    assert db.get_number_range_by_id(stored_id)[5] == 4 and db.get_number_range_by_id(stored_id)[6] == 'neu'


# ── 3. Die Seiten ────────────────────────────────────────────────────────────

@pytest.mark.parametrize('name', [name for name, record in RECORDS.items() if record.page])
def test_a_page_never_shows_older_values_than_its_state(db, monkeypatch, name):
    """Läse sie den Stand nach den Werten, trüge sie die alten Werte mit dem neuen Stand – und überschriebe die Änderung doch."""
    record, stored_id = RECORDS[name], RECORDS[name].make(db)
    form = {name: value for name, value in record.fields(db, stored_id).items() if name != 'loaded_state'}
    meanwhile(monkeypatch, 'record_state', lambda: record.save(db, changed(form, record.newer)))
    shown = record.fields(db, stored_id)
    assert {field: shown[field] for field in record.newer} == {field: [value if field != 'unit_price' else '95.00'] for field, value in record.newer.items()}
    assert shown['loaded_state'] == [db.record_state(record.table, stored_id)]


@pytest.mark.parametrize('name, page, fields', [('Arbeitszeit', PageWorkTimes, WORKTIME), ('Fahrt', PageTrips, TRIP)], ids=['Arbeitszeit', 'Fahrt'])
def test_the_list_and_the_page_of_an_entry_fill_the_mask_alike(db, name, page, fields):
    """Aus der Liste (``data-…`` der Zeile) und über ``…/edit?id=`` kommt dieselbe Maske, samt Stand. Ein neuer Eintrag trägt keinen."""
    stored_id = RECORDS[name].make(db)
    html = entry_page(db, page)
    (row,) = [tag for tag in Dom(html).all('tr') if tag.get('data-id') == str(stored_id)]
    form = RECORDS[name].fields(db, stored_id)
    assert {field: [row[f'data-{key}']] for field, key in fields.items()} == {field: form[field] for field in fields}
    assert Dom(html).one('input', name='loaded_state')['value'] == '' and len(form['loaded_state'][0]) == 32
    for field in ('id', 'loaded_state'):                                     # beim Neuladen setzt der Browser keines von beiden wieder ein: ID und Stand gehören zusammen
        assert Dom(html).one('input', name=field)['autocomplete'] == 'off', field


def test_a_new_record_carries_no_state(db):
    for page in (PageContacts(db), PageArticles(db), PageSkr(db), PageSkr(db, copy_from_id=coa(db, 6815)), PageBankAccounts(db), PageNumberRanges(db), PageAssetCategories(db), PageTaxRates(db)):
        assert not [tag for tag in Dom(page).all('input') if tag.get('name') == 'loaded_state' and tag['value']]


# ── 4. Die Datenbankschicht ──────────────────────────────────────────────────

def test_the_database_layer_refuses_before_it_writes(db):
    old, stored_id = 'x' * 32, {name: record.make(db) for name, record in RECORDS.items()}
    before = dump(db)
    writes = {
        'Kontakt': lambda i: db.update_contact(i, company_name='Falsch', loaded_state=old),
        'Artikel': lambda i: db.update_article(i, 'Falsch', loaded_state=old),
        'Konto im Kontenrahmen': lambda i: db.update_chart_of_accounts(i, 4, 6815, 'Falsch', 'Falsch', private_share_percent=50, is_standard=False, loaded_state=old),
        'Zahlungskonto': lambda i: db.update_account(i, 'Falsch', '', '', '', '', loaded_state=old),
        'Nummernkreis': lambda i: db.update_number_range(i, 2027, 'Z', loaded_state=old),
        'AfA-Kategorie': lambda i: db.update_asset_category(i, 'Falsch', 9, 'linear', None, '', loaded_state=old),
        'Steuersatz': lambda i: db.update_tax_rate(i, label='Falsch', bp=700, kind='standard', loaded_state=old),
        'Arbeitszeit': lambda i: db.save_worktime({'date': '2026-01-01'}, lambda others: False, worktime_id=i, loaded_state=old),
        'Fahrt': lambda i: db.update_trip(i, '2026-01-01', destination='Falsch', loaded_state=old),
    }
    assert set(writes) == set(RECORDS) - {'Person'}
    for name, write in writes.items():
        with pytest.raises(RecordChanged):
            write(stored_id[name])
        assert dump(db) == before, name
