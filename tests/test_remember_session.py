# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""„Angemeldet bleiben“ auf der mobilen Anmeldung (``docs/regeln/mobil.md``).

* ``auth``: Eine gemerkte Sitzung läuft ``REMEMBER_TTL`` und wird bei Nutzung verlängert (höchstens einmal je
  ``REMEMBER_RENEW_AFTER``, das Token bleibt); eine ungemerkte läuft fest ``SESSION_TTL``. Die Spalte ``Remember`` kommt
  idempotent dazu, auch zur Laufzeit.
* Server: Nur ``m=1`` mit genau einem ``remember=1`` merkt; das Cookie trägt dann ``Max-Age``. Eine Verlängerung ist ein eigener
  ``Set-Cookie``-Header, gilt für genau eine Anfrage und fehlt bei Abmelden und festen Dateien.

Die Uhr der Sitzungen (``auth._now``) wird festgehalten; Namen und Passwörter sind erfundene Testwerte.
"""
import contextlib
import os
import re
import sqlite3
from types import SimpleNamespace

import pytest

import auth
import userctx
from tests import installation
from tests.entry_form_helpers import bank_account
from tests.http_client import KeepAlive, get, own_origin, post

BASE = 1_700_000_000                    # ein fester Zeitpunkt (Sekunden), unabhängig von der echten Uhr
DAY = 24 * 3600
TTL = auth.REMEMBER_TTL
RENEW = auth.REMEMBER_RENEW_AFTER
PLAIN_TTL = auth.SESSION_TTL
MAX_AGE = 'Max-Age=7776000'
PROTO = 'X-Forwarded-Proto'
PERIOD_URL = '/dashboard?from=2024-01-01&to=2024-12-31'


# ── Hilfen ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def auth_db(tmp_path):
    path = str(tmp_path / 'auth.db')
    auth.create_user('alice', 'geheim123', db_path=path)
    return path


@pytest.fixture
def clock(monkeypatch):
    """Die Uhr der Sitzungen steht auf ``BASE``; ``clock.now`` lässt sich vorstellen."""
    state = SimpleNamespace(now=BASE)
    monkeypatch.setattr(auth, '_now', lambda: state.now)
    return state


def row_of(token, db_path=None):
    """(ExpiresAt, Remember) der Sitzung oder None, direkt aus der Tabelle."""
    with contextlib.closing(sqlite3.connect(db_path or auth.AUTH_DB)) as con:
        return con.execute('SELECT ExpiresAt, Remember FROM Sessions WHERE Token = ?', (token,)).fetchone()


def columns(db_path):
    with contextlib.closing(sqlite3.connect(db_path)) as con:
        return {r[1] for r in con.execute('PRAGMA table_info(Sessions)')}


def remembered(db_path=None, at=BASE):
    return auth.create_session('alice', db_path=db_path, remember=True, now=at)


def plain(db_path=None, at=BASE):
    return auth.create_session('alice', db_path=db_path, now=at)


def old_database(path, with_session=True):
    """Eine auth.db des alten Stands: Sessions ohne die Spalte ``Remember``."""
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE Users (Username TEXT PRIMARY KEY, PwHash BLOB NOT NULL, Salt BLOB NOT NULL, '
                    'IsAdmin INTEGER NOT NULL DEFAULT 0, CreatedAt DATETIME DEFAULT CURRENT_TIMESTAMP)')
        con.execute('CREATE TABLE Sessions (Token TEXT PRIMARY KEY, Username TEXT NOT NULL, ExpiresAt INTEGER NOT NULL, '
                    'FOREIGN KEY (Username) REFERENCES Users(Username) ON DELETE CASCADE)')
        con.execute("INSERT INTO Users (Username, PwHash, Salt) VALUES ('alice', x'00', x'00')")
        if with_session:
            con.execute("INSERT INTO Sessions (Token, Username, ExpiresAt) VALUES ('alt-token', 'alice', ?)",
                        (BASE + PLAIN_TTL,))
        con.commit()


# ── 1.–7. Laufzeit und Verlängerung ────────────────────────────────────────────────────
def test_a_remembered_session_runs_90_days_and_a_plain_one_7(auth_db):
    assert TTL == 90 * DAY and PLAIN_TTL == 7 * DAY
    assert row_of(remembered(auth_db), auth_db) == (BASE + 90 * DAY, 1)
    assert row_of(plain(auth_db), auth_db) == (BASE + 7 * DAY, 0)


def test_within_the_first_day_a_remembered_session_is_not_renewed(auth_db):
    token = remembered(auth_db)
    for at in (BASE, BASE + 3600, BASE + RENEW - 1):
        assert auth.use_session(token, auth_db, now=at) == ('alice', None)
    assert row_of(token, auth_db) == (BASE + TTL, 1)


@pytest.mark.parametrize('after', [RENEW, RENEW + 1, 5 * DAY], ids=['genau', 'eine-Sekunde-spaeter', 'fuenf-Tage'])
def test_a_remembered_session_is_renewed_once_the_day_is_over(auth_db, after):
    token = remembered(auth_db)
    assert auth.use_session(token, auth_db, now=BASE + after) == ('alice', TTL)
    assert row_of(token, auth_db) == (BASE + after + TTL, 1)
    assert auth.use_session(token, auth_db, now=BASE + after) == ('alice', None)
    assert auth.use_session(token, auth_db, now=BASE + after + RENEW - 1) == ('alice', None)
    assert row_of(token, auth_db) == (BASE + after + TTL, 1)


def test_a_plain_session_is_never_renewed(auth_db):
    token = plain(auth_db)
    for at in (BASE + RENEW, BASE + 3 * DAY, BASE + 6 * DAY):
        assert auth.use_session(token, auth_db, now=at) == ('alice', None)
    assert row_of(token, auth_db) == (BASE + PLAIN_TTL, 0)


def test_a_plain_session_ends_after_7_days_and_is_deleted(auth_db):
    token = plain(auth_db)
    assert auth.use_session(token, auth_db, now=BASE + PLAIN_TTL) == ('alice', None)       # genau am Ablauf gilt sie noch
    assert auth.use_session(token, auth_db, now=BASE + PLAIN_TTL + 1) == (None, None)
    assert row_of(token, auth_db) is None


def test_a_remembered_session_ends_after_90_days_without_use_and_is_deleted(auth_db):
    token = remembered(auth_db)
    assert auth.use_session(token, auth_db, now=BASE + TTL + 1) == (None, None)
    assert row_of(token, auth_db) is None


def test_a_remembered_session_still_counts_exactly_at_its_expiry(auth_db):
    token = remembered(auth_db)
    user, renewed = auth.use_session(token, auth_db, now=BASE + TTL)
    assert user == 'alice'
    assert renewed == TTL                           # fällig war sie längst
    assert row_of(token, auth_db) == (BASE + 2 * TTL, 1)


def test_a_remembered_session_slides_with_use(auth_db):
    token = remembered(auth_db)
    assert auth.use_session(token, auth_db, now=BASE + 80 * DAY) == ('alice', TTL)
    assert auth.use_session(token, auth_db, now=BASE + 160 * DAY) == ('alice', TTL)
    assert row_of(token, auth_db) == (BASE + 160 * DAY + TTL, 1)


def test_without_use_it_does_not_reach_day_160(auth_db):
    token = remembered(auth_db)
    assert auth.use_session(token, auth_db, now=BASE + 160 * DAY) == (None, None)


def test_renewal_keeps_the_token_and_its_csrf_token(auth_db):
    token = remembered(auth_db)
    csrf = auth.csrf_for(token)
    auth.use_session(token, auth_db, now=BASE + 2 * DAY)
    assert row_of(token, auth_db) is not None
    with contextlib.closing(sqlite3.connect(auth_db)) as con:
        assert con.execute('SELECT COUNT(*) FROM Sessions').fetchone()[0] == 1
    assert auth.csrf_for(token) == csrf
    assert auth.check_csrf(token, csrf)


def test_the_session_clock_is_read_from_auth_now(auth_db, clock):
    token = auth.create_session('alice', db_path=auth_db, remember=True)
    assert row_of(token, auth_db) == (BASE + TTL, 1)
    assert auth.use_session(token, auth_db) == ('alice', None)
    clock.now = BASE + 2 * DAY
    assert auth.use_session(token, auth_db) == ('alice', TTL)
    assert row_of(token, auth_db) == (BASE + 2 * DAY + TTL, 1)


# ── 8.–9. Die Spalte ───────────────────────────────────────────────────────────────────
def test_init_adds_the_column_and_an_old_session_is_not_remembered(tmp_path):
    path = str(tmp_path / 'old.db')
    old_database(path)
    assert 'Remember' not in columns(path)
    auth.init_auth_db(path)
    assert 'Remember' in columns(path)
    assert row_of('alt-token', path) == (BASE + PLAIN_TTL, 0)
    assert auth.use_session('alt-token', path, now=BASE + 3 * DAY) == ('alice', None)
    assert row_of('alt-token', path) == (BASE + PLAIN_TTL, 0)


def test_init_twice_is_no_error(tmp_path):
    path = str(tmp_path / 'old.db')
    old_database(path)
    auth.init_auth_db(path)
    auth.init_auth_db(path)
    assert 'Remember' in columns(path)
    assert row_of('alt-token', path) == (BASE + PLAIN_TTL, 0)


def test_use_session_adds_the_missing_column_at_runtime(tmp_path):
    path = str(tmp_path / 'old.db')
    old_database(path)
    assert auth.use_session('alt-token', path, now=BASE + DAY) == ('alice', None)
    assert 'Remember' in columns(path)
    assert row_of('alt-token', path) == (BASE + PLAIN_TTL, 0)


def test_use_session_with_an_unknown_token_on_an_old_table_adds_the_column(tmp_path):
    path = str(tmp_path / 'old.db')
    old_database(path, with_session=False)
    assert auth.use_session('gibt-es-nicht', path, now=BASE) == (None, None)
    assert 'Remember' in columns(path)


@pytest.mark.parametrize('remember', [True, False], ids=['gemerkt', 'ungemerkt'])
def test_create_session_adds_the_missing_column_at_runtime(tmp_path, remember):
    path = str(tmp_path / 'old.db')
    old_database(path)
    token = auth.create_session('alice', db_path=path, remember=remember, now=BASE)
    assert 'Remember' in columns(path)
    assert row_of(token, path) == (BASE + (TTL if remember else PLAIN_TTL), 1 if remember else 0)
    assert row_of('alt-token', path) == (BASE + PLAIN_TTL, 0)


# ── 10.–11. Beenden, Löschen, kein Token ────────────────────────────────────────────────
def test_set_password_ends_remembered_sessions_too(auth_db):
    kept, other, plain_one = remembered(auth_db), remembered(auth_db), plain(auth_db)
    auth.set_password('alice', 'neues-passwort-1', db_path=auth_db, keep_session=kept)
    assert row_of(kept, auth_db) is not None
    assert row_of(other, auth_db) is None
    assert row_of(plain_one, auth_db) is None


def test_set_password_without_keep_session_ends_every_remembered_session(auth_db):
    tokens = [remembered(auth_db), remembered(auth_db)]
    auth.set_password('alice', 'neues-passwort-1', db_path=auth_db)
    assert [row_of(t, auth_db) for t in tokens] == [None, None]


def test_delete_session_removes_a_remembered_session(auth_db):
    token = remembered(auth_db)
    auth.delete_session(token, auth_db)
    assert row_of(token, auth_db) is None
    assert auth.use_session(token, auth_db, now=BASE) == (None, None)


@pytest.mark.parametrize('token', [None, '', 'gibt-es-nicht'], ids=['None', 'leer', 'unbekannt'])
def test_use_session_without_a_valid_token_is_none_none(auth_db, token):
    remembered(auth_db)
    assert auth.use_session(token, auth_db, now=BASE) == (None, None)


# ── HTTP ───────────────────────────────────────────────────────────────────────────────
def cookie(token):
    return {'Cookie': f'session={token}'}


def login(port, **extra):
    return post(port, '/login', headers={'Origin': own_origin(port)},
                form={'username': 'admin', 'password': installation.PASSWORD, **extra})


def bad_login(port, **extra):
    return post(port, '/login', headers={'Origin': own_origin(port)},
                form={'username': 'admin', 'password': 'falsch-12345', **extra})


def session_cookies(resp):
    """Alle ``Set-Cookie``-Werte der Antwort, die das Sitzungs-Cookie setzen."""
    return [v for v in resp.headers.get_all('Set-Cookie') or [] if v.startswith('session=')]


def token_of(set_cookie):
    return re.match(r'session=([^;]+)', set_cookie).group(1)


def checkbox(html):
    match = re.search(r"<input type='checkbox' name='remember' value='1'[^>]*>", html)
    return match.group(0) if match else None


@pytest.fixture
def site():
    """Installation mit Passwort und einem Bankkonto (sonst gilt sie als frisch und ``/`` führt nach ``/setup``)."""
    installation.set_up(auto_login=False)
    bank_account(installation.open_db(installation.ADMIN), 'Giro-Eins', 1800)


@pytest.fixture
def live(site, clock):
    """Eine gemerkte Sitzung des Administrators, angelegt zum Zeitpunkt ``BASE``."""
    token = auth.create_session(installation.ADMIN, remember=True)
    return SimpleNamespace(token=token, headers=cookie(token), csrf=auth.csrf_for(token))


# ── 12. Die Checkbox ───────────────────────────────────────────────────────────────────
def test_the_mobile_login_shows_the_checkbox_checked(server_port, site):
    tag = checkbox(get(server_port, '/login?m=1').text)
    assert tag is not None and 'checked' in tag


def test_the_desktop_login_has_no_remember_field(server_port, site):
    html = get(server_port, '/login').text
    assert 'remember' not in html


# ── 13.–15. Anmelden ───────────────────────────────────────────────────────────────────
def test_mobile_login_with_remember_sets_a_long_cookie_and_marks_the_session(server_port, site, clock):
    resp = login(server_port, m='1', remember='1')
    assert resp.status == 303 and resp.headers['Location'] == '/m'
    (value,) = session_cookies(resp)
    parts = value.split('; ')
    assert MAX_AGE in parts and 'HttpOnly' in parts and 'SameSite=Strict' in parts and 'Path=/' in parts
    assert row_of(token_of(value)) == (BASE + TTL, 1)


@pytest.mark.parametrize('extra', [
    pytest.param({'m': '1'}, id='mobil-ohne-Haken'),
    pytest.param({'remember': '1'}, id='PC-mit-Haken'),
    pytest.param({'m': '1', 'remember': ['1', '1']}, id='doppelter-Haken'),
    pytest.param({'m': '1', 'remember': 'ja'}, id='anderer-Wert'),
    pytest.param({'m': '1', 'remember': ''}, id='leerer-Wert'),
    pytest.param({'m': '1', 'remember': 'on'}, id='on'),
])
def test_login_without_a_valid_remember_flag_is_not_remembered(server_port, site, clock, extra):
    resp = login(server_port, **extra)
    assert resp.status == 303
    (value,) = session_cookies(resp)
    assert 'Max-Age' not in value
    assert row_of(token_of(value)) == (BASE + PLAIN_TTL, 0)


def test_a_failed_mobile_login_without_remember_shows_the_box_unchecked(server_port, site):
    resp = bad_login(server_port, m='1')
    assert resp.status != 303
    tag = checkbox(resp.text)
    assert tag is not None and 'checked' not in tag


def test_a_failed_mobile_login_with_remember_shows_the_box_checked(server_port, site):
    tag = checkbox(bad_login(server_port, m='1', remember='1').text)
    assert tag is not None and 'checked' in tag


# ── 16.–18. Das verlängerte Cookie ──────────────────────────────────────────────────────
def test_a_fresh_remembered_session_gets_no_session_cookie(server_port, live):
    resp = get(server_port, '/m', headers=live.headers)
    assert resp.status == 200
    assert session_cookies(resp) == []


def test_a_due_renewal_is_one_extra_cookie_and_only_once(server_port, live, clock):
    clock.now = BASE + 2 * DAY
    resp = get(server_port, '/m', headers=live.headers)
    assert resp.status == 200
    (value,) = session_cookies(resp)
    assert token_of(value) == live.token
    assert MAX_AGE in value.split('; ')
    assert row_of(live.token) == (BASE + 2 * DAY + TTL, 1)
    again = get(server_port, '/m', headers=live.headers)
    assert session_cookies(again) == []


def test_the_renewed_cookie_is_not_secure_over_plain_http(server_port, live, clock):
    clock.now = BASE + 2 * DAY
    (value,) = session_cookies(get(server_port, '/m', headers=live.headers))
    assert 'Secure' not in value.split('; ')


def test_a_page_cookie_and_the_renewed_cookie_come_together(server_port, live, clock):
    clock.now = BASE + 2 * DAY
    resp = get(server_port, PERIOD_URL, headers=live.headers)
    assert resp.status == 200
    cookies = resp.headers.get_all('Set-Cookie')
    assert len(cookies) == 2
    assert [c.split('=')[0] for c in cookies if c.startswith('period=')] == ['period']
    (value,) = session_cookies(resp)
    assert token_of(value) == live.token and MAX_AGE in value.split('; ')


def test_a_plain_session_is_never_given_a_renewed_cookie(server_port, site, clock):
    token = auth.create_session(installation.ADMIN)
    clock.now = BASE + 2 * DAY
    resp = get(server_port, '/m', headers=cookie(token))
    assert resp.status == 200
    assert session_cookies(resp) == []
    assert row_of(token) == (BASE + PLAIN_TTL, 0)


# ── 19.–20. Abmelden, feste Dateien ─────────────────────────────────────────────────────
def test_logout_when_renewal_is_due_carries_only_the_deleting_cookie(server_port, live, clock):
    clock.now = BASE + 2 * DAY
    resp = post(server_port, '/logout', headers=live.headers, csrf=live.csrf, form={'m': '1'})
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'
    (value,) = session_cookies(resp)
    assert value.startswith('session=;') and 'Max-Age=0' in value.split('; ')
    assert row_of(live.token) is None


def test_a_static_file_gets_no_session_cookie_and_does_not_renew(server_port, live, clock):
    clock.now = BASE + 2 * DAY
    resp = get(server_port, '/mobil.css', headers=live.headers)
    assert resp.status == 200
    assert resp.headers.get_all('Set-Cookie') is None
    assert row_of(live.token) == (BASE + TTL, 1)


def test_a_logo_file_never_carries_the_session_cookie_even_when_renewal_is_due(server_port, live, clock):
    """Eine Datei aus ``serve_static_file`` darf in einem Zwischenspeicher liegen (``Last-Modified``, 304): Sie trägt das
    Sitzungs-Cookie nie – weder die Datei selbst noch die 304."""
    logos = os.path.join(userctx.DATA_ROOT, 'users', installation.ADMIN, 'logos')
    os.makedirs(logos, exist_ok=True)
    with open(os.path.join(logos, 'firmenlogo.png'), 'wb') as handle:
        handle.write(b'\x89PNG\r\n\x1a\nBildbytes')
    clock.now = BASE + 2 * DAY
    resp = get(server_port, '/data/logos/firmenlogo.png', headers=live.headers)
    assert resp.status == 200
    assert resp.headers.get_all('Set-Cookie') is None
    clock.now = BASE + 4 * DAY
    again = get(server_port, '/data/logos/firmenlogo.png',
                headers={**live.headers, 'If-Modified-Since': resp.headers['Last-Modified']})
    assert again.status == 304
    assert again.headers.get_all('Set-Cookie') is None
    clock.now = BASE + 6 * DAY                      # die nächste fällige Verlängerung auf einer Seite bringt das Cookie
    (value,) = session_cookies(get(server_port, '/m', headers=live.headers))
    assert token_of(value) == live.token and MAX_AGE in value.split('; ')


def test_a_renewal_that_meets_an_ended_session_reports_no_new_lifetime(auth_db, monkeypatch):
    """Zwischen Lesen und Verlängern beendet (Abmelden, Passwortwechsel): Es gibt keine neue Laufzeit und damit kein Cookie."""
    token = remembered(auth_db)
    real = auth._conn

    class Ending:
        """Verbindung, die die Sitzung direkt vor dem UPDATE von außen löschen lässt."""
        def __init__(self, con):
            self._con = con

        def execute(self, sql, *args):
            if sql.startswith('UPDATE Sessions'):
                with contextlib.closing(sqlite3.connect(auth_db)) as other:
                    other.execute('DELETE FROM Sessions WHERE Token = ?', (token,))
                    other.commit()
            return self._con.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._con, name)

    monkeypatch.setattr(auth, '_conn', lambda db_path=None: Ending(real(db_path)))
    assert auth.use_session(token, auth_db, now=BASE + 2 * DAY) == ('alice', None)
    monkeypatch.undo()
    assert row_of(token, auth_db) is None


# ── 21. Keep-Alive ─────────────────────────────────────────────────────────────────────
def test_the_renewed_cookie_does_not_leak_into_the_next_request_of_a_connection(server_port, live, clock):
    clock.now = BASE + 2 * DAY
    with KeepAlive(server_port) as conn:
        first = conn.get('/m', live.headers)
        assert len(session_cookies(first)) == 1
        second = conn.get('/login')
        assert second.status == 200
        assert session_cookies(second) == []
        third = conn.get('/m', live.headers)
        assert session_cookies(third) == []


# ── 22. Ablauf ─────────────────────────────────────────────────────────────────────────
def test_after_90_days_without_use_the_mobile_page_leads_to_the_mobile_login(server_port, live, clock):
    clock.now = BASE + 91 * DAY
    resp = get(server_port, '/m', headers=live.headers)
    assert resp.status == 303 and resp.headers['Location'] == '/login?m=1'
    assert row_of(live.token) is None


# ── 23. HTTPS hinter einem Proxy ───────────────────────────────────────────────────────
def test_the_renewed_cookie_is_secure_behind_a_tls_proxy(server_port, live, clock):
    clock.now = BASE + 2 * DAY
    resp = get(server_port, '/m', headers={**live.headers, PROTO: 'https'})
    (value,) = session_cookies(resp)
    parts = value.split('; ')
    assert 'Secure' in parts and MAX_AGE in parts and token_of(value) == live.token
