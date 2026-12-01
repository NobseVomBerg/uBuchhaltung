# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Datei eines Belegs und die Sperre des Datenverzeichnisses (``GET /receipts/file``, ``_SELF_LOCKING_ROUTES``).

Eine Wiederherstellung ersetzt den Datenordner, in dem die Belege liegen: Wer eine Datei öffnet, während sie läuft, läse halb ersetzte Dateien – die Route
nimmt deshalb die Lesesperre (``dirlock.shared``), aber nur zum Nachschlagen des Belegs und zum Öffnen der Datei. Gesendet wird danach aus dem offenen
Deskriptor ohne die Sperre: Eine große Datei oder ein langsamer Client hielte sonst jede Wiederherstellung auf (sie wartet höchstens 30 Sekunden auf laufende
Anfragen und lehnt dann ab). Läuft eine Wiederherstellung schon, ist die Antwort wie bei jeder anderen Anfrage 503 mit ``Retry-After``.

Wo sich eine geöffnete Datei nicht ersetzen lässt (``server.app._SEND_RECEIPT_UNDER_LOCK``, unter Windows wahr), bleibt die Sperre bis zum Ende des
Sendens gehalten: Die Wiederherstellung wartet dann auf das Senden und lehnt nach ihrer Frist ab, ohne etwas zu ändern. Die Tests setzen die Konstante
selbst, damit sie auf jedem System dasselbe prüfen.

