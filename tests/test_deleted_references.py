# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Was ein Formular auswählt, kann inzwischen gelöscht sein (ein zweites Fenster): Ein Satz nennt es, gespeichert ist nichts, und das nächste Speichern geht sofort.

* Buchung (neu, vorhanden, Bankbewegung, Buchungssatz-Editor), Anlage und AfA-Kategorie; dazu die Pflichtangaben einer Anlage, die sonst nur der Browser prüft.
* Inventarnummern: ohne Kaufdatum eindeutig und bei gleichzeitigem Anlegen auch.

Der Speicher-Aufräumer von Python ist aus: Eine Verbindung, die liegen bleibt, fällt so immer auf. Alle Namen, Nummern und Beträge sind erfundene Testwerte.
"""
import contextlib
import gc
import sqlite3
import threading
import urllib.parse
from types import SimpleNamespace

import pytest

from tests.entry_form_helpers import bank_account, coa, execute, query
from tests.http_client import get, post

GONE = 99999999


@pytest.fixture
def site(server_port, auto_login):
    db = auto_login.db
    gc.collect()
    gc.disable()
    yield SimpleNamespace(
        db=db, bank=bank_account(db, 'Giro', 1800), costs=coa(db, 6815),
        contact=db.insert_contact(contact_type='supplier', entity_type='company', company_name='Lieferfirma', type_keys=['supplier']),
        post=lambda path, **form: post(server_port, path, form=form, csrf=auto_login.csrf), get=lambda path: get(server_port, path))
    gc.enable()


def is_free(db):
    """Kann jetzt jemand schreiben und festschreiben? Nach jeder Anfrage gleicht der Server noch die Jahresbuchungen ab – darauf wartet die Frage kurz."""
    with contextlib.closing(sqlite3.connect(db.db_name, timeout=2, isolation_level=None)) as conn:
        try:
            conn.execute('BEGIN EXCLUSIVE')
        except sqlite3.OperationalError:
            return False
        conn.execute('ROLLBACK')
        return True


def bookings(db):
    return query(db, 'SELECT * FROM Bookings ORDER BY ID')


def refusal(answer):
    """Der Satz einer Weiterleitung (``err=``) und ihre Seite."""
    address = urllib.parse.urlsplit(answer.headers['Location'])
    return address.path, urllib.parse.parse_qs(address.query).get('err', [None])[0]


# ── Buchungen ────────────────────────────────────────────────────────────────

def mask(**over):
    return {'transaction_id': '0', 'date': '2026-03-01', 'amount': '-10.00', 'currency': 'EUR', 'account': 'none', 'recipient': 'Laden', 'text': 'Papier', **over}


@pytest.mark.parametrize('field, sentence', [('contact_id', 'Diesen Kontakt gibt es nicht (mehr). Bitte die Seite neu laden.'),
                                             ('coa_id', 'Dieses Konto gibt es nicht (mehr). Bitte die Seite neu laden.')])
@pytest.mark.parametrize('kind', ['neuer Satz', 'neue Bewegung', 'vorhandener Satz', 'vorhandene Bewegung'])
def test_a_booking_names_the_contact_or_account_that_is_gone(site, kind, field, sentence):
    stored = {'neuer Satz': lambda: 0, 'neue Bewegung': lambda: 0, 'vorhandener Satz': lambda: site.db.insert_booking('2026-02-01', -5, coa_id=site.costs),
              'vorhandene Bewegung': lambda: site.db.insert_booking('2026-02-01', -5, account_id=site.bank, booking_type='bank')}[kind]()
    form = mask(transaction_id=str(stored), coa_id=str(site.costs), **({'account': str(site.bank)} if 'Bewegung' in kind else {}))
    before = bookings(site.db)

    answer = site.post('/transactions/add', **{**form, field: str(GONE)})

    assert (answer.status, answer.text) == (400, sentence) and bookings(site.db) == before and is_free(site.db)
    assert site.post('/transactions/add', **{**form, 'contact_id': str(site.contact)}).status == 303 and bookings(site.db) != before


@pytest.mark.parametrize('field, sentence', [('split_coa', 'Zeile 2: Dieses Konto gibt es nicht (mehr). Bitte die Seite neu laden.'),
                                             ('split_counter_coa', 'Zeile 2: Dieses Gegenkonto gibt es nicht (mehr). Bitte die Seite neu laden.')])
@pytest.mark.parametrize('new', [True, False], ids=['neue Bewegung', 'vorhandene Bewegung'])
def test_the_editor_names_the_row(site, new, field, sentence):
    movement = 0 if new else site.db.insert_booking('2026-02-01', -10, account_id=site.bank, booking_type='bank')
    rows = {'split_id': ['', ''], 'split_amount': ['-4.00', '-6.00'], 'split_coa': [str(site.costs)] * 2, 'split_counter_coa': ['', '']}
    rows[field] = [rows[field][0], str(GONE)]
    before = bookings(site.db)

    answer = site.post('/transactions/add', **mask(transaction_id=str(movement), account=str(site.bank)), **rows)

    assert (answer.status, answer.text) == (400, sentence) and bookings(site.db) == before and is_free(site.db)


def test_an_account_the_form_does_not_use_refuses_nothing(site):
    """Mit dem Editor behält eine vorhandene Bankzeile ihr Konto, das Feld der Maske zählt nicht; eine neue bekommt es."""
    movement = site.db.insert_booking('2026-02-01', -10, account_id=site.bank, booking_type='bank')
    rows = dict(coa_id=str(GONE), split_id=[''], split_amount=['-10.00'], split_coa=[str(site.costs)])

    answer = site.post('/transactions/add', **mask(account=str(site.bank)), **rows)
    assert (answer.status, answer.text) == (400, 'Dieses Konto gibt es nicht (mehr). Bitte die Seite neu laden.') and len(bookings(site.db)) == 1

    answer = site.post('/transactions/add', **mask(transaction_id=str(movement), account=str(site.bank)), **rows)
    assert answer.status == 303 and len(bookings(site.db)) == 2


def test_after_a_failed_commit_the_next_save_works_at_once(site, monkeypatch):
    """Ein langer Lesevorgang hält das Festschreiben auf, bis es scheitert – danach darf nichts mehr blockiert sein, auch das Lesen nicht."""
    connect = type(site.db)._get_connection
    def impatient(db):
        conn = connect(db)
        conn.execute('PRAGMA busy_timeout = 20')
        return conn
    monkeypatch.setattr(type(site.db), '_get_connection', impatient)
    form = mask(coa_id=str(site.costs))
    with contextlib.closing(sqlite3.connect(site.db.db_name)) as reader:
        cursor = reader.execute('SELECT * FROM ChartOfAccounts')
        cursor.fetchone()                                           # noch nicht am Ende: Die Lesesperre bleibt
        assert site.post('/transactions/add', **form).status == 500
        cursor.close()
    assert is_free(site.db) and site.get('/transactions').status == 200 and bookings(site.db) == []
    assert site.post('/transactions/add', **form).status == 303 and len(bookings(site.db)) == 1


# ── Anlagen und AfA-Kategorien ───────────────────────────────────────────────

ASSET = {'name': 'Rechner', 'purchase_date': '2026-01-05', 'purchase_price': '900', 'useful_life_years': '3', 'depreciation_method': 'linear'}
PICKED = [('asset_category_id', 'Diese Kategorie'), ('coa_id', 'Dieses Konto'), ('supplier_id', 'Diesen Lieferanten'), ('document_id', 'Diesen Beleg')]


def assets(db):
    return query(db, 'SELECT * FROM Assets ORDER BY ID')


@pytest.mark.parametrize('field, name', PICKED)
def test_a_new_asset_names_what_is_gone(site, field, name):
    answer = site.post('/assets/add', **ASSET, **{field: str(GONE)})
    assert (answer.status, answer.text) == (400, f'{name} gibt es nicht (mehr). Bitte die Seite neu laden.')
    assert assets(site.db) == [] and is_free(site.db)
    assert site.post('/assets/add', **ASSET, supplier_id=str(site.contact)).status == 303 and len(assets(site.db)) == 1


@pytest.mark.parametrize('field, name', PICKED)
def test_a_stored_asset_names_what_is_gone(site, field, name):
    asset = site.db.insert_asset('Rechner', '2026-01-05', 900, 3)
    before = assets(site.db)
    answer = site.post('/assets/update', **{**ASSET, 'name': 'Neu'}, asset_id=str(asset), **{field: str(GONE)})
    assert answer.status == 303 and refusal(answer) == ('/assets/view', f'{name} gibt es nicht (mehr). Es ist nichts gespeichert.')
    assert assets(site.db) == before and is_free(site.db)
    assert f'{name} gibt es nicht (mehr).' in site.get(answer.headers['Location']).text


@pytest.mark.parametrize('stored', [False, True], ids=['neu', 'vorhanden'])
def test_a_category_names_the_account_that_is_gone(site, stored):
    form = {'name': 'Probe', 'useful_life_years': '3', 'depreciation_method': 'linear', 'coa_id': str(GONE)}
    if stored:
        site.db.insert_asset_category('Technik', 3)
        form['category_id'] = str(query(site.db, "SELECT ID FROM AssetCategories WHERE Name = 'Technik'")[0][0])
    before = query(site.db, 'SELECT * FROM AssetCategories')
    answer = site.post('/asset_categories/update' if stored else '/asset_categories/add', **form)
    assert answer.status == 303 and refusal(answer) == ('/asset_categories', 'Dieses Konto gibt es nicht (mehr). Es ist nichts gespeichert.')
    assert query(site.db, 'SELECT * FROM AssetCategories') == before and is_free(site.db)


@pytest.mark.parametrize('path, form, sentence', [
    ('/assets/update', {**ASSET, 'asset_id': str(GONE)}, 'Diese Anlage gibt es nicht (mehr). Es ist nichts gespeichert.'),
    ('/assets/sell', {'asset_id': str(GONE), 'sale_date': '2026-06-30', 'sale_price': '100'}, 'Diese Anlage gibt es nicht (mehr). Es ist nichts gespeichert.'),
    ('/asset_categories/update', {'category_id': str(GONE), 'name': 'Probe', 'useful_life_years': '3'}, 'Diese Kategorie gibt es nicht (mehr). Es ist nichts gespeichert.'),
], ids=['Anlage', 'Abgang', 'Kategorie'])
def test_what_is_edited_can_be_gone_itself(site, path, form, sentence):
    """Sonst wäre die Eingabe weg, ohne dass es jemand sagt."""
    answer = site.post(path, **form)
    assert answer.status == 303 and refusal(answer)[1] == sentence
    page = site.get(answer.headers['Location'])
    assert page.status == 200 and sentence in page.text


@pytest.mark.parametrize('over, sentence', [
    ({'name': ' '}, 'Bitte eine Bezeichnung angeben.'),
    ({'purchase_date': ''}, 'Anschaffungsdatum fehlt oder ist ungültig (JJJJ-MM-TT).'),
    ({'purchase_date': '05.01.2026'}, 'Anschaffungsdatum fehlt oder ist ungültig (JJJJ-MM-TT).'),
], ids=['ohne-Name', 'ohne-Datum', 'falsches-Datum'])
def test_an_asset_needs_a_name_and_a_date(site, over, sentence):
    """Der Browser verlangt beides, der Server prüft es selbst: Ohne Datum gäbe es keinen AfA-Plan."""
    answer = site.post('/assets/add', **{**ASSET, **over})
    assert (answer.status, answer.text) == (400, sentence) and assets(site.db) == []

    asset = site.db.insert_asset('Rechner', '2026-01-05', 900, 3)
    before = assets(site.db)
    answer = site.post('/assets/update', **{**ASSET, **over}, asset_id=str(asset))
    assert answer.status == 303 and refusal(answer) == ('/assets/view', sentence) and assets(site.db) == before


# ── Inventarnummern ──────────────────────────────────────────────────────────

def numbers(db):
    return [row[0] for row in query(db, 'SELECT InventoryNumber FROM Assets ORDER BY ID')]


def test_inventory_numbers_go_on_beyond_ten_with_and_without_a_date(tmp_db):
    """Im Bestand kann das Kaufdatum leer sein."""
    for day in ('2026-01-05', ''):
        for _ in range(12):
            tmp_db.insert_asset('Stuhl', day, 100, 13)
    assert numbers(tmp_db) == [f'INV-26-{n:03d}' for n in range(1, 13)] + [f'INV--{n:03d}' for n in range(1, 13)]


def test_the_next_number_follows_the_highest_of_its_year(tmp_db):
    db = tmp_db
    for number in ('INV-26-999', 'INV-26-1000', 'INV-25-007', '4711', 'INV-26-alt'):
        db.insert_asset('Stuhl', '2020-01-05', 100, 13)
        execute(db, 'UPDATE Assets SET InventoryNumber = ? WHERE ID = (SELECT MAX(ID) FROM Assets)', (number,))
    for day in ('2026-01-05', '2025-01-05', '2024-01-05'):
        db.insert_asset('Tisch', day, 100, 13)
    assert numbers(db)[-3:] == ['INV-26-1001', 'INV-25-008', 'INV-24-001']


def test_assets_added_at_the_same_time_get_different_numbers(tmp_db):
    start, failed = threading.Barrier(8), []

    def add():
        start.wait()
        try:
            tmp_db.insert_asset('Stuhl', '2026-01-05', 100, 13)
        except sqlite3.Error as error:
            failed.append(error)
    threads = [threading.Thread(target=add) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failed == [] and sorted(numbers(tmp_db)) == [f'INV-26-{n:03d}' for n in range(1, 9)]
