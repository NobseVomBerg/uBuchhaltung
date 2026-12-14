# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Bezeichnung eines Zahlungskontos: Pflicht, eindeutig und auch bei einem Konto ohne Bank änderbar (2.14.2).

Anlass: Die Kasse eines älteren Bestands steht auf 1460 und heißt „Kasse“; die Liste nennt sie schon „Verrechnungskonto“, umbenennen ließ
sie sich aber nicht – das Formular sperrte Name und Typ jedes Kontos ohne Bank (ein Rest aus der Zeit, als es genau eine feste Kasse gab).
Jetzt gilt:

* Jedes Konto lässt sich umbenennen, auch eines ohne Bank (Kasse, Verrechnungskonto). Die App erkennt es an ``IsCash`` und der Nummer, nie
  am Namen: Nach dem Umbenennen entsteht keine zweite Kasse (``ensure_kasse_exists``).
* Bei einem Konto ohne Bank bleiben Art und Bankdaten (Inhaber, IBAN, BIC, Bank), wie sie gespeichert sind – das Formular bietet sie nicht
  an, der Handler liest sie nicht.
* Die Bezeichnung ist Pflicht und eindeutig (``Accounts.Name`` ist ``UNIQUE``): Leer oder schon die eines anderen Kontos lehnt der Handler
  mit einem festen Satz ab, nichts gespeichert. Lehnt die Datenbank trotzdem ab (die Bezeichnung kam dazwischen), kommt dieselbe Meldung –
  vorher sprang das Formular still zur Liste zurück, als wäre gespeichert worden. Ebenso in der Ersteinrichtung.

