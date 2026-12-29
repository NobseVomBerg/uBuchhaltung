# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""„Angemeldet bleiben“ auf der mobilen Anmeldung (``docs/regeln/mobil.md``).

* ``auth``: Eine gemerkte Sitzung läuft ``REMEMBER_TTL`` und wird bei Nutzung verlängert (höchstens einmal je
  ``REMEMBER_RENEW_AFTER``, das Token bleibt); eine ungemerkte läuft fest ``SESSION_TTL``. Die Spalte ``Remember`` kommt
  idempotent dazu, auch zur Laufzeit.
* Server: Nur ``m=1`` mit genau einem ``remember=1`` merkt; das Cookie trägt dann ``Max-Age``. Eine Verlängerung ist ein eigener
  ``Set-Cookie``-Header, gilt für genau eine Anfrage und fehlt bei Abmelden und festen Dateien.

* Die SQL-Konsole steht einer gemerkten Sitzung nicht offen, auch einem Administrator nicht (``auth.sql_console_allowed``): Der Türsteher stellt das Merkmal
  der Sitzung je Anfrage im Request-Kontext bereit (``userctx.remembered_session``); ``POST /execute_sql`` antwortet 403 mit einem festen Satz, die
  About-Seite zeigt ihn statt der Konsole. Dasselbe gilt für DB-Export und „Bestand leeren“ (mit einem eigenen Satz). Die Benutzerverwaltung und die Sicherungen sind einer gemerkten Sitzung
  ebenfalls zu (``tests/test_remember_locks.py``); alles andere – Seiten, Rechte, Nicht-Administratoren, automatische Anmeldung – bleibt, wie es war.

