# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die eigene Firma bei mehreren eigenen Kontakten (``Database.get_own_contact``).

Neben der Firma stehen oft eigene Personen (für Arbeitszeiten und Fahrten). Welche „die eigene Firma“ ist, entscheidet EINE Regel: der erste eigene Kontakt (nach ID), dessen
Besteuerungsart gilt (``get_vat_method``), sonst der erste nach ID – nie der erste nach Namen.

* die Regel selbst, und dass sie zur Besteuerungsart passt;
* wer sie nutzt: der Kopf der fünf Auswertungen als PDF und des Stundenzettels, „eigener Ort“ der Arbeitszeiten (Seite und Speichern), der Startpunkt der Fahrten;
* eine Rechnung per E-Mail nennt als Absender die eigene Firma der Rechnung.

Alle Namen, Orte und Adressen sind erfunden.
"""
import itertools
import json
import re
from types import SimpleNamespace

import pytest

from export.pdf_invoice import generate_invoice_pdf
from export.pdf_worktime import generate_worktime_pdf
from server import handlers
from server.pages_mobile import trip_own_address
from server.pages_trips import _own_address
from server.pages_worktime import PageWorkTimes
from tests.document_helpers import INVOICE_NUMBER, add_document, fake_smtp
from tests.http_client import get
from tests.susa_helpers import raw
from tests.test_ustva_pdf import _lines

PERSON, COMPANY = 'Anna Probe', 'Zulu Testhandel GmbH'             # nach Namen steht die Person vorn, nach ID die Firma


def own_person(db, name=PERSON, **extra):
    first, last = name.split()
    return db.insert_contact(contact_type='own', entity_type='person', display_name=name, first_name=first, last_name=last, **{'city': 'Kleinstadt', **extra})


def own_company(db, name=COMPANY, **extra):
    return db.insert_contact(contact_type='own', entity_type='company', display_name=name, company_name=name,
                             **{'street': 'Musterweg 7', 'postal_code': '12345', 'city': 'Musterstadt', 'email': 'info@example.com', **extra})


@pytest.fixture
def two(tmp_db):
    """Die Firma (Ist-Versteuerung) und danach eine eigene Person."""
    return SimpleNamespace(db=tmp_db, company=own_company(tmp_db, vat_method='ist'), person=own_person(tmp_db))


# ── Die Regel ─────────────────────────────────────────────────────────────────
def test_without_an_own_contact_there_is_none(tmp_db):
    tmp_db.insert_contact(contact_type='customer', entity_type='company', display_name='Kunde GmbH', company_name='Kunde GmbH')
    raw(tmp_db, "UPDATE Contacts SET VatMethod = 'ist'")                                       # nur ein eigener Kontakt trägt sie
    assert tmp_db.get_own_contact() is None and tmp_db.get_vat_method() is None


def test_the_first_own_contact_with_a_vat_method_is_the_own_company_else_the_first_by_id(tmp_db):
    first, second, third = own_person(tmp_db, 'Berta Probe'), own_person(tmp_db), own_company(tmp_db)
    assert tmp_db.get_own_contact()[0] == first                                                # keiner trägt eine: der erste nach ID, nicht nach Namen
    tmp_db.update_contact(third, contact_type='own', entity_type='company', display_name=COMPANY, company_name=COMPANY, vat_method='soll')
    assert tmp_db.get_own_contact()[0] == third
    tmp_db.update_contact(second, contact_type='own', entity_type='person', display_name=PERSON, first_name='Anna', last_name='Probe', vat_method='ist')
    assert tmp_db.get_own_contact()[0] == second                                               # zwei tragen eine: der erste nach ID
    raw(tmp_db, "UPDATE Contacts SET VatMethod = 'IST' WHERE ID = ?", second)
    assert tmp_db.get_own_contact()[0] == third                                                # ein ungültiger Wert gilt als nicht festgelegt


def test_the_own_company_is_the_contact_whose_vat_method_counts(tmp_db):
    """Jede Verteilung von Ist, Soll, einem ungültigen Wert und „nicht festgelegt“ auf drei eigene Kontakte: Gilt eine Besteuerungsart, ist es die der eigenen Firma."""
    contacts = [own_company(tmp_db), own_person(tmp_db), own_company(tmp_db, 'Alpha Testberatung GmbH')]
    for values in itertools.product(('ist', 'soll', 'x', None), repeat=3):
        for contact_id, value in zip(contacts, values):
            raw(tmp_db, 'UPDATE Contacts SET VatMethod = ? WHERE ID = ?', value, contact_id)
        chosen, method = tmp_db.get_own_contact()[0], tmp_db.get_vat_method()
        valid = [(contact_id, value) for contact_id, value in zip(contacts, values) if value in ('ist', 'soll')]
        assert (chosen, method) == (valid[0] if valid else (contacts[0], None)), values


def test_the_own_company_has_the_columns_of_the_contact_list(two):
    assert dict(two.db.get_own_contact()) == next(dict(row) for row in two.db.fetch_contacts(contact_type='own') if row[0] == two.company)


# ── Der Kopf der PDF ──────────────────────────────────────────────────────────
@pytest.mark.parametrize('path', ['/bwa/pdf?year=2026&month=3', '/euer/pdf?from=2026-01-01&to=2026-12-31', '/susa/pdf?year=2026&month=3', '/liquiditaet/pdf?year=2026&month=3',
                                  '/ustva/pdf?year=2026&month=3'])
def test_every_report_names_the_own_company_in_its_head(server_port, auto_login, path):
    own_company(auto_login.db, vat_method='ist')
    own_person(auto_login.db)
    answer = get(server_port, path)
    assert answer.status == 200 and answer.headers['Content-Type'] == 'application/pdf'
    [page] = _lines(answer.body)
    assert any(COMPANY in line for line in page) and not any(PERSON in line for line in page)


def test_the_timesheet_names_the_own_company_and_its_place(two):
    worker = two.db.insert_contact(contact_type='employee', entity_type='person', display_name='Erika Probe', first_name='Erika', last_name='Probe')      # ohne eigenen Ort
    two.db.insert_worktime(worker, '2026-03-10', start_time='08:00', end_time='16:00')
    pdf, _path = generate_worktime_pdf(two.db, worker, '2026-03-01', '2026-03-31', store=False)
    text = '\n'.join(line for page in _lines(pdf) for line in page)
    assert COMPANY in text and PERSON not in text and 'Musterstadt, den' in text and 'Kleinstadt' not in text


# ── Arbeitszeiten und Fahrten ─────────────────────────────────────────────────
def test_the_own_place_of_an_entry_is_the_one_of_the_own_company_on_the_page_and_when_it_is_saved(two):
    page = PageWorkTimes(two.db, person_id=two.person, date_from='2026-03-01', date_to='2026-03-31')
    assert re.search(r'"ownCity": *"([^"]*)"', page).group(1) == 'Musterstadt'
    status, _location = handlers.handle_add_worktime(two.db, {
        'person_id': [str(two.person)], 'from': ['2026-03-01'], 'to': ['2026-03-31'], 'id': [''], 'date': ['2026-03-10'], 'kind': ['work'], 'customer_id': [''],
        'start_time': ['08:00'], 'end_time': ['16:00'], 'pause_minutes': ['30'], 'location_mode': ['own'], 'location_city': [''], 'note': ['']})
    [entry] = two.db.fetch_worktimes(two.person, '2026-03-01', '2026-03-31')
    assert status == 303 and entry[9] == 'Musterstadt'


def test_a_trip_starts_at_the_address_of_the_own_company(two):
    assert _own_address(two.db) == trip_own_address(two.db) == 'Musterweg 7, 12345 Musterstadt'


# ── Rechnung per E-Mail ───────────────────────────────────────────────────────
@pytest.mark.parametrize('of_the_invoice, sender', [
    ('company', f'{COMPANY} <info@example.com>'), ('second', 'Alpha Testberatung GmbH <alpha@example.com>'), (None, f'{COMPANY} <info@example.com>')])
def test_an_invoice_is_mailed_in_the_name_of_its_own_company(two, monkeypatch, of_the_invoice, sender):
    """Absender ist die eigene Firma, die die Rechnung nennt; nennt sie keine (ein Import), die eigene Firma der App."""
    owners = {'company': two.company, 'second': own_company(two.db, 'Alpha Testberatung GmbH', email='alpha@example.com', vat_method='soll'), None: None}
    invoice = add_document(two.db, INVOICE_NUMBER, 'invoice', owners[of_the_invoice])
    monkeypatch.setattr(handlers, 'Database', lambda *args, **kwargs: two.db)
    generate_invoice_pdf(two.db, invoice)
    smtp = fake_smtp(monkeypatch)
    answer = json.loads(handlers.handle_send_invoice_email(json.dumps({'invoice_id': invoice, 'recipient_email': 'kunde@example.com', 'recipient_name': 'Erika Empfaenger'}).encode()))
    assert answer == {'success': True} and [message['From'] for message in smtp.sent] == [sender]
