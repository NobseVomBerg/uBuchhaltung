# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Härtung des Uploads der WISO-Datenbank (``server/wiso_upload.py``, ``POST /wiso/fdb-upload``) und der Fehlerliste des Imports.

* **Freier Platz auch beim Schreiben:** ``store`` prüft vor dem ersten Byte und nach jeweils ``SPACE_CHECK_EVERY`` Bytes (und nach
  ``MARKER_REFRESH_AFTER`` Sekunden), ob für den Rest der Datei, die Reste ALLER laufenden Uploads und ``FREE_SPACE_MARGIN`` Platz
  bleibt (``pending_bytes``): Viele kleine Uploads zugleich bestehen die Prüfung sonst jeder für sich und füllen die Platte zusammen.
  Geht der Platz aus: feste 507, keine Teildatei, der Rest des Bodys wird nie als Anfrage gelesen, der Zähler steht wieder auf 0.
* **Marker ``.uploading-<32 Hex>``:** Jeder ``store`` legt seinen eigenen an und entfernt nur ihn; ein Ordner mit einem frischen Marker
  räumt kein zweiter Upload weg (``begin``/``sweep``). Ein Marker, der älter ist als ``UPLOAD_STALE_AFTER``, ein Link oder ein Ordner
  dieses Namens schützt nicht; er ist nie eine Datei des Imports und bleibt nach Erfolg, Abbruch und Fehler nicht liegen.
  ``begin(uploading=True)`` legt den ersten schon mit dem Ordner an (kein Fenster bis zum ersten ``store``). Ein Lock umschließt
  Entscheiden und Räumen sowie das Setzen der Marker. ``_touch`` fasst nur eine eigene reguläre Datei an (kein Link, kein FIFO, kein
  harter Link). Dazu der umgekehrte Fall: Import und Upload derselben Kennung zugleich – der Import markiert zuerst, ein Upload ersetzt
  danach keine Datei mehr.
* **Feste Sätze:** ``UploadFailed``/``UploadIncomplete`` tragen nie den Text ihrer Ursache; die Antwort der Route nennt weder Pfad noch
  Ausnahmetext, das Server-Log den vollen Fehler. Dasselbe gilt für die Fehlerliste des Imports (``errors``, ``payment_warnings``).
* **Fehlerliste:** je nicht lesbarer Datei EINE Zeile ``<Dateiname>: <Grund>`` mit dem Namen genau einmal. Die Seite *Daten* zeigt
  diese Liste nicht (sie steht in ``wiso_fdb_result.json``); das Skript des Uploads ist davon nicht betroffen.

