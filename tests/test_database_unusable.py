# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Lässt sich mit der Datenbank nicht arbeiten, bleibt der Weg zurück offen.

* Ist sie beschädigt oder neuer als das Programm, zeigt jede Seite, die sie braucht, den Grund und die Wiederherstellung; ``POST /backup/restore`` öffnet sie nicht.
* Bei jedem anderen Fehler (gesperrt, keine Rechte) steht dort nur der feste Satz: Eine ältere Sicherung zurückzuspielen, wäre dann der falsche Rat.
* Was dabei ersetzt wird, geht nicht verloren: Die Datei liegt danach bei den Sicherungen.
* Zurückgespielt wird nur eine Datenbank der App, und sie muss oben im Archiv liegen.

Alle Werte sind erfundene Testwerte."""
import contextlib
import json
import os
import re
import shutil
import sqlite3
import urllib.parse
import zipfile
from types import SimpleNamespace

import pytest

import auth
import userctx
import version
from server import app as server_app, backup as backup_mod, pages_miscellaneous
from server.pages import FUNCTION_REMEMBERED_TEXT
from tests import installation
from tests.dom_helpers import Dom
from tests.http_client import get, own_origin, post, send


@pytest.fixture
def books(auto_login, server_port):
    """Ein Bestand mit einem Konto „Vorher“ und einer Vollsicherung davon; danach kommt „Nachher“ dazu."""
    path = os.path.abspath(auto_login.db.db_name)
    world = SimpleNamespace(port=server_port, csrf=auto_login.csrf, path=path, dir=os.path.dirname(path))
    add_account(path, 'Vorher')
    world.archive = os.path.basename(backup_mod.create_backup(world.dir, path, 'all').path)
    add_account(path, 'Nachher')
    return world


def add_account(path, name):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute('INSERT INTO Accounts (Name) VALUES (?)', (name,))
        conn.commit()


def accounts(path):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return {name for (name,) in conn.execute("SELECT Name FROM Accounts WHERE Name IN ('Vorher', 'Nachher')")}


def destroy_header(path):
    with open(path, 'r+b') as handle:
        handle.write(b'X' * 100)


def destroy_table(path, table):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        size = conn.execute('PRAGMA page_size').fetchone()[0]
        root = conn.execute('SELECT rootpage FROM sqlite_master WHERE name = ?', (table,)).fetchone()[0]
    with open(path, 'r+b') as handle:
        handle.seek((root - 1) * size)
        handle.write(b'\xff' * size)


def make_newer(path):
    installation.stamp_user_version(path, version.SCHEMA_VERSION + 1)


def restore(books, archive=None, mode='overwrite'):
    location = post(books.port, '/backup/restore', form={'archive': archive or books.archive, 'mode': mode}, csrf=books.csrf).headers['Location']
    return location, {key: values[0] for key, values in urllib.parse.parse_qs(urllib.parse.urlsplit(location).query).items()}


def archives_offered(page):
    return re.findall(r'<option value="([^"]+)"', page)


BROKEN = [pytest.param(destroy_header, 'Die Datenbank ist beschädigt', id='beschaedigt'), pytest.param(make_newer, 'Datenbank ist neuer als das Programm', id='neuer')]


# ── Die Seite ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('breaks, title', BROKEN)
@pytest.mark.parametrize('address', ['/', '/miscellaneous', '/transactions', '/m', '/masterdata/articles'])
def test_every_page_offers_the_way_back(books, breaks, title, address):
    breaks(books.path)
    answer = get(books.port, address)
    page = Dom(answer.text)
    assert answer.status == 500 and f'<h1>{title}</h1>' in answer.text and archives_offered(answer.text) == [books.archive]
    form = page.one('form', action='/backup/restore')
    assert form['method'] == 'POST' and page.one('meta', name='csrf-token')['content'] == books.csrf
    assert f'/backup/download?file={books.archive}' in answer.text and '/backup/delete' not in answer.text
    assert books.dir not in answer.text and 'Traceback' not in answer.text


@pytest.mark.parametrize('breaks, _title', BROKEN)
@pytest.mark.parametrize('mode', ['overwrite', 'wipe'])
def test_the_restore_works_although_the_database_does_not_open(books, breaks, _title, mode):
    breaks(books.path)
    location, query = restore(books, mode=mode)
    assert location.startswith('/miscellaneous?') and query['restore'] == 'ok'
    page = get(books.port, location)
    assert page.status == 200 and accounts(books.path) == {'Vorher'}


@pytest.mark.parametrize('breaks, _title', BROKEN)
@pytest.mark.parametrize('mode', ['overwrite', 'wipe'])
def test_the_database_it_replaces_is_kept_with_the_backups(books, breaks, _title, mode):
    """Was nach der letzten Sicherung dazukam, steht nur in ihr."""
    breaks(books.path)
    with open(books.path, 'rb') as handle:
        before = handle.read()
    _, query = restore(books, mode=mode)
    (kept,) = [entry for entry in backup_mod.downloadable_backups(books.dir) if entry.kind == 'former']
    assert re.fullmatch(r'\d{8}_ersetzt_buch\.db', kept.name) and kept.name in query['msg']
    assert get(books.port, '/backup/download?file=' + kept.name).body == before
    page = get(books.port, '/miscellaneous').text
    assert f'<td>{kept.name}</td><td>beim Zurückspielen ersetzte Datenbank</td>' in page and kept.name not in archives_offered(page)
    assert backup_mod.delete_backup(books.dir, kept.name).name == kept.name


def test_a_sound_database_is_replaced_without_a_copy(books):
    _, query = restore(books)
    assert query == {'restore': 'ok', 'file': books.archive} and accounts(books.path) == {'Vorher'}
    assert [entry.kind for entry in backup_mod.downloadable_backups(books.dir)] == ['archive']


def failing(*names):
    """Diese Funktionen scheitern: ``link`` gibt es auf manchem Dateisystem nicht, ``copyfile`` scheitert ohne Platz oder an einer sterbenden Platte."""
    def fails(*args, **kwargs):
        raise OSError(28, 'No space left on device (Test)')
    patch = pytest.MonkeyPatch()
    for name in names:
        patch.setattr(backup_mod.os if name == 'link' else backup_mod.shutil, name, fails)
    return contextlib.closing(SimpleNamespace(close=patch.undo))


def formers(books):
    return [entry.name for entry in backup_mod.downloadable_backups(books.dir) if entry.kind == 'former']


@pytest.mark.parametrize('breaks, _title', BROKEN)
def test_keeping_it_needs_no_space(books, breaks, _title):
    """Ein zweiter Name derselben Datei: Er geht auch auf einem vollen Datenträger, und die neue Datenbank ist eine andere Datei."""
    breaks(books.path)
    with open(books.path, 'rb') as handle:
        before = handle.read()
    with failing('copyfile'):
        assert restore(books)[1]['restore'] == 'ok'
    add_account(books.path, 'Nachher')
    (kept,) = formers(books)
    with open(os.path.join(books.dir, 'backup', kept), 'rb') as handle:
        assert handle.read() == before


@pytest.mark.parametrize('breaks, _title', BROKEN)
def test_without_a_second_name_it_is_a_copy(books, breaks, _title):
    breaks(books.path)
    os.chmod(books.path, 0o600)
    with open(books.path, 'rb') as handle:
        before = handle.read()
    with failing('link'):
        _, query = restore(books)
    (kept,) = formers(books)
    kept = os.path.join(books.dir, 'backup', kept)
    with open(kept, 'rb') as handle:
        assert handle.read() == before and os.stat(kept).st_mode & 0o777 == 0o600 and query['restore'] == 'ok'


def test_a_damaged_database_that_cannot_be_kept_is_replaced_and_the_message_says_so(books, capsys):
    """Auf einer sterbenden Platte zählt die Sicherung."""
    destroy_header(books.path)
    with failing('link', 'copyfile'):
        _, query = restore(books)
    assert query == {'restore': 'ok', 'file': books.archive, 'msg': backup_mod.FORMER_LOST} and accounts(books.path) == {'Vorher'}
    assert 'No space left on device (Test)' in capsys.readouterr().err and formers(books) == []
    assert not [name for name in os.listdir(os.path.join(books.dir, 'backup')) if name.endswith('.part')]


def test_a_database_that_cannot_be_read_at_all_does_not_stop_the_restore(books, monkeypatch):
    """Ein Lesefehler der Platte: SQLite nennt das nicht „beschädigt“, gesperrt ist sie auch nicht."""
    state = backup_mod._database_state

    def dying(path):
        if os.path.abspath(path) == books.path:
            raise coded(sqlite3.OperationalError('disk I/O error (Test)'), sqlite3.SQLITE_IOERR_READ)
        return state(path)
    monkeypatch.setattr(backup_mod, '_database_state', dying)
    with failing('link', 'copyfile'):
        _, query = restore(books)
    assert query == {'restore': 'ok', 'file': books.archive, 'msg': backup_mod.FORMER_LOST} and accounts(books.path) == {'Vorher'}


@contextlib.contextmanager
def locked(path):
    """Ein anderes Programm hält die Datenbank gesperrt; gewartet wird darauf hier nicht."""
    connect = sqlite3.connect
    with contextlib.closing(connect(path)) as other, pytest.MonkeyPatch.context() as patch:
        other.execute('BEGIN EXCLUSIVE')
        patch.setattr(sqlite3, 'connect', lambda *args, **kwargs: connect(*args, **{'timeout': 0.05, **kwargs}))
        yield
        other.rollback()


@pytest.mark.parametrize('mode', ['overwrite', 'wipe'])
@pytest.mark.parametrize('held', [False, True], ids=['neuer', 'neuer-und-gesperrt'])
def test_a_sound_database_is_never_replaced_without_being_kept(books, mode, held):
    make_newer(books.path)
    with locked(books.path) if held else contextlib.nullcontext(), failing('link', 'copyfile'):
        _, query = restore(books, mode=mode)
    assert query == {'restore': 'error', 'msg': backup_mod.SOUND_NOT_KEPT} and accounts(books.path) == {'Vorher', 'Nachher'}
    assert os.listdir(os.path.join(books.dir, 'backup')) == [books.archive]


def test_what_stands_in_the_wal_is_kept_too(books, monkeypatch):
    """Eine neuere Version kann die Datenbank so führen, und ein zweites Programm hat sie offen: Dann steht das Letzte nicht in ``buch.db``."""
    with contextlib.closing(sqlite3.connect(books.path)) as conn:
        conn.execute('PRAGMA journal_mode = WAL')
        conn.execute(f'PRAGMA user_version = {version.SCHEMA_VERSION + 1}')
        conn.execute("INSERT INTO Accounts (Name) VALUES ('Zuletzt')")
        conn.commit()
        with monkeypatch.context() as patch:
            patch.setattr(backup_mod, '_overlay', lambda *args: (_ for _ in ()).throw(backup_mod.BackupRefused('gescheitert (Test)')))
            for _ in range(3):
                assert restore(books)[1]['restore'] == 'error'
        assert os.listdir(os.path.join(books.dir, 'backup')) == [books.archive]
        _, query = restore(books)
    (kept,) = formers(books)
    assert query['restore'] == 'ok' and sorted(os.listdir(os.path.join(books.dir, 'backup'))) == sorted([books.archive, kept])
    with contextlib.closing(sqlite3.connect(os.path.join(books.dir, 'backup', kept))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM Accounts WHERE Name = 'Zuletzt'").fetchone() == (1,)


def test_an_open_journal_is_rolled_back_before(books, tmp_path):
    """Die neuere Version ist mitten im Schreiben abgestürzt: ``buch.db`` ist halb geschrieben, erst ihr Journal macht sie wieder ganz."""
    make_newer(books.path)
    with contextlib.closing(sqlite3.connect(books.path)) as conn:
        conn.execute('PRAGMA cache_size = 2')
        conn.execute('BEGIN')
        conn.executemany('INSERT INTO Accounts (Name) VALUES (?)', [(f'Halb {i} ' + 'x' * 400,) for i in range(400)])
        for name in ('buch.db', 'buch.db-journal'):
            shutil.copy(os.path.join(books.dir, name), tmp_path)
        conn.rollback()
    for name in ('buch.db', 'buch.db-journal'):
        shutil.copy(tmp_path / name, books.dir)
    assert restore(books)[1]['restore'] == 'ok'
    (kept,) = formers(books)
    with contextlib.closing(sqlite3.connect(os.path.join(books.dir, 'backup', kept))) as conn:
        assert conn.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert conn.execute("SELECT COUNT(*) FROM Accounts WHERE Name LIKE 'Halb%'").fetchone() == (0,)


@pytest.mark.parametrize('breaks, _title', BROKEN)
@pytest.mark.parametrize('missing', [(), ('link',)], ids=['zweiter-Name', 'Kopie'])
@pytest.mark.parametrize('mode', ['overwrite', 'wipe'])
def test_a_restore_that_fails_leaves_no_further_copy(books, monkeypatch, breaks, _title, missing, mode):
    breaks(books.path)
    with open(books.path, 'rb') as handle:
        before = handle.read()
    move = backup_mod._move_file if mode == 'overwrite' else backup_mod._move_entry

    def full(src, dst):
        if os.path.basename(src) == 'buch.db' and os.path.join('backup', 'restore_') in src:
            raise OSError(28, 'No space left on device (Test)')
        return move(src, dst)
    monkeypatch.setattr(backup_mod, move.__name__, full)
    for _ in range(3):
        with failing(*missing):
            assert restore(books, mode=mode)[1]['restore'] == 'error'
    with open(books.path, 'rb') as handle:
        assert handle.read() == before and os.listdir(os.path.join(books.dir, 'backup')) == [books.archive]


def test_the_copy_stays_when_only_a_companion_file_is_left_over(books, monkeypatch):
    """Die Datenbank ist da schon ersetzt."""
    destroy_header(books.path)
    sidecar = books.path + '-journal'
    with open(sidecar, 'wb') as handle:
        handle.write(b'')
    remove = os.remove

    def stuck(path, *args, **kwargs):
        if path == sidecar:
            raise PermissionError(13, 'Permission denied (Test)')
        return remove(path, *args, **kwargs)
    monkeypatch.setattr(backup_mod.os, 'remove', stuck)
    _, query = restore(books)
    assert query == {'restore': 'error', 'msg': backup_mod.OVERLAY_SIDECARS_LEFT} and len(formers(books)) == 1


def test_a_failed_restore_says_why_on_the_same_page(books):
    broken = os.path.join(books.dir, 'backup', '20260101_Backup.zip')
    with open(broken, 'wb') as handle:
        handle.write(b'kein zip')
    destroy_header(books.path)
    location, query = restore(books, os.path.basename(broken))
    page = get(books.port, location)
    assert query['restore'] == 'error' and page.status == 500
    assert json.loads(re.search(r'var miscMsg = (.*?);</script>', page.text).group(1)) == query['msg']
    assert "p.get('restore')" in page.text


def test_without_a_backup_the_page_says_so(books):
    shutil.rmtree(os.path.join(books.dir, 'backup'))
    destroy_header(books.path)
    page = get(books.port, '/').text
    assert 'Noch keine Backups vorhanden.' in page and 'action="/backup/restore"' not in page


def test_a_failure_of_the_page_itself_still_gives_the_reason(books, monkeypatch):
    def broken(*args, **kwargs):
        raise PermissionError(13, 'Permission denied (Test)')
    monkeypatch.setattr(pages_miscellaneous, '_backup_table', broken)
    destroy_header(books.path)
    answer = get(books.port, '/')
    assert answer.status == 500 and answer.text == f'<h1>{server_app.DAMAGED_DATABASE.title}</h1><p>{server_app.DAMAGED_DATABASE.text}</p>'


def test_one_destroyed_table_shows_the_way_back_where_it_is_read(books):
    destroy_table(books.path, 'Articles')
    page = get(books.port, '/masterdata/articles')
    assert page.status == 500 and '<h1>Die Datenbank ist beschädigt</h1>' in page.text and archives_offered(page.text) == [books.archive]
    assert get(books.port, '/worktime').status == 200


def test_an_index_that_does_not_fit_its_table_counts_too(books, monkeypatch):
    """Die Tabelle ist heil, der Index zeigt auf eine Zeile, die es nicht gibt: Die Abfrage scheitert, die schnelle Prüfung (``quick_check``) sieht nichts."""
    with contextlib.closing(sqlite3.connect(books.path)) as conn:
        conn.executescript("CREATE TABLE Probe (A TEXT, B TEXT); CREATE INDEX ProbeA ON Probe (A); INSERT INTO Probe VALUES ('x', '1'), ('y', '2')")
        size, page = (conn.execute(sql).fetchone()[0] for sql in ('PRAGMA page_size', "SELECT rootpage FROM sqlite_master WHERE name = 'Probe'"))
    with open(books.path, 'r+b') as handle:
        handle.seek((page - 1) * size + 10)                                              # Kopf einer Tabellenseite: 8 Bytes, dann je Zeile 2 Bytes, wo sie steht
        cell = (page - 1) * size + int.from_bytes(handle.read(2), 'big')
        handle.seek(cell + 1)
        assert handle.read(1) == b'\x02'
        handle.seek(cell + 1)
        handle.write(b'\x03')                                                            # aus Zeile 2 wird Zeile 3

    def reads(*args, **kwargs):
        with contextlib.closing(sqlite3.connect(books.path)) as conn:
            return str(conn.execute("SELECT B FROM Probe INDEXED BY ProbeA WHERE A = 'y'").fetchall())
    monkeypatch.setattr(server_app, 'PageMiscellaneous', reads)
    assert backup_mod._database_state(books.path)[0] is True
    assert '<h1>Die Datenbank ist beschädigt</h1>' in get(books.port, '/miscellaneous').text
    assert restore(books)[1]['restore'] == 'ok' and len(formers(books)) == 1


def test_an_ordinary_failure_does_not_check_the_whole_database(books, monkeypatch):
    """Das dauert bei einer großen Sekunden."""
    def broken(*args, **kwargs):
        raise KeyError('Test')
    monkeypatch.setattr(server_app, 'PageMiscellaneous', broken)
    monkeypatch.setattr(backup_mod, 'is_damaged', lambda path: pytest.fail('geprüft'))
    assert get(books.port, '/miscellaneous').text == server_app.INTERNAL_ERROR_PAGE


def test_a_json_route_gets_the_sentence(books):
    headers = {'X-CSRF-Token': books.csrf, 'Origin': own_origin(books.port), 'Content-Type': 'application/json'}
    for breaks, text in ((destroy_header, server_app.DAMAGED_DATABASE.short), (lambda path: (restore(books), make_newer(path)), server_app.NEWER_DATABASE.short)):
        breaks(books.path)
        answer = send(books.port, 'GET', '/receipts/search?q=x', headers)
        assert answer.status == 500 and json.loads(answer.text)['error'] == text


# ── Wo sie nicht hingehört ───────────────────────────────────────────────────
def coded(failure, code):
    """Wie SQLite sie wirft: mit der Nummer des Fehlers."""
    failure.sqlite_errorcode = code
    return failure


@pytest.mark.parametrize('failure', [coded(sqlite3.OperationalError('database is locked'), sqlite3.SQLITE_BUSY), coded(sqlite3.OperationalError('disk I/O error'), sqlite3.SQLITE_IOERR_READ),
                                     sqlite3.DatabaseError('etwas anderes'), OSError(5, 'Input/output error')])
def test_any_other_failure_offers_no_restore(books, monkeypatch, failure):
    def fails(*args, **kwargs):
        raise failure
    monkeypatch.setattr(server_app, 'Database', fails)
    assert get(books.port, '/').text == server_app.OPEN_FAILED_PAGE


def test_a_locked_database_is_not_called_damaged(books):
    """Etwa der Container der vorigen Version, der noch läuft."""
    from db import _CoreMixin
    _CoreMixin._initialized_dbs.discard(books.path)
    installation.stamp_user_version(books.path, version.SCHEMA_VERSION - 1)
    connect = sqlite3.connect
    with contextlib.closing(connect(books.path)) as other, pytest.MonkeyPatch.context() as patch:
        other.execute('BEGIN IMMEDIATE')
        patch.setattr(sqlite3, 'connect', lambda *args, **kwargs: connect(*args, **{'timeout': 0.05, **kwargs}))
        answer = get(books.port, '/')
        assert answer.status == 500 and '<h1>Datenbank lässt sich nicht beschreiben</h1>' in answer.text
        assert 'vorige Programmversion' in answer.text and 'freien Speicherplatz' in answer.text
        assert 'action="/backup/restore"' not in answer.text and books.dir not in answer.text
        other.rollback()
    assert get(books.port, '/miscellaneous').status == 200


@pytest.fixture
def broken_users(books):
    """Die Benutzerdatenbank ``auth.db`` ist beschädigt, die Buchhaltung unversehrt. Oben im Datenverzeichnis, wo eine Seite ohne Benutzer nachsähe, liegen noch eine
    kaputte ``buch.db`` und eine Sicherung."""
    os.makedirs(os.path.join(userctx.DATA_ROOT, 'backup'))
    for name in ('buch.db', os.path.join('backup', '20250101_Backup.zip')):
        with open(os.path.join(userctx.DATA_ROOT, name), 'wb') as handle:
            handle.write(b'X' * 4096)
    destroy_header(auth.AUTH_DB)
    return books


@pytest.mark.parametrize('method, address', [('GET', '/'), ('GET', '/login'), ('POST', '/login'), ('POST', '/backup/restore')])
def test_a_damaged_user_database_is_not_called_the_books(broken_users, method, address):
    headers = {'Origin': own_origin(broken_users.port), 'Content-Type': 'application/x-www-form-urlencoded'}
    answer = send(broken_users.port, method, address, headers, b'username=a&password=b' if method == 'POST' else None)
    assert answer.status == 500 and answer.text == server_app.INTERNAL_ERROR_PAGE


def test_damage_somewhere_else_in_a_request_is_not_called_the_books_either(books, monkeypatch):
    """Nach der Anmeldung: Eine Seite liest eine andere Datei, und die ist beschädigt."""
    def broken(*args, **kwargs):
        with contextlib.closing(sqlite3.connect(':memory:')) as conn:
            conn.deserialize(b'X' * 4096)
            conn.execute('SELECT * FROM sqlite_master')
    monkeypatch.setattr(server_app, 'PageMiscellaneous', broken)
    assert get(books.port, '/miscellaneous').text == server_app.INTERNAL_ERROR_PAGE
    destroy_table(books.path, 'Articles')
    assert '<h1>Die Datenbank ist beschädigt</h1>' in get(books.port, '/miscellaneous').text


def test_a_remembered_session_gets_the_sentence_instead_of_the_form(books, monkeypatch):
    destroy_header(books.path)
    monkeypatch.setattr(auth, 'remembered_request', lambda: True)
    page = get(books.port, '/').text
    assert '<h1>Die Datenbank ist beschädigt</h1>' in page and FUNCTION_REMEMBERED_TEXT in page
    assert 'action="/backup/restore"' not in page and '/backup/download' not in page and books.archive not in page
    assert post(books.port, '/backup/restore', form={'archive': books.archive}, csrf=books.csrf).status == 403


def test_the_restore_still_needs_the_token_and_the_own_origin(books):
    destroy_header(books.path)
    with open(books.path, 'rb') as handle:
        before = handle.read()
    for headers in ({'Origin': own_origin(books.port)}, {'Origin': 'http://fremd.example.com', 'X-CSRF-Token': books.csrf}):
        body = urllib.parse.urlencode({'archive': books.archive}).encode()
        answer = send(books.port, 'POST', '/backup/restore', {'Content-Type': 'application/x-www-form-urlencoded', **headers}, body)
        assert answer.status == 403
    with open(books.path, 'rb') as handle:
        assert handle.read() == before


# ── Was sich zurückspielen lässt ─────────────────────────────────────────────
def own_archive(books, name, members):
    with zipfile.ZipFile(os.path.join(books.dir, 'backup', name), 'w') as archive:
        for member, content in members.items():
            archive.writestr(member, content)
    return name


@pytest.fixture
def database_bytes(books):
    with open(books.path, 'rb') as handle:
        return handle.read()


@pytest.mark.parametrize('folder', ['admin', 'data/users/admin'])
@pytest.mark.parametrize('mode', ['overwrite', 'wipe'])
def test_a_database_in_a_subfolder_is_refused(books, database_bytes, folder, mode):
    """Jemand hat den Datenordner selbst gepackt statt seinen Inhalt: Sonst läge danach ``admin/buch.db`` neben der heutigen Datenbank, und die Meldung wäre grün."""
    name = own_archive(books, 'Backup_von_Hand.zip', {f'{folder}/buch.db': database_bytes, f'{folder}/Belege/a.pdf': b'a', 'auth.db': b'x', 'config.json': b'{}'})
    before = sorted(os.listdir(books.dir))
    _, query = restore(books, name, mode)
    assert query['restore'] == 'error' and f'„{folder}“' in query['msg'] and 'Unterordner' in query['msg']
    assert sorted(os.listdir(books.dir)) == before and accounts(books.path) == {'Vorher', 'Nachher'}


def test_a_copy_of_a_database_in_a_subfolder_does_not_matter_beside_the_real_one(books, database_bytes):
    name = own_archive(books, 'Backup_mit_Kopie.zip', {'buch.db': database_bytes, 'alt/buch.db': b'x'})
    assert restore(books, name)[1]['restore'] == 'ok'


@pytest.mark.parametrize('further', [{}, {'Belege/alt/buch.db': b'x'}], ids=['', 'mit-einer-buch.db-unter-den-Belegen'])
def test_an_archive_without_a_database_says_that_nothing_changed_there(books, further):
    name = own_archive(books, 'Backup_nur_Belege.zip', {'Belege/2024/a.pdf': b'%PDF', **further})
    _, query = restore(books, name)
    assert query == {'restore': 'files', 'file': name, 'msg': backup_mod.NO_DATABASE_RESTORED}
    assert os.path.isfile(os.path.join(books.dir, 'Belege', '2024', 'a.pdf')) and accounts(books.path) == {'Vorher', 'Nachher'}


@pytest.mark.parametrize('sql', ['CREATE TABLE kunden (id INTEGER)', 'CREATE TABLE Invoices (id INTEGER, betrag TEXT)'])
@pytest.mark.parametrize('mode', ['overwrite', 'wipe'])
def test_a_foreign_database_is_refused(books, tmp_path, sql, mode):
    foreign = str(tmp_path / 'fremd.db')
    with contextlib.closing(sqlite3.connect(foreign)) as conn:
        conn.execute(sql)
        conn.commit()
    with open(foreign, 'rb') as handle:
        name = own_archive(books, 'Backup_fremd.zip', {'buch.db': handle.read(), 'Belege/a.pdf': b'x'})
    _, query = restore(books, name, mode)
    assert query == {'restore': 'error', 'msg': 'Die Datenbank in der Sicherung stammt nicht von uBuchhaltung.'}
    assert accounts(books.path) == {'Vorher', 'Nachher'}


NODE = shutil.which('node')


@pytest.mark.skipif(not NODE, reason='node fehlt')
@pytest.mark.parametrize('query, message, expected', [
    ('restore=ok&file=A.zip', '', ['Backup wiederhergestellt: A.zip', 'success', False]),
    ('restore=ok&file=A.zip&msg=x', 'Kopie liegt da.', ['Backup wiederhergestellt: A.zip. Kopie liegt da.', 'success', True]),
    ('restore=files&file=A.zip&msg=x', 'Keine Datenbank.', ['Backup wiederhergestellt: A.zip. Keine Datenbank.', 'warn', True]),
    ('restore=error&msg=x', 'Grund', ['Wiederherstellung fehlgeschlagen: Grund', 'error', False])])
def test_the_page_shows_the_result(books, query, message, expected):
    import subprocess
    script = next(block for block in re.findall(r'<script>(.*?)</script>', get(books.port, '/miscellaneous').text, re.S) if "p.get('restore')" in block)
    stub = (f'const miscMsg = {json.dumps(message)}; const window = {{location: {{search: {json.dumps("?" + query)}}}}};'
            'const document = {addEventListener: (name, run) => run()}; const appMsg = (text, type, stay) => console.log(JSON.stringify([text, type, !!stay]));')
    done = subprocess.run([NODE, '-e', stub + script], capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr.decode()
    assert json.loads(done.stdout) == expected