Die Uhr der Sitzungen (``auth._now``) wird festgehalten; Namen und Passwörter sind erfundene Testwerte.
"""
import contextlib
import json
import os
import re
import sqlite3
from types import SimpleNamespace

import pytest

import auth
import userctx
from tests import installation
from tests.entry_form_helpers import bank_account
from server import backup as backup_mod
from server import handlers, pages
from server.pages import CONSOLE_REMEMBERED_TEXT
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
    """(ExpiresAt, Remember) der Sitzung oder None, direkt aus der Tabelle (dort steht das Token als Hash)."""
    with contextlib.closing(sqlite3.connect(db_path or auth.AUTH_DB)) as con:
        return con.execute('SELECT ExpiresAt, Remember FROM Sessions WHERE Token = ?', (auth._stored_token(token),)).fetchone()


def columns(db_path):
    with contextlib.closing(sqlite3.connect(db_path)) as con:
        return {r[1] for r in con.execute('PRAGMA table_info(Sessions)')}


def use(token, db_path=None, now=None):
    """``(Benutzername, neue Laufzeit)`` – die ersten beiden Werte von ``auth.use_session``; der dritte (gemerkt) hat eigene Tests."""
    return auth.use_session(token, db_path, now=now)[:2]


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
        assert use(token, auth_db, now=at) == ('alice', None)
    assert row_of(token, auth_db) == (BASE + TTL, 1)


@pytest.mark.parametrize('after', [RENEW, RENEW + 1, 5 * DAY], ids=['genau', 'eine-Sekunde-spaeter', 'fuenf-Tage'])
def test_a_remembered_session_is_renewed_once_the_day_is_over(auth_db, after):
    token = remembered(auth_db)
    assert use(token, auth_db, now=BASE + after) == ('alice', TTL)
    assert row_of(token, auth_db) == (BASE + after + TTL, 1)
    assert use(token, auth_db, now=BASE + after) == ('alice', None)
    assert use(token, auth_db, now=BASE + after + RENEW - 1) == ('alice', None)
    assert row_of(token, auth_db) == (BASE + after + TTL, 1)


def test_a_plain_session_is_never_renewed(auth_db):
    token = plain(auth_db)
    for at in (BASE + RENEW, BASE + 3 * DAY, BASE + 6 * DAY):
        assert use(token, auth_db, now=at) == ('alice', None)
    assert row_of(token, auth_db) == (BASE + PLAIN_TTL, 0)


def test_a_plain_session_ends_after_7_days_and_is_deleted(auth_db):
    token = plain(auth_db)
    assert use(token, auth_db, now=BASE + PLAIN_TTL) == ('alice', None)       # genau am Ablauf gilt sie noch
    assert use(token, auth_db, now=BASE + PLAIN_TTL + 1) == (None, None)
    assert row_of(token, auth_db) is None


def test_a_remembered_session_ends_after_90_days_without_use_and_is_deleted(auth_db):
    token = remembered(auth_db)
    assert use(token, auth_db, now=BASE + TTL + 1) == (None, None)
    assert row_of(token, auth_db) is None


def test_a_remembered_session_still_counts_exactly_at_its_expiry(auth_db):
    token = remembered(auth_db)
    user, renewed = use(token, auth_db, now=BASE + TTL)
    assert user == 'alice'
    assert renewed == TTL                           # fällig war sie längst
    assert row_of(token, auth_db) == (BASE + 2 * TTL, 1)


def test_a_remembered_session_slides_with_use(auth_db):
    token = remembered(auth_db)
    assert use(token, auth_db, now=BASE + 80 * DAY) == ('alice', TTL)
    assert use(token, auth_db, now=BASE + 160 * DAY) == ('alice', TTL)
    assert row_of(token, auth_db) == (BASE + 160 * DAY + TTL, 1)


def test_without_use_it_does_not_reach_day_160(auth_db):
    token = remembered(auth_db)
    assert use(token, auth_db, now=BASE + 160 * DAY) == (None, None)


def test_renewal_keeps_the_token_and_its_csrf_token(auth_db):
    token = remembered(auth_db)
    csrf = auth.csrf_for(token)
    use(token, auth_db, now=BASE + 2 * DAY)
    assert row_of(token, auth_db) is not None
    with contextlib.closing(sqlite3.connect(auth_db)) as con:
        assert con.execute('SELECT COUNT(*) FROM Sessions').fetchone()[0] == 1
    assert auth.csrf_for(token) == csrf
    assert auth.check_csrf(token, csrf)


def test_the_session_clock_is_read_from_auth_now(auth_db, clock):
    token = auth.create_session('alice', db_path=auth_db, remember=True)
    assert row_of(token, auth_db) == (BASE + TTL, 1)
    assert use(token, auth_db) == ('alice', None)
    clock.now = BASE + 2 * DAY
    assert use(token, auth_db) == ('alice', TTL)
    assert row_of(token, auth_db) == (BASE + 2 * DAY + TTL, 1)


# ── 8.–9. Die Spalte ───────────────────────────────────────────────────────────────────
def test_init_adds_the_column_and_an_old_session_is_not_remembered(tmp_path):
    path = str(tmp_path / 'old.db')
    old_database(path)
    assert 'Remember' not in columns(path)
    auth.init_auth_db(path)
    assert 'Remember' in columns(path)
    assert row_of('alt-token', path) == (BASE + PLAIN_TTL, 0)
    assert use('alt-token', path, now=BASE + 3 * DAY) == ('alice', None)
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
    assert use('alt-token', path, now=BASE + DAY) == ('alice', None)
    assert 'Remember' in columns(path)
    assert row_of('alt-token', path) == (BASE + PLAIN_TTL, 0)


def test_use_session_with_an_unknown_token_on_an_old_table_adds_the_column(tmp_path):
    path = str(tmp_path / 'old.db')
    old_database(path, with_session=False)
    assert use('gibt-es-nicht', path, now=BASE) == (None, None)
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
    assert use(token, auth_db, now=BASE) == (None, None)


@pytest.mark.parametrize('token', [None, '', 'gibt-es-nicht'], ids=['None', 'leer', 'unbekannt'])
def test_use_session_without_a_valid_token_is_none_none(auth_db, token):
    remembered(auth_db)
    assert use(token, auth_db, now=BASE) == (None, None)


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
                    other.execute('DELETE FROM Sessions WHERE Token = ?', (auth._stored_token(token),))
                    other.commit()
            return self._con.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._con, name)

    monkeypatch.setattr(auth, '_conn', lambda db_path=None: Ending(real(db_path)))
    assert auth.use_session(token, auth_db, now=BASE + 2 * DAY) == ('alice', None, True)       # für diese Anfrage bleibt sie eine gemerkte
    monkeypatch.undo()
    assert row_of(token, auth_db) is None


def test_a_renewal_that_finds_the_database_busy_keeps_the_session_remembered(auth_db, monkeypatch):
    """Lässt sich die Verlängerung gerade nicht schreiben (Datenbank belegt), gilt die Sitzung bis zu ihrem bisherigen Ablauf weiter – und zwar als gemerkte,
    sonst stünde einer gemerkten Sitzung für diese Anfrage die SQL-Konsole offen. Die Zeile bleibt, wie sie war; die nächste Anfrage verlängert."""
    token = remembered(auth_db)
    real = auth._conn

    class Busy:
        """Verbindung, deren UPDATE an einer gesperrten Datenbank scheitert."""
        def __init__(self, con):
            self._con = con

        def execute(self, sql, *args):
            if sql.startswith('UPDATE Sessions'):
                raise sqlite3.OperationalError('database is locked')
            return self._con.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._con, name)

    monkeypatch.setattr(auth, '_conn', lambda db_path=None: Busy(real(db_path)))
    assert auth.use_session(token, auth_db, now=BASE + 2 * DAY) == ('alice', None, True)
    assert row_of(token, auth_db) == (BASE + TTL, 1)
    monkeypatch.undo()
    assert auth.use_session(token, auth_db, now=BASE + 2 * DAY) == ('alice', TTL, True)
    assert row_of(token, auth_db) == (BASE + 2 * DAY + TTL, 1)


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


# ── Die dritte Angabe von ``use_session``: gemerkt ─────────────────────────────────────
def test_use_session_says_whether_the_session_is_remembered(auth_db):
    kept, ordinary = remembered(auth_db), plain(auth_db)
    assert auth.use_session(kept, auth_db, now=BASE) == ('alice', None, True)
    assert auth.use_session(ordinary, auth_db, now=BASE) == ('alice', None, False)


def test_a_renewed_remembered_session_is_still_remembered(auth_db):
    token = remembered(auth_db)
    assert auth.use_session(token, auth_db, now=BASE + 2 * DAY) == ('alice', TTL, True)
    assert auth.use_session(token, auth_db, now=BASE + 2 * DAY) == ('alice', None, True)


@pytest.mark.parametrize('token', [None, '', 'gibt-es-nicht'], ids=['None', 'leer', 'unbekannt'])
def test_without_a_valid_session_nothing_is_remembered(auth_db, token):
    remembered(auth_db)
    assert auth.use_session(token, auth_db, now=BASE) == (None, None, False)


def test_an_expired_session_is_not_remembered_and_an_old_one_never_was(auth_db, tmp_path):
    assert auth.use_session(remembered(auth_db), auth_db, now=BASE + TTL + 1) == (None, None, False)
    path = str(tmp_path / 'old.db')
    old_database(path)
    assert auth.use_session('alt-token', path, now=BASE + DAY) == ('alice', None, False)         # Sitzungen aus dem Bestand gelten als nicht gemerkt


# ── Der Request-Kontext ────────────────────────────────────────────────────────────────
def test_the_context_carries_the_flag_and_clear_resets_it():
    assert userctx.remembered_session() is False
    userctx.set_remembered_session(True)
    assert userctx.remembered_session() is True
    userctx.set_user('alice')                                   # der Benutzer allein ändert es nicht
    assert userctx.remembered_session() is True
    userctx.clear()
    assert userctx.remembered_session() is False and userctx.get_user() is None
    userctx.set_remembered_session(1)
    assert userctx.remembered_session() is True
    userctx.set_remembered_session(None)
    assert userctx.remembered_session() is False


# ── auth.sql_console_allowed und sql_console_remembered ─────────────────────────────────
@pytest.fixture
def console_auth(tmp_path):
    path = str(tmp_path / 'konsole_auth.db')
    auth.create_user('admin', 'geheim123', is_admin=True, db_path=path)
    auth.create_user('bob', 'geheim123', db_path=path)
    return path


@pytest.mark.parametrize('user, kept, allowed, only_because_of_it', [
    pytest.param('admin', False, True, False, id='Administrator-gewoehnlich'),
    pytest.param('admin', True, False, True, id='Administrator-gemerkt'),
    pytest.param('bob', False, False, False, id='normaler-Nutzer-gewoehnlich'),
    pytest.param('bob', True, False, False, id='normaler-Nutzer-gemerkt-ohne-den-Hinweis'),
    pytest.param(None, True, False, False, id='niemand-gemerkt'),
    pytest.param('unbekannt', True, False, False, id='unbekannter-gemerkt'),
])
def test_the_console_needs_an_administrator_in_an_ordinary_session(console_auth, user, kept, allowed, only_because_of_it):
    userctx.set_mode('multi')
    userctx.set_user(user)
    userctx.set_remembered_session(kept)
    assert auth.sql_console_allowed(console_auth) is allowed
    assert auth.sql_console_remembered(console_auth) is only_because_of_it


@pytest.mark.parametrize('user', [None, 'admin', 'bob'])
def test_before_the_setup_the_console_stays_unrestricted_whatever_the_flag(console_auth, user):
    assert userctx.get_mode() is None
    userctx.set_user(user)
    userctx.set_remembered_session(True)
    assert auth.sql_console_allowed(console_auth) is True and auth.sql_console_remembered(console_auth) is False


# ── HTTP: POST /execute_sql und die About-Seite ─────────────────────────────────────────
ADMIN_ONLY = 'Die SQL-Konsole steht nur Administratoren zur Verfügung.'
SENTENCE = 'Die SQL-Konsole steht in einer Sitzung mit „Angemeldet bleiben“ nicht zur Verfügung – bitte am PC neu anmelden.'
#: Was zur Konsole gehört und zum DB-Export, der an ihr hängt – auf keiner Seite, die sie nicht zeigt
CONSOLE_MARKS = ('id="sql_input"', 'id="sql_write"', 'id="sql_output"', 'executeSql', 'buildRangeDeleteSql', '/execute_sql', '<h2>DB-Export</h2>', '/db_export')


@pytest.fixture
def people():
    """Installation mit Anmeldung: der Administrator ``admin`` und ``bob`` (kein Administrator), je mit einer gewöhnlichen (``plain``) und einer gemerkten
    (``kept``) Sitzung samt eigener Datenbank."""
    installation.set_up(auto_login=False, users=[('bob', False)])
    bank_account(installation.open_db(installation.ADMIN), 'Giro-Eins', 1800)                     # sonst gilt die Installation als frisch und ``/m`` führt zur Einrichtung
    found = {}
    for name in ('admin', 'bob'):
        db = installation.open_db(name)
        for kind, remember in (('plain', False), ('kept', True)):
            token = auth.create_session(name, remember=remember)
            found[f'{name}_{kind}'] = SimpleNamespace(name=name, db=db, token=token, headers=cookie(token), csrf=auth.csrf_for(token))
    return SimpleNamespace(**found)


def run_sql(port, who, sql, write=False):
    return post(port, '/execute_sql', headers=who.headers, csrf=who.csrf, form={'sql_commands': sql, **({'write': '1'} if write else {})})


def tables(who):
    with contextlib.closing(sqlite3.connect(who.db.db_name)) as con:
        return {name for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_the_sentence_of_the_page_and_of_the_answer_is_the_agreed_one():
    assert CONSOLE_REMEMBERED_TEXT == SENTENCE


def test_the_hint_is_masked_like_every_text_put_into_a_page(monkeypatch):
    monkeypatch.setattr(pages, 'CONSOLE_REMEMBERED_TEXT', '<b>"x"</b> & \'y\'')
    assert pages._about_console_remembered() == '<div class="rectRounded"><p class="hint">&lt;b&gt;&quot;x&quot;&lt;/b&gt; &amp; &#x27;y&#x27;</p></div>'


def test_an_administrator_with_an_ordinary_session_uses_the_console(server_port, people):
    admin = people.admin_plain
    read = run_sql(server_port, admin, 'SELECT 1')
    assert read.status == 200 and json.loads(read.text) == {'success_count': 1, 'total': 1, 'errors': [], 'output': '1\n1'}
    write = run_sql(server_port, admin, 'CREATE TABLE Probe (X TEXT)', write=True)
    assert write.status == 200 and json.loads(write.text)['errors'] == [] and 'Probe' in tables(admin)


@pytest.mark.parametrize('write', [False, True], ids=['lesend', 'schreibend'])
def test_an_administrator_with_a_remembered_session_is_refused_with_the_fixed_sentence_and_nothing_runs(server_port, people, write):
    kept = people.admin_kept
    resp = run_sql(server_port, kept, "CREATE TABLE Hack (X TEXT); UPDATE Contacts SET DisplayName = 'Manipuliert'", write)
    assert resp.status == 403 and resp.headers['Content-Type'].startswith('application/json')
    assert json.loads(resp.text) == {'success_count': 0, 'total': 0, 'output': '', 'errors': [SENTENCE]}
    assert 'Hack' not in tables(kept)
    read = run_sql(server_port, kept, 'SELECT 1', write)
    assert read.status == 403 and json.loads(read.text)['errors'] == [SENTENCE]               # auch eine harmlose Abfrage läuft nicht


def test_the_refusal_has_the_form_of_the_refusal_of_a_non_administrator(server_port, people):
    """Gleicher Status, gleiche Form: nur der Satz ist ein anderer."""
    other = run_sql(server_port, people.bob_plain, 'SELECT 1')
    kept = run_sql(server_port, people.admin_kept, 'SELECT 1')
    assert (other.status, kept.status) == (403, 403)
    assert other.headers['Content-Type'] == kept.headers['Content-Type']
    assert json.loads(other.text).keys() == json.loads(kept.text).keys()
    assert json.loads(other.text)['errors'] == [ADMIN_ONLY] and json.loads(kept.text)['errors'] == [SENTENCE]


def test_a_non_administrator_is_refused_as_before_in_either_session(server_port, people):
    for who in (people.bob_plain, people.bob_kept):
        resp = run_sql(server_port, who, 'CREATE TABLE Hack (X TEXT)', write=True)
        assert resp.status == 403 and json.loads(resp.text) == {'success_count': 0, 'total': 0, 'output': '', 'errors': [ADMIN_ONLY]}
        assert 'Hack' not in tables(who)


def test_the_about_page_shows_the_sentence_instead_of_the_console_for_a_remembered_administrator(server_port, people):
    page = get(server_port, '/about', headers=people.admin_kept.headers).text
    assert [mark for mark in CONSOLE_MARKS if mark in page] == []
    assert page.count(SENTENCE) == 1
    assert f'<p class="hint">{SENTENCE}</p>' in page
    box = re.search(r'<div class="grid1Col gridMiddle"><div class="rectRounded">(.*?)</div></div>', page, re.S).group(1)
    assert box == f'<p class="hint">{SENTENCE}</p>'                                         # ein Kasten mit dem Satz, kein Feld, kein Knopf, kein Skript
    assert 'Datenbank-Übersicht' in page                                                    # der Rest der Seite bleibt


def test_the_about_page_shows_the_console_and_no_sentence_for_an_ordinary_administrator(server_port, people):
    page = get(server_port, '/about', headers=people.admin_plain.headers).text
    assert all(mark in page for mark in CONSOLE_MARKS) and SENTENCE not in page


def test_the_about_page_of_a_non_administrator_stays_as_it_was(server_port, people):
    for who in (people.bob_plain, people.bob_kept):
        page = get(server_port, '/about', headers=who.headers).text
        assert [mark for mark in CONSOLE_MARKS if mark in page] == [] and SENTENCE not in page and 'nicht zur Verfügung' not in page
        assert 'Datenbank-Übersicht' in page


def test_the_other_pages_and_rights_of_a_remembered_session_stay_open(server_port, people):
    for path in ('/about', '/miscellaneous', '/users', '/masterdata', '/m', '/m/worktime'):
        assert get(server_port, path, headers=people.admin_kept.headers).status == 200, path
    assert 'Benutzer' in get(server_port, '/users', headers=people.admin_kept.headers).text           # die Liste der Benutzer bleibt lesbar (die Formulare nicht: test_remember_locks.py)


# ── DB-Export und „Bestand leeren“: dieselbe Sperre, ein eigener Satz für die gemerkte Sitzung ──
FUNCTION_SENTENCE = 'Diese Funktion steht in einer Sitzung mit „Angemeldet bleiben“ nicht zur Verfügung – bitte am PC neu anmelden.'
RESET_TITLE = '<h2>&#x1F9F9; Bestand leeren</h2>'
LEEREN = {'confirm_word': 'LEEREN'}


def user_dir(who):
    return os.path.join(userctx.DATA_ROOT, 'users', who.name)


def export_file(who):
    return os.path.join(user_dir(who), 'db-export.sql')


def booking_count(who):
    with contextlib.closing(sqlite3.connect(who.db.db_name)) as con:
        return con.execute('SELECT COUNT(*) FROM Bookings').fetchone()[0]


def test_the_function_sentence_is_the_agreed_one_and_stands_in_one_place():
    assert pages.FUNCTION_REMEMBERED_TEXT == FUNCTION_SENTENCE and handlers.FUNCTION_REMEMBERED_TEXT is pages.FUNCTION_REMEMBERED_TEXT
    assert pages.FUNCTION_REMEMBERED_TEXT != pages.CONSOLE_REMEMBERED_TEXT
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    holders = []
    for folder in ('', 'server', 'db', 'export', 'importers', 'receipt_reading', 'tools'):
        for name in sorted(os.listdir(os.path.join(root, folder) if folder else root)):
            path = os.path.join(root, folder, name)
            if name.endswith('.py') and os.path.isfile(path) and FUNCTION_SENTENCE in open(path, encoding='utf-8').read():
                holders.append(os.path.relpath(path, root).replace(os.sep, '/'))
    assert holders == ['server/pages.py']                                         # die Konstante steht an einer Stelle, kein Weg schreibt den Satz noch einmal


def test_the_db_export_for_each_kind_of_session(server_port, people):
    refused_users = (people.bob_plain, people.bob_kept)
    for who in refused_users:                                                       # Nicht-Administrator: der Satz wie bisher an dieser Stelle
        resp = post(server_port, '/db_export', headers=who.headers, csrf=who.csrf)
        assert resp.status == 403 and resp.text == handlers.DB_EXPORT_REFUSED == 'Der DB-Export steht nur Administratoren zur Verfügung.'
        assert resp.headers['Content-Type'] == 'text/plain; charset=utf-8' and 'Location' not in resp.headers
        assert not os.path.exists(export_file(who))
    kept = post(server_port, '/db_export', headers=people.admin_kept.headers, csrf=people.admin_kept.csrf)      # gemerkte Sitzung: der neue Satz, dieselbe Form
    assert kept.status == 403 and kept.text == FUNCTION_SENTENCE
    assert kept.headers['Content-Type'] == 'text/plain; charset=utf-8' and 'Location' not in kept.headers
    assert not os.path.exists(export_file(people.admin_kept)) and userctx.DATA_ROOT not in kept.text          # nichts exportiert
    ordinary = post(server_port, '/db_export', headers=people.admin_plain.headers, csrf=people.admin_plain.csrf)
    assert ordinary.status == 303 and ordinary.headers['Location'].startswith('/about?export=ok&tables=')
    assert os.path.isfile(export_file(people.admin_plain)) and not os.path.exists(export_file(people.bob_plain))


def test_the_reset_for_each_kind_of_session(server_port, people):
    for who in (people.admin_plain, people.bob_plain):
        who.db.insert_booking('2026-01-05', 10, text='Probe')
    refusals = [(people.bob_plain, handlers.RESET_ADMIN_REFUSED), (people.bob_kept, handlers.RESET_ADMIN_REFUSED),
                (people.admin_kept, FUNCTION_SENTENCE)]
    assert handlers.RESET_ADMIN_REFUSED == 'Den Bestand leeren können nur Administratoren.'
    for who, sentence in refusals:
        resp = post(server_port, '/data/reset', headers=who.headers, csrf=who.csrf, form=LEEREN)
        assert resp.status == 403 and resp.text == sentence, (who.name, resp.status, resp.text)
        assert resp.headers['Content-Type'] == 'text/plain; charset=utf-8' and 'Location' not in resp.headers
        assert booking_count(who) == 1 and backup_mod.list_backups(user_dir(who)) == []                    # nichts geleert, keine Sicherung angelegt
    ordinary = post(server_port, '/data/reset', headers=people.admin_plain.headers, csrf=people.admin_plain.csrf, form=LEEREN)
    assert ordinary.status == 303 and ordinary.headers['Location'].startswith('/miscellaneous?reset=ok&msg=')
    assert booking_count(people.admin_plain) == 0 and booking_count(people.bob_plain) == 1


def test_the_reset_box_for_each_kind_of_session(server_port, people):
    ordinary = get(server_port, '/miscellaneous', headers=people.admin_plain.headers).text
    assert RESET_TITLE in ordinary and 'action="/data/reset"' in ordinary and 'name="confirm_word" required' in ordinary
    assert FUNCTION_SENTENCE not in ordinary

    page = get(server_port, '/miscellaneous', headers=people.admin_kept.headers).text
    box = re.search(r'<div class="rectRounded">\s*' + re.escape(RESET_TITLE) + r'(.*?)</div>', page, re.S)
    assert box, 'kein Kasten mit dem Hinweis'
    assert box.group(1).strip() == f'<p class="hint">{FUNCTION_SENTENCE}</p>'                              # Titel und Satz, nichts sonst
    assert '/data/reset' not in page and 'confirm_word' not in page and 'Gelöscht werden' not in page      # kein Formular, kein Feld, kein Skript des Kastens

    for who in (people.bob_plain, people.bob_kept):                                                         # Nicht-Administratoren: wie bisher gar nichts
        other = get(server_port, '/miscellaneous', headers=who.headers).text
        assert 'Bestand leeren' not in other and '/data/reset' not in other
    assert FUNCTION_SENTENCE not in get(server_port, '/miscellaneous', headers=people.bob_plain.headers).text      # die Kästen der Sicherungen zeigen ihn nur der gemerkten Sitzung


def test_the_reset_hint_is_masked_like_every_text_put_into_a_page(tmp_db, monkeypatch):
    from server import pages_miscellaneous as misc
    installation.set_up(auto_login=False)
    userctx.set_user(installation.ADMIN)
    userctx.set_remembered_session(True)
    monkeypatch.setattr(pages, 'FUNCTION_REMEMBERED_TEXT', '<b>"x"</b> & \'y\'')
    assert ' '.join(misc._reset_box(tmp_db).split()) == (f'<div class="rectRounded"> {RESET_TITLE} '
                                                         '<p class="hint">&lt;b&gt;&quot;x&quot;&lt;/b&gt; &amp; &#x27;y&#x27;</p> </div>')


def test_the_reset_box_stays_away_in_the_demo_even_for_a_remembered_administrator(tmp_db, monkeypatch):
    from server import pages_miscellaneous as misc
    installation.set_up(auto_login=False)
    userctx.set_user(installation.ADMIN)
    userctx.set_remembered_session(True)
    monkeypatch.setattr(misc._demo, 'is_active', lambda: True)
    assert misc._reset_box(tmp_db) == ''


@pytest.mark.parametrize('user, kept', [
    pytest.param('admin', False, id='Administrator-gewoehnlich'),
    pytest.param('admin', True, id='Administrator-gemerkt'),
    pytest.param('bob', False, id='normaler-Nutzer-gewoehnlich'),
    pytest.param('bob', True, id='normaler-Nutzer-gemerkt'),
    pytest.param(None, True, id='niemand-gemerkt'),
])
def test_the_admin_tools_ask_the_same_questions_as_the_console(console_auth, user, kept):
    userctx.set_mode('multi')
    userctx.set_user(user)
    userctx.set_remembered_session(kept)
    assert auth.admin_tools_allowed(console_auth) is auth.sql_console_allowed(console_auth)
    assert auth.admin_tools_remembered(console_auth) is auth.sql_console_remembered(console_auth)


def test_the_admin_tools_ask_the_console_check_itself(monkeypatch):
    """``admin_tools_allowed`` ist keine Kopie: Wer die Prüfung der Konsole ersetzt (die Tests der Seite *About* und des DB-Exports tun es), ersetzt sie für alle drei Werkzeuge."""
    monkeypatch.setattr(auth, 'sql_console_allowed', lambda db_path=None: 'Konsole')
    monkeypatch.setattr(auth, 'sql_console_remembered', lambda db_path=None: 'gemerkt')
    assert (auth.admin_tools_allowed(), auth.admin_tools_remembered()) == ('Konsole', 'gemerkt')


def test_a_real_mobile_login_that_remembers_cannot_use_the_console_but_the_pc_login_can(server_port, site):
    """Der ganze Weg: Die mobile Anmeldung mit „Angemeldet bleiben“ ergibt eine gemerkte Sitzung, die Anmeldung am PC eine gewöhnliche."""
    phone = SimpleNamespace(headers=cookie(token_of(session_cookies(login(server_port, m='1', remember='1'))[0])), name='admin')
    desk = SimpleNamespace(headers=cookie(token_of(session_cookies(login(server_port))[0])), name='admin')
    for who in (phone, desk):
        who.csrf = auth.csrf_for(who.headers['Cookie'].split('=', 1)[1])
    assert run_sql(server_port, phone, 'SELECT 1').status == 403
    assert json.loads(run_sql(server_port, phone, 'SELECT 1').text)['errors'] == [SENTENCE]
    assert run_sql(server_port, desk, 'SELECT 1').status == 200
    assert SENTENCE in get(server_port, '/about', headers=phone.headers).text and 'id="sql_input"' in get(server_port, '/about', headers=desk.headers).text


def test_the_automatic_login_keeps_the_console(server_port, auto_login):
    resp = post(server_port, '/execute_sql', csrf=auto_login.csrf, form={'sql_commands': 'SELECT 1'})
    assert resp.status == 200 and json.loads(resp.text)['output'] == '1\n1'
    page = get(server_port, '/about').text
    assert 'id="sql_input"' in page and SENTENCE not in page


def test_the_flag_does_not_leak_between_the_requests_of_one_connection(server_port, people):
    """Das Handler-Objekt und sein Thread leben über Keep-Alive: Eine gemerkte Anfrage sperrt die nächste, gewöhnliche nicht – und umgekehrt."""
    kept, ordinary = people.admin_kept, people.admin_plain

    def attempt(conn, who):
        return conn.post('/execute_sql', who.headers, form={'sql_commands': 'SELECT 1'}, csrf=who.csrf).status

    with KeepAlive(server_port) as conn:
        assert [attempt(conn, who) for who in (kept, ordinary, ordinary, kept, ordinary, kept, kept, ordinary)] == [403, 200, 200, 403, 200, 403, 403, 200]
        assert SENTENCE in conn.get('/about', kept.headers).text
        assert 'id="sql_input"' in conn.get('/about', ordinary.headers).text
        assert SENTENCE in conn.get('/about', kept.headers).text
        assert conn.get('/login').status == 200                              # eine Anfrage ohne Sitzung dazwischen
        assert attempt(conn, ordinary) == 200 and attempt(conn, kept) == 403
        assert 'Benutzer' in conn.get('/users', kept.headers).text            # die Seiten der gemerkten Sitzung sind sonst dieselben


def test_the_flag_of_a_connection_with_the_phone_session_does_not_reach_a_later_non_administrator(server_port, people):
    with KeepAlive(server_port) as conn:
        assert conn.post('/execute_sql', people.admin_kept.headers, form={'sql_commands': 'SELECT 1'}, csrf=people.admin_kept.csrf).status == 403
        resp = conn.post('/execute_sql', people.bob_plain.headers, form={'sql_commands': 'SELECT 1'}, csrf=people.bob_plain.csrf)
        assert resp.status == 403 and json.loads(resp.text)['errors'] == [ADMIN_ONLY]         # Nicht-Administrator: sein Satz, nicht der der gemerkten Sitzung
