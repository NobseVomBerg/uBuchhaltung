# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Regression: Adress-Zusatzzeile (address_line1) in Rechnung/Angebot.

- Kundenanschrift: Zusatzzeile MUSS erscheinen (on-screen Vorschau).
- Eigene Anschrift: Absenderzeile OHNE Zusatzzeile, Footer MIT Zusatzzeile.
- Beides gilt auch im PDF von Rechnung und Angebot.
"""
import pytest

from export.pdf_document import letterhead
from server.pages_invoice import PageInvoice
from server.pages_quote import PageQuote
from tests.document_helpers import add_contacts, add_document
from tests.dom_helpers import inlined


ZUSATZ_KUNDE = 'z.Hd. Frau Beispiel'
ZUSATZ_EIGEN = 'Gebäude B, 2. OG'


def _seed_contacts(db):
    db.insert_contact(contact_type='own', entity_type='company',
                      display_name='Meine Firma', company_name='Meine Firma GmbH',
                      address_line1=ZUSATZ_EIGEN, street='Hauptstr. 1',
                      postal_code='10115', city='Berlin')
    db.insert_contact(contact_type='customer', entity_type='company',
                      display_name='Kunde AG', company_name='Kunde AG',
                      address_line1=ZUSATZ_KUNDE, street='Kundenweg 5',
                      postal_code='20095', city='Hamburg')


def test_invoice_customer_zusatzzeile_in_preview(db_with_coa):
    _seed_contacts(db_with_coa)
    html = inlined(PageInvoice(db_with_coa, filters={}, invoice_id=None))
    # Daten der Kundenanschrift werden eingebettet ...
    assert ZUSATZ_KUNDE in html
    # ... und von der Adress-Vorschau auch ausgegeben.
    assert 'customer.address_line1' in html


def test_invoice_own_footer_includes_sender_excludes(db_with_coa):
    _seed_contacts(db_with_coa)
    html = inlined(PageInvoice(db_with_coa, filters={}, invoice_id=None))
    # Footer (eigene Anschrift) nimmt die Zusatzzeile auf ...
    assert 'company.address_line1' in html
    assert "if (company.address_line1) addressLines.push(company.address_line1)" in html
    # ... die Absenderzeile dagegen nicht (Reihenfolge displayName -> street).
    assert "senderLine.textContent = displayName + ' · ' + company.street" in html


def test_quote_customer_zusatzzeile_in_preview(db_with_coa):
    _seed_contacts(db_with_coa)
    html = inlined(PageQuote(db_with_coa))
    assert ZUSATZ_KUNDE in html
    assert 'c.address_line1' in html
    # Absenderzeile des Angebots bleibt ohne Zusatzzeile.
    assert "sender.textContent = dn + ' · ' + c.street" in html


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
