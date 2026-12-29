# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Wie viele Verbindungen der Server zugleich hält, wer bei einer Flut Platz macht und wie er endet (``server/connections.py``).

Fehlfall: Jede Verbindung bekam einen Thread, ohne Grenze und schon vor der Anmeldung. Genug stumme Verbindungen belegten alle Dateien, die der Prozess offen haben
darf; dann scheiterte ``accept()`` in einer Endlosschleife, und der Server antwortete niemandem mehr. Jetzt gilt:

* Höchstens ``WebServer.limit`` Verbindungen; die Grenze richtet sich nach den Dateien, die der Prozess offen haben darf.
* Ist sie erreicht, schließt der Server die Verbindung, die am längsten wartet: ohne Anfrage, mit einer halben oder mit einer ohne Anmeldung. Die laufende Anfrage eines
  angemeldeten Benutzers bricht er nie ab; laufen nur noch solche, wird die neue Verbindung abgewiesen.
* Eine Anfrage auf einer Verbindung, die der Server gerade aufgegeben hat, wird nicht ausgeführt: Ihre Antwort käme nicht an.
* Zum Ende (SIGTERM, Strg+C) bekommen laufende Anfragen Zeit, wartende Verbindungen nicht.

Die Tests setzen die Grenze klein und warten auf Ereignisse mit großzügiger Frist. Namen und Inhalte sind erfundene Testwerte.
"""
import contextlib
import errno
import os
import shutil
import signal
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import auth
import userctx
from server import app as server_app
from server import connections
from tests import installation
from tests.conftest import PROJECT_ROOT, _serve, _stop
from tests.http_client import get

WAIT = 20                   # Sekunden, die ein Test auf ein Ereignis wartet, bevor er scheitert
REQUEST = b'GET /login HTTP/1.1\r\nHost: localhost\r\n\r\n'


@pytest.fixture
def small(monkeypatch):
    """Ein laufender Server mit Platz für drei Verbindungen: ``.port``, ``.httpd``."""
    monkeypatch.setattr(server_app.SimpleWebServer, 'log_message', lambda *args, **kwargs: None)
    httpd = server_app.build_server('127.0.0.1', 0)
    httpd.limit = 3
    thread = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(port=httpd.server_address[1], httpd=httpd)
    finally:
        _stop(httpd, thread)


class Client:
    """Eine rohe Verbindung: schickt, was der Test will, und sieht, ob der Server sie geschlossen hat."""

    def __init__(self, port, first=b''):
        self.sock = socket.create_connection(('127.0.0.1', port), timeout=WAIT)
        if first:
            self.sock.sendall(first)

    def ask(self, request=REQUEST):
        """Die Statuszeile der Antwort; die Verbindung bleibt danach offen. Leer, wenn der Server sie ohne Antwort schließt."""
        try:
            self.sock.sendall(request)
            head = b''
            while b'\r\n\r\n' not in head:
                part = self.sock.recv(1)
                if not part:
                    return b''
                head += part
            length = int(next(line for line in head.split(b'\r\n') if line.lower().startswith(b'content-length:')).split(b':')[1])
            while length:
                length -= len(self.sock.recv(length))
        except ConnectionError:
            return b''
        return head.split(b'\r\n')[0]

    def closed(self, within=WAIT):
        """Hat der Server die Verbindung geschlossen (innerhalb der Frist)?"""
        self.sock.settimeout(within)
        try:
            return self.sock.recv(1) == b''
        except TimeoutError:
            return False
        except ConnectionError:
            return True


def until(condition, message):
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline, message
        time.sleep(0.005)


def settled(server, count):
    """Warten, bis der Server ``count`` Verbindungen führt, die er nicht aufgegeben hat."""
    until(lambda: sum(not item.dismissed for item in list(server.httpd._connections.values())) == count, f'keine {count} Verbindungen')


# ── Wer Platz macht ──────────────────────────────────────────────────────────
def test_at_the_limit_the_connection_that_waits_longest_gives_way(small):
    silent = [Client(small.port) for _ in range(3)]
    settled(small, 3)
    newcomer = Client(small.port)
    assert newcomer.ask()                                           # die neue wird bedient
    assert silent[0].closed()
    assert not silent[1].closed(0.2) and not silent[2].closed(0.2)
    another = Client(small.port)
    assert another.ask() and silent[1].closed() and not silent[2].closed(0.2)


def test_below_the_limit_nobody_is_sent_away(small):
    silent = [Client(small.port) for _ in range(2)]
    assert Client(small.port).ask()
    assert not any(client.closed(0.2) for client in silent)


def test_a_flood_of_silent_connections_never_keeps_the_server_from_answering(small):
    flood = [Client(small.port) for _ in range(60)]
    for _ in range(5):
        assert Client(small.port).ask()
        flood += [Client(small.port) for _ in range(10)]
    until(lambda: len(small.httpd._connections) <= 3, 'aufgegebene Verbindungen bleiben liegen')


@pytest.mark.parametrize('begun', [b'GET /lo', b'GET /login HTTP/1.1\r\nHost: local', b'POST /login HTTP/1.1\r\nHost: localhost\r\nContent-Length: 500\r\n\r\nusername=a'],
                         ids=['halbe Zeile', 'halbe Köpfe', 'halbes Formular'])
def test_a_request_without_a_login_that_never_ends_gives_way_too(small, begun):
    installation.set_up(auto_login=False)
    slow = [Client(small.port, begun) for _ in range(3)]
    settled(small, 3)
    assert Client(small.port).ask() == b'HTTP/1.1 200 OK'
    assert slow[0].closed()


def test_the_waiting_time_counts_from_the_last_request_of_a_user(small, auto_login):
    """Wer zuerst kam, aber eben noch gearbeitet hat, bleibt; es geht, wer länger nichts getan hat."""
    busy, second, third = Client(small.port), Client(small.port), Client(small.port)
    settled(small, 3)
    assert busy.ask(b'GET /about HTTP/1.1\r\nHost: localhost\r\n\r\n') == b'HTTP/1.1 200 OK'
    until(lambda: not any(item.claimed for item in list(small.httpd._connections.values())), 'die Anfrage endet nicht')
    assert Client(small.port).ask()
    assert second.closed() and not busy.closed(0.2) and not third.closed(0.2)


@pytest.fixture
def held(monkeypatch):
    """Hält jede Anfrage an ``/about`` in der Bearbeitung an, bis ``release`` gesetzt ist; ``running`` zählt sie."""
    state = SimpleNamespace(release=threading.Event(), running=0)
    original = server_app.SimpleWebServer._dispatch_get

    def waiting(self):
        if self.path == '/about':
            state.running += 1
            assert state.release.wait(WAIT)
        return original(self)
    monkeypatch.setattr(server_app.SimpleWebServer, '_dispatch_get', waiting)
    yield state
    state.release.set()


def _start(client, cookie=''):
    client.sock.sendall(b'GET /about HTTP/1.1\r\nHost: localhost\r\n' + (f'Cookie: session={cookie}\r\n' if cookie else '').encode() + b'Connection: close\r\n\r\n')
    return client


@pytest.mark.parametrize('automatic', [True, False], ids=['automatische Anmeldung', 'Sitzung'])
def test_a_running_request_of_a_user_is_never_cut_off(small, held, capsys, automatic):
    installation.set_up(auto_login=automatic)
    cookie = '' if automatic else auth.create_session(installation.ADMIN)
    running = [_start(Client(small.port), cookie) for _ in range(3)]
    until(lambda: held.running == 3, 'die Anfragen laufen nicht')
    turned_away = Client(small.port)
    assert turned_away.closed()                                     # alle Plätze tragen Arbeit: die neue Verbindung geht leer aus
    held.release.set()
    for client in running:
        with client.sock.makefile('rb') as stream:
            assert stream.read().startswith(b'HTTP/1.1 200 OK')
    assert Client(small.port).ask()                                 # danach ist wieder Platz
    assert capsys.readouterr().out.count('Verbindungen zugleich') == 1


def test_a_request_on_a_connection_already_given_up_is_not_carried_out(small, auto_login, monkeypatch):
    """Die Flut trifft die Verbindung, während ihre Anfrage durch den Türsteher geht: Ihre Antwort käme nie an – also geschieht auch nichts."""
    original, done = auth.auto_login_user, threading.Event()

    def overtaken():
        with small.httpd._state:
            for request in list(small.httpd._connections):
                small.httpd._dismiss(request)
        done.set()
        return original()
    before = auto_login.db.fetch_articles()
    monkeypatch.setattr(auth, 'auto_login_user', overtaken)
    body = f'csrf={auto_login.csrf}&name=Papier&unit=St&unit_price=5&tax_rate=19'.encode()
    client = Client(small.port, b'POST /masterdata/articles/add HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/x-www-form-urlencoded\r\n'
                                b'Content-Length: %d\r\n\r\n%s' % (len(body), body))
    assert done.wait(WAIT) and client.closed()
    until(lambda: not small.httpd._connections, 'die Verbindung bleibt liegen')
    assert auto_login.db.fetch_articles() == before


def test_the_same_request_is_carried_out_on_an_ordinary_connection(small, auto_login):
    """Gegenprobe zum Test davor: Es lag an der Verbindung, nicht an der Anfrage."""
    before = len(auto_login.db.fetch_articles())
    body = f'csrf={auto_login.csrf}&name=Papier&unit=St&unit_price=5&tax_rate=19'.encode()
    assert Client(small.port).ask(b'POST /masterdata/articles/add HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/x-www-form-urlencoded\r\n'
                                  b'Content-Length: %d\r\n\r\n%s' % (len(body), body)).startswith(b'HTTP/1.1 303')
    assert len(auto_login.db.fetch_articles()) == before + 1


# ── Die Grenze ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize('files, limit', [(1024, 128), (4096, 128), (256, 54), (300, 65), (100, 16), (10, 16)])
def test_the_limit_follows_the_files_the_process_may_open(monkeypatch, files, limit):
    resource = pytest.importorskip('resource')
    monkeypatch.setattr(resource, 'getrlimit', lambda kind: (files, 10 ** 6))
    assert connections.connection_limit() == limit


def test_without_a_limit_of_the_system_the_fixed_one_applies(monkeypatch):
    resource = pytest.importorskip('resource')
    monkeypatch.setattr(resource, 'getrlimit', lambda kind: (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    assert connections.connection_limit() == connections.MAX_CONNECTIONS == 128
    monkeypatch.setitem(sys.modules, 'resource', None)              # Windows kennt das Modul nicht
    assert connections.connection_limit() == 128


@pytest.mark.parametrize('code', [errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM])
def test_when_no_connection_can_be_opened_the_server_makes_room_and_pauses(small, monkeypatch, code):
    """Statt in einer Schleife zu drehen: eine wartende Verbindung schließen, kurz warten, noch einmal."""
    silent = Client(small.port)
    settled(small, 1)
    original, failures = socketserver.TCPServer.get_request, []

    def exhausted(self):
        if len(failures) < 3:
            failures.append(time.monotonic())
            raise OSError(code, 'keine Dateien mehr')
        return original(self)
    monkeypatch.setattr(socketserver.TCPServer, 'get_request', exhausted)
    assert Client(small.port).ask()
    assert silent.closed()
    assert failures[2] - failures[0] >= 1.8 * connections.PAUSE


def test_another_failure_while_accepting_makes_no_room(small, monkeypatch):
    silent = Client(small.port)
    settled(small, 1)
    original, failures = socketserver.TCPServer.get_request, []

    def aborted(self):
        if not failures:
            failures.append(1)
            raise ConnectionAbortedError(errno.ECONNABORTED, 'abgebrochen')
        return original(self)
    monkeypatch.setattr(socketserver.TCPServer, 'get_request', aborted)
    assert Client(small.port).ask() and not silent.closed(0.2)


def test_the_log_names_a_flood_once_a_minute(small, monkeypatch, capsys):
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(connections, '_now', lambda: clock.now)
    for moment in (1000.0, 1059.0, 1061.0):
        clock.now = moment
        flood = [Client(small.port) for _ in range(8)]
        assert Client(small.port).ask()
        for client in flood:
            client.sock.close()
    lines = [line for line in capsys.readouterr().out.splitlines() if 'Verbindungen zugleich' in line]
    assert lines == ['Viele Verbindungen zugleich (Grenze: 3): Der Server schließt die, die am längsten warten.'] * 2


def test_a_connection_whose_thread_cannot_start_leaves_no_trace(small, monkeypatch, capfd):
    original, failures = threading.Thread.start, []

    def exhausted(self):
        if not failures and getattr(self, '_target', None) == small.httpd.process_request_thread:
            failures.append(1)
            raise RuntimeError("can't start new thread")
        return original(self)
    monkeypatch.setattr(threading.Thread, 'start', exhausted)
    assert Client(small.port).closed() and failures
    until(lambda: not small.httpd._connections, 'die Verbindung bleibt in der Liste')
    assert Client(small.port).ask()


def test_an_ended_connection_leaves_no_trace(small):
    for _ in range(10):
        client = Client(small.port)
        assert client.ask()
        client.sock.close()
    until(lambda: not small.httpd._connections, 'beendete Verbindungen bleiben in der Liste')


def test_with_tls_the_same_holds_whether_the_handshake_came_or_not(tmp_path, monkeypatch, capfd):
    """Eine Verbindung, die nie verhandelt, und eine verhandelte ohne Anfrage machen Platz; ihr Thread endet still, die neue wird bedient."""
    created = subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'key.pem', '-out', 'cert.pem', '-days', '2', '-subj', '/CN=localhost',
                              '-addext', 'subjectAltName=DNS:localhost'], cwd=tmp_path, capture_output=True) if shutil.which('openssl') else None
    if created is None or created.returncode:
        pytest.skip('openssl fehlt')
    monkeypatch.setattr(server_app.SimpleWebServer, 'log_message', lambda *args, **kwargs: None)
    trust = ssl.create_default_context(cafile=str(tmp_path / 'cert.pem'))
    httpd = server_app.build_server('127.0.0.1', 0, str(tmp_path / 'cert.pem'), str(tmp_path / 'key.pem'))
    httpd.limit = 2
    thread = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()

    def connect():
        client = Client(httpd.server_address[1])
        client.sock = trust.wrap_socket(client.sock, server_hostname='localhost')
        return client
    try:
        silent, idle = Client(httpd.server_address[1]), connect()
        third = connect()
        assert third.ask() and silent.closed()                      # erst geht, wer nie verhandelt hat …
        fourth = connect()
        assert fourth.ask() and idle.closed()                       # … dann, wer nichts fragt
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(WAIT)
    assert 'Traceback' not in capfd.readouterr().err


# ── Das Ende ─────────────────────────────────────────────────────────────────
def test_the_end_waits_for_a_running_request_and_for_nothing_else(small, auto_login, held):
    silent, running = Client(small.port), _start(Client(small.port))
    until(lambda: held.running == 1, 'die Anfrage läuft nicht')
    result = []
    ending = threading.Thread(target=lambda: result.append(small.httpd.finish_requests(WAIT)), daemon=True)
    ending.start()
    assert silent.closed()                                          # wer nur wartet, hält das Ende nicht auf
    assert ending.is_alive() and result == []
    held.release.set()
    with running.sock.makefile('rb') as stream:
        assert stream.read().startswith(b'HTTP/1.1 200 OK')
    ending.join(WAIT)
    assert result == [True]


def test_during_the_end_a_connection_closes_after_its_answer(small, auto_login, held):
    """Sonst käme auf ihr die nächste Anfrage, und das Ende zöge sich hin."""
    client = Client(small.port, b'GET /about HTTP/1.1\r\nHost: localhost\r\n\r\n')
    until(lambda: held.running == 1, 'die Anfrage läuft nicht')
    ending = threading.Thread(target=small.httpd.finish_requests, args=(WAIT,), daemon=True)
    ending.start()
    until(lambda: small.httpd._stopping, 'das Ende beginnt nicht')
    held.release.set()
    with client.sock.makefile('rb') as stream:
        assert stream.read().startswith(b'HTTP/1.1 200 OK')         # ``read`` endet erst, wenn der Server schließt – die Anfrage verlangte es nicht
    ending.join(WAIT)
    assert not ending.is_alive()


def test_the_end_does_not_wait_forever(small, auto_login, held):
    _start(Client(small.port))
    until(lambda: held.running == 1, 'die Anfrage läuft nicht')
    started = time.monotonic()
    assert small.httpd.finish_requests(0.3) is False
    assert 0.25 <= time.monotonic() - started < 5


def test_without_a_running_request_the_end_comes_at_once(small, auto_login):
    client = Client(small.port)
    assert client.ask(b'GET /about HTTP/1.1\r\nHost: localhost\r\n\r\n') == b'HTTP/1.1 200 OK'
    started = time.monotonic()
    assert small.httpd.finish_requests(WAIT) is True
    assert client.closed() and time.monotonic() - started < 5


def test_no_request_outlives_the_test_server(monkeypatch):
    """Der Client ist weg, bevor die Anfrage am Türsteher vorbei ist: Der Abbau wartet trotzdem auf sie, sonst griffe sie nach dem Test auf das echte ``data/`` zu."""
    gate, started, roots = server_app.SimpleWebServer._gate, threading.Event(), []

    def slow(self, *args, **kwargs):
        started.set()
        time.sleep(0.2)
        roots.append(userctx.DATA_ROOT)
        return gate(self, *args, **kwargs)
    monkeypatch.setattr(server_app.SimpleWebServer, '_gate', slow)
    httpd, thread = _serve(monkeypatch, tls=False)
    with socket.create_connection(httpd.server_address) as client:
        client.sendall(REQUEST)
        assert started.wait(WAIT)

    _stop(httpd, thread)

    assert roots == [userctx.DATA_ROOT] and not httpd._connections


# ── Das Signal ───────────────────────────────────────────────────────────────
@pytest.fixture
def stop():
    request = connections.StopRequest()
    yield request
    request.unwatch()


def _serve_until_the_signal(stop, httpd):
    """``stop.serve`` im Hauptthread, danach nimmt ``httpd`` nichts mehr an. Endet die Schleife nicht oder wirft das Signal, scheitert der Test: Er hängt nicht und bricht
    auch nicht den ganzen Lauf ab, wie es ein ``KeyboardInterrupt`` täte."""
    late = threading.Event()
    watchdog = threading.Timer(WAIT, lambda: (late.set(), httpd.shutdown()))
    watchdog.start()
    try:
        stop.serve(httpd)
    except KeyboardInterrupt:
        pytest.fail('das Signal wirft eine Ausnahme')
    finally:
        watchdog.cancel()
        httpd.server_close()
    assert not late.is_set(), 'die Schleife endet nicht'


def test_the_signal_ends_the_loop_and_a_second_one_breaks_off(stop):
    httpd = server_app.build_server('127.0.0.1', 0)
    stop.watch(signal.SIGTERM)
    timer = threading.Timer(0.1, signal.raise_signal, args=(signal.SIGTERM,))      # Python behandelt es im Hauptthread – in ``serve_forever``
    timer.start()
    _serve_until_the_signal(stop, httpd)
    timer.join(WAIT)
    assert stop.wanted
    with pytest.raises(KeyboardInterrupt):
        signal.raise_signal(signal.SIGTERM)


def test_a_signal_while_a_connection_is_being_accepted_does_not_close_it(stop, auto_login, held, monkeypatch):
    """Der ungünstigste Augenblick: Der Thread der Verbindung bearbeitet schon ihre Anfrage, der Hauptthread steckt noch im Annehmen."""
    monkeypatch.setattr(server_app.SimpleWebServer, 'log_message', lambda *args, **kwargs: None)
    original = connections.WebServer.process_request

    def interrupted(self, request, client_address):
        original(self, request, client_address)
        until(lambda: held.running == 1, 'die Anfrage läuft nicht')
        signal.raise_signal(signal.SIGTERM)
    monkeypatch.setattr(connections.WebServer, 'process_request', interrupted)
    httpd = server_app.build_server('127.0.0.1', 0)
    client = _start(Client(httpd.server_address[1]))
    stop.watch(signal.SIGTERM)
    _serve_until_the_signal(stop, httpd)
    held.release.set()
    assert httpd.finish_requests(WAIT)
    with client.sock.makefile('rb') as stream:
        assert stream.read().startswith(b'HTTP/1.1 200 OK')


def test_a_signal_during_the_start_keeps_the_server_from_serving(stop):
    stop.watch(signal.SIGTERM)
    signal.raise_signal(signal.SIGTERM)
    served = []
    stop.serve(SimpleNamespace(serve_forever=lambda: served.append(1)))
    assert served == []


def test_afterwards_the_signals_work_as_before(stop):
    before = [signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)]
    stop.watch(signal.SIGTERM)
    stop.watch(signal.SIGTERM, signal.SIGINT)                       # wie ``main.py`` und danach ``run_server``
    assert signal.getsignal(signal.SIGTERM) == signal.getsignal(signal.SIGINT) == stop._ask
    stop.unwatch()
    assert [signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)] == before


def test_outside_the_main_thread_nothing_is_watched(stop):
    before, thread = signal.getsignal(signal.SIGTERM), threading.Thread(target=stop.watch, args=(signal.SIGTERM,))
    thread.start()
    thread.join(WAIT)
    assert signal.getsignal(signal.SIGTERM) == before


# ── Der ganze Server als eigener Prozess ─────────────────────────────────────
def _free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


@contextlib.contextmanager
def running_app(folder, files=None, before=''):
    """``main.py`` als eigener Prozess mit eigenem Datenordner, wahlweise mit höchstens ``files`` offenen Dateien; ``before`` läuft darin vor dem Start. Liefert
    (Prozess, Port)."""
    port = _free_port()
    environment = {**os.environ, 'UBUCHHALTUNG_PORT': str(port), 'UBUCHHALTUNG_HOST': '127.0.0.1', 'PYTHONPATH': PROJECT_ROOT, 'PYTHONUNBUFFERED': '1',
                   'PYTHONDONTWRITEBYTECODE': '1'}

    def limit():
        import resource
        resource.setrlimit(resource.RLIMIT_NOFILE, (files, files))
    code = f"{before}\nimport runpy, sys; sys.argv = ['main.py']; runpy.run_path({os.path.join(PROJECT_ROOT, 'main.py')!r}, run_name='__main__')"
    process = subprocess.Popen([sys.executable, '-c', code], cwd=folder, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding='utf-8', preexec_fn=limit if files else None)
    try:
        def answers():
            assert process.poll() is None, process.stdout.read()
            with contextlib.suppress(OSError):
                return get(port, '/login').status
        until(answers, 'der Server startet nicht')
        yield process, port
    finally:
        process.kill()
        process.wait(WAIT)
        process.stdout.close()


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    """Ein eigener Arbeitsordner mit eingerichteter Installation (``data/`` darin, automatische Anmeldung)."""
    folder = tmp_path / 'app'
    folder.mkdir()
    monkeypatch.setattr(userctx, 'DATA_ROOT', str(folder / 'data'))
    monkeypatch.setattr(auth, 'AUTH_DB', str(folder / 'data' / 'auth.db'))
    installation.set_up()
    installation.open_db(installation.ADMIN)
    return SimpleNamespace(folder=str(folder))


@pytest.mark.skipif(os.name != 'posix', reason='Grenze für offene Dateien nur unter POSIX')
def test_more_silent_connections_than_files_do_not_stop_the_server(prepared):
    with running_app(prepared.folder, files=120) as (_process, port):
        flood = [Client(port) for _ in range(300)]
        started = time.monotonic()
        assert get(port, '/about').status == 200
        assert time.monotonic() - started < 10
        for client in flood:
            client.sock.close()


@pytest.mark.skipif(os.name != 'posix', reason='Signale nur unter POSIX')
@pytest.mark.parametrize('number', [signal.SIGTERM, signal.SIGINT], ids=['docker stop', 'Strg+C'])
def test_the_signal_lets_a_running_request_finish_and_ends_the_process_cleanly(prepared, number):
    """So endet der Container (``docker stop``), ein Dienst unter systemd und ein Lauf im Terminal: Die Anfrage bekommt ihre Antwort, der Prozess endet mit 0."""
    slow = ("import time; from server import app\n"
            "original = app.SimpleWebServer._dispatch_get\n"
            "def dispatch(self):\n"
            "    if self.path == '/about?langsam': print('LÄUFT', flush=True); time.sleep(1.5)\n"
            "    return original(self)\n"
            "app.SimpleWebServer._dispatch_get = dispatch")
    with running_app(prepared.folder, before=slow) as (process, port):
        silent = Client(port)
        client = Client(port, b'GET /about?langsam HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
        while process.stdout.readline().strip() != 'LÄUFT':
            assert process.poll() is None
        process.send_signal(number)
        with client.sock.makefile('rb') as stream:
            answer = stream.read()
        assert answer.startswith(b'HTTP/1.1 200 OK') and answer.rstrip().endswith(b'</html>')
        assert silent.closed()
        assert process.wait(WAIT) == 0
        assert 'Traceback' not in process.stdout.read()


@pytest.mark.skipif(os.name != 'posix', reason='Signale nur unter POSIX')
def test_a_signal_while_main_py_still_moves_data_lets_it_finish_and_then_ends(tmp_path):
    """``docker stop`` während des Umzugs: Er läuft zu Ende, danach dient der Server nicht mehr. Der Umzug schickt sich das Signal hier selbst."""
    code = ("import os, runpy, signal, sys; from server import layout\n"
            "def move(log=print): os.kill(os.getpid(), signal.SIGTERM); print('Umzug fertig')\n"
            f"layout.migrate = move; sys.argv = ['main.py']; runpy.run_path({os.path.join(PROJECT_ROOT, 'main.py')!r}, run_name='__main__')")
    done = subprocess.run([sys.executable, '-c', code], cwd=tmp_path, capture_output=True, text=True, encoding='utf-8', timeout=60,
                          env={**os.environ, 'PYTHONPATH': PROJECT_ROOT, 'PYTHONDONTWRITEBYTECODE': '1', 'UBUCHHALTUNG_PORT': str(_free_port()), 'PYTHONIOENCODING': 'utf-8'})
    assert done.returncode == 0, done.stderr
    assert 'Umzug fertig' in done.stdout and 'Shutting down server.' in done.stdout
