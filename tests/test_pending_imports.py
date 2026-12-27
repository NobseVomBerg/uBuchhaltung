# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Zwischenablage der Import-Vorschau (``pending_imports/``, ``docs/regeln/import.md``).

* Jeder Upload legt seine Vorschau unter einer zufälligen Kennung aus 32 Hex-Zeichen ab (``<Kennung>.json``, ``O_EXCL``, nur für den Eigentümer
  lesbar); zwei Uploads teilen nie eine Datei.
* Bestätigen und Verwerfen finden genau diese Kennung: ein Teil davon, ein Zusatz, ein Pfad, Großbuchstaben oder ein Link ergeben nichts –
  beim Bestätigen 404, beim Verwerfen 200 (idempotent).
* „Verwerfen“ (``POST /import/discard``, JSON ``{"importId"}``) entfernt genau die Datei dieser Kennung; GET ergibt 405, eine fremde Herkunft 403, im
  Demo-Modus gilt 403.
* Ein Upload räumt vorher die Vorschauen weg, die seit mehr als ``PENDING_MAX_AGE`` (7 Tage) nicht geändert wurden (``sweep_pending_imports``):
  nur Namen einer Vorschau, ein Link nur selbst, ein Ordner nie.
* Das Zurückschreiben nach einem Teilimport ersetzt die Datei in einem Schritt (``rewrite_pending_import``).

