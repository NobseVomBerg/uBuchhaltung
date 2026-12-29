# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die Verbindungen des Web-Servers (``WebServer``): wie viele er zugleich hält, wer bei einer Flut Platz macht und wie er endet.

``ThreadingHTTPServer`` nimmt jede Verbindung an und gibt ihr einen eigenen Thread, auch wenn der Client nur verbindet und schweigt. Ohne Grenze belegen genug
davon alle Dateien, die der Prozess offen haben darf: Dann scheitert ``accept()`` in einer Schleife, und der Server antwortet niemandem mehr.

Darum hält er höchstens ``limit`` Verbindungen. Ist die Grenze erreicht, macht für jede neue die Platz, die am längsten wartet. Es warten alle Verbindungen, auf denen
gerade keine Anfrage eines angemeldeten Benutzers läuft: ohne Anfrage (jeder Browser lässt Verbindungen offen und baut bei Bedarf eine neue auf), mit einer halben
oder mit einer ohne Anmeldung. Eine laufende Anfrage eines angemeldeten Benutzers bricht der Server nie ab (``claim``/``release``, ``app.SimpleWebServer``); tragen
alle Plätze so eine, weist er die neue Verbindung ab.

Geschlossen wird mit ``shutdown()``, nie mit ``close()``: Der Thread der Verbindung liest vielleicht gerade daraus; er sieht das Ende und räumt selbst auf.
"""
import contextlib
import errno
import signal
import socket
import threading
import time
from http.server import ThreadingHTTPServer

MAX_CONNECTIONS = 128         # mehr braucht auch ein Büro nicht: Ein Browser hält höchstens sechs
MIN_CONNECTIONS = 16
FILES_PER_CONNECTION = 4      # Socket, Datenbank und ihr Journal, eine Datei, die gesendet wird
FILES_IN_RESERVE = 40         # Protokolle, Kindprozesse, Bibliotheken
PAUSE = 0.1                   # Sekunden, die der Server wartet, wenn sich keine Verbindung mehr öffnen lässt
REPORT_EVERY = 60             # Sekunden zwischen zwei Zeilen im Log
_EXHAUSTED = frozenset({errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM})


def _now():
    """Die Uhr der Verbindungen. Eigene Stelle, damit ein Test sie stellen kann."""
    return time.monotonic()


def connection_limit():
    """So viele Verbindungen hält der Server zugleich: ``MAX_CONNECTIONS``, weniger, wenn der Prozess nur wenige Dateien offen haben darf (macOS: 256)."""
    try:
        import resource
    except ImportError:                       # Windows kennt diese Grenze nicht
        return MAX_CONNECTIONS
    files = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    if files == resource.RLIM_INFINITY:
        return MAX_CONNECTIONS
    return max(MIN_CONNECTIONS, min(MAX_CONNECTIONS, (files - FILES_IN_RESERVE) // FILES_PER_CONNECTION))


class _Connection:
    """Was der Server über eine Verbindung weiß: wartet sie (``claimed`` falsch) und seit wann (``since``), hat er sie aufgegeben (``dismissed``)?"""
    __slots__ = ('since', 'claimed', 'dismissed')

    def __init__(self):
        self.since = _now()
        self.claimed = False
        self.dismissed = False


class _Stopped(Exception):
    """Beendet ``serve_forever`` auf Wunsch (``StopRequest``)."""


class WebServer(ThreadingHTTPServer):
    """``ThreadingHTTPServer`` mit einer Obergrenze für Verbindungen und einem geordneten Ende (``StopRequest``, ``finish_requests``)."""

    stop = None                                            # das ``StopRequest``, dem dieser Server folgt

    def __init__(self, address, handler, bind_and_activate=True):
        self.limit = connection_limit()
        self._state = threading.Condition()                # schützt alles hier; geweckt wird, wer auf das Ende der laufenden Anfragen wartet
        self._connections = {}                             # Socket → _Connection, vom Annehmen bis zum Schließen
        self._stopping = False
        self._reported = None
        super().__init__(address, handler, bind_and_activate=bind_and_activate)

    # ── Annehmen ─────────────────────────────────────────────────────────────
    def get_request(self):
        """Lässt sich keine Verbindung mehr öffnen (keine Dateien, kein Speicher), macht die Platz, die am längsten wartet. Die kurze Pause gibt ihrem Thread die
        Zeit dazu – ohne sie drehte der Server in einer Schleife."""
        try:
            return super().get_request()
        except OSError as failure:
            if failure.errno in _EXHAUSTED:
                with self._state:
                    self._dismiss_longest_waiting()
                    self._report()
                time.sleep(PAUSE)
            raise

    def process_request(self, request, client_address):
        with self._state:
            accepted = True
            if sum(not connection.dismissed for connection in self._connections.values()) >= self.limit:
                accepted = self._dismiss_longest_waiting()
                self._report()
            if accepted:
                self._connections[request] = _Connection()
        if accepted:
            super().process_request(request, client_address)
        else:
            self.shutdown_request(request)

    def close_request(self, request):
        with self._state:                                  # unter der Sperre: ``_dismiss`` trifft nie eine Nummer, die das System schon neu vergeben hat
            self._connections.pop(request, None)
            super().close_request(request)
            self._state.notify_all()

    def _dismiss_longest_waiting(self):
        """Die Verbindung aufgeben, die am längsten wartet; ``False``, wenn keine wartet. Nur mit ``_state``."""
        waiting = [(connection.since, number, request) for number, (request, connection) in enumerate(self._connections.items())
                   if not connection.claimed and not connection.dismissed]
        if not waiting:
            return False
        self._dismiss(min(waiting)[2])
        return True

    def _dismiss(self, request):
        """Eine Verbindung aufgeben: Ihr Thread liest danach nur noch das Ende. Nur mit ``_state``."""
        self._connections[request].dismissed = True
        try:
            socket.socket.shutdown(request, socket.SHUT_RDWR)       # am TLS vorbei: ``SSLSocket.shutdown`` nähme dem lesenden Thread sein TLS-Objekt weg
        except OSError:                                             # schon getrennt
            pass

    def _report(self):
        """Eine Flut im Log nennen, höchstens einmal in ``REPORT_EVERY`` Sekunden. Nur mit ``_state``."""
        now = _now()
        if self._reported is None or now - self._reported >= REPORT_EVERY:
            self._reported = now
            print(f"Viele Verbindungen zugleich (Grenze: {self.limit}): Der Server schließt die, die am längsten warten.")

    # ── Die Anfrage eines angemeldeten Benutzers ─────────────────────────────
    def claim(self, request):
        """Auf der Verbindung läuft jetzt die Anfrage eines angemeldeten Benutzers: Bis ``release`` gibt der Server sie nicht auf. ``False``, wenn er das eben schon
        getan hat – dann darf die Anfrage nicht ausgeführt werden, ihre Antwort käme nicht an."""
        with self._state:
            connection = self._connections.get(request)
            if connection is None or connection.dismissed:
                return False
            connection.claimed = True
            return True

    def release(self, request):
        """Die Anfrage ist beantwortet, die Verbindung wartet wieder (ohne laufende Anfrage: nichts zu tun)."""
        with self._state:
            connection = self._connections.get(request)
            if connection is None or not connection.claimed:
                return
            connection.claimed = False
            connection.since = _now()
            if self._stopping:
                self._dismiss(request)
            self._state.notify_all()

    # ── Das Ende ─────────────────────────────────────────────────────────────
    def service_actions(self):
        """Läuft in jeder Runde von ``serve_forever``, spätestens nach einer halben Sekunde: Hier, zwischen zwei Verbindungen, endet die Schleife auf Wunsch."""
        super().service_actions()
        if self.stop is not None and self.stop.wanted:
            raise _Stopped

    def finish_requests(self, seconds):
        """Zum Ende: wartende Verbindungen schließen und den laufenden Anfragen angemeldeter Benutzer höchstens ``seconds`` Sekunden geben. ``True``, wenn danach keine
        mehr läuft. Neue Verbindungen nimmt da niemand mehr an (``serve_forever`` ist vorbei)."""
        deadline = time.monotonic() + seconds
        with self._state:
            self._stopping = True
            for request, connection in self._connections.items():
                if not connection.claimed and not connection.dismissed:
                    self._dismiss(request)
            while any(connection.claimed for connection in self._connections.values()):
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._state.wait(left)
        return True


class StopRequest:
    """Der Wunsch, den Server zu beenden: SIGTERM (``docker stop``, systemd) oder Strg+C.

    Das Signal merkt ihn nur; die Schleife, die Verbindungen annimmt, sieht nach und endet an einer festen Stelle (``WebServer.service_actions``). Eine Ausnahme aus dem
    Signal träfe den Hauptthread irgendwo – auch in dem Augenblick, in dem er einer neuen Verbindung ihren Thread gegeben hat, und dann schlösse er sie unter einer
    laufenden Anfrage. Erst ein zweites Signal bricht sofort ab (``KeyboardInterrupt``).

    ``main.py`` hört auf SIGTERM, bevor es etwas anderes tut: Im Container ist Python der erste Prozess, und dem geht ein Signal ohne eigene Behandlung verloren –
    Docker bräche ihn nach zehn Sekunden hart ab. Kommt es während des Starts, läuft der zu Ende (ein Umzug bricht nie mittendrin ab), und der Server nimmt danach
    keine Verbindung mehr an."""

    def __init__(self):
        self.wanted = False
        self._before = {}

    def watch(self, *signals):
        """Auf diese Signale hören. Das geht nur im Hauptthread; woanders (Tests) geschieht nichts."""
        if threading.current_thread() is threading.main_thread():
            for number in signals:
                self._before.setdefault(number, signal.getsignal(number))
                signal.signal(number, self._ask)

    def unwatch(self):
        """Die Signale wirken wieder wie vor ``watch``."""
        while self._before:
            number, before = self._before.popitem()
            signal.signal(number, signal.SIG_DFL if before is None else before)        # ``None``: nicht aus Python gesetzt

    def _ask(self, _number, _frame):
        if self.wanted:
            raise KeyboardInterrupt
        self.wanted = True

    def serve(self, httpd):
        """``httpd`` Verbindungen annehmen lassen, bis jemand das Ende will."""
        httpd.stop = self
        if not self.wanted:
            with contextlib.suppress(_Stopped):
                httpd.serve_forever()
