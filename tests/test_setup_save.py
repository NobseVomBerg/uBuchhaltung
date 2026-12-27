# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Ersteinrichtung (``/setup``, ``POST /setup/save``) legt die eigene Firma und ihr Bankkonto an – beides oder nichts, und nur einmal.

Gibt es schon einen eigenen Kontakt, entsteht nichts mehr: nicht beim zweiten Klick, nicht nach „Zurück“ und nicht über ein altes Lesezeichen. Die Seite sagt dann, wo die
Angaben stehen. Alle Namen und die IBAN sind erfundene Testwerte.
"""
import html
import threading
from types import SimpleNamespace

import pytest

from db import Database
from server import handlers
from tests.dom_helpers import Dom
from tests.http_client import get, post

IBAN = 'DE89370400440532013000'
FORM = {'company_name': 'Muster GmbH', 'iban': IBAN}
DONE = 'Die Einrichtung ist abgeschlossen'


@pytest.fixture
def site(server_port, auto_login):
    db = auto_login.db
    return SimpleNamespace(
        db=db, page=lambda: get(server_port, '/setup').text,
        save=lambda **form: post(server_port, '/setup/save', form={**FORM, **form}, csrf=auto_login.csrf),
        stock=lambda: ([contact[3] or contact[2] for contact in db.fetch_contacts(contact_type='own')],
                       [account[1] for account in db.fetch_accounts() if account[1] != 'Kasse']))


def error(page):
    return html.unescape(Dom(page).one('p', **{'class': 'error-box'}).text) if 'error-box' in page else None


def test_the_setup_saves_once(site):
    assert 'action="/setup/save"' in site.page()
    first = site.save()
    assert (first.status, first.headers['Location']) == (303, '/') and site.stock() == (['Muster GmbH'], ['Bankkonto'])

    again = site.save(company_name='Zweite GmbH', bank_name_label='Zweitkonto')

    assert again.status == 200 and DONE in again.text and site.stock() == (['Muster GmbH'], ['Bankkonto'])


def test_the_page_offers_no_form_once_there_is_an_own_company(site):
    site.save()
    page = Dom(site.page())
    assert [form['action'] for form in page.all('form')] == []
    assert {'/masterdata/contacts', '/masterdata/bankaccounts', '/'} <= {link['href'] for link in page.all('a') if 'href' in link}


def test_two_requests_at_the_same_moment_create_one_company(site):
    gate, answers = threading.Barrier(2), []

    def click():
        gate.wait()
        answers.append(site.save().status)
    threads = [threading.Thread(target=click) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(answers) == [200, 303] and site.stock() == (['Muster GmbH'], ['Bankkonto'])


def test_a_taken_name_of_the_bank_account_saves_nothing_and_can_be_corrected(site):
    refused = site.save(bank_name_label='Kasse')
    assert refused.status == 200 and 'Es ist nichts gespeichert. Ein anderes Konto heißt schon so.' in html.unescape(refused.text)
    assert site.stock() == ([], []) and 'action="/setup/save"' in site.page()

    assert site.save(bank_name_label='Giro').status == 303 and site.stock() == (['Muster GmbH'], ['Giro'])


@pytest.mark.parametrize('method', ['insert_contact', 'insert_account'])
def test_when_one_part_fails_the_other_is_not_there_either(tmp_db, monkeypatch, capsys, method):
    original = getattr(Database, method)

    def fail_after_writing(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise OSError('Platte voll')
    monkeypatch.setattr(Database, method, fail_after_writing)
    status, page = handlers.handle_setup_save(tmp_db, {name: [value] for name, value in FORM.items()})
    assert status == 200 and 'Die Angaben konnten nicht gespeichert werden.' in page and 'Platte' not in page
    assert 'Platte voll' in capsys.readouterr().err
    assert tmp_db.fetch_contacts(contact_type='own') == [] and [account[1] for account in tmp_db.fetch_accounts()] == ['Kasse']


def test_a_bank_account_alone_does_not_end_the_setup(site):
    """Wer zuerst ein Bankkonto anlegt, hat noch keine eigene Firma: Die Einrichtung bleibt offen, und das neue Konto bekommt die nächste freie Nummer."""
    site.db.insert_account('Giro', 'Erika Probe', IBAN, 'TESTDEFF', 'Testbank', skr_account=1800)
    assert site.db.is_first_run() is False and 'action="/setup/save"' in site.page()
    assert site.save().status == 303
    assert {account[1]: account[7] for account in site.db.fetch_accounts() if account[1] != 'Kasse'} == {'Giro': 1800, 'Bankkonto': 1810}


def test_without_an_iban_only_the_company_is_created(site):
    assert site.save(iban='').status == 303 and site.stock() == (['Muster GmbH'], [])


def test_the_replay_log_gets_the_account_only_after_the_commit(tmp_db, monkeypatch):
    logged = []
    monkeypatch.setattr(Database, '_log_sql', lambda self, sql, params, description: logged.append((description, len(tmp_db.fetch_contacts(contact_type='own')))))
    form = {name: [value] for name, value in FORM.items()}
    assert handlers.handle_setup_save(tmp_db, {**form, 'bank_name_label': ['Kasse']})[0] == 200 and logged == []
    assert handlers.handle_setup_save(tmp_db, form) == (303, '/') and logged == [('Insert new account', 1)]
