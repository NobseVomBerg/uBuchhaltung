# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Benutzerverwaltung und Sicherungen in einer Sitzung mit „Angemeldet bleiben“ (``docs/regeln/sicherheit.md``, ``docs/regeln/mobil.md``).

Eine gemerkte Sitzung (``auth.remembered_request``) hat zu diesen beiden Bereichen keinen Zugang – sonst ließe sich die Sperre der SQL-Konsole umgehen: ein eigenes
Passwort setzen und sich am PC damit anmelden, die automatische Anmeldung einschalten, einen zweiten Administrator anlegen.

* **Benutzerverwaltung:** Jede schreibende Aktion unter ``/users/`` (Anlegen, Löschen, Passwort setzen – auch das eigene –, Administrator-Recht, automatische
  Anmeldung) antwortet einem Administrator in einer gemerkten Sitzung 403 mit ``pages.FUNCTION_REMEMBERED_TEXT``, in der Form der Ablehnung für Nicht-Administratoren,
  bevor etwas gelesen oder geschrieben wird; ein Nicht-Administrator bekommt weiter seine Ablehnung. Die Seite ``/users`` zeigt die Liste und statt der Formulare den Satz.
* **Sicherungen:** ``POST /backup/create``, ``/backup/restore``, ``/backup/delete``, ``/backup/leftovers/remove`` und ``GET /backup/download`` antworten JEDEM Benutzer in
  einer gemerkten Sitzung 403 als Klartext mit diesem Satz – nichts geschrieben, nie eine Datei, auch dann, wenn die Anfrage sonst scheitern würde (kein Nachsehen im
  Ordner ``backup/``). Die Seite *Daten* zeigt in den Kästen der Sicherungen den Satz statt der Formulare und Verweise; die Kästen mit Befunden bleiben.
* Abmelden, alle übrigen Seiten und Rechte der Sitzung, die gewöhnliche und die automatische Anmeldung bleiben, wie sie waren.

