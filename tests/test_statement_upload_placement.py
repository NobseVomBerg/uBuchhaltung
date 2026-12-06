# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Import der Seite „Buchungen“ (``POST /upload_receipts``) legt Dateien ab, ohne etwas zu überschreiben und ohne einem Link zu folgen.

Die hochgeladene Datei liegt zuerst allein in einem neuen Zwischenordner (``upload_tmp/statements/<32 Hex-Zeichen>/``); dort liest sie der Parser, von
dort zieht sie an ihren Platz: ein Kontoauszug mit Datum nach ``Belege/<Jahr>/Konten/<Bank>/``, alles andere nach ``Documents/``. Gleicher Inhalt unter
gleichem Namen wird nicht noch einmal geschrieben; anderer Inhalt bekommt in ``Documents/`` einen neuen Namen (``_2``, ``_3`` …), bei einem Kontoauszug
bleibt die Ablehnung (``DocumentExists``). Ein Link als Ordner oder Ziel wird nie verfolgt. Nach jeder Datei ist der Zwischenordner weg.

Die Antwort nennt je Datei den Pfad relativ zu ``Documents/`` (``scan.pdf``, ``../Belege/<Jahr>/Konten/<Bank>/<Name>``), gebildet aus den Teilen der Ablage:
Ist ``Belege/`` ein Link auf einen anderen Ort, steht dessen Lage nie darin.

Der Parser ist ersetzt (``document_parser.parse_document_isolated``, der Einstieg des Servers in den Kindprozess, liefert ein festes Ergebnis): Geprüft wird die
Ablage, nicht das Lesen. Das Lesen im Kindprozess prüft ``tests/test_statement_read_isolated.py``.

