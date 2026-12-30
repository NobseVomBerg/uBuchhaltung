# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Zusatzzeile einer Anschrift („z.Hd. …“, „Gebäude B“) auf Rechnung und Angebot.

- Kundenanschrift: Zusatzzeile MUSS erscheinen (on-screen Vorschau).
- Eigene Anschrift: Absenderzeile OHNE Zusatzzeile, Footer MIT Zusatzzeile.
- Beides gilt auch im PDF von Rechnung und Angebot. Die E-Rechnung nennt dieselben Zeilen (BT-51, BT-36).
- Der Beleg trägt beide Zeilen, wie sie beim Speichern in den Kontakten stehen. Wer dort für die nächste Rechnung jemand anderen einträgt, ändert keinen Beleg, den es
  schon gibt – weder die berichtigte Fassung einer Rechnung noch ihre Stornorechnung. Ein Entwurf sagt, dass er noch die alte trägt.
- Ein Beleg ohne eigene Zeilen (aus einem Import oder von früher: NULL) druckt die seiner Kontakte. Bevor sich ein Kontakt ändert, hält er sie fest.
"""
import datetime
import html
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import server.handlers as handlers
from db.contacts import ContactRefused
from export.einvoice_model import build_einvoice
from export.invoice_files import DOCUMENT_REMOVED
from export.pdf_document import letterhead
from server.pages_invoice import PageInvoice
from server.pages_quote import PageQuote
from tests.document_helpers import add_contacts, add_document
from tests.dom_helpers import Dom, data_block, inlined
from tests.invoice_world import (build_world, columns, edit_contact, force_status, make_invoice, make_payload, protocol, run_sql, save, save_open, set_invoice_status,
                                 snapshot)
from tests.shortcuts import einvoice_address, einvoice_addresses, generate_cii, generate_xrechnung
from tests.single_rate_helpers import embedded_xml
from tests.test_document_mask_saved import document
from tests.test_invoice_correction import pdf_text
from tests.test_mixed_tax_mask import KINDS, page_of
from tests.test_outdated_documents import filed, store

ZUSATZ_KUNDE = 'z.Hd. Frau Beispiel'
ZUSATZ_EIGEN = 'Gebäude B, 2. OG'


def _seed_contacts(db):
    db.insert_contact(contact_type='own', entity_type='company',
                      display_name='Meine Firma', company_name='Meine Firma GmbH',
                      address_line1=ZUSATZ_EIGEN, street='Hauptstr. 1',
                      postal_code='10115', city='Berlin')
    return db.insert_contact(contact_type='customer', entity_type='company',
                             display_name='Kunde AG', company_name='Kunde AG',
                             address_line1=ZUSATZ_KUNDE, street='Kundenweg 5',
                             postal_code='20095', city='Hamburg')


@pytest.mark.parametrize('page', [PageInvoice, PageQuote])
def test_customer_zusatzzeile_in_preview(db_with_coa, page):
    customer = _seed_contacts(db_with_coa)
    assert data_block(Dom(page(db_with_coa)), 'customersData')[str(customer)]['address'].split('\n') == ['Kunde AG', ZUSATZ_KUNDE, 'Kundenweg 5', '20095 Hamburg']


def test_invoice_own_footer_includes_sender_excludes(db_with_coa):
    _seed_contacts(db_with_coa)
    html = inlined(PageInvoice(db_with_coa, filters={}, invoice_id=None))
    # Footer (eigene Anschrift) nimmt die Zusatzzeile auf ...
    assert 'company.address_line1' in html
    assert "if (company.address_line1) addressLines.push(company.address_line1)" in html
    # ... die Absenderzeile dagegen nicht (Reihenfolge displayName -> street).
    assert "senderLine.textContent = displayName + ' · ' + company.street" in html


def test_quote_sender_line_excludes_zusatzzeile(db_with_coa):
    _seed_contacts(db_with_coa)
    assert "sender.textContent = dn + ' · ' + c.street" in inlined(PageQuote(db_with_coa))


@pytest.mark.parametrize('document_type', ['invoice', 'quote'])
@pytest.mark.parametrize('own_extra, customer_extra', [(ZUSATZ_EIGEN, ZUSATZ_KUNDE), (ZUSATZ_EIGEN, None), (None, ZUSATZ_KUNDE), (None, None)])
def test_the_pdf_letterhead_places_both_additional_lines(tmp_db, document_type, own_extra, customer_extra):
    """Empfänger: Zusatzzeile zwischen Name und Straße; Fuß: zwischen Firmenname und Straße; Absenderzeile: nie."""
    own, customer = add_contacts(tmp_db)
    conn = tmp_db._get_connection()
    conn.executemany('UPDATE ContactAddresses SET AddressLine1 = ? WHERE ContactID = ?', [(own_extra, own), (customer_extra, customer)])
    conn.commit()
    conn.close()
    document = tmp_db.get_invoice_by_id(add_document(tmp_db, '26X001', document_type, own_id=own, customer_id=customer))

    head = letterhead(tmp_db, document)

    assert head.footer[0] == ['Eigene Firma GmbH', *filter(None, [own_extra]), 'Hauptstr. 1', '10115 Berlin']
    lines = head.address_lines
    assert (ZUSATZ_KUNDE in lines) == (customer_extra is not None)
    if customer_extra:
        assert lines.index(ZUSATZ_KUNDE) == lines.index('Kundenweg 5') - 1
    assert head.sender_line == 'Eigene Firma GmbH · Hauptstr. 1 · 10115 Berlin'


# ── Der Beleg trägt seine Zeilen ─────────────────────────────────────────────

MAX, MORITZ = 'z.Hd. Max Muster', 'z.Hd. Moritz Beispiel'
HINT = 'Noch nicht gespeichert: Angaben der eigenen Firma, Angaben des Kunden.'
STOCK = pytest.mark.parametrize('stock', [False, True], ids=['gespeichert', 'älter'])


@pytest.fixture
def world(tmp_db, monkeypatch):
    monkeypatch.setattr(handlers, 'Database', lambda *args, **kwargs: tmp_db)
    world = build_world(tmp_db)
    change(world, MAX, 'Gebäude B')
    return world


def change(world, customer_line, own_line):
    """In den Formularen des Kunden und der eigenen Firma eine andere Zusatzzeile eintragen."""
    edit_contact(world.db, world.cust, address_line1=customer_line)
    edit_contact(world.db, world.own, address_line1=own_line)


def older(world, doc_id, stock=True):
    """Den Beleg hinterlassen, wie ein Import oder eine frühere Version ihn schreibt: ohne eigene Zusatzzeilen."""
    if stock:
        run_sql(world.db, 'UPDATE Invoices SET SellerAddressLine = NULL, BuyerAddressLine = NULL WHERE ID = ?', doc_id)
    return doc_id


def lines(world, doc_id):
    """Die Zusatzzeilen, die der Beleg druckt: ``(Empfänger, Absender)``. Die E-Rechnung nennt dieselben."""
    head = letterhead(world.db, world.db.get_invoice_by_id(doc_id))
    (name, *extra, street, town), (own, *own_extra, own_street, own_town) = head.address_lines, head.footer[0]
    assert (name, street, town, own, own_street, own_town) == ('Malermeister Pinsel', 'Kundenweg 5', '54321 Kundenhausen', 'Eigene Firma GmbH', 'Hauptstr. 1', '10115 Berlin')
    if world.db.get_document(doc_id, 'invoice'):                                              # ein Angebot hat keine E-Rechnung
        assert einvoice_addresses(world.db, doc_id) == ([*extra, street, town], [*own_extra, own_street, own_town])
    return ' / '.join(extra), ' / '.join(own_extra)


def stored(world, doc_id):
    row = columns(world.db, doc_id)
    return row['BuyerAddressLine'], row['SellerAddressLine']


@STOCK
@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('before, after', [((MAX, 'Gebäude B'), (MORITZ, 'Gebäude C')), ((MAX, 'Gebäude B'), ('', '')), (('', ''), (MORITZ, 'Gebäude C'))],
                         ids=['eine andere', 'keine mehr', 'erstmals eine'])
def test_a_document_keeps_its_lines_until_it_is_saved_again(world, kind, before, after, stock):
    change(world, *before)
    doc_id = older(world, store(kind, world)[f'{kind}_id'], stock)
    assert lines(world, doc_id) == before and 'Noch nicht gespeichert' not in page_of(kind, world, doc_id)
    assert stored(world, doc_id) == ((None, None) if stock else before)                       # „keine“ ist ein leerer Text, nie NULL

    change(world, *after)

    assert lines(world, doc_id) == stored(world, doc_id) == before and HINT in page_of(kind, world, doc_id)
    store(kind, world, doc_id)
    assert lines(world, doc_id) == after and 'Noch nicht gespeichert' not in page_of(kind, world, doc_id)


@STOCK
def test_a_sent_invoice_names_who_it_was_sent_to(world, stock):
    """Auf der Rechnung steht „z.Hd. Max“, für die nächste an dieselbe Firma steht im Kontakt „z.Hd. Moritz“."""
    corrected, cancelled = (older(world, document(world, number=number), stock) for number in ('26R201', '26R202'))
    for invoice in (corrected, cancelled):
        assert set_invoice_status(invoice, 'sent')[0] == 200
    change(world, MORITZ, 'Gebäude C')

    assert save_open(world, corrected, orderNumber='B-77')['success'] is True
    storno = world.db.cancel_invoice(cancelled, '2026-07-01', today=datetime.date(2026, 7, 2)).storno_id
    draft = world.db.create_replacement_draft(cancelled, today=datetime.date(2026, 7, 2)).invoice_id

    assert [lines(world, doc_id) for doc_id in (corrected, cancelled, storno, draft)] == [(MAX, 'Gebäude B')] * 4
    text = pdf_text(columns(world.db, corrected)['PDFPath'])
    assert MAX in text and MORITZ not in text and 'geändert: Bestellnummer)' in text
    assert [row['Field'] for row in protocol(world.db, corrected, 'correct')] == ['OrderNumber']
    assert HINT in PageInvoice(world.db, {}, draft) and 'Noch nicht gespeichert' not in PageInvoice(world.db, {}, corrected)


@STOCK
def test_taking_the_new_line_is_a_correction_of_the_address(world, stock):
    invoice = older(world, document(world), stock)
    assert set_invoice_status(invoice, 'sent')[0] == 200
    page = PageInvoice(world.db, {}, invoice)
    assert f'>Malermeister Pinsel\n{MAX}\nKundenweg 5\n54321 Kundenhausen</div>' in page and 'id="refresh_address"' not in page
    change(world, MORITZ, 'Gebäude C')
    page = PageInvoice(world.db, {}, invoice)
    assert f'Pinsel, {MAX}, Kundenweg 5, 54321 Kundenhausen &rarr; Malermeister Pinsel, {MORITZ}, Kundenweg 5, 54321 Kundenhausen' in page and 'id="refresh_address"' in page

    assert save_open(world, invoice, refreshAddress=True)['success'] is True

    assert lines(world, invoice) == (MORITZ, 'Gebäude B')                                     # der Absender ist gesperrt
    assert [(row['Field'], row['OldValue'], row['NewValue']) for row in protocol(world.db, invoice, 'correct')] == [('BuyerAddressLine', MAX, MORITZ)]
    page = PageInvoice(world.db, {}, invoice)
    assert '<td>Anschrift: Zusatzzeile</td>' in page and 'id="refresh_address"' not in page
    assert '(geändert: Anschrift)' in pdf_text(columns(world.db, invoice)['PDFPath'])


def test_a_line_with_markup_is_text_on_the_page(world):
    old, new = '<img src=x onerror=alert(1)>', '"><script>alert(2)</script>'
    change(world, old, old)
    invoice = document(world, status='sent')
    change(world, new, new)
    for _ in range(2):                                                                        # zuerst mit dem Angebot der neuen Anschrift, dann mit der Zeile im Protokoll
        page = PageInvoice(world.db, {}, invoice)
        assert old not in page and new not in page and html.escape(old) in page and html.escape(new) in page
        assert save_open(world, invoice, refreshAddress=True)['success'] is True


def test_saving_the_new_line_removes_the_file_of_a_draft(world):
    doc_id, paths = filed('invoice', world)
    assert 'warning' not in store('invoice', world, doc_id)
    change(world, MORITZ, 'Gebäude B')
    assert all(map(os.path.isfile, paths))
    assert store('invoice', world, doc_id)['warning'] == DOCUMENT_REMOVED and not any(map(os.path.exists, paths))


def test_the_first_save_of_an_older_draft_removes_its_file(world):
    """Welche Zeile sie zeigt, steht nirgends: Der Kontakt kann sich geändert haben, seit es sie gibt."""
    doc_id, paths = filed('invoice', world)
    older(world, doc_id)
    assert store('invoice', world, doc_id)['warning'] == DOCUMENT_REMOVED and not any(map(os.path.exists, paths))


@STOCK
@pytest.mark.parametrize('first', ['umwandeln', 'ändern'])
def test_the_invoice_from_a_quote_takes_the_lines_of_the_quote(world, first, stock):
    quote = older(world, document(world, 'quote'), stock)
    if first == 'ändern':
        change(world, MORITZ, 'Gebäude C')
    invoice = world.db.convert_quote_to_invoice(quote)
    assert lines(world, invoice) == (MAX, 'Gebäude B')
    if first == 'umwandeln':
        change(world, MORITZ, 'Gebäude C')
    assert lines(world, invoice) == lines(world, quote) == (MAX, 'Gebäude B') and HINT in PageInvoice(world.db, {}, invoice)


def test_the_page_of_a_sent_invoice_shows_the_sender_and_the_bank_it_prints(world):
    """Umzug, neue Nummern, andere Bank: Der Fuß der Maske zeigt, was auf der versendeten Rechnung steht, der eines Entwurfs die Angaben von heute."""
    edit_contact(world.db, world.own, website='alt.example.com')
    sent, draft = document(world, status='sent'), document(world, number='26R201')
    before = columns(world.db, sent)
    edit_contact(world.db, world.own, company_name='Neue Firma GmbH', address_line1='Gebäude C', street='Neuer Weg 7', postal_code='20095', city='Hamburg', phone='040 1', email='neu@example.com',
                 website='neu.example.com', tax_id='DE987654321')
    run_sql(world.db, "UPDATE Accounts SET BankName = 'Neue Bank', Number = 'DE02120300000000202051', BIC = 'NEUBDE1X' WHERE ID = ?", world.bank)

    def shown(doc_id):
        page = Dom(PageInvoice(world.db, {}, doc_id))
        own, bank = data_block(page, 'ownCompaniesData')[str(world.own)], data_block(page, 'banksData')[str(world.bank)]
        return ([own['company'], own['address_line1'], own['street'], f"{own['postal']} {own['city']}"], [own[key] for key in ('phone', 'email', 'website', 'tax_id')],
                [bank[key] for key in ('bank_name', 'iban', 'bic')])

    address, contact = letterhead(world.db, world.db.get_invoice_by_id(sent)).footer
    assert shown(sent) == (address, [line[1] for line in contact], [before[column] for column in ('BankName', 'BankIBAN', 'BankBIC')])
    assert address == ['Eigene Firma GmbH', 'Gebäude B', 'Hauptstr. 1', '10115 Berlin'] and contact[2][1] == 'alt.example.com' and before['BankName'] == 'Testbank AG'
    assert shown(draft) == (['Neue Firma GmbH', 'Gebäude C', 'Neuer Weg 7', '20095 Hamburg'], ['040 1', 'neu@example.com', 'neu.example.com', 'DE987654321'],
                            ['Neue Bank', 'DE02120300000000202051', 'NEUBDE1X'])


# ── E-Rechnung ───────────────────────────────────────────────────────────────

def address_elements(world, invoice):
    """Die Elemente der Anschriften in ihrer Reihenfolge, je ``[(Name, Text), …]``: ``[Käufer, Absender]`` der CII, dann des UBL."""
    rows = world.db.get_invoice_by_id(invoice), world.db.get_invoice_items(invoice)

    def elements(xml, address, *parties):
        root = ET.fromstring(xml)
        return [[(element.tag.rpartition('}')[2], None if len(element) else element.text) for element in root.find(f'.//{{*}}{party}//{{*}}{address}')] for party in parties]
    return (elements(generate_cii(*rows, db=world.db), 'PostalTradeAddress', 'BuyerTradeParty', 'SellerTradeParty'),
            elements(generate_xrechnung(*rows, db=world.db), 'PostalAddress', 'AccountingCustomerParty', 'AccountingSupplierParty'))


@pytest.mark.parametrize('customer_line, own_line', [(MAX, 'Gebäude B'), (MAX, ''), ('', 'Gebäude B'), ('', '')])
def test_the_einvoice_names_the_lines_where_the_schema_wants_them(world, customer_line, own_line):
    change(world, customer_line, own_line)
    cii, ubl = address_elements(world, document(world))

    def with_line(before, name, line, after):
        return [*before, *([(name, line)] if line else []), *after]                           # ohne Zeile auch kein leeres Element
    parties = ((customer_line, 'Kundenweg 5', '54321', 'Kundenhausen'), (own_line, 'Hauptstr. 1', '10115', 'Berlin'))
    assert cii == [with_line([('PostcodeCode', postal), ('LineOne', street)], 'LineTwo', line, [('CityName', city), ('CountryID', 'DE')]) for line, street, postal, city in parties]
    assert ubl == [with_line([('StreetName', street)], 'AdditionalStreetName', line, [('CityName', city), ('PostalZone', postal), ('Country', None)]) for line, street, postal, city in parties]


@pytest.mark.parametrize('typed, text', [('A & B <i>\x07  Geba\u0308ude\nB ', 'A & B <i> Gebäude B'), (' \n', None)], ids=['Zeichen', 'nur Leerraum'])
def test_the_line_in_the_einvoice_is_clean_text(world, typed, text):
    invoice = document(world)
    run_sql(world.db, 'UPDATE Invoices SET BuyerAddressLine = ?, SellerAddressLine = ? WHERE ID = ?', typed, typed, invoice)
    cii, ubl = address_elements(world, invoice)
    assert [dict(party).get('LineTwo') for party in cii] == [dict(party).get('AdditionalStreetName') for party in ubl] == [text] * 2


def test_without_a_street_the_line_stays_the_second_one(world):
    """Eine Anschrift nur mit Zusatzzeile („Postfach …“): Die E-Rechnung macht aus ihr keine Straße."""
    invoice = document(world)
    run_sql(world.db, "UPDATE Invoices SET BuyerStreet = '', BuyerAddressLine = 'Postfach 12 34' WHERE ID = ?", invoice)
    cii, ubl = address_elements(world, invoice)
    assert cii[0] == [('PostcodeCode', '54321'), ('LineTwo', 'Postfach 12 34'), ('CityName', 'Kundenhausen'), ('CountryID', 'DE')] and ubl[0][0] == ('AdditionalStreetName', 'Postfach 12 34')


def test_an_older_invoice_says_when_its_line_may_be_missing_in_the_einvoice(world, monkeypatch):
    """Die Kontakte lassen sich gerade nicht lesen: Ein Beleg nennt die Zeile, die er selbst trägt. Trägt er keine, erfährt der Nutzer, dass sie fehlen kann."""
    invoices = document(world), older(world, document(world, number='26R201'))
    rows = [(world.db.get_invoice_by_id(invoice), world.db.get_invoice_items(invoice)) for invoice in invoices]
    monkeypatch.setattr(world.db, 'get_contact_by_id', lambda contact_id: 1 / 0)
    assert [(model.buyer.address_line, model.seller.address_line, model.warnings) for model in (build_einvoice(world.db, *row) for row in rows)] == [
        (MAX, 'Gebäude B', []), ('', '', ['Die Kontakte ließen sich nicht lesen: In der E-Rechnung kann die Zusatzzeile einer Anschrift fehlen.'])]


@STOCK
def test_the_files_of_a_sent_invoice_name_the_line_until_it_is_corrected(world, stock):
    invoice, _paths = filed('invoice', world)

    def named():
        pdf, xml = (Path(columns(world.db, invoice)[column]).read_bytes() for column in ('PDFPath', 'XMLPath'))
        return [einvoice_address(embedded_xml(pdf), xml, seller)[0] for seller in (False, True)]
    assert set_invoice_status(older(world, invoice, stock), 'sent')[0] == 200
    change(world, MORITZ, 'Gebäude C')
    assert save_open(world, invoice, orderNumber='B-77')['success'] is True and named() == [MAX, 'Gebäude B']
    assert save_open(world, invoice, refreshAddress=True)['success'] is True and named() == [MORITZ, 'Gebäude B']


# ── Ältere Belege: ohne eigene Zeilen ────────────────────────────────────────

FROM_CONTACT = 'Die Zusatzzeile kommt aus dem Kontakt – an dieser Rechnung ist keine gespeichert.'


@pytest.mark.parametrize('status', ['sent', 'paid', 'cancelled'])
def test_the_page_of_an_older_invoice_says_that_its_line_comes_from_the_contact(world, status):
    """Wer den Kontakt schon vor dem Update geändert hat, sieht hier eine andere Zeile als auf dem versendeten Dokument – welche dort steht, weiß die App nicht."""
    own, stock, without = (document(world, number=number, status=status) for number in ('26R201', '26R202', '26R203'))
    older(world, stock)
    run_sql(world.db, "UPDATE Invoices SET BuyerAddressLine = '' WHERE ID = ?", without)
    assert [FROM_CONTACT in PageInvoice(world.db, {}, doc_id) for doc_id in (own, stock, without)] == [False, True, False]

    change(world, MORITZ, 'Gebäude C')
    assert FROM_CONTACT not in PageInvoice(world.db, {}, stock)                               # jetzt trägt sie ihre Zeile

    change(world, '', '')
    assert FROM_CONTACT not in PageInvoice(world.db, {}, older(world, stock))                 # der Kontakt hat keine: nichts zu sagen


def test_a_draft_and_a_quote_say_nothing_about_where_the_line_comes_from(world):
    for kind in KINDS:
        assert FROM_CONTACT not in page_of(kind, world, older(world, document(world, kind)))


def test_a_changed_contact_writes_nothing_but_the_line_into_its_own_documents(world):
    mine, other = older(world, document(world)), older(world, document(world, number='26R101', customerId=world.cust2))
    before = columns(world.db, mine), columns(world.db, other)

    edit_contact(world.db, world.cust, address_line1=MORITZ)

    assert (columns(world.db, mine), columns(world.db, other)) == ({**before[0], 'BuyerAddressLine': MAX}, before[1])
    edit_contact(world.db, world.cust, address_line1='Turm A')
    assert columns(world.db, mine)['BuyerAddressLine'] == MAX                                 # was der Beleg einmal trägt, bleibt


def test_a_refused_change_of_a_contact_writes_nothing(world):
    older(world, document(world))
    before = snapshot(world.db)
    with pytest.raises(ContactRefused):
        edit_contact(world.db, world.cust, customer_number='K-200', address_line1=MORITZ)
    assert snapshot(world.db) == before


def test_looking_at_an_older_invoice_and_saving_it_unchanged_writes_nothing(world):
    invoice = older(world, make_invoice(world, 'sent'))
    before = snapshot(world.db)
    assert MAX in PageInvoice(world.db, {}, invoice)
    for answer in (save(make_payload(world, invoiceId=invoice, documentVersion=1)), save_open(world, invoice, refreshAddress=True)):
        assert answer == {'success': True, 'invoice_id': invoice}
    assert snapshot(world.db) == before


def test_a_correction_compares_with_the_line_an_older_invoice_prints(world):
    """Nur die Straße ist eine andere (Import): Die Zusatzzeile ist dieselbe wie vorher und keine Änderung."""
    invoice = older(world, document(world))
    run_sql(world.db, "UPDATE Invoices SET BuyerStreet = 'Altweg 1' WHERE ID = ?", invoice)
    force_status(world.db, invoice, 'sent')
    assert save_open(world, invoice, refreshAddress=True)['success'] is True
    assert [row['Field'] for row in protocol(world.db, invoice, 'correct')] == ['BuyerStreet'] and lines(world, invoice) == (MAX, 'Gebäude B')


@pytest.mark.parametrize('kind', KINDS)
def test_a_changed_contact_does_not_lock_out_the_open_mask_of_an_older_draft(world, kind):
    """Den Entwurf öffnen, im Kontakt etwas berichtigen, den Entwurf speichern: Kein anderes Fenster hat ihn geändert."""
    doc_id = older(world, store(kind, world)[f'{kind}_id'])
    state = world.db.invoice_state(doc_id)
    change(world, MORITZ, 'Gebäude C')
    store(kind, world, doc_id, loadedState=state)
    assert lines(world, doc_id) == (MORITZ, 'Gebäude C')
