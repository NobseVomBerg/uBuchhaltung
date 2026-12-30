# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Das Abschicken im Browser: Ein zweiter Klick schickt nichts, „Zurück“ und noch einmal „Speichern“ fragt nach, und eine Ablehnung lässt die Eingaben stehen.

Die echten Seiten laufen mit ihren Skripten gegen den echten Server (``tests/page_js.py``). Alle Namen und Werte sind erfunden.
"""
import json
import re
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from server import handlers
from tests.dom_helpers import Dom, shown_message
from tests.http_client import get
from tests.invoice_world import build_world, force_status, make_payload, save
from tests.page_js import NO_NODE, use_page
from tests.test_document_mask_saved import document, run_page, world  # noqa: F401 – ``world`` ist eine Fixture
from tests.test_mixed_tax_mask import KINDS, SAVE_FUNCTION, page_of

pytestmark = NO_NODE

DAY = '2026-03-05'
ASKED = 'Diese Maske ist schon gespeichert – es wurde nichts noch einmal angelegt. Noch einen Eintrag daraus anlegen?'
FORM = """document.querySelector('form[action="{}"]')"""


@pytest.fixture
def site(server_port, auto_login, tmp_path):
    db = auto_login.db

    def count(table):
        with closing(sqlite3.connect(db.db_name)) as con:
            return con.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
    return SimpleNamespace(db=db, world=build_world(db), count=count, page=lambda path: get(server_port, path).text,
                           use=lambda path, program: use_page(tmp_path, server_port, path, program))


# Je Maske: Seite, Adresse des Formulars, was der Nutzer einträgt, die Tabelle – und die Adresse des Knopfs, wenn das Formular mehrere hat
MASKS = {
    'Buchung': ('/transactions', '/transactions/add', {'date': DAY, 'recipient': 'Papierladen', 'amount': '-11.90'}, 'Bookings', None),
    'Beleg': ('/receipts', '/add_receipt', {'date': DAY, 'filename': 'Quittung'}, 'Documents', None),
    'Anlage': ('/assets/new', '/assets/add', {'name': 'Rechner', 'purchase_date': DAY, 'purchase_price': '900', 'useful_life_years': '3'}, 'Assets', None),
    'AfA-Kategorie': ('/asset_categories', '/asset_categories/update', {'name': 'Werkzeug', 'useful_life_years': '5'}, 'AssetCategories', '/asset_categories/add'),
    'Artikel': ('/masterdata/articles', '/masterdata/articles/update', {'name': 'Schraube', 'unit_price': '1'}, 'Articles', '/masterdata/articles/add'),
    'Steuersatz': ('/masterdata/taxrates', '/masterdata/taxrates/update', {'label': '19 % (Zweitname)', 'rate': '19'}, 'TaxRates', '/masterdata/taxrates/add'),
}


def entered(form, fields):
    """Der Nutzer füllt das Formular ``form`` aus (``const form``); die Seite erfährt davon nichts – hier geht es ums Abschicken."""
    return f"const form = {FORM.format(form)};" + ''.join(f"form.elements['{name}'].value = '{value}';" for name, value in fields.items())


@pytest.mark.parametrize('name', MASKS)
def test_a_mask_goes_out_once_and_asks_after_going_back(site, name):
    """``pageshow`` kommt auch am Ende des Ladens (nicht ``persisted``) – da kann schon jemand gespeichert haben."""
    page, action, fields, table, button = MASKS[name]
    if name == 'Buchung':
        fields = {**fields, 'account': site.world.bank}
    before = site.count(table)
    out = site.use(page, entered(action, fields) + f"""
        const button = {FORM.format(action).replace('form[action', 'input[formaction').replace(action, button) if button else 'null'};
        submit(form, button); fireWindow('pageshow', false); await submit(form, button); await submit(form, button); out.first = out.posts.length;
        fireWindow('pageshow'); await submit(form, button); out.asked = asked(); out.second = out.posts.length; out.left = out.went.length;
        agree(); await settled();
    """)
    assert (out['first'], out['second'], len(out['posts'])) == (1, 2, 3)
    assert out['asked'] == ASKED and out['left'] == 1 and len(out['went']) == 2
    assert {path for path, _ in out['posts']} == {button or action} and site.count(table) == before + 2
    first, again, last = (sent['mask_id'] for _, sent in out['posts'])
    assert first == again != last


def test_who_does_not_agree_gets_no_second_entry(site):
    page, action, fields, table, _ = MASKS['Beleg']
    out = site.use(page, entered(action, fields) + "await submit(form); fireWindow('pageshow'); await submit(form); out.asked = asked(); await settled(); out.form = fields(form);")
    assert out['asked'] == ASKED and len(out['posts']) == 2 and len(out['went']) == 1 and site.count(table) == 1
    assert out['form']['filename'] == 'Quittung'


def test_a_refused_booking_keeps_what_was_entered(site):
    """Der Satz des Servers steht da, die Eingaben auch, und der Knopf geht wieder."""
    page, action, fields, table, _ = MASKS['Buchung']
    out = site.use(page, entered(action, {**fields, 'account': site.world.bank, 'date': ''}) + f"""
        await submit(form); out.message = message(); out.form = fields(form);
        form.elements['date'].value = '{DAY}'; await submit(form);
    """)
    assert out['message'] == handlers.BOOKING_DATE_INVALID and out['form']['recipient'] == 'Papierladen'
    assert len(out['posts']) == 2 and len(out['went']) == 1 and site.count(table) == 1


@pytest.mark.parametrize('new', [True, False], ids=['neu', 'vorhanden'])
def test_a_refused_contact_keeps_what_was_entered(site, new):
    """Der Server lehnt mit einer Weiterleitung ab, deren Adresse die Meldung trägt (``error=``): Die Maske folgt ihr nicht."""
    db = site.db
    for number in ('K-1', 'K-2'):
        db.insert_contact(entity_type='company', company_name=f'Firma {number}', customer_number=number)
    contact = max(row[0] for row in db.fetch_contacts())
    page, action = ('/masterdata/contacts', 'add') if new else (f'/masterdata/contacts/edit?id={contact}', 'update')
    before = site.count('Contacts')
    out = site.use(page, entered(f'/masterdata/contacts/{action}', {'company_name': 'Papierladen GmbH', 'customer_number': 'K-1', 'city': 'Musterstadt'})
                   + "await submit(form); out.message = message(); out.form = fields(form);")
    assert out['message'] == 'Die Kunden-/Kontaktnummer ist schon vergeben.' and out['went'] == []
    assert (out['form']['company_name'], out['form']['customer_number'], out['form']['city']) == ('Papierladen GmbH', 'K-1', 'Musterstadt')
    assert site.count('Contacts') == before and len(out['posts']) == 1


def refusals(site):
    """Je Maske: Seite, Adresse des Formulars, Adresse des Knopfs, was der Nutzer einträgt – der Server lehnt es ab –, und der Anfang seines Satzes."""
    db = site.db
    db.insert_asset_category(name='Werkzeug', useful_life_years=5)
    db.insert_number_range('quote', 2026, 'A', current_number=3)
    category, asset = db.fetch_asset_categories()[-1][0], db.insert_asset(name='Drehbank', purchase_date='2025-01-10', purchase_price=9000, useful_life_years=5)
    gone = db.insert_asset(name='Rechner', purchase_date='2025-01-10', purchase_price=1900, useful_life_years=3)
    db.sell_asset(gone, '2025-06-01', 100)
    categories, rates, ranges = '/asset_categories', '/masterdata/taxrates', '/masterdata/numberranges'
    number_range = db.fetch_number_ranges('quote')[-1][0]
    wrong_format = {'year': '2027', 'letter': 'A', 'description': 'meine', 'number_format': 'ohne'}
    return {
        'AfA-Kategorie neu': (categories, f'{categories}/update', f'{categories}/add', {'name': 'Neues', 'useful_life_years': '0'}, 'Bitte eine Nutzungsdauer'),
        'AfA-Kategorie ändern': (f'{categories}/edit?id={category}', f'{categories}/update', None, {'notes': 'meine', 'useful_life_years': '0'}, 'Bitte eine Nutzungsdauer'),
        'Steuersatz neu': (rates, f'{rates}/update', f'{rates}/add', {'label': 'Mein Satz', 'rate': 'x'}, 'Bitte den Steuersatz'),
        'Steuersatz ändern': (f'{rates}/edit?id=1', f'{rates}/update', None, {'label': 'Mein Satz', 'rate': 'x'}, 'Bitte den Steuersatz'),
        'Nummernkreis neu': (ranges, f'{ranges}/update', f'{ranges}/add', wrong_format, 'Die Formatvorlage'),
        'Nummernkreis doppelt': (ranges, f'{ranges}/update', f'{ranges}/add', {'type': 'quote', 'year': '2026', 'letter': 'A', 'description': 'meine'}, 'Diesen Nummernkreis gibt es schon'),
        'Nummernkreis ändern': (f'{ranges}/edit?id={number_range}', f'{ranges}/update', None, wrong_format, 'Die Formatvorlage'),
        'Erweiterung': (f'/assets/new?parent_id={gone}', '/assets/add', None, {'name': 'Zubehör', 'purchase_date': DAY, 'purchase_price': '900'}, 'Die Hauptanlage ist an diesem Tag'),
        'Anlage ändern': (f'/assets/edit?id={asset}', '/assets/update', None, {'notes': 'meine', 'depreciation_method': 'degressive'}, 'Bitte den Satz der degressiven AfA'),
        'Abgang': (f'/assets/edit?id={asset}', '/assets/sell', None, {'sale_date': '1999-01-01', 'sale_price': '12'}, 'Der Abgang liegt vor'),
        'AfA buchen': (f'/assets/edit?id={asset}', '/assets/depreciate', None, {'description': 'meine', 'coa_id': 'fehlt'}, 'Aufwandskonto fehlt'),
        'Benutzer': ('/users', '/users/create', None, {'username': 'zweite', 'password': 'kurz'}, 'Passwort zu kurz'),
    }


@pytest.mark.parametrize('name', ['AfA-Kategorie neu', 'AfA-Kategorie ändern', 'Steuersatz neu', 'Steuersatz ändern', 'Nummernkreis neu', 'Nummernkreis doppelt', 'Nummernkreis ändern',
                                  'Erweiterung', 'Anlage ändern', 'Abgang', 'AfA buchen', 'Benutzer'])
def test_a_refused_mask_keeps_what_was_entered(site, name):
    """Gleich, ob die Adresse der Ablehnung ihren Satz als ``error=`` oder als ``err=`` trägt: Die Maske folgt ihr nicht."""
    page, action, button, fields, sentence = refusals(site)[name]
    pressed = f"""document.querySelector('[formaction="{button}"]')""" if button else 'null'
    out = site.use(page, entered(action, fields) + f"""
        await submit(form, {pressed}); out.message = message(); out.form = fields(form); fireWindow('pageshow');
    """)
    assert out['message'].startswith(sentence) and out['went'] == [] and 'left' not in out and 'reloaded' not in out
    assert [path for path, _ in out['posts']] == [button or action]
    assert {field: out['form'].get(field, '') for field in fields} == {field: '' if value == 'fehlt' else value for field, value in fields.items()}


def test_the_older_window_is_told_and_keeps_its_entries(site):
    booking = site.db.insert_booking(DAY, -10, account_id=site.world.bank, booking_type='bank', text='alt', recipient_client='Alt')
    out = site.use(f'/transactions/edit?id={booking}', f"""
        const form = {FORM.format('/transactions/add')};
        await fetch('/transactions/add', {{method: 'POST', body: new URLSearchParams({{...fields(form), text: 'richtig'}})}});
        form.elements['recipient'].value = 'Neu'; await submit(form); out.message = message(); out.form = fields(form);
    """)
    assert out['message'].startswith('Diese Buchung wurde inzwischen geändert') and out['form']['recipient'] == 'Neu' and out['went'] == []
    assert (site.db.get_booking_by_id(booking)[6], site.db.get_booking_by_id(booking)[15]) == ('Alt', 'richtig')


def test_the_list_of_receipts_takes_the_state_of_the_chosen_row(site):
    """Ein Formular für alle Zeilen: Mit „Bearbeiten“ kommt der Stand der gewählten hinein – und der Beleg, den ein anderes Fenster geändert hat, bleibt."""
    for number in ('26B001', '26B002'):
        site.db.insert_receipt(number, DAY, 'Quittung', None, '')
    first, second = site.db.fetch_receipts()
    program = f"""
        const form = $('receiptForm'), edit = id => editReceiptFromRow([...document.querySelectorAll('tr[data-id]')].find(row => row.dataset.id === String(id)).querySelector('a'));
        edit({second[0]}); edit({first[0]}); set('editInfo', 'neu'); await submit(form); out.message = message();
    """
    assert site.use('/receipts', program)['message'] == ''
    assert [row[5] for row in site.db.fetch_receipts()] == ['neu', '']

    out = site.use('/receipts', f"await fetch('/update_receipt', {{method: 'POST', body: new URLSearchParams({{id: '{first[0]}', number: '26B001', date: '{DAY}', filename: 'Quittung', info: 'anders'}})}});"
                   + program)
    assert out['message'].startswith('Dieser Beleg wurde inzwischen geändert') and out['went'] == []
    assert [row[5] for row in site.db.fetch_receipts()] == ['anders', '']


ENTRIES = {
    'Arbeitszeit': ('worktime', 'wt', 'Note', 'note', lambda db, person, hour: db.insert_worktime(person, DAY, start_time=f'{hour}:00', end_time=f'{hour}:30', note='alt'),
                    lambda db, entry: db.get_worktime_by_id(entry)[10]),
    'Fahrt': ('trips', 'tr', 'Reason', 'reason', lambda db, person, hour: db.insert_trip(driver_id=person, start_date=DAY, start_time=f'{hour}:00', destination='Musterstadt', reason='alt'),
              lambda db, entry: db.get_trip_by_id(entry)[9]),
}


@pytest.mark.parametrize('opened', ['Liste', 'Seite'])
@pytest.mark.parametrize('name', ENTRIES)
def test_the_mask_of_an_entry_carries_the_state_of_the_chosen_one(site, name, opened):
    """Ein Formular für alle Zeilen: Mit „Bearbeiten“ kommt der Stand der gewählten hinein, „Als neu kopieren“ und „Abbrechen“ nehmen ihn wieder heraus. Was ein anderes
    Fenster inzwischen gespeichert hat, bleibt, und die eigenen Eingaben stehen noch da."""
    route, prefix, field, column, insert, read = ENTRIES[name]
    person = site.db.insert_contact(contact_type='own', entity_type='person', first_name='Erika', last_name='Muster', type_keys=['own'])
    first, second = insert(site.db, person, 10), insert(site.db, person, 11)
    period = f'from={DAY}&to={DAY}&person={person}'                         # nicht die Adresse, auf die das Speichern leitet
    page = f'/{route}?{period}' if opened == 'Liste' else f'/{route}/edit?id={first}&{period}'
    edit = f"""
        const form = $('{prefix}Form'), state = () => form.elements['loaded_state'].value, note = form.elements['{column}'];
        const row = id => [...document.querySelectorAll('tr[data-id]')].find(line => line.dataset.id === String(id)), edit = id => {prefix}EditFromRow(row(id).querySelector('a'));
        {f'edit({second}); edit({first});' if opened == 'Liste' else ''}
        out.right = state() === row({first}).dataset.state && state() !== row({second}).dataset.state && state().length === 32;
    """
    out = site.use(page, edit + f"""
        {prefix}CopyAsNew(); out.copied = state(); edit({first}); {prefix}Cancel(); out.cancelled = state();
        edit({first}); set(note, 'eins'); await submit(form); fireWindow('pageshow');
    """)
    assert out['right'] is True and (out['copied'], out['cancelled']) == ('', '') and read(site.db, first) == 'eins'
    assert out['posts'][0][0] == f'/{route}/update' and out['reloaded'] == 1                                  # „Zurück“: Die Liste und die Maske zeigten noch den alten Stand

    out = site.use(page, edit + f"""
        await fetch('/{route}/update', {{method: 'POST', body: new URLSearchParams({{...fields(form), {column}: 'neuer'}})}});
        set(note, 'älter'); await submit(form); out.message = message(); out.note = note.value;
    """)
    assert out['message'].startswith('Dieser Eintrag wurde inzwischen geändert' if name == 'Arbeitszeit' else 'Diese Fahrt wurde inzwischen geändert')
    assert out['note'] == 'älter' and out['went'] == [] and (read(site.db, first), read(site.db, second)) == ('neuer', 'alt')


def test_a_new_record_made_from_a_mask_leaves_the_mask_as_it_is(site):
    """„Als neu anlegen“ ändert den gezeigten Artikel nicht: „Zurück“ zeigt die Eingaben wieder, und die Seite fragt, bevor daraus noch einer entsteht."""
    site.db.insert_article('Beratung', 'Std.', 90)
    article = site.db.fetch_articles()[-1][0]
    program = f"const form = {FORM.format('/masterdata/articles/update')}; form.elements['name'].value = 'Schulung';"
    out = site.use(f'/masterdata/articles/edit?id={article}', program + """
        const again = document.querySelector('[formaction="/masterdata/articles/add"]');
        await submit(form, again); fireWindow('pageshow'); out.name = form.elements['name'].value; await submit(form, again); out.asked = asked();
    """)
    assert 'reloaded' not in out and out['name'] == 'Schulung' and out['asked'] == ASKED and len(out['went']) == 1
    assert sorted(row[1] for row in site.db.fetch_articles()) == ['Beratung', 'Schulung']
    out = site.use(f'/masterdata/articles/edit?id={article}', program + "await submit(form); fireWindow('pageshow');")
    assert out['reloaded'] == 1 and sorted(row[1] for row in site.db.fetch_articles()) == ['Schulung', 'Schulung']


def test_a_booking_that_is_saved_with_a_message_leaves_its_mask(site, monkeypatch):
    """Die Buchung steht in den Büchern, nur die Zahlung ist nicht zugeordnet: Es geht zu ihr, dort steht der Satz."""
    monkeypatch.setattr(handlers, 'Database', lambda *args, **kwargs: site.db)
    invoice = save(make_payload(site.world, invoiceNumber='26R900'))['invoice_id']
    force_status(site.db, invoice, 'sent')
    monkeypatch.setattr(handlers, 'link_booking_to_invoice_capped', lambda *args, **kwargs: (False, 'Grund.'))
    page, action, fields, _, _ = MASKS['Buchung']
    out = site.use(page, entered(action, {**fields, 'amount': '50', 'account': site.world.bank, 'invoice_id': invoice}) + 'await submit(form);')
    (address,) = out['went']
    assert out['posts'][0][1]['invoice_id'] == str(invoice) and address.startswith('/transactions/edit?id=') and '&msg=Die%20Buchung%20ist%20gespeichert' in address
    assert shown_message(site.page(address)) == [handlers.PAYMENT_NOT_ASSIGNED.format(reason='Grund.'), 'error']


@pytest.mark.parametrize('persisted', ['true', 'false'], ids=['aufgehoben', 'aus-dem-Speicher'])
def test_going_back_to_the_mask_of_a_saved_record_loads_it_again(site, persisted):
    """Die Maske zeigt den Stand vor ihrem eigenen Speichern – so gälte sie als veraltet, und das nächste Speichern lehnte ab, obwohl kein anderes Fenster im Spiel ist."""
    booking = site.db.insert_booking(DAY, -10, account_id=site.world.bank, booking_type='bank', text='alt', recipient_client='Alt')
    out = site.use(f'/transactions/edit?id={booking}', f"""
        const form = {FORM.format('/transactions/add')};
        fireWindow('pageshow', {persisted}); out.before = out.reloaded || 0;
        form.elements['recipient'].value = 'Neu'; await submit(form); out.saved = out.went.length;
        fireWindow('pageshow', {persisted}); out.back = out.reloaded; fireWindow('pageshow', {persisted}); out.again = out.reloaded;
    """)
    assert (out['before'], out['saved'], out['back'], out['again']) == (0, 1, 1, 1) and out['replaced'] == f'/transactions/edit?id={booking}'


def test_a_mask_that_leads_to_its_own_address_is_not_loaded_twice(site):
    """Die Liste der Belege leitet auf sich selbst: Der Browser ersetzt den Eintrag im Verlauf und behält seinen Zustand – mit dem Merkmal lüde die neue Seite gleich noch einmal."""
    site.db.insert_receipt('26B001', DAY, 'Quittung', None, '')
    program = "editReceiptFromRow(document.querySelector('tr[data-id] a')); set('editInfo', 'neu'); await submit($('receiptForm')); fireWindow('pageshow', false);"
    out = site.use('/receipts', program)
    assert out['went'] == ['/receipts'] and 'reloaded' not in out and site.db.fetch_receipts()[0][5] == 'neu'
    year = site.use(f'/receipts?from={DAY[:4]}-01-01&to={DAY[:4]}-12-31', program.replace("'neu'", "'neuer'"))          # von hier führt „Zurück“ wieder auf die Maske
    assert year['went'] == ['/receipts'] and year['reloaded'] == 1 and site.db.fetch_receipts()[0][5] == 'neuer'


def test_going_back_keeps_the_entries_of_a_refused_or_a_new_mask(site):
    booking = site.db.insert_booking(DAY, -10, account_id=site.world.bank, booking_type='bank', text='alt')
    refused = site.use(f'/transactions/edit?id={booking}', f"const form = {FORM.format('/transactions/add')}; form.elements['date'].value = ''; await submit(form); fireWindow('pageshow');")
    page, action, fields, _, _ = MASKS['Beleg']                             # die Liste trägt das Feld für den Stand auch leer
    new = site.use(f'{page}?from={DAY}&to={DAY}', entered(action, fields) + "await submit(form); fireWindow('pageshow');")
    assert len(refused['posts']) == len(new['posts']) == 1 and new['went'] == [page] and 'reloaded' not in refused and 'reloaded' not in new


def test_lines_arrive_as_an_ordinary_form_sends_them(site):
    """Ein Formular schickt jeden Umbruch als CR LF, ``URLSearchParams`` nicht: Ein mehrzeiliger Verwendungszweck stünde nach unverändertem Speichern anders da."""
    page, action, fields, _, _ = MASKS['Buchung']
    out = site.use(page, entered(action, {**fields, 'account': site.world.bank}) + "form.elements['text'].value = 'eins\\nzwei\\r\\ndrei\\rvier'; await submit(form);")
    assert out['posts'][0][1]['text'] == 'eins\r\nzwei\r\ndrei\r\nvier' and len(out['went']) == 1


# ── Alle anderen Formulare und Aktionen ──────────────────────────────────────

PLAIN, SEND = '/masterdata', '/masterdata/dashboard-view'


def test_a_plain_form_leaves_the_page_once(site):
    """Jedes andere Formular geht den gewöhnlichen Weg; bis die Antwort da ist, schickt kein zweiter Klick etwas."""
    (form,) = [form for form in Dom(site.page(PLAIN)).all('form') if form.get('action') == SEND]
    assert form['method'].lower() == 'post' and 'data-once' not in form
    out = site.use(PLAIN, f"""
        const form = {FORM.format(SEND)};
        out.first = fire('submit', form).defaultPrevented; fireWindow('pageshow', false); out.second = fire('submit', form).defaultPrevented;
        fireWindow('pageshow'); out.back = fire('submit', form).defaultPrevented;
    """)
    assert (out['first'], out['second'], out['back']) == (False, True, False)


def test_after_a_while_a_plain_form_can_be_sent_again(site):
    """Wer das Laden abgebrochen hat, steht noch auf der Seite."""
    out = site.use(PLAIN, f"""
        const form = {FORM.format(SEND)}, now = Date.now; let later = 0; Date.now = () => now() + later;
        out.sent = [0, 14000, 16000].map(wait => {{ later = wait; return !fire('submit', form).defaultPrevented; }});
    """)
    assert out['sent'] == [True, False, True]


def test_a_form_the_page_handles_itself_and_a_search_are_left_alone(site):
    out = site.use(PLAIN, f"""
        const form = {FORM.format(SEND)};
        form.addEventListener('submit', event => event.preventDefault()); fire('submit', form); fire('submit', form);
        const search = document.createElement('form'); search.method = 'get'; document.body.append(search);
        out.search = [1, 2].map(() => fire('submit', search).defaultPrevented);
        out.free = !appLeaving();
    """)
    assert out['search'] == [False, False] and out['free'] is True and out['posts'] == []


def test_an_action_goes_out_once(site):
    """``appPost`` (Löschen, Status setzen): Der zweite Klick baut kein zweites Formular."""
    out = site.use(PLAIN, """
        const made = [], create = document.createElement.bind(document);
        document.createElement = tag => { const node = create(tag); if (tag === 'form') { made.push(node); node.submit = () => {}; } return node; };
        appPost('/a?id=1'); appPost('/a?id=1'); out.made = made.length; fireWindow('pageshow'); appPost('/a?id=1'); out.back = made.length;
    """)
    assert (out['made'], out['back']) == (1, 2)


# ── Einen Beleg aus der Maske zuordnen ───────────────────────────────────────

@pytest.mark.parametrize('changed, kept', [('', True), ("$('state').value = 'x';", False)], ids=['aktuelle-Maske', 'veraltete-Maske'])
def test_the_state_of_the_mask_follows_its_own_change_only(site, changed, kept):
    """Zeigte die Maske schon vorher nicht den gespeicherten Stand, fällt das beim Speichern weiter auf."""
    site.db.insert_receipt('26B007', DAY, 'Rechnung', None, '')
    receipt = site.db.fetch_receipts()[0][0]
    booking = site.db.insert_booking(DAY, -10, account_id=site.world.bank, booking_type='bank', text='alt')
    out = site.use(f'/transactions/edit?id={booking}', f"""
        const state = {FORM.format('/transactions/add')}.elements['loaded_state'], shown = {'state.value' if kept else "(state.value = 'x')"};
        txAttach({receipt}); await settled(); out.state = [shown, state.value];
    """)
    before, after = out['state']
    assert (after == site.db.booking_state(booking) != before) if kept else (after == before == 'x')


# ── Rechnung und Angebot ─────────────────────────────────────────────────────

ANSWERS = """
var answers = %s;
fetch = function (url, options) {
  sent.push({url: url, body: JSON.parse(options.body)});
  var answer = answers.shift();
  return answer ? Promise.resolve({json: function () { return Promise.resolve(answer); }}) : Promise.reject(new Error('Netz'));
};
"""
FILL = "$('customer_select').value = '{customer}'; $('{kind}_date').value = '2026-06-07'; rows()[0].querySelector('.item-description').value = 'Beratung';"
DOCUMENTS = pytest.mark.parametrize('kind', KINDS)


def play(tmp_path, world, kind, answers, program, doc_id=None):                                    # noqa: F811
    """Die Maske (neu oder mit ``doc_id``) mit diesen Antworten des Servers, eine je Anfrage – ``None``: Das Netz fällt aus. ``save()`` ist „Speichern“; zurück kommt
    neben dem, was ``program`` ausgibt, der Inhalt jeder Anfrage (``sent``)."""
    fill = '' if doc_id else FILL.format(customer=world.cust, kind=kind)
    out = run_page(tmp_path, page_of(kind, world, doc_id), kind,
                   ANSWERS % json.dumps(answers) + fill + f"var save = {SAVE_FUNCTION[kind]}; (async function () {{ {program} }})();")
    return {**out, 'sent': [request['body'] for request in out['sent']]}


@DOCUMENTS
@pytest.mark.parametrize('new', [True, False], ids=['neu', 'vorhanden'])
def test_a_second_click_on_save_sends_no_second_document(world, tmp_path, kind, new):              # noqa: F811
    doc_id = None if new else document(world, kind)
    out = play(tmp_path, world, kind, [{'success': True, f'{kind}_id': 7}] * 2, "save(); save();", doc_id)
    assert len(out['sent']) == 1


@DOCUMENTS
@pytest.mark.parametrize('first', [{'success': False, 'error': 'Pflichtfelder fehlen'}, None], ids=['abgelehnt', 'Netz-weg'])
def test_after_a_failed_save_the_button_works_again(world, tmp_path, kind, first):                 # noqa: F811
    out = play(tmp_path, world, kind, [first, {'success': True, f'{kind}_id': 7}], "save(); await settle(); save();")
    first, second = (body['maskId'] for body in out['sent'])
    assert first == second                                                                         # die Maske ist noch nicht verbraucht


@DOCUMENTS
def test_a_saved_mask_goes_on_with_the_state_of_the_answer(world, tmp_path, kind):                 # noqa: F811
    """Bis die Seite neu geladen ist, bearbeitet dieselbe Maske den neuen Beleg – mit dem Stand, den die Antwort nennt."""
    out = play(tmp_path, world, kind, [{'success': True, f'{kind}_id': 7, 'loadedState': 'a1'}, {'success': True, f'{kind}_id': 7, 'loadedState': 'b2'}, None], "save(); await settle(); save(); await settle(); save();")
    first, *later = out['sent']
    assert first['maskId'] and f'{kind}Id' not in first and 'loadedState' not in first
    assert [(body[f'{kind}Id'], body['loadedState'], 'maskId' in body) for body in later] == [(7, 'a1', False), (7, 'b2', False)]


@DOCUMENTS
@pytest.mark.parametrize('agree', [True, False], ids=['ja', 'nein'])
def test_a_mask_that_has_saved_before_asks_before_it_makes_another_document(world, tmp_path, kind, agree):        # noqa: F811
    """„Zurück“ im Browser und noch einmal „Speichern“: Der Server nennt den Beleg, der schon entstanden ist."""
    used = {'success': False, 'error': 'Diese Maske ist schon gespeichert: 26X001.', 'savedId': 7}
    out = play(tmp_path, world, kind, [used, {'success': True, f'{kind}_id': 8}], f"""
        if (!{json.dumps(agree)}) appConfirm = function (text) {{ asked.push(text); }};
        save(); await settle(); emit('asked', asked); emit('id', $('{kind}_id').value);""")
    assert out['asked'] == [f"Diese Maske ist schon gespeichert: 26X001. Trotzdem noch {'eine Rechnung' if kind == 'invoice' else 'ein Angebot'} anlegen?"]
    masks = [body['maskId'] for body in out['sent']]
    assert len(masks) == len(set(masks)) == (2 if agree else 1) and out['id'] == ('8' if agree else '')
    assert all(re.fullmatch('[0-9a-f]{32}', mask) for mask in masks)