Alle Dateien, Namen und Pfade sind erfunden.
"""
import ast
import errno
import io
import json
import os
import pathlib
import re
import shutil
import struct
import threading
import time
from collections import namedtuple
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlsplit

import pytest

import importers.wiso_fdb
import userctx
from db import wiso_fdb_import
from server import handlers, wiso_upload
from tests import installation
from tests.entry_form_helpers import bank_account, execute, query, wiso_database, wiso_row
from tests.fdb_builder import LONG, Column, FdbBuilder
from tests.http_client import get
from tests.test_connection_timeout import RAW, WAIT, Wire
from tests.wiso_upload_helpers import upload_request, uploaded

USAGE = namedtuple('usage', 'total used free')
BYTES = bytes(range(256)) * 40                              # 10240 Bytes, jedes Byte kommt vor
SECRET = '/geheim/upload_tmp/wiso_fdb/abc'                   # der Pfad, der in keiner Antwort stehen darf
FAILED = 'Die Datei konnte nicht gespeichert werden – Einzelheiten stehen im Server-Log.'
INVALID = 'Ungültige Anfrage.'


# ── Hilfen ───────────────────────────────────────────────────────────────────
def admin_root():
    """Zwischenordner des Benutzers ``admin`` (so sieht ihn der Server; die Testfunktion selbst hat keinen Benutzer)."""
    return os.path.join(userctx.DATA_ROOT, 'users', installation.ADMIN, 'upload_tmp', 'wiso_fdb')


def folders():
    return sorted(os.listdir(admin_root())) if os.path.isdir(admin_root()) else []


def tree_of():
    return sorted(os.path.relpath(os.path.join(base, name), admin_root())
                  for base, _dirs, names in os.walk(admin_root()) for name in names)


def read(path):
    with open(path, 'rb') as handle:
        return handle.read()


def query_of(location):
    return {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()}


def wait_for(condition, what):
    """Wartet bis zu ``WAIT`` Sekunden, bis ``condition()`` etwas Wahres liefert, und gibt es zurück."""
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError(f'nach {WAIT} Sekunden fehlt: {what}')


def json_of(answer):
    return json.loads(answer.body)


def markers(folder):
    """Die Marker ladender Uploads (``.uploading-<32 Hex>``) in ``folder``: ihre Namen."""
    return sorted(name for name in os.listdir(folder) if name.startswith(wiso_upload.UPLOADING))


def marker_name(char='c'):
    """Ein gültiger Name eines Markers ladender Uploads, aus einem Zeichen gebaut."""
    return wiso_upload.UPLOADING + char * 32


@pytest.fixture
def user_root():
    """Wo die Zwischenordner dieses Tests liegen (kein Benutzer: ``userctx.user_data_dir()`` ist die Datenwurzel)."""
    return wiso_upload.upload_root()


@pytest.fixture(autouse=True)
def _no_bytes_left_over(monkeypatch):
    """Der Zähler der noch nicht geschriebenen Bytes (``pending_bytes``) lebt im Prozess: Jeder Test beginnt bei 0 und lässt ihn bei 0."""
    monkeypatch.setattr(wiso_upload, '_unwritten', 0)
    yield
    assert wiso_upload.pending_bytes() == 0


@pytest.fixture
def small(monkeypatch):
    """Kleine Stücke, kleines Prüfintervall, kleiner Rand: ein paar Bytes genügen, um jede Prüfung auszulösen."""
    monkeypatch.setattr(wiso_upload, 'CHUNK', 100)
    monkeypatch.setattr(wiso_upload, 'SPACE_CHECK_EVERY', 300)
    monkeypatch.setattr(wiso_upload, 'FREE_SPACE_MARGIN', 50)


@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Upload-Bank', 1800)
    return tmp_db


def _fdb(tmp_path, name='a.fdb'):
    """Eine kleine, gültige WISO-Datenbank (zwei Sätze)."""
    return wiso_database(tmp_path / name, [wiso_row(4980, 1200, 119.0, 'U-1'), wiso_row(1200, 8400, 500.0, 'U-2')])


class Disk:
    """Ersetzt ``shutil.disk_usage``: Für Ordner unter der Datenwurzel nennt der Aufruf Nr. n den freien Platz ``frees[n]`` (der letzte
    Wert gilt weiter), alles andere fragt das Betriebssystem. ``calls`` hält die Aufrufe fest."""

    def __init__(self, *frees):
        self.frees, self.calls, self._real = list(frees), [], shutil.disk_usage

    def __call__(self, folder):
        if not os.path.abspath(str(folder)).startswith(os.path.abspath(userctx.DATA_ROOT)):
            return self._real(folder)
        free = self.frees[min(len(self.calls), len(self.frees) - 1)]
        self.calls.append(str(folder))
        return USAGE(10 ** 12, 0, free)


class Gate(io.BytesIO):
    """Ein Lesestrom, der beim ersten ``read`` anhält, bis der Test ihn freigibt: Der Upload steht dann mitten im Body."""

    def __init__(self, data):
        super().__init__(data)
        self.waiting, self.release = threading.Event(), threading.Event()

    def read(self, size=-1):
        self.waiting.set()
        assert self.release.wait(WAIT), 'der Test hat den Upload nicht freigegeben'
        return super().read(size)


def in_thread(action):
    """Führt ``action`` in einem Thread aus; ``outcome`` hält danach ihre Ausnahme (``error``)."""
    outcome = SimpleNamespace(error=None)

    def run():
        try:
            action()
        except BaseException as exc:                            # der Test prüft sie
            outcome.error = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


def make_folder(root, name, marker=None, age=0):
    """Ein Zwischenordner ``name`` unter ``root``, wenn verlangt mit einem Marker, der ``age`` Sekunden alt ist."""
    path = os.path.join(root, name)
    os.makedirs(path)
    if marker:
        file = os.path.join(path, marker)
        pathlib.Path(file).write_bytes(b'\0')
        old = time.time() - age
        os.utime(file, (old, old))
    return path


LINKS = pytest.mark.skipif(not (hasattr(os, 'symlink') and hasattr(os, 'O_NOFOLLOW')),
                           reason='keine symbolischen Links oder kein O_NOFOLLOW')


def test_the_limits_of_the_hardening_are_the_documented_ones():
    assert wiso_upload.SPACE_CHECK_EVERY == 16 * 1024 * 1024 and wiso_upload.MARKER_REFRESH_AFTER == 60
    assert wiso_upload.UPLOAD_STALE_AFTER == 3600 and wiso_upload.UPLOADING == '.uploading-'
    assert wiso_upload.NO_SPACE_TEXT == 'Nicht genug freier Speicherplatz für den Upload.'
    assert issubclass(wiso_upload.UploadNoSpace, wiso_upload.UploadFailed)


# ═════════════════════════════════════════════════════════════════════════════
# 1 – freier Platz auch während des Schreibens
# ═════════════════════════════════════════════════════════════════════════════
# 1000 Bytes in Stücken zu 100, Prüfung alle 300 Bytes, Rand 50: geprüft wird vor dem ersten Byte (Rest 1000) und nach 300, 600 und 900
# Bytes (Rest 700, 400, 100) – nicht nach dem letzten. Jede Prüfung verlangt den Rest plus den Rand.
NEEDS = [1000 + 50, 700 + 50, 400 + 50, 100 + 50]


def test_the_space_is_asked_before_the_first_byte_and_after_every_interval_but_not_after_the_last(user_root, small, monkeypatch):
    disk = Disk(*NEEDS)                                         # genau so viel Platz, wie jede Prüfung verlangt: reicht
    monkeypatch.setattr(shutil, 'disk_usage', disk)
    token = wiso_upload.begin()
    wiso_upload.store(token, 'client', io.BytesIO(BYTES[:1000]), 1000)
    assert len(disk.calls) == 4
    assert read(os.path.join(user_root, token, 'DB1.FDB')) == BYTES[:1000]


@pytest.mark.parametrize('failing', [1, 2, 3, 4], ids=['vor-dem-ersten-Byte', 'nach-300', 'nach-600', 'nach-900'])
def test_store_stops_as_soon_as_the_space_for_the_rest_is_missing(user_root, small, monkeypatch, failing):
    token = wiso_upload.begin()
    wiso_upload.store(token, 'client', io.BytesIO(b'alt'), 3)
    frees = list(NEEDS)
    frees[failing - 1] -= 1                                     # ein Byte zu wenig bei der Prüfung Nr. ``failing``
    disk = Disk(*frees)
    monkeypatch.setattr(shutil, 'disk_usage', disk)
    stream = io.BytesIO(BYTES[:1000])

    with pytest.raises(wiso_upload.UploadNoSpace) as refused:
        wiso_upload.store(token, 'client', stream, 1000)

    assert str(refused.value) == wiso_upload.NO_SPACE_TEXT
    assert len(disk.calls) == failing and stream.tell() == 300 * (failing - 1)   # gelesen bis zur Prüfung, danach nichts mehr
    folder = os.path.join(user_root, token)
    assert os.listdir(folder) == ['DB1.FDB'] and read(os.path.join(folder, 'DB1.FDB')) == b'alt'   # weder Teildatei noch Marker


def test_the_space_is_measured_at_the_folder_of_the_upload(user_root, small, monkeypatch):
    disk = Disk(10 ** 9)
    monkeypatch.setattr(shutil, 'disk_usage', disk)
    token = wiso_upload.begin()
    wiso_upload.store(token, 'client', io.BytesIO(b'x' * 500), 500)
    assert disk.calls and all(os.path.isdir(folder) and not os.path.relpath(user_root, folder).startswith('..')
                              for folder in disk.calls)         # an einem vorhandenen Ordner über (oder an) der Zwischenablage


def _set_limits(monkeypatch, chunk, every, margin=0):
    monkeypatch.setattr(wiso_upload, 'CHUNK', chunk)
    monkeypatch.setattr(wiso_upload, 'SPACE_CHECK_EVERY', every)
    monkeypatch.setattr(wiso_upload, 'FREE_SPACE_MARGIN', margin)


# ── Viele Uploads zugleich: Der Platz gilt für alle laufenden zusammen ───────
def test_the_unwritten_bytes_follow_every_chunk_and_are_gone_at_the_end(user_root, small):
    token = wiso_upload.begin()
    pending = []

    class Watching(io.BytesIO):
        def read(self, size=-1):
            pending.append(wiso_upload.pending_bytes())
            return super().read(size)

    wiso_upload.store(token, 'client', Watching(BYTES[:1000]), 1000)
    assert pending == [1000 - 100 * step for step in range(10)]  # vor jedem Stück: Länge minus das, was schon geschrieben ist
    assert wiso_upload.pending_bytes() == 0


def test_the_space_check_counts_what_running_uploads_still_want_to_write(user_root, monkeypatch):
    monkeypatch.setattr(wiso_upload, 'FREE_SPACE_MARGIN', 0)
    monkeypatch.setattr(shutil, 'disk_usage', Disk(2000))
    token = wiso_upload.begin()
    gate = Gate(b'x' * 1500)
    thread, outcome = in_thread(lambda: wiso_upload.store(token, 'client', gate, 1500))
    assert gate.waiting.wait(WAIT)
    try:
        assert wiso_upload.pending_bytes() == 1500
        assert wiso_upload.enough_space(500) is True and wiso_upload.enough_space(501) is False   # 500 + 1500 passt gerade noch
    finally:
        gate.release.set()
        thread.join(WAIT)
    assert outcome.error is None and wiso_upload.pending_bytes() == 0
    assert wiso_upload.enough_space(2000) is True               # nichts mehr angemeldet: Der ganze Platz gehört dem nächsten


def test_many_small_uploads_at_once_never_write_more_than_the_free_space_allows(user_root, monkeypatch):
    """Jede Datei liegt unter dem Prüfintervall: Ohne die Reste der anderen besteht jede ihre einzige Prüfung, und zusammen schrieben
    sie ein Vielfaches des freien Platzes."""
    _set_limits(monkeypatch, chunk=100, every=300, margin=50)
    free_at_start, size, count = 500, 120, 10

    def filling(folder):                                        # so rechnet das Betriebssystem: Platz minus alles, was schon liegt
        used = sum(os.path.getsize(os.path.join(base, name)) for base, _dirs, names in os.walk(user_root) for name in names)
        return USAGE(10 ** 9, 0, free_at_start - used)

    monkeypatch.setattr(shutil, 'disk_usage', filling)
    tokens = [wiso_upload.begin(uploading=True) for _ in range(count)]            # die Marker schützen die Ordner voreinander
    gates = [Gate(b'z' * size) for _ in tokens]
    runs = [in_thread(lambda token=token, gate=gate: wiso_upload.store(token, 'client', gate, size))
            for token, gate in zip(tokens, gates)]
    wait_for(lambda: all(gate.waiting.is_set() or not thread.is_alive() for gate, (thread, _) in zip(gates, runs)),
             'alle Uploads sind angehalten oder abgelehnt')
    try:
        held = sum(1 for gate in gates if gate.waiting.is_set())
        assert held == (free_at_start - 50) // size == 3        # mehr passen mit dem Rand nicht hinein …
        assert wiso_upload.pending_bytes() == held * size       # … und genau diese Bytes sind angemeldet
    finally:
        for gate in gates:
            gate.release.set()
        for thread, _ in runs:
            thread.join(WAIT)

    refused = [outcome.error for _thread, outcome in runs if outcome.error is not None]
    assert len(refused) == count - 3 and all(isinstance(error, wiso_upload.UploadNoSpace) for error in refused)
    written = sum(os.path.getsize(os.path.join(user_root, token, 'DB1.FDB')) for token in tokens
                  if os.path.exists(os.path.join(user_root, token, 'DB1.FDB')))
    assert written == 3 * size <= free_at_start - 50            # zusammen nie mehr, als der Platz hergibt
    assert wiso_upload.pending_bytes() == 0                     # und nach jedem Ausgang ist alles wieder abgemeldet
    assert not [path for token in tokens for path in os.listdir(os.path.join(user_root, token))
                if path.startswith(wiso_upload.UPLOADING) or path.endswith('.part')]


def test_the_route_counts_the_running_uploads_before_it_reads_a_body(server_port, auto_login, monkeypatch):
    """Ein Upload steht mitten im Body (1500 Bytes angemeldet): Einer mit 600 Bytes passt neben ihn nicht und wird abgelehnt, bevor
    ``begin`` einen Ordner anlegt oder räumt, einer mit 400 passt und läuft durch."""
    monkeypatch.setattr(wiso_upload, 'FREE_SPACE_MARGIN', 0)
    monkeypatch.setattr(shutil, 'disk_usage', Disk(2000))       # Platz für 2000 Bytes, gleich wie viel schon geschrieben ist
    called = []
    real_begin, real_store = wiso_upload.begin, wiso_upload.store
    monkeypatch.setattr(wiso_upload, 'begin', lambda **kwargs: called.append('begin') or real_begin(**kwargs))
    monkeypatch.setattr(wiso_upload, 'store', lambda *args: called.append('store') or real_store(*args))
    csrf, body = auto_login.csrf, BYTES[:1500]
    with Wire(server_port) as running:
        running.request('POST', '/wiso/fdb-upload?slot=client', {**RAW, 'X-CSRF-Token': csrf}, body[:100], declared=len(body))
        wait_for(lambda: wiso_upload.pending_bytes() == 1500, 'der laufende Upload ist angemeldet')
        assert called == ['begin', 'store']                     # der laufende Upload

        with Wire(server_port) as refused:
            refused.request('POST', '/wiso/fdb-upload?slot=client', {**RAW, 'X-CSRF-Token': csrf}, b'', declared=600)
            answer = refused.response()
            assert answer.status == 507 and answer.headers['connection'] == 'close'
            assert json_of(answer) == {'success': False, 'error': 'Nicht genug freier Speicherplatz für den Upload.'}
        assert called == ['begin', 'store'] and len(folders()) == 1     # nichts angelegt, nichts geräumt, kein Byte gelesen
        assert upload_request(server_port, csrf, b'x' * 400).status == 200

        running.send(body[100:])
        answer = running.response()
        assert answer.status == 200
    assert wiso_upload.pending_bytes() == 0


SMUGGLED = b'GET /about HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n'


def _nothing_follows(wire):
    """Der Server hat die Verbindung geschlossen und keine zweite Antwort geschickt (eine Rücksetzung gilt auch als Ende)."""
    try:
        return wire.stream.read(1) == b''
    except ConnectionResetError:
        return True


def _upload_that_runs_out_of_space(server_port, auto_login, monkeypatch, token=None):
    """Ein Upload von 10000 Bytes in Stücken zu 1000: Der Platz reicht für die Prüfung der Route und die vor dem ersten Byte, nach den
    ersten 2000 Bytes nicht mehr. Der Body enthält nach diesen 2000 Bytes eine fertige Anfrage – sie darf nie als solche gelesen werden."""
    _set_limits(monkeypatch, chunk=1000, every=2000)
    disk = Disk(10 ** 9, 10 ** 9, 500)
    monkeypatch.setattr(shutil, 'disk_usage', disk)
    body = b'x' * 2000 + SMUGGLED + b'y' * 3000
    query = '?slot=client' + (f'&upload={token}' if token else '')
    with Wire(server_port) as wire:
        wire.request('POST', '/wiso/fdb-upload' + query, {**RAW, 'X-CSRF-Token': auto_login.csrf}, body, declared=10000)
        answer = wire.response()
        assert answer.status == 507 and answer.headers['connection'] == 'close'
        assert json_of(answer) == {'success': False, 'error': 'Nicht genug freier Speicherplatz für den Upload.'}
        assert _nothing_follows(wire)                           # die Verbindung ist zu, und der Rest wurde nie als Anfrage gelesen
    assert len(disk.calls) == 3                                 # Route, vor dem ersten Byte, nach 2000 Bytes
    return answer


def test_running_out_of_space_while_the_body_arrives_is_507_and_leaves_nothing(server_port, auto_login, monkeypatch):
    _upload_that_runs_out_of_space(server_port, auto_login, monkeypatch)
    assert folders() == [] and tree_of() == []                  # weder der neue Ordner noch eine Teildatei noch der Marker
    assert get(server_port, '/about').status == 200            # der Server antwortet weiter


def test_running_out_of_space_leaves_the_earlier_file_of_the_folder_alone(server_port, auto_login, monkeypatch):
    token = json_of(upload_request(server_port, auto_login.csrf, b'alt'))['upload']
    _upload_that_runs_out_of_space(server_port, auto_login, monkeypatch, token=token)
    assert tree_of() == [os.path.join(token, 'DB1.FDB')]        # der Ordner war schon da: Er bleibt, mit der alten Datei
    assert read(os.path.join(admin_root(), token, 'DB1.FDB')) == b'alt'


# ═════════════════════════════════════════════════════════════════════════════
# 2 – Marker ``.uploading-<32 Hex>``: einer je ``store``
# ═════════════════════════════════════════════════════════════════════════════
def test_store_sets_its_own_marker_before_the_first_byte_and_removes_it_at_the_end(user_root):
    token = wiso_upload.begin()
    folder = os.path.join(user_root, token)
    seen = []

    class Watching(io.BytesIO):
        def read(self, size=-1):
            seen.append(markers(folder))
            return super().read(size)

    wiso_upload.store(token, 'client', Watching(b'abc'), 3)
    (during,) = seen
    assert len(during) == 1 and re.fullmatch(r'\.uploading-[0-9a-f]{32}', during[0])     # vor dem ersten Byte: genau ein Marker
    assert markers(folder) == [] and os.listdir(folder) == ['DB1.FDB']


def test_the_marker_is_refreshed_with_every_space_check_and_not_more_often(user_root, small):
    token = wiso_upload.begin()
    folder = os.path.join(user_root, token)
    old = time.time() - 1000
    seen = []

    class Watching(io.BytesIO):
        def read(self, size=-1):
            (name,) = markers(folder)
            if not seen:
                os.utime(os.path.join(folder, name), (old, old))   # der Marker steht schon: Er soll alt aussehen
            seen.append(os.lstat(os.path.join(folder, name)).st_mtime)
            sizes.append(os.path.getsize(os.path.join(folder, name)))
            return super().read(size)

    sizes = []
    wiso_upload.store(token, 'client', Watching(BYTES[:1000]), 1000)
    assert len(seen) == 10                                      # zehn Stücke zu 100 Bytes
    assert all(abs(mtime - old) < 1 for mtime in seen[:3])      # nach 100 und 200 Bytes noch nicht aufgefrischt …
    assert all(mtime > time.time() - 60 for mtime in seen[3:])  # … nach 300 Bytes, zusammen mit der Platzprüfung, schon
    assert sizes == [0] * 10                                    # die Zeit wird gesetzt, in den Marker wird nie geschrieben


def _slow_clock(monkeypatch, start=1000.0):
    """Eine Uhr, die nur der Test vorstellt (``time.monotonic`` in ``wiso_upload``); ``time.time`` bleibt die echte."""
    now = [start]
    monkeypatch.setattr(wiso_upload, 'time', SimpleNamespace(monotonic=lambda: now[0], time=time.time))
    return now


def test_a_slow_upload_refreshes_its_marker_by_time_with_the_whole_checkpoint(user_root, monkeypatch):
    """Jedes Stück braucht 25 Sekunden: Nach Bytes (Intervall riesig) käme nie ein Prüfpunkt, nach Zeit nach dem dritten Stück."""
    _set_limits(monkeypatch, chunk=100, every=10 ** 9, margin=0)
    now = _slow_clock(monkeypatch)
    disk = Disk(10 ** 9)
    monkeypatch.setattr(shutil, 'disk_usage', disk)
    token = wiso_upload.begin()
    folder = os.path.join(user_root, token)
    old = time.time() - 1000
    seen = []

    class Slow(io.BytesIO):
        def read(self, size=-1):
            (name,) = markers(folder)
            if not seen:
                os.utime(os.path.join(folder, name), (old, old))
            seen.append((os.lstat(os.path.join(folder, name)).st_mtime, len(disk.calls)))
            now[0] += 25
            return super().read(size)

    wiso_upload.store(token, 'client', Slow(b'x' * 600), 600)
    assert len(seen) == 6
    assert [abs(mtime - old) < 1 for mtime, _ in seen] == [True, True, True, False, False, False]   # nach 75 Sekunden aufgefrischt
    assert [asked for _, asked in seen] == [1, 1, 1, 2, 2, 2]   # und der Platz mitgeprüft: vor dem ersten Byte, dann beim Prüfpunkt


def test_the_checkpoint_by_time_also_looks_for_a_running_import(user_root, monkeypatch):
    _set_limits(monkeypatch, chunk=100, every=10 ** 9, margin=0)
    now = _slow_clock(monkeypatch)
    token = wiso_upload.begin()
    folder = os.path.join(user_root, token)
    reads = []

    class Slow(io.BytesIO):
        def read(self, size=-1):
            reads.append(1)
            if len(reads) == 2:
                pathlib.Path(folder, wiso_upload.IMPORTING).write_bytes(b'')       # ein Import beginnt während des Uploads
            now[0] += 25
            return super().read(size)

    with pytest.raises(wiso_upload.UploadFailed):
        wiso_upload.store(token, 'client', Slow(b'x' * 600), 600)
    assert len(reads) == 3                                      # erst beim Prüfpunkt nach Zeit (nach dem dritten Stück) fällt es auf
    assert os.listdir(folder) == [wiso_upload.IMPORTING]


def _success(monkeypatch, folder):
    return io.BytesIO(b'abc'), 3, None


def _short(monkeypatch, folder):
    return io.BytesIO(b'zu kurz'), 100, wiso_upload.UploadIncomplete


def _connection_lost(monkeypatch, folder):
    class Broken:
        def read(self, size):
            raise ConnectionResetError(errno.ECONNRESET, 'Connection reset by peer')
    return Broken(), 10, wiso_upload.UploadIncomplete


def _unexpected(monkeypatch, folder):
    class Broken:
        def read(self, size):
            raise RuntimeError('unerwartet')
    return Broken(), 10, RuntimeError


def _no_temp_file(monkeypatch, folder):
    def mkstemp(*args, **kwargs):
        raise OSError(errno.ENOSPC, 'No space left on device', SECRET)
    monkeypatch.setattr(wiso_upload, 'tempfile', SimpleNamespace(mkstemp=mkstemp))
    return io.BytesIO(b'abc'), 3, wiso_upload.UploadFailed


def _no_rename(monkeypatch, folder):
    real = os.replace

    def replace(source, target, *args, **kwargs):
        if str(source).endswith('.part'):
            raise OSError(errno.EXDEV, 'Invalid cross-device link', SECRET)
        return real(source, target, *args, **kwargs)
    monkeypatch.setattr(os, 'replace', replace)
    return io.BytesIO(b'abc'), 3, wiso_upload.UploadFailed


def _no_space(monkeypatch, folder):
    monkeypatch.setattr(shutil, 'disk_usage', Disk(0))
    return io.BytesIO(b'abc'), 3, wiso_upload.UploadNoSpace


def _import_running(monkeypatch, folder):
    pathlib.Path(folder, wiso_upload.IMPORTING).write_bytes(b'')
    return io.BytesIO(b'abc'), 3, wiso_upload.UploadFailed


@pytest.mark.parametrize('case', [_success, _short, _connection_lost, _unexpected, _no_temp_file, _no_rename, _no_space, _import_running],
                         ids=['Erfolg', 'zu-kurz', 'Verbindung-weg', 'unerwartet', 'keine-Temporaerdatei', 'Umbenennen-scheitert',
                              'kein-Platz', 'Import-laeuft'])
def test_the_marker_and_the_part_file_never_outlive_the_upload(user_root, monkeypatch, case):
    token = wiso_upload.begin()
    folder = os.path.join(user_root, token)
    wiso_upload.store(token, 'client', io.BytesIO(b'alt'), 3)
    stream, length, error = case(monkeypatch, folder)

    if error is None:
        wiso_upload.store(token, 'client', stream, length)
    else:
        with pytest.raises(error):
            wiso_upload.store(token, 'client', stream, length)

    names = set(os.listdir(folder))
    assert not markers(folder) and not [name for name in names if name.endswith('.part')], names
    assert read(os.path.join(folder, 'DB1.FDB')) == (b'abc' if error is None else b'alt')    # nach einem Fehler bleibt die frühere Datei
    assert wiso_upload.pending_bytes() == 0                     # in jedem Ausgang ist der Rest bei den laufenden Uploads abgemeldet


def test_sweep_spares_a_folder_that_is_written_to_and_removes_one_with_an_old_marker(user_root):
    fresh = make_folder(user_root, 'a' * 32, marker_name('1'), age=0)
    almost = make_folder(user_root, 'b' * 32, marker_name('2'), age=wiso_upload.UPLOAD_STALE_AFTER - 120)
    stale = make_folder(user_root, 'c' * 32, marker_name('3'), age=wiso_upload.UPLOAD_STALE_AFTER + 60)   # ein Prozess brach ab
    bare = make_folder(user_root, 'd' * 32)

    wiso_upload.sweep()

    assert sorted(os.listdir(user_root)) == sorted([os.path.basename(fresh), os.path.basename(almost)])
    assert not os.path.exists(stale) and not os.path.exists(bare)


def test_the_two_markers_have_their_own_limits(user_root):
    """Ein Import darf Stunden dauern (``STALE_AFTER``), eine ankommende Datei höchstens eine (``UPLOAD_STALE_AFTER``)."""
    age = wiso_upload.UPLOAD_STALE_AFTER + 60
    assert age < wiso_upload.STALE_AFTER
    importing = make_folder(user_root, 'a' * 32, wiso_upload.IMPORTING, age=age)
    uploading = make_folder(user_root, 'b' * 32, marker_name(), age=age)
    old_import = make_folder(user_root, 'c' * 32, wiso_upload.IMPORTING, age=wiso_upload.STALE_AFTER + 60)

    wiso_upload.sweep()

    assert os.listdir(user_root) == [os.path.basename(importing)]
    assert not os.path.exists(uploading) and not os.path.exists(old_import)


def test_any_fresh_marker_protects_a_folder_and_only_a_regular_file_counts(user_root, tmp_path):
    """``_uploading``: IRGENDEIN frischer Marker genügt (neben einem veralteten), ein Link oder ein Ordner dieses Namens zählt nicht."""
    old = wiso_upload.UPLOAD_STALE_AFTER + 60
    mixed = make_folder(user_root, 'a' * 32, marker_name('1'), age=old)                  # ein veralteter …
    pathlib.Path(mixed, marker_name('2')).write_bytes(b'')                                # … und ein frischer Marker
    folder_marker = make_folder(user_root, 'b' * 32)
    os.mkdir(os.path.join(folder_marker, marker_name()))                                  # ein Ordner mit dem Namen eines Markers
    wrong_names = make_folder(user_root, 'c' * 32)
    for name in ('.uploading', '.uploading-abc', '.uploading-' + 'C' * 32, '.uploading-' + 'c' * 33, 'x.uploading-' + 'c' * 32):
        pathlib.Path(wrong_names, name).write_bytes(b'')                                  # frisch, aber kein Name eines Markers
    expected = [os.path.basename(mixed)]
    if hasattr(os, 'symlink'):
        linked = make_folder(user_root, 'd' * 32)
        target = tmp_path / 'ziel'
        target.write_bytes(b'')
        try:
            os.symlink(str(target), os.path.join(linked, marker_name()))                  # ein Link: frisch, aber keine reguläre Datei
        except (OSError, NotImplementedError):
            pass

    wiso_upload.sweep()

    assert os.listdir(user_root) == expected


def test_begin_of_a_second_upload_keeps_the_folder_of_a_running_one(user_root):
    token = wiso_upload.begin()
    gate = Gate(b'abc')
    thread, outcome = in_thread(lambda: wiso_upload.store(token, 'client', gate, 3))
    assert gate.waiting.wait(WAIT)                              # der erste Upload steht mitten im Body

    second = wiso_upload.begin()                                # räumt alles weg, was nicht gerade beschrieben wird
    wiso_upload.sweep(keep=second)                              # auch so, wie die Route ihn mit einer Kennung aufruft
    assert sorted(os.listdir(user_root)) == sorted([token, second])

    gate.release.set()
    thread.join(WAIT)
    assert outcome.error is None                                # der erste Upload endet erfolgreich
    assert os.listdir(os.path.join(user_root, token)) == ['DB1.FDB'] and read(os.path.join(user_root, token, 'DB1.FDB')) == b'abc'
    third = wiso_upload.begin()                                 # fertig, aber nicht mehr beschrieben: Er wartet nur noch, wie jeder andere
    assert os.listdir(user_root) == [third]


def test_two_stores_in_one_folder_each_keep_their_own_marker_and_the_first_to_end_removes_only_its_own(user_root):
    token = wiso_upload.begin()
    folder = os.path.join(user_root, token)
    wiso_upload.store(token, 'client', io.BytesIO(b'alt'), 3)
    first, second = Gate(b'111'), Gate(b'222')
    one, one_outcome = in_thread(lambda: wiso_upload.store(token, 'client', first, 3))
    assert first.waiting.wait(WAIT)
    two, two_outcome = in_thread(lambda: wiso_upload.store(token, 'standard', second, 3))
    assert second.waiting.wait(WAIT)
    names = markers(folder)
    assert len(names) == 2                                      # je Aufruf ein eigener Marker

    first.release.set()
    one.join(WAIT)
    assert one_outcome.error is None
    (left,) = markers(folder)
    assert left in names                                        # der erste hat nur seinen eigenen entfernt
    wiso_upload.begin()                                         # ein dritter Upload beginnt: Der Ordner wird noch beschrieben und bleibt
    assert os.path.isdir(folder)

    second.release.set()
    two.join(WAIT)
    assert two_outcome.error is None and markers(folder) == []
    assert read(os.path.join(folder, 'DB1.FDB')) == b'111' and read(os.path.join(folder, 'DB0.FDB')) == b'222'


def _own_markers(name):
    """Die Marker, die ein ``store`` im Ordner ``name`` angelegt hat – nicht der, den ``begin(uploading=True)`` mit dem Ordner anlegt."""
    try:
        return [marker for marker in markers(os.path.join(admin_root(), name)) if marker != wiso_upload.UPLOADING + name]
    except OSError:
        return []


@pytest.mark.parametrize('second_has_token', [False, True], ids=['neuer-Ordner', 'mit-Kennung'])
def test_a_second_upload_over_http_does_not_remove_the_folder_of_a_running_one(server_port, auto_login, second_has_token):
    csrf = auto_login.csrf
    body = BYTES[:6000]
    with Wire(server_port) as wire:
        wire.request('POST', '/wiso/fdb-upload?slot=client', {**RAW, 'X-CSRF-Token': csrf}, body[:3000], declared=len(body))
        running = wait_for(lambda: [name for name in folders() if _own_markers(name)], 'der Marker des laufenden Uploads')
        assert len(running) == 1                                # der erste Upload steht mitten im Body

        other = json_of(upload_request(server_port, csrf, b'zweiter'))['upload']        # ``begin`` des zweiten Uploads
        assert sorted(folders()) == sorted([running[0], other])
        if second_has_token:                                    # ``sweep(keep=Kennung)``: Der Ordner des ersten bleibt auch hier
            json_of(upload_request(server_port, csrf, b'dritter', token=other))
            assert sorted(folders()) == sorted([running[0], other])

        wire.send(body[3000:])
        answer = wire.response()
        assert answer.status == 200 and json_of(answer) == {'success': True, 'upload': running[0]}     # der erste endet erfolgreich

    assert read(os.path.join(admin_root(), running[0], 'DB1.FDB')) == body
    assert not [name for name in tree_of() if os.path.basename(name).startswith(wiso_upload.UPLOADING) or name.endswith('.part')]
    last = json_of(upload_request(server_port, csrf, b'vierter'))['upload']
    assert folders() == [last]                                  # beide sind fertig, keiner wird mehr beschrieben: Es wartet nur ein Upload


def test_the_marker_is_no_file_of_the_import(db, tmp_path, user_root, monkeypatch):
    fields = uploaded(_fdb(tmp_path), standard=_fdb(tmp_path, 'standard.fdb'))
    token = fields['upload'][0]
    folder = os.path.join(user_root, token)
    pathlib.Path(folder, marker_name()).write_bytes(b'\0')
    assert [os.path.basename(path) for path in wiso_upload.files(token)] == ['DB1.FDB', 'DB0.FDB']
    only = make_folder(user_root, 'e' * 32, marker_name())                          # nur der Marker: Es gibt nichts zu importieren
    assert wiso_upload.files('e' * 32) == (None, None) and os.listdir(only) == [marker_name()]

    read_by_import = []
    original = type(db).import_wiso_fdb

    def watching(self, path, standard=None, **kwargs):
        read_by_import.append((os.path.basename(path), os.path.basename(standard)))
        return original(self, path, standard, **kwargs)

    monkeypatch.setattr(type(db), 'import_wiso_fdb', watching)
    status, location = handlers.handle_wiso_fdb_import(db, fields)
    assert query_of(location)['wiso_fdb'] == 'ok' and read_by_import == [('DB1.FDB', 'DB0.FDB')]
    assert not os.path.exists(folder)


@LINKS
def test_a_link_at_the_name_of_a_new_marker_is_never_followed(tmp_path, user_root, monkeypatch):
    outside = tmp_path / 'fremd.txt'
    outside.write_bytes(b'gehoert nicht zur Zwischenablage')
    os.utime(outside, (1_000_000_000, 1_000_000_000))
    token = wiso_upload.begin()
    monkeypatch.setattr(wiso_upload.secrets, 'token_hex', lambda nbytes: 'ab' * 16)    # der Name des nächsten Markers steht fest
    link = os.path.join(user_root, token, wiso_upload.UPLOADING + 'ab' * 16)
    try:
        os.symlink(str(outside), link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'das Dateisystem kann keine symbolischen Links anlegen ({exc})')

    with pytest.raises(wiso_upload.UploadFailed):               # ``O_EXCL``: ein vorhandener Name, auch ein Link, wird nie angelegt
        wiso_upload.store(token, 'client', io.BytesIO(b'abc'), 3)

    assert outside.read_bytes() == b'gehoert nicht zur Zwischenablage'            # weder beschrieben …
    assert os.stat(outside).st_mtime == 1_000_000_000                              # … noch aufgefrischt
    assert os.listdir(os.path.join(user_root, token)) in ([], [os.path.basename(link)])   # keine Datei, keine Teildatei


def test_a_file_at_the_name_of_a_new_marker_is_never_taken_over(user_root, monkeypatch):
    """``O_EXCL``: Auch eine vorhandene reguläre Datei dieses Namens wird nicht zum Marker – der Upload scheitert, die Datei bleibt."""
    token = wiso_upload.begin()
    path = os.path.join(user_root, token, wiso_upload.UPLOADING + 'ab' * 16)
    pathlib.Path(path).write_bytes(b'fremd')
    monkeypatch.setattr(wiso_upload.secrets, 'token_hex', lambda nbytes: 'ab' * 16)
    with pytest.raises(wiso_upload.UploadFailed):
        wiso_upload.store(token, 'client', io.BytesIO(b'abc'), 3)
    assert read(path) == b'fremd' and sorted(os.listdir(os.path.dirname(path))) == [os.path.basename(path)]


@LINKS
def test_a_link_named_like_the_import_marker_is_never_followed(tmp_path, user_root):
    outside = tmp_path / 'fremd.txt'
    outside.write_bytes(b'gehoert nicht zur Zwischenablage')
    os.utime(outside, (1_000_000_000, 1_000_000_000))
    token = wiso_upload.begin()
    link = os.path.join(user_root, token, wiso_upload.IMPORTING)
    try:
        os.symlink(str(outside), link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'das Dateisystem kann keine symbolischen Links anlegen ({exc})')

    with pytest.raises(OSError):
        wiso_upload.mark_importing(token)

    assert outside.read_bytes() == b'gehoert nicht zur Zwischenablage'            # weder beschrieben …
    assert os.stat(outside).st_mtime == 1_000_000_000                              # … noch aufgefrischt


@LINKS
def test_an_import_whose_marker_is_a_link_imports_nothing_and_still_removes_its_folder(db, tmp_path, user_root):
    outside = tmp_path / 'fremd.txt'
    outside.write_bytes(b'gehoert nicht zur Zwischenablage')
    os.utime(outside, (1_000_000_000, 1_000_000_000))
    fields = uploaded(_fdb(tmp_path))
    token = fields['upload'][0]
    try:
        os.symlink(str(outside), os.path.join(user_root, token, wiso_upload.IMPORTING))
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'das Dateisystem kann keine symbolischen Links anlegen ({exc})')

    with pytest.raises(OSError):                                # die Route antwortet darauf mit dem festen Satz (``_answer_failures``)
        handlers.handle_wiso_fdb_import(db, fields)

    assert outside.read_bytes() == b'gehoert nicht zur Zwischenablage' and os.stat(outside).st_mtime == 1_000_000_000
    assert wiso_upload.upload_dir(token) is None                # der Ordner ist trotzdem weg (``finally: discard``) …
    assert query(db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]     # … und nichts importiert


# ── ``_touch``: nur eine eigene reguläre Datei ist ein Marker ────────────────
HARD_LINKS = pytest.mark.skipif(not hasattr(os, 'link'), reason='keine harten Links')
FIFOS = pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='kein os.mkfifo')
FOREIGN = b'SQLite format 3\x00 Inhalt einer fremden Datei, der nicht zum Marker gehoert'


def _foreign_file(tmp_path):
    victim = tmp_path / 'fremd.db'
    victim.write_bytes(FOREIGN)
    os.utime(victim, (1_000_000_000, 1_000_000_000))
    return victim


def _unchanged(victim):
    return victim.read_bytes() == FOREIGN and os.stat(victim).st_mtime == 1_000_000_000


def _must_not_hang(thread, path):
    """Ein Aufruf, der an einem FIFO hängt, lässt den Test scheitern; vorher wird er befreit (ein Leser öffnet den FIFO)."""
    thread.join(WAIT)
    hung = thread.is_alive()
    if hung:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        thread.join(WAIT)
        os.close(descriptor)
    assert not hung, 'der Aufruf blieb an einem FIFO hängen'


@HARD_LINKS
def test_a_hard_link_at_the_import_marker_is_left_unchanged(tmp_path, user_root):
    victim = _foreign_file(tmp_path)
    token = wiso_upload.begin()
    try:
        os.link(victim, os.path.join(user_root, token, wiso_upload.IMPORTING))
    except OSError as exc:
        pytest.skip(f'das Dateisystem kann keine harten Links anlegen ({exc})')

    with pytest.raises(OSError):
        wiso_upload.mark_importing(token)

    assert _unchanged(victim)                                   # Byte für Byte und mit seiner alten Zeit


@FIFOS
def test_a_fifo_at_the_import_marker_does_not_hang_and_is_no_marker(user_root):
    token = wiso_upload.begin()
    path = os.path.join(user_root, token, wiso_upload.IMPORTING)
    os.mkfifo(path)
    thread, outcome = in_thread(lambda: wiso_upload.mark_importing(token))
    _must_not_hang(thread, path)
    assert isinstance(outcome.error, OSError)


@FIFOS
def test_a_fifo_with_a_reader_is_no_marker_either(user_root):
    """Mit einem Leser lässt sich der FIFO zum Schreiben öffnen: Erst die Prüfung auf eine reguläre Datei lehnt ihn ab."""
    token = wiso_upload.begin()
    path = os.path.join(user_root, token, wiso_upload.IMPORTING)
    os.mkfifo(path)
    reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with pytest.raises(OSError):
            wiso_upload.mark_importing(token)
    finally:
        os.close(reader)


def _swap_the_marker_of_a_running_store(user_root, monkeypatch, replace):
    """Ein Upload steht mitten im Body; ``replace(Pfad)`` setzt etwas anderes an die Stelle seines Markers. Danach läuft er weiter bis
    zum nächsten Prüfpunkt (nach jedem Stück). Liefert ``(Thread, Ergebnis, Ordner, Pfad des Markers)``."""
    _set_limits(monkeypatch, chunk=100, every=100)
    token = wiso_upload.begin()
    folder = os.path.join(user_root, token)
    gate = Gate(BYTES[:300])
    thread, outcome = in_thread(lambda: wiso_upload.store(token, 'client', gate, 300))
    assert gate.waiting.wait(WAIT)
    (name,) = markers(folder)
    path = os.path.join(folder, name)
    os.remove(path)
    replace(path)
    gate.release.set()
    return thread, outcome, folder, path


@HARD_LINKS
def test_a_hard_link_in_place_of_the_marker_of_a_store_is_left_unchanged(tmp_path, user_root, monkeypatch):
    victim = _foreign_file(tmp_path)
    thread, outcome, folder, _path = _swap_the_marker_of_a_running_store(user_root, monkeypatch, lambda path: os.link(victim, path))
    thread.join(WAIT)
    assert isinstance(outcome.error, wiso_upload.UploadFailed)
    assert _unchanged(victim)                                   # Byte für Byte und mit seiner alten Zeit
    assert os.listdir(folder) == []                             # keine Teildatei, keine fertige Datei, der Marker ist weg


@FIFOS
def test_a_fifo_in_place_of_the_marker_of_a_store_does_not_hang_it(user_root, monkeypatch):
    thread, outcome, folder, path = _swap_the_marker_of_a_running_store(user_root, monkeypatch, os.mkfifo)
    _must_not_hang(thread, path)
    assert isinstance(outcome.error, wiso_upload.UploadFailed) and os.listdir(folder) == []


# ── ``begin(uploading=True)``: kein Fenster zwischen Ordner und erstem Marker ─
def test_begin_for_an_upload_marks_the_new_folder_so_that_a_second_begin_keeps_it(user_root):
    first = wiso_upload.begin(uploading=True)
    folder = os.path.join(user_root, first)
    assert markers(folder) == [wiso_upload.UPLOADING + first]   # der Marker steht mit dem Ordner da

    second = wiso_upload.begin()                                # ein zweiter Upload beginnt, bevor ``store`` seinen Marker setzt
    assert sorted(os.listdir(user_root)) == sorted([first, second])
    wiso_upload.store(first, 'client', io.BytesIO(b'abc'), 3)   # der erste läuft weiter: Sein Ordner ist noch da
    assert read(os.path.join(folder, 'DB1.FDB')) == b'abc' and markers(folder) == []

    third = wiso_upload.begin()                                 # fertig und nicht mehr beschrieben: Er wartet nur noch
    assert os.listdir(user_root) == [third]


def test_the_marker_of_begin_goes_with_the_end_of_the_first_store_whatever_the_outcome(user_root, monkeypatch):
    seen = []

    class Watching(io.BytesIO):
        def read(self, size=-1):
            seen.append(markers(os.path.join(user_root, token)))
            return super().read(size)

    token = wiso_upload.begin(uploading=True)
    wiso_upload.store(token, 'client', Watching(b'abc'), 3)
    (during,) = seen
    assert len(during) == 2 and wiso_upload.UPLOADING + token in during         # während des ersten ``store``: seiner und der von ``begin``
    assert markers(os.path.join(user_root, token)) == []                        # danach keiner mehr

    token = wiso_upload.begin(uploading=True)                                   # auch ein Upload, der gleich abgelehnt wird, räumt ihn ab
    folder = os.path.join(user_root, token)
    with monkeypatch.context() as patched:
        patched.setattr(shutil, 'disk_usage', Disk(0))
        with pytest.raises(wiso_upload.UploadNoSpace):
            wiso_upload.store(token, 'client', io.BytesIO(b'abc'), 3)
    assert markers(folder) == []
    token = wiso_upload.begin(uploading=True)
    folder = os.path.join(user_root, token)
    pathlib.Path(folder, wiso_upload.IMPORTING).write_bytes(b'')
    with pytest.raises(wiso_upload.UploadFailed):
        wiso_upload.store(token, 'client', io.BytesIO(b'abc'), 3)
    assert markers(folder) == []


def test_the_marker_of_begin_protects_a_folder_without_a_store_no_longer_than_the_limit(user_root):
    token = wiso_upload.begin(uploading=True)
    folder = os.path.join(user_root, token)
    wiso_upload.sweep()
    assert os.path.isdir(folder)
    marker = os.path.join(folder, wiso_upload.UPLOADING + token)
    old = time.time() - wiso_upload.UPLOAD_STALE_AFTER - 60                      # ``begin``, aber nie ein ``store`` (Prozessabbruch)
    os.utime(marker, (old, old))
    wiso_upload.sweep()
    assert not os.path.exists(folder)


def test_two_begins_at_once_the_folder_of_the_first_survives(user_root, monkeypatch):
    inside, proceed = threading.Event(), threading.Event()
    real = wiso_upload._new_marker

    def slow(folder, name=None):
        inside.set()
        assert proceed.wait(WAIT)
        return real(folder, name)

    monkeypatch.setattr(wiso_upload, '_new_marker', slow)
    tokens = {}
    first, first_outcome = in_thread(lambda: tokens.setdefault('first', wiso_upload.begin(uploading=True)))
    assert inside.wait(WAIT)                                    # der Ordner des ersten steht da, sein Marker noch nicht
    second, second_outcome = in_thread(lambda: tokens.setdefault('second', wiso_upload.begin()))
    second.join(0.3)
    assert second.is_alive()                                    # der zweite wartet auf den Lock: Er räumt nicht zwischen Ordner und Marker
    proceed.set()
    first.join(WAIT)
    second.join(WAIT)

    assert first_outcome.error is None and second_outcome.error is None
    assert sorted(os.listdir(user_root)) == sorted(tokens.values())      # der Ordner des ersten überlebt, solange sein Marker frisch ist
    assert markers(os.path.join(user_root, tokens['first'])) == [wiso_upload.UPLOADING + tokens['first']]


def test_a_begin_between_begin_and_store_of_the_route_does_not_remove_its_folder(server_port, auto_login, monkeypatch):
    """Zwischen ``begin`` und ``store`` der Route beginnt ein anderer Upload (die Anfrage eines zweiten Tabs): Der neue Ordner bleibt."""
    real = wiso_upload.store
    others = []

    def store_after_another_begin(token, slot, rfile, length):
        others.append(wiso_upload.begin())
        return real(token, slot, rfile, length)

    monkeypatch.setattr(wiso_upload, 'store', store_after_another_begin)

    answer = upload_request(server_port, auto_login.csrf, b'abc')

    assert answer.status == 200 and len(others) == 1
    token = json_of(answer)['upload']
    assert sorted(folders()) == sorted([token, others[0]])
    assert read(os.path.join(admin_root(), token, 'DB1.FDB')) == b'abc'


def test_sweep_decides_and_removes_under_one_lock_so_no_marker_falls_in_between(user_root, monkeypatch):
    token = wiso_upload.begin()
    wiso_upload.store(token, 'client', io.BytesIO(b'alt'), 3)                    # ein wartender Upload: ohne Marker
    inside, proceed = threading.Event(), threading.Event()
    real = shutil.rmtree

    def slow_rmtree(path, *args, **kwargs):
        inside.set()
        assert proceed.wait(WAIT)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(wiso_upload.shutil, 'rmtree', slow_rmtree)
    sweeper, _ = in_thread(wiso_upload.sweep)
    assert inside.wait(WAIT)                                    # entschieden: Der Ordner wird entfernt – gleich
    gate = Gate(b'xyz')
    uploader, outcome = in_thread(lambda: wiso_upload.store(token, 'standard', gate, 3))
    try:
        assert not gate.waiting.wait(0.3)                       # der Upload kommt nicht bis zum ersten Byte: Er setzt keinen Marker dazwischen
    finally:
        proceed.set()
        gate.release.set()
        sweeper.join(WAIT)
        uploader.join(WAIT)
    assert isinstance(outcome.error, wiso_upload.UploadFailed)   # danach ist der Ordner weg: ein sauberer Fehler
    assert not os.path.exists(os.path.join(user_root, token))


# ═════════════════════════════════════════════════════════════════════════════
# 2b – der umgekehrte Fall: Import und Upload derselben Kennung
# ═════════════════════════════════════════════════════════════════════════════
def test_an_upload_into_a_folder_with_a_running_import_writes_nothing(user_root):
    token = wiso_upload.begin()
    wiso_upload.store(token, 'client', io.BytesIO(b'alt'), 3)
    wiso_upload.mark_importing(token)
    stream = io.BytesIO(b'neu')

    with pytest.raises(wiso_upload.UploadFailed):
        wiso_upload.store(token, 'client', stream, 3)

    assert stream.tell() == 0                                   # nichts gelesen
    folder = os.path.join(user_root, token)
    assert sorted(os.listdir(folder)) == [wiso_upload.IMPORTING, 'DB1.FDB'] and read(os.path.join(folder, 'DB1.FDB')) == b'alt'


def test_an_import_marker_that_is_too_old_does_not_block_an_upload(user_root):
    token = wiso_upload.begin()
    wiso_upload.store(token, 'client', io.BytesIO(b'alt'), 3)
    wiso_upload.mark_importing(token)
    marker = os.path.join(user_root, token, wiso_upload.IMPORTING)
    old = time.time() - wiso_upload.STALE_AFTER - 60
    os.utime(marker, (old, old))
    wiso_upload.store(token, 'client', io.BytesIO(b'neu'), 3)
    assert read(os.path.join(user_root, token, 'DB1.FDB')) == b'neu'


def test_an_upload_into_a_folder_with_a_running_import_is_500_over_http(server_port, auto_login):
    token = json_of(upload_request(server_port, auto_login.csrf, b'alt'))['upload']
    marker = os.path.join(admin_root(), token, wiso_upload.IMPORTING)
    pathlib.Path(marker).write_bytes(b'')                       # ein Import läuft (frischer Marker)

    answer = upload_request(server_port, auto_login.csrf, b'neu', token=token)

    assert answer.status == 500 and json_of(answer) == {'success': False, 'error': FAILED}
    assert tree_of() == sorted([os.path.join(token, wiso_upload.IMPORTING), os.path.join(token, 'DB1.FDB')])
    assert read(os.path.join(admin_root(), token, 'DB1.FDB')) == b'alt'
    old = time.time() - wiso_upload.STALE_AFTER - 60
    os.utime(marker, (old, old))                                # der Import ist abgebrochen: Der alte Marker schützt nicht mehr
    assert upload_request(server_port, auto_login.csrf, b'neu', token=token).status == 200
    assert read(os.path.join(admin_root(), token, 'DB1.FDB')) == b'neu'


def test_an_import_that_ends_while_an_upload_of_its_token_runs_leaves_nothing_behind(db, tmp_path, user_root):
    fields = uploaded(_fdb(tmp_path))
    token = fields['upload'][0]
    gate = Gate(b'Standardkontenrahmen')
    thread, outcome = in_thread(lambda: wiso_upload.store(token, 'standard', gate, len(b'Standardkontenrahmen')))
    assert gate.waiting.wait(WAIT)                              # der Upload der zweiten Datei steht mitten im Body

    status, location = handlers.handle_wiso_fdb_import(db, fields)       # der Import läuft durch und räumt seinen Ordner ab

    assert query_of(location)['wiso_fdb'] == 'ok' and query(db, 'SELECT COUNT(*) FROM Bookings') == [(2,)]
    gate.release.set()
    thread.join(WAIT)
    assert isinstance(outcome.error, wiso_upload.UploadFailed)  # der Upload endet mit einem Fehler (der Ordner ist weg) …
    assert os.listdir(user_root) == []                          # … und lässt weder Ordner noch Marker noch Teildatei liegen


def test_an_import_that_starts_in_the_middle_of_an_upload_makes_its_rename_fail_and_leaves_the_file(user_root):
    """Die letzte Prüfung vor dem Umbenennen sieht den Marker: Die vorhandene Datei bleibt, wie sie ist (der Import liest sie in zwei
    Schritten und darf nicht erleben, dass ein Upload sie dazwischen ersetzt)."""
    token = wiso_upload.begin()
    wiso_upload.store(token, 'client', io.BytesIO(b'alt'), 3)
    gate = Gate(b'neu')
    thread, outcome = in_thread(lambda: wiso_upload.store(token, 'client', gate, 3))
    assert gate.waiting.wait(WAIT)                              # der Upload steht mitten im Body …
    wiso_upload.mark_importing(token)                           # … der Import beginnt …
    gate.release.set()                                          # … und der Upload erreicht das Umbenennen
    thread.join(WAIT)

    folder = os.path.join(user_root, token)
    assert isinstance(outcome.error, wiso_upload.UploadFailed)
    assert read(os.path.join(folder, 'DB1.FDB')) == b'alt'
    assert sorted(os.listdir(folder)) == [wiso_upload.IMPORTING, 'DB1.FDB']     # keine Teildatei, kein Marker des Uploads


def test_the_last_check_and_the_rename_of_an_upload_happen_under_the_lock_of_the_folders(user_root, monkeypatch):
    token = wiso_upload.begin()
    wiso_upload.store(token, 'client', io.BytesIO(b'alt'), 3)
    renaming, proceed = threading.Event(), threading.Event()
    real = os.replace

    def slow_replace(source, target, *args, **kwargs):
        if str(source).endswith('.part'):
            renaming.set()
            assert proceed.wait(WAIT)
        return real(source, target, *args, **kwargs)

    monkeypatch.setattr(os, 'replace', slow_replace)
    uploader, outcome = in_thread(lambda: wiso_upload.store(token, 'client', io.BytesIO(b'neu'), 3))
    assert renaming.wait(WAIT)                                  # die letzte Prüfung ist bestanden, das Umbenennen steht bevor
    importer, _ = in_thread(lambda: wiso_upload.mark_importing(token))
    importer.join(0.3)
    marker = os.path.join(user_root, token, wiso_upload.IMPORTING)
    try:
        assert importer.is_alive() and not os.path.exists(marker)    # der Import kann nicht zwischen Prüfung und Umbenennen beginnen
    finally:
        proceed.set()
        uploader.join(WAIT)
        importer.join(WAIT)
    assert outcome.error is None and read(os.path.join(user_root, token, 'DB1.FDB')) == b'neu'
    assert os.path.exists(marker)                               # der Import begann danach und sieht die fertige Datei


def test_the_import_marks_the_folder_before_it_asks_for_the_files(db, tmp_path, user_root, monkeypatch):
    fields = uploaded(_fdb(tmp_path))
    marker = os.path.join(user_root, fields['upload'][0], wiso_upload.IMPORTING)
    seen = []
    original = wiso_upload.files
    monkeypatch.setattr(wiso_upload, 'files', lambda asked: seen.append(os.path.exists(marker)) or original(asked))

    status, location = handlers.handle_wiso_fdb_import(db, fields)

    assert query_of(location)['wiso_fdb'] == 'ok' and seen == [True]


def test_an_upload_during_the_import_cannot_change_the_file_between_its_two_steps(db, tmp_path, monkeypatch):
    """Der Import liest die Mandantendatei zweimal (Buchungen, dann Zahlungen): Ein Upload derselben Kennung dazwischen wird abgelehnt,
    beide Schritte lesen dieselben Bytes."""
    fields = uploaded(_fdb(tmp_path))
    token = fields['upload'][0]
    seen, attempts = [], []
    first_step, second_step = type(db).import_wiso_fdb, type(db).link_wiso_invoice_payments

    def importing(self, path, *args, **kwargs):
        seen.append(read(path))
        try:
            wiso_upload.store(token, 'client', io.BytesIO(b'ein anderer Inhalt'), 18)    # ein gleichzeitiger Upload derselben Kennung
        except wiso_upload.UploadFailed:
            attempts.append('abgelehnt')
        return first_step(self, path, *args, **kwargs)

    def paying(self, path, *args, **kwargs):
        seen.append(read(path))
        return second_step(self, path, *args, **kwargs)

    monkeypatch.setattr(type(db), 'import_wiso_fdb', importing)
    monkeypatch.setattr(type(db), 'link_wiso_invoice_payments', paying)

    status, location = handlers.handle_wiso_fdb_import(db, {**fields, 'with_invoices': ['1']})

    assert query_of(location)['wiso_fdb'] == 'ok' and attempts == ['abgelehnt']
    assert len(seen) == 2 and seen[0] == seen[1] and seen[0] != b'ein anderer Inhalt'


# ═════════════════════════════════════════════════════════════════════════════
# 3 – feste Sätze statt Ausnahmetexten
# ═════════════════════════════════════════════════════════════════════════════
def test_the_exceptions_of_wiso_upload_are_only_ever_raised_with_a_fixed_sentence():
    """Keine ``str(exc)``, kein f-String, keine Berechnung: jeder Aufruf der drei Klassen trägt eine Zeichenkette oder eine Konstante."""
    tree = ast.parse(pathlib.Path(wiso_upload.__file__).read_text(encoding='utf-8'))
    names = {'UploadFailed', 'UploadIncomplete', 'UploadNoSpace'}
    calls = [node for node in ast.walk(tree)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in names]
    assert len(calls) >= 7                                      # der Test sieht die Stellen wirklich (begin, Prüfpunkt, store)
    for call in calls:
        assert not call.keywords and len(call.args) == 1, ast.unparse(call)
        (argument,) = call.args
        assert isinstance(argument, (ast.Constant, ast.Name)), ast.unparse(call)
        if isinstance(argument, ast.Constant):
            assert isinstance(argument.value, str), ast.unparse(call)


def _site_begin(monkeypatch, user_root):
    os.makedirs(os.path.dirname(os.path.dirname(user_root)))
    with open(os.path.dirname(user_root), 'w', encoding='utf-8') as handle:       # an der Stelle von upload_tmp liegt eine Datei
        handle.write('Datei statt Ordner')
    return wiso_upload.begin


def _site_temp_file(monkeypatch, user_root):
    token = wiso_upload.begin()
    _no_temp_file(monkeypatch, None)
    return lambda: wiso_upload.store(token, 'client', io.BytesIO(b'abc'), 3)


def _site_read(monkeypatch, user_root):
    token = wiso_upload.begin()

    class Broken:
        def read(self, size):
            raise OSError(errno.EIO, 'Input/output error', SECRET)
    return lambda: wiso_upload.store(token, 'client', Broken(), 10)


def _site_write(monkeypatch, user_root):
    token = wiso_upload.begin()
    _no_rename(monkeypatch, None)
    return lambda: wiso_upload.store(token, 'client', io.BytesIO(b'abc'), 3)


@pytest.mark.parametrize('setup, error', [(_site_begin, wiso_upload.UploadFailed), (_site_temp_file, wiso_upload.UploadFailed),
                                          (_site_read, wiso_upload.UploadIncomplete), (_site_write, wiso_upload.UploadFailed)],
                         ids=['begin', 'Temporaerdatei', 'Lesen', 'Schreiben'])
def test_each_site_raises_a_fixed_sentence_and_hangs_the_cause_on(user_root, monkeypatch, setup, error):
    action = setup(monkeypatch, user_root)
    with pytest.raises(error) as raised:
        action()
    cause = raised.value.__cause__
    assert isinstance(cause, OSError) and str(cause)            # die Ursache ist da – für das Server-Log
    text = str(raised.value)
    assert text and str(cause) not in text and 'Errno' not in text and '/' not in text and '\\' not in text, text


def _http_begin(monkeypatch):
    with open(os.path.join(userctx.DATA_ROOT, 'users', installation.ADMIN, 'upload_tmp'), 'w', encoding='utf-8') as handle:
        handle.write('Datei statt Ordner')
    return ['upload_tmp']                                       # die Ursache nennt den echten Pfad


def _http_temp_file(monkeypatch):
    _no_temp_file(monkeypatch, None)
    return ['geheim', 'No space left on device']


def _http_read(monkeypatch):
    real = wiso_upload.store

    class Broken:
        def read(self, size):
            raise OSError(errno.EIO, 'Input/output error', SECRET)
    monkeypatch.setattr(wiso_upload, 'store', lambda token, slot, rfile, length: real(token, slot, Broken(), length))
    return ['geheim', 'Input/output error']


def _http_write(monkeypatch):
    _no_rename(monkeypatch, None)
    return ['geheim', 'Invalid cross-device link']


@pytest.mark.parametrize('setup, status, sentence', [(_http_begin, 500, FAILED), (_http_temp_file, 500, FAILED),
                                                     (_http_read, 400, INVALID), (_http_write, 500, FAILED)],
                         ids=['begin', 'Temporaerdatei', 'Lesen', 'Schreiben'])
def test_a_forced_os_error_at_each_site_names_neither_path_nor_text_in_the_answer_but_in_the_log(
        server_port, auto_login, monkeypatch, capsys, setup, status, sentence):
    in_log = setup(monkeypatch)

    answer = upload_request(server_port, auto_login.csrf, b'abcde')

    assert answer.status == status and json_of(answer) == {'success': False, 'error': sentence}
    shown = answer.text + str(answer.headers)
    for fragment in in_log + ['Errno', 'upload_tmp', 'geheim', userctx.DATA_ROOT]:
        assert fragment not in shown, fragment
    logged = capsys.readouterr().err
    for fragment in in_log:
        assert fragment in logged, fragment                     # der volle Fehler steht im Server-Log
    assert folders() == [] and tree_of() == []                  # der neu angelegte Ordner ist weg
    assert get(server_port, '/about').status == 200


# ═════════════════════════════════════════════════════════════════════════════
# 4 – die Fehlerliste des Imports: je Datei eine Zeile, der Name einmal, kein Ausnahmetext
# ═════════════════════════════════════════════════════════════════════════════
def _result():
    with open(os.path.join(userctx.user_data_dir(), 'wiso_fdb_result.json'), encoding='utf-8') as handle:
        return json.load(handle)


def _builder_file(tmp_path, change):
    builder = FdbBuilder()
    builder.table('T', [Column('ID', LONG, 4)]).add(ID=1)
    raw = bytearray(builder.build())
    change(raw)
    path = tmp_path / 'geaendert.fdb'
    path.write_bytes(bytes(raw))
    return path


def _garbage(tmp_path):
    path = tmp_path / 'kaputt.fdb'
    path.write_bytes(b'kein Firebird, nur Text' * 200)
    return path


def _encrypted(tmp_path):
    def change(raw):
        raw[42] = 0x12 | 0x40                                   # hdr_encrypted
    return _builder_file(tmp_path, change)


def _other_version(tmp_path):
    return _builder_file(tmp_path, lambda raw: struct.pack_into('<H', raw, 18, 13))


@pytest.mark.parametrize('make, reason', [(_garbage, 'keine Firebird-Datei'), (_encrypted, 'Datenbank ist verschlüsselt'),
                                          (_other_version, 'ODS 13, unterstützt wird nur 12')],
                         ids=['kein-Firebird', 'verschluesselt', 'andere-ODS-Version'])
def test_an_unreadable_file_gets_one_line_with_its_name_once(db, tmp_path, make, reason):
    fields = uploaded(make(tmp_path))
    status, location = handlers.handle_wiso_fdb_import(db, fields)

    errors = _result()['errors']
    assert errors == [f'DB1.FDB: {reason}'] and errors[0].count('DB1.FDB') == 1
    assert location == f'/miscellaneous?wiso_fdb=error&msg={quote(handlers.WISO_FDB_UNREADABLE)}'


def test_the_database_layer_names_the_file_without_its_directory(db, tmp_path):
    result = db.import_wiso_fdb(str(_garbage(tmp_path)))
    assert result['errors'] == ['kaputt.fdb: keine Firebird-Datei'] and result['unreadable'] is True
    assert str(tmp_path) not in json.dumps(result)


def test_the_payment_step_gives_the_same_line(db, tmp_path):
    result = db.link_wiso_invoice_payments(str(_garbage(tmp_path)))
    assert result['errors'] == ['kaputt.fdb: keine Firebird-Datei']


def _raising(error):
    def constructor(*args, **kwargs):
        raise error()
    return constructor


ERRORS = [
    pytest.param(lambda: OSError(errno.EACCES, 'Permission denied', '/geheim/upload_tmp/DB1.FDB'), ['geheim', 'Permission denied'], id='OSError-mit-Pfad'),
    pytest.param(lambda: struct.error('unpack requires a buffer bei /geheim/pfad'), ['geheim', 'unpack requires'], id='Lesefehler'),
    pytest.param(lambda: UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte /geheim'), ['invalid start byte'], id='Dekodierfehler'),
]


@pytest.mark.parametrize('make_error, in_log', ERRORS)
def test_any_other_error_in_reading_the_file_gives_the_fixed_sentence(db, tmp_path, monkeypatch, capsys, make_error, in_log):
    fields = uploaded(_fdb(tmp_path))
    monkeypatch.setattr(importers.wiso_fdb, 'WisoDatabase', _raising(make_error))

    status, location = handlers.handle_wiso_fdb_import(db, fields)

    stored = json.dumps(_result(), ensure_ascii=False)
    assert _result()['errors'] == [f'DB1.FDB: {wiso_fdb_import.FILE_UNREADABLE}']
    assert location == f'/miscellaneous?wiso_fdb=error&msg={quote(handlers.WISO_FDB_UNREADABLE)}'
    logged = capsys.readouterr().err
    for fragment in in_log:
        assert fragment not in stored and fragment not in location, fragment      # nie in Ergebnis oder Weiterleitung …
        assert fragment in logged, fragment                                       # … aber im Server-Log


def test_the_payment_step_gives_the_fixed_sentence_for_any_other_error(db, tmp_path, monkeypatch, capsys):
    path = _fdb(tmp_path)
    monkeypatch.setattr(importers.wiso_fdb, 'WisoDatabase', _raising(lambda: OSError(errno.EIO, 'Input/output error', '/geheim/a.fdb')))
    result = db.link_wiso_invoice_payments(str(path))
    assert result['errors'] == [f'a.fdb: {wiso_fdb_import.FILE_UNREADABLE}']
    assert 'Input/output error' in capsys.readouterr().err


def _customer(number, name='Erfunden GmbH'):
    return SimpleNamespace(number=number, entity_type='company', display_name=name, email='', phone='', notes='', address_line1='',
                           street='', postal_code='', city='', country='DE', company_name=name, vat_id='', first_name='', last_name='')


def test_a_customer_that_cannot_be_imported_is_named_without_the_text_of_the_error(db, monkeypatch, capsys):
    def failing(self, **kwargs):
        raise RuntimeError('Platte voll bei /geheim/pfad')
    monkeypatch.setattr(type(db), 'insert_contact', failing)
    result = {'errors': [], 'customers': 0}

    db._insert_wiso_customers([_customer(10001)], result)

    assert result['errors'] == [f'Kunde 10001 (Erfunden GmbH): {wiso_fdb_import.CUSTOMER_FAILED}'] and result['customers'] == 0
    assert 'Platte voll bei /geheim/pfad' in capsys.readouterr().err


def test_a_customer_refused_by_the_contacts_keeps_the_plain_text_of_its_own_class(db, monkeypatch):
    def refusing(self, **kwargs):
        raise wiso_fdb_import.ContactRefused('Das Kürzel ist schon vergeben.')
    monkeypatch.setattr(type(db), 'insert_contact', refusing)
    result = {'errors': [], 'customers': 0}
    db._insert_wiso_customers([_customer(10002)], result)
    assert result['errors'] == ['Kunde 10002 (Erfunden GmbH): Das Kürzel ist schon vergeben.']


def test_a_payment_that_cannot_be_linked_gives_the_fixed_sentence(db, monkeypatch, capsys):
    db.insert_invoice({
        'invoice_number': 'W-1', 'invoice_date': '2026-01-01', 'seller_name': 'Vera Verkäufer', 'seller_company': 'Verkäufer GmbH',
        'buyer_name': 'Kim Käufer', 'buyer_company': 'Käufer AG', 'tax_rate': 0.19, 'sum_net': 100.0, 'tax_amount': 19.0,
        'sum_gross': 119.0, 'amount_due': 119.0, 'status': 'sent'})
    execute(db, "INSERT INTO Bookings (DateBooking, Amount, BookingType, SourceGroup) VALUES ('2026-01-02', 1190000, 'entry', 'G1')")
    data = SimpleNamespace(invoices=[SimpleNamespace(source_id=7, number='W-1', sum_gross=119.0)],
                           bookings=[SimpleNamespace(source_id=None, invoice_id=7, account=1460, counter_account=10000, group='G1', amount=119.0,
                                                     date='2026-01-02', bank_line=None)])

    def failing(self, *args):
        raise ValueError('Booking 1 is already linked to invoice 1 in /geheim/pfad')
    monkeypatch.setattr(type(db), '_link_payment', failing)
    result = {'payments_linked': 0, 'payments_added': [], 'payment_warnings': [], 'errors': []}

    db._link_wiso_invoice_payments(data, result)

    assert result['payment_warnings'] == [f'Rechnung W-1: {wiso_fdb_import.PAYMENT_FAILED}'] and result['payments_linked'] == 0
    assert 'is already linked to invoice 1 in /geheim/pfad' in capsys.readouterr().err
