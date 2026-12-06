# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die mobilen Seiten, Stufe 1 (``docs/regeln/mobil.md``): ``/m``, die mobile Anmeldung und ``/mobil.css``.

* Eine mobile Adresse ist genau ``/m`` oder alles unter ``/m/`` (``is_mobile_path``); das Merkmal ``m=1`` ist genau EIN Wert
  ``1`` (``wants_mobile``). Beides wählt nur zwischen zwei festen Zielen und Gerüsten – nie ist ein Wert aus der Anfrage selbst das Ziel.
* Ohne Sitzung führt eine mobile Adresse nach ``/login?m=1``, jede andere nach ``/login``; ``mobil.css`` ist ohne Anmeldung da.
* Anmelden und Abmelden mit ``m=1`` gehen nach ``/m`` bzw. ``/login?m=1``, ohne das Merkmal bleibt alles wie am PC.
* ``/m`` zeigt die Kennzahlen eines Jahres – dieselben Werte wie das Dashboard –, liest und setzt das Cookie des Zeitraums nicht.

Echter Server (Fixture ``server_port``); Namen, Beträge und Passwörter sind erfundene Testwerte. Jahre sind feste Werte,
``today`` wird dort, wo es geht, fest übergeben.
"""
import dataclasses
import os
import re
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

import auth
import demo
import userctx
from server import pages_dashboard, pages_mobile
from server.handlers import handle_add_transaction
from server.pages_dashboard import kpi_lines, load_dashboard_data
from server.pages_mobile import (HOME, LOGIN, PageMobileHome, PageMobileLogin, is_mobile_path, read_year,
                                 wants_mobile)
from tests import installation
from tests.entry_form_helpers import bank_account, coa
from tests.http_client import get, own_origin, post
from version import APP_VERSION

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WRONG = 'falsch-12345'
HOSTILE = '"><script>alert(1)</script>'


# ── Hilfen ───────────────────────────────────────────────────────────────────
def cookie(token, extra=''):
    return {'Cookie': f'session={token}' + extra}


def with_books(username=installation.ADMIN):
    """Ein Bankkonto in der Datenbank des Benutzers – so gilt sie nicht mehr als frisch (``is_first_run``)."""
    db = installation.open_db(username)
    bank_account(db, 'Giro-Eins', 1800)
    return db


@pytest.fixture
def site():
    """Installation mit Passwort (keine automatische Anmeldung), eine Sitzung des Administrators und Bücher mit einem Konto."""
    installation.set_up(auto_login=False)
    db = with_books()
    token = auth.create_session(installation.ADMIN)
    return SimpleNamespace(db=db, token=token, csrf=auth.csrf_for(token), headers=cookie(token))


def booking(db, account, coa_number, amount, day):
    """Eine Bankbewegung über die Buchungsmaske, mit Buchungssatz."""
    form = {'transaction_id': ['0'], 'date': [day], 'amount': [amount], 'currency': ['EUR'],
            'account': [str(account)], 'coa_id': [str(coa(db, coa_number))]}
    assert handle_add_transaction(db, form)[0] == 303


def giro(db):
    return next(a[0] for a in db.fetch_accounts() if a[1] == 'Giro-Eins')


def fill_two_years(db):
    """2023 und 2024: je eine Einnahme, eine Ausgabe und eine Privatentnahme."""
    account = giro(db)
    for day, amount, number in (('2023-03-01', '800.00', 4400), ('2023-04-01', '-200.00', 6815),
                                ('2023-05-01', '-100.00', 2100), ('2024-03-01', '900.00', 4400),
                                ('2024-04-01', '-250.00', 6815), ('2024-05-01', '-120.00', 2100)):
        booking(db, account, number, amount, day)


def has_viewport(html):
    return "<meta name='viewport'" in html


def has_field_m(html):
    return "<input type='hidden' name='m' value='1'>" in html


def is_mobile_login(resp):
    return (has_viewport(resp.text) and f'/mobil.css?v={APP_VERSION}' in resp.text and 'buch.css' not in resp.text
            and has_field_m(resp.text))


def is_desktop_login(resp):
    return 'buch.css' in resp.text and not has_viewport(resp.text) and "name='m'" not in resp.text \
        and 'name="m"' not in resp.text


def login(port, password, **extra):
    return post(port, '/login', headers={'Origin': own_origin(port)},
                form={'username': 'admin', 'password': password, **extra})


# ── 1. Die Adresse und das Merkmal ───────────────────────────────────────────
@pytest.mark.parametrize('path', ['/m', '/m/', '/m/receipt', '/m/a/b'])
def test_a_mobile_address_is_exactly_m_or_below_it(path):
    assert is_mobile_path(path) is True


@pytest.mark.parametrize('path', ['/masterdata', '/mobil.css', '/m2', '/mx/y', '/', '', '/M', '/x/m', '/m.css'])
def test_every_other_address_is_no_mobile_one(path):
    assert is_mobile_path(path) is False


def test_only_exactly_one_value_one_asks_for_the_mobile_form():
    assert wants_mobile({'m': ['1']}) is True
    for values in ({'m': ['1', '1']}, {'m': ['2']}, {'m': ['true']}, {'m': ['']}, {}, {'x': ['1']}, {'m': []}):
        assert wants_mobile(values) is False, values


# ── 2. Der Türsteher ohne Sitzung ────────────────────────────────────────────
@pytest.fixture
def locked(server_port):
    installation.set_up(auto_login=False)
    with_books()
    return server_port


@pytest.mark.parametrize('path', ['/m', '/m?year=2024', '/m/x', '/m/'])
def test_a_mobile_address_without_a_session_leads_to_the_mobile_login(locked, path):
    resp = get(locked, path)
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'


def test_a_mobile_address_posted_without_a_session_leads_to_the_mobile_login_too(locked):
    resp = post(locked, '/m/x', headers={'Origin': own_origin(locked)}, form={'a': '1'})
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'


@pytest.mark.parametrize('path', ['/masterdata', '/', '/m2', '/mobile', '/mx/y'])
def test_any_other_address_without_a_session_still_leads_to_the_plain_login(locked, path):
    resp = get(locked, path)
    assert resp.status == 303 and resp.headers['Location'] == '/login'


def test_the_mobile_stylesheet_is_only_open_for_reading(locked):
    """Die Ausnahme der festen Dateien gilt lesend: Ein POST an ``/mobil.css`` ohne Sitzung läuft wie jede andere Anfrage in die
    Anmeldung – und ``/mobil.css`` ist keine mobile Adresse."""
    resp = post(locked, '/mobil.css', headers={'Origin': own_origin(locked)}, form={'x': '1'})
    assert resp.status == 303 and resp.headers['Location'] == '/login'


def test_the_mobile_stylesheet_needs_no_session(locked):
    resp = get(locked, '/mobil.css')
    assert resp.status == 200 and resp.headers['Content-Type'] == 'text/css' and resp.body


# ── 3. Die Anmeldeseite ──────────────────────────────────────────────────────
def test_the_mobile_login_page_is_the_mobile_shell(locked):
    resp = get(locked, '/login?m=1')
    assert resp.status == 200 and is_mobile_login(resp)
    assert 'name=\'csrf-token\' content=\'\'' in resp.text            # ohne Sitzung kein Token


@pytest.mark.parametrize('path', ['/login', '/login?m=2', '/login?m=1&m=1', '/login?m=', '/login?x=1'])
def test_any_other_login_address_shows_the_plain_page(locked, path):
    resp = get(locked, path)
    assert resp.status == 200 and is_desktop_login(resp)


# ── 4. Anmelden ──────────────────────────────────────────────────────────────
def test_a_login_with_the_mobile_mark_leads_to_the_mobile_home(locked):
    resp = login(locked, installation.PASSWORD, m='1')
    assert resp.status == 303 and resp.headers['Location'] == '/m'
    assert resp.headers['Set-Cookie'].startswith('session=') and len(resp.headers['Set-Cookie'].split(';')[0]) > len('session=')


@pytest.mark.parametrize('extra', [{}, {'m': '2'}, {'m': ''}])
def test_a_login_without_the_mark_leads_to_the_start_page(locked, extra):
    resp = login(locked, installation.PASSWORD, **extra)
    assert resp.status == 303 and resp.headers['Location'] == '/'
    assert resp.headers['Set-Cookie'].startswith('session=')


def test_two_values_of_the_mark_are_no_mobile_login(locked):
    resp = post(locked, '/login', headers={'Origin': own_origin(locked)},
                form=[('username', 'admin'), ('password', installation.PASSWORD), ('m', '1'), ('m', '1')])
    assert resp.status == 303 and resp.headers['Location'] == '/'


def test_a_wrong_password_with_the_mark_shows_the_mobile_page(locked):
    resp = login(locked, WRONG, m='1')
    assert resp.status == 200 and is_mobile_login(resp)
    assert 'Benutzername oder Passwort falsch.' in resp.text
    assert "value='admin'" in resp.text and 'Set-Cookie' not in resp.headers


def test_a_wrong_password_without_the_mark_shows_the_plain_page(locked):
    resp = login(locked, WRONG)
    assert resp.status == 200 and is_desktop_login(resp) and 'Benutzername oder Passwort falsch.' in resp.text


def test_the_name_is_escaped_in_the_mobile_login_page(locked):
    resp = post(locked, '/login', headers={'Origin': own_origin(locked)},
                form={'username': HOSTILE, 'password': WRONG, 'm': '1'})
    assert resp.status == 200 and is_mobile_login(resp)
    assert HOSTILE not in resp.text and '<script>alert(1)' not in resp.text
    assert "value='&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;'" in resp.text


def test_the_block_after_failures_keeps_the_mobile_page_with_the_mark(locked):
    for _ in range(4):
        assert login(locked, WRONG, m='1').status == 200
    resp = login(locked, WRONG, m='1')
    assert resp.status == 429 and resp.headers['Retry-After'] == '30'
    assert is_mobile_login(resp) and 'Zu viele fehlgeschlagene Anmeldeversuche' in resp.text
    assert 'Set-Cookie' not in resp.headers
    assert login(locked, WRONG).status == 429                         # ohne Merkmal: die Seite für den PC
    assert is_desktop_login(login(locked, WRONG))


# ── 5. Abmelden ──────────────────────────────────────────────────────────────
def logout(port, site, token=None, **form):
    headers = {**cookie(site.token), 'Origin': own_origin(port)}
    return post(port, '/logout', headers=headers, csrf=site.csrf if token is None else token, form=form)


def test_logging_out_with_the_mark_leads_to_the_mobile_login(server_port, site):
    resp = logout(server_port, site, m='1')
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'
    assert 'session=;' in resp.headers['Set-Cookie'] and 'Max-Age=0' in resp.headers['Set-Cookie']
    assert auth.get_session_user(site.token) is None


@pytest.mark.parametrize('form', [{}, {'m': '2'}, {'m': ''}])
def test_logging_out_without_the_mark_leads_to_the_plain_login(server_port, site, form):
    resp = logout(server_port, site, **form)
    assert resp.status == 303 and resp.headers['Location'] == '/login'
    assert 'Max-Age=0' in resp.headers['Set-Cookie']
    assert auth.get_session_user(site.token) is None


@pytest.mark.parametrize('token', ['', 'falsches-token', 'x' * 64])
def test_logging_out_with_a_wrong_token_is_refused_and_the_session_stays(server_port, site, token):
    resp = logout(server_port, site, token=token, m='1')
    assert resp.status == 403
    assert auth.get_session_user(site.token) == installation.ADMIN


def test_logging_out_without_any_token_is_refused_and_the_session_stays(server_port, site):
    resp = post(server_port, '/logout', headers={**site.headers, 'Origin': own_origin(server_port)}, form={'m': '1'})
    assert resp.status == 403 and auth.get_session_user(site.token) == installation.ADMIN


def test_logging_out_without_a_session_and_with_the_mark_leads_to_the_mobile_login(locked):
    resp = post(locked, '/logout', headers={'Origin': own_origin(locked)}, form={'m': '1'})
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'


def test_logging_out_without_a_session_and_without_the_mark_leads_to_the_plain_login(locked):
    resp = post(locked, '/logout', headers={'Origin': own_origin(locked)}, form={})
    assert resp.status == 303 and resp.headers['Location'] == '/login'


def test_a_get_of_the_logout_address_stays_refused(server_port, site):
    assert get(server_port, '/logout', site.headers).status == 405
    assert auth.get_session_user(site.token) == installation.ADMIN


# ── 6. Die Startseite mit Sitzung ────────────────────────────────────────────
def test_the_mobile_home_is_the_mobile_shell_with_the_marks_of_the_session(server_port, site):
    resp = get(server_port, '/m', site.headers)
    html = resp.text
    assert resp.status == 200
    assert has_viewport(html) and f'/mobil.css?v={APP_VERSION}' in html and 'buch.css' not in html
    assert f"<meta name='csrf-token' content='{site.csrf}'>" in html
    assert re.search(r"<header class='mTop'>.*<span class='mUser'>admin</span></header>", html)
    assert "<a href='/'>Gro&szlig;e Ansicht</a>" in html
    form = re.search(r"<form method='POST' action='/logout'>(.*?)</form>", html, re.S)
    assert form and f"name='csrf' value='{site.csrf}'" in form.group(1) and "name='m' value='1'" in form.group(1)
    assert 'Abmelden' in form.group(1)
    assert 'style=' not in html


def test_the_mobile_home_sets_no_cookie_and_ignores_the_one_of_the_period(server_port, site):
    expected = f"<span class='mYearNow'>{date.today().year}</span>"
    plain = get(server_port, '/m', site.headers)
    assert plain.status == 200 and 'Set-Cookie' not in plain.headers and expected in plain.text
    period = get(server_port, '/m', cookie(site.token, '; period=2020-01-01..2020-12-31'))
    assert period.status == 200 and 'Set-Cookie' not in period.headers
    assert expected in period.text and "<span class='mYearNow'>2020</span>" not in period.text


def test_a_slash_at_the_end_is_moved_permanently_to_the_mobile_home(server_port, site):
    resp = get(server_port, '/m/', site.headers)
    assert resp.status == 301 and resp.headers['Location'] == '/m'


def test_a_fresh_database_leads_to_the_setup(server_port):
    installation.set_up(auto_login=False)
    token = auth.create_session(installation.ADMIN)
    installation.open_db(installation.ADMIN)                          # ohne Konto, ohne eigenen Kontakt
    resp = get(server_port, '/m', cookie(token))
    assert resp.status == 303 and resp.headers['Location'] == '/setup'


# ── 7. Die Kennzahlen sind die des Dashboards ────────────────────────────────
TODAY = date(2026, 11, 30)


def figures(db, year=2024, today=TODAY):
    data = load_dashboard_data(db, f'{year}-01-01', f'{year}-12-31', None, today)
    return data, data.total


def test_the_figures_of_the_year_are_those_of_the_dashboard(server_port, site):
    fill_two_years(site.db)
    data, total = figures(site.db)
    prev = data.prev_total
    assert (total.income, total.expense, total.private) == (900_0000, -250_0000, -120_0000)    # SCALE 4

    mobile = get(server_port, '/m?year=2024', site.headers)
    dash = get(server_port, '/dashboard?from=2024-01-01&to=2024-12-31', site.headers)
    assert mobile.status == 200 and dash.status == 200
    for value in (total.income, total.expense, total.private, total.balance):
        assert pages_dashboard._eur(value) in mobile.text
        assert pages_dashboard._eur(value) in dash.text
    # Vorjahr und Veränderung in der Kachel
    for key in ('income', 'expense', 'private'):
        earlier = getattr(prev, key)
        change = pages_dashboard.pct_change(getattr(total, key), earlier)
        assert change
        assert f'Vorjahr {pages_dashboard._eur(earlier)} &middot; {change}' in mobile.text
    assert f'Vorjahr {pages_dashboard._eur(prev.balance)} &middot; ' \
           f'{pages_dashboard.pct_change(total.balance, prev.balance, True)}' in mobile.text
    assert f'{pages_dashboard.OPERATING} {pages_dashboard._eur(total.operating)}' in mobile.text


def test_the_home_page_of_a_year_lists_the_four_tiles_in_the_order_of_the_dashboard(tmp_db):
    bank_account(tmp_db, 'Giro-Eins', 1800)
    fill_two_years(tmp_db)
    html = PageMobileHome(tmp_db, 2024, TODAY)
    labels = re.findall(r"<div class='mTileLabel'>(.*?)</div>", html)
    assert labels == ['Zahlungseing&auml;nge', 'Betriebsausgaben', 'Privatentnahmen', 'Saldo']
    saldo = html[html.index('Saldo'):]
    assert saldo.index('Vorjahr') < saldo.index(pages_dashboard.OPERATING) < saldo.index('Buchungen')


# ── 8. read_year ─────────────────────────────────────────────────────────────
RUNNING = 2026


@pytest.mark.parametrize('values, expected', [
    (['2024'], 2024), (['2026'], 2026), (['1990'], 1990), (['1991'], 1991),
    ([''], RUNNING), (['abcd'], RUNNING), (['20245'], RUNNING), (['202'], RUNNING), ([' 2024'], RUNNING),
    (['2024 '], RUNNING), (['٢٠٢٤'], RUNNING), (['1989'], RUNNING), (['2027'], RUNNING),
    (['-024'], RUNNING), (['2024', '2023'], RUNNING), (['2024', '2024'], RUNNING), ([], RUNNING)])
def test_the_year_is_read_strictly_and_else_it_is_the_running_one(values, expected):
    today = date(2026, 11, 30)
    assert read_year({'year': values}, today) == expected


def test_a_missing_year_is_the_running_one():
    assert read_year({}, date(2026, 11, 30)) == 2026
    assert read_year({'x': ['2024']}, date(2026, 11, 30)) == 2026


def test_the_running_year_follows_today():
    assert read_year({'year': ['2027']}, date(2027, 1, 1)) == 2027
    assert read_year({'year': ['2027']}, date(2026, 12, 31)) == 2026


# ── 9. Die Jahreswahl ────────────────────────────────────────────────────────
@pytest.fixture
def mobile_db(tmp_db):
    bank_account(tmp_db, 'Giro-Eins', 1800)
    return tmp_db


@pytest.mark.parametrize('year', [1991, 2010, 2025, 2026])
def test_the_link_to_the_year_before_is_there_from_1991(mobile_db, year):
    assert f"href='/m?year={year - 1}'" in PageMobileHome(mobile_db, year, TODAY)


def test_the_first_year_has_no_link_to_the_year_before(mobile_db):
    html = PageMobileHome(mobile_db, 1990, TODAY)
    assert 'year=1989' not in html and "href='/m?year=1991'" in html


@pytest.mark.parametrize('year', [1990, 2024, 2025])
def test_the_link_to_the_year_after_is_there_while_the_year_is_before_the_running_one(mobile_db, year):
    assert f"href='/m?year={year + 1}'" in PageMobileHome(mobile_db, year, TODAY)


def test_the_running_year_has_no_link_to_the_year_after(mobile_db):
    html = PageMobileHome(mobile_db, 2026, TODAY)
    assert 'year=2027' not in html and "<span class='mYearNow'>2026</span><span></span>" in html


def test_the_running_year_moves_with_today(mobile_db):
    assert 'year=2027' not in PageMobileHome(mobile_db, 2027, date(2027, 6, 1))
    assert "href='/m?year=2027'" in PageMobileHome(mobile_db, 2026, date(2027, 6, 1))


# ── 10. kpi_lines ────────────────────────────────────────────────────────────
def test_a_running_period_shows_the_previous_year_without_a_percentage(mobile_db):
    account = giro(mobile_db)
    booking(mobile_db, account, 4400, '500.00', '2025-03-01')
    booking(mobile_db, account, 4400, '600.00', '2026-03-01')
    data = load_dashboard_data(mobile_db, '2026-01-01', '2026-12-31', None, TODAY)
    assert data.running
    income = next(line for line in kpi_lines(data) if line[0] == 'income')
    assert income[4] == (f'Vorjahr {pages_dashboard._eur(500_0000)}',)
    assert '%' not in ''.join(''.join(line[4]) for line in kpi_lines(data) if line[0] != 'balance')


def test_a_period_that_ends_before_today_shows_the_percentage(mobile_db):
    fill_two_years(mobile_db)
    data = load_dashboard_data(mobile_db, '2024-01-01', '2024-12-31', None, TODAY)
    assert not data.running
    income = next(line for line in kpi_lines(data) if line[0] == 'income')
    assert income[4] == (f'Vorjahr {pages_dashboard._eur(800_0000)} &middot; +12,5\u00a0%',)      # geschütztes Leerzeichen


def test_the_period_that_ends_on_today_still_counts_as_running(mobile_db):
    data = load_dashboard_data(mobile_db, '2026-01-01', '2026-11-30', None, TODAY)
    assert data.running
    data = load_dashboard_data(mobile_db, '2026-01-01', '2026-11-29', None, TODAY)
    assert not data.running


def test_only_a_balance_below_zero_is_negative_and_never_the_expenses(mobile_db):
    account = giro(mobile_db)
    booking(mobile_db, account, 4400, '100.00', '2024-03-01')
    booking(mobile_db, account, 6815, '-300.00', '2024-04-01')
    data = load_dashboard_data(mobile_db, '2024-01-01', '2024-12-31', None, TODAY)
    negative = {line[0]: line[5] for line in kpi_lines(data)}
    assert data.total.balance < 0 and data.total.expense < 0
    assert negative == {'income': False, 'expense': False, 'private': False, 'balance': True}
    assert "mTileValue mNegative'>" in PageMobileHome(mobile_db, 2024, TODAY)


def test_a_balance_above_zero_or_at_zero_is_not_negative(mobile_db):
    data = load_dashboard_data(mobile_db, '2024-01-01', '2024-12-31', None, TODAY)      # leer: Saldo 0
    assert data.total.balance == 0 and not any(line[5] for line in kpi_lines(data))
    booking(mobile_db, giro(mobile_db), 4400, '100.00', '2024-03-01')
    data = load_dashboard_data(mobile_db, '2024-01-01', '2024-12-31', None, TODAY)
    assert data.total.balance > 0 and not any(line[5] for line in kpi_lines(data))
    assert 'mNegative' not in PageMobileHome(mobile_db, 2024, TODAY)


def test_the_balance_line_carries_the_value_before_withdrawals_after_its_previous_year(mobile_db):
    fill_two_years(mobile_db)
    data = load_dashboard_data(mobile_db, '2024-01-01', '2024-12-31', None, TODAY)
    balance = next(line for line in kpi_lines(data) if line[0] == 'balance')
    subs = balance[4]
    assert len(subs) == 3 and subs[0].startswith('Vorjahr ')
    assert subs[1] == f'{pages_dashboard.OPERATING} {pages_dashboard._eur(data.total.operating)}'
    assert subs[2] == '3 Buchungen, 0 offen'                 # „Buchungen“ wie in den Kacheln: Auch Sätze der Kasse zählen mit


def test_transfers_between_own_accounts_stand_in_the_balance_tile_so_that_the_line_adds_up(mobile_db):
    """Der Saldo enthält die Überträge zwischen eigenen Konten. Ab einem Cent stehen sie als eigene Unterzeile da – sonst
    ergäben „Übrig vor Entnahmen“ und Privatentnahmen nicht den Saldo. Unter einem Cent (und ohne Übertrag) fehlt die Zeile."""
    fill_two_years(mobile_db)
    data = load_dashboard_data(mobile_db, '2024-01-01', '2024-12-31', None, TODAY)
    assert data.total.transfers == 0
    assert not any('bertr' in sub for line in kpi_lines(data) for sub in line[4])

    def with_transfers(amount):
        return dataclasses.replace(data, totals={**data.totals, 'transfers': amount})

    moved = with_transfers(Decimal('-40.00'))
    balance = next(line for line in kpi_lines(moved) if line[0] == 'balance')
    assert balance[3] == pages_dashboard._eur(moved.total.balance)
    assert moved.total.operating + moved.total.private + moved.total.transfers == moved.total.balance
    assert balance[4][2] == f'&Uuml;bertr&auml;ge zwischen eigenen Konten {pages_dashboard._eur(-40_0000)}'
    assert len(balance[4]) == 4

    tiny = with_transfers(Decimal('0.004'))
    assert not any('bertr' in sub for line in kpi_lines(tiny) for sub in line[4])


def test_without_a_previous_year_the_balance_still_has_its_operating_line(mobile_db):
    data = load_dashboard_data(mobile_db, '2024-01-01', '2024-12-31', None, TODAY)
    data = data.__class__(**{**data.__dict__, 'prev_total': None})
    balance = next(line for line in kpi_lines(data) if line[0] == 'balance')
    assert balance[4][0].startswith(pages_dashboard.OPERATING) and len(balance[4]) == 2


# ── 11. Automatische Anmeldung ───────────────────────────────────────────────
def test_with_the_automatic_login_the_home_needs_no_cookie_and_has_no_logout(server_port, auto_login):
    bank_account(auto_login.db, 'Giro-Eins', 1800)
    resp = get(server_port, '/m')
    assert resp.status == 200 and 'Set-Cookie' not in resp.headers
    assert 'Abmelden' not in resp.text and '/logout' not in resp.text
    assert f"<meta name='csrf-token' content='{auto_login.csrf}'>" in resp.text


def test_with_the_automatic_login_the_mobile_login_leads_to_the_start_page(server_port, auto_login):
    resp = get(server_port, '/login?m=1')
    assert resp.status == 303 and resp.headers['Location'] == '/'


# ── 12. Demo-Modus ───────────────────────────────────────────────────────────
def test_the_demo_banner_stands_on_the_mobile_home(server_port, monkeypatch):
    monkeypatch.setenv(demo.ENV_VAR, '1')
    userctx.set_mode('multi')
    auth.create_user('demo', installation.PASSWORD, is_admin=False, allow_reserved=True)
    db = installation.open_db('demo')
    bank_account(db, 'Giro-Eins', 1800)
    with open(os.path.join(userctx.DATA_ROOT, 'users', 'demo', demo.MARKER_FILE), 'w', encoding='utf-8') as f:
        f.write('x')
    resp = get(server_port, '/m')
    assert resp.status == 200
    assert f"<div class='mBanner'>{pages_mobile._esc(demo.BANNER_TEXT)}</div>" in resp.text


# ── 13. Maskierung ───────────────────────────────────────────────────────────
def test_the_values_of_the_login_page_stand_there_only_escaped():
    html = PageMobileLogin(error_msg='<b>x</b>', username='a"b<c')
    assert '<b>x</b>' not in html and '&lt;b&gt;x&lt;/b&gt;' in html
    assert 'a"b<c' not in html and "value='a&quot;b&lt;c'" in html


def test_a_hostile_text_of_the_database_is_escaped_on_the_home(mobile_db, monkeypatch):
    monkeypatch.setattr(userctx, 'get_user', lambda: HOSTILE)
    html = PageMobileHome(mobile_db, 2024, TODAY)
    assert HOSTILE not in html and '<script>alert(1)' not in html and '&lt;script&gt;alert(1)' in html


# ── 14. Der PC bleibt der PC ─────────────────────────────────────────────────
def test_the_desktop_pages_keep_their_stylesheet(server_port, site):
    resp = get(server_port, '/about', site.headers)
    assert resp.status == 200 and 'buch.css' in resp.text and 'mobil.css' not in resp.text


def test_the_desktop_pages_keep_their_stylesheet_with_the_automatic_login(server_port, auto_login):
    resp = get(server_port, '/about')
    assert resp.status == 200 and 'buch.css' in resp.text and 'mobil.css' not in resp.text


# ── 15. Die Stylesheet-Datei ─────────────────────────────────────────────────
def test_the_stylesheet_file_is_there_and_loads_nothing_else():
    path = os.path.join(PROJECT_ROOT, 'static', 'mobil.css')
    assert os.path.isfile(path)
    with open(path, encoding='utf-8') as f:
        css = f.read()
    assert css.strip()
    assert '@import' not in css and 'url(' not in css


def test_the_served_stylesheet_is_the_file(server_port, auto_login):
    with open(os.path.join(PROJECT_ROOT, 'static', 'mobil.css'), 'rb') as f:
        assert get(server_port, '/mobil.css').body == f.read()
