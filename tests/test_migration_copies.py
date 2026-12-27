# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine Umstellung, die nicht durchläuft, legt nicht mit jeder Anfrage eine weitere Kopie der Datenbank an.

Jede Anfrage versucht das Öffnen neu, auch die Prüfung des Containers alle 30 Sekunden. Lässt sich die Datenbank gar nicht beschreiben (gesperrt, keine Rechte), entsteht
keine Kopie; scheitert die Umstellung später, bleibt es bei der einen, solange sich an der Datenbank nichts geändert hat.

Alle Werte sind erfundene Testwerte."""
import contextlib
import os
import sqlite3

import pytest

from db import Database, DatabaseNotWritableError, _CoreMixin
from db.schema import same_content
from tests.entry_form_world import to_state_2014
from version import APP_VERSION, SCHEMA_VERSION


@pytest.fixture
def path(tmp_path):
    """Eine Datenbank des Standes davor: Das nächste Öffnen stellt sie um."""
    path = str(tmp_path / 'buch.db')
    Database(db_name=path)
    to_state_2014(path)
    _CoreMixin._initialized_dbs.discard(path)
    return path


def copies(path):
    folder = os.path.join(os.path.dirname(path), 'backup')
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


def state(path):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return conn.execute('PRAGMA user_version').fetchone()[0]


def only_copy(path):
    (name,) = copies(path)
    assert name.endswith(f'_vor_{APP_VERSION}_buch.db') and state(os.path.join(os.path.dirname(path), 'backup', name)) == 2014
    return name


def test_a_locked_database_gets_no_copy_until_it_can_be_changed(path, monkeypatch):
    connect = sqlite3.connect
    with contextlib.closing(connect(path)) as other:
        other.execute('BEGIN IMMEDIATE')
        monkeypatch.setattr(sqlite3, 'connect', lambda *args, **kwargs: connect(*args, **{'timeout': 0.05, **kwargs}))
        for _ in range(3):
            with pytest.raises(DatabaseNotWritableError, match='locked'):
                Database(db_name=path)
        other.rollback()
    assert copies(path) == [] and state(path) == 2014
    Database(db_name=path)
    assert state(path) == SCHEMA_VERSION and only_copy(path)


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='Rechte gelten für root nicht')
def test_a_read_only_database_gets_no_copy(path):
    os.chmod(path, 0o400)
    for _ in range(2):
        with pytest.raises(DatabaseNotWritableError, match='readonly'):
            Database(db_name=path)
    assert copies(path) == []


def test_a_failing_migration_keeps_its_one_copy(path, monkeypatch):
    def broken(self):
        raise sqlite3.OperationalError('database or disk is full (Test)')
    with monkeypatch.context() as patch:
        patch.setattr(Database, '_create_extended_schema', broken)
        for _ in range(3):
            with pytest.raises(sqlite3.OperationalError, match='full'):
                Database(db_name=path)
    name = only_copy(path)
    Database(db_name=path)
    assert state(path) == SCHEMA_VERSION and copies(path) == [name]


def test_a_changed_database_gets_its_own_copy(path, monkeypatch):
    """Zwischen zwei Versuchen hat die ältere Programmversion weitergearbeitet: Die erste Kopie kennt das nicht."""
    def broken(self):
        raise sqlite3.OperationalError('Test')
    with monkeypatch.context() as patch:
        patch.setattr(Database, '_create_extended_schema', broken)
        for name in ('Handkasse', 'Sparbuch', None, None):                                # zuletzt zweimal unverändert
            with pytest.raises(sqlite3.OperationalError):
                Database(db_name=path)
            if name:
                with contextlib.closing(sqlite3.connect(path)) as conn:
                    conn.execute('INSERT INTO Accounts (Name) VALUES (?)', (name,))
                    conn.commit()
    assert len(copies(path)) == 3


def test_the_comparison_reads_the_files_every_time(tmp_path):
    """Zwei Anfragen kurz nacheinander: Größe und Zeitstempel sind gleich, der Inhalt nicht mehr."""
    first, second = tmp_path / 'a', tmp_path / 'b'
    for path, content in ((first, b'eins'), (second, b'eins')):
        path.write_bytes(content)
        os.utime(path, (1, 1))
    assert same_content(first, second)
    second.write_bytes(b'zwei')
    os.utime(second, (1, 1))
    assert not same_content(first, second) and not same_content(first, tmp_path) and not same_content(first, tmp_path / 'fehlt')


def test_a_link_is_no_copy(path):
    """Weder einer ins Leere noch einer auf die Datenbank selbst: Nach der Umstellung zeigte er auf die umgestellte."""
    folder = os.path.join(os.path.dirname(path), 'backup')
    os.makedirs(folder)
    os.symlink(os.path.join(folder, 'weg.db'), os.path.join(folder, f'20250101_vor_{APP_VERSION}_buch.db'))
    os.symlink(path, os.path.join(folder, f'20250102_vor_{APP_VERSION}_buch.db'))
    Database(db_name=path)
    assert state(path) == SCHEMA_VERSION
    (copy,) = [name for name in copies(path) if not os.path.islink(os.path.join(folder, name))]
    assert state(os.path.join(folder, copy)) < SCHEMA_VERSION


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='Rechte gelten für root nicht')
def test_a_former_copy_that_cannot_be_read_does_not_stop_the_migration(path):
    folder = os.path.join(os.path.dirname(path), 'backup')
    os.makedirs(folder)
    former = os.path.join(folder, f'20250101_vor_{APP_VERSION}_buch.db')
    with open(former, 'wb') as handle:
        handle.write(b'x' * os.path.getsize(path))
    os.chmod(former, 0)
    Database(db_name=path)
    assert state(path) == SCHEMA_VERSION and len(copies(path)) == 2


def test_a_file_of_the_same_size_with_other_content_is_no_copy(path):
    folder = os.path.join(os.path.dirname(path), 'backup')
    os.makedirs(folder)
    foreign = os.path.join(folder, f'20250101_vor_{APP_VERSION}_buch.db')
    with open(foreign, 'wb') as handle:
        handle.write(b'x' * os.path.getsize(path))
    Database(db_name=path)
    assert len(copies(path)) == 2
