# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Was von Sitzungen und Benutzern in ``auth.db`` steht und wer dort zugleich schreiben darf.

* Eine Sitzung steht nur als Hash in der Datei: Wer sie liest (eine Kopie des Datenordners, ein anderer Benutzer des Rechners), kann sich damit nicht anmelden.
  Eine Datei mit Token im Klartext stellt der Start um, ohne jemanden abzumelden, und der Klartext bleibt auch in freien Bereichen der Datei nicht stehen.
* Jede Anmeldung räumt abgelaufene Sitzungen ab und beendet die vorige Sitzung desselben Browsers.
* Namen, die sich nur in der Schreibweise unterscheiden, und Gerätenamen von Windows gibt es nicht als neue Benutzer: Dort ist das derselbe bzw. ein gesperrter
  Datenordner. Vorhandene Konten melden sich weiter an.
* „Nur solange es keinen Administrator gibt“ und „nie der letzte Administrator“ gelten auch für gleichzeitige Anfragen.

Namen und Passwörter sind erfundene Testwerte.
"""
import contextlib
import hashlib
import sqlite3
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

import auth
import userctx
from server import handlers
from tests import installation
from tests.http_client import get, own_origin, post, send

PASSWORD = installation.PASSWORD
BASE = 1_800_000_000            # die Uhr der Sitzungen in diesen Tests


@pytest.fixture
def auth_db(tmp_path):
    path = str(tmp_path / 'auth.db')
    auth.create_user('alice', PASSWORD, db_path=path)
    return path


def rows(path=None):
    with contextlib.closing(sqlite3.connect(path or auth.AUTH_DB)) as con:
        return con.execute('SELECT Token, Username, ExpiresAt, Remember FROM Sessions ORDER BY ExpiresAt').fetchall()


def stored(token):
    return 'sha256:' + hashlib.sha256(token.encode()).hexdigest()


def write_plain(path, *sessions):
    """Sitzungen mit ihrem Token im Klartext, wie eine Datei eines älteren Stands sie enthält: ``(Token, Benutzer, Ablauf, gemerkt)``."""
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.executemany('INSERT INTO Sessions (Token, Username, ExpiresAt, Remember) VALUES (?, ?, ?, ?)', sessions)
        con.commit()


# ── Das Token steht nie in der Datei ─────────────────────────────────────────
@pytest.mark.parametrize('remember', [False, True], ids=['gewöhnlich', 'gemerkt'])
def test_the_file_holds_only_the_hash_of_a_token(auth_db, remember):
    token = auth.create_session('alice', db_path=auth_db, remember=remember, now=BASE)
    assert [(row[0], row[1], row[3]) for row in rows(auth_db)] == [(stored(token), 'alice', int(remember))]
    with open(auth_db, 'rb') as file:
        assert token.encode() not in file.read()
    assert auth.use_session(token, auth_db, now=BASE + 5) == ('alice', None, remember)


def test_what_stands_in_the_file_opens_no_session(auth_db):
    auth.create_session('alice', db_path=auth_db, now=BASE)
    in_the_file = rows(auth_db)[0][0]
    assert auth.use_session(in_the_file, auth_db, now=BASE) == (None, None, False)
    assert auth.use_session(in_the_file, auth_db)[0] is None
    auth.delete_session(in_the_file, auth_db)
    assert len(rows(auth_db)) == 1


def test_the_start_converts_plain_tokens_without_logging_anyone_out(auth_db):
    write_plain(auth_db, ('klartext-am-pc-0123456789abcdef', 'alice', BASE + 100, 0), ('klartext-am-handy-0123456789abc', 'alice', BASE + 200, 1))
    auth.init_auth_db(auth_db)
    expected = [(stored('klartext-am-pc-0123456789abcdef'), 'alice', BASE + 100, 0), (stored('klartext-am-handy-0123456789abc'), 'alice', BASE + 200, 1)]
    assert rows(auth_db) == expected
    assert auth.use_session('klartext-am-pc-0123456789abcdef', auth_db, now=BASE)[0] == 'alice'
    assert auth.use_session('klartext-am-handy-0123456789abc', auth_db, now=BASE)[::2] == ('alice', True)
    auth.init_auth_db(auth_db)                                      # ein zweiter Start hasht den Hash nicht noch einmal
    assert [row[0] for row in rows(auth_db)] == [row[0] for row in expected]


@pytest.fixture
def traces_stay(monkeypatch):
    """Was gelöscht oder überschrieben wird, bleibt in freien Bereichen der Datei stehen. Ob SQLite das tut, hängt davon ab, wie es gebaut ist (``secure_delete``)."""
    real = auth._conn

    def connect(db_path=None):
        con = real(db_path)
        con.execute('PRAGMA secure_delete = OFF')
        return con
    monkeypatch.setattr(auth, '_conn', connect)


def test_after_the_conversion_no_plain_token_is_left_anywhere_in_the_file(auth_db, traces_stay):
    """Ein geändertes Feld lässt seinen alten Inhalt sonst in freien Bereichen der Seite stehen – und das Token gälte weiter."""
    names = [f'klartext-{number:03d}-' + 'x' * 30 for number in range(300)]
    write_plain(auth_db, *((name, 'alice', BASE + 100, 0) for name in names))
    with open(auth_db, 'rb') as file:
        assert b'klartext-' in file.read()
    auth.init_auth_db(auth_db)
    with open(auth_db, 'rb') as file:
        assert b'klartext-' not in file.read()
    assert auth.use_session(names[150], auth_db, now=BASE)[0] == 'alice'


@pytest.mark.parametrize('failing, still_logged_in', [('UPDATE', False), ('VACUUM', True)])
def test_a_file_that_cannot_be_written_right_now_does_not_stop_the_start(auth_db, monkeypatch, capsys, failing, still_logged_in):
    write_plain(auth_db, ('klartext-token', 'alice', BASE + 100, 0))
    real = auth._conn

    class Locked:
        """Verbindung, die an dieser einen Stelle auf eine gesperrte Datei trifft."""
        def __init__(self, con):
            self._con = con

        def execute(self, sql, *args):
            if sql.startswith(failing):
                raise sqlite3.OperationalError('database is locked')
            return self._con.execute(sql, *args)

        def executemany(self, sql, *args):
            if sql.startswith(failing):
                raise sqlite3.OperationalError('database is locked')
            return self._con.executemany(sql, *args)

        def __getattr__(self, name):
            return getattr(self._con, name)
    monkeypatch.setattr(auth, '_conn', lambda db_path=None: Locked(real(db_path)))
    auth.init_auth_db(auth_db)
    auth.init_auth_db(auth_db)                                      # auch der nächste Start scheitert daran – und sagt es wieder
    monkeypatch.undo()
    assert capsys.readouterr().out.count('WARNUNG') == 2
    assert (auth.use_session('klartext-token', auth_db, now=BASE)[0] == 'alice') is still_logged_in
    auth.create_session('alice', db_path=auth_db, now=BASE)
    assert all(row[0].startswith('sha256:') for row in rows(auth_db))


def _watching(monkeypatch, wanted):
    """Zählt die Befehle an die Benutzer-Datenbank, die mit ``wanted`` beginnen; ist ``fail`` gesetzt, scheitern sie."""
    real, state = auth._conn, SimpleNamespace(count=0, fail=False)

    class Counting:
        def __init__(self, con):
            self._con = con

        def execute(self, sql, *args):
            if sql.startswith(wanted):
                state.count += 1
                if state.fail:
                    raise sqlite3.OperationalError('database or disk is full')
            return self._con.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._con, name)
    monkeypatch.setattr(auth, '_conn', lambda db_path=None: Counting(real(db_path)))
    return state


def test_a_later_start_catches_up_on_cleaning_the_file(auth_db, traces_stay, monkeypatch):
    """Endete der Prozess nach dem Umstellen oder war die Platte voll, stehen gültige Token noch im Klartext in freien Bereichen: Der nächste Start weiß es."""
    names = [f'klartext-{number:03d}-' + 'x' * 30 for number in range(60)]
    write_plain(auth_db, *((name, 'alice', BASE + 100, 0) for name in names))
    vacuum = _watching(monkeypatch, 'VACUUM')
    vacuum.fail = True
    auth.init_auth_db(auth_db)
    with open(auth_db, 'rb') as file:
        assert b'klartext-' in file.read()
    vacuum.fail = False
    auth.init_auth_db(auth_db)
    with open(auth_db, 'rb') as file:
        assert b'klartext-' not in file.read()
    assert vacuum.count == 2 and auth.use_session(names[7], auth_db, now=BASE)[0] == 'alice'


def test_a_clean_file_is_not_written_again(tmp_path, monkeypatch):
    """Weder eine neue Datei noch eine bereinigte: Das Neuschreiben geschieht einmal, nicht bei jedem Start."""
    auth_db, vacuum = str(tmp_path / 'neu.db'), _watching(monkeypatch, 'VACUUM')
    auth.create_user('alice', PASSWORD, db_path=auth_db)
    auth.init_auth_db(auth_db)
    assert vacuum.count == 0
    write_plain(auth_db, ('klartext-token', 'alice', BASE + 100, 0))
    for _start in range(3):
        auth.init_auth_db(auth_db)
    assert vacuum.count == 1


# ── Aufräumen bei der Anmeldung ──────────────────────────────────────────────
def test_a_new_session_clears_away_what_can_never_be_used_again(auth_db):
    auth.create_user('bob', PASSWORD, db_path=auth_db)
    kept = auth.create_session('bob', db_path=auth_db, now=BASE)
    auth.create_session('bob', db_path=auth_db, now=BASE - auth.SESSION_TTL - 1)                  # abgelaufen, der andere Benutzer
    write_plain(auth_db, ('klartext-token', 'alice', BASE + 500, 0))                              # kein Token trifft diese Zeile
    fresh = auth.create_session('alice', db_path=auth_db, now=BASE)
    assert {row[0] for row in rows(auth_db)} == {stored(kept), stored(fresh)}


def test_a_session_at_its_last_second_is_not_cleared_away(auth_db):
    token = auth.create_session('alice', db_path=auth_db, now=BASE)
    auth.create_session('alice', db_path=auth_db, now=BASE + auth.SESSION_TTL)
    assert auth.use_session(token, auth_db, now=BASE + auth.SESSION_TTL)[0] == 'alice'


def _login(port, name, password=PASSWORD, cookie=None):
    headers = {'Origin': own_origin(port), **({'Cookie': f'session={cookie}'} if cookie else {})}
    resp = post(port, '/login', headers=headers, form={'username': name, 'password': password})
    value = resp.headers['Set-Cookie']
    return resp.status, value and value.split(';')[0].removeprefix('session=')


def test_logging_in_again_ends_the_earlier_session_of_the_same_browser(server_port):
    installation.set_up(auto_login=False)
    first, elsewhere = _login(server_port, 'admin')[1], _login(server_port, 'admin')[1]
    status, second = _login(server_port, 'admin', cookie=first)
    assert status == 303 and second not in (first, elsewhere)
    assert auth.use_session(first)[0] is None
    assert auth.use_session(second)[0] == auth.use_session(elsewhere)[0] == 'admin'


def test_a_failed_login_leaves_the_earlier_session_alone(server_port):
    installation.set_up(auto_login=False)
    first = _login(server_port, 'admin')[1]
    assert _login(server_port, 'admin', 'ganz-falsch', cookie=first) == (200, None)
    assert auth.use_session(first)[0] == 'admin'


# ── Das Sicherheits-Token ────────────────────────────────────────────────────
@pytest.mark.parametrize('token', ['ä', 'é' * 64, '\udcff', '漢字', '0' * 64], ids=['Umlaut', 'Länge', 'Ersatzzeichen', 'Schrift', 'falsch'])
def test_a_token_of_any_characters_is_simply_wrong(token):
    assert auth.check_csrf('eine-sitzung', token) is False


def test_a_token_with_an_umlaut_is_refused_and_no_internal_error(server_port, auto_login, capfd):
    form = post(server_port, '/masterdata/articles/add', headers={'Origin': own_origin(server_port)}, form={'csrf': 'ä', 'name': 'x'})
    head = send(server_port, 'POST', '/invoice/status', {'Origin': own_origin(server_port), 'X-CSRF-Token': 'ä',
                                                         'Content-Type': 'application/json'}, '{}')
    assert [(resp.status, resp.headers['X-CSRF-Stale']) for resp in (form, head)] == [(403, '1')] * 2
    assert 'Traceback' not in capfd.readouterr().err


# ── Namen ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('first, second', [('anna', 'Anna'), ('Anna', 'anna'), ('Team-1', 'TEAM-1'), ('anna', 'anna')])
def test_a_name_that_differs_only_in_case_is_taken(auth_db, first, second):
    auth.create_user(first, PASSWORD, db_path=auth_db)
    with pytest.raises(ValueError) as refused:
        auth.create_user(second, PASSWORD, db_path=auth_db)
    expected = 'Benutzer existiert bereits.' if first == second else (
        f'Es gibt schon den Benutzer „{first}“ – Namen müssen sich in mehr als der Groß- und Kleinschreibung unterscheiden.')
    assert str(refused.value) == expected
    assert [name for name, *_ in auth.list_users(auth_db)] == sorted(['alice', first])


def test_the_app_itself_is_not_stopped_by_another_spelling(auth_db):
    """Der Umzug und der Demo-Modus legen ihr Konto auch neben einem alten „Admin“ oder „Demo“ an – sonst scheiterte jeder Start daran."""
    for old, new in (('Admin', 'admin'), ('Demo', 'demo')):
        with contextlib.closing(sqlite3.connect(auth_db)) as con:
            con.execute("INSERT INTO Users (Username, PwHash, Salt) VALUES (?, x'00', x'00')", (old,))
            con.commit()
        auth.create_user(new, PASSWORD, db_path=auth_db, allow_reserved=True)
        assert auth.user_exists(new, auth_db) and auth.name_taken(new.upper(), auth_db)
        with pytest.raises(ValueError):
            auth.create_user(new, PASSWORD, db_path=auth_db, allow_reserved=True)
    assert auth.name_taken('niemand', auth_db) is False


def test_where_both_spellings_exist_already_the_same_name_is_named_as_taken(auth_db):
    with contextlib.closing(sqlite3.connect(auth_db)) as con:
        con.executemany("INSERT INTO Users (Username, PwHash, Salt) VALUES (?, x'00', x'00')", [('Anna',), ('anna',)])
        con.commit()
    for name in ('Anna', 'anna'):
        with pytest.raises(ValueError) as refused:
            auth.create_user(name, PASSWORD, db_path=auth_db)
        assert str(refused.value) == 'Benutzer existiert bereits.'


@pytest.mark.parametrize('name', ['CON', 'con', 'Prn', 'aux', 'nul', 'COM0', 'com1', 'COM9', 'lpt1', 'LPT9'])
def test_a_device_name_of_windows_is_reserved(auth_db, name):
    with pytest.raises(ValueError) as refused:
        auth.create_user(name, PASSWORD, db_path=auth_db)
    assert str(refused.value) == 'Dieser Benutzername ist reserviert.'


@pytest.mark.parametrize('name', ['console', 'com', 'com10', 'lpt', 'connie', 'nul_1', 'aux-team'])
def test_names_that_only_resemble_a_device_name_are_fine(auth_db, name):
    auth.create_user(name, PASSWORD, db_path=auth_db)
    assert auth.user_exists(name, auth_db)


def test_accounts_that_already_carry_such_names_still_log_in(auth_db):
    salt = b'0' * 16
    with contextlib.closing(sqlite3.connect(auth_db)) as con:
        con.executemany('INSERT INTO Users (Username, PwHash, Salt) VALUES (?, ?, ?)', [(name, auth._scrypt(PASSWORD, salt), salt) for name in ('CON', 'Anna', 'anna')])
        con.commit()
    assert [auth.attempt_login(name, PASSWORD, auth_db)[0] for name in ('CON', 'Anna', 'anna')] == ['ok'] * 3
    auth.set_password('CON', 'neues-geheimnis', auth_db)
    assert auth.attempt_login('CON', 'neues-geheimnis', auth_db)[0] == 'ok'


@pytest.mark.parametrize('name', ['anna\n', 'anna\r\n', '\nanna', 'an na', 'änna'])
def test_a_line_break_is_no_part_of_a_name(auth_db, name):
    assert auth.valid_username(name) is False
    with pytest.raises(ValueError):
        auth.create_user(name, PASSWORD, db_path=auth_db)


# ── Zugleich ─────────────────────────────────────────────────────────────────
def _together(*calls):
    """Die Aufrufe gleichzeitig ausführen; liefert ihre Ergebnisse (bei einer Ausnahme die Ausnahme) in der Reihenfolge der Aufrufe."""
    results, start = [None] * len(calls), threading.Barrier(len(calls))

    def run(place, call):
        start.wait(10)
        try:
            results[place] = call()
        except Exception as failure:
            results[place] = failure
    threads = [threading.Thread(target=run, args=item) for item in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return results


def test_the_first_setup_makes_exactly_one_administrator(monkeypatch):
    """Alle sechs haben die Frage „gibt es schon einen?“ mit Nein beantwortet, bevor der erste sein Konto anlegt."""
    waiting, original = threading.Barrier(6), auth._hash

    def together(password, salt, wait=None):
        waiting.wait(10)
        return original(password, salt, wait)
    monkeypatch.setattr(auth, '_hash', together)
    form = {'login': ['password'], 'password': [PASSWORD], 'password2': [PASSWORD]}
    results = _together(*(lambda name=f'chef{number}': handlers.handle_setup_start({'username': [name], **form}) for number in range(6)))
    made = [result for result in results if result[0]]
    assert len(made) == 1 and [result for result in results if result[0] is None] == [(None, '', False, None)] * 5
    assert auth.list_users()[0][:2] == (made[0][1], 1) and len(auth.list_users()) == 1
    assert userctx.get_mode() == 'multi' and userctx.get_auto_login() is None


def test_between_the_check_and_the_entry_nobody_else_can_write(auth_db, monkeypatch):
    real, tried = auth._conn, []

    class Watched:
        """Verbindung, neben der eine zweite anlegen will, sobald die Prüfung vorbei ist."""
        def __init__(self, con):
            self._con = con

        def execute(self, sql, *args):
            if sql.startswith('INSERT INTO Users'):
                with contextlib.closing(sqlite3.connect(auth_db, timeout=0)) as other, pytest.raises(sqlite3.OperationalError):
                    other.execute("INSERT INTO Users (Username, PwHash, Salt, IsAdmin) VALUES ('schneller', x'00', x'00', 1)")
                tried.append(sql)
            return self._con.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._con, name)
    monkeypatch.setattr(auth, '_conn', lambda db_path=None: Watched(real(db_path)))
    auth.create_user('chef', PASSWORD, db_path=auth_db, first_admin=True)
    monkeypatch.undo()
    assert len(tried) == 1 and [name for name, admin, _ in auth.list_users(auth_db) if admin] == ['chef']


def test_a_lost_race_for_the_first_setup_changes_no_setting(monkeypatch):
    """Wer zu spät kommt, schaltet auch die automatische Anmeldung nicht ein oder aus."""
    original = auth._hash

    def overtaken(password, salt, wait=None):
        monkeypatch.setattr(auth, '_hash', original)
        assert handlers.handle_setup_start({'username': ['schneller'], 'login': ['password'], 'password': [PASSWORD], 'password2': [PASSWORD]})[0] is True
        return original(password, salt, wait)
    monkeypatch.setattr(auth, '_hash', overtaken)
    assert handlers.handle_setup_start({'username': ['zweiter'], 'login': ['none']}) == (None, '', False, None)
    assert [name for name, *_ in auth.list_users()] == ['schneller'] and userctx.get_auto_login() is None


@pytest.mark.parametrize('write', [lambda name: auth.set_admin(name, False, keep_last_admin=True), lambda name: auth.delete_user(name, keep_last_admin=True)],
                         ids=['herabstufen', 'löschen'])
def test_the_last_administrator_stays_whoever_asks_at_the_same_time(write):
    for _attempt in range(5):
        for name in ('anton', 'berta'):
            auth.init_auth_db()
            if not auth.user_exists(name):
                auth.create_user(name, PASSWORD)
            auth.set_admin(name, True)
        results = _together(lambda: write('anton'), lambda: write('berta'))
        assert sorted(type(result).__name__ for result in results) == ['LastAdmin', 'NoneType']
        assert auth.count_admins() == 1


def test_the_only_administrator_may_be_confirmed_as_one():
    """Ein Klick aus einem älteren Fenster auf „Administrator machen“: Er ist es schon, abzulehnen gibt es nichts."""
    auth.create_user('anton', PASSWORD, is_admin=True)
    assert 'info=' in handlers.handle_user_toggle_admin({'username': ['anton'], 'admin': ['1']}) and auth.is_admin('anton')


def test_the_handlers_name_the_last_administrator():
    auth.create_user('anton', PASSWORD, is_admin=True)
    auth.create_user('berta', PASSWORD)
    delete = handlers.handle_user_delete({'username': ['anton']})
    demote = handlers.handle_user_toggle_admin({'username': ['anton'], 'admin': ['0']})
    assert [parse_qs(urlsplit(target).query)['err'][0] for target in (delete, demote)] == [
        'Der letzte Administrator kann nicht gelöscht werden.', 'Der letzte Administrator kann nicht herabgestuft werden.']
    assert auth.is_admin('anton')
    assert 'info=' in handlers.handle_user_delete({'username': ['berta']})            # wer kein Administrator ist, lässt sich löschen


def test_logins_beyond_the_queue_are_turned_away_at_once(auth_db):
    """Beide Plätze zum Hashen sind belegt: So viele Anmeldungen, wie die Reihe fasst, warten; die nächste bekommt sofort „ausgelastet“, gezählt wird nichts."""
    for _slot in range(2):
        assert auth._HASH_SLOTS.acquire(timeout=5)
    released = 0
    waiting = [threading.Thread(target=auth.attempt_login, args=(f'niemand{number}', PASSWORD, auth_db)) for number in range(auth.LOGIN_QUEUE)]
    try:
        for thread in waiting:
            thread.start()
        deadline = time.monotonic() + 8
        while auth._LOGIN_QUEUE._value and time.monotonic() < deadline:
            time.sleep(0.01)
        started = time.monotonic()
        assert auth.attempt_login('alice', PASSWORD, auth_db) == ('busy', 0)
        assert time.monotonic() - started < 2
        assert auth._known_failures == {}
    finally:
        for _slot in range(2):
            auth._HASH_SLOTS.release()
            released += 1
        for thread in waiting:
            thread.join(30)
    assert released == 2 and auth.attempt_login('alice', PASSWORD, auth_db) == ('ok', 0)      # danach ist die Reihe wieder frei
