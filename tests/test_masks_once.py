# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine Maske legt höchstens einen Datensatz an, auch wenn sie zweimal ankommt (``server/masks.py``).

Zweimal kommt sie bei einem Doppelklick, bei „Formular erneut senden“, nach einer verlorenen Antwort und nach „Zurück“ im Browser und noch einmal „Speichern“. Jede
Maske, die etwas Neues anlegt, trägt dafür eine Kennung. Geprüft wird jeder dieser Wege gegen den echten Server; die Kennung stammt aus der ausgelieferten Seite.

Alle Namen und Werte sind erfunden.
"""
import json
import re
import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest

import userctx
from db import Database
from server import handlers, masks
from tests.dom_helpers import Dom
from tests.http_client import get, own_origin, post, send
from tests.invoice_world import build_world, make_payload

USED = 'Diese Maske ist schon gespeichert – es wurde nichts noch einmal angelegt.'
DAY = '2026-03-05'


@pytest.fixture
def site(server_port, auto_login):
    world = build_world(auto_login.db)

    def rows(sql, *values):
        with closing(sqlite3.connect(auto_login.db.db_name)) as con:
            return con.execute(sql, values).fetchall()

    def send_json(path, data):
        headers = {'Content-Type': 'application/json', 'X-CSRF-Token': auto_login.csrf, 'Origin': own_origin(server_port)}
        answer = send(server_port, 'POST', path, headers, json.dumps(data).encode())
        return answer.status, json.loads(answer.text)

    return SimpleNamespace(port=server_port, db=auto_login.db, world=world, csrf=auto_login.csrf, rows=rows, json=send_json,
                           get=lambda path: get(server_port, path).text,
                           post=lambda path, form, **headers: post(server_port, path, form=form, csrf=auto_login.csrf, headers=headers),
                           count=lambda table: rows(f'SELECT COUNT(*) FROM {table}')[0][0])


# Je Maske: die Seite, auf der sie steht, wohin sie geht, die Tabelle – und ein Formular, das der Server annimmt, dazu eines, das er ablehnt
def booking(w):
    return dict(transaction_id='0', date=DAY, amount='-11.90', recipient='Papierladen', account=w.bank)


MASKS = {
    'Buchung': ('/transactions', '/transactions/add', 'Bookings', booking, dict(date='')),
    'Beleg': ('/receipts', '/add_receipt', 'Documents', lambda w: dict(date=DAY, number='', filename='Quittung', info=''), dict(date='')),
    'Anlage': ('/assets/new', '/assets/add', 'Assets', lambda w: dict(name='Rechner', purchase_date=DAY, purchase_price='900', useful_life_years='3'), dict(name='')),
    'AfA-Kategorie': ('/asset_categories', '/asset_categories/add', 'AssetCategories', lambda w: dict(name='Werkzeug', useful_life_years='5'), dict(useful_life_years='x')),
    'Kontakt': ('/masterdata/contacts', '/masterdata/contacts/add', 'Contacts',
                lambda w: dict(type_keys='customer', entity_type='company', company_name='Neu GmbH'), dict(customer_number='K-100')),
    'Artikel': ('/masterdata/articles', '/masterdata/articles/add', 'Articles', lambda w: dict(name='Schraube', unit_price='1', tax_rate='19'), dict(unit_price='x')),
    'Steuersatz': ('/masterdata/taxrates', '/masterdata/taxrates/add', 'TaxRates', lambda w: dict(label='19 % (Zweitname)', rate='19', kind='standard', active='1'), dict(rate='x')),
    'Arbeitszeit': ('/worktime', '/worktime/add', 'WorkTimes', lambda w: dict(person_id=w.own, date=DAY, kind='vacation'), dict(date='')),
    'Arbeitszeit am Handy': ('/m/worktime', '/m/worktime/add', 'WorkTimes', lambda w: dict(person_id=w.own, date=DAY, kind='vacation'), dict(date='')),
    'Fahrt': ('/trips', '/trips/add', 'Trips', lambda w: dict(person_id=w.own, start_date=DAY, destination='Musterstadt'), dict(destination='')),
    'Fahrt am Handy': ('/m/trip', '/m/trip/add', 'Trips', lambda w: dict(person_id=w.own, start_date=DAY, destination='Musterstadt'), dict(destination='')),
}
EVERY = pytest.mark.parametrize('name', MASKS)


@pytest.fixture
def mask(site, name):
    page, path, table, form, wrong = MASKS[name]
    if name.startswith(('Arbeitszeit', 'Fahrt')):          # eine Person, für die sich Zeiten und Fahrten erfassen lassen
        site.world.own = site.db.insert_contact(contact_type='own', entity_type='person', display_name='Erika Probe', first_name='Erika', last_name='Probe')
    fields = form(site.world)

    def fresh():
        """Die Maske öffnen: ihre Kennung aus der ausgelieferten Seite."""
        dom = Dom(site.get(page))
        (field,) = [tag for tag in dom.all('input') if tag.get('name') == 'mask_id']
        assert field['type'] == 'hidden' and field['autocomplete'] == 'off' and re.fullmatch('[0-9a-f]{32}', field['value'])
        return field['value']
    before = site.count(table)
    return SimpleNamespace(fresh=fresh, made=lambda: site.count(table) - before, wrong={**fields, **wrong},
                           save=lambda mask_id=None, form=fields, **headers: site.post(path, {**form, **({} if mask_id is None else {'mask_id': mask_id})}, **headers))


# ── 1. Jede Maske ────────────────────────────────────────────────────────────

@EVERY
def test_the_same_mask_saves_once(mask):
    mask_id = mask.fresh()
    first, second = mask.save(mask_id), mask.save(mask_id)

    assert first.status == 303 and not re.search('[?&]err(or)?=', first.headers['Location'])
    assert (second.status, second.text) == (409, USED) and mask.made() == 1


@EVERY
def test_a_fresh_mask_saves_the_same_again(mask):
    """Zwei gleiche Einträge gibt es wirklich: Wer die Maske neu öffnet, bekommt den zweiten."""
    assert mask.save(mask.fresh()).status == mask.save(mask.fresh()).status == 303
    assert mask.made() == 2


@EVERY
def test_a_refused_mask_can_be_corrected_and_sent_again(mask):
    mask_id = mask.fresh()
    refused = mask.save(mask_id, mask.wrong)
    assert refused.status == 400 or re.search('[?&]err(or)?=', refused.headers['Location'])
    assert mask.made() == 0

    assert mask.save(mask_id).status == 303 and mask.made() == 1
    assert mask.save(mask_id).status == 409 and mask.made() == 1


@EVERY
def test_a_form_without_an_id_works_as_before(mask):
    assert mask.save().status == mask.save().status == 303 and mask.made() == 2


@EVERY
@pytest.mark.parametrize('broken', ['', 'x', 'A' * 32, 'a' * 31, 'a' * 33, "' OR 1=1 --"])
def test_an_id_in_another_shape_is_an_invalid_request(mask, broken):
    refused = mask.save(broken)
    assert (refused.status, refused.text) == (400, 'Ungültige Anfrage.') and mask.made() == 0


@EVERY
def test_two_requests_of_one_mask_at_the_same_moment_save_once(mask, name):
    mask_id, gate, answers = mask.fresh(), threading.Barrier(2), []

    def click():
        gate.wait()
        answers.append(mask.save(mask_id).status)
    threads = [threading.Thread(target=click) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(answers) == [303, 409] and mask.made() == 1


# ── 2. Rechnung und Angebot (JSON) ───────────────────────────────────────────

def document(kind, world, **over):
    if kind == 'invoice':
        return make_payload(world, **{'invoiceNumber': '26R900', 'numberSuggestion': '26R900', **over})
    return {'quoteNumber': '26A900', 'numberSuggestion': '26A900', 'quoteDate': DAY, 'customerId': world.cust, 'ownCompanyId': world.own, 'taxRate': 0.19,
            'items': make_payload(world)['items'], **over}


KINDS = pytest.mark.parametrize('kind, page, sentence', [
    ('invoice', '/invoice', 'Diese Maske ist schon gespeichert: Rechnung {}. Zum Ändern bitte diese Rechnung öffnen.'),
    ('quote', '/quote', 'Diese Maske ist schon gespeichert: Angebot {}. Zum Ändern bitte dieses Angebot öffnen.')], ids=['Rechnung', 'Angebot'])


def documents(site, kind):
    return site.rows("SELECT ID, InvoiceNumber FROM Invoices WHERE COALESCE(DocumentType, 'invoice') = ? ORDER BY ID", kind)


@KINDS
def test_the_same_mask_saves_one_document_and_names_it(site, kind, page, sentence):
    mask_id = Dom(site.get(page)).one('input', id='mask_id')['value']
    data = document(kind, site.world, maskId=mask_id)

    status, first = site.json(f'/{kind}/save', data)
    assert status == 200 and first['success'] is True
    saved = documents(site, kind)
    again = site.json(f'/{kind}/save', data)

    assert again == (409, {'success': False, 'error': sentence.format(saved[0][1]), 'savedId': saved[0][0]})
    assert documents(site, kind) == saved and len(saved) == 1


@KINDS
def test_the_server_keeps_the_id_and_reads_the_number_when_it_is_asked(site, monkeypatch, kind, page, sentence):
    """Eine Nummer ist Text aus der Anfrage und beliebig lang – im Speicher bleibt nur die ID. Ist der Beleg wieder gelöscht, nennt der Satz keinen."""
    monkeypatch.setattr(masks, '_masks', {})
    data = document(kind, site.world, maskId=masks.new_id(), **{f'{kind}Number': 'N' * 50_000})
    document_id = site.json(f'/{kind}/save', data)[1][f'{kind}_id']
    assert [mask.saved for kept in masks._masks.values() for mask in kept.values()] == [document_id]
    assert site.json(f'/{kind}/save', data) == (409, {'success': False, 'error': sentence.format('N' * 50_000), 'savedId': document_id})

    (site.db.delete_draft_invoice if kind == 'invoice' else site.db.delete_quote)(document_id)
    assert site.json(f'/{kind}/save', data) == (409, {'success': False, 'error': USED, 'savedId': document_id}) and documents(site, kind) == []


@KINDS
def test_a_fresh_mask_makes_another_document(site, kind, page, sentence):
    for _ in range(2):
        mask_id = Dom(site.get(page)).one('input', id='mask_id')['value']
        assert site.json(f'/{kind}/save', document(kind, site.world, maskId=mask_id))[1]['success'] is True
    assert len(documents(site, kind)) == 2


@KINDS
def test_a_refused_document_does_not_use_up_its_mask(site, kind, page, sentence):
    mask_id = masks.new_id()
    assert site.json(f'/{kind}/save', document(kind, site.world, maskId=mask_id, items=[]))[1]['success'] is False
    assert site.json(f'/{kind}/save', document(kind, site.world, maskId=mask_id))[1]['success'] is True
    assert len(documents(site, kind)) == 1


@KINDS
@pytest.mark.parametrize('broken', ['', 'x', 'A' * 32, 7, True, ['a' * 32]])
def test_a_document_with_a_broken_id_is_an_invalid_request(site, kind, page, sentence, broken):
    assert site.json(f'/{kind}/save', document(kind, site.world, maskId=broken)) == (400, {'success': False, 'error': 'Ungültige Anfrage.'})
    assert documents(site, kind) == []


@KINDS
def test_an_existing_document_can_be_saved_again_and_again(site, kind, page, sentence):
    """Die Kennung gilt nur dem Anlegen: Wer einen Beleg zweimal ändert, ändert ihn zweimal."""
    document_id = site.json(f'/{kind}/save', document(kind, site.world))[1][f'{kind}_id']
    mask_id = masks.new_id()
    for day in ('2026-04-01', '2026-04-02'):
        changed = document(kind, site.world, maskId=mask_id, **{f'{kind}Id': document_id, f'{kind}Date': day, 'dueDate': None})
        assert site.json(f'/{kind}/save', changed)[1]['success'] is True
        assert site.rows('SELECT InvoiceDate FROM Invoices WHERE ID = ?', document_id) == [(day,)]
    page = Dom(site.get(f'{page}?id={document_id}'))
    assert page.one('input', id='mask_id')['value'] == '' and page.one('input', id='loaded_state')['value']


# ── 3. Die Zahlung zu einer Rechnung ─────────────────────────────────────────

def test_a_partial_payment_sent_twice_is_booked_once(site):
    """„Zahlung verbuchen“: Nach dem Speichern führt die Maske auf die Rechnung – eine große Seite, auf der ein zweiter Klick leicht noch die alte trifft."""
    invoice = site.json('/invoice/save', make_payload(site.world, invoiceNumber='26R900', discountPercentage=None, discountDays=None))[1]['invoice_id']
    assert site.json('/invoice/status', {'invoice_id': invoice, 'status': 'sent'})[1]['success'] is True
    mask_id = Dom(site.get(f'/transactions?from_invoice={invoice}')).one('input', name='mask_id')['value']
    form = {**booking(site.world), 'amount': '50', 'invoice_id': invoice, 'mask_id': mask_id}

    assert site.post('/transactions/add', form).headers['Location'] == f'/invoice/edit?id={invoice}'
    assert site.post('/transactions/add', form).status == 409

    assert site.rows('SELECT Amount FROM InvoicePayments WHERE InvoiceID = ?', invoice) == [(500000,)]
    assert site.rows("SELECT COUNT(*) FROM Bookings WHERE BookingType = 'bank'") == [(1,)]


def test_a_booking_that_is_saved_with_a_message_uses_up_its_mask(site, monkeypatch):
    """Gespeichert ist auch, was mit einem Hinweis endet: Die Buchung steht da, nur die Zuordnung zur Rechnung nicht."""
    invoice = site.json('/invoice/save', make_payload(site.world, invoiceNumber='26R900', discountPercentage=None, discountDays=None))[1]['invoice_id']
    site.json('/invoice/status', {'invoice_id': invoice, 'status': 'sent'})
    monkeypatch.setattr(handlers, 'link_booking_to_invoice_capped', lambda *args, **kwargs: (False, 'Grund.'))
    form = {**booking(site.world), 'amount': '50', 'invoice_id': invoice, 'mask_id': masks.new_id()}

    first = site.post('/transactions/add', form)
    assert first.status == 303 and '&err=' in first.headers['Location']
    assert site.post('/transactions/add', form).status == 409
    assert site.rows("SELECT COUNT(*) FROM Bookings WHERE BookingType = 'bank'") == [(1,)]


# ── 4. Seiten mit einer Maske, die etwas ändert ──────────────────────────────

def test_the_mask_of_an_existing_record_carries_no_id(site):
    booked = site.db.insert_booking(DAY, -10, account_id=site.world.bank, booking_type='bank', text='x')
    asset = site.db.insert_asset(name='Rechner', purchase_date=DAY, purchase_price=900, useful_life_years=3)
    category = site.rows('SELECT MIN(ID) FROM AssetCategories')[0][0] or site.db.insert_asset_category(name='Werkzeug', useful_life_years=5)
    for path in (f'/transactions/edit?id={booked}', f'/assets/edit?id={asset}', f'/masterdata/contacts/edit?id={site.world.cust}',
                 f'/asset_categories/edit?id={category}'):
        assert 'name="mask_id"' not in site.get(path), path


# ── 5. Der Merker selbst ─────────────────────────────────────────────────────

def test_two_users_never_meet_in_one_id():
    mask_id = masks.new_id()
    try:
        for user in ('erste', 'zweite'):
            userctx.set_user(user)
            assert masks.save_once(mask_id, lambda: ('Antwort', 'gespeichert')) == ('Antwort', None)
            assert masks.save_once(mask_id, lambda: pytest.fail('noch einmal ausgeführt')) == (None, 'gespeichert')
    finally:
        userctx.clear()


def test_an_exception_leaves_the_mask_unused():
    mask_id = masks.new_id()
    with pytest.raises(ZeroDivisionError):
        masks.save_once(mask_id, lambda: 1 / 0)
    assert masks.save_once(mask_id, lambda: ('Antwort', True)) == ('Antwort', None)


def test_a_mask_that_is_saving_is_never_forgotten(monkeypatch):
    """Verdrängte der Server sie währenddessen, führe die zweite Anfrage neben der ersten her."""
    monkeypatch.setattr(masks, 'MASKS_KEPT', 2)
    mask_id = masks.new_id()

    def save():
        for _ in range(5):
            masks.save_once(masks.new_id(), lambda: ('', True))
        return 'Antwort', 'gespeichert'
    assert masks.save_once(mask_id, save) == ('Antwort', None)
    assert masks.save_once(mask_id, lambda: pytest.fail('noch einmal ausgeführt')) == (None, 'gespeichert')


@pytest.mark.parametrize('user, saved', [('andere', True), ('ich', False)], ids=['ein-anderer-Benutzer', 'eigene-Ablehnungen'])
def test_only_what_this_user_saved_counts_towards_the_limit(monkeypatch, user, saved):
    monkeypatch.setattr(masks, 'MASKS_KEPT', 2)
    mask_id = masks.new_id()
    try:
        userctx.set_user('ich')
        masks.save_once(mask_id, lambda: ('', True))
        userctx.set_user(user)
        for _ in range(5):
            masks.save_once(masks.new_id(), lambda: ('', saved))
        userctx.set_user('ich')
        assert masks.save_once(mask_id, lambda: pytest.fail('noch einmal ausgeführt')) == (None, True)
    finally:
        userctx.clear()


def test_the_server_keeps_a_limited_number_of_masks_and_forgets_the_oldest(monkeypatch):
    monkeypatch.setattr(masks, 'MASKS_KEPT', 3)
    monkeypatch.setattr(masks, '_masks', {})
    ids = [masks.new_id() for _ in range(4)]
    for mask_id in ids[:3]:
        masks.save_once(mask_id, lambda: ('', True))
    assert masks.save_once(ids[0], lambda: ('', True)) == (None, True)            # die erste ist wieder die jüngste ...
    masks.save_once(ids[3], lambda: ('', True))
    assert [len(kept) for kept in masks._masks.values()] == [3]
    assert [masks.save_once(mask_id, lambda: ('neu', False))[1] for mask_id in (ids[0], ids[2], ids[3])] == [True] * 3
    assert masks.save_once(ids[1], lambda: ('neu', False)) == ('neu', None)       # ... vergessen ist die zweite


def test_a_second_request_waits_for_the_first(site, monkeypatch):
    """Solange nicht entschieden ist, ob die erste gespeichert hat, wartet die zweite – hier scheitert die erste, und die zweite legt an."""
    writing, go_on = threading.Event(), threading.Event()
    insert = Database.insert_booking

    def slow(self, *args, **kwargs):
        if not writing.is_set():
            writing.set()
            assert go_on.wait(10)
            raise RuntimeError('Platte voll')
        return insert(self, *args, **kwargs)
    monkeypatch.setattr(Database, 'insert_booking', slow)
    form, answers = {**booking(site.world), 'mask_id': masks.new_id()}, {}
    first = threading.Thread(target=lambda: answers.__setitem__('erste', site.post('/transactions/add', form).status))
    first.start()
    assert writing.wait(10)
    second = threading.Thread(target=lambda: answers.__setitem__('zweite', site.post('/transactions/add', form).status))
    second.start()
    second.join(0.3)
    assert second.is_alive() and answers == {}
    go_on.set()
    first.join(10)
    second.join(10)
    assert answers == {'erste': 500, 'zweite': 303} and site.count('Bookings') == 1


# ── 6. Die Antwort an das Skript der Seite ───────────────────────────────────

@pytest.mark.parametrize('form, status, answer', [
    ({}, 200, {'location': '/transactions'}),
    ({'date': ''}, 400, {'error': 'Bitte ein gültiges Buchungsdatum angeben.'}),
], ids=['gespeichert', 'abgelehnt'])
def test_a_form_sent_by_the_script_gets_its_answer_as_json(site, form, status, answer):
    """``appSubmit`` folgt keiner Weiterleitung: Die Zielseite lüde sonst zweimal."""
    sent = site.post('/transactions/add', {**booking(site.world), **form}, **{'X-App-Submit': '1'})
    assert sent.status == status and sent.headers['Content-Type'] == 'application/json' and json.loads(sent.text) == answer
    assert sent.headers['Location'] is None


def test_the_script_learns_that_a_mask_is_used_up(site):
    form = {**booking(site.world), 'mask_id': masks.new_id()}
    site.post('/transactions/add', form)
    again = site.post('/transactions/add', form, **{'X-App-Submit': '1'})
    assert again.status == 409 and json.loads(again.text) == {'error': USED}
