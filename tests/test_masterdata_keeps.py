# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Stammdaten: Speichern ändert, was der Nutzer ändert – sonst nichts, und nichts geht still verloren.

* **Öffnen und unverändert speichern** lässt jeden Datensatz, wie er ist, auch mit Werten, die keine Auswahl kennt (aus einem Import oder der SQL-Konsole).
  Gelesen wird das Formular so, wie es nach dem Klick auf den Stift dasteht (``dom_helpers.form_fields``).
* Ein Kontakt braucht einen Namen und einen Typ, eine Kundennummer gibt es einmal, gleich in welcher Schreibweise.
* Eine Person kann Steuernummer oder USt-IdNr. tragen, die eigene dazu die DATEV-Nummern: Rechnung und Stapel nennen sie.
* Die IBAN eines Bankkontos stimmt und gibt es nur einmal: Sie steht auf den Rechnungen, und der Import findet das Konto daran.
* Was in einem anderen Fenster gelöscht ist, sagt ein Satz.

Alle Namen, Nummern und Konten sind erfundene Testwerte.
"""
import io
import json
import re
import urllib.parse
from types import SimpleNamespace

import pytest
from pdfminer.high_level import extract_text

from db.countries import COUNTRIES
from db.contacts import document_tax_id
from db.invoice_lock import buyer_snapshot, seller_snapshot
from export.einvoice_model import build_einvoice, einvoice_gaps, gap_texts
from export.pdf_quote import generate_quote_pdf
from server import handlers, pages_worktime
from server.pages_invoice import outdated_parts
from tests.dom_helpers import Dom, form_fields
from tests.entry_form_helpers import bank_account, coa, execute, query
from tests.http_client import get, post

CONTACTS = '/masterdata/contacts'
TABLES = ('Contacts', 'CompanyDetails', 'PersonDetails', 'ContactTypeLinks', 'PersonRoles', 'Accounts', 'ChartOfAccounts', 'Articles', 'NumberRanges', 'TaxRates',
          'AssetCategories')
GONE = 99999999


@pytest.fixture
def site(server_port, auto_login):
    db = auto_login.db
    return SimpleNamespace(db=db, get=lambda path: get(server_port, path), post=lambda path, form: post(server_port, path, form=form, csrf=auto_login.csrf))


def stock(db):
    """Alles, was die Seiten der Stammdaten schreiben; ein leerer Text gilt wie keiner (ein Formular unterscheidet beides nicht)."""
    rows = {table: query(db, f'SELECT * FROM {table} ORDER BY 1, 2') for table in TABLES}
    rows['ContactAddresses'] = query(db, 'SELECT ContactID, AddressType, AddressLine1, Street, PostalCode, City, Country FROM ContactAddresses ORDER BY 1')
    return {table: [tuple(value or None for value in row) for row in found] for table, found in rows.items()}


def contact(db, **values):
    return db.insert_contact(**{'contact_type': 'customer', 'entity_type': 'company', 'company_name': 'Probe GmbH', 'type_keys': ['customer'], **values})


def edit(site, contact_id, **changes):
    """Das Formular eines Kontakts öffnen, ``changes`` eintragen, speichern."""
    fields = form_fields(site.get(f'{CONTACTS}/edit?id={contact_id}').text, f'{CONTACTS}/update')
    return site.post(f'{CONTACTS}/update', {**fields, **changes})


def refusal(answer):
    """Der Satz, mit dem der Server ablehnt (die Seite zeigt ihn als Meldung, die Eingaben bleiben), oder ``None``."""
    assert answer.status in (303, 400), (answer.status, answer.text[:200])
    if answer.status == 400:
        return answer.text
    return urllib.parse.parse_qs(urllib.parse.urlsplit(answer.headers['Location']).query).get('error', [None])[0]


# ── Öffnen und unverändert speichern ─────────────────────────────────────────
PERSON = dict(entity_type='person', company_name='', first_name='Erika', last_name='Probe')
OWN = dict(contact_type='own', type_keys=['own'], tax_id='12/345/67890', datev_consultant_no='12345', datev_client_no='678', vat_method='ist')


@pytest.mark.parametrize('values', [
    dict(customer_number='K-1', abbreviation='PR', email='a@example.com', phone='1', notes='x\r\ny', street='Weg 1', postal_code='12345', city='Stadt', tax_id='DE123456789',
         buyer_route_id='991-1', website='example.com', address_line1='Hof', legal_form='GmbH'),
    dict(country='LU'), dict(country='XX'), dict(country='Atlantis <b>'), dict(legal_form='GmbH & Co. KG'),
    dict(contact_type='insurance', type_keys=['insurance']), dict(contact_type='club', type_keys=['club', 'supplier']), OWN, {**OWN, 'type_keys': ['own', 'customer']},
    {**PERSON, 'salutation': 'Herrn', 'title': 'Dr.', 'job_title': 'Leitung', 'role_keys': ['technical', 'chess'], 'date_of_birth': '1980-02-01', 'tax_id': 'DE987654321'},
    {**PERSON, **OWN},
], ids=['Firma', 'Luxemburg', 'unbekanntes Kürzel', 'kein Kürzel', 'Rechtsform', 'Versicherung', 'unbekannter Typ', 'eigene Firma', 'eigene Firma als Kunde', 'Person',
        'eigene Person'])
def test_saving_a_contact_unchanged_changes_nothing(site, values):
    changed = contact(site.db, **values)
    contact(site.db, company_name='Andere GmbH')
    before = stock(site.db)
    assert refusal(edit(site, changed)) is None and stock(site.db) == before

    assert refusal(edit(site, changed, phone=['4711'])) is None                      # und eine Änderung nur diese eine Angabe
    after = stock(site.db)
    assert [row for row in after['Contacts'] if row not in before['Contacts']] == [tuple('4711' if index == 7 else value for index, value in enumerate(row))
                                                                                   for row in before['Contacts'] if row[0] == changed]
    assert {**after, 'Contacts': 0} == {**before, 'Contacts': 0}


def world(db):
    """Je ein Datensatz der übrigen Stammdaten mit Werten außerhalb der üblichen Auswahl: ``{Name: (Seite, Adresse des Speicherns)}``."""
    db.insert_chart_of_accounts(4, 6816, 'Eigenes Konto', 'Gruppe', private_share_percent=30, show_in_menu=0)
    db.insert_article(name='Kabel <b>', unit='km', unit_price=1.5, tax_rate=16.0, description='rot', active=0)
    db.insert_asset_category('Technik', 3)
    db.insert_number_range('quote', 2026, 'Q', '_A', 7, 'Angebote', '{yy}{l}{nn}{s}')
    rate = db.insert_tax_rate(label='Holz', bp=550, revenue_coa_id=coa(db, 4400))
    cash = query(db, 'SELECT ID FROM Accounts WHERE IsCash = 1')[0][0]
    foreign = bank_account(db, 'Altkonto', 1810)
    execute(db, "UPDATE Accounts SET Number = 'DE12 3', Owner = 'Erika', SKRAccount = 1200, BusinessOnly = 0 WHERE ID = ?", (foreign,))
    page = '/masterdata'
    return {
        'Standardkonto': (f'{page}/skr/edit?id={coa(db, 6815)}', f'{page}/skr/update'), 'eigenes Konto': (f'{page}/skr/edit?id={coa(db, 6816)}', f'{page}/skr/update'),
        'Artikel': (f'{page}/articles/edit?id={query(db, "SELECT MAX(ID) FROM Articles")[0][0]}', f'{page}/articles/update'),
        'Bankkonto': (f'{page}/bankaccounts/edit?id={foreign}', f'{page}/bankaccounts/update'), 'Kasse': (f'{page}/bankaccounts/edit?id={cash}', f'{page}/bankaccounts/update'),
        'Nummernkreis': (f'{page}/numberranges/edit?id={query(db, "SELECT MAX(ID) FROM NumberRanges")[0][0]}', f'{page}/numberranges/update'),
        'Steuersatz': (f'{page}/taxrates/edit?id={rate}', f'{page}/taxrates/update'),
        'AfA-Kategorie': (f'/asset_categories/edit?id={query(db, "SELECT MAX(ID) FROM AssetCategories")[0][0]}', '/asset_categories/update')}


@pytest.mark.parametrize('kind', ['Standardkonto', 'eigenes Konto', 'Artikel', 'Bankkonto', 'Kasse', 'Nummernkreis', 'Steuersatz', 'AfA-Kategorie'])
def test_saving_any_master_data_unchanged_changes_nothing(site, kind):
    page, action = world(site.db)[kind]
    before = stock(site.db)
    answer = site.post(action, form_fields(site.get(page).text, action))
    assert answer.status == 303 and '?' not in answer.headers['Location'] and stock(site.db) == before


def test_a_request_without_the_fields_of_the_form_changes_no_account(site):
    before = stock(site.db)
    for form in ({}, {'name': ['X']}, {'group': ['X']}):
        assert refusal(site.post('/masterdata/skr/update', {'id': [str(coa(site.db, 6815))], **form})) == handlers.INVALID_REQUEST
    assert stock(site.db) == before


def test_a_new_account_needs_a_name(site):
    before, form = stock(site.db), {'framework_nr': ['4'], 'account': ['9777'], 'group': ['Gruppe']}
    for name in ({}, {'name': [' ']}):
        assert refusal(site.post('/masterdata/skr/add', {**form, **name})) == handlers.NAME_MISSING
    assert stock(site.db) == before
    assert refusal(site.post('/masterdata/skr/add', {**form, 'name': ['Neu']})) is None and coa(site.db, 9777)


def test_a_new_contact_can_come_from_any_country(site):
    page = site.get(CONTACTS).text
    options = Dom(page.partition('<select name="country">')[2].partition('</select>')[0]).all('option')
    assert [option['value'] for option in options[:3]] == ['DE', 'AT', 'CH'] and {option['value'] for option in options} == set(COUNTRIES)
    assert len(options) == len(COUNTRIES) and 'Luxemburg (LU)' in page
    form = form_fields(page, f'{CONTACTS}/add')
    assert form['country'] == ['DE']
    assert refusal(site.post(f'{CONTACTS}/add', {**form, 'company_name': ['Probe SARL'], 'country': ['LU']})) is None
    assert query(site.db, 'SELECT Country FROM ContactAddresses') == [('LU',)]


# ── Ein Kontakt braucht einen Typ und einen Namen ────────────────────────────
@pytest.mark.parametrize('values', [dict(), OWN, {**PERSON, **OWN}], ids=['Kunde', 'eigene Firma', 'eigene Person'])
def test_a_contact_without_a_type_is_refused(site, values):
    """Sonst würde er still Kunde – auch die eigene Firma, und Rechnungen fänden keine mehr."""
    changed = contact(site.db, **values)
    before = stock(site.db)
    assert refusal(edit(site, changed, type_keys=[])) == handlers.CONTACT_TYPE_MISSING and stock(site.db) == before
    entity = values.get('entity_type', 'company')
    form = {**form_fields(site.get(f'{CONTACTS}/new?entity={entity}').text, f'{CONTACTS}/add'), 'company_name': ['Neu GmbH'], 'last_name': ['Neu'], 'type_keys': []}
    assert refusal(site.post(f'{CONTACTS}/add', form)) == handlers.CONTACT_TYPE_MISSING and stock(site.db) == before


def test_the_main_type_follows_the_ticks(site):
    """„Eigen“ geht vor, sonst bleibt der bisherige Haupttyp, solange er angehakt ist."""
    changed = contact(site.db, contact_type='supplier', type_keys=['customer', 'supplier'])

    def after(*types):
        assert refusal(edit(site, changed, type_keys=list(types))) is None
        return (query(site.db, 'SELECT ContactType FROM Contacts')[0][0], [key for key, in query(site.db, 'SELECT TypeKey FROM ContactTypeLinks ORDER BY 1')])
    assert after('customer', 'supplier', 'bank') == ('supplier', ['bank', 'customer', 'supplier'])
    assert after('customer', 'own', 'supplier') == ('own', ['customer', 'supplier'])
    assert after('customer', 'supplier') == ('customer', ['customer', 'supplier'])


@pytest.mark.parametrize('entity, empty, named', [
    ('company', dict(company_name=' '), [dict(company_name='Probe GmbH'), dict(display_name='Probe')]),
    ('person', dict(first_name='', last_name='\t'), [dict(first_name='Erika'), dict(last_name='Probe'), dict(display_name='Probe')]),
])
def test_a_contact_without_a_name_is_refused(site, entity, empty, named):
    changed = contact(site.db, **(PERSON if entity == 'person' else {}))
    before = stock(site.db)
    assert refusal(edit(site, changed, **empty)) == handlers.NAME_MISSING
    form = form_fields(site.get(f'{CONTACTS}/new?entity={entity}').text, f'{CONTACTS}/add')
    assert refusal(site.post(f'{CONTACTS}/add', {**form, **empty})) == handlers.NAME_MISSING and stock(site.db) == before
    for name in named:
        form = form_fields(site.get(f'{CONTACTS}/new?entity={entity}').text, f'{CONTACTS}/add')
        assert refusal(site.post(f'{CONTACTS}/add', {**form, **empty, **name})) is None
    assert len(query(site.db, 'SELECT ID FROM Contacts')) == 1 + len(named)


def test_only_the_employer_is_no_name_of_a_person(site):
    form = form_fields(site.get(f'{CONTACTS}/new?entity=person').text, f'{CONTACTS}/add')
    assert refusal(site.post(f'{CONTACTS}/add', {**form, 'company_name_free': ['Probe GmbH']})) == handlers.NAME_MISSING


# ── Kundennummer ─────────────────────────────────────────────────────────────
TAKEN = 'Die Kunden-/Kontaktnummer ist schon vergeben.'


def test_a_customer_number_exists_once_in_any_spelling(site):
    first, second = contact(site.db, customer_number='K-1000'), contact(site.db, company_name='Andere GmbH')
    before = stock(site.db)
    for same in ('K-1000', ' K-1000 ', 'k-1000', 'K-1000\t'):
        assert refusal(edit(site, second, customer_number=[same])) == TAKEN
        form = form_fields(site.get(CONTACTS).text, f'{CONTACTS}/add')
        assert refusal(site.post(f'{CONTACTS}/add', {**form, 'company_name': ['Dritte GmbH'], 'customer_number': [same]})) == TAKEN
    assert stock(site.db) == before

    assert refusal(edit(site, second, customer_number=['  K  1001 '])) is None
    assert refusal(edit(site, first, customer_number=['k-1000'])) is None                 # die eigene in anderer Schreibweise
    assert query(site.db, 'SELECT CustomerNumber FROM Contacts ORDER BY ID') == [('k-1000',), ('K 1001',)]


@pytest.mark.parametrize('stored, typed', [('K-Ä1', 'k-ä1'), ('K  7', 'K 7'), ('K8\t', 'K8'), ('K\u00a09', 'k 9')])
def test_the_spelling_of_a_stored_number_does_not_count(site, stored, typed):
    first, second = contact(site.db), contact(site.db, company_name='Andere GmbH')
    execute(site.db, 'UPDATE Contacts SET CustomerNumber = ? WHERE ID = ?', (stored, first))
    assert refusal(edit(site, second, customer_number=[typed])) == TAKEN
    assert refusal(edit(site, first, phone=['4711'])) is None and query(site.db, 'SELECT CustomerNumber FROM Contacts WHERE ID = ?', (first,)) == [(stored,)]


def test_numbers_already_stored_twice_keep_their_contacts_editable(site):
    """Ein Bestand kann „K-1000“ neben „k-1000“ und „K-1000 “ führen: Wer eine andere Angabe ändert, stößt sich nicht daran."""
    numbers = ('K-1000', 'k-1000', 'K-1000 ')
    ids = [contact(site.db, company_name=f'Firma {index}') for index in range(len(numbers))]
    for contact_id, number in zip(ids, numbers):
        execute(site.db, 'UPDATE Contacts SET CustomerNumber = ? WHERE ID = ?', (number, contact_id))
    for contact_id in ids:
        assert refusal(edit(site, contact_id, phone=['4711'])) is None
    assert query(site.db, 'SELECT CustomerNumber, Phone FROM Contacts ORDER BY ID') == [(number, '4711') for number in numbers]
    assert refusal(edit(site, ids[2], customer_number=['K-1000'])) is None                # nur der Leerraum: dieselbe Nummer
    assert refusal(edit(site, ids[1], customer_number=['K-1000'])) == TAKEN
    execute(site.db, 'DELETE FROM Contacts WHERE ID <> ?', (ids[2],))
    assert refusal(edit(site, contact(site.db), customer_number=['K-1000'])) == TAKEN     # auch die mit dem Leerzeichen zählt


# ── Steuernummer einer Person ────────────────────────────────────────────────
def test_a_person_carries_a_tax_number(site):
    """Auch ein Freiberufler hat eine USt-IdNr. – als Kunde und als eigene Person."""
    customer = contact(site.db, **PERSON)
    assert refusal(edit(site, customer, tax_id=['DE123456789'])) is None
    assert site.db.get_contact_by_id(customer)[11] == 'DE123456789'
    own = contact(site.db, **{**PERSON, 'last_name': 'Selbst', 'contact_type': 'own', 'type_keys': ['own']})
    assert refusal(edit(site, own, tax_id=['DE987654321'], datev_consultant_no=['4711'], datev_client_no=['12'])) is None
    row = site.db.get_contact_by_id(own)
    assert seller_snapshot(row)['seller_vat_id'] == 'DE987654321' and site.db.get_datev_numbers() == ('4711', '12')
    assert 'DE987654321' in site.db.own_identity()[1]                      # auf einem Beleg ist sie nie die des Absenders
    assert refusal(edit(site, own, tax_id=[''], datev_consultant_no=[''], datev_client_no=[''])) is None
    assert site.db.get_contact_by_id(own)[11] == '' and site.db.get_datev_numbers() == (None, None)


@pytest.mark.parametrize('employer, number', [
    (dict(company_name='Firma Probe GmbH', tax_id='DE111111111'), 'DE111111111'), (dict(company_name='Firma Probe GmbH'), ''), ('Freie Firma', 'DE222222222'), (None, 'DE222222222')],
    ids=['Firma mit Nummer', 'Firma ohne Nummer', 'Firma als Text', 'ohne Firma'])
def test_a_document_carries_the_number_of_the_name_on_it(site, monkeypatch, employer, number):
    """Zu einer Person mit verknüpfter Firma nennt der Beleg die Firma – nie mit der Nummer der Person."""
    link = dict(company_contact_id=contact(site.db, **employer)) if isinstance(employer, dict) else dict(company_name_free=employer)
    rows = {kind: site.db.get_contact_by_id(contact(site.db, **{**PERSON, **link, 'contact_type': kind, 'type_keys': [kind], 'tax_id': 'DE222222222'})) for kind in ('own', 'customer')}
    company = 'Firma Probe GmbH' if isinstance(employer, dict) else employer or ''
    seller, buyer = seller_snapshot(rows['own']), buyer_snapshot(rows['customer'])
    assert (seller['seller_company'], seller['seller_vat_id']) == (buyer['buyer_company'], document_tax_id(rows['customer'])) == (company, number)
    assert [row['tax_id'] for row in rows.values()] == ['DE222222222'] * 2                  # im Kontakt steht weiter die der Person

    monkeypatch.setattr(handlers, 'Database', lambda *args, **kwargs: site.db)
    document = dict(customerId=rows['customer'][0], ownCompanyId=rows['own'][0], taxRate=0.19, showTax=True, deliveryDate='2026-05-04', dueDate='2026-05-18', validUntil='2026-06-04',
                    invoiceDate='2026-05-04', quoteDate='2026-05-04', invoiceNumber='26R100', quoteNumber='26A100', status='draft',
                    items=[dict(position=1, quantity=1, unit='C62', description='Leistung', unitPrice=100, taxRate=19)])
    for save in (handlers.handle_invoice_save, handlers.handle_quote_save):
        answer = json.loads(save(json.dumps(document).encode()))
        assert answer['success'], answer
    assert query(site.db, "SELECT COALESCE(SellerVatId, ''), COALESCE(BuyerVatId, '') FROM Invoices") == [(number, number)] * 2
    invoice, quote = site.db.get_document(1, 'invoice'), site.db.get_document(2, 'quote')
    for saved in (invoice, quote):                                                          # die Maske zeigt dasselbe, sonst wartete das Dokument auf ein Speichern
        assert outdated_parts(saved, site.db.fetch_contacts(contact_type='own'), site.db.fetch_contacts(contact_type='customer')) == []

    execute(site.db, "UPDATE Invoices SET SellerVatId = ''")                                # ohne Momentaufnahme (Import) gilt der Kontakt – dieselbe Regel
    model = build_einvoice(site.db, site.db.get_document(1, 'invoice'), site.db.get_invoice_items(1))
    assert model.seller.vat_id == number
    printed = extract_text(io.BytesIO(generate_quote_pdf(site.db, 2)[0]))
    assert ('DE222222222' in printed, 'DE111111111' in printed) == (number == 'DE222222222', number == 'DE111111111')


@pytest.mark.parametrize('own, named, number', [
    (dict(PERSON, tax_id='DE222222222'), 'erika  Probe', 'DE222222222'), (dict(PERSON, tax_id='DE222222222'), 'Andere IT', ''),
    (dict(company_name='Probe GmbH', tax_id='DE111111111'), 'Andere IT', 'DE111111111')], ids=['Person genannt', 'Person nicht genannt', 'Firma'])
def test_an_invoice_without_a_number_takes_that_of_a_person_only_under_her_name(site, own, named, number):
    """So kommt eine Rechnung aus einem Import: Der Absender steht da, die Nummer nicht. Fehlt sie, sagt es die Lückenprüfung."""
    seller = contact(site.db, **{**own, 'contact_type': 'own', 'type_keys': ['own']})
    for kind, name in (('invoice', '26R100'), ('quote', '26A100')):
        site.db.insert_invoice({'invoice_number': name, 'invoice_date': '2026-05-04', 'document_type': kind, 'own_company_id': seller, 'seller_name': named, 'seller_company': '',
                                'buyer_name': 'Kunde', 'buyer_company': 'Kunde GmbH', 'tax_rate': 0.19, 'sum_net': 100, 'tax_amount': 19, 'sum_gross': 119, 'status': 'draft'})
        document = query(site.db, 'SELECT MAX(ID) FROM Invoices')[0][0]
        site.db.insert_invoice_item({'invoice_id': document, 'position': 1, 'description': 'Leistung', 'quantity': 1, 'price_per_unit': 100, 'total_net': 100, 'tax_rate': 0.19})
    model = build_einvoice(site.db, site.db.get_document(1, 'invoice'), [])
    assert model.seller.vat_id == number
    assert ('Steuernummer oder USt-IdNr. der eigenen Firma' in gap_texts(einvoice_gaps(model))) == (not number)
    printed = extract_text(io.BytesIO(generate_quote_pdf(site.db, 2)[0]))
    assert (own['tax_id'] in printed) == bool(number)


def test_only_an_own_contact_shows_the_datev_numbers(site):
    fields = {name: form_fields(site.get(f'{CONTACTS}/edit?id={contact_id}').text, f'{CONTACTS}/update')
              for name, contact_id in (('own', contact(site.db, **{**PERSON, **OWN})), ('customer', contact(site.db, **PERSON)))}
    assert {'tax_id', 'datev_consultant_no', 'datev_client_no'} <= set(fields['own'])
    assert 'tax_id' in fields['customer'] and 'datev_client_no' not in fields['customer']


# ── IBAN eines Bankkontos ────────────────────────────────────────────────────
ACCOUNTS = '/masterdata/bankaccounts'
IBAN, OTHER_IBAN = 'DE89370400440532013000', 'DE02120300000000202051'
SHORT = f"DE{98 - int(IBAN[4:-1] + '131400') % 97:02d}{IBAN[4:-1]}"                      # eine Ziffer zu wenig, die Prüfziffern passen
WRONG = [IBAN[:-1], IBAN + '0', IBAN[:-1] + '1', 'DE00' + IBAN[4:], 'DE89 3704', SHORT, 'DE89-3704-0044-0532-0130-00', IBAN + 'ü']
FOREIGN = ['Karte 1234', '4711', '1234 5678 9012 3456']


@pytest.fixture
def accounts(site):
    """Zwei Bankkonten: das erste mit einer IBAN, das zweite ohne."""
    db = site.db
    db.insert_account('Giro', 'Erika Probe', IBAN, '', '', skr_account=1810)
    db.insert_account('Zweitkonto', 'Erika Probe', '', '', '', skr_account=1820)
    first, second = (query(db, 'SELECT ID FROM Accounts WHERE Name = ?', (name,))[0][0] for name in ('Giro', 'Zweitkonto'))

    def save(account_id, **changes):
        page, action = (ACCOUNTS, 'add') if account_id is None else (f'{ACCOUNTS}/edit?id={account_id}', 'update')         # „add“ nennt der Knopf (``formaction``)
        return refusal(site.post(f'{ACCOUNTS}/{action}', {**form_fields(site.get(page).text, f'{ACCOUNTS}/update'), **changes}))
    return SimpleNamespace(first=first, second=second, save=save, iban=lambda: query(db, "SELECT Number FROM Accounts WHERE IsCash = 0 ORDER BY ID"))


@pytest.mark.parametrize('iban, sentence', [(iban, 'invalid') for iban in WRONG] + [(IBAN, 'in use'), (IBAN.lower(), 'in use'), ('DE89 3704 0044 0532 0130 00', 'in use')])
def test_a_wrong_or_taken_iban_is_refused(site, accounts, iban, sentence):
    sentence = {'invalid': handlers.IBAN_INVALID, 'in use': handlers.IBAN_IN_USE}[sentence]
    before = stock(site.db)
    assert accounts.save(None, name=['Neu'], iban=[iban]) == accounts.save(accounts.second, iban=[iban]) == sentence and stock(site.db) == before


def test_a_right_iban_is_taken_as_it_is_written(accounts):
    written = 'DE02 1203 0000 0000 2020 51'
    assert accounts.save(accounts.second, iban=[written]) is None and accounts.iban() == [(IBAN,), (written,)]
    assert accounts.save(accounts.first, iban=[IBAN.lower()]) is None and accounts.iban() == [(IBAN.lower(),), (written,)]                     # die eigene
    for other in ('DE89-3704-0044-0532-0130-00', IBAN + 'ü'):                                                                                  # nicht mit fremden Zeichen
        assert accounts.save(accounts.first, iban=[other]) == handlers.IBAN_INVALID
    assert accounts.save(None, name=['Ohne'], iban=['']) == accounts.save(None, name=['Auch ohne'], iban=['']) is None                         # keine ist nicht doppelt


@pytest.mark.parametrize('number', FOREIGN)
def test_an_account_may_carry_the_number_of_a_card(site, accounts, number):
    """Mancher Kontoauszug nennt nur sie, und daran findet der Import das Konto. Die Liste sagt, dass es keine IBAN ist."""
    assert accounts.save(accounts.second, iban=[number]) is None and accounts.iban() == [(IBAN,), (number,)]
    assert accounts.save(None, name=['Neu'], iban=[number]) == handlers.IBAN_IN_USE
    assert site.get(ACCOUNTS).text.count('keine gültige IBAN') == 1


def test_the_list_names_only_what_is_no_iban(site, accounts):
    execute(site.db, "UPDATE Accounts SET Number = 'Kasse 1' WHERE IsCash = 1")
    assert 'keine gültige IBAN' not in site.get(ACCOUNTS).text                              # ohne Angabe und an der Kasse gibt es nichts zu prüfen
    execute(site.db, "UPDATE Accounts SET Number = 'DE12<b>' WHERE ID = ?", (accounts.first,))
    assert '<td>DE12&lt;b&gt;<br><span class="warnColor">⚠ keine gültige IBAN</span></td>' in site.get(ACCOUNTS).text
    assert accounts.save(accounts.first, holder=['Max Probe']) is None                      # der Bestand bleibt änderbar
    assert accounts.iban()[0] == ('DE12<b>',)


# ── Nummernkreis ─────────────────────────────────────────────────────────────
def test_the_letter_of_a_number_range_may_be_typed_small(site):
    page = '/masterdata/numberranges'
    text = site.get(page).text
    assert re.fullmatch(Dom(text).one('input', name='letter')['pattern'], 'f')
    assert refusal(site.post(f'{page}/add', {**form_fields(text, f'{page}/update'), 'year': ['2031'], 'letter': ['f']})) is None
    assert query(site.db, 'SELECT Letter FROM NumberRanges WHERE Year = 2031') == [('F',)]


# ── In einem anderen Fenster gelöscht ────────────────────────────────────────
@pytest.mark.parametrize('kind, name', [('eigenes Konto', 'Dieses Konto'), ('Bankkonto', 'Dieses Konto'), ('Artikel', 'Diesen Artikel')])
def test_what_is_edited_can_be_gone(site, kind, name):
    page, action = world(site.db)[kind]
    form = {**form_fields(site.get(page).text, action), 'id': [str(GONE)]}
    before = stock(site.db)
    answer = site.post(action, form)
    assert refusal(answer) == f'{name} gibt es nicht (mehr). Es ist nichts gespeichert.' and stock(site.db) == before
    assert f'{name} gibt es nicht (mehr).' in site.get(answer.headers['Location']).text


def test_a_contact_can_be_gone(site):
    form = {**form_fields(site.get(CONTACTS).text, f'{CONTACTS}/add'), 'company_name': ['Probe GmbH'], 'contact_id': [str(GONE)]}
    answer = site.post(f'{CONTACTS}/update', form)
    assert refusal(answer) == 'Diesen Kontakt gibt es nicht (mehr). Es ist nichts gespeichert.' and query(site.db, 'SELECT * FROM Contacts') == []
    page = site.get(f'{CONTACTS}/edit?id={GONE}')
    assert 'Diesen Kontakt gibt es nicht (mehr).' in page.text and f'action="{CONTACTS}/add"' in page.text


# ── Filter der Kontakte ──────────────────────────────────────────────────────
def test_every_filter_of_the_contacts_names_a_type_one_can_choose(site):
    page = Dom(site.get(CONTACTS).text)
    wanted = {link['href'].partition('?type=')[2] for link in page.all('a') if '?type=' in link.get('href', '')}
    assert wanted and wanted <= {box['value'] for box in page.all('input') if box.get('name') == 'type_keys'}
    insurer = contact(site.db, contact_type='insurance', type_keys=['insurance'], company_name='Probe Versicherung')
    assert f'contacts/edit?id={insurer}"' in site.get(f'{CONTACTS}?type=insurance').text


@pytest.mark.parametrize('kind, offered', [('insurance', False), ('customer', False), ('employee', True)])
def test_the_working_times_offer_only_ones_own_people(site, kind, offered):
    contact(site.db, contact_type='own', type_keys=['own'])
    person = contact(site.db, **{**PERSON, 'contact_type': kind, 'type_keys': [kind]})
    assert (person in [row[0] for row in pages_worktime._persons(site.db)]) is offered