Alle Namen, Kennungen und Beträge sind erfunden; Zeitstempel stehen fest.
"""
import json
import os
import stat

import pytest

import userctx
from importers.document_parser import (PENDING_MAX_AGE, PENDING_NAME, DocumentParser, pending_import_path, rewrite_pending_import,
                             sweep_pending_imports)
from server import app as server_app
from server import handlers
from server.upload_handler import STATEMENTS_DEMO_REFUSED
from tests import installation
from tests.http_client import FOREIGN_ORIGIN, get, own_origin, send
from tests.test_confirm_import import IBAN_A, _txn, db_two_accounts, pending_factory  # noqa: F401
from tests.test_dirlock import exclusive_held
from tests.test_import_selection import NO_NODE, _dom, books  # noqa: F401
from tests.test_statement_upload_demo import FIRST_ID, SECOND_ID, demo_site, pending_import  # noqa: F401

NOW = 1_800_000_000                                   # ein fester Zeitpunkt; ``now`` ersetzt die Uhr
OLD = NOW - PENDING_MAX_AGE - 1                       # eine Sekunde zu alt
FRESH = NOW - PENDING_MAX_AGE + 60                    # noch eine Minute frisch
LONG_AGO = 1_000_000_000                              # für den Aufruf ohne ``now``: älter als jede Frist
NOT_A_LINK = pytest.mark.skipif(not hasattr(os, 'symlink'), reason='keine symbolischen Links')


def _statement(name='eins.xml', transactions=None):
    return {'filename': name, 'bank_code': 'CAMT', 'iban': IBAN_A, 'document_date': '2026-03-31',
            'transactions': transactions if transactions is not None else [_txn('2026-03-15', -9.99, 'Musterabo')]}


def _folder(base=None):
    return os.path.join(base or userctx.user_data_dir(), 'pending_imports')


def _names(base=None):
    return sorted(os.listdir(_folder(base)))


def _put(name, content='{}', age=None, base=None):
    """Eine Datei im Ordner der Vorschauen; ``age``: ihre letzte Änderung als fester Zeitpunkt."""
    os.makedirs(_folder(base), exist_ok=True)
    path = os.path.join(_folder(base), name)
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(content)
    if age is not None:
        os.utime(path, (age, age))
    return path


def _id(character):
    return character * 32


def _read(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read()


def _admin_dir():
    return os.path.join(userctx.DATA_ROOT, 'users', installation.ADMIN)


def _discard(port, login, body, **headers):
    """``POST /import/discard`` wie die Seite: JSON, eigene Herkunft, Token im Kopf."""
    sent = {'Content-Type': 'application/json', 'X-CSRF-Token': login.csrf, 'Origin': own_origin(port), **headers}
    return send(port, 'POST', '/import/discard', {key: value for key, value in sent.items() if value is not None},
                body if isinstance(body, bytes) else json.dumps(body))


# ── Kennung und Datei ────────────────────────────────────────────────────────
def test_ids_are_32_hex_and_two_saves_never_share_a_file(tmp_path):
    parser = DocumentParser(data_dir=str(tmp_path / 'Belege'), log_dir=str(tmp_path))
    ids = [parser.save_parsed_data('combined_1_files', {'files': [_statement(str(number))]}) for number in range(20)]
    assert len(set(ids)) == 20                                                  # auch in derselben Sekunde
    assert all(len(identifier) == 32 and set(identifier) <= set('0123456789abcdef') for identifier in ids)
    assert _names(str(tmp_path)) == sorted(f'{identifier}.json' for identifier in ids)
    for number, identifier in enumerate(ids):
        with open(pending_import_path(str(tmp_path), identifier), encoding='utf-8') as handle:
            data = json.load(handle)
        assert data['import_id'] == identifier and data['original_filename'] == 'combined_1_files'
        assert data['files'][0]['filename'] == str(number) and data['parsed_at']


def test_the_name_of_the_upload_never_reaches_the_file_name(tmp_path):
    parser = DocumentParser(data_dir=str(tmp_path / 'Belege'), log_dir=str(tmp_path))
    identifier = parser.save_parsed_data('../../evil/name', {'files': []})
    assert _names(str(tmp_path)) == [f'{identifier}.json']
    with open(pending_import_path(str(tmp_path), identifier), encoding='utf-8') as handle:
        assert json.load(handle)['original_filename'] == '../../evil/name'


@pytest.mark.skipif(os.name == 'nt', reason='Dateirechte nur unter POSIX')
def test_the_file_is_readable_for_the_owner_only(tmp_path):
    parser = DocumentParser(data_dir=str(tmp_path / 'Belege'), log_dir=str(tmp_path))
    path = pending_import_path(str(tmp_path), parser.save_parsed_data('x', {'files': []}))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@NOT_A_LINK
def test_a_save_never_writes_through_a_link_or_over_a_file(tmp_path, monkeypatch):
    parser = DocumentParser(data_dir=str(tmp_path / 'Belege'), log_dir=str(tmp_path))
    victim = tmp_path / 'fremd.txt'
    victim.write_text('bleibt', encoding='utf-8')
    taken = _id('a')
    os.makedirs(_folder(str(tmp_path)))
    os.symlink(str(victim), os.path.join(_folder(str(tmp_path)), f'{taken}.json'))
    monkeypatch.setattr('importers.document_parser.secrets.token_hex', lambda size: taken)          # die Kennung ist schon vergeben
    with pytest.raises(FileExistsError):
        parser.save_parsed_data('x', {'files': []})
    assert victim.read_text(encoding='utf-8') == 'bleibt'


# ── Suche: genau die Kennung ─────────────────────────────────────────────────
@pytest.mark.parametrize('wrong', [
    lambda identifier: identifier[:8], lambda identifier: identifier[:31], lambda identifier: identifier + '0',
    lambda identifier: identifier + '_test', lambda identifier: identifier + '.json', lambda identifier: identifier.upper(),
    lambda identifier: identifier + '\n', lambda identifier: ' ' + identifier, lambda identifier: '../' + identifier,
    lambda identifier: 'pending_imports/' + identifier, lambda identifier: identifier[:-1] + '/',
    lambda identifier: identifier[:-1] + 'g', lambda identifier: '٠' * 32,
], ids=['Präfix8', 'Präfix31', 'Zusatz', 'Zusatzname', 'Endung', 'Großbuchstaben', 'Zeilenumbruch', 'Leerzeichen', 'Pfad-hoch',
        'Pfad-Ordner', 'Schrägstrich', 'kein-Hex', 'andere-Ziffern'])
def test_confirm_finds_only_the_exact_id(db_two_accounts, pending_factory, wrong):
    identifier = pending_factory([_statement()])
    status, body = handlers.handle_confirm_import(db_two_accounts, {'import_id': [wrong(identifier)]})
    assert (status, json.loads(body)) == (404, {'ok': False, 'error': 'Diese Vorschau gibt es nicht mehr – sie ist schon importiert oder verworfen.'})
    assert _names() == [f'{identifier}.json']                                  # die Datei ist unberührt, nichts importiert
    status, body = handlers.handle_confirm_import(db_two_accounts, {'import_id': [identifier]})
    assert status == 200 and json.loads(body)['results'][0]['inserted'] == 1


def test_confirm_does_not_take_an_older_style_name(db_two_accounts):
    _put('20260310_101530_combined_1_files.json', json.dumps({'files': [_statement()]}))
    for identifier in ('20260310_101530', '20260310_101530_combined_1_files', '2026'):
        status, body = handlers.handle_confirm_import(db_two_accounts, {'import_id': [identifier]})
        assert status == 404 and json.loads(body) == {'ok': False, 'error': 'Diese Vorschau gibt es nicht mehr – sie ist schon importiert oder verworfen.'}


@NOT_A_LINK
def test_a_link_named_like_a_preview_is_found_by_nobody(db_two_accounts, tmp_path):
    target = tmp_path / 'fremd.json'
    target.write_text(json.dumps({'files': [_statement()]}), encoding='utf-8')
    identifier = _id('b')
    os.makedirs(_folder())
    os.symlink(str(target), os.path.join(_folder(), f'{identifier}.json'))
    assert pending_import_path(userctx.user_data_dir(), identifier) is None
    status, body = handlers.handle_confirm_import(db_two_accounts, {'import_id': [identifier]})
    assert status == 404 and json.loads(body)['error'] == 'Diese Vorschau gibt es nicht mehr – sie ist schon importiert oder verworfen.'
    assert handlers.handle_import_discard(db_two_accounts, json.dumps({'importId': identifier}).encode()) == (200, '{"success": true}')
    assert os.path.islink(os.path.join(_folder(), f'{identifier}.json')) and target.exists()      # weder gelesen noch entfernt


def test_a_folder_named_like_a_preview_is_not_one(tmp_path):
    identifier = _id('c')
    os.makedirs(os.path.join(_folder(str(tmp_path)), f'{identifier}.json'))
    assert pending_import_path(str(tmp_path), identifier) is None


# ── Aufräumen ────────────────────────────────────────────────────────────────
def test_old_files_are_swept_on_the_next_upload_and_fresh_ones_stay(tmp_path):
    base = str(tmp_path)
    parser = DocumentParser(data_dir=str(tmp_path / 'Belege'), log_dir=base)
    old_new_form, old_old_form = f'{_id("1")}.json', '20260101_101010_combined_2_files.json'
    fresh_new_form, fresh_old_form = f'{_id("2")}.json', '20260601_101010_combined_1_files.json'
    for name in (old_new_form, old_old_form):
        _put(name, age=LONG_AGO, base=base)
    for name in (fresh_new_form, fresh_old_form):
        _put(name, base=base)                                        # eben angelegt: frisch
    identifier = parser.save_parsed_data('x', {'files': []})
    assert _names(base) == sorted([fresh_new_form, fresh_old_form, f'{identifier}.json'])


def test_sweep_removes_what_is_older_than_the_limit_and_keeps_the_rest(tmp_path):
    base = str(tmp_path)
    _put(f'{_id("1")}.json', age=OLD, base=base)
    _put(f'{_id("2")}.json', age=FRESH, base=base)
    _put(f'{_id("3")}.json', age=NOW - PENDING_MAX_AGE, base=base)             # genau an der Grenze: bleibt
    _put('20260101_101010_a_b.json', age=OLD, base=base)
    assert sweep_pending_imports(base, now=NOW) == 2
    assert _names(base) == [f'{_id("2")}.json', f'{_id("3")}.json']
    assert sweep_pending_imports(base, now=NOW + 7 * 24 * 3600) == 2                   # eine Woche später ist alles alt
    assert _names(base) == []
    assert sweep_pending_imports(str(tmp_path / 'gibt-es-nicht'), now=NOW) == 0


def test_the_limit_can_be_given_and_the_constant_is_read_at_each_call(tmp_path, monkeypatch):
    base = str(tmp_path)
    _put(f'{_id("1")}.json', age=NOW - 100, base=base)
    assert sweep_pending_imports(base, now=NOW, max_age=200) == 0
    monkeypatch.setattr('importers.document_parser.PENDING_MAX_AGE', 50)
    assert sweep_pending_imports(base, now=NOW) == 1


def test_sweep_takes_only_its_own_names(tmp_path):
    base = str(tmp_path)
    own = [f'{_id("a")}.json']
    foreign = ['rest.json', 'notiz.txt', f'{_id("a")}.json.part', f'{_id("B")}.json', f'{"a" * 31}.json', f'{_id("a")}x.json',
               '2026_101010_a.json', '20260101_101010.json', f'.{_id("a")}.json']
    for name in own + foreign:
        _put(name, age=LONG_AGO, base=base)
    assert sweep_pending_imports(base, now=NOW) == 1
    assert _names(base) == sorted(foreign)
    assert all(PENDING_NAME.fullmatch(name) is None for name in foreign)


@NOT_A_LINK
def test_sweep_never_follows_a_link_and_never_removes_a_folder(tmp_path):
    base = str(tmp_path / 'user')
    outside = tmp_path / 'fremd'
    outside.mkdir()
    (outside / 'wichtig.txt').write_text('bleibt', encoding='utf-8')
    victim = tmp_path / 'ziel.json'
    victim.write_text('bleibt', encoding='utf-8')
    os.makedirs(_folder(base))
    link_to_file, link_to_folder, folder = f'{_id("1")}.json', f'{_id("2")}.json', f'{_id("3")}.json'
    os.symlink(str(victim), os.path.join(_folder(base), link_to_file))
    os.symlink(str(outside), os.path.join(_folder(base), link_to_folder))
    os.makedirs(os.path.join(_folder(base), folder))
    for name in (link_to_file, link_to_folder):
        os.utime(os.path.join(_folder(base), name), (LONG_AGO, LONG_AGO), follow_symlinks=False)
    os.utime(os.path.join(_folder(base), folder), (LONG_AGO, LONG_AGO))
    removed = sweep_pending_imports(base, now=NOW)
    assert removed == 2 and _names(base) == [folder]                           # die Links sind weg, der Ordner bleibt
    assert victim.read_text(encoding='utf-8') == 'bleibt' and (outside / 'wichtig.txt').read_text(encoding='utf-8') == 'bleibt'


# ── Verwerfen ────────────────────────────────────────────────────────────────
def test_discard_removes_exactly_its_file(server_port, auto_login):
    parser = DocumentParser(data_dir=os.path.join(_admin_dir(), 'Belege'), log_dir=_admin_dir())
    first, second = (parser.save_parsed_data('x', {'files': [_statement()]}) for _ in range(2))
    other = _put('rest.json', base=_admin_dir())
    answer = _discard(server_port, auto_login, {'importId': first})
    assert answer.status == 200 and answer.headers['Content-Type'] == 'application/json'
    assert json.loads(answer.text) == {'success': True}
    assert _names(_admin_dir()) == sorted([f'{second}.json', 'rest.json']) and os.path.exists(other)
    again = _discard(server_port, auto_login, {'importId': second})
    assert again.status == 200 and _names(_admin_dir()) == ['rest.json']


def test_discard_of_a_missing_id_succeeds_and_changes_nothing(server_port, auto_login):
    parser = DocumentParser(data_dir=os.path.join(_admin_dir(), 'Belege'), log_dir=_admin_dir())
    identifier = parser.save_parsed_data('x', {'files': []})
    for unknown in (_id('d'), _id('e')):                                       # gültig gebaut, aber unbekannt – auch ohne Ordner-Inhalt
        answer = _discard(server_port, auto_login, {'importId': unknown})
        assert answer.status == 200 and json.loads(answer.text) == {'success': True}
    assert _names(_admin_dir()) == [f'{identifier}.json']
    again = _discard(server_port, auto_login, {'importId': identifier})
    repeat = _discard(server_port, auto_login, {'importId': identifier})
    assert again.status == repeat.status == 200 and _names(_admin_dir()) == []


@pytest.mark.parametrize('body', [
    {}, {'importId': None}, {'importId': ''}, {'importId': 5}, {'importId': ['a' * 32]}, {'importId': 'a' * 31}, {'importId': 'a' * 33},
    {'importId': 'A' * 32}, {'importId': '../' + 'a' * 29}, {'importId': 'a' * 32 + '\n'}, {'other': 'a' * 32}, [], 'text', 5, None,
])
def test_discard_with_an_unusable_body_is_400_and_removes_nothing(server_port, auto_login, body):
    parser = DocumentParser(data_dir=os.path.join(_admin_dir(), 'Belege'), log_dir=_admin_dir())
    identifier = parser.save_parsed_data('x', {'files': []})
    answer = _discard(server_port, auto_login, body)
    assert answer.status == 400 and json.loads(answer.text) == {'success': False, 'error': 'Ungültige Anfrage.'}
    assert _names(_admin_dir()) == [f'{identifier}.json']


def test_discard_with_a_broken_body_is_400(server_port, auto_login):
    for body in (b'', b'{', b'\xff\xfe', b'[' * 1000):
        answer = _discard(server_port, auto_login, body)
        assert answer.status == 400 and json.loads(answer.text) == {'success': False, 'error': 'Ungültige Anfrage.'}


def test_discard_is_post_only_and_refused_from_a_foreign_origin(server_port, auto_login):
    assert '/import/discard' in server_app._JSON_PATHS and '/import/discard' in server_app._POST_ONLY_JSON_PATHS
    parser = DocumentParser(data_dir=os.path.join(_admin_dir(), 'Belege'), log_dir=_admin_dir())
    identifier = parser.save_parsed_data('x', {'files': []})
    assert get(server_port, '/import/discard').status == 405
    assert get(server_port, f'/import/discard?importId={identifier}').status == 405
    assert _discard(server_port, auto_login, {'importId': identifier}, Origin=FOREIGN_ORIGIN).status == 403
    assert _discard(server_port, auto_login, {'importId': identifier}, **{'X-CSRF-Token': None}).status == 403
    assert _discard(server_port, auto_login, {'importId': identifier}, **{'X-CSRF-Token': 'falsch'}).status == 403
    assert _names(_admin_dir()) == [f'{identifier}.json']                     # nichts davon hat etwas entfernt
    assert _discard(server_port, auto_login, {'importId': identifier}).status == 200 and _names(_admin_dir()) == []


def test_discard_is_refused_in_demo_mode_and_leaves_the_file(server_port, demo_site):
    path = pending_import(demo_site.folder, FIRST_ID)
    content = _read(path)
    for body in ({'importId': FIRST_ID}, {'importId': SECOND_ID}, {}, {'importId': 5}):
        answer = _discard(server_port, demo_site, body)
        assert answer.status == 403 and json.loads(answer.text) == {'success': False, 'error': STATEMENTS_DEMO_REFUSED}
    assert _read(path) == content


def test_discard_is_answered_with_a_json_503_during_a_restore(server_port, auto_login):
    assert '/import/discard' in server_app._JSON_ANSWER_ROUTES
    with exclusive_held(_admin_dir()):
        answer = _discard(server_port, auto_login, {'importId': _id('f')})
    assert answer.status == 503 and answer.headers['Content-Type'] == 'application/json'
    assert json.loads(answer.text)['success'] is False


# ── Zurückschreiben ──────────────────────────────────────────────────────────
def test_a_partial_import_rewrites_the_preview_in_one_step_and_leaves_nothing_behind(db_two_accounts, pending_factory):
    files = [_statement('eins.xml', [_txn('2026-03-15', -9.99, 'Musterabo')]), _statement('zwei.xml', [_txn('2026-03-16', -5.0, 'Neu')])]
    identifier = pending_factory(files)
    status, body = handlers.handle_confirm_import(db_two_accounts, {'import_id': [identifier], 'file_index': ['0']})
    assert status == 200 and json.loads(body)['all_done'] is False
    assert _names() == [f'{identifier}.json']                                  # dieselbe Datei, kein Rest daneben
    with open(pending_import_path(userctx.user_data_dir(), identifier), encoding='utf-8') as handle:
        data = json.load(handle)
    assert [bool(entry.get('imported')) for entry in data['files']] == [True, False] and data['import_id'] == identifier
    status, body = handlers.handle_confirm_import(db_two_accounts, {'import_id': [identifier]})
    assert status == 200 and json.loads(body)['all_done'] is True and _names() == []        # alles importiert: die Datei ist weg


def test_rewrite_replaces_the_file_whole_and_a_failure_keeps_the_old_one(tmp_path, monkeypatch):
    path = _put(f'{_id("1")}.json', '{"alt": true}', base=str(tmp_path))
    rewrite_pending_import(path, {'neu': True})
    assert json.loads(_read(path)) == {'neu': True} and _names(str(tmp_path)) == [f'{_id("1")}.json']

    def refuse(source, target):
        raise OSError('nicht ersetzbar')

    monkeypatch.setattr('importers.document_parser.os.replace', refuse)
    with pytest.raises(OSError):
        rewrite_pending_import(path, {'noch neuer': True})
    assert json.loads(_read(path)) == {'neu': True}                            # die alte Datei ist unberührt
    assert _names(str(tmp_path)) == [f'{_id("1")}.json']                       # und die Teildatei ist weg


# ── Die Seite ────────────────────────────────────────────────────────────────
@NO_NODE
def test_dismissing_the_preview_asks_the_server_to_discard_the_file(tmp_path, books):
    out = _dom(tmp_path, books, {'0': {'rows': []}}, "currentImportId = '" + _id('a') + "'; dismissPreview()")
    (call,) = [call for call in out['calls'] if call['url'] == '/import/discard']
    assert json.loads(call['body']) == {'importId': _id('a')}
    out = _dom(tmp_path, books, {'0': {'rows': []}}, 'dismissPreview()')
    assert [call for call in out['calls'] if call['url'] == '/import/discard'] == []        # ohne Vorschau gibt es nichts zu verwerfen


def test_the_page_script_posts_json_to_the_discard_route(tmp_db):
    from tests.test_import_upload_http import _page_script
    script = _page_script(tmp_db)
    dismiss = script[script.index('function dismissPreview()'):script.index('function refreshTable()')]
    assert "fetch('/import/discard', {method: 'POST', headers: {'Content-Type': 'application/json'}" in dismiss
    assert 'JSON.stringify({importId: currentImportId})' in dismiss and 'currentImportId = null' in dismiss
