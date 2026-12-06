# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Aufräumen der Zwischenablage unter ``upload_tmp/`` (``receipt_files.sweep_staging``).

Der Import der Seite „Buchungen“ legt jede Datei nur für die Dauer einer Anfrage in einen eigenen Zwischenordner (``upload_tmp/statements/<32 Hex-Zeichen>/``)
und räumt selbst auf. Das Lesen einer PDF für das Datum eines Belegs legt nichts mehr ab (ein Kindprozess bekommt die Bytes, ``document_parser.parse_document_isolated``);
``upload_tmp/receipts/<32 Hex-Zeichen>.pdf`` ist Altbestand, der nur noch aufgeräumt wird. Nach einem Prozessende bleibt etwas liegen: ``sweep_staging`` entfernt es,
wenn es älter ist als ``STAGING_MAX_AGE`` (eine Stunde), und nur Namen dieser Form. Ein Link wird selbst entfernt, nie verfolgt.
Der Zwischenordner des WISO-Uploads (``upload_tmp/wiso_fdb``) gehört ``wiso_upload.sweep``. Aufgerufen wird beim Lesen einer PDF und beim Import.

Alle Namen und Inhalte sind erfundene Testwerte.
"""
import os
import time

import pytest

from importers import document_parser
import userctx
from server import receipt_files
from tests.test_receipt_file import admin_dir
from tests.test_statement_upload_placement import GENERIC, parsed_as
from tests.test_upload_feedback import other_files, upload

NOW = 1_800_000_000.0                       # ein fester Zeitpunkt: Der Test fragt nie die Uhr
HOUR = 3600
HEX = '0123456789abcdef' * 2                # 32 Hex-Zeichen
OTHER = 'fedcba9876543210' * 2


def user_dir():
    return userctx.user_data_dir()


def place_file(relative, age, content=b'Rest'):
    path = os.path.join(user_dir(), *relative.split('/'))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as handle:
        handle.write(content)
    os.utime(path, (NOW - age, NOW - age))
    return path


def place_folder(relative, age, files=('inhalt.pdf',)):
    folder = os.path.join(user_dir(), *relative.split('/'))
    os.makedirs(folder, exist_ok=True)
    for name in files:
        with open(os.path.join(folder, name), 'wb') as handle:
            handle.write(b'Rest')
    os.utime(folder, (NOW - age, NOW - age))                  # zuletzt: Der Ordner trägt die Zeit der letzten Änderung
    return folder


def symlink(target, link, age=None):
    try:
        os.symlink(target, link, target_is_directory=os.path.isdir(target))
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'das Dateisystem kann keine symbolischen Links anlegen ({exc})')
    if age is not None:
        try:
            os.utime(link, (NOW - age, NOW - age), follow_symlinks=False)
        except (NotImplementedError, OSError):
            pytest.skip('das Dateisystem kann die Zeit eines Links nicht setzen')


def test_old_staging_files_are_removed_and_fresh_ones_stay():
    old = place_file(f'upload_tmp/receipts/{HEX}.pdf', 2 * HOUR)
    just_over = place_file(f'upload_tmp/receipts/{OTHER}.pdf', HOUR + 1)
    at_the_limit = place_file(f'upload_tmp/receipts/{"a" * 32}.pdf', HOUR)                     # genau eine Stunde: noch nicht älter
    fresh = place_file(f'upload_tmp/receipts/{"b" * 32}.pdf', 60)
    old_folder = place_folder(f'upload_tmp/statements/{HEX}', 2 * HOUR)
    just_over_folder = place_folder(f'upload_tmp/statements/{OTHER}', HOUR + 1)
    limit_folder = place_folder(f'upload_tmp/statements/{"a" * 32}', HOUR)
    fresh_folder = place_folder(f'upload_tmp/statements/{"b" * 32}', 60)

    receipt_files.sweep_staging(now=NOW)

    assert not any(os.path.lexists(path) for path in (old, just_over, old_folder, just_over_folder))
    assert all(os.path.exists(path) for path in (at_the_limit, fresh, limit_folder, fresh_folder))
    assert os.path.exists(os.path.join(fresh_folder, 'inhalt.pdf'))                            # ein frischer Ordner bleibt samt Inhalt


def test_the_age_is_one_hour_and_read_on_every_call(monkeypatch):
    assert receipt_files.STAGING_MAX_AGE == 3600
    path = place_file(f'upload_tmp/receipts/{HEX}.pdf', 60)
    receipt_files.sweep_staging(now=NOW)
    assert os.path.exists(path)
    monkeypatch.setattr(receipt_files, 'STAGING_MAX_AGE', 30)
    receipt_files.sweep_staging(now=NOW)
    assert not os.path.exists(path)


def test_without_a_staging_folder_nothing_happens_and_nothing_is_created():
    receipt_files.sweep_staging(now=NOW)
    assert not os.path.exists(os.path.join(user_dir(), 'upload_tmp'))


def test_foreign_names_and_link_targets_are_never_touched(tmp_path):
    outside = tmp_path / 'fremd'
    outside.mkdir()
    (outside / 'wichtig.pdf').write_bytes(b'gehoert nicht zur Zwischenablage')
    (outside / 'ordner').mkdir()
    (outside / 'ordner' / 'wichtig.txt').write_bytes(b'gehoert auch nicht dazu')
    age = 3 * HOUR
    kept = [
        place_file(f'upload_tmp/receipts/{HEX.upper()}.pdf', age), place_file(f'upload_tmp/receipts/{HEX[:31]}.pdf', age),
        place_file(f'upload_tmp/receipts/{HEX}.PDF', age), place_file(f'upload_tmp/receipts/{HEX}.pdf.part', age),
        place_file(f'upload_tmp/receipts/{HEX}x.pdf', age), place_file(f'upload_tmp/receipts/{HEX}', age),
        place_file('upload_tmp/receipts/notiz.txt', age), place_file('upload_tmp/receipts/.versteckt', age),
        place_file(f'upload_tmp/statements/{HEX}.json', age), place_file('upload_tmp/statements/notiz.txt', age),
        place_file(f'upload_tmp/wiso_fdb/{HEX}/DB1.FDB', age), place_file(f'upload_tmp/anderes/{HEX}.pdf', age),
        place_file(f'upload_tmp/{HEX}.pdf', age), place_file('Belege/2026/gelesen.pdf', age), place_file(f'Belege/{HEX}.pdf', age),
    ]
    kept += [place_folder(f'upload_tmp/statements/{HEX.upper()}', age), place_folder(f'upload_tmp/statements/{HEX}0', age),
             place_folder(f'upload_tmp/statements/{HEX[:31]}', age), place_folder(f'upload_tmp/receipts/ordner', age)]
    link_to_file = os.path.join(user_dir(), 'upload_tmp', 'receipts', f'{OTHER}.pdf')
    link_to_folder = os.path.join(user_dir(), 'upload_tmp', 'statements', OTHER)
    symlink(str(outside / 'wichtig.pdf'), link_to_file, age)
    symlink(str(outside / 'ordner'), link_to_folder, age)

    receipt_files.sweep_staging(now=NOW)

    assert all(os.path.lexists(path) for path in kept), [path for path in kept if not os.path.lexists(path)]
    assert not os.path.lexists(link_to_file) and not os.path.lexists(link_to_folder)           # der Link selbst geht …
    assert (outside / 'wichtig.pdf').read_bytes() == b'gehoert nicht zur Zwischenablage'       # … sein Ziel bleibt
    assert (outside / 'ordner' / 'wichtig.txt').read_bytes() == b'gehoert auch nicht dazu'


def test_a_fresh_link_stays_too_the_age_of_the_link_counts_not_the_one_of_its_target(tmp_path):
    outside = tmp_path / 'fremd'
    outside.mkdir()
    target = outside / 'alt.pdf'
    target.write_bytes(b'x')
    os.utime(target, (NOW - 9 * HOUR, NOW - 9 * HOUR))                                          # das Ziel ist uralt
    link = os.path.join(user_dir(), 'upload_tmp', 'receipts', f'{HEX}.pdf')
    os.makedirs(os.path.dirname(link))
    symlink(str(target), link, 60)                                                              # der Link ist frisch
    receipt_files.sweep_staging(now=NOW)
    assert os.path.islink(link)


def test_reading_a_pdf_sweeps_the_staging_folder_first(monkeypatch):
    monkeypatch.setattr(document_parser, 'parse_document_isolated', lambda name, data, timeout=None, command=None: {})       # der Einstieg des Servers; im Kind griffe kein Ersatz
    now = time.time()                                                                           # erst im Test, nie beim Import
    old = place_file(f'upload_tmp/receipts/{HEX}.pdf', 0)
    os.utime(old, (now - 2 * HOUR, now - 2 * HOUR))
    fresh = place_file(f'upload_tmp/receipts/{OTHER}.pdf', 0)
    os.utime(fresh, (now - 60, now - 60))
    assert receipt_files.receipt_date('beleg.pdf', b'%PDF-1.4')[1:] == (False, False)
    assert not os.path.exists(old) and os.path.exists(fresh)
    assert sorted(os.listdir(os.path.dirname(fresh))) == [os.path.basename(fresh)]               # das eigene Lesen hat nichts liegen lassen


def test_an_upload_of_the_statement_import_sweeps_the_staging_folders_first(server_port, auto_login, monkeypatch):
    parsed_as(monkeypatch, GENERIC)
    now = time.time()
    old = os.path.join(admin_dir(), 'upload_tmp', 'statements', HEX)
    fresh = os.path.join(admin_dir(), 'upload_tmp', 'statements', OTHER)
    old_file = os.path.join(admin_dir(), 'upload_tmp', 'receipts', f'{HEX}.pdf')
    for folder in (old, fresh):
        os.makedirs(folder)
        with open(os.path.join(folder, 'rest.pdf'), 'wb') as handle:
            handle.write(b'Rest')
    os.makedirs(os.path.dirname(old_file))
    with open(old_file, 'wb') as handle:
        handle.write(b'Rest')
    os.utime(old, (now - 2 * HOUR, now - 2 * HOUR))
    os.utime(old_file, (now - 2 * HOUR, now - 2 * HOUR))
    assert other_files(upload(server_port, auto_login, ('x.pdf', b'x')))[0]['status'] == 'organized'
    assert not os.path.exists(old) and not os.path.exists(old_file) and os.path.exists(fresh)


def test_reading_a_pdf_stages_nothing_the_folder_of_the_old_stock_is_never_written_to():
    """Das Kind bekommt die Bytes: Das Lesen legt weder eine Zwischendatei noch einen Ordner an – ohne Altbestand entsteht auch ``upload_tmp`` nicht."""
    assert receipt_files.receipt_date('beleg.pdf', b'%PDF-1.4')[1:] == (False, False)          # echt im Kindprozess gelesen
    assert not os.path.exists(os.path.join(user_dir(), 'upload_tmp'))
    now = time.time()                                                                           # erst im Test, nie beim Import
    old = place_file(f'upload_tmp/receipts/{HEX}.pdf', 0)
    os.utime(old, (now - 60, now - 60))                                                         # frisch: Das Aufräumen lässt sie stehen
    before = sorted(os.listdir(os.path.dirname(old)))
    assert receipt_files.receipt_date('beleg.pdf', b'%PDF-1.4')[1:] == (False, False)
    assert sorted(os.listdir(os.path.dirname(old))) == before == [os.path.basename(old)]        # nichts Neues im alten Ordner, die frische Datei bleibt
