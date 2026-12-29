# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Reste abgebrochener Wiederherstellungen: Anzeige auf der Seite *Daten* und Entfernen auf Wunsch.

Nach einem Abbruch (Prozessende, Strom weg) bleiben zwei Dinge liegen: der Ordner ``backup/replaced_*`` mit dem Stand vor der
Wiederherstellung – er kann der einzige vollständige sein – und Kopien ``<Ziel>.restore_tmp`` neben ihrem Ziel (``_move_file``).
``backup.restore_leftovers`` listet sie rein lesend; ``POST /backup/leftovers/remove`` entfernt nur, was angehakt ist, mit dem Wort
``ENTFERNEN``, nie im Demo-Modus und nie, solange eine Sicherung oder Wiederherstellung läuft. Das Formular nennt die gezeigte Zahl der Kopien
(``temp_count``): Weicht die frisch gebildete Liste ab, wird nichts entfernt. Automatisch wird nichts entfernt, und
``/backup/delete`` bleibt bei seiner Positivliste (nie ``replaced_*``).

Alle Namen, Dateien und Inhalte sind erfundene Testwerte.
"""
import os
import urllib.parse

import pytest

import auth
import userctx
from server import app as server_app
from server import backup as backup_mod
from server import handlers
from server.pages_miscellaneous import LEFTOVERS_HINT, MSG_MAX_LENGTH
from tests import installation
from tests.document_helpers import make_books
from tests.dom_helpers import data_block, Dom, script_file, script_names
from tests.http_client import FOREIGN_ORIGIN, get, own_origin, send
from tests.test_backup_download import admin_dir, backup_folder, make_symlink
from tests.test_demo_http import demo_site  # noqa: F401  (Fixture: Besucher des Demo-Modus)

ROUTE = '/backup/leftovers/remove'
HEADING = '<h2>Reste abgebrochener Wiederherstellungen</h2>'
WORD = handlers.LEFTOVERS_CONFIRM_WORD
FORM = 'application/x-www-form-urlencoded'


# ── Hilfen ───────────────────────────────────────────────────────────────────
def plant(relative, content=b'x', user_dir=None):
    path = os.path.join(user_dir or admin_dir(), *relative.split('/'))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as handle:
        handle.write(content)
    return path


def plant_folder(name, files=None, user_dir=None):
    """Ein Ordner in ``backup/`` mit Dateien (``{relativer Pfad: Inhalt}``; ``{}``: leer)."""
    folder = os.path.join(backup_folder(user_dir), name)
    os.makedirs(folder)
    for relative, content in ({'stand.txt': b'vorher'} if files is None else files).items():
        plant(f'backup/{name}/{relative}', content, user_dir)
    return folder


def plant_copy(relative):
    """Ein Ziel und die Kopie (``<Ziel>.restore_tmp``) daneben – so bleibt sie liegen, wenn der Prozess endet. Liefert den Pfad der Kopie."""
    plant(relative, b'Ziel')
    return plant(relative + backup_mod.RESTORE_TMP_SUFFIX, b'Kopie')


def state(root):
    """Alles unter ``root`` ohne einem Link zu folgen: ``{relativer Pfad: (Art, Größe)}``."""
    found = {}
    for folder, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = os.path.join(folder, name)
            kind = 'Link' if os.path.islink(path) else ('Ordner' if os.path.isdir(path) else 'Datei')
            found[os.path.relpath(path, root)] = (kind, os.lstat(path).st_size if kind == 'Datei' else 0)
    return found


def remove(port, auto_login, fields, headers=None):
    """``POST /backup/leftovers/remove`` wie das Formular der Seite: Herkunft, Token und die Felder (Liste von Paaren: ``folder`` mehrfach)."""
    body = urllib.parse.urlencode(list(fields) + [('csrf', auto_login.csrf)])
    return send(port, 'POST', ROUTE, {'Content-Type': FORM, 'Origin': own_origin(port), **(headers or {})}, body)


def answer(resp):
    """``(leftovers, msg)`` der Weiterleitung auf die Seite Daten."""
    assert resp.status == 303, (resp.status, resp.text)
    parts = urllib.parse.urlsplit(resp.headers['Location'])
    assert parts.path == '/miscellaneous'
    query = urllib.parse.parse_qs(parts.query)
    assert sorted(query) == ['leftovers', 'msg']
    return query['leftovers'][0], query['msg'][0]


def page_of(port, path='/miscellaneous'):
    resp = get(port, path)
    assert resp.status == 200
    return resp.text


def message_of(page):
    return data_block(Dom(page), 'DATA_PAGE')['message']


def box_of(page):
    assert HEADING in page, 'der Kasten fehlt'
    return page.split(HEADING)[1].split('</form>')[0]


def removed(folders, files):
    return 'ok', handlers.LEFTOVERS_REMOVED.format(folders=folders, files=files)


# ── Anzeige ──────────────────────────────────────────────────────────────────
def test_leftovers_are_listed_with_name_size_and_count(server_port, auto_login):
    plant_folder('replaced_ab12cd34', {'buch.db': b'd' * 3000, 'Belege/a.pdf': b'a' * 24})
    big = plant_folder('replaced_zz99xx00', {})
    with open(os.path.join(big, 'gross.bin'), 'wb') as handle:
        handle.truncate(int(2.5 * 1024 ** 2))
    plant_folder('restore_unfertig')                                           # ein halb entpacktes Archiv: nicht Sache dieses Kastens
    plant_copy('Belege/2026/a.pdf')
    plant_copy('notiz.txt')
    plant('Belege/2026/ohne_ziel.pdf.restore_tmp')                             # keine Kopie, die ein Ziel ersetzen sollte

    found = backup_mod.restore_leftovers(admin_dir(), set())
    assert [(entry.name, entry.kind, entry.size, entry.version) for entry in found.folders] == [
        ('replaced_ab12cd34', 'replaced', 3024, None), ('replaced_zz99xx00', 'replaced', 2621440, None)]
    assert all(entry.mtime > 0 for entry in found.folders)
    assert found.temp_files == ['Belege/2026/a.pdf.restore_tmp', 'notiz.txt.restore_tmp']

    page = page_of(server_port)
    box = box_of(page)
    inputs = Dom(box).all('input')
    assert [attrs['value'] for attrs in inputs if attrs.get('name') == 'folder'] == ['replaced_ab12cd34', 'replaced_zz99xx00']
    assert [attrs.get('value') for attrs in inputs if attrs.get('name') == 'temp_files'] == ['1']
    assert [(attrs.get('type'), attrs.get('value')) for attrs in inputs if attrs.get('name') == 'temp_count'] == [('hidden', '2')]    # die gezeigte Zahl
    words = [attrs for attrs in inputs if attrs.get('name') == 'confirm_word']
    assert len(words) == 1 and 'required' in words[0]
    assert '<td>replaced_ab12cd34</td>' in box and '<td class="num">3 KB</td>' in box and '<td class="num">2,5 MB</td>' in box
    assert '2 Zwischendateien' in box and f'<strong>{WORD}</strong>' in box
    assert 'unfertig' not in box and 'ohne_ziel' not in box
    assert 'action="/backup/leftovers/remove"' in box and 'method="POST"' in box and LEFTOVERS_HINT in box
    for fragment in (userctx.DATA_ROOT, 'Belege', 'notiz.txt', 'a.pdf'):         # Ordnernamen und Zahlen – nie ein Pfad des Servers
        assert fragment not in box, fragment


def test_one_copy_is_counted_in_the_singular(server_port, auto_login):
    plant_copy('notiz.txt')
    box = box_of(page_of(server_port))
    assert '1 Zwischendatei ' in box and 'Zwischendateien' not in box and 'name="folder"' not in box
    assert [attrs.get('value') for attrs in Dom(box).all('input') if attrs.get('name') == 'temp_count'] == ['1']


def test_without_leftovers_the_page_has_no_box_and_the_hint_names_the_risk_when_there_are(server_port, auto_login):
    plant_folder('restore_unfertig')
    plant('backup/20260105_Backup.zip', b'archiv')
    plant('Belege/2026/b.pdf', b'beleg')
    assert HEADING not in page_of(server_port)
    plant_folder('replaced_a1b2c3d4')
    assert 'der einzige vollständige Stand' in box_of(page_of(server_port))
    assert 'Erst prüfen oder zurückkopieren, dann entfernen.' in LEFTOVERS_HINT and 'Dateien „….restore_tmp“ sind Kopien.' in LEFTOVERS_HINT


def test_nothing_is_listed_below_the_four_folders_the_backup_leaves_out(auto_login):
    for top in backup_mod._EXCLUDED_DIRS:
        plant_copy(f'{top}/a.bin')
    plant_copy('Belege/tests/a.bin')                                           # ein gleichnamiger Unterordner weiter unten gehört zu den Daten
    found = backup_mod.restore_leftovers(admin_dir(), set())
    assert found.temp_files == ['Belege/tests/a.bin.restore_tmp'] and found.folders == []


def test_only_a_regular_file_beside_its_target_counts_as_a_copy(auto_login):
    plant('a.pdf.restore_tmp')                                                 # kein Ziel daneben
    os.makedirs(os.path.join(admin_dir(), 'b.pdf'))
    os.makedirs(os.path.join(admin_dir(), 'b.pdf' + backup_mod.RESTORE_TMP_SUFFIX))   # ein Ordner mit dem Namen einer Kopie
    plant(backup_mod.RESTORE_TMP_SUFFIX)                                       # nur die Endung
    plant('c.restore_tmp.txt')                                                 # die Endung steht nicht am Ende
    assert backup_mod.restore_leftovers(admin_dir(), set()) == backup_mod.Leftovers([], [])


def test_a_receipt_named_restore_tmp_is_never_listed(server_port, auto_login):
    """Ein Beleg, der zufällig so heißt (neben ihm liegt die Datei ohne die Endung), gehört zu einer Zeile der Datenbank – ob der Pfad
    relativ, absolut oder mit ``..`` gespeichert ist, und auch als Dokument einer Rechnung."""
    books = make_books(auto_login)
    relative = plant('Belege/2026/scan.pdf.restore_tmp')
    plant('Belege/2026/scan.pdf')
    absolute = plant('Belege/2026/zwei.pdf.restore_tmp')
    plant('Belege/2026/zwei.pdf')
    dotted = plant('Belege/2026/drei.pdf.restore_tmp')
    plant('Belege/2026/drei.pdf')
    invoice = plant('invoices/2026/R1 Kunde.pdf.restore_tmp')
    plant('invoices/2026/R1 Kunde.pdf')
    real = plant_copy('notiz.txt')                                             # die einzige echte Kopie
    auto_login.db.insert_receipt('26B001', '2026-03-04', 'scan.pdf.restore_tmp', 'Belege/2026/scan.pdf.restore_tmp', '')
    auto_login.db.insert_receipt('26B002', '2026-03-04', 'zwei.pdf.restore_tmp', absolute, '')
    auto_login.db.insert_receipt('26B003', '2026-03-04', 'drei.pdf.restore_tmp', 'Belege/2026/../2026/drei.pdf.restore_tmp', '')
    books.db.update_invoice_pdf_path(books.invoice, invoice)

    stored = auto_login.db.stored_file_paths()
    assert sorted(stored) == sorted(['Belege/2026/scan.pdf.restore_tmp', absolute, 'Belege/2026/../2026/drei.pdf.restore_tmp', invoice])
    referenced = backup_mod.referenced_paths(admin_dir(), stored)
    assert backup_mod.restore_leftovers(admin_dir(), referenced).temp_files == ['notiz.txt.restore_tmp']
    assert '1 Zwischendatei ' in box_of(page_of(server_port))                  # die Seite rechnet ebenso

    # entfernt wird auch nur die eine: die vier Belege bleiben, wie sie sind
    assert answer(remove(server_port, auto_login, [('temp_files', '1'), ('temp_count', '1'), ('confirm_word', WORD)])) == removed(0, 1)
    assert not os.path.exists(real)
    assert all(os.path.exists(path) for path in (relative, absolute, dotted, invoice))


def test_the_resolved_paths_cover_a_relative_value_from_the_data_folder_and_from_the_working_folder(tmp_path, monkeypatch):
    folder = tmp_path / 'daten'
    (folder / 'Belege').mkdir(parents=True)
    (tmp_path / 'arbeit' / 'Belege').mkdir(parents=True)
    monkeypatch.chdir(tmp_path / 'arbeit')
    found = backup_mod.referenced_paths(str(folder), ['Belege/a.pdf', os.path.join(str(folder), 'b.pdf'), None, '', 7, 'c\0d', b'x'])
    assert found == {os.path.normcase(os.path.realpath(path)) for path in (
        os.path.join(str(tmp_path), 'arbeit', 'Belege', 'a.pdf'), os.path.join(str(folder), 'Belege', 'a.pdf'), os.path.join(str(folder), 'b.pdf'))}


def test_a_link_named_replaced_is_not_listed_and_its_target_stays(server_port, auto_login, tmp_path):
    outside = tmp_path / 'fremd'
    outside.mkdir()
    (outside / 'wichtig.txt').write_text('gehört nicht zur Wiederherstellung', encoding='utf-8')
    make_symlink(str(outside), os.path.join(backup_folder(), 'replaced_verweis'))
    make_symlink(str(outside / 'wichtig.txt'), os.path.join(backup_folder(), 'replaced_datei'))
    plant('notiz.txt')
    make_symlink(str(outside / 'wichtig.txt'), os.path.join(admin_dir(), 'notiz.txt' + backup_mod.RESTORE_TMP_SUFFIX))   # eine „Kopie“, die ein Link ist
    plant('lose.txt')
    make_symlink(str(outside / 'gibtsnicht'), os.path.join(admin_dir(), 'lose.txt' + backup_mod.RESTORE_TMP_SUFFIX))      # ein Link ins Leere
    assert backup_mod.restore_leftovers(admin_dir(), set()) == backup_mod.Leftovers([], [])
    assert HEADING not in page_of(server_port)
    before = (state(admin_dir()), state(str(outside)))
    fields = [('folder', 'replaced_verweis'), ('folder', 'replaced_datei'), ('temp_files', '1'), ('temp_count', '0'), ('confirm_word', WORD)]
    assert answer(remove(server_port, auto_login, fields)) == removed(0, 0)
    assert (state(admin_dir()), state(str(outside))) == before                 # weder die Links noch ihre Ziele


def test_a_link_inside_a_folder_is_removed_itself_and_never_followed(server_port, auto_login, tmp_path):
    outside = tmp_path / 'fremd'
    outside.mkdir()
    (outside / 'wichtig.txt').write_text('bleibt', encoding='utf-8')
    folder = plant_folder('replaced_mit_link')
    make_symlink(str(outside), os.path.join(folder, 'ordner_verweis'))
    make_symlink(str(outside / 'wichtig.txt'), os.path.join(folder, 'datei_verweis'))
    assert answer(remove(server_port, auto_login, [('folder', 'replaced_mit_link'), ('confirm_word', WORD)])) == removed(1, 0)
    assert not os.path.lexists(folder)
    assert (outside / 'wichtig.txt').read_text(encoding='utf-8') == 'bleibt'


# ── Entfernen ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('words', [
    pytest.param([], id='kein-Feld'),
    pytest.param([''], id='leer'),
    pytest.param(['entfernen'], id='Kleinschreibung'),
    pytest.param(['ENTFERNEN!'], id='mit-Zusatz'),
    pytest.param(['LEEREN'], id='das-Wort-des-anderen-Kastens'),
    pytest.param([WORD, WORD], id='zweimal'),
    pytest.param([WORD, 'nein'], id='zwei-Werte'),
])
def test_without_exactly_the_word_nothing_is_changed(server_port, auto_login, words):
    plant_folder('replaced_a1b2c3d4')
    plant_copy('notiz.txt')
    before = state(admin_dir())
    fields = [('folder', 'replaced_a1b2c3d4'), ('temp_files', '1')] + [('confirm_word', word) for word in words]
    assert answer(remove(server_port, auto_login, fields)) == ('error', handlers.LEFTOVERS_WORD_MISSING)
    assert state(admin_dir()) == before


def test_removal_needs_the_word_and_removes_only_what_was_chosen(server_port, auto_login):
    first = plant_folder('replaced_aaaa1111', {'stand.txt': b'eins'})
    second = plant_folder('replaced_bbbb2222', {'stand.txt': b'zwei'})
    third = plant_folder('replaced_cccc3333', {'stand.txt': b'drei'})
    restore = plant_folder('restore_dddd4444')
    copy = plant_copy('Belege/2026/a.pdf')
    other_copy = plant_copy('notiz.txt')
    archive = plant('backup/20260105_Backup.zip', b'archiv')
    target = os.path.join(admin_dir(), 'notiz.txt')

    fields = [('folder', 'replaced_aaaa1111'), ('folder', 'replaced_cccc3333'), ('confirm_word', f'  {WORD}  ')]      # Leerraum außen zählt nicht
    assert answer(remove(server_port, auto_login, fields)) == removed(2, 0)
    assert not os.path.lexists(first) and not os.path.lexists(third)
    assert os.path.isdir(second) and os.path.isdir(restore) and os.path.exists(copy) and os.path.exists(other_copy)   # Angehaktes, sonst nichts
    assert os.path.exists(archive) and os.path.exists(target)

    assert answer(remove(server_port, auto_login, [('temp_files', '1'), ('temp_count', '2'), ('confirm_word', WORD)])) == removed(0, 2)
    assert not os.path.exists(copy) and not os.path.exists(other_copy)
    assert os.path.isdir(second) and os.path.exists(archive) and os.path.exists(target)
    with open(os.path.join(admin_dir(), 'Belege', '2026', 'a.pdf'), 'rb') as handle:
        assert handle.read() == b'Ziel'                                        # das Ziel selbst bleibt
    assert HEADING in page_of(server_port)                                     # ``replaced_bbbb2222`` ist noch da

    assert answer(remove(server_port, auto_login, [('folder', 'replaced_bbbb2222'), ('confirm_word', WORD)])) == removed(1, 0)
    assert HEADING not in page_of(server_port)                                 # nichts mehr da: kein Kasten
    assert os.path.isdir(restore) and os.path.exists(archive)


@pytest.mark.parametrize('flag', [['0'], ['on'], ['true'], ['1', '1'], ['2'], []])
def test_the_copies_go_only_with_exactly_one_flag_of_one(server_port, auto_login, flag):
    copy = plant_copy('notiz.txt')
    fields = [('temp_files', value) for value in flag] + [('confirm_word', WORD)]
    assert answer(remove(server_port, auto_login, fields)) == removed(0, 0)
    assert os.path.exists(copy)


def test_the_number_the_page_shows_is_the_number_the_removal_expects(server_port, auto_login):
    """Der Weg des Browsers: Das Formular der Seite trägt die Zahl, und mit ihr geht das Entfernen durch."""
    plant_folder('replaced_aaaa1111')
    first, second = plant_copy('Belege/2026/a.pdf'), plant_copy('notiz.txt')
    inputs = Dom(box_of(page_of(server_port))).all('input')
    shown = [attrs['value'] for attrs in inputs if attrs.get('name') == 'temp_count']
    assert shown == ['2']
    fields = [('folder', 'replaced_aaaa1111'), ('temp_files', '1'), ('temp_count', shown[0]), ('confirm_word', WORD)]
    assert answer(remove(server_port, auto_login, fields)) == removed(1, 2)
    assert not os.path.exists(first) and not os.path.exists(second)


def test_when_the_copies_have_changed_since_the_page_was_shown_nothing_is_removed(server_port, auto_login):
    """Die Seite zeigte zwei Kopien. Kommt vor dem Entfernen eine dritte dazu oder ist eine weg, bleibt alles, wie es ist – auch der Ordner und
    die Kopien, die schon angezeigt waren; nach dem Neuladen (die Seite zeigt die neue Zahl) geht es."""
    folder = plant_folder('replaced_aaaa1111')
    first, second = plant_copy('Belege/2026/a.pdf'), plant_copy('notiz.txt')
    fields = [('folder', 'replaced_aaaa1111'), ('temp_files', '1'), ('confirm_word', WORD)]
    before = state(admin_dir())

    third = plant_copy('Belege/2026/c.pdf')                                     # eine kam hinzu: gezeigt 2, jetzt 3
    changed = ('error', backup_mod.LEFTOVERS_CHANGED)
    assert answer(remove(server_port, auto_login, fields + [('temp_count', '2')])) == changed
    assert os.path.isdir(folder) and all(os.path.exists(path) for path in (first, second, third))
    os.remove(third)
    os.remove(third[:-len(backup_mod.RESTORE_TMP_SUFFIX)])
    assert state(admin_dir()) == before

    os.remove(second)                                                           # eine ist weg: gezeigt 2, jetzt 1
    assert answer(remove(server_port, auto_login, fields + [('temp_count', '2')])) == changed
    assert os.path.isdir(folder) and os.path.exists(first)

    assert [attrs['value'] for attrs in Dom(box_of(page_of(server_port))).all('input') if attrs.get('name') == 'temp_count'] == ['1']
    assert answer(remove(server_port, auto_login, fields + [('temp_count', '1')])) == removed(1, 1)
    assert not os.path.lexists(folder) and not os.path.exists(first)


@pytest.mark.parametrize('counts', [
    pytest.param([], id='fehlt'), pytest.param([''], id='leer'), pytest.param(['  '], id='Leerraum'), pytest.param(['abc'], id='Text'),
    pytest.param(['-2'], id='negativ'), pytest.param(['+2'], id='mit-Vorzeichen'), pytest.param(['2.0'], id='Dezimalzahl'),
    pytest.param(['2e0'], id='Exponent'), pytest.param(['0x2'], id='hexadezimal'), pytest.param(['２'], id='Ziffer-anderer-Schrift'),
    pytest.param(['2', '2'], id='zweimal'), pytest.param(['1', '2'], id='zwei-Werte'), pytest.param(['9' * 20], id='viel-zu-gross'),
    pytest.param(['1000000000'], id='ueber-der-Grenze'), pytest.param(['3'], id='eine-andere-Zahl'),
])
def test_without_the_exact_number_of_copies_the_copies_and_the_folders_stay(server_port, auto_login, counts):
    plant_folder('replaced_aaaa1111')
    plant_copy('Belege/2026/a.pdf')
    plant_copy('notiz.txt')
    before = state(admin_dir())
    fields = [('folder', 'replaced_aaaa1111'), ('temp_files', '1'), ('confirm_word', WORD)] + [('temp_count', value) for value in counts]
    assert answer(remove(server_port, auto_login, fields)) == ('error', backup_mod.LEFTOVERS_CHANGED)
    assert state(admin_dir()) == before


def test_without_the_tick_for_the_copies_the_number_does_not_matter(server_port, auto_login):
    first, second = plant_folder('replaced_aaaa1111'), plant_folder('replaced_bbbb2222')
    copy = plant_copy('notiz.txt')
    fields = [('folder', 'replaced_aaaa1111'), ('confirm_word', WORD)]
    assert answer(remove(server_port, auto_login, fields + [('temp_count', '9')])) == removed(1, 0)       # eine falsche Zahl
    assert answer(remove(server_port, auto_login, [('folder', 'replaced_bbbb2222'), ('temp_count', 'abc'), ('confirm_word', WORD)])) == removed(1, 0)
    assert not os.path.lexists(first) and not os.path.lexists(second) and os.path.exists(copy)
    assert answer(remove(server_port, auto_login, [('confirm_word', WORD)])) == removed(0, 0)             # keine Zahl, nichts gewählt


@pytest.mark.parametrize('name', ['restore_dddd4444', 'replaced_gibtsnicht', '../Belege', 'Belege', '.', '..', '', 'backup', '/etc',
                                  'replaced_x/../../Belege', 'replaced_aaaa1111/stand.txt', 'REPLACED_AAAA1111', 'replaced_aaaa1111 '])
def test_only_names_from_the_fresh_list_are_removed(server_port, auto_login, name):
    plant_folder('replaced_aaaa1111')
    plant_folder('restore_dddd4444')
    plant('Belege/2026/a.pdf')
    before = state(admin_dir())
    assert answer(remove(server_port, auto_login, [('folder', name), ('confirm_word', WORD)])) == removed(0, 0)
    assert state(admin_dir()) == before


def test_a_folder_name_with_markup_is_shown_escaped_and_removed_by_its_exact_name(server_port, auto_login):
    name = 'replaced_<img src=x onerror=alert(1)>"\'&'
    try:
        plant_folder(name)
    except OSError:
        pytest.skip('das Dateisystem erlaubt diese Zeichen im Namen nicht')
    page = page_of(server_port)
    box = box_of(page)
    assert '<img' not in box and '&lt;img src=x onerror=alert(1)&gt;' in box
    dom = Dom(page)
    assert 'img' not in dom.names
    assert [attrs['value'] for attrs in dom.all('input') if attrs.get('name') == 'folder'] == [name]       # das Attribut trägt genau den Namen
    assert answer(remove(server_port, auto_login, [('folder', name), ('confirm_word', WORD)])) == removed(1, 0)
    assert not os.path.lexists(os.path.join(backup_folder(), name))


def test_nothing_is_removed_by_itself_and_the_other_ways_leave_the_folders_alone(server_port, auto_login):
    """Weder das Laden der Seite noch das Löschen einer Sicherung fasst ``replaced_*`` an."""
    folder = plant_folder('replaced_aaaa1111')
    copy = plant_copy('notiz.txt')
    page_of(server_port)
    body = urllib.parse.urlencode([('file', 'replaced_aaaa1111'), ('csrf', auto_login.csrf)])
    resp = send(server_port, 'POST', '/backup/delete', {'Content-Type': FORM, 'Origin': own_origin(server_port)}, body)
    assert resp.status == 303 and 'backup_delete=error' in resp.headers['Location']
    assert backup_mod.downloadable_backups(admin_dir()) == []
    assert os.path.isdir(folder) and os.path.exists(copy)


# ── Methode, Herkunft, Token, Demo, Sperre ───────────────────────────────────
def test_the_route_is_an_action_and_nothing_else():
    assert ROUTE in server_app._ACTION_PATHS
    for name in ('_GENERATE_PATHS', '_JSON_PATHS', '_POST_ONLY_JSON_PATHS', '_SEARCH_PATHS', '_UPLOAD_PATHS', '_LOCK_FREE_ROUTES'):
        assert ROUTE not in getattr(server_app, name), name


def test_removal_is_post_only_refused_in_demo_and_from_a_foreign_origin(server_port, auto_login):
    folder = plant_folder('replaced_aaaa1111')
    copy = plant_copy('notiz.txt')
    fields = [('folder', 'replaced_aaaa1111'), ('temp_files', '1'), ('confirm_word', WORD)]
    for query in ('', '?folder=replaced_aaaa1111', '?id=1'):
        resp = get(server_port, ROUTE + query)
        assert resp.status == 405 and resp.headers['Allow'] == 'POST'
    for headers in ({'Origin': FOREIGN_ORIGIN}, {'Sec-Fetch-Site': 'cross-site'}, {'Sec-Fetch-Site': 'same-site'}):
        resp = send(server_port, 'POST', ROUTE, {'Content-Type': FORM, **headers}, urllib.parse.urlencode(fields + [('csrf', auto_login.csrf)]))
        assert resp.status == 403, headers
    for token in ([], [('csrf', 'falsch')]):                                    # ohne und mit falschem Token
        resp = send(server_port, 'POST', ROUTE, {'Content-Type': FORM, 'Origin': own_origin(server_port)}, urllib.parse.urlencode(fields + token))
        assert resp.status == 403 and 'Sicherheits-Token' in resp.text
    assert os.path.isdir(folder) and os.path.exists(copy)


def test_in_the_demo_mode_nothing_is_removed_and_the_page_shows_no_box(server_port, demo_site):
    folder = plant_folder('replaced_aaaa1111', user_dir=os.path.join(userctx.DATA_ROOT, 'users', 'demo'))
    assert HEADING not in page_of(server_port)
    body = urllib.parse.urlencode([('folder', 'replaced_aaaa1111'), ('confirm_word', WORD), ('csrf', demo_site.csrf)])
    resp = send(server_port, 'POST', ROUTE, {'Content-Type': FORM, 'Origin': own_origin(server_port)}, body)
    assert resp.status == 403 and resp.text == handlers.LEFTOVERS_DEMO_REFUSED == 'Im Demo-Modus lassen sich keine Reste entfernen.'
    assert resp.headers['Content-Type'] == 'text/plain; charset=utf-8' and 'Location' not in resp.headers
    assert os.path.isdir(folder) and userctx.DATA_ROOT not in resp.text


def test_while_a_backup_or_restore_runs_nothing_is_removed_and_nobody_waits(server_port, auto_login):
    folder = plant_folder('replaced_aaaa1111')
    fields = [('folder', 'replaced_aaaa1111'), ('confirm_word', WORD)]
    with backup_mod._exclusive(admin_dir()):
        assert answer(remove(server_port, auto_login, fields)) == ('error', backup_mod.BUSY)
        assert os.path.isdir(folder)
    assert answer(remove(server_port, auto_login, fields)) == removed(1, 0)    # danach geht es
    assert not os.path.lexists(folder)


def test_a_user_removes_only_in_the_own_folder(server_port):
    installation.set_up(auto_login=False, users=[('bob', False)])
    token = auth.create_session('bob')
    theirs = plant_folder('replaced_aaaa1111', user_dir=os.path.join(userctx.DATA_ROOT, 'users', 'admin'))
    mine = plant_folder('replaced_aaaa1111', user_dir=os.path.join(userctx.DATA_ROOT, 'users', 'bob'))
    body = urllib.parse.urlencode([('folder', 'replaced_aaaa1111'), ('confirm_word', WORD), ('csrf', auth.csrf_for(token))])
    resp = send(server_port, 'POST', ROUTE, {'Content-Type': FORM, 'Origin': own_origin(server_port), 'Cookie': f'session={token}'}, body)
    assert answer(resp) == removed(1, 0)
    assert not os.path.lexists(mine) and os.path.isdir(theirs)


# ── Meldungen ────────────────────────────────────────────────────────────────
def test_message_shows_only_names_and_numbers(server_port, auto_login):
    plant_folder('replaced_aaaa1111')
    plant_copy('Belege/2026/a.pdf')
    plant_copy('notiz.txt')
    resp = remove(server_port, auto_login, [('folder', 'replaced_aaaa1111'), ('temp_files', '1'), ('temp_count', '2'), ('confirm_word', WORD)])
    assert answer(resp) == ('ok', 'Reste entfernt: 1 Ordner, 2 Zwischendateien.')
    for fragment in (userctx.DATA_ROOT, 'backup', 'Belege', 'notiz', 'restore_tmp'):
        assert fragment not in urllib.parse.unquote(resp.headers['Location']), fragment
    page = page_of(server_port, resp.headers['Location'])
    assert message_of(page) == 'Reste entfernt: 1 Ordner, 2 Zwischendateien.' and len(message_of(page)) < MSG_MAX_LENGTH
    script = script_file('data_page', 'Reste entfernen: Ergebnis')
    assert "appMsg(miscMsg, status === 'ok' ? 'success' : 'error')" in script and 'data_page' in script_names(page)
    assert HEADING not in page                                                 # die Meldung steht auch ohne den Kasten da


def test_a_failing_removal_is_a_fixed_sentence_and_the_error_goes_only_to_the_log(server_port, auto_login, monkeypatch, capsys):
    folder = plant_folder('replaced_aaaa1111')

    def broken(path):
        raise OSError('/geheim/pfad kaputt')
    monkeypatch.setattr(backup_mod, '_remove_entry', broken)
    resp = remove(server_port, auto_login, [('folder', 'replaced_aaaa1111'), ('confirm_word', WORD)])
    assert answer(resp) == ('error', handlers.LEFTOVERS_FAILED)
    assert 'geheim' not in resp.headers['Location'] and userctx.DATA_ROOT not in resp.headers['Location']
    assert '/geheim/pfad kaputt' in capsys.readouterr().err
    assert os.path.isdir(folder)


def test_the_fixed_sentences_name_no_path():
    assert backup_mod.LEFTOVERS_CHANGED == 'Die Reste haben sich inzwischen geändert – bitte die Seite neu laden. Es wurde nichts entfernt.'
    assert handlers.LEFTOVERS_WORD_MISSING == 'Zur Bestätigung bitte ENTFERNEN eintippen – es wurde nichts geändert.'
    assert handlers.LEFTOVERS_FAILED.endswith('Einzelheiten stehen im Server-Log.')
    for sentence in (handlers.LEFTOVERS_DEMO_REFUSED, handlers.LEFTOVERS_WORD_MISSING, handlers.LEFTOVERS_FAILED, backup_mod.LEFTOVERS_CHANGED,
                     handlers.LEFTOVERS_REMOVED.format(folders=1, files=2)):
        assert '/' not in sentence and '\\' not in sentence