Alle Namen und Passwörter sind erfundene Testwerte; 7-Zip ist abgeschaltet (Archive entstehen als .zip).
"""
import contextlib
import html
import json
import os
import re
import sqlite3
import urllib.parse

import pytest

import auth
import userctx
from server import backup as backup_mod
from server import pages, pages_users
from server import pages_miscellaneous as misc
from tests import installation
from tests.dom_helpers import data_block, Dom
from tests.http_client import KeepAlive, get, post
from tests.page_js import NO_NODE, use_page
from tests.shortcuts import backup_names, password_ok
from tests.test_remember_session import (FUNCTION_SENTENCE, SENTENCE, booking_count, console_auth, login, people, row_of,  # noqa: F401  (Fixtures)
                                         run_sql, session_cookies, user_dir)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAIN = 'text/plain; charset=utf-8'
ADMIN_REFUSAL = '<h1>403</h1><p>Kein Zugriff – Administratorrechte erforderlich.</p>'
REMEMBERED_REFUSAL = f'<h1>403</h1><p>{FUNCTION_SENTENCE}</p>'
NEW_PASSWORD = 'neu-geheim-123'
NAMES = ['admin', 'bob']


@pytest.fixture(autouse=True)
def no_sevenzip(monkeypatch):
    monkeypatch.setattr(backup_mod, '_find_sevenzip', lambda: None)


# ── Hilfen ─────────────────────────────────────────────────────────────────────────────
def auth_state():
    """Alles, was die Benutzerverwaltung ändern kann: Benutzer mit Passwort-Hash und Recht, Sitzungen, Konfiguration (automatische Anmeldung)."""
    with contextlib.closing(sqlite3.connect(auth.AUTH_DB)) as con:
        users = con.execute('SELECT Username, PwHash, Salt, IsAdmin FROM Users ORDER BY Username').fetchall()
        sessions = con.execute('SELECT Token, Username, ExpiresAt, Remember FROM Sessions ORDER BY Token').fetchall()
    return users, sessions, installation.read_config()


def sessions_of(people, name):
    """``(gemerkte, gewöhnliche)`` Sitzung des Benutzers ``name`` aus der Fixture ``people``."""
    return getattr(people, f'{name}_kept'), getattr(people, f'{name}_plain')


def assert_refused_in_plain_text(resp):
    assert resp.status == 403 and resp.text == FUNCTION_SENTENCE
    assert resp.headers['Content-Type'] == PLAIN
    assert 'Location' not in resp.headers and 'Content-Disposition' not in resp.headers


def stock_up(who):
    """Was die Sicherungen eines Benutzers brauchen: ein echtes Archiv (nur Datenbank, vor der Buchung), danach eine Buchung, ein Ordner und eine Kopie
    einer abgebrochenen Wiederherstellung. Liefert den Namen des Archivs."""
    archive = backup_mod.create_backup(user_dir(who), who.db.db_name, 'db').path
    who.db.insert_booking('2026-01-05', 10, text='Probe')
    folder = os.path.join(user_dir(who), 'backup', 'replaced_ab12cd34')
    os.makedirs(folder)
    for path, content in ((os.path.join(folder, 'stand.txt'), b'vorher'), (os.path.join(user_dir(who), 'notiz.txt'), b'Ziel'),
                          (os.path.join(user_dir(who), 'notiz.txt.restore_tmp'), b'Kopie')):
        with open(path, 'wb') as handle:
            handle.write(content)
    return os.path.basename(archive)


@pytest.fixture
def stocked(people):
    """``{Benutzer: Name seines Archivs}`` für ``admin`` und ``bob``."""
    return {name: stock_up(getattr(people, f'{name}_plain')) for name in NAMES}


# ── Das Merkmal: ``auth.remembered_request`` ────────────────────────────────────────────
@pytest.mark.parametrize('mode, kept, expected', [
    pytest.param('multi', True, True, id='eingerichtet-gemerkt'),
    pytest.param('multi', False, False, id='eingerichtet-gewoehnlich'),
    pytest.param(None, True, False, id='ohne-Einrichtung-gemerkt'),
    pytest.param(None, False, False, id='ohne-Einrichtung-gewoehnlich'),
])
def test_the_predicate_is_the_flag_of_a_set_up_installation(mode, kept, expected):
    if mode:
        userctx.set_mode(mode)
    userctx.set_remembered_session(kept)
    assert auth.remembered_request() is expected


@pytest.mark.parametrize('user', [None, 'admin', 'bob'], ids=['niemand', 'Administrator', 'normaler-Nutzer'])
def test_the_predicate_holds_for_every_user_not_only_for_administrators(console_auth, user):
    userctx.set_mode('multi')
    userctx.set_user(user)
    userctx.set_remembered_session(True)
    assert auth.remembered_request() is True


def test_the_automatic_login_is_no_remembered_session():
    userctx.set_mode('multi')
    userctx.set_user('admin')
    userctx.set_auto_login_active(True)
    assert auth.remembered_request() is False


@pytest.mark.parametrize('remembered', [True, False])
def test_the_console_and_the_admin_tools_are_built_on_the_predicate(console_auth, monkeypatch, remembered):
    """Wer die Frage ersetzt (die Tests tun es), ersetzt sie für die Konsole, den DB-Export, „Bestand leeren“, die Benutzerverwaltung und die Sicherungen."""
    userctx.set_mode('multi')
    userctx.set_user('admin')
    monkeypatch.setattr(auth, 'remembered_request', lambda: remembered)
    assert auth.sql_console_allowed(console_auth) is (not remembered) and auth.sql_console_remembered(console_auth) is remembered
    assert auth.admin_tools_allowed(console_auth) is (not remembered) and auth.admin_tools_remembered(console_auth) is remembered


# ── Die Routen sind vollständig erfasst ─────────────────────────────────────────────────
USER_FORMS = {
    '/users/create': {'username': 'carol', 'password': 'carol-geheim-1', 'is_admin': '1'},
    '/users/delete': {'username': 'bob'},
    '/users/reset-password': {'username': 'bob', 'password': NEW_PASSWORD},
    '/users/toggle-admin': {'username': 'bob', 'admin': '1'},
    '/users/auto-login': {'action': 'enable'},
}
#: Was die Route bewirkt, wenn sie läuft – vorher falsch, danach wahr
USER_EFFECTS = {
    '/users/create': lambda: auth.user_exists('carol') and auth.is_admin('carol'),
    '/users/delete': lambda: not auth.user_exists('bob'),
    '/users/reset-password': lambda: password_ok('bob', NEW_PASSWORD),
    '/users/toggle-admin': lambda: auth.is_admin('bob'),
    '/users/auto-login': lambda: userctx.get_auto_login() == 'admin',
}
BACKUP_ROUTES = {'/backup/create', '/backup/restore', '/backup/delete', '/backup/leftovers/remove', '/backup/download'}


def test_the_tables_of_this_file_name_every_route_the_server_knows():
    """Kommt in ``server/app.py`` eine Adresse unter ``/users/`` oder ``/backup/`` dazu, steht sie hier noch nicht – und dieser Test scheitert, bis sie gesperrt und geprüft ist."""
    with open(os.path.join(ROOT, 'server', 'app.py'), encoding='utf-8') as handle:
        source = handle.read()
    assert set(re.findall(r'"(/users/[a-z-]+)"', source)) == set(USER_FORMS) == set(USER_EFFECTS)
    assert set(re.findall(r'"(/backup/[a-z/]+)"', source)) == BACKUP_ROUTES


# ── Benutzerverwaltung: die Routen ──────────────────────────────────────────────────────
@pytest.mark.parametrize('route', sorted(USER_FORMS))
def test_a_remembered_administrator_is_refused_on_each_user_route_and_nothing_changes(server_port, people, route):
    kept, bob = people.admin_kept, people.bob_plain
    before = auth_state()
    assert not USER_EFFECTS[route]()
    resp = post(server_port, route, headers=kept.headers, csrf=kept.csrf, form=USER_FORMS[route])
    other = post(server_port, route, headers=bob.headers, csrf=bob.csrf, form=USER_FORMS[route])
    assert (resp.status, other.status) == (403, 403) and resp.headers['Content-Type'] == other.headers['Content-Type']       # Status und Form der Ablehnung für Nicht-Administratoren
    assert resp.text == REMEMBERED_REFUSAL and other.text == ADMIN_REFUSAL
    assert 'Location' not in resp.headers
    assert auth_state() == before and not USER_EFFECTS[route]()


@pytest.mark.parametrize('route', sorted(USER_FORMS))
def test_a_non_administrator_is_refused_as_before_in_either_session(server_port, people, route):
    before = auth_state()
    for who in (people.bob_plain, people.bob_kept):
        resp = post(server_port, route, headers=who.headers, csrf=who.csrf, form=USER_FORMS[route])
        assert resp.status == 403 and resp.text == ADMIN_REFUSAL
    assert auth_state() == before


@pytest.mark.parametrize('route', sorted(USER_FORMS))
def test_an_administrator_with_an_ordinary_session_uses_each_user_route_as_before(server_port, people, route):
    plain = people.admin_plain
    assert not USER_EFFECTS[route]()
    resp = post(server_port, route, headers=plain.headers, csrf=plain.csrf, form=USER_FORMS[route])
    assert resp.status == 303 and resp.headers['Location'].startswith('/users?info='), (resp.status, resp.headers.get('Location'), resp.text)
    assert USER_EFFECTS[route]()


def test_the_lock_is_checked_before_anything_is_read(server_port, people):
    """Eine Anfrage, die sonst an ihren Angaben scheiterte (Benutzer unbekannt, Passwort zu kurz), bekommt aus einer gemerkten Sitzung trotzdem den Satz."""
    kept = people.admin_kept
    for route, form in (('/users/delete', {'username': 'gibt-es-nicht'}), ('/users/reset-password', {'username': 'bob', 'password': 'kurz'}),
                        ('/users/auto-login', {'action': 'unbekannt'}), ('/users/create', {})):
        resp = post(server_port, route, headers=kept.headers, csrf=kept.csrf, form=form)
        assert (resp.status, resp.text) == (403, REMEMBERED_REFUSAL), route


# ── Benutzerverwaltung: die beiden Wege, die Sperre der Konsole zu umgehen ───────────────
def test_a_remembered_administrator_cannot_set_the_own_password_to_log_in_at_the_pc(server_port, people):
    kept = people.admin_kept
    before = auth_state()
    resp = post(server_port, '/users/reset-password', headers=kept.headers, csrf=kept.csrf, form={'username': 'admin', 'password': NEW_PASSWORD})
    assert (resp.status, resp.text) == (403, REMEMBERED_REFUSAL)
    assert auth_state() == before                                         # Passwort, Sitzungen und Einstellungen sind, wie sie waren
    unchanged = login(server_port, password=NEW_PASSWORD)
    assert unchanged.status != 303 and session_cookies(unchanged) == []   # das gewählte Passwort gilt nicht
    assert password_ok('admin', installation.PASSWORD) and not password_ok('admin', NEW_PASSWORD)
    assert row_of(kept.token) is not None                                  # die Sitzung blieb, und sie ist weiter eine gemerkte
    refused = run_sql(server_port, kept, 'SELECT 1')
    assert refused.status == 403 and json.loads(refused.text)['errors'] == [SENTENCE]


def test_a_remembered_administrator_cannot_switch_on_the_automatic_login_to_reach_the_console(server_port, people):
    kept = people.admin_kept
    before = auth_state()
    resp = post(server_port, '/users/auto-login', headers=kept.headers, csrf=kept.csrf, form={'action': 'enable'})
    assert (resp.status, resp.text) == (403, REMEMBERED_REFUSAL)
    assert auth_state() == before and userctx.get_auto_login() is None
    anonymous = get(server_port, '/about')
    assert anonymous.status == 303 and anonymous.headers['Location'] == '/login'      # ohne Passwort ist niemand angemeldet
    refused = run_sql(server_port, kept, 'SELECT 1')
    assert refused.status == 403 and json.loads(refused.text)['errors'] == [SENTENCE]


def test_a_remembered_administrator_cannot_create_a_second_administrator(server_port, people):
    kept = people.admin_kept
    resp = post(server_port, '/users/create', headers=kept.headers, csrf=kept.csrf,
                form={'username': 'mallory', 'password': 'mallory-123', 'is_admin': '1'})
    assert (resp.status, resp.text) == (403, REMEMBERED_REFUSAL)
    assert not auth.user_exists('mallory')
    attempt = login(server_port, username='mallory', password='mallory-123')
    assert attempt.status != 303 and session_cookies(attempt) == []


def test_the_lock_follows_each_request_of_a_connection(server_port, people):
    """Das Handler-Objekt lebt über Keep-Alive: Eine gemerkte Anfrage sperrt die nächste, gewöhnliche nicht – und umgekehrt."""
    kept, plain = people.admin_kept, people.admin_plain
    with KeepAlive(server_port) as conn:
        def create(who, name):
            return conn.post('/users/create', who.headers, form={'username': name, 'password': 'carol-geheim-1'}, csrf=who.csrf).status
        assert [create(kept, 'user_a'), create(plain, 'user_b'), create(kept, 'user_c'), create(plain, 'user_d')] == [403, 303, 403, 303]
    assert [auth.user_exists(name) for name in ('user_a', 'user_b', 'user_c', 'user_d')] == [False, True, False, True]


# ── Benutzerverwaltung: die Seite ───────────────────────────────────────────────────────
def test_the_users_page_for_each_kind_of_session(server_port, people):
    ordinary = get(server_port, '/users', headers=people.admin_plain.headers).text
    assert all(f'action="{route}"' in ordinary for route in USER_FORMS) and '<th>Aktionen</th>' in ordinary
    assert FUNCTION_SENTENCE not in ordinary

    page = get(server_port, '/users', headers=people.admin_kept.headers).text
    main = page.split('<div class="grid1Col700 gridMain">')[1].split('<div id="app_confirm"')[0]                    # der Inhalt der Seite ohne das Gerüst der Fußzeile
    assert '<form' not in main and '<input' not in main and '<button' not in main and 'csrf' not in main              # kein Formular, kein Feld, kein Knopf, kein Token
    assert all(route not in page for route in USER_FORMS) and '<th>Aktionen</th>' not in page
    assert page.count(FUNCTION_SENTENCE) == 1 and f'<p class="hint">{FUNCTION_SENTENCE}</p>' in page
    assert re.findall(r'<tr><td>([^<]+)</td><td style="text-align:center">', page) == ['admin', 'bob']                 # die Liste bleibt lesbar

    for who in (people.bob_plain, people.bob_kept):                                                                     # Nicht-Administratoren: wie bisher
        other = get(server_port, '/users', headers=who.headers)
        assert other.status == 403 and other.text == ADMIN_REFUSAL


def test_the_hint_of_the_users_page_is_masked_like_every_text_put_into_a_page(monkeypatch):
    userctx.set_mode('multi')
    userctx.set_remembered_session(True)
    monkeypatch.setattr(pages_users, 'FUNCTION_REMEMBERED_TEXT', '<b>"x"</b> & \'y\'')
    page = pages_users.PageUsers('admin', [('admin', 1, '2026-01-01')], 'token')
    assert '<p class="hint">&lt;b&gt;&quot;x&quot;&lt;/b&gt; &amp; &#x27;y&#x27;</p>' in page and '<b>"x"</b>' not in page


def test_the_refusal_of_the_user_routes_is_masked_like_every_text_put_into_a_page(server_port, people, monkeypatch):
    monkeypatch.setattr(pages, 'FUNCTION_REMEMBERED_TEXT', '<b>"x"</b> & \'y\'')
    kept = people.admin_kept
    resp = post(server_port, '/users/create', headers=kept.headers, csrf=kept.csrf, form=USER_FORMS['/users/create'])
    assert resp.status == 403 and resp.text == '<h1>403</h1><p>&lt;b&gt;&quot;x&quot;&lt;/b&gt; &amp; &#x27;y&#x27;</p>'


# ── Sicherungen: die Routen, für jeden Benutzer ─────────────────────────────────────────
@pytest.mark.parametrize('name', NAMES)
def test_creating_a_backup_for_each_kind_of_session(server_port, people, name):
    kept, plain = sessions_of(people, name)
    folder = user_dir(plain)
    assert_refused_in_plain_text(post(server_port, '/backup/create', headers=kept.headers, csrf=kept.csrf, form={'scope': 'db'}))
    assert backup_names(folder) == [] and not os.path.exists(os.path.join(folder, 'backup'))
    ordinary = post(server_port, '/backup/create', headers=plain.headers, csrf=plain.csrf, form={'scope': 'db'})
    assert ordinary.status == 303 and ordinary.headers['Location'].startswith('/miscellaneous?backup=ok&file=')
    assert len(backup_names(folder)) == 1


@pytest.mark.parametrize('name', NAMES)
def test_downloading_a_backup_for_each_kind_of_session(server_port, people, stocked, name):
    kept, plain = sessions_of(people, name)
    archive = stocked[name]
    with open(os.path.join(user_dir(plain), 'backup', archive), 'rb') as handle:
        content = handle.read()
    refused = get(server_port, '/backup/download?file=' + urllib.parse.quote(archive, safe=''), headers=kept.headers)
    assert_refused_in_plain_text(refused)
    assert content not in refused.body                                            # nie die Datei
    unknown = get(server_port, '/backup/download?file=gibt-es-nicht.zip', headers=kept.headers)
    assert_refused_in_plain_text(unknown)                                          # dieselbe Antwort: Es wird nicht nachgesehen, ob es die Sicherung gibt
    assert_refused_in_plain_text(get(server_port, '/backup/download', headers=kept.headers))
    ordinary = get(server_port, '/backup/download?file=' + urllib.parse.quote(archive, safe=''), headers=plain.headers)
    assert ordinary.status == 200 and ordinary.body == content and ordinary.headers['Content-Disposition'].startswith('attachment')


@pytest.mark.parametrize('name', NAMES)
def test_deleting_a_backup_for_each_kind_of_session(server_port, people, stocked, name):
    kept, plain = sessions_of(people, name)
    archive = stocked[name]
    path = os.path.join(user_dir(plain), 'backup', archive)
    assert_refused_in_plain_text(post(server_port, '/backup/delete', headers=kept.headers, csrf=kept.csrf, form={'file': archive}))
    assert os.path.isfile(path)
    assert_refused_in_plain_text(post(server_port, '/backup/delete', headers=kept.headers, csrf=kept.csrf, form={'file': 'gibt-es-nicht.zip'}))
    assert_refused_in_plain_text(post(server_port, '/backup/delete', headers=kept.headers, csrf=kept.csrf, form={}))
    ordinary = post(server_port, '/backup/delete', headers=plain.headers, csrf=plain.csrf, form={'file': archive})
    assert ordinary.status == 303 and ordinary.headers['Location'].startswith('/miscellaneous?backup_delete=ok&msg=')
    assert not os.path.exists(path)


@pytest.mark.parametrize('name', NAMES)
def test_restoring_a_backup_for_each_kind_of_session(server_port, people, stocked, name):
    kept, plain = sessions_of(people, name)
    archive = stocked[name]
    folder = os.path.join(user_dir(plain), 'backup')
    listing = sorted(os.listdir(folder))
    assert booking_count(plain) == 1
    for form in ({'archive': archive, 'mode': 'overwrite'}, {'archive': archive, 'mode': 'wipe'}, {'archive': 'gibt-es-nicht.zip'}, {}):
        assert_refused_in_plain_text(post(server_port, '/backup/restore', headers=kept.headers, csrf=kept.csrf, form=form))
    assert booking_count(plain) == 1 and sorted(os.listdir(folder)) == listing             # nichts zurückgespielt, keine Zwischenordner, keine Kopie des alten Stands
    ordinary = post(server_port, '/backup/restore', headers=plain.headers, csrf=plain.csrf, form={'archive': archive, 'mode': 'overwrite'})
    assert ordinary.status == 303 and ordinary.headers['Location'].startswith('/miscellaneous?restore=ok&file='), ordinary.headers.get('Location')
    assert booking_count(plain) == 0


@pytest.mark.parametrize('name', NAMES)
def test_removing_leftovers_for_each_kind_of_session(server_port, people, stocked, name):
    kept, plain = sessions_of(people, name)
    folder = os.path.join(user_dir(plain), 'backup', 'replaced_ab12cd34')
    copy = os.path.join(user_dir(plain), 'notiz.txt.restore_tmp')
    chosen = {'confirm_word': 'ENTFERNEN', 'folder': 'replaced_ab12cd34', 'temp_files': '1', 'temp_count': '1'}
    assert_refused_in_plain_text(post(server_port, '/backup/leftovers/remove', headers=kept.headers, csrf=kept.csrf, form=chosen))
    assert_refused_in_plain_text(post(server_port, '/backup/leftovers/remove', headers=kept.headers, csrf=kept.csrf, form={}))       # auch ohne das Bestätigungswort der Satz
    assert os.path.isdir(folder) and os.path.isfile(copy)
    ordinary = post(server_port, '/backup/leftovers/remove', headers=plain.headers, csrf=plain.csrf, form=chosen)
    assert ordinary.status == 303 and ordinary.headers['Location'].startswith('/miscellaneous?leftovers=ok&msg=')
    assert not os.path.exists(folder) and not os.path.exists(copy)


# ── Sicherungen: die Seite Daten ────────────────────────────────────────────────────────
BACKUP_MARKS = ('/backup/create', '/backup/restore', '/backup/download', '/backup/delete', '/backup/leftovers/remove',
                'name="scope"', 'name="archive"', 'name="folder"', 'name="temp_files"', 'name="confirm_word"')
BACKUP_RESULTS = ['backup', 'backup_delete', 'restore', 'leftovers']                    # was die Seite nach einer Weiterleitung melden darf


def results(page):
    return data_block(Dom(page), 'DATA_PAGE')['results']


@pytest.mark.parametrize('name', NAMES)
def test_the_data_page_for_each_kind_of_session(server_port, people, stocked, name):
    kept, plain = sessions_of(people, name)
    ordinary = get(server_port, '/miscellaneous', headers=plain.headers).text
    assert all(mark in ordinary for mark in BACKUP_MARKS) and stocked[name] in ordinary
    assert results(ordinary) == BACKUP_RESULTS + (['reset'] if name == 'admin' else [])
    assert FUNCTION_SENTENCE not in ordinary

    page = get(server_port, '/miscellaneous', headers=kept.headers).text
    assert [mark for mark in BACKUP_MARKS if mark in page] == [] and results(page) == []       # kein Formular, kein Feld, kein Verweis, keine Meldung
    assert stocked[name] not in page and 'Vorhandene Sicherungen' not in page                  # auch die Liste der Sicherungen mit ihren Verweisen steht nicht da
    assert page.count(FUNCTION_SENTENCE) == (4 if name == 'admin' else 3)                      # Datensicherung, Wiederherstellung, Reste, dem Administrator auch „Bestand leeren“
    for title in ('&#x1F4BE; Datensicherung', '&#x267B;&#xFE0F; Wiederherstellung', 'Reste abgebrochener Wiederherstellungen'):
        assert re.search(re.escape(title) + r'</h2>.*?<p class="hint">', page, re.S) and title in page


@NO_NODE
@pytest.mark.parametrize('key, shown', [
    ('backup', 'Backup erstellt: a.zip (0 KB)'), ('backup_delete', 'Sicherung gelöscht: Text'), ('restore', 'Backup wiederhergestellt: a.zip. Text'), ('leftovers', 'Text'),
    ('reset', 'Bestand geleert: Text')])
def test_a_link_makes_the_page_tell_a_result_only_where_the_session_has_the_box(server_port, people, tmp_path, key, shown):
    kept, plain = sessions_of(people, 'admin')
    path = f'/miscellaneous?{key}=ok&file=a.zip&msg=Text'
    assert use_page(tmp_path, server_port, path, 'out.shown = message();', headers=plain.headers)['shown'] == shown
    assert use_page(tmp_path, server_port, path, 'out.shown = message();', headers=kept.headers)['shown'] == ''


@pytest.mark.parametrize('name', NAMES)
def test_the_boxes_with_findings_stay_for_a_remembered_session(server_port, people, stocked, name):
    kept, plain = sessions_of(people, name)
    with contextlib.closing(sqlite3.connect(plain.db.db_name)) as con:
        con.execute("UPDATE Bookings SET Amount = 'Text'")
        con.execute('CREATE TRIGGER fremd_t AFTER INSERT ON Bookings BEGIN SELECT 1; END')
        con.commit()
    page = get(server_port, '/miscellaneous', headers=kept.headers).text
    assert html.escape(misc.numbers_line('Bookings', 'Amount', 1), quote=True) in page                              # Werte, die keine Zahlen sind
    assert html.escape(misc.foreign_line('trigger', 'fremd_t', 'Bookings'), quote=True) in page                     # Trigger und Sichten
    assert 'replaced_ab12cd34' in page and '1 Zwischendatei' in page and html.escape(misc.LEFTOVERS_HINT) in page     # was an Resten liegt
    leftovers = page.split('Reste abgebrochener Wiederherstellungen</h2>')[1].split('</div>')[0]
    assert 'type="checkbox"' not in leftovers and '<form' not in leftovers and '<input' not in leftovers and '<button' not in leftovers
    assert f'<p class="hint">{FUNCTION_SENTENCE}</p>' in leftovers


def test_the_hints_of_the_data_page_are_masked_like_every_text_put_into_a_page(monkeypatch):
    installation.set_up(auto_login=False)
    db = installation.open_db(installation.ADMIN)
    userctx.set_user(installation.ADMIN)
    userctx.set_remembered_session(True)
    os.makedirs(os.path.join(userctx.user_data_dir(), 'backup', 'replaced_ab12cd34'))
    monkeypatch.setattr(misc, 'FUNCTION_REMEMBERED_TEXT', '<b>"x"</b> & \'y\'')
    page = misc.PageMiscellaneous(db)
    assert page.count('<p class="hint">&lt;b&gt;&quot;x&quot;&lt;/b&gt; &amp; &#x27;y&#x27;</p>') == 4 and '<b>"x"</b>' not in page       # Datensicherung, Wiederherstellung, Reste, Bestand leeren


def test_the_data_page_of_the_automatic_login_stays_as_it_was(server_port, auto_login):
    page = get(server_port, '/miscellaneous').text
    assert FUNCTION_SENTENCE not in page and all(mark in page for mark in ('/backup/create', 'name="scope"', '/data/reset'))
    assert results(page) == BACKUP_RESULTS + ['reset']


# ── Was bleibt ──────────────────────────────────────────────────────────────────────────
def test_a_remembered_session_keeps_its_business_routes_and_can_always_log_out(server_port, people):
    kept = people.admin_kept
    saved = post(server_port, '/masterdata/dashboard-view', headers=kept.headers, csrf=kept.csrf, form={'view': '1'})
    assert saved.status == 303 and saved.headers['Location'].startswith('/masterdata?msg=')
    left = post(server_port, '/logout', headers=kept.headers, csrf=kept.csrf, form={'m': '1'})
    assert left.status == 303 and row_of(kept.token) is None
