# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Wiederherstellen: Grenzen beim Entpacken (``server/backup.py``).

Anzahl der Einträge, größte Einzeldatei und freier Platz werden vor dem ersten entpackten Byte geprüft – aus der Liste von 7-Zip bzw. dem
Zentralverzeichnis des zip – und die ersten beiden noch einmal am entpackten Baum (``_check_staging``). Wird abgelehnt, ist das
Datenverzeichnis byteweise unverändert und kein Zwischenordner (``restore_*``) bleibt liegen. Die Grenzen sind Modulkonstanten, die bei
jedem Aufruf gelesen werden: Die Tests verkleinern sie.

Alle Namen und Inhalte sind erfundene Testwerte.
"""
import os
import shutil
from types import SimpleNamespace

import pytest

from server import backup as backup_mod
from tests.backup_helpers import (
    REAL_RUN, archive_path, db_bytes, leftovers, make_archives, make_user_dir, require_sevenzip, sevenzip_add, snapshot)
from tests.test_backup_restore_hardening import entry, fake_sevenzip, listing

KINDS = pytest.mark.parametrize('kind', ['zip', '7z'])


@pytest.fixture
def user_dir(tmp_path):
    return make_user_dir(tmp_path)


def usage(free):
    return SimpleNamespace(total=10 ** 15, used=0, free=free)


def never_extracting(patcher):
    """Entpackt wird nie: weder ``zipfile`` noch 7-Zip dürfen es tun. Liefert die Aufrufe von 7-Zip (``patcher``: ein ``MonkeyPatch``)."""
    calls = []

    def forbidden(self, *args, **kwargs):
        raise AssertionError('es wurde entpackt (zip)')
    patcher.setattr(backup_mod.zipfile.ZipFile, 'extractall', forbidden)

    def run(command, *args, **kwargs):
        calls.append(list(command))
        if len(command) > 1 and command[1] == 'x':
            raise AssertionError(f'es wurde entpackt: {command}')
        return REAL_RUN(command, *args, **kwargs)
    patcher.setattr(backup_mod.subprocess, 'run', run)
    return calls


def refused(user_dir, name, expected):
    before = snapshot(user_dir)
    with pytest.raises(backup_mod.BackupRefused) as raised:
        backup_mod.restore_backup(user_dir, name)
    assert str(raised.value) == expected
    assert snapshot(user_dir) == before, 'das Datenverzeichnis wurde verändert'
    assert leftovers(user_dir) == [], 'ein Zwischenordner blieb liegen'
    assert os.path.isfile(archive_path(user_dir, name))


# ── Anzahl ───────────────────────────────────────────────────────────────────
@KINDS
def test_too_many_entries_are_refused_before_extracting(user_dir, tmp_path, monkeypatch, kind):
    fmt = make_archives(kind, monkeypatch, tmp_path)
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_ENTRIES', 5)
    files = {'buch.db': db_bytes(tmp_path), **{f'Belege/b{number}.txt': f'Beleg {number}' for number in range(5)}}   # sechs Dateien
    name = fmt.build(user_dir, files)
    calls = never_extracting(monkeypatch)
    refused(user_dir, name, backup_mod.RESTORE_TOO_MANY)
    assert 'mehr als 200 000 Einträge' in backup_mod.RESTORE_TOO_MANY and 'nichts geändert' in backup_mod.RESTORE_TOO_MANY
    if kind == '7z':
        assert [command[1] for command in calls] == ['l'], calls                      # nur aufgelistet


@KINDS
def test_exactly_the_limit_still_restores(user_dir, tmp_path, monkeypatch, kind):
    fmt = make_archives(kind, monkeypatch, tmp_path)
    files = {'buch.db': db_bytes(tmp_path, value='aus Sicherung'), 'a.txt': 'a', 'b.txt': 'b', 'c.txt': 'c', 'd.txt': 'd'}   # fünf Einträge
    name = fmt.build(user_dir, files)
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_ENTRIES', len(files))
    backup_mod.restore_backup(user_dir, name)
    with open(os.path.join(user_dir, 'd.txt'), encoding='utf-8') as handle:
        assert handle.read() == 'd'
    assert leftovers(user_dir) == []


# ── Größe einer Datei ────────────────────────────────────────────────────────
@KINDS
def test_a_file_over_the_limit_is_refused(user_dir, tmp_path, monkeypatch, kind):
    fmt = make_archives(kind, monkeypatch, tmp_path)
    database = db_bytes(tmp_path)
    limit = len(database) + 10
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_FILE_BYTES', limit)
    name = fmt.build(user_dir, {'buch.db': database, 'Belege/zu_gross.bin': b'x' * (limit + 1)})
    never_extracting(monkeypatch)
    refused(user_dir, name, backup_mod.RESTORE_FILE_TOO_LARGE)
    assert 'größer als 2 GB' in backup_mod.RESTORE_FILE_TOO_LARGE


@KINDS
def test_a_file_exactly_at_the_limit_is_allowed(user_dir, tmp_path, monkeypatch, kind):
    fmt = make_archives(kind, monkeypatch, tmp_path)
    database = db_bytes(tmp_path)
    content = b'y' * (len(database) + 10)
    name = fmt.build(user_dir, {'buch.db': database, 'Belege/genau.bin': content})
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_FILE_BYTES', len(content))
    backup_mod.restore_backup(user_dir, name)
    with open(os.path.join(user_dir, 'Belege', 'genau.bin'), 'rb') as handle:
        assert handle.read() == content


# ── freier Platz ─────────────────────────────────────────────────────────────
@KINDS
def test_not_enough_free_space_is_refused(user_dir, tmp_path, monkeypatch, kind):
    fmt = make_archives(kind, monkeypatch, tmp_path)
    database = db_bytes(tmp_path)
    name = fmt.build(user_dir, {'buch.db': database, 'Belege/a.txt': b'a' * 700})
    total = len(database) + 700
    monkeypatch.setattr(backup_mod, 'RESTORE_SPACE_MARGIN', 1000)
    with monkeypatch.context() as patched:
        patched.setattr(backup_mod.shutil, 'disk_usage', lambda folder: usage(total + 999))        # ein Byte zu wenig
        never_extracting(patched)
        refused(user_dir, name, backup_mod.RESTORE_NO_SPACE)
    with monkeypatch.context() as patched:
        patched.setattr(backup_mod.shutil, 'disk_usage', lambda folder: usage(total + 1000))       # genau genug
        backup_mod.restore_backup(user_dir, name)
    assert os.path.isfile(os.path.join(user_dir, 'Belege', 'a.txt'))


def test_the_free_space_is_measured_where_the_archive_is_unpacked(user_dir, tmp_path, monkeypatch):
    fmt = make_archives('zip', monkeypatch, tmp_path)
    name = fmt.build(user_dir, {'buch.db': db_bytes(tmp_path)})
    measured = []
    real = shutil.disk_usage
    monkeypatch.setattr(backup_mod.shutil, 'disk_usage', lambda folder: measured.append(folder) or real(folder))
    backup_mod.restore_backup(user_dir, name)
    assert len(measured) == 1 and os.path.dirname(measured[0]) == os.path.join(user_dir, 'backup')      # backup/restore_…


def test_the_check_names_the_three_limits_in_a_fixed_order(monkeypatch, tmp_path):
    """Anzahl vor Größe vor Platz: Wer mehrere Grenzen reißt, bekommt immer denselben Satz."""
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_ENTRIES', 1)
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_FILE_BYTES', 1)
    monkeypatch.setattr(backup_mod, 'RESTORE_SPACE_MARGIN', 0)
    monkeypatch.setattr(backup_mod.shutil, 'disk_usage', lambda folder: usage(0))
    for count, total, largest, expected in ((2, 5, 5, backup_mod.RESTORE_TOO_MANY), (1, 5, 5, backup_mod.RESTORE_FILE_TOO_LARGE),
                                            (1, 1, 1, backup_mod.RESTORE_NO_SPACE)):
        with pytest.raises(backup_mod.BackupRefused) as raised:
            backup_mod._check_extract_size(count, total, largest, str(tmp_path))
        assert str(raised.value) == expected


# ── ein gewöhnliches Backup ──────────────────────────────────────────────────
@KINDS
def test_an_ordinary_backup_still_restores(user_dir, monkeypatch, kind):
    if kind == 'zip':
        monkeypatch.setattr(backup_mod, '_find_sevenzip', lambda: None)
    else:
        require_sevenzip()
    archive, size = backup_mod.create_backup(user_dir, os.path.join(user_dir, 'buch.db'), 'all')[:2]
    assert archive.endswith('.zip' if kind == 'zip' else '.7zip') and size > 0
    with open(os.path.join(user_dir, 'notiz.txt'), 'w', encoding='utf-8') as handle:
        handle.write('später geändert')
    os.remove(os.path.join(user_dir, 'Belege', 'beleg1.txt'))
    backup_mod.restore_backup(user_dir, os.path.basename(archive))
    with open(os.path.join(user_dir, 'notiz.txt'), encoding='utf-8') as handle:
        assert handle.read() == 'Notiz Version 1'
    with open(os.path.join(user_dir, 'Belege', 'beleg1.txt'), encoding='utf-8') as handle:
        assert handle.read() == 'Beleginhalt'
    assert leftovers(user_dir) == []


# ── die Liste von 7-Zip ──────────────────────────────────────────────────────
def test_7z_listing_sizes_are_read(tmp_path):
    sevenzip = require_sevenzip()
    source = tmp_path / 'quelle'
    (source / 'ordner').mkdir(parents=True)
    (source / 'ordner' / 'klein.txt').write_bytes(b'k' * 10)
    (source / 'gross.bin').write_bytes(b'g' * 4321)
    (source / 'leer.txt').write_bytes(b'')
    archive = tmp_path / 'probe.7z'
    sevenzip_add(sevenzip, archive, source, '-t7z')
    assert backup_mod._check_7z_listing(sevenzip, str(archive)) == (4, 10 + 4321, 4321)       # ein Ordner, drei Dateien


def test_the_listing_adds_up_every_size_and_counts_every_path(monkeypatch):
    fake_sevenzip(monkeypatch, listing(entry('a.txt'), entry('b.txt'), 'Path = leer\nSize = 0\nAttributes = D drwxr-xr-x'))
    assert backup_mod._check_7z_listing('/fake/7z', '/irgendwo/archiv.7zip') == (3, 10, 5)


@pytest.mark.parametrize('size', ['abc', '-5', '1.5', '١٢٣', '5 KB', '9' * 21, '+5', '1e3', '0x10'])
def test_a_size_that_is_not_a_number_of_ascii_digits_is_no_readable_archive(monkeypatch, size):
    fake_sevenzip(monkeypatch, listing(entry('a.txt'), f'Path = b.txt\nSize = {size}\nAttributes = A -rw-r--r--'))
    with pytest.raises(backup_mod.BackupRefused, match='kein lesbares 7-Zip-Archiv'):
        backup_mod._check_7z_listing('/fake/7z', '/irgendwo/archiv.7zip')


def test_a_listing_without_any_size_counts_as_empty(monkeypatch):
    fake_sevenzip(monkeypatch, listing('Path = leer\nCRC =\nMethod =\nBlock ='))
    assert backup_mod._check_7z_listing('/fake/7z', '/irgendwo/archiv.7zip') == (1, 0, 0)


# ── der entpackte Baum ───────────────────────────────────────────────────────
def staging_with(tmp_path, files):
    staging = tmp_path / 'entpackt'
    staging.mkdir()
    (staging / 'buch.db').write_bytes(db_bytes(tmp_path))
    for relative, content in files.items():
        target = staging / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return str(staging)


def test_the_unpacked_tree_is_checked_again_for_the_number_of_entries(user_dir, tmp_path, monkeypatch):
    staging = staging_with(tmp_path, {f'Belege/b{number}.txt': b'x' for number in range(6)})       # Datenbank, Ordner, sechs Dateien
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_ENTRIES', 7)
    with pytest.raises(backup_mod.BackupRefused) as raised:
        backup_mod._check_staging(staging, user_dir, False)
    assert str(raised.value) == backup_mod.RESTORE_TOO_MANY
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_ENTRIES', 8)
    backup_mod._check_staging(staging, user_dir, False)


def test_the_unpacked_tree_is_checked_again_for_the_size_of_a_file_but_not_for_the_free_space(user_dir, tmp_path, monkeypatch):
    limit = len(db_bytes(tmp_path)) + 10
    staging = staging_with(tmp_path, {'Belege/gross.bin': b'x' * (limit + 1)})
    monkeypatch.setattr(backup_mod.shutil, 'disk_usage', lambda folder: usage(0))                    # der Platz ist längst belegt: kein Grund
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_FILE_BYTES', limit)
    with pytest.raises(backup_mod.BackupRefused) as raised:
        backup_mod._check_staging(staging, user_dir, False)
    assert str(raised.value) == backup_mod.RESTORE_FILE_TOO_LARGE
    monkeypatch.setattr(backup_mod, 'MAX_RESTORE_FILE_BYTES', limit + 1)
    backup_mod._check_staging(staging, user_dir, False)