Alle Namen und Werte sind erfunden.
"""
import html
import json
import re
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

import pytest

from server import handlers
from server.pages_masterdata import PageBankAccounts
from tests.dom_helpers import Dom
from tests.http_client import get, own_origin, post

IBAN_A = 'DE89370400440532013000'
IBAN_B = 'DE02120300000000202051'
DAY = '2026-03-04'
PAYLOAD = '"><img src=x onerror=alert(1)>'

# Die Sätze stehen hier ausgeschrieben, nicht aus ``handlers`` gelesen: Ändert sich einer, schlägt der Test an.
MISSING = 'Bitte eine Bezeichnung angeben.'
IN_USE = 'Ein anderes Konto heißt schon so.'
SETUP_IN_USE = 'Die Kontaktdaten sind gespeichert, aber das Bankkonto nicht: Ein anderes Konto heißt schon so.'
CASH_NOTE = 'Kasse-Konto: Der Typ kann nicht geändert werden.'
LIST = (303, '/masterdata/bankaccounts')


# ── Hilfen ───────────────────────────────────────────────────────────────────

def _rows(db):
    with closing(db._get_connection()) as con:
        return con.execute('SELECT * FROM Accounts ORDER BY ID').fetchall()


def _account(db, account_id):
    return next(row for row in _rows(db) if row[0] == account_id)


def _cash_id(db):
    return next(row[0] for row in _rows(db) if row[6] == 1)


def _bank(db, name='Giro', skr=1800):
    assert db.insert_account(name, 'Erika Probe', IBAN_A, 'TESTDEFF', 'Testbank', skr_account=skr) is True
    return next(row[0] for row in _rows(db) if row[1] == name)


def _update(db, account_id, skr, **fields):
    """Das Formular „Bearbeiten“ abschicken: ``id`` und Konto im Kontenrahmen, dazu ``fields`` (ein Wert ``None`` lässt das Feld weg)."""
    form = {'id': str(account_id), 'skr_account': '' if skr is None else str(skr)}
    form.update({key: value for key, value in fields.items() if value is not None})
    return handlers.handle_update_bankaccount(db, {key: [value] for key, value in form.items()})


def _add(db, **fields):
    """Das Formular „Neues Bankkonto“ abschicken (ein Wert ``None`` lässt das Feld weg)."""
    form = {'holder': 'Erika Probe', 'iban': IBAN_B, 'bic': 'TESTDEFF', 'bank_name': 'Testbank', 'skr_account': ''}
    form.update({key: value for key, value in fields.items() if value is not None})
    return handlers.handle_add_bankaccount(db, {key: [value] for key, value in form.items()})


def _error(location):
    """Der Satz einer Ablehnung (``error`` in der Adresse); sonst ``None``."""
    query = parse_qs(urlsplit(location).query)
    return query['error'][0] if 'error' in query else None


def _shown_error(page_html):
    """Die Meldung des ``appMsg``-Aufrufs der Seite (JSON-Text); ohne Aufruf ``None``."""
    for script in Dom(page_html).scripts:
        found = re.search(r'function\(\)\{appMsg\(', script)
        if found:
            return json.JSONDecoder().raw_decode(script, found.end())[0]
    return None


def _edit_form(page_html):
    """Das Formular „Bearbeiten“ der Seite, ohne die Liste daneben."""
    return page_html.split('<form method="POST" action="/masterdata/bankaccounts/update">', 1)[1].split('</form>', 1)[0]


# ── a) Ein Konto ohne Bank lässt sich umbenennen ─────────────────────────────

def test_a_the_cash_account_can_be_renamed_and_stays_the_only_cash_account(tmp_db):
    kasse = _cash_id(tmp_db)
    assert _update(tmp_db, kasse, 1600, name='Handkasse') == LIST
    row = _account(tmp_db, kasse)
    assert (row[1], row[6], row[7]) == ('Handkasse', 1, 1600)
    tmp_db.ensure_kasse_exists()                    # läuft bei jedem Start: erkennt die Kasse an IsCash, nicht am Namen
    assert [(r[0], r[1]) for r in _rows(tmp_db) if r[6] == 1] == [(kasse, 'Handkasse')]
    assert [r[1] for r in _rows(tmp_db)] == ['Handkasse']


def test_a_an_old_cash_account_on_1460_with_movements_gets_the_name_of_its_kind(tmp_db):
    """Der Fall aus dem Anlass: die Kasse eines älteren Bestands auf 1460, mit Bewegungen darauf. Die Nummer bleibt, also greift die Sperre
    für eine geänderte Nummer nicht; nur der Name ändert sich."""
    kasse = _cash_id(tmp_db)
    assert tmp_db.update_account(kasse, 'Kasse', '', '', '', '', skr_account=1460) is True     # so trägt ein älterer Bestand seine Kasse
    tmp_db.insert_booking(DAY, 10, account_id=kasse, booking_type='bank')
    assert _update(tmp_db, kasse, 1460, name='Verrechnungskonto') == LIST
    row = _account(tmp_db, kasse)
    assert (row[1], row[6], row[7]) == ('Verrechnungskonto', 1, 1460)
    assert PageBankAccounts(tmp_db).count('<td>Verrechnungskonto</td>') == 2               # Name und Art
    with closing(tmp_db._get_connection()) as con:
        assert con.execute('SELECT COUNT(*) FROM Bookings WHERE Account_ID = ?', (kasse,)).fetchone()[0] == 1


def test_a_the_form_offers_the_name_but_neither_the_kind_nor_bank_data(tmp_db):
    kasse = _cash_id(tmp_db)
    page = PageBankAccounts(tmp_db, edit_id=kasse)
    form = _edit_form(page)
    assert '<tr><td>Bezeichnung:</td><td><input type="text" name="name" value="Kasse" required></td></tr>' in form
    assert '<tr><td>Typ:</td><td>Kasse</td></tr>' in form and CASH_NOTE in page
    assert not re.search(r'name="(holder|iban|bic|bank_name|business_only|business_only_field)"', form)
    assert "title='SKR zuweisen'" not in page and "title='Bearbeiten'" in page


def test_a_the_name_of_an_account_without_bank_is_escaped_in_the_form(tmp_db):
    kasse = _cash_id(tmp_db)
    assert _update(tmp_db, kasse, 1600, name=PAYLOAD) == LIST
    form = _edit_form(PageBankAccounts(tmp_db, edit_id=kasse))
    assert PAYLOAD not in form and f'value="{html.escape(PAYLOAD, quote=True)}" required' in form


def test_a_bank_data_sent_for_an_account_without_bank_are_not_stored(tmp_db):
    """Das Formular schickt sie nicht; kommen sie trotzdem (ein altes Formular, ein Skript), bleiben die gespeicherten."""
    kasse = _cash_id(tmp_db)
    before = _account(tmp_db, kasse)
    assert _update(tmp_db, kasse, 1600, name='Handkasse', holder='Erika Probe', iban=IBAN_A, bic='TESTDEFF',
                   bank_name='Testbank') == LIST
    after = _account(tmp_db, kasse)
    assert after[1] == 'Handkasse' and after[2:6] == before[2:6] and after[6:] == before[6:]


def test_a_a_bank_account_still_takes_its_bank_data_from_the_form(tmp_db):
    giro = _bank(tmp_db)
    assert _update(tmp_db, giro, 1800, name='Giro Neu', holder='Max Probe', iban=IBAN_B, bic='TESTDEFF',
                   bank_name='Andere Testbank') == LIST
    assert _account(tmp_db, giro)[1:6] == ('Giro Neu', 'Max Probe', IBAN_B, 'TESTDEFF', 'Andere Testbank')


# ── b) Die Bezeichnung ist Pflicht und eindeutig ─────────────────────────────

@pytest.mark.parametrize('who', ['kasse', 'bank'])
def test_b_a_name_another_account_carries_is_refused(tmp_db, who):
    giro = _bank(tmp_db)
    kasse = _cash_id(tmp_db)
    account, taken, skr = (kasse, 'Giro', 1600) if who == 'kasse' else (giro, 'Kasse', 1800)
    before = _rows(tmp_db)
    status, location = _update(tmp_db, account, skr, name=taken)
    assert status == 303 and location.startswith(f'/masterdata/bankaccounts/edit?id={account}&error=')
    assert _error(location) == IN_USE
    assert _rows(tmp_db) == before


def test_b_a_new_account_with_a_name_that_is_taken_is_refused(tmp_db):
    _bank(tmp_db)
    before = _rows(tmp_db)
    for name in ('Kasse', 'Giro'):
        status, location = _add(tmp_db, name=name)
        assert status == 303 and location.startswith('/masterdata/bankaccounts?error=')
        assert _error(location) == IN_USE
    assert _rows(tmp_db) == before


@pytest.mark.parametrize('name', ['', '   ', None], ids=['leer', 'leerraum', 'ohne-feld'])
def test_b_an_empty_name_is_refused(tmp_db, name):
    giro = _bank(tmp_db)
    kasse = _cash_id(tmp_db)
    before = _rows(tmp_db)
    for account, skr in ((kasse, 1600), (giro, 1800)):
        status, location = _update(tmp_db, account, skr, name=name)
        assert (status, _error(location)) == (303, MISSING)
        assert location.startswith(f'/masterdata/bankaccounts/edit?id={account}&error=')
    status, location = _add(tmp_db, name=name)
    assert (status, _error(location)) == (303, MISSING) and location.startswith('/masterdata/bankaccounts?error=')
    assert _rows(tmp_db) == before


def test_b_sending_the_own_name_back_is_no_conflict(tmp_db):
    giro = _bank(tmp_db)
    kasse = _cash_id(tmp_db)
    assert _update(tmp_db, giro, 1800, name='Giro', bank_name='Andere Testbank') == LIST
    assert _update(tmp_db, kasse, 1600, name='Kasse') == LIST
    assert _account(tmp_db, giro)[5] == 'Andere Testbank' and _account(tmp_db, kasse)[1] == 'Kasse'


def test_b_a_name_taken_in_between_is_still_reported(tmp_db, monkeypatch, capsys):
    """Die Prüfung findet die Bezeichnung frei, die Datenbank lehnt sie trotzdem ab (ein Import hat inzwischen ein Konto so benannt):
    dieselbe Meldung, nichts gespeichert – vorher sprang das Formular still zur Liste zurück."""
    _bank(tmp_db)
    kasse = _cash_id(tmp_db)
    real = tmp_db.fetch_accounts
    monkeypatch.setattr(tmp_db, 'fetch_accounts', lambda: [row for row in real() if row[1] != 'Giro'])
    before = _rows(tmp_db)
    status, location = _update(tmp_db, kasse, 1600, name='Giro')
    assert (status, _error(location)) == (303, IN_USE) and location.startswith(f'/masterdata/bankaccounts/edit?id={kasse}&error=')
    status, location = _add(tmp_db, name='Giro')
    assert (status, _error(location)) == (303, IN_USE) and location.startswith('/masterdata/bankaccounts?error=')
    assert _rows(tmp_db) == before
    assert 'UNIQUE' in capsys.readouterr().out      # der volle Fehler steht im Server-Log


def test_b_the_database_layer_says_whether_it_wrote(tmp_db):
    giro = _bank(tmp_db)
    kasse = _cash_id(tmp_db)
    assert tmp_db.insert_account('Giro', '', '', '', '') is False
    assert tmp_db.update_account(kasse, 'Giro', '', '', '', '', skr_account=1600) is False
    assert tmp_db.update_account(giro, 'Giro 2', 'Erika Probe', IBAN_A, 'TESTDEFF', 'Testbank', skr_account=1800) is True
    assert [row[1] for row in _rows(tmp_db)] == ['Kasse', 'Giro 2']


# ── c) Ersteinrichtung ───────────────────────────────────────────────────────

def test_c_the_first_setup_reports_a_bank_account_name_that_is_taken(tmp_db):
    form = {'company_name': ['Muster GmbH'], 'iban': [IBAN_A], 'bank_name_label': ['Kasse']}
    status, page = handlers.handle_setup_save(tmp_db, form)
    assert status == 200 and SETUP_IN_USE in html.unescape(page)
    assert [row[1] for row in _rows(tmp_db)] == ['Kasse']                    # kein Bankkonto angelegt


# ── d) Durch den echten Server ───────────────────────────────────────────────

def test_d_renaming_the_cash_account_travels_through_the_server(auto_login, server_port):
    db = auto_login.db
    kasse = _cash_id(db)
    _bank(db)
    headers = {'Origin': own_origin(server_port)}
    edit = get(server_port, f'/masterdata/bankaccounts/edit?id={kasse}')
    assert edit.status == 200 and 'name="name" value="Kasse" required' in edit.text

    refused = post(server_port, '/masterdata/bankaccounts/update', headers=headers, csrf=auto_login.csrf,
                   form={'id': kasse, 'name': 'Giro', 'skr_account': '1600'})
    assert refused.status == 303 and _error(refused.headers['Location']) == IN_USE
    assert _shown_error(get(server_port, refused.headers['Location']).text) == IN_USE
    assert _account(db, kasse)[1] == 'Kasse'

    saved = post(server_port, '/masterdata/bankaccounts/update', headers=headers, csrf=auto_login.csrf,
                 form={'id': kasse, 'name': 'Handkasse', 'skr_account': '1600'})
    assert (saved.status, saved.headers['Location']) == LIST
    assert _account(db, kasse)[1] == 'Handkasse'