Alle Namen und Inhalte sind erfundene Testwerte.
"""
import contextlib
import socket

import pytest

from server import app as server_app
from server import backup as backup_mod
from server import dirlock, receipt_files
from tests.http_client import FOREIGN_ORIGIN, TIMEOUT, get, own_origin, post
from tests.test_dirlock import exclusive_held
from tests.test_receipt_file import DAY, PDF, add, admin_dir, put_sparse, url


def readers():
    """Die Zahl der Anfragen, die gerade unter der Lesesperre des Datenverzeichnisses laufen."""
    return dirlock._state_of(admin_dir())[1].readers


SIZE = 16 * 1024 ** 2


@contextlib.contextmanager
def started_download(port, login, size=SIZE):
    """Ein Client lädt einen Beleg von ``size`` Bytes und liest nur die Köpfe: Der Server sendet noch. Liefert ``(Socket, schon gelesene Bytes)``."""
    put_sparse('Belege/2026/26B001_gross.bin', size)
    login.db.insert_receipt('26B001', DAY, 'gross.bin', 'Belege/2026/26B001_gross.bin', '')
    receipt = login.db.fetch_receipts()[-1][0]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)                                     # ein Client, der kaum etwas aufnimmt
    sock.settimeout(TIMEOUT)
    sock.connect(('127.0.0.1', port))
    try:
        sock.sendall(f'GET {url(receipt)} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n'.encode())
        buffer = b''
        while b'\r\n\r\n' not in buffer:
            buffer += sock.recv(4096)
        head, _, rest = buffer.partition(b'\r\n\r\n')
        assert head.startswith(b'HTTP/1.1 200') and f'Content-Length: {size}'.encode() in head
        assert len(rest) < size                                                                    # der Server sendet noch: der Client hat nur die Köpfe gelesen
        yield sock, len(rest)
    finally:
        sock.close()


def read_to_the_end(sock, received, size=SIZE):
    while received < size:
        block = sock.recv(256 * 1024)
        assert block, 'die Antwort endete vor der Länge im Kopf'
        received += len(block)
    assert received == size


def test_sending_a_receipt_does_not_hold_back_a_restore(server_port, auto_login, monkeypatch):
    monkeypatch.setattr(server_app, '_SEND_RECEIPT_UNDER_LOCK', False)
    with started_download(server_port, auto_login) as (sock, received):
        # Die Wiederherstellung bekommt die ausschließliche Sperre sofort (mit 2 s Geduld; mit der Sperre des Sendens wäre es ``WAIT_REFUSED``) …
        with dirlock.exclusive(admin_dir(), timeout=2):
            # … und das Senden läuft währenddessen zu Ende: Die Sperre betrifft nur neue Anfragen
            read_to_the_end(sock, received)


def test_where_an_open_file_cannot_be_replaced_a_restore_waits_for_the_end_of_the_sending(server_port, auto_login, monkeypatch):
    monkeypatch.setattr(server_app, '_SEND_RECEIPT_UNDER_LOCK', True)
    with started_download(server_port, auto_login) as (sock, received):
        assert readers() == 1                                                                      # die Anfrage hält die Sperre, solange sie sendet
        with pytest.raises(dirlock.DirBusy) as refused:
            with dirlock.exclusive(admin_dir(), timeout=0.3):
                pytest.fail('die Wiederherstellung bekam die Sperre, während der Server noch sendet')
        assert str(refused.value) == dirlock.WAIT_REFUSED                                          # abgelehnt, ohne etwas zu ändern
        read_to_the_end(sock, received)
    with dirlock.exclusive(admin_dir(), timeout=2):                                                # nach dem Ende des Sendens ist die Sperre frei
        assert readers() == 0


@pytest.mark.parametrize('under_lock', [False, True])
def test_a_lookup_that_sends_no_file_gives_the_lock_back_before_it_answers(server_port, auto_login, monkeypatch, under_lock):
    """Unbekannter Beleg, Beleg ohne Datei, Fehler beim Öffnen: Die Antwort kommt in jedem Fall ohne die Lesesperre – auch dort, wo gesendet wird, solange sie
    gehalten bleibt (``_SEND_RECEIPT_UNDER_LOCK``)."""
    monkeypatch.setattr(server_app, '_SEND_RECEIPT_UNDER_LOCK', under_lock)
    auto_login.db.insert_receipt('26B002', DAY, 'ohne.pdf', '', '')
    without_file = auto_login.db.fetch_receipts()[-1][0]
    broken = add(auto_login.db, 'Belege/2026/26B003_a.pdf', PDF)
    answered = []
    real_respond, real_open = server_app.SimpleWebServer.respond, receipt_files.open_receipt

    def responding(self, status, *args, **kwargs):
        answered.append((status, readers()))                                                       # die Anfragen unter der Sperre, während geantwortet wird
        return real_respond(self, status, *args, **kwargs)

    def opening(path, log=True):
        if path.endswith('26B003_a.pdf'):
            raise OSError('Lesefehler (Test)')
        return real_open(path, log)
    monkeypatch.setattr(server_app.SimpleWebServer, 'respond', responding)
    monkeypatch.setattr(receipt_files, 'open_receipt', opening)
    statuses = [get(server_port, url(receipt)).status for receipt in (99999, without_file, broken)]
    assert statuses == [404, 404, 500]
    assert answered == [(404, 0), (404, 0), (500, 0)]
    with dirlock.exclusive(admin_dir(), timeout=2):
        assert readers() == 0


@pytest.mark.parametrize('under_lock, readers_while_sending', [
    pytest.param(False, 0, id='gesendet-ohne-die-Sperre'),
    pytest.param(True, 1, id='gesendet-unter-der-Sperre-wo-eine-offene-Datei-nicht-zu-ersetzen-ist'),
])
def test_the_lock_covers_the_lookup_and_the_opening_and_the_sending_only_if_the_setting_says_so(
        server_port, auto_login, monkeypatch, under_lock, readers_while_sending):
    monkeypatch.setattr(server_app, '_SEND_RECEIPT_UNDER_LOCK', under_lock)
    receipt = add(auto_login.db, 'Belege/2026/26B001_a.pdf', PDF * 50)
    seen = {}
    real_open, real_copy = receipt_files.open_receipt, backup_mod.copy_to

    def opening(path, log=True):
        seen['opening'] = readers()
        return real_open(path, log)

    def sending(source, size, write, chunk=backup_mod.DOWNLOAD_CHUNK):
        seen['sending'] = readers()
        return real_copy(source, size, write, chunk)
    monkeypatch.setattr(receipt_files, 'open_receipt', opening)
    monkeypatch.setattr(backup_mod, 'copy_to', sending)
    resp = get(server_port, url(receipt))
    assert resp.status == 200 and resp.body == PDF * 50
    assert seen == {'opening': 1, 'sending': readers_while_sending}                                # geöffnet unter der Sperre, gesendet nur dort mit ihr
    with dirlock.exclusive(admin_dir(), timeout=2):                                                # danach ist sie in beiden Fällen frei
        assert readers() == 0


def test_a_receipt_is_not_opened_while_a_restore_runs(server_port, auto_login, monkeypatch):
    receipt = add(auto_login.db, 'Belege/2026/26B001_a.pdf', b'%PDF-1.4 inhalt')
    opened = []
    real_open = receipt_files.open_receipt
    monkeypatch.setattr(receipt_files, 'open_receipt', lambda path, log=True: opened.append(path) or real_open(path, log))
    with exclusive_held(admin_dir()):
        busy = get(server_port, url(receipt))
        assert busy.status == 503 and busy.headers['Retry-After'] == str(dirlock.RETRY_AFTER_SECONDS)
        assert busy.text == dirlock.RESTORE_RUNNING and busy.headers['Content-Type'] == 'text/plain; charset=utf-8'
        assert b'inhalt' not in busy.body and opened == []                                         # nichts wurde geöffnet
    assert get(server_port, url(receipt)).body == b'%PDF-1.4 inhalt'                              # danach geht es wieder
    assert len(opened) == 1


def test_receipt_file_keeps_no_store_and_origin_check(server_port, auto_login):
    receipt = add(auto_login.db, 'Belege/2026/26B001_a.pdf', b'%PDF-1.4 inhalt')
    auto_login.db.insert_receipt('26B002', DAY, 'ohne.pdf', '', '')
    without_file = auto_login.db.fetch_receipts()[-1][0]
    for headers in ({'Sec-Fetch-Site': 'cross-site'}, {'Sec-Fetch-Site': 'same-site'}, {'Origin': FOREIGN_ORIGIN}):
        resp = get(server_port, url(receipt), headers)
        assert resp.status == 403 and resp.text == receipt_files.FOREIGN and b'inhalt' not in resp.body, headers
        assert resp.headers['Cache-Control'] == 'no-store'
    for headers in ({}, {'Sec-Fetch-Site': 'same-origin'}, {'Origin': own_origin(server_port)}):
        resp = get(server_port, url(receipt), headers)
        assert resp.status == 200 and resp.body == b'%PDF-1.4 inhalt' and resp.headers['Cache-Control'] == 'no-store'
    missing = get(server_port, url(99999))
    assert missing.status == 404 and missing.text == receipt_files.NOT_FOUND and missing.headers['Cache-Control'] == 'no-store'
    empty = get(server_port, url(without_file))
    assert empty.status == 404 and empty.text == receipt_files.NO_FILE and empty.headers['Cache-Control'] == 'no-store'
    with exclusive_held(admin_dir()):
        assert get(server_port, url(receipt)).headers['Cache-Control'] == 'no-store'               # auch die 503 kommt nie aus einem Zwischenspeicher


def test_the_route_takes_the_lock_itself_and_is_no_open_file():
    assert '/receipts/file' in server_app._SELF_LOCKING_ROUTES and '/receipts/file' in server_app._LOCK_FREE_ROUTES
    assert '/receipts/file' not in server_app._OPEN_STATIC_ROUTES                                   # ohne Anmeldung nie erreichbar


def test_a_post_to_the_address_is_not_exempt_from_the_lock(server_port, auto_login):
    """Die Ausnahme gilt nur für GET: Ein POST an dieselbe Adresse läuft wie jede Anfrage unter der Sperre."""
    with exclusive_held(admin_dir()):
        resp = post(server_port, '/receipts/file?id=1', headers={'Origin': own_origin(server_port)}, csrf=auto_login.csrf)
    assert resp.status == 503 and 'Retry-After' in resp.headers
