# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine Sicherung anlegen (``backup.create_backup``): Was in der Liste steht, ist fertig – und was fehlt oder beschädigt ist, sagt die App.

* Eine beschädigte Datenbank wird gesichert, das Archiv heißt danach, und die Meldung nennt es: Zurückspielen lässt es sich nicht. „Bestand leeren“ löscht dann nichts.
* Das Archiv entsteht unter ``….part`` und bekommt seinen Namen erst, wenn es vollständig ist. Reste eines Abbruchs stehen in keiner Liste, die nächste Sicherung räumt sie weg.
* Fehlt eine Datei im Archiv (nicht lesbar, ein Link ins Leere, während der Sicherung gelöscht) oder nennt die Datenbank eine, die es nicht gibt, entsteht die Sicherung trotzdem, und
  die Meldung nennt die Datei. Eine einzelne Datei verhindert nie die ganze Sicherung, ein voller Datenträger schon.
* Was „ok“ heißt, lässt sich zurückspielen: Es gelten schon beim Sichern dieselben Grenzen.
* Ein Link auf einen Ordner wird verfolgt, mit und ohne 7-Zip.

Alle Namen und Inhalte sind erfundene Testwerte.
"""
import contextlib
import datetime
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import textwrap
import urllib.parse
import zipfile
from types import SimpleNamespace

import pytest

from server import backup as backup_mod, handlers
from server.pages_miscellaneous import PageMiscellaneous
from tests.backup_helpers import REAL_RUN, archive_names, damaged_db_bytes, make_archives, make_user_dir, sevenzip_add, write_db
from tests.shortcuts import backup_names

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = {'buch.db', 'Belege/beleg1.txt', 'notiz.txt'}


@pytest.fixture
def user_dir(tmp_path):
    return make_user_dir(tmp_path)


@pytest.fixture(params=['zip', '7z'])
def fmt(request, monkeypatch, tmp_path):
    return make_archives(request.param, monkeypatch, tmp_path).kind


@pytest.fixture
def zip_only(monkeypatch, tmp_path):
    return make_archives('zip', monkeypatch, tmp_path).kind


def create(user_dir, scope='all'):
    return backup_mod.create_backup(user_dir, os.path.join(user_dir, 'buch.db'), scope)


def put(user_dir, name, content=b'Inhalt'):
    path = os.path.join(user_dir, *name.split('/'))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as handle:
        handle.write(content)
    return path


def listed(user_dir):
    folder = os.path.join(user_dir, 'backup')
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


def add_path_tables(user_dir, *receipts, documents=()):
    """Die Tabellen, in denen die Datenbank der App ihre Dateien nennt."""
    with contextlib.closing(sqlite3.connect(os.path.join(user_dir, 'buch.db'))) as conn:
        conn.execute('CREATE TABLE Documents (Path TEXT)')
        conn.execute('CREATE TABLE Invoices (PDFPath TEXT, XMLPath TEXT)')
        conn.executemany('INSERT INTO Documents VALUES (?)', [(path,) for path in receipts])
        conn.executemany('INSERT INTO Invoices VALUES (?, NULL)', [(path,) for path in documents])
        conn.commit()


def link(target, path):
    try:
        os.symlink(target, path)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'das Dateisystem kann keine symbolischen Links anlegen ({exc})')


def by_page(user_dir, monkeypatch):
    """„Backup erstellen“ auf der Seite Daten: ``(Status der Weiterleitung, ihre Meldung oder None)``."""
    monkeypatch.setattr(handlers.userctx, 'user_data_dir', lambda: user_dir)
    status, location = handlers.handle_backup_create(SimpleNamespace(db_name=os.path.join(user_dir, 'buch.db')), {})
    assert status == 303 and location.startswith('/miscellaneous?')
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
    return query['backup'][0], query.get('msg', [None])[0]


# ── Vollständig ──────────────────────────────────────────────────────────────
def test_a_complete_backup_names_its_files_and_nothing_else(user_dir, fmt, monkeypatch):
    made = create(user_dir)
    assert (made.members, made.missing, made.refused) == (FILES, [], '')
    assert made.size == os.path.getsize(made.path) and listed(user_dir) == [os.path.basename(made.path)]
    assert create(user_dir, 'db').members == {'buch.db'}
    assert by_page(user_dir, monkeypatch) == ('ok', None)


def test_the_database_in_the_archive_is_the_snapshot_not_the_live_file(user_dir, fmt, tmp_path):
    """Die Live-Datenbank kommt nie roh hinein: Hier trägt sie im WAL eine Zeile, die nur der Schnappschuss kennt."""
    with contextlib.closing(sqlite3.connect(os.path.join(user_dir, 'buch.db'))) as conn:
        conn.execute('PRAGMA journal_mode = WAL')
        conn.execute("UPDATE T SET X = 'aus dem WAL'")
        conn.commit()
        made = create(user_dir)
    backup_mod._extract(made.path, str(tmp_path / 'aus'))
    with contextlib.closing(sqlite3.connect(str(tmp_path / 'aus' / 'buch.db'))) as conn:
        assert conn.execute('SELECT X FROM T').fetchall() == [('aus dem WAL',)]
    assert made.members == FILES


# ── Beschädigte Datenbank ────────────────────────────────────────────────────
def test_a_damaged_database_is_backed_up_and_the_archive_says_so(user_dir, fmt, tmp_path, monkeypatch):
    put(user_dir, 'buch.db', damaged_db_bytes(tmp_path, 'zerstoerte-seite'))
    made = create(user_dir)
    assert made.refused == backup_mod.DAMAGED and made.members == FILES
    assert re.fullmatch(r'[0-9]{8}_Backup_beschaedigt\.(zip|7zip)', os.path.basename(made.path))
    with pytest.raises(backup_mod.BackupRefused, match='beschädigt'):
        backup_mod.restore_backup(user_dir, os.path.basename(made.path))
    kind, message = by_page(user_dir, monkeypatch)
    assert kind == 'refused' and message == backup_mod.DAMAGED
    assert [name for name in listed(user_dir) if '_beschaedigt_2.' in name]              # die zweite bekommt wie immer eine Nummer
    assert backup_names(user_dir) == [] and len(backup_mod.downloadable_backups(user_dir)) == 2


def test_with_intact_a_damaged_database_is_refused_before_anything_is_packed(user_dir, fmt, tmp_path):
    put(user_dir, 'buch.db', damaged_db_bytes(tmp_path, 'zerstoerte-seite'))
    with pytest.raises(backup_mod.BackupRefused) as refused:
        backup_mod.create_backup(user_dir, os.path.join(user_dir, 'buch.db'), 'all', intact=True)
    assert str(refused.value) == backup_mod.DAMAGED and listed(user_dir) == []


def test_a_database_that_cannot_even_be_copied_is_backed_up_as_it_is(user_dir, fmt, tmp_path):
    """Zerstörter Kopf: SQLite liest die Datei gar nicht. Belege und Rechnungen kommen trotzdem mit, und die Datei selbst, wie sie ist."""
    broken = damaged_db_bytes(tmp_path, 'kopf-zerstoert')
    put(user_dir, 'buch.db', broken)
    made = create(user_dir)
    assert made.refused == backup_mod.DAMAGED and made.members == FILES
    backup_mod._extract(made.path, str(tmp_path / 'aus'))
    assert (tmp_path / 'aus' / 'buch.db').read_bytes() == broken


def test_another_failure_of_the_database_is_no_damage(user_dir, fmt, monkeypatch):
    """Kein Platz im Zwischenordner: Die Sicherung scheitert – sie nennt eine gesunde Datenbank nie beschädigt."""
    def full(*paths):
        raise sqlite3.OperationalError('database or disk is full (Test)')
    monkeypatch.setattr(backup_mod, '_database_state', full)
    with pytest.raises(sqlite3.OperationalError):
        create(user_dir)
    assert listed(user_dir) == []


# ── Was „ok“ heißt, lässt sich zurückspielen ─────────────────────────────────
def test_a_file_too_large_for_the_restore_stays_out_and_is_named(user_dir, fmt, monkeypatch, capsys):
    """Mit ihr lehnte das Zurückspielen das ganze Archiv ab."""
    put(user_dir, 'Belege/abbild.iso', b'x' * 60_000)
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_FILE_BYTES', 50_000)
    made = create(user_dir)
    assert made.members == FILES and made.missing == ['Belege/abbild.iso'] and 'zu groß' in capsys.readouterr().err
    backup_mod.restore_backup(user_dir, os.path.basename(made.path))


def test_too_many_files_for_the_restore_are_backed_up_with_a_hint(user_dir, fmt, monkeypatch):
    entries = len(FILES) + 1                                                             # drei Dateien und der Ordner Belege/
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_ENTRIES', entries)
    made = create(user_dir)
    assert made.refused == ''
    backup_mod.restore_backup(user_dir, os.path.basename(made.path))

    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_ENTRIES', entries - 1)
    made = create(user_dir)
    assert made.refused == backup_mod.TOO_MANY and made.members == FILES and 'beschaedigt' not in made.path
    with pytest.raises(backup_mod.BackupRefused):
        backup_mod.restore_backup(user_dir, os.path.basename(made.path))
    with pytest.raises(backup_mod.BackupRefused) as refused:
        backup_mod.create_backup(user_dir, os.path.join(user_dir, 'buch.db'), 'all', intact=True)
    assert str(refused.value) == backup_mod.TOO_MANY


# ── Fertig oder gar nicht ────────────────────────────────────────────────────
def test_the_archive_gets_its_name_last(user_dir, fmt, monkeypatch):
    seen = []
    flush = backup_mod._flush
    monkeypatch.setattr(backup_mod, '_flush', lambda path: (seen.append((path, listed(user_dir))), flush(path)))
    made = create(user_dir)
    assert seen == [(made.path + '.part', [os.path.basename(made.path) + '.part'])]
    assert listed(user_dir) == [os.path.basename(made.path)]


@pytest.mark.skipif(not hasattr(signal, 'SIGKILL'), reason='kein SIGKILL')
def test_a_killed_backup_is_in_no_list_and_the_next_one_clears_it_away(user_dir, fmt):
    """Wie ``docker stop`` nach der Frist oder ein Stromausfall: Der Prozess endet mitten in der Sicherung, ohne aufzuräumen."""
    script = textwrap.dedent(f'''
        import os, signal, sys
        sys.path.insert(0, {ROOT!r})
        from server import backup
        if {fmt!r} == 'zip':
            backup._find_sevenzip = lambda: None
        backup._flush = lambda path: os.kill(os.getpid(), signal.SIGKILL)
        backup.create_backup({user_dir!r}, os.path.join({user_dir!r}, 'buch.db'), 'all')
    ''')
    done = REAL_RUN([sys.executable, '-c', script], capture_output=True, timeout=60)
    assert done.returncode == -signal.SIGKILL, done.stderr.decode()
    (left,) = listed(user_dir)
    assert left.endswith('.part')
    assert backup_names(user_dir) == [] and backup_mod.downloadable_backups(user_dir) == []
    others = ['20250101_vor_2.0.0_buch.db.part', '20250101_Backup-eigene.zip.part', '20250101_Backup.txt.part']      # die Teildatei einer Umstellung und Fremdes gehören nicht dazu
    for name in others:
        put(user_dir, 'backup/' + name)
    os.makedirs(os.path.join(user_dir, 'backup', '20250102_Backup.zip.part'))
    for name in ('20250103_Backup_2.7zip.part.tmp', '20250103_Backup.7zip.tmp', '20250103_ersetzt_2_buch.db.part'):     # so heißt die Zwischendatei von 7-Zip
        put(user_dir, 'backup/' + name)
    made = create(user_dir)
    assert listed(user_dir) == sorted([os.path.basename(made.path), '20250102_Backup.zip.part', *others])


def test_a_failure_leaves_nothing_behind(user_dir, fmt, monkeypatch):
    def full(path):
        raise OSError('Datenträger voll (Test)')
    monkeypatch.setattr(backup_mod, '_flush', full)
    with pytest.raises(OSError, match='voll'):
        create(user_dir)
    assert listed(user_dir) == []


def test_a_backup_that_appears_meanwhile_is_not_overwritten(user_dir, fmt, monkeypatch):
    """Etwa eine von Hand hineinkopierte: Das Packen kann Minuten dauern."""
    flush = backup_mod._flush

    def and_copy(part):
        put(user_dir, 'backup/' + os.path.basename(part).removesuffix('.part'), b'von Hand')
        flush(part)
    monkeypatch.setattr(backup_mod, '_flush', and_copy)
    made = create(user_dir)
    first, second = sorted(listed(user_dir), key=len)
    assert os.path.basename(made.path) == second and '_2.' in second
    with open(os.path.join(user_dir, 'backup', first), 'rb') as handle:
        assert handle.read() == b'von Hand'


def test_a_link_with_the_name_of_the_partial_file_is_not_followed(user_dir, fmt, tmp_path):
    outside = tmp_path / 'fremd.txt'
    outside.write_bytes(b'fremd')
    os.makedirs(os.path.join(user_dir, 'backup'))
    for ext in ('zip', '7zip'):
        link(str(outside), os.path.join(user_dir, 'backup', f'{datetime.date.today():%Y%m%d}_Backup.{ext}.part'))
    made = create(user_dir)
    assert outside.read_bytes() == b'fremd' and os.path.isfile(made.path) and not os.path.islink(made.path)


def test_an_archive_without_the_database_is_no_backup(user_dir, fmt, monkeypatch):
    read = backup_mod.archive_members
    monkeypatch.setattr(backup_mod, 'archive_members', lambda archive: read(archive) - {'buch.db'})
    with pytest.raises(backup_mod.BackupRefused, match='Datenbank'):
        create(user_dir)
    assert listed(user_dir) == []


# ── Was fehlt ────────────────────────────────────────────────────────────────
def test_a_link_to_nowhere_is_named(user_dir, fmt, monkeypatch, capsys):
    """Etwa ``Belege/`` auf einem Laufwerk, das gerade nicht eingehängt ist. Den Grund nennt das Server-Log."""
    link(os.path.join(user_dir, 'gibt-es-nicht'), os.path.join(user_dir, 'Scans'))
    made = create(user_dir)
    assert made.members == FILES and made.missing == ['Scans']
    assert re.search(r"Nicht in der Sicherung .*: 'Scans' \(.*No such file", capsys.readouterr().err)
    kind, message = by_page(user_dir, monkeypatch)
    assert kind == 'incomplete' and message == 'In der Sicherung fehlt: „Scans“. ' + backup_mod.WHY_MISSING


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='Rechte gelten für root nicht')
def test_files_and_folders_without_permission_are_named_and_the_rest_is_saved(user_dir, fmt):
    put(user_dir, 'Belege/2024/a.txt')
    secret = put(user_dir, 'Belege/geheim.txt')
    os.chmod(secret, 0)
    os.chmod(os.path.join(user_dir, 'Belege', '2024'), 0)
    try:
        made = create(user_dir)
    finally:
        os.chmod(os.path.join(user_dir, 'Belege', '2024'), 0o700)
    assert made.members == FILES and made.missing == ['Belege/2024', 'Belege/geheim.txt']


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='Rechte gelten für root nicht')
def test_files_that_can_be_listed_but_not_looked_at_do_not_count_as_deleted(user_dir, fmt):
    add_path_tables(user_dir)
    put(user_dir, 'Belege/2024/a.txt')
    os.chmod(os.path.join(user_dir, 'Belege', '2024'), 0o400)
    try:
        made = create(user_dir)
    finally:
        os.chmod(os.path.join(user_dir, 'Belege', '2024'), 0o700)
    assert made.members == FILES and made.missing == ['Belege/2024/a.txt']


@pytest.fixture
def deleted_meanwhile(user_dir, monkeypatch):
    """Zwei Dateien verschwinden, nachdem die Sicherung nachgesehen hat, was da ist: ein Beleg der Datenbank und eine Datei, die niemand kennt."""
    add_path_tables(user_dir, 'Belege/2026/B1.pdf')
    put(user_dir, 'Belege/2026/B1.pdf')
    put(user_dir, 'pending.json')
    look = backup_mod._data_files

    def and_delete(folder):
        found = look(folder)
        for name in ('Belege/2026/B1.pdf', 'pending.json'):
            os.remove(os.path.join(user_dir, *name.split('/')))
        return found
    monkeypatch.setattr(backup_mod, '_data_files', and_delete)


def test_a_receipt_deleted_during_the_backup_is_named_but_no_file_nobody_knows(user_dir, fmt, deleted_meanwhile, capsys):
    """Die Datenbank im Archiv nennt den Beleg noch: Zurückgespielt stünde er ohne Datei da."""
    made = create(user_dir)
    assert made.members == FILES and made.missing == ['Belege/2026/B1.pdf']
    err = capsys.readouterr().err
    assert f"Nicht in der Sicherung {os.path.basename(made.path)}: 'Belege/2026/B1.pdf'" in err and "'pending.json'" not in err.partition('Nicht in der Sicherung')[2]


def test_a_file_that_comes_while_the_database_is_copied_is_saved(user_dir, fmt, monkeypatch):
    """Der Schnappschuss kann sie schon nennen."""
    snapshot = backup_mod._snapshot_db
    monkeypatch.setattr(backup_mod, '_snapshot_db', lambda *paths: (put(user_dir, 'Belege/neu.pdf'), snapshot(*paths))[1])
    made = create(user_dir)
    assert 'Belege/neu.pdf' in made.members and made.missing == []


@pytest.mark.parametrize('stored, name', [('Belege/2024/B1.pdf', 'Belege/2024/B1.pdf'), ('/anderswo/invoices/2024/R1.pdf', 'R1.pdf'), ('C:\\\\Daten\\\\Belege\\\\B1.pdf', 'B1.pdf')],
                         ids=['relativ', 'absolut', 'Windows'])
def test_a_file_the_database_names_but_nobody_has_is_named(user_dir, fmt, stored, name, capsys):
    """Etwa ``Belege/`` auf einem Laufwerk, das nicht eingehängt ist: Der Ordner ist dann leer, und alles sähe gut aus."""
    add_path_tables(user_dir, stored)
    made = create(user_dir)
    assert made.members == FILES and made.missing == [name]
    assert f"{name!r} (steht in der Datenbank, die Datei gibt es nicht)" in capsys.readouterr().err
    assert create(user_dir, 'db').missing == []


def test_a_file_the_database_knows_at_a_former_place_is_not_missing(user_dir, fmt):
    """Nach einem Umzug des Datenordners stehen die Dokumente der Rechnungen noch mit dem alten Pfad da; die App findet sie im selben Jahr unter demselben Namen."""
    add_path_tables(user_dir, 'Belege/beleg1.txt', 'Belege\\beleg1.txt', '', '  ', 'kaputt\0.pdf', os.path.join(user_dir, 'Belege', 'beleg1.txt'),
                    documents=['/frueher/invoices/2026/R1 Kunde.pdf', 'C:\\Daten\\invoices\\2026\\R2 Kunde.pdf'])
    for name in ('R1 Kunde.pdf', 'R2 Kunde.pdf'):
        put(user_dir, 'invoices/2026/' + name)
    assert create(user_dir).missing == []


def test_a_document_of_the_same_name_in_another_year_does_not_stand_in(user_dir, fmt):
    add_path_tables(user_dir, documents=['/frueher/invoices/2025/R1 Kunde.pdf', os.path.join(user_dir, 'quotes', '2025', 'A1 Kunde.pdf')])
    for name in ('invoices/2026/R1 Kunde.pdf', 'quotes/2026/A1 Kunde.pdf'):
        put(user_dir, name)
    assert create(user_dir).missing == ['A1 Kunde.pdf', 'R1 Kunde.pdf']


def test_a_file_that_exists_only_outside_the_data_folder_is_named(user_dir, fmt, tmp_path, capsys):
    """Etwa am früheren Ort nach einem Umzug: Im Archiv steht sie nicht."""
    for name in ('beleg.pdf', 'R1 Kunde.pdf'):
        (tmp_path / name).write_bytes(b'x')
    add_path_tables(user_dir, str(tmp_path / 'beleg.pdf'), documents=[str(tmp_path / 'R1 Kunde.pdf')])
    assert create(user_dir).missing == ['R1 Kunde.pdf', 'beleg.pdf']
    assert "'beleg.pdf' (steht in der Datenbank, liegt aber nicht im Datenordner)" in capsys.readouterr().err


def test_a_file_is_named_once(user_dir, fmt, tmp_path):
    """Der Durchlauf sieht einen Link ins Leere, und die Datenbank nennt ihn mit vollem Pfad."""
    link(str(tmp_path / 'weg.pdf'), os.path.join(user_dir, 'Belege', 'link.pdf'))
    add_path_tables(user_dir, 'Belege/link.pdf', os.path.join(user_dir, 'Belege', 'link.pdf'))
    assert create(user_dir).missing == ['Belege/link.pdf']


@pytest.mark.parametrize('found', [True, False], ids=['ohne-Unterschied', 'mit-Unterschied'])
def test_another_spelling_counts_where_the_file_system_opens_it(user_dir, fmt, monkeypatch, found):
    """macOS und SMB trennen „SCAN“ und „scan“ nicht, auch nicht die beiden Formen eines Umlauts; anderswo öffnet die App den Beleg so nicht."""
    put(user_dir, 'Belege/pru\u0308fung scan.pdf')
    add_path_tables(user_dir, 'Belege/Pr\u00fcfung SCAN.pdf')
    exists = os.path.exists
    monkeypatch.setattr(os.path, 'exists', lambda path: found if str(path).endswith('SCAN.pdf') else exists(path))
    assert create(user_dir).missing == ([] if found else ['Belege/Pr\u00fcfung SCAN.pdf'])


@pytest.mark.parametrize('scope', ['db', 'all'])
def test_a_database_the_restore_finds_too_large_is_backed_up_and_named(user_dir, fmt, monkeypatch, scope):
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_FILE_BYTES', os.path.getsize(os.path.join(user_dir, 'buch.db')) - 1)
    made = create(user_dir, scope)
    assert made.refused == backup_mod.DATABASE_TOO_LARGE and 'buch.db' in made.members and made.missing == []
    with pytest.raises(backup_mod.BackupRefused, match='größer als'):
        backup_mod.restore_backup(user_dir, os.path.basename(made.path))
    with pytest.raises(backup_mod.BackupRefused, match='Die Datenbank ist größer als 2 GB'):
        backup_mod.create_backup(user_dir, os.path.join(user_dir, 'buch.db'), scope, intact=True)


def test_a_receipt_with_the_same_name_in_another_year_does_not_stand_in(user_dir, fmt):
    """Einen Beleg öffnet die App nur an seinem Pfad."""
    add_path_tables(user_dir, 'Belege/2024/scan.pdf', 'Belege/2025/scan.pdf')
    put(user_dir, 'Belege/2025/scan.pdf')
    assert create(user_dir).missing == ['Belege/2024/scan.pdf']


def test_a_missing_former_version_is_named(user_dir, fmt):
    add_path_tables(user_dir)
    with contextlib.closing(sqlite3.connect(os.path.join(user_dir, 'buch.db'))) as conn:
        conn.execute('CREATE TABLE InvoiceDocumentVersions (RelPath TEXT)')
        conn.executemany('INSERT INTO InvoiceDocumentVersions VALUES (?)', [('2026/Fassungen/1/R1.pdf',), ('2026/Fassungen/1/R2.pdf',)])
        conn.commit()
    put(user_dir, 'invoices/2026/Fassungen/1/R1.pdf')
    assert create(user_dir).missing == ['invoices/2026/Fassungen/1/R2.pdf']


def test_the_message_names_the_first_three_and_counts_the_rest(user_dir):
    def text(*missing):
        return backup_mod.problem_text(backup_mod.Created('x', 1, set(), list(missing), ''))
    assert text() == ''
    assert text('a') == 'In der Sicherung fehlt: „a“. ' + backup_mod.WHY_MISSING
    assert text('a', 'b', 'c').startswith('In der Sicherung fehlen: „a“, „b“, „c“. ')
    assert text('a', 'b', 'c', 'd').startswith('In der Sicherung fehlen 4 Dateien oder Ordner, darunter: „a“, „b“, „c“. ')
    long = 'Belege/' + 'x' * 200 + '.pdf'
    assert len(text(long)) < len(backup_mod.WHY_MISSING) + 120 and '…' in text(long)
    assert text('M\udcfcller.pdf').startswith('In der Sicherung fehlt: „M?ller.pdf“')               # ein Name aus anderen Bytes: Die Adresse muss sich schreiben lassen


# ── Ohne 7-Zip: Eine einzelne Datei hält nichts auf ──────────────────────────
def test_a_file_from_before_1980_is_saved(user_dir, zip_only):
    path = put(user_dir, 'Belege/alt.pdf')
    os.utime(path, (86400, 86400))
    made = create(user_dir)
    assert 'Belege/alt.pdf' in made.members and made.missing == []


def test_a_name_that_is_not_utf8(user_dir, fmt, tmp_path):
    """7-Zip bringt ihn Byte für Byte zurück; ein zip kann ihn nicht tragen, dann nennt ihn die Meldung."""
    try:
        for name in (b'M\xfcller.pdf', b'B\xfcro/a.pdf'):
            os.makedirs(os.path.dirname(os.path.join(os.fsencode(user_dir), name)), exist_ok=True)
            with open(os.path.join(os.fsencode(user_dir), name), 'wb') as handle:
                handle.write(b'x')
    except OSError as exc:
        pytest.skip(f'das Dateisystem nimmt den Namen nicht an ({exc})')
    made, names = create(user_dir), ['B\udcfcro/a.pdf', 'M\udcfcller.pdf']
    if fmt == 'zip':
        assert made.members == FILES and made.missing == names
        return
    assert made.members == FILES | set(names) and made.missing == []
    backup_mod._extract(made.path, str(tmp_path / 'aus'))
    assert all(os.path.isfile(tmp_path / 'aus' / name) for name in names)


class ReadFault:
    """``open`` für ``server/backup.py``: Die genannte Datei liefert ein Stück und scheitert dann (ein defekter Sektor)."""

    def __init__(self, name):
        self.name = name

    def __call__(self, path, mode='r', *args, **kwargs):
        handle = open(path, mode, *args, **kwargs)
        if mode != 'rb' or os.path.basename(path) != self.name:
            return handle
        first = [handle.read(4)]

        def read(_size=-1):
            if first:
                return first.pop()
            raise OSError(5, 'Input/output error (Test)')
        return _Faulty(handle, read)


class _Faulty:
    def __init__(self, handle, read):
        self.handle, self.read = handle, read

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.handle.close()


def test_a_file_that_breaks_off_while_reading_is_not_in_the_archive_at_all(user_dir, zip_only, monkeypatch, tmp_path):
    """Nie die Hälfte: Zurückgespielt ersetzte sie sonst eine ganze Datei."""
    put(user_dir, 'Belege/defekt.pdf', b'0123456789')
    put(user_dir, 'Belege/zuletzt.pdf', b'ganz')
    monkeypatch.setattr(backup_mod, 'open', ReadFault('defekt.pdf'), raising=False)
    made = create(user_dir)
    assert made.members == FILES | {'Belege/zuletzt.pdf'} and made.missing == ['Belege/defekt.pdf']
    with zipfile.ZipFile(made.path) as archive:
        assert archive.testzip() is None and archive.read('Belege/zuletzt.pdf') == b'ganz'
    backup_mod._extract(made.path, str(tmp_path / 'aus'))
    assert not (tmp_path / 'aus' / 'Belege' / 'defekt.pdf').exists()


def test_a_file_that_vanishes_right_after_it_was_opened(user_dir, zip_only, monkeypatch):
    look = zipfile.ZipInfo.from_file

    def gone(path, *args, **kwargs):
        if os.path.basename(path) == 'notiz.txt':
            os.remove(path)
        return look(path, *args, **kwargs)
    monkeypatch.setattr(zipfile.ZipInfo, 'from_file', gone)
    assert create(user_dir).members == FILES - {'notiz.txt'}


def test_a_full_disk_still_stops_the_whole_backup(user_dir, zip_only, monkeypatch):
    real = zipfile._ZipWriteFile.write

    def full(self, data):
        if self._zinfo.filename == 'notiz.txt':
            raise OSError(28, 'No space left on device (Test)')
        return real(self, data)
    monkeypatch.setattr(zipfile._ZipWriteFile, 'write', full)
    with pytest.raises(OSError, match='No space'):
        create(user_dir)
    assert listed(user_dir) == []


# ── Links auf Ordner ─────────────────────────────────────────────────────────
def test_a_linked_folder_is_saved_with_its_content(user_dir, fmt, tmp_path):
    """``Belege/`` auf einem anderen Laufwerk (``DEPLOYMENT.md``)."""
    shutil.move(os.path.join(user_dir, 'Belege'), str(tmp_path / 'nas'))
    link(str(tmp_path / 'nas'), os.path.join(user_dir, 'Belege'))
    made = create(user_dir)
    assert made.members == FILES and made.missing == []


def test_a_link_in_a_circle_or_to_the_backups_is_named(user_dir, fmt):
    put(user_dir, 'backup/20250101_Backup.zip')
    link(os.path.join(user_dir, 'Belege'), os.path.join(user_dir, 'Belege', 'kreis'))
    link(user_dir, os.path.join(user_dir, 'alles'))
    link(os.path.join(user_dir, 'backup'), os.path.join(user_dir, 'Sicherungen'))
    made = create(user_dir)
    assert made.members == FILES and made.missing == ['Belege/kreis', 'Sicherungen', 'alles']


def test_two_links_to_the_same_folder_are_no_circle(user_dir, fmt, tmp_path):
    (tmp_path / 'nas').mkdir()
    (tmp_path / 'nas' / 'a.pdf').write_bytes(b'x')
    for name in ('eins', 'zwei'):
        link(str(tmp_path / 'nas'), os.path.join(user_dir, name))
    made = create(user_dir)
    assert made.members == FILES | {'eins/a.pdf', 'zwei/a.pdf'} and made.missing == []


# ── 7-Zip ────────────────────────────────────────────────────────────────────
@pytest.fixture
def sevenzip_calls(monkeypatch, tmp_path):
    make_archives('7z', monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(backup_mod.subprocess, 'run', lambda command, **kwargs: (calls.append((command[1:], kwargs)), REAL_RUN(command, **kwargs))[1])
    monkeypatch.setattr(backup_mod, 'SEVENZIP_BYTES_PER_SECOND', 1)
    return calls


def test_sevenzip_packs_once_and_gets_time_for_the_amount(user_dir, sevenzip_calls, tmp_path):
    """Ein Aufruf: Ein zweiter schriebe das Archiv neu, und alle Belege stünden kurz zweimal auf der Platte."""
    put(user_dir, 'Belege/gross.pdf', b'x' * 5000)
    made = create(user_dir)
    (pack,), limits = [call for call in sevenzip_calls if call[0][0] == 'a'], {call[0][0]: call[1]['timeout'] for call in sevenzip_calls}
    assert '-t7z' in pack[0] and '-spd' in pack[0] and limits['a'] > backup_mod.SEVENZIP_SECONDS + 5000 and limits['l'] == backup_mod.SEVENZIP_SECONDS
    backup_mod._extract(made.path, str(tmp_path / 'aus'))
    assert next(call for call in sevenzip_calls if call[0][0] == 'x')[1]['timeout'] > backup_mod.SEVENZIP_SECONDS + 5000
    assert all(kwargs['stdin'] == subprocess.DEVNULL for _, kwargs in sevenzip_calls)


@pytest.mark.skipif(os.name == 'nt', reason='diese Namen gibt es unter Windows nicht')
def test_every_name_the_disk_allows_comes_back(user_dir, fmt, tmp_path):
    """Auch ``*``: Als Platzhalter gelesen holte er die Live-Datenbank und die alten Sicherungen mit herein."""
    put(user_dir, 'backup/20250101_Backup.zip')
    names = ['*', 'Größe 😀.txt', 'Belege/😀/𠮷.pdf', '--', '.oben', ' vorn und hinten ', '"in Anführung".pdf', '@liste.txt', '-x.pdf', 'Belege/stern*frage?.pdf', 'Belege/[eckig].pdf', 'Belege/Größe & Maß.pdf', 'Belege/a\\b.pdf',
             'Belege/2026/B\u2028zeile.pdf', 'Belege/tab\tname.pdf', 'Belege/.versteckt', 'Belege/punkt.', 'R: oben.pdf', 'Belege/tests/a.pdf', 'Belege/buch.db']
    for name in names:
        put(user_dir, name, name.encode())
    made = create(user_dir)
    assert made.members == FILES | set(names) and made.missing == []
    backup_mod._extract(made.path, str(tmp_path / 'aus'))
    assert [open(tmp_path / 'aus' / name, 'rb').read().decode() for name in names] == names


@pytest.mark.skipif(os.name == 'nt', reason='diese Namen gibt es unter Windows nicht')
def test_a_name_the_restore_refuses_stays_out_and_is_named(user_dir, fmt):
    """Mit einem solchen Eintrag nähme das Zurückspielen nichts aus dem Archiv an."""
    bad = ['Belege/zeile\num.pdf', 'Belege/zeile\rum.pdf', '\\oben.pdf', 'C:\\oben.pdf', 'Belege/a\\..\\b.pdf', 'Ordner\num', 'Belege/Ordner\rum']
    for name in bad:
        put(user_dir, name + '/a.pdf' if 'Ordner' in name else name)
    made = create(user_dir)
    assert made.members == FILES and made.missing == sorted(bad)
    backup_mod.restore_backup(user_dir, os.path.basename(made.path))


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='keine Pipes')
def test_a_pipe_does_not_stop_the_backup(user_dir, fmt):
    os.mkfifo(os.path.join(user_dir, 'Belege', 'pipe'))
    made = create(user_dir)
    assert made.members == FILES and made.missing == ['Belege/pipe']


def test_where_sevenzip_fails_the_backup_is_made_without_it(user_dir, monkeypatch, tmp_path, capsys):
    """Etwa ein Lesefehler mitten in einer Datei (ein defekter Sektor): 7-Zip gibt dann das ganze Archiv auf. Gerade dann soll es eine Sicherung geben."""
    make_archives('7z', monkeypatch, tmp_path)

    def failing(command, **kwargs):
        if command[1] != 'a':
            return REAL_RUN(command, **kwargs)
        put(user_dir, 'backup/' + next(os.path.basename(part) for part in command if part.endswith('.part')), b'halb')
        return SimpleNamespace(returncode=2, stdout=b'', stderr=b'ERROR: Input/output error (Test) Belege/defekt.pdf')
    monkeypatch.setattr(backup_mod.subprocess, 'run', failing)
    monkeypatch.setattr(backup_mod, 'open', ReadFault('beleg1.txt'), raising=False)
    made = create(user_dir)
    assert made.path.endswith('_Backup.zip') and made.missing == ['Belege/beleg1.txt'] and listed(user_dir) == [os.path.basename(made.path)]
    assert 'Input/output error (Test) Belege/defekt.pdf' in capsys.readouterr().err


def test_a_sevenzip_that_hangs_ends_the_backup(user_dir, monkeypatch, tmp_path):
    """Die Zeit ist um: kein zweiter Anlauf."""
    make_archives('7z', monkeypatch, tmp_path)

    def hanging(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs['timeout'])
    monkeypatch.setattr(backup_mod.subprocess, 'run', hanging)
    with pytest.raises(subprocess.TimeoutExpired):
        create(user_dir)
    assert listed(user_dir) == []


def test_empty_folders_and_their_rights_come_back(user_dir, monkeypatch, tmp_path):
    make_archives('7z', monkeypatch, tmp_path)
    os.makedirs(os.path.join(user_dir, 'Belege', 'leer'))
    os.makedirs(os.path.join(user_dir, 'quotes'))
    os.chmod(os.path.join(user_dir, 'Belege'), 0o700)
    backup_mod._extract(create(user_dir).path, str(tmp_path / 'aus'))
    assert (tmp_path / 'aus' / 'Belege' / 'leer').is_dir() and (tmp_path / 'aus' / 'quotes').is_dir()
    if os.name != 'nt':
        assert (tmp_path / 'aus' / 'Belege').stat().st_mode & 0o777 == 0o700


def test_a_warning_of_sevenzip_is_in_the_log(user_dir, monkeypatch, tmp_path, capsys, deleted_meanwhile):
    make_archives('7z', monkeypatch, tmp_path)
    create(user_dir)
    assert re.search(r'7-Zip-Warnung beim Sichern: .*B1\.pdf', capsys.readouterr().err, re.S)


# ── Reihenfolge und Seite ────────────────────────────────────────────────────
def test_the_newest_backup_comes_first_whatever_its_name(user_dir):
    for age, name in enumerate(('20261225_Backup.zip', '20261225_Backup_11.zip', '20261225_Backup_9.zip')):          # die erste des Tages war gelöscht und kam neu
        path = put(user_dir, 'backup/' + name)
        os.utime(path, (1_800_000_000 - age * 60,) * 2)
    assert backup_names(user_dir) == ['20261225_Backup.zip', '20261225_Backup_11.zip', '20261225_Backup_9.zip']


def test_the_choice_for_the_restore_shows_date_and_size(tmp_db, monkeypatch):
    folder = os.path.dirname(os.path.abspath(tmp_db.db_name))
    path = put(folder, 'backup/20261225_Backup.zip', b'x' * 5000)
    when = datetime.datetime(2026, 12, 25, 14, 30).timestamp()
    os.utime(path, (when, when))
    monkeypatch.setattr(handlers.userctx, 'user_data_dir', lambda: folder)
    put(folder, 'backup/20261226_Backup_beschaedigt.zip')
    page = PageMiscellaneous(tmp_db)
    options = re.search(r'<select name="archive">(.*?)</select>', page, re.S).group(1)
    assert options == '<option value="20261225_Backup.zip">20261225_Backup.zip (25.12.2026 14:30, 5 KB)</option>'
    assert '<td>20261226_Backup_beschaedigt.zip</td><td>Sicherung, Datenbank beschädigt</td>' in page and '<td>20261225_Backup.zip</td><td>Sicherung</td>' in page


NODE = shutil.which('node')


@pytest.mark.skipif(not NODE, reason='node fehlt')
@pytest.mark.parametrize('query, message, expected', [
    ('backup=ok&file=A.zip&size=2048', '', ['Backup erstellt: A.zip (2 KB)', 'success', False]),
    ('backup=incomplete&file=A.zip&size=2048&msg=x', 'In der Sicherung fehlt: „a“.', ['Backup erstellt: A.zip (2 KB). In der Sicherung fehlt: „a“.', 'warn', True]),
    ('backup=refused&file=A.zip&size=2048&msg=x', 'Die Datenbank ist beschädigt.', ['Backup erstellt: A.zip (2 KB). Die Datenbank ist beschädigt.', 'error', True]),
    ('backup=error&msg=x', 'Grund', ['Backup fehlgeschlagen: Grund', 'error', False])])
def test_the_page_shows_the_result(tmp_db, monkeypatch, query, message, expected):
    monkeypatch.setattr(handlers.userctx, 'user_data_dir', lambda: os.path.dirname(os.path.abspath(tmp_db.db_name)))
    script = next(block for block in re.findall(r'<script>(.*?)</script>', PageMiscellaneous(tmp_db), re.S) if "p.get('backup')" in block)
    stub = (f'const miscMsg = {json.dumps(message)}; const window = {{location: {{search: {json.dumps("?" + query)}}}}};'
            'const document = {addEventListener: (name, run) => run()}; const appMsg = (text, type, stay) => console.log(JSON.stringify([text, type, !!stay]));')
    done = REAL_RUN([NODE, '-e', stub + script], capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr.decode()
    assert json.loads(done.stdout) == expected
