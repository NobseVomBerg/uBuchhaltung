# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Ein Beleg an eine Person, die zu einer Firma gehört: Er geht an die Firma, mit deren Anschrift, darunter „z. Hd.“ die Person.

Stünde der Name der Firma über der Anschrift der Person, wäre der Empfänger falsch angegeben. Vorschau, PDF und E-Rechnung nennen dasselbe; ein versendeter Beleg behält, was er
trägt. Alle Namen, Anschriften und Nummern sind erfunden.
"""
import datetime
import xml.etree.ElementTree as ET

import pytest

import server.handlers as handlers
from db.contacts import address_line
from export.cii_invoice import build_cii
from export.einvoice_model import build_einvoice, einvoice_gaps, gap_texts
from export.pdf_document import letterhead
from export.xrechnung_invoice import XRechnungGenerator
from server.pages_contacts import PageContactEdit, PageContacts
from server.pages_invoice import PageInvoice, outdated_parts
from server.pages_quote import PageQuote
from tests.document_helpers import table_rows
from tests.dom_helpers import Dom, data_block
from tests.invoice_world import build_world, columns, edit_contact, finance, force_status, protocol, run_sql, save
from tests.shortcuts import einvoice_addresses
from tests.test_document_mask_saved import document, run_page
from tests.test_mixed_tax_mask import KINDS, NO_NODE, page_of

FIRM = dict(contact_type='customer', entity_type='company', company_name='Muster Handel GmbH', street='Firmenweg 1', postal_code='10115', city='Berlin', tax_id='DE123456789')
PERSON = dict(contact_type='customer', entity_type='person', title='Dr.', first_name='Erika', last_name='Beispiel', address_line1='Hinterhaus', street='Privatstr. 9',
              postal_code='20095', city='Hamburg')
NOWHERE = dict(address_line1='', street='', postal_code='', city='')
TO_THE_FIRM = ['Muster Handel GmbH', 'z. Hd. Dr. Erika Beispiel', 'Firmenweg 1', '10115 Berlin']
AT_HOME = ['Hinterhaus', 'Privatstr. 9', '20095 Hamburg']


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *args, **kwargs: tmp_db)
    return build_world(tmp_db)


def add(world, firm=None, **person):
    """Die Person als Kundin, mit ``firm`` (Angaben, die von ``FIRM`` abweichen) verknüpft; ``None``: ohne Verknüpfung."""
    if firm is not None:
        person['company_contact_id'] = world.db.insert_contact(**{**FIRM, **firm})
    return world.db.insert_contact(**{**PERSON, **person})


def printed(world, doc_id):
    """Die Zeilen der Anschrift im PDF. Unter den Namen nennt die E-Rechnung dieselben."""
    row = world.db.get_invoice_by_id(doc_id)
    lines = letterhead(world.db, row).address_lines
    if world.db.get_document(doc_id, 'invoice'):                                              # ein Angebot hat keine E-Rechnung
        assert einvoice_addresses(world.db, doc_id)[0] == lines[2 if row[15] and row[14] not in ('', row[15]) else 1:]
    return lines


def shown(world, kind, customer, doc_id=None):
    """Die Anschrift, wie die Maske sie zu diesem Kunden zeigt."""
    return data_block(Dom(page_of(kind, world, doc_id)), 'customersData')[str(customer)]['address'].split('\n')


CASES = {
    'beide mit Anschrift': (dict(), dict(), TO_THE_FIRM),
    'Person ohne Anschrift': (dict(), NOWHERE, TO_THE_FIRM),
    'Zusatzzeile der Firma': (dict(address_line1='Gebäude 5'), dict(), [*TO_THE_FIRM[:2], 'Gebäude 5', *TO_THE_FIRM[2:]]),
    'z. Hd. von Hand': (dict(address_line1='z.Hd. Max Muster'), dict(), TO_THE_FIRM),
    'Abteilung und z. Hd. von Hand': (dict(address_line1='Abt. Einkauf, z.Hd. Max Muster'), dict(), [*TO_THE_FIRM[:2], 'Abt. Einkauf', *TO_THE_FIRM[2:]]),
    'Firma im Ausland': (dict(postal_code='1010', city='Wien', country='AT'), dict(), [*TO_THE_FIRM[:3], '1010 Wien', 'AT']),
    'Person im Ausland': (dict(), dict(country='AT'), TO_THE_FIRM),
    'Firma ohne Anschrift': (dict(street=' ', postal_code='', city='', country='AT', address_line1='Gebäude 5'), dict(), [*TO_THE_FIRM[:2], *AT_HOME]),
    'Firma nur mit Ort': (dict(street='', postal_code=''), dict(), [*TO_THE_FIRM[:2], 'Berlin']),
    'Firma als Text': (None, dict(company_name_free='Freie Firma'), ['Freie Firma', 'z. Hd. Dr. Erika Beispiel', *AT_HOME]),
    'Firma als Text, z. Hd. von Hand': (None, dict(company_name_free='Freie Firma', address_line1='z. Hd. Erika Beispiel'), ['Freie Firma', 'z. Hd. Dr. Erika Beispiel', *AT_HOME[1:]]),
    'nur ein Anzeigename': (dict(), dict(title='', first_name='', last_name='', display_name='Empfang'), [TO_THE_FIRM[0], 'z. Hd. Empfang', *TO_THE_FIRM[2:]]),
    'Anzeigename von Hand': (dict(), dict(display_name='Muster Handel – Erika'), TO_THE_FIRM),
    'Firma heißt wie die Person': (dict(company_name='Erika Beispiel'), dict(), ['Erika Beispiel', *TO_THE_FIRM[2:]]),
    'Firma ohne Namen': (dict(company_name='', display_name='Nur Anzeige'), dict(), ['Dr. Erika Beispiel', *AT_HOME]),
    'ohne Firma': (None, dict(address_line1='z.Hd. Max Muster'), ['Dr. Erika Beispiel', 'z.Hd. Max Muster', *AT_HOME[1:]]),
}


# ── Entwurf: Vorschau, Momentaufnahme, Dokument ──────────────────────────────

@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('firm, person, lines', CASES.values(), ids=CASES)
def test_the_document_goes_to_the_firm_at_its_address(world, kind, firm, person, lines):
    customer = add(world, firm, **person)

    doc_id = document(world, kind, customerId=customer)

    assert printed(world, doc_id) == shown(world, kind, customer) == lines
    assert outdated_parts(world.db.get_document(doc_id, kind), world.db.fetch_contacts('own'), world.db.fetch_contacts('customer'), world.db.fetch_accounts()) == []


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('extra', ['z.Hd. Max Muster', 'Gebäude 5', ''])
def test_a_document_to_the_firm_itself_prints_its_additional_line_as_typed(world, kind, extra):
    customer = world.db.insert_contact(**{**FIRM, 'address_line1': extra, 'display_name': 'Muster (Berlin)'})       # der Anzeigename ist keine Person
    doc_id = document(world, kind, customerId=customer)
    assert printed(world, doc_id) == shown(world, kind, customer) == [TO_THE_FIRM[0], *filter(None, [extra]), *TO_THE_FIRM[2:]]
    run_sql(world.db, "UPDATE ContactAddresses SET Street = 'Firmenweg 1a' WHERE ContactID = ?", customer)
    run_sql(world.db, 'UPDATE Invoices SET BuyerAddressLine = NULL WHERE ID = ?', doc_id)
    assert printed(world, doc_id) == [TO_THE_FIRM[0], *filter(None, [extra]), *TO_THE_FIRM[2:]]                   # auch einem von früher nimmt eine berichtigte Straße die Zeile nicht


@NO_NODE
@pytest.mark.parametrize('kind', KINDS)
def test_the_mask_shows_the_address_of_the_chosen_customer(world, tmp_path, kind):
    customer = add(world, dict(address_line1='Gebäude 5', buyer_route_id='991-ABCDE-12'), customer_number='K-7')
    out = run_page(tmp_path, page_of(kind, world, document(world, kind)), kind, f"""
        $('customer_select').value = '{customer}'; updateCustomerAddress();
        emit('address', $('customer_address_display').textContent); emit('number', $('customer_number').value);
        emit('route', $('buyer_route_id') ? [$('buyer_route_id').value, $('buyer_route_id').readOnly] : null);
        $('customer_select').value = ''; updateCustomerAddress(); emit('none', $('customer_address_display').textContent);""")

    assert out['address'].split('\n') == [*TO_THE_FIRM[:2], 'Gebäude 5', *TO_THE_FIRM[2:]]
    assert (out['number'], out['none']) == ('K-7', '')
    assert out['route'] == (['991-ABCDE-12', True] if kind == 'invoice' else None)               # die Leitweg-ID ist die der Firma


@pytest.mark.parametrize('typed, left', [
    ('z.Hd. Max', ''), ('z. Hd. Max', ''), ('Z.HD. MAX', ''), ('z.Hd.: Max', ''), ('z.H. Frau Muster', ''), ('z. H. Max', ''), ('z.Hdn. Max', ''), ('zHd Max', ''), ('z Hd. Max', ''), ('zhd. max', ''), ('Zhd. Max', ''), ('Z Hd. Max', ''), ('zH Max', ''), ('z. Händen Max', ''), ('z. Hden Max', ''), ('zu Hden. Max', ''),
    ('Zu-Händen Max', ''),
    ('zu Händen Max', ''), ('zu Ha\u0308nden von Max', ''), ('zu Haenden Max', ''), ('zuhanden Max', ''), ('zu Hd. Max', ''), ('z.Hd. Max Muster, Geschäftsführer', ''),
    ('Abt. Einkauf · z.Hd. Max', 'Abt. Einkauf'), ('Gebäude 5 (z. Hd. Max)', 'Gebäude 5'), ('Etage 3 / z.Hd. Max', 'Etage 3'), ('c/o Bau AG - zu Händen Max', 'c/o Bau AG'),
    *((line, line) for line in ('Gebäude 5', 'c/o Bau AG', 'Kreis Zürich, ZH', 'ZH-West', 'Gasthaus z. Hirschen', 'Haus Franz.Hd', 'Platz H', 'zu Hause', 'Zhdanow-Bau', 'c/o ZHD GmbH', 'c/o Z. H. Schmidt', 'Z.H. Müller Haus', 'ZH Nord'))])
def test_a_line_typed_by_hand_does_not_name_a_second_person(world, typed, left):
    """Das „z. Hd.“ in der Zusatzzeile der Firma nennt jemand anderen, was dahinter steht, gehört zu ihm. Was davor steht, bleibt."""
    customer = world.db.get_contact_by_id(add(world, dict(address_line1=typed)))
    assert address_line(customer, *TO_THE_FIRM[1:3], '10115', 'Berlin') == left


def test_the_contact_of_the_person_keeps_its_own_details(world):
    """Was der Beleg von der Firma nimmt, steht nicht im Kontakt der Person: Sonst schriebe das nächste Speichern es dorthin."""
    customer = add(world, dict(email='firma@example.com', country='AT', address_line1='Gebäude 5'))
    fields = {field.get('name'): field.get('value') for field in Dom(PageContactEdit(world.db, customer)).all('input')}
    assert [fields[name] for name in ('address_line1', 'street', 'postal_code', 'city', 'email')] == ['Hinterhaus', 'Privatstr. 9', '20095', 'Hamburg', '']


def test_the_contact_form_says_where_documents_go(world):
    person, firm = PageContactEdit(world.db, add(world, dict())), PageContactEdit(world.db, world.cust)
    for hint, said, unsaid in (('Belege gehen dann an die Firma', person, firm), ('Ist eine Person dieser Firma der Kunde, tritt sie an die Stelle', firm, person)):
        assert hint in said and hint not in unsaid
    assert 'Belege gehen dann an die Firma' in PageContacts(world.db, new_entity_type='person')


# ── Belege, die schon da sind ────────────────────────────────────────────────

# Ein Beleg von früher: an die Firma mit der Anschrift der Person bzw. ohne sie zu nennen; seine Zusatzzeile trägt er nicht (NULL)
BEFORE = "UPDATE Invoices SET BuyerName = BuyerCompany, BuyerStreet = 'Privatstr. 9', BuyerPostalCode = '20095', BuyerCity = 'Hamburg', BuyerAddressLine = NULL WHERE ID = ?"
UNNAMED = 'UPDATE Invoices SET BuyerName = BuyerCompany, BuyerAddressLine = NULL WHERE ID = ?'
OLD_LINES = ['Muster Handel GmbH', *AT_HOME]


def test_a_sent_invoice_keeps_its_address_until_the_user_takes_the_new_one(world):
    customer = add(world, dict(address_line1='Gebäude 5'))
    invoice = document(world, customerId=customer)
    run_sql(world.db, BEFORE, invoice)
    force_status(world.db, invoice, 'sent')
    before = columns(world.db, invoice), finance(world.db, invoice)

    page = PageInvoice(world.db, {}, invoice)

    assert printed(world, invoice) == OLD_LINES                                                # auch die Zusatzzeile: Sie gehört zu dieser Anschrift
    assert ', '.join(OLD_LINES) + ' &rarr; Muster Handel GmbH, z. Hd. Dr. Erika Beispiel, Gebäude 5, Firmenweg 1, 10115 Berlin' in page
    assert 'Die Zusatzzeile kommt aus dem Kontakt' in page                                     # der Beleg ist von früher; das Angebot steht daneben
    assert (columns(world.db, invoice), finance(world.db, invoice)) == before                  # das Ansehen ändert nichts

    assert save({'invoiceId': invoice, 'refreshAddress': True, 'documentVersion': 1})['success'] is True

    assert printed(world, invoice) == [*TO_THE_FIRM[:2], 'Gebäude 5', *TO_THE_FIRM[2:]]
    assert finance(world.db, invoice) == before[1]
    page = PageInvoice(world.db, {}, invoice)
    assert 'white-space: pre-line;">' + '\n'.join([*TO_THE_FIRM[:2], 'Gebäude 5', *TO_THE_FIRM[2:]]) + '</div>' in page and 'id="refresh_address"' not in page
    changed = {row['Field']: (row['OldValue'], row['NewValue']) for row in protocol(world.db, invoice, 'correct')}
    assert changed['BuyerAddressLine'] == ('Hinterhaus', 'Gebäude 5')                          # verglichen wird mit der Zeile, die sie druckte


@pytest.mark.parametrize('kind', KINDS)
def test_a_draft_says_that_its_address_is_not_saved_yet(world, kind):
    customer = add(world, dict())
    doc_id = document(world, kind, customerId=customer)
    run_sql(world.db, BEFORE, doc_id)
    assert 'Noch nicht gespeichert: Angaben des Kunden.' in page_of(kind, world, doc_id)


def test_the_credit_note_carries_the_address_of_its_invoice(world):
    customer = add(world, dict(address_line1='Gebäude 5'))
    today, before = (document(world, customerId=customer, number=number) for number in ('26R201', '26R202'))
    run_sql(world.db, BEFORE, before)
    for invoice in (today, before):
        force_status(world.db, invoice, 'sent')
        storno = world.db.cancel_invoice(invoice, '2026-07-01', today=datetime.date(2026, 7, 2))
        assert printed(world, storno.storno_id) == printed(world, invoice)
    assert printed(world, before) == OLD_LINES


def test_the_invoice_from_a_quote_goes_to_the_same_address_with_the_route_id_of_the_firm(world):
    customer = add(world, dict(buyer_route_id='991-ABCDE-12'))
    quote = document(world, 'quote', customerId=customer)
    invoice = world.db.convert_quote_to_invoice(quote)
    assert printed(world, invoice) == printed(world, quote) == TO_THE_FIRM
    assert columns(world.db, invoice)['BuyerRouteID'] == '991-ABCDE-12'


def test_an_older_document_at_the_address_of_the_firm_keeps_the_line_of_the_person(world):
    """Bei der Person steht die Anschrift der Firma und „z.Hd.“ von Hand: Die versendete Rechnung zeigt es, und ihre berichtigte Fassung und ihre Stornorechnung ebenso."""
    customer = add(world, dict(address_line1='Gebäude 5'), address_line1='z.Hd. Erika Beispiel', **{key: FIRM[key] for key in ('street', 'postal_code', 'city')})
    invoice = document(world, customerId=customer)
    assert printed(world, invoice) == [*TO_THE_FIRM[:2], 'Gebäude 5', *TO_THE_FIRM[2:]]
    run_sql(world.db, UNNAMED, invoice)
    assert printed(world, invoice) == ['Muster Handel GmbH', 'z.Hd. Erika Beispiel', *TO_THE_FIRM[2:]]


def test_an_older_document_never_names_another_person_of_the_firm(world):
    """Die Anschrift der Person ist inzwischen geleert, bei der Firma steht „z.Hd. Max Muster“: Die Rechnung an Erika Beispiel nennt ihn nicht."""
    customer = add(world, dict(address_line1='z.Hd. Max Muster'), address_line1='z.Hd. Erika Beispiel', **{key: FIRM[key] for key in ('street', 'postal_code', 'city')})
    invoice = document(world, customerId=customer)
    run_sql(world.db, UNNAMED, invoice)
    move(world, customer)
    assert printed(world, invoice) == ['Muster Handel GmbH', *TO_THE_FIRM[2:]]


def test_an_older_document_keeps_the_line_when_the_person_corrects_the_street(world):
    customer = add(world, IN_FIVE)
    invoice = document(world, customerId=customer)
    run_sql(world.db, BEFORE, invoice)
    move(world, customer, AddressLine1='Hinterhaus', Street='Privatstraße 9', PostalCode='20095', City='Hamburg')
    assert printed(world, invoice) == OLD_LINES


def move(world, contact, **address):
    values = {'AddressLine1': '', 'Street': '', 'PostalCode': '', 'City': '', **address}
    run_sql(world.db, 'UPDATE ContactAddresses SET AddressLine1 = ?, Street = ?, PostalCode = ?, City = ? WHERE ContactID = ?', *values.values(), contact)


def link(world, person, firm, text=None):
    run_sql(world.db, 'UPDATE PersonDetails SET CompanyContactID = ?, CompanyName_Free = ? WHERE ContactID = ?', firm, text, person)


TOWER = dict(AddressLine1='Turm B', Street='Am Turm 2', PostalCode='80331', City='München')
IN_FIVE = dict(address_line1='Gebäude 5')
CHANGES = {
    'Firma bekommt eine Anschrift': (NOWHERE, lambda world, person, firm: move(world, firm, **TOWER), AT_HOME),
    'Firma verliert ihre Anschrift': (IN_FIVE, lambda world, person, firm: move(world, firm), TO_THE_FIRM[2:]),
    'Firma zieht um': (IN_FIVE, lambda world, person, firm: move(world, firm, **TOWER), TO_THE_FIRM[2:]),
    'Firma heißt anders': (IN_FIVE, lambda world, person, firm: run_sql(world.db, "UPDATE CompanyDetails SET CompanyName = 'Muster Handel AG' WHERE ContactID = ?", firm),
                           ['Gebäude 5', *TO_THE_FIRM[2:]]),
    'Person zieht um': (IN_FIVE, lambda world, person, firm: move(world, person, **TOWER), ['Gebäude 5', *TO_THE_FIRM[2:]]),
    'Person wechselt die Firma': (IN_FIVE, lambda world, person, firm: link(world, person, elsewhere(world)), TO_THE_FIRM[2:]),
    'Person wechselt die Firma, Anschrift der Person': (NOWHERE, lambda world, person, firm: link(world, person, elsewhere(world)), AT_HOME),
    'Firma nur noch als Text': (IN_FIVE, lambda world, person, firm: link(world, person, None, 'Muster Handel GmbH'), TO_THE_FIRM[2:]),
    'keine Firma mehr': (IN_FIVE, lambda world, person, firm: link(world, person, None), TO_THE_FIRM[2:]),
}


def elsewhere(world):
    return world.db.insert_contact(**{**FIRM, 'company_name': 'Neue Stelle AG', 'street': 'Am Turm 2', 'postal_code': '80331', 'city': 'München', 'address_line1': 'Turm B',
                                      'email': 'neu@example.com'})


@pytest.mark.parametrize('firm, change, lines', CHANGES.values(), ids=CHANGES)
def test_a_change_before_the_update_never_puts_a_line_under_the_address_of_someone_else(world, firm, change, lines):
    """Ein Beleg von früher trägt seine Zusatzzeile nicht. Passt die, die heute im Kontakt steht, nicht zu seiner Anschrift, fehlt sie – sie wird nie gemischt. Ein Beleg, der sie
    trägt, bleibt, wie er ist."""
    customer = add(world, firm)
    invoice, today = document(world, customerId=customer), document(world, customerId=customer, number='26R201')
    run_sql(world.db, 'UPDATE Invoices SET BuyerAddressLine = NULL WHERE ID = ?', invoice)
    before = printed(world, today)

    change(world, customer, world.db.get_contact_by_id(customer)['CompanyContactID'])

    assert printed(world, invoice) == [*TO_THE_FIRM[:2], *lines] and printed(world, today) == before


MOVED = dict(address_line1='Turm B', street='Am Turm 2', postal_code='80331', city='München')
EDITS = {
    'Firma: Zusatzzeile': ('firm', dict(address_line1='Gebäude 6')), 'Firma zieht um': ('firm', MOVED), 'Firma verliert ihre Anschrift': ('firm', NOWHERE),
    'Firma heißt anders': ('firm', dict(company_name='Muster Handel AG')), 'Firma ohne Namen': ('firm', dict(company_name='', display_name='Nur Anzeige')),
    'Person: Zusatzzeile': ('person', dict(address_line1='Vorderhaus')), 'Person zieht um': ('person', MOVED), 'Person heißt anders': ('person', dict(last_name='Neu')),
    'Person wechselt die Firma': ('person', dict(company_contact_id=elsewhere)), 'Firma nur noch als Text': ('person', dict(company_contact_id=None, company_name_free='Muster Handel GmbH')),
    'keine Firma mehr': ('person', dict(company_contact_id=None)),
}


@pytest.mark.parametrize('who, change', EDITS.values(), ids=EDITS)
@pytest.mark.parametrize('contact_type', ['customer', 'own'])
def test_no_change_in_the_form_changes_a_document(world, contact_type, who, change):
    """Auch keinen von früher: Er hält seine Zusatzzeile fest, bevor der Kontakt sich ändert – der Person wie der Firma, zu der sie gehört, als Kunde wie als Absender."""
    party = 'customerId' if contact_type == 'customer' else 'ownCompanyId'
    person = add(world, dict(address_line1='Gebäude 5', contact_type=contact_type), contact_type=contact_type)
    documents = [document(world, kind, number=f'26X{number}', **{party: person}) for number, kind in enumerate([*KINDS, *KINDS, 'invoice'], 201)]
    for doc_id in documents[2:]:
        run_sql(world.db, 'UPDATE Invoices SET SellerAddressLine = NULL, BuyerAddressLine = NULL WHERE ID = ?', doc_id)
    side = 'Buyer' if contact_type == 'customer' else 'Seller'                                  # der letzte trägt noch die Anschrift der Person
    run_sql(world.db, f"UPDATE Invoices SET {side}Street = 'Privatstr. 9', {side}PostalCode = '20095', {side}City = 'Hamburg' WHERE ID = ?", documents[-1])

    def heads():
        return [(head.address_lines, head.footer[0]) for head in (letterhead(world.db, world.db.get_invoice_by_id(doc_id)) for doc_id in documents)]

    before = heads()
    assert [('Gebäude 5' in str(head), 'Hinterhaus' in str(head)) for head in before] == [(True, False)] * 4 + [(False, True)]

    edit_contact(world.db, person if who == 'person' else world.db.get_contact_by_id(person)['CompanyContactID'],
                 **{key: value(world) if callable(value) else value for key, value in change.items()})

    assert heads() == before


def test_a_change_of_the_firm_keeps_the_line_of_each_of_its_persons(world):
    """Die Firma hat noch keine Anschrift, darum gelten die ihrer Personen: Jeder Beleg hält die Zeile seiner Person fest, nicht die einer anderen."""
    firm = world.db.insert_contact(**{**FIRM, **NOWHERE})
    lines = {number: (kind, line) for number, (kind, line) in enumerate([('customer', 'Hinterhaus'), ('customer', 'Vorderhaus'), ('own', 'Seitenflügel')], 201)}
    documents = {}
    for number, (kind, line) in lines.items():
        person = world.db.insert_contact(**{**PERSON, 'contact_type': kind, 'address_line1': line, 'company_contact_id': firm})
        documents[number] = document(world, number=f'26R{number}', **{'customerId' if kind == 'customer' else 'ownCompanyId': person})
        run_sql(world.db, 'UPDATE Invoices SET SellerAddressLine = NULL, BuyerAddressLine = NULL WHERE ID = ?', documents[number])

    edit_contact(world.db, firm, **MOVED)

    kept = {number: columns(world.db, doc_id) for number, doc_id in documents.items()}
    assert {number: row['BuyerAddressLine' if lines[number][0] == 'customer' else 'SellerAddressLine'] for number, row in kept.items()} == {number: line for number, (_, line) in lines.items()}
    assert [kept[201]['SellerAddressLine'], kept[203]['BuyerAddressLine']] == [None, None]     # die andere Seite gehört nicht zu dieser Firma


@pytest.mark.parametrize('typed, lines', [('Hinterhaus', AT_HOME), ('z.Hd. Erika Beispiel', AT_HOME[1:])])
def test_a_firm_typed_as_text_and_linked_later_leaves_the_document_alone(world, typed, lines):
    customer = add(world, company_name_free='Muster Handel GmbH', address_line1=typed)
    invoice = document(world, customerId=customer)
    assert printed(world, invoice) == [*TO_THE_FIRM[:2], *lines]
    run_sql(world.db, 'UPDATE Invoices SET BuyerAddressLine = NULL WHERE ID = ?', invoice)         # ein Beleg von früher
    link(world, customer, world.db.insert_contact(**{**FIRM, **IN_FIVE}))
    assert printed(world, invoice) == [*TO_THE_FIRM[:2], *lines]


# ── E-Rechnung ───────────────────────────────────────────────────────────────

NS = {'ram': 'urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100', 'cac': 'urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2',
      'cbc': 'urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2'}


def buyer_elements(world, invoice):
    """``(Name, Person, Straße, Ort, E-Mail)`` des Käufers, wie CII und UBL sie nennen, dazu die Leitweg-ID und das Modell."""
    model = build_einvoice(world.db, world.db.get_invoice_by_id(invoice), world.db.get_invoice_items(invoice))
    cii = ET.fromstring(build_cii(model)).find('.//ram:BuyerTradeParty', NS)
    ubl = ET.fromstring(XRechnungGenerator().generate_from_model(model)).find('cac:AccountingCustomerParty/cac:Party', NS)
    found = [[party.findtext(path, None, NS) for path in paths] for party, paths in (
        (cii, ('ram:Name', 'ram:DefinedTradeContact/ram:PersonName', 'ram:PostalTradeAddress/ram:LineOne', 'ram:PostalTradeAddress/ram:CityName', 'ram:URIUniversalCommunication/ram:URIID')),
        (ubl, ('cac:PartyLegalEntity/cbc:RegistrationName', 'cac:Contact/cbc:Name', 'cac:PostalAddress/cbc:StreetName', 'cac:PostalAddress/cbc:CityName', 'cbc:EndpointID')))]
    assert found[0] == found[1]
    contact = [*cii.findall('ram:DefinedTradeContact/*', NS), *ubl.findall('cac:Contact/*', NS)]
    assert len(contact) == (2 if found[0][1] else 0)                                          # vom Käufer nur der Name, die Adresse der E-Mail steht an ihrer eigenen Stelle
    return found[0], model


@pytest.mark.parametrize('own_email, email', [('erika@example.com', 'erika@example.com'), ('', 'firma@example.com'), (' ', 'firma@example.com')])
def test_the_einvoice_names_the_firm_and_the_person(world, own_email, email):
    customer = add(world, dict(email='firma@example.com', buyer_route_id='991-ABCDE-12'), email=own_email)
    buyer, model = buyer_elements(world, document(world, customerId=customer, buyerReference='991-ABCDE-12'))
    assert buyer == ['Muster Handel GmbH', 'Dr. Erika Beispiel', 'Firmenweg 1', 'Berlin', email]
    assert model.buyer.vat_id == 'DE123456789' and not [gap for gap in gap_texts(einvoice_gaps(model)) if 'Kunden' in gap]


def test_the_einvoice_never_carries_the_email_of_another_firm(world):
    """Die E-Mail steht nur im Kontakt. Die der Firma gilt für Belege, die an sie gehen und die Person nennen – nicht für frühere und nicht nach einem Wechsel."""
    customer = add(world, dict(email='firma@example.com'))
    today, before = (document(world, customerId=customer, number=number) for number in ('26R201', '26R202'))
    run_sql(world.db, 'UPDATE Invoices SET BuyerName = BuyerCompany WHERE ID = ?', before)
    assert [buyer_elements(world, invoice)[0][-1] for invoice in (today, before)] == ['firma@example.com', None]
    link(world, customer, elsewhere(world))
    assert buyer_elements(world, today)[0][-1] is None


@pytest.mark.parametrize('customer', [
    lambda world: world.cust,                                                                 # eine Firma
    lambda world: add(world, email='info@example.com'),                                       # eine Person ohne Firma
    lambda world: world.db.insert_contact(**{**FIRM, 'address_line1': 'z.Hd. Max Muster'})], ids=['Firma', 'Person ohne Firma', 'z. Hd. von Hand'])
def test_without_a_person_of_a_firm_the_einvoice_names_no_contact(world, customer):
    assert buyer_elements(world, document(world, customerId=customer(world)))[0][1] is None


def test_an_older_document_with_two_names_stays_as_it_is(world):
    """Name und Firma können aus einem Import oder von früher verschieden sein: Gedruckt werden beide, wie sie dastehen, und die E-Rechnung macht daraus keine Kontaktperson."""
    invoice = document(world)
    run_sql(world.db, "UPDATE Invoices SET BuyerName = 'Max Muster' WHERE ID = ?", invoice)
    assert printed(world, invoice)[:2] == ['Malermeister Pinsel', 'Max Muster']
    assert buyer_elements(world, invoice)[0][1] is None


# ── Listen ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('kind, page', [('invoice', PageInvoice), ('quote', PageQuote)], ids=KINDS)
def test_the_list_names_the_firm_and_finds_both(world, kind, page):
    document(world, kind, customerId=add(world, dict()), number='26X001')
    document(world, kind, number='26X002')

    def numbers(search):
        return sorted(row[0] for row in table_rows(page(world.db, filters={'search': search})) if row and row[0].startswith('26X'))

    html = page(world.db, filters={})
    assert {row[0]: row[2] for row in table_rows(html) if row and row[0].startswith('26X')} == {'26X001': 'Muster Handel GmbH', '26X002': 'Malermeister Pinsel'}
    assert [cell['title'] for cell in Dom(html).all('td') if 'docName' in cell.get('class', '') and 'Muster' in cell['title']] == ['Muster Handel GmbH, z. Hd. Dr. Erika Beispiel']
    assert (numbers('muster handel'), numbers('erika'), numbers('26x'), numbers('niemand')) == (['26X001'], ['26X001'], ['26X001', '26X002'], [])


# ── Absender ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('kind', KINDS)
def test_a_sender_of_a_firm_writes_under_the_address_of_the_firm(world, kind):
    """Auch die eigene Firma lässt sich als Person mit Firma führen. Ein Beleg mit der Anschrift der Person behält sie samt ihrer Zusatzzeile."""
    own = add(world, dict(contact_type='own', address_line1='Gebäude 5'), contact_type='own')
    doc_id = document(world, kind, ownCompanyId=own)

    head = letterhead(world.db, world.db.get_invoice_by_id(doc_id))
    data = data_block(Dom(page_of(kind, world, doc_id)), 'ownCompaniesData')[str(own)]

    assert head.footer[0] == ['Muster Handel GmbH', 'Gebäude 5', 'Firmenweg 1', '10115 Berlin']
    assert head.sender_line == 'Muster Handel GmbH · Firmenweg 1 · 10115 Berlin'
    assert [data[key] for key in ('company', 'street', 'postal', 'city')] == ['Muster Handel GmbH', 'Firmenweg 1', '10115', 'Berlin'] and data.get('address_line1', 'Gebäude 5') == 'Gebäude 5'
    assert outdated_parts(world.db.get_document(doc_id, kind), world.db.fetch_contacts('own'), world.db.fetch_contacts('customer'), world.db.fetch_accounts()) == []

    run_sql(world.db, "UPDATE Invoices SET SellerStreet = 'Privatstr. 9', SellerPostalCode = '20095', SellerCity = 'Hamburg', SellerAddressLine = NULL WHERE ID = ?", doc_id)
    assert letterhead(world.db, world.db.get_invoice_by_id(doc_id)).footer[0] == OLD_LINES
    assert 'Noch nicht gespeichert: Angaben der eigenen Firma.' in page_of(kind, world, doc_id)
