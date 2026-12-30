# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Ersteinrichtung (``/setup``, ``POST /setup/save``) legt die eigene Firma und ihr Bankkonto an – beides oder nichts, und nur einmal.

Gibt es schon einen eigenen Kontakt, entsteht nichts mehr: nicht beim zweiten Klick, nicht nach „Zurück“ und nicht über ein altes Lesezeichen. Die Seite sagt dann, wo die
Angaben stehen. Alle Namen und die IBAN sind erfundene Testwerte.
"""
import json
import re
import threading
from types import SimpleNamespace

import pytest

from db import Database
from db.contacts import VAT_METHOD_ERROR
from server import handlers
from tests.dom_helpers import Dom
from tests.http_client import get, post

IBAN, OTHER_IBAN = 'DE89370400440532013000', 'DE02120300000000202051'
FORM = {'company_name': 'Muster GmbH', 'iban': IBAN}
DONE = 'Die Einrichtung ist abgeschlossen'


@pytest.fixture
def site(server_port, auto_login):
    db = auto_login.db
    return SimpleNamespace(
        db=db, port=server_port, csrf=auto_login.csrf, page=lambda: get(server_port, '/setup').text,
        save=lambda **form: post(server_port, '/setup/save', form={**FORM, **form}, csrf=auto_login.csrf),
        stock=lambda: ([contact[3] or contact[2] for contact in db.fetch_contacts(contact_type='own')],
                       [account[1] for account in db.fetch_accounts() if account[1] != 'Kasse']))


def test_the_setup_saves_once(site):
    assert 'action="/setup/save"' in site.page()
    first = site.save()
    assert (first.status, first.headers['Location']) == (303, '/') and site.stock() == (['Muster GmbH'], ['Bankkonto'])

    again = site.save(company_name='Zweite GmbH', bank_name_label='Zweitkonto')

    assert (again.status, again.headers['Location']) == (303, '/setup') and DONE in site.page() and site.stock() == (['Muster GmbH'], ['Bankkonto'])


def test_the_page_offers_no_form_once_there_is_an_own_company(site):
    site.save()
    page = Dom(site.page())
    assert [form['action'] for form in page.all('form')] == []
    assert {'/masterdata/contacts', '/masterdata/bankaccounts', '/'} <= {link['href'] for link in page.all('a') if 'href' in link}


def test_who_sets_up_later_can_look_around_first(site):
    """Der Einstieg führt zur Einrichtung, solange nichts eingerichtet ist. „Später einrichten“ führt weiter auf das Dashboard, und das Menü jeder Seite auch."""
    for path in ('/', '/?from=2026-01-01&to=2026-12-31', '/m'):
        assert get(site.port, path).headers['Location'] == '/setup', path
    later = re.search(r'<a href="([^"]*)">Später einrichten', site.page())[1]
    dashboard = get(site.port, later)
    assert dashboard.status == 200 and '<span class="activePage">Dashboard</span>' in dashboard.text and 'action="/setup/save"' not in dashboard.text
    for path in ('/masterdata', '/transactions', '/miscellaneous'):
        assert f'<a href="{later}">Dashboard</a>' in get(site.port, path).text, path
    assert get(site.port, '/').headers['Location'] == '/setup' and site.stock() == ([], [])              # gemerkt ist nichts: Der nächste Einstieg beginnt wieder dort


def test_two_requests_at_the_same_moment_create_one_company(site):
    gate, answers = threading.Barrier(2), []

    def click():
        gate.wait()
        answers.append(site.save().headers['Location'])
    threads = [threading.Thread(target=click) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(answers) == ['/', '/setup'] and site.stock() == (['Muster GmbH'], ['Bankkonto'])


def test_a_taken_name_of_the_bank_account_saves_nothing_and_can_be_corrected(site):
    refused = site.save(bank_name_label='Kasse')
    assert (refused.status, refused.text) == (400, 'Es ist nichts gespeichert. Ein anderes Konto heißt schon so.')
    assert site.stock() == ([], []) and 'action="/setup/save"' in site.page()

    assert site.save(bank_name_label='Giro').status == 303 and site.stock() == (['Muster GmbH'], ['Giro'])


@pytest.mark.parametrize('method', ['insert_contact', 'insert_account'])
def test_when_one_part_fails_the_other_is_not_there_either(tmp_db, monkeypatch, capsys, method):
    original = getattr(Database, method)

    def fail_after_writing(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise OSError('Platte voll')
    monkeypatch.setattr(Database, method, fail_after_writing)
    answer = handlers.handle_setup_save(tmp_db, {name: [value] for name, value in FORM.items()})
    assert answer == (500, 'Die Angaben konnten nicht gespeichert werden. Einzelheiten stehen im Server-Log.')
    assert 'Platte voll' in capsys.readouterr().err
    assert tmp_db.fetch_contacts(contact_type='own') == [] and [account[1] for account in tmp_db.fetch_accounts()] == ['Kasse']


def test_a_bank_account_alone_does_not_end_the_setup(site):
    """Wer zuerst ein Bankkonto anlegt, hat noch keine eigene Firma: Die Einrichtung bleibt offen, und das neue Konto bekommt die nächste freie Nummer."""
    site.db.insert_account('Giro', 'Erika Probe', OTHER_IBAN, 'TESTDEFF', 'Testbank', skr_account=1800)
    assert site.db.is_first_run() is False and 'action="/setup/save"' in site.page()
    assert site.save().status == 303
    assert {account[1]: account[7] for account in site.db.fetch_accounts() if account[1] != 'Kasse'} == {'Giro': 1800, 'Bankkonto': 1810}


def test_an_iban_another_account_carries_is_refused(site):
    site.db.insert_account('Giro', 'Erika Probe', IBAN, 'TESTDEFF', 'Testbank', skr_account=1800)
    answer = site.save(iban=IBAN.lower())
    assert (answer.status, answer.text) == (400, f'Es ist nichts gespeichert. {handlers.IBAN_IN_USE}') and site.stock() == ([], ['Giro'])


def test_without_any_bank_data_only_the_company_is_created(site):
    assert site.save(iban=' ').status == 303 and site.stock() == (['Muster GmbH'], [])


@pytest.mark.parametrize('field, column', [('bank_name_label', 1), ('bic', 4), ('bank_name', 5)])
def test_bank_data_without_an_iban_are_not_dropped(site, field, column):
    """Die IBAN lässt sich nachtragen; was schon dasteht, geht nicht still verloren."""
    assert site.save(iban='', **{field: 'PROBEBIC'}).status == 303
    (account,) = [row for row in site.db.fetch_accounts() if row[1] != 'Kasse']
    assert (account[column], account[3], account[7]) == ('PROBEBIC', '', 1800)


@pytest.mark.parametrize('form, sentence', [
    (dict(company_name=' '), 'Bitte gib mindestens den Firmennamen ein.'), (dict(vat_method='x'), VAT_METHOD_ERROR),
    (dict(iban=IBAN[:-1] + '1'), f'Es ist nichts gespeichert. {handlers.IBAN_INVALID}')], ids=['ohne-Namen', 'Besteuerungsart', 'IBAN'])
def test_a_refusal_leaves_the_entries_on_the_page(site, form, sentence):
    """Die Seite schickt das Formular ab, ohne sie zu verlassen, und zeigt den Satz: Niemand gibt alles ein zweites Mal ein."""
    assert 'data-once' in Dom(site.page()).one('form', action='/setup/save')
    answer = post(site.port, '/setup/save', form={**FORM, **form}, csrf=site.csrf, headers={'X-App-Submit': '1'})
    assert (answer.status, json.loads(answer.text)) == (400, {'error': sentence}) and site.stock() == ([], [])


def test_the_replay_log_gets_the_account_only_after_the_commit(tmp_db, monkeypatch):
    logged = []
    monkeypatch.setattr(Database, '_log_sql', lambda self, sql, params, description: logged.append((description, len(tmp_db.fetch_contacts(contact_type='own')))))
    form = {name: [value] for name, value in FORM.items()}
    assert handlers.handle_setup_save(tmp_db, {**form, 'bank_name_label': ['Kasse']})[0] == 400 and logged == []
    assert handlers.handle_setup_save(tmp_db, form) == (303, '/') and logged == [('Insert new account', 1)]