Alle Namen und Inhalte sind erfundene Testwerte.
"""
import datetime
import errno
import json
import os
import stat

import pytest

from importers import document_parser
import userctx
from importers.document_parser import DocumentExists, DocumentParser
from server import upload_handler
from server.upload_handler import UPLOAD_FAILED
from tests.test_backup_download import admin_dir, make_symlink
from tests.test_upload_feedback import other_files, upload

GENERIC = {'type': 'generic', 'text': '', 'iban': None, 'date': None}
STATEMENT = {'transactions': [], 'document_date': datetime.datetime(2026, 5, 31), 'bank_code': 'TESTBANK', 'iban': 'DE00TEST', 'currency': 'EUR',
             'warnings': []}
DATED_DOCUMENT = {'document_date': datetime.datetime(2026, 5, 31), 'bank_code': 'TESTBANK'}        # datiert, aber kein Kontoauszug: ``Belege/<Jahr>/general/``
KNOWN_SENTENCE = ("Datei 'auszug.pdf' existiert bereits mit unterschiedlichem Inhalt. "
                  "Bitte umbenennen oder vorhandene Datei prüfen.")


# ── Hilfen ───────────────────────────────────────────────────────────────────
def parsed_as(monkeypatch, result):
    """Der Parser liest die Datei nie, er liefert dieses feste Ergebnis (das Ablegen danach ist das echte). Ersetzt wird der Einstieg des Servers, nicht
    ``DocumentParser.parse_document``: Das läuft im Kindprozess, dort greift kein Ersatz des Tests."""
    monkeypatch.setattr(document_parser, 'parse_document_isolated', lambda name, data, timeout=None, command=None: dict(result))


def path_in(*parts):
    return os.path.join(admin_dir(), *parts)


def plant(relative, content):
    path = path_in(*relative.split('/'))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as handle:
        handle.write(content)
    return path


def read(path):
    with open(path, 'rb') as handle:
        return handle.read()


def tree(root):
    """Alles unter ``root`` ohne einem Link zu folgen: ``{relativer Pfad: Inhalt bzw. None bei Ordnern und Links}``."""
    found = {}
    for folder, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = os.path.join(folder, name)
            found[os.path.relpath(path, root)] = read(path) if os.path.isfile(path) and not os.path.islink(path) else None
    return found


def staging():
    return path_in('upload_tmp', 'statements')


def assert_staging_empty():
    assert not os.path.isdir(staging()) or os.listdir(staging()) == [], os.listdir(staging())


def only(result):
    assert len(result) == 1, result
    return result[0]


# ── Documents/: nie überschreiben, nie einem Link folgen ─────────────────────
def test_an_upload_never_replaces_a_file_in_documents(server_port, auto_login, monkeypatch):
    parsed_as(monkeypatch, GENERIC)
    old = plant('Documents/scan.pdf', b'alter Beleg')
    auto_login.db.insert_receipt('26B001', '2026-03-04', 'scan.pdf', 'Documents/scan.pdf', '')       # ein Beleg des Bestands in Documents/ zeigt darauf
    before = tree(admin_dir())

    entry = only(other_files(upload(server_port, auto_login, ('scan.pdf', b'neuer Beleg, anderer Inhalt'))))
    assert entry == {'filename': 'scan.pdf', 'status': 'organized', 'path': 'scan_2.pdf'}
    assert read(old) == b'alter Beleg'                                                                # byteweise unverändert
    assert read(path_in('Documents', 'scan_2.pdf')) == b'neuer Beleg, anderer Inhalt'
    assert auto_login.db.fetch_receipts()[0][4] == 'Documents/scan.pdf'                               # der Beleg zeigt weiter auf seine Datei
    assert {name for name in tree(admin_dir()) if name not in before and not name.startswith('upload_tmp')} == {os.path.join('Documents', 'scan_2.pdf')}

    entry = only(other_files(upload(server_port, auto_login, ('scan.pdf', b'ein dritter Inhalt'))))
    assert entry['path'] == 'scan_3.pdf' and read(old) == b'alter Beleg'
    assert_staging_empty()


def test_the_same_content_under_the_same_name_is_not_written_again(server_port, auto_login, monkeypatch):
    parsed_as(monkeypatch, GENERIC)
    plant('Documents/scan.pdf', b'derselbe Inhalt')
    before = tree(path_in('Documents'))
    entry = only(other_files(upload(server_port, auto_login, ('scan.pdf', b'derselbe Inhalt'))))
    assert entry == {'filename': 'scan.pdf', 'status': 'organized', 'path': 'scan.pdf'}
    assert tree(path_in('Documents')) == before                                                       # nichts Neues, auch kein ``scan_2.pdf``
    assert_staging_empty()


def test_a_file_that_is_no_pdf_is_filed_the_same_way(server_port, auto_login, monkeypatch):
    parsed_as(monkeypatch, GENERIC)
    plant('Documents/notiz.txt', b'alt')
    assert only(other_files(upload(server_port, auto_login, ('notiz.txt', b'neu')))) == {'filename': 'notiz.txt', 'status': 'uploaded'}
    assert only(other_files(upload(server_port, auto_login, ('notiz.txt', b'alt')))) == {'filename': 'notiz.txt', 'status': 'uploaded'}
    assert tree(path_in('Documents')) == {'notiz.txt': b'alt', 'notiz_2.txt': b'neu'}                 # nur das Neue bekam einen Namen
    assert only(other_files(upload(server_port, auto_login, ('frei.txt', b'x')))) == {'filename': 'frei.txt', 'status': 'uploaded'}
    assert read(path_in('Documents', 'frei.txt')) == b'x'
    assert_staging_empty()


def test_two_files_of_one_upload_with_the_same_name_do_not_meet(server_port, auto_login, monkeypatch):
    parsed_as(monkeypatch, GENERIC)
    result = other_files(upload(server_port, auto_login, ('scan.pdf', b'eins'), ('scan.pdf', b'zwei')))
    assert [entry['path'] for entry in result] == ['scan.pdf', 'scan_2.pdf']
    assert tree(path_in('Documents')) == {'scan.pdf': b'eins', 'scan_2.pdf': b'zwei'}
    assert_staging_empty()


def test_an_upload_never_follows_a_link_in_documents(server_port, auto_login, monkeypatch, tmp_path):
    parsed_as(monkeypatch, GENERIC)
    outside = tmp_path / 'fremd'
    outside.mkdir()
    (outside / 'ziel.pdf').write_bytes(b'gehoert nicht zur Ablage')
    os.makedirs(path_in('Documents'))
    make_symlink(str(outside / 'ziel.pdf'), path_in('Documents', 'scan.pdf'))
    make_symlink(str(outside / 'gibtsnicht.pdf'), path_in('Documents', 'lose.pdf'))                   # ein Link ins Leere

    assert only(other_files(upload(server_port, auto_login, ('scan.pdf', b'neu'))))['path'] == 'scan_2.pdf'
    assert only(other_files(upload(server_port, auto_login, ('scan.pdf', b'gehoert nicht zur Ablage'))))['path'] == 'scan_3.pdf'     # nicht durch den Link gelesen
    assert only(other_files(upload(server_port, auto_login, ('lose.pdf', b'neu'))))['path'] == 'lose_2.pdf'
    assert (outside / 'ziel.pdf').read_bytes() == b'gehoert nicht zur Ablage' and sorted(os.listdir(outside)) == ['ziel.pdf']
    assert os.path.islink(path_in('Documents', 'scan.pdf')) and os.path.islink(path_in('Documents', 'lose.pdf'))
    assert read(path_in('Documents', 'scan_2.pdf')) == b'neu' and not os.path.islink(path_in('Documents', 'scan_2.pdf'))
    assert_staging_empty()


def test_documents_exists_after_every_upload_even_when_nothing_is_filed_there(server_port, auto_login):
    assert not os.path.exists(path_in('Documents'))
    result = other_files(upload(server_port, auto_login, ('keine_liste.csv', b'das ist keine Umsatzliste')))
    assert [entry['status'] for entry in result] == ['warning']                                         # eine CSV wird nur im Speicher gelesen
    assert os.path.isdir(path_in('Documents')) and os.listdir(path_in('Documents')) == []
    assert_staging_empty()


def test_documents_itself_may_not_be_a_link(server_port, auto_login, monkeypatch, tmp_path, capsys):
    parsed_as(monkeypatch, GENERIC)
    outside = tmp_path / 'fremd'
    outside.mkdir()
    make_symlink(str(outside), path_in('Documents'))
    entry = only(other_files(upload(server_port, auto_login, ('scan.pdf', b'neu'))))
    assert entry == {'filename': 'scan.pdf', 'status': 'error', 'error': UPLOAD_FAILED}
    assert os.listdir(outside) == []                                                                   # dort liegt nichts
    assert 'Link' in capsys.readouterr().err                                                           # der Grund steht im Server-Log
    assert_staging_empty()


# ── Kontoauszüge unter Belege/<Jahr>/Konten/<Bank>/ ──────────────────────────
def test_a_statement_with_a_date_is_filed_by_year_and_bank(server_port, auto_login, monkeypatch):
    parsed_as(monkeypatch, STATEMENT)
    entry = only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'Kontoauszug eins'))))
    assert entry['status'] == 'warning' and entry['error'] == 'Kontoauszug erkannt, aber keine Umsätze gelesen.'
    assert entry['path'] == os.path.join('..', 'Belege', '2026', 'Konten', 'TESTBANK', 'auszug.pdf')
    assert read(path_in('Belege', '2026', 'Konten', 'TESTBANK', 'auszug.pdf')) == b'Kontoauszug eins'
    assert not os.path.exists(path_in('Documents', 'auszug.pdf'))
    assert_staging_empty()


def test_the_same_statement_twice_is_kept_once(server_port, auto_login, monkeypatch):
    parsed_as(monkeypatch, STATEMENT)
    first = only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'Kontoauszug eins'))))
    folder = path_in('Belege', '2026', 'Konten', 'TESTBANK')
    before = tree(folder)
    assert only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'Kontoauszug eins')))) == first      # wiederverwendet, kein Fehler
    assert tree(folder) == before == {'auszug.pdf': b'Kontoauszug eins'}
    entry = only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'Kontoauszug zwei'))))             # anderer Inhalt: abgelehnt
    assert entry == {'filename': 'auszug.pdf', 'status': 'warning', 'error': KNOWN_SENTENCE}
    assert tree(folder) == before
    assert_staging_empty()


def test_a_statement_target_that_is_a_link_is_refused_and_its_target_stays(server_port, auto_login, monkeypatch, tmp_path):
    parsed_as(monkeypatch, STATEMENT)
    outside = tmp_path / 'fremd'
    outside.mkdir()
    (outside / 'ziel.pdf').write_bytes(b'Kontoauszug eins')                                            # sogar mit demselben Inhalt: ein Link zählt nicht
    folder = path_in('Belege', '2026', 'Konten', 'TESTBANK')
    os.makedirs(folder)
    make_symlink(str(outside / 'ziel.pdf'), os.path.join(folder, 'auszug.pdf'))
    entry = only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'Kontoauszug eins'))))
    assert entry == {'filename': 'auszug.pdf', 'status': 'warning', 'error': KNOWN_SENTENCE}
    assert os.path.islink(os.path.join(folder, 'auszug.pdf')) and (outside / 'ziel.pdf').read_bytes() == b'Kontoauszug eins'
    assert os.listdir(outside) == ['ziel.pdf']
    assert_staging_empty()


@pytest.mark.parametrize('link', ['Belege/2026', 'Belege/2026/Konten', 'Belege/2026/Konten/TESTBANK'])
def test_a_link_as_a_folder_on_the_way_is_refused_before_anything_is_created(server_port, auto_login, monkeypatch, tmp_path, link):
    parsed_as(monkeypatch, STATEMENT)
    outside = tmp_path / 'fremd'
    outside.mkdir()
    os.makedirs(os.path.dirname(path_in(*link.split('/'))), exist_ok=True)
    make_symlink(str(outside), path_in(*link.split('/')))
    entry = only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'Kontoauszug eins'))))
    assert entry == {'filename': 'auszug.pdf', 'status': 'error', 'error': UPLOAD_FAILED}
    assert os.listdir(outside) == []                                                                   # auch kein Ordner darunter
    assert_staging_empty()


def test_a_belege_folder_that_is_a_link_to_another_place_still_works(server_port, auto_login, monkeypatch, tmp_path):
    """``Belege/`` darf ein Link sein (ein Ordner auf einem anderen Laufwerk); nur die Ordner darunter dürfen es nicht."""
    parsed_as(monkeypatch, STATEMENT)
    outside = tmp_path / 'nas'
    outside.mkdir()
    make_symlink(str(outside), path_in('Belege'))
    assert only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'Kontoauszug eins'))))['status'] == 'warning'
    assert (outside / '2026' / 'Konten' / 'TESTBANK' / 'auszug.pdf').read_bytes() == b'Kontoauszug eins'
    assert_staging_empty()


@pytest.mark.parametrize('parsed, folders', [
    pytest.param(STATEMENT, ('Konten', 'TESTBANK'), id='Kontoauszug'),
    pytest.param(DATED_DOCUMENT, ('general',), id='Beleg-mit-Datum'),
])
def test_the_report_never_names_where_a_belege_folder_that_is_a_link_points(server_port, auto_login, monkeypatch, tmp_path, parsed, folders):
    """Die Antwort nennt den Pfad aus den Teilen der Ablage (``../Belege/<Jahr>/…``), nicht den aufgelösten: Der Ordner, auf den der Link zeigt, bleibt
    auf dem Server."""
    parsed_as(monkeypatch, parsed)
    outside = tmp_path / 'archivlaufwerk' / 'sammlung'
    outside.mkdir(parents=True)
    make_symlink(str(outside), path_in('Belege'))
    response = upload(server_port, auto_login, ('auszug.pdf', b'Kontoauszug eins'))
    assert only(other_files(response))['path'] == os.path.join('..', 'Belege', '2026', *folders, 'auszug.pdf')
    for part in (str(tmp_path), str(outside), 'archivlaufwerk', 'sammlung', userctx.DATA_ROOT):
        assert part not in response.text, part
    assert (outside.joinpath('2026', *folders, 'auszug.pdf')).read_bytes() == b'Kontoauszug eins'                # abgelegt ist sie dort
    assert_staging_empty()


@pytest.mark.parametrize('bank_code, folder', [
    ('TESTBANK', 'TESTBANK'), ('VBR', 'VBR'), ('Bank_1-x', 'Bank_1-x'), ('A' * 20, 'A' * 20),
    ('A' * 21, 'unknown'), ('', 'unknown'), (None, 'unknown'), ('../evil', 'unknown'), ('a/b', 'unknown'), ('a b', 'unknown'), ('..', 'unknown'),
    ('Bänk', 'unknown'), ('C:\\x', 'unknown'), ('x\n', 'unknown'),
])
def test_only_a_plain_bank_code_names_a_folder(server_port, auto_login, monkeypatch, bank_code, folder):
    parsed_as(monkeypatch, {**STATEMENT, 'bank_code': bank_code})
    assert only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'Kontoauszug eins'))))['status'] == 'warning'
    assert sorted(os.listdir(path_in('Belege', '2026', 'Konten'))) == [folder]
    assert read(path_in('Belege', '2026', 'Konten', folder, 'auszug.pdf')) == b'Kontoauszug eins'
    assert not os.path.exists(path_in('Belege', '2026', 'evil'))


# ── die Zwischenablage ───────────────────────────────────────────────────────
def test_nothing_is_left_in_the_staging_folder(server_port, auto_login, monkeypatch):
    """Nach einer abgelegten, einer wiederverwendeten, einer abgelehnten und einer gescheiterten Datei, einem Nicht-PDF und einer Auswahl ohne Namen."""
    parsed_as(monkeypatch, STATEMENT)
    plant('Belege/2026/Konten/TESTBANK/anders.pdf', b'schon da, anderer Inhalt')
    assert only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'eins'))))['status'] == 'warning'          # abgelegt
    assert only(other_files(upload(server_port, auto_login, ('auszug.pdf', b'eins'))))['status'] == 'warning'          # wiederverwendet
    assert only(other_files(upload(server_port, auto_login, ('anders.pdf', b'neu'))))['error'] == KNOWN_SENTENCE.replace('auszug', 'anders')   # abgelehnt
    assert only(other_files(upload(server_port, auto_login, ('notiz.txt', b'x'))))['status'] == 'uploaded'            # kein PDF
    assert_staging_empty()

    def failing(self, filepath):
        raise RuntimeError('Absturz mitten im Lesen')
    monkeypatch.setattr(DocumentParser, 'process_and_organize', failing)
    assert only(other_files(upload(server_port, auto_login, ('kaputt.pdf', b'x'))))['error'] == UPLOAD_FAILED            # gescheitert
    assert_staging_empty()
    assert not os.path.exists(path_in('Documents', 'kaputt.pdf'))                                         # und nirgends eine Kopie davon


def test_the_staging_folder_is_private_and_holds_the_file_under_its_cleaned_name(server_port, auto_login, monkeypatch):
    seen = []
    parsed_as(monkeypatch, GENERIC)
    real = DocumentParser.process_and_organize

    def watching(self, filepath):
        folder = os.path.dirname(filepath)
        seen.append((os.path.basename(filepath), os.path.basename(folder), os.path.dirname(folder), stat.S_IMODE(os.stat(folder).st_mode),
                     sorted(os.listdir(folder))))
        return real(self, filepath)
    monkeypatch.setattr(DocumentParser, 'process_and_organize', watching)
    upload(server_port, auto_login, ('../../unten/scan.pdf', b'x'))
    (name, folder, parent, mode, content), = seen
    assert name == 'scan.pdf' and content == ['scan.pdf']                                              # nur der Name, nichts vom Pfad des Clients
    assert len(folder) == 32 and all(char in '0123456789abcdef' for char in folder) and parent == staging()
    if os.name == 'posix':
        assert mode == 0o700                                                                           # nur für den Eigentümer


def test_a_file_that_cannot_be_written_to_the_staging_folder_is_an_error_of_its_own(server_port, auto_login, monkeypatch, capsys):
    parsed_as(monkeypatch, GENERIC)
    real = os.open

    def refusing(path, flags, *args, **kwargs):
        if flags & os.O_EXCL and os.sep + 'statements' + os.sep in os.fspath(path):            # nur das Anlegen der Datei im Zwischenordner
            raise OSError(errno.ENOSPC, 'Kein Speicherplatz (Test)', os.fspath(path))
        return real(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, 'open', refusing)
    assert only(other_files(upload(server_port, auto_login, ('scan.pdf', b'x')))) == {'filename': 'scan.pdf', 'status': 'error', 'error': UPLOAD_FAILED}
    assert 'Kein Speicherplatz (Test)' in capsys.readouterr().err
    monkeypatch.setattr(os, 'open', real)
    assert_staging_empty()


# ── organize_file selbst ─────────────────────────────────────────────────────
def parser_in(tmp_path):
    data = tmp_path / 'ablage'
    data.mkdir()
    return DocumentParser(data_dir=str(data), log_dir=str(tmp_path / 'protokoll')), data


def test_across_filesystems_the_content_is_written_in_place_and_the_source_goes(tmp_path, monkeypatch):
    parser, data = parser_in(tmp_path)
    source = tmp_path / 'auszug.pdf'
    source.write_bytes(b'Kontoauszug eins')
    real = os.replace

    def replace(src, dst, *args, **kwargs):
        if os.fspath(src) == str(source):
            raise OSError(errno.EXDEV, 'Ungültiger Link über Gerätegrenzen hinweg (Test)', os.fspath(src))
        return real(src, dst, *args, **kwargs)
    monkeypatch.setattr(os, 'replace', replace)
    stored = parser.organize_file(str(source), datetime.datetime(2026, 5, 31), 'bank_statement', 'TESTBANK')
    assert stored == os.path.join(str(data), '2026', 'Konten', 'TESTBANK', 'auszug.pdf')
    assert read(stored) == b'Kontoauszug eins' and not source.exists()
    assert sorted(os.listdir(os.path.dirname(stored))) == ['auszug.pdf']                              # weder Teildatei noch Platzhalter bleiben


def test_a_file_that_is_already_in_its_place_stays(tmp_path):
    parser, data = parser_in(tmp_path)
    folder = data / '2026' / 'Konten' / 'TESTBANK'
    folder.mkdir(parents=True)
    (folder / 'auszug.pdf').write_bytes(b'Kontoauszug eins')
    stored = parser.organize_file(str(folder / 'auszug.pdf'), datetime.datetime(2026, 5, 31), 'bank_statement', 'TESTBANK')
    assert read(stored) == b'Kontoauszug eins' and sorted(os.listdir(folder)) == ['auszug.pdf']


def test_a_failing_move_leaves_no_placeholder_behind(tmp_path, monkeypatch):
    parser, data = parser_in(tmp_path)
    source = tmp_path / 'auszug.pdf'
    source.write_bytes(b'Kontoauszug eins')

    def replace(src, dst, *args, **kwargs):
        raise OSError(errno.EIO, 'Eingabe-/Ausgabefehler (Test)', os.fspath(src))
    monkeypatch.setattr(os, 'replace', replace)
    with pytest.raises(OSError):
        parser.organize_file(str(source), datetime.datetime(2026, 5, 31), 'bank_statement', 'TESTBANK')
    assert source.read_bytes() == b'Kontoauszug eins'                                                  # die Quelle ist unberührt
    assert os.listdir(data / '2026' / 'Konten' / 'TESTBANK') == []


def test_the_refusal_is_still_the_known_class(tmp_path):
    parser, data = parser_in(tmp_path)
    folder = data / '2026' / 'general'
    folder.mkdir(parents=True)
    (folder / 'x.pdf').write_bytes(b'alt')
    source = tmp_path / 'x.pdf'
    source.write_bytes(b'neu')
    with pytest.raises(DocumentExists) as raised:
        parser.organize_file(str(source), datetime.datetime(2026, 1, 1), 'general')
    assert str(raised.value) == "Datei 'x.pdf' existiert bereits mit unterschiedlichem Inhalt. Bitte umbenennen oder vorhandene Datei prüfen."
    assert source.read_bytes() == b'neu' and (folder / 'x.pdf').read_bytes() == b'alt'


def test_the_report_names_the_file_by_its_path_in_documents(server_port, auto_login, monkeypatch):
    parsed_as(monkeypatch, GENERIC)
    body = upload(server_port, auto_login, ('scan.pdf', b'x'))
    assert body.status == 200 and json.loads(body.text)['other_files'] == [{'filename': 'scan.pdf', 'status': 'organized', 'path': 'scan.pdf'}]
    assert userctx.DATA_ROOT not in body.text


# ── _to_documents selbst ─────────────────────────────────────────────────────
def staged_in_documents_setup(content):
    """``(Ordner Documents/ ohne Besucher, Pfad der Datei im Zwischenordner)`` – ohne Server, im Datenordner ohne Benutzer."""
    documents = os.path.join(userctx.DATA_ROOT, 'Documents')
    os.makedirs(documents)
    _folder, staged = upload_handler._stage('scan.pdf', content)
    return documents, staged


def test_across_filesystems_a_file_for_documents_is_written_in_place_and_the_source_goes(monkeypatch):
    documents, staged = staged_in_documents_setup(b'neuer Beleg, anderer Inhalt')
    with open(os.path.join(documents, 'scan.pdf'), 'wb') as handle:
        handle.write(b'alter Beleg')
    real, moves = os.replace, []

    def replace(src, dst, *args, **kwargs):
        if os.fspath(src) == staged and not moves:                                                       # nur das Verschieben aus dem Zwischenordner, einmal
            moves.append(os.fspath(dst))
            raise OSError(errno.EXDEV, 'Ungültiger Link über Gerätegrenzen hinweg (Test)', os.fspath(src))
        return real(src, dst, *args, **kwargs)
    monkeypatch.setattr(os, 'replace', replace)
    assert upload_handler._to_documents(staged, 'scan.pdf', b'neuer Beleg, anderer Inhalt') == 'scan_2.pdf'      # die Namensregel gilt weiter
    assert len(moves) == 1
    assert read(os.path.join(documents, 'scan.pdf')) == b'alter Beleg'                                  # nie überschrieben
    assert read(os.path.join(documents, 'scan_2.pdf')) == b'neuer Beleg, anderer Inhalt'
    assert sorted(os.listdir(documents)) == ['scan.pdf', 'scan_2.pdf']                                  # weder Platzhalter noch Teildatei
    assert not os.path.exists(staged)                                                                   # die Quelle ist entfernt


@pytest.mark.parametrize('code', [errno.EIO, errno.EXDEV])
def test_a_move_into_documents_that_fails_leaves_neither_placeholder_nor_part_and_keeps_the_source(monkeypatch, code):
    documents, staged = staged_in_documents_setup(b'neu')

    def replace(src, dst, *args, **kwargs):
        raise OSError(code, 'Fehler beim Verschieben (Test)', os.fspath(src))
    monkeypatch.setattr(os, 'replace', replace)
    with pytest.raises(OSError):
        upload_handler._to_documents(staged, 'scan.pdf', b'neu')
    assert os.listdir(documents) == []
    assert read(staged) == b'neu'


# ── die Hilfen von receipt_files ─────────────────────────────────────────────
def test_place_new_never_places_over_a_name_that_exists(tmp_path):
    from server import receipt_files
    (tmp_path / 'datei.pdf').write_bytes(b'alt')
    (tmp_path / 'ordner.pdf').mkdir()
    outside = tmp_path / 'ziel.bin'
    outside.write_bytes(b'fremd')
    make_symlink(str(outside), str(tmp_path / 'link.pdf'))
    make_symlink(str(tmp_path / 'gibtsnicht'), str(tmp_path / 'leer.pdf'))
    before = sorted(os.listdir(tmp_path))
    for name in ('datei.pdf', 'ordner.pdf', 'link.pdf', 'leer.pdf'):
        with pytest.raises(FileExistsError):
            receipt_files.place_new(str(tmp_path), name, b'neu')
    assert sorted(os.listdir(tmp_path)) == before                                                      # keine Teildatei, kein Platzhalter
    assert read(str(tmp_path / 'datei.pdf')) == b'alt' and outside.read_bytes() == b'fremd'
    assert receipt_files.place_new(str(tmp_path), 'frei.pdf', b'neu') == str(tmp_path / 'frei.pdf')
    assert read(str(tmp_path / 'frei.pdf')) == b'neu' and sorted(os.listdir(tmp_path)) == sorted(before + ['frei.pdf'])


def test_place_new_leaves_nothing_behind_when_the_last_step_fails(tmp_path, monkeypatch):
    from server import receipt_files

    def failing(src, dst, *args, **kwargs):
        raise OSError(errno.EIO, 'Eingabe-/Ausgabefehler (Test)', os.fspath(src))
    monkeypatch.setattr(os, 'replace', failing)
    with pytest.raises(OSError):
        receipt_files.place_new(str(tmp_path), 'frei.pdf', b'neu')
    assert os.listdir(tmp_path) == []


def test_same_content_answers_true_false_or_none_and_never_reads_through_a_link(tmp_path):
    from server import receipt_files
    (tmp_path / 'datei.pdf').write_bytes(b'Inhalt')
    (tmp_path / 'leer.pdf').write_bytes(b'')
    (tmp_path / 'ordner').mkdir()
    make_symlink(str(tmp_path / 'datei.pdf'), str(tmp_path / 'link.pdf'))
    make_symlink(str(tmp_path / 'gibtsnicht'), str(tmp_path / 'tot.pdf'))
    same = receipt_files.same_content
    assert same(str(tmp_path / 'datei.pdf'), b'Inhalt') is True and same(str(tmp_path / 'datei.pdf'), b'Inhalt!') is False
    assert same(str(tmp_path / 'datei.pdf'), b'') is False and same(str(tmp_path / 'leer.pdf'), b'') is True
    assert same(str(tmp_path / 'link.pdf'), b'Inhalt') is None                                          # auch bei gleichem Inhalt: ein Link zählt nicht
    assert same(str(tmp_path / 'tot.pdf'), b'x') is None and same(str(tmp_path / 'ordner'), b'x') is None
    assert same(str(tmp_path / 'fehlt.pdf'), b'x') is None


def test_same_content_reads_in_pieces_and_does_not_wait_for_a_pipe(tmp_path):
    from server import receipt_files
    big = b'0123456789abcdef' * (1024 * 1024 // 16 * 2 + 3)                                          # über zwei Stücke von 1 MiB
    (tmp_path / 'gross.bin').write_bytes(big)
    assert receipt_files.same_content(str(tmp_path / 'gross.bin'), big) is True
    assert receipt_files.same_content(str(tmp_path / 'gross.bin'), big[:-1] + b'x') is False
    if hasattr(os, 'mkfifo'):
        os.mkfifo(str(tmp_path / 'rohr'))
        assert receipt_files.same_content(str(tmp_path / 'rohr'), b'x') is None                         # kein Warten auf einen Schreiber


def test_safe_subfolder_creates_the_path_and_refuses_a_link_before_creating_anything_below(tmp_path):
    from server import receipt_files
    base = os.path.realpath(tmp_path)
    folder = receipt_files.safe_subfolder(base, '2026', 'Konten', 'BANK')
    assert folder == os.path.join(base, '2026', 'Konten', 'BANK') and os.path.isdir(folder)
    assert receipt_files.safe_subfolder(base, '2026', 'Konten', 'BANK') == folder                      # ein zweites Mal: nichts zu tun
    outside = tmp_path / 'fremd'
    outside.mkdir()
    make_symlink(str(outside), os.path.join(base, '2027'))
    for parts in (('2027',), ('2027', 'Konten'), ('2027', 'Konten', 'BANK')):
        with pytest.raises(receipt_files.UnsafeFolder):
            receipt_files.safe_subfolder(base, *parts)
    assert os.listdir(outside) == []
    (tmp_path / 'datei').write_bytes(b'x')
    with pytest.raises(OSError):                                                                        # eine Datei auf dem Weg ist kein Ordner
        receipt_files.safe_subfolder(base, 'datei', 'unten')
