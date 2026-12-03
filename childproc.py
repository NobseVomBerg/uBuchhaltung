# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Kindprozesse mit Grenzen: der Läufer des Servers und die Grenzen, die ein Kind sich selbst setzt.

Eine hochgeladene PDF liest nie der Serverprozess selbst: Die Belegerkennung (``receipt_reading.isolated``) und das Lesen von Kontoauszügen und
Belegdaten (``document_parser.parse_document_isolated``) starten dafür einen Kindprozess. Dieses Modul ist die EINE Stelle für beides.

Elternseite – :func:`run` startet einen Befehl mit Eingabe und gibt ein :class:`Result` zurück, nie einen Text des Kindes:

* hartes Zeitlimit (``timeout``, Sekunden, auch für das Schreiben der Eingabe): danach wird das Kind – unter POSIX seine ganze Prozessgruppe – beendet;
  endet das Kind früher, wird unter POSIX in jedem Fall die Prozessgruppe beendet: Was es gestartet hat und die Rohre hält, überlebt nie;
* stdout wird begrenzt gelesen: Gehalten werden höchstens ``max_output`` Bytes, kommt mehr, wird das Kind beendet (``OUTPUT``) – nie unbegrenzt gepuffert;
  stderr hält höchstens ``STDERR_KEEP`` Bytes (der Rest wird gelesen und verworfen);
* knappe Umgebung (:func:`child_env`): nur die Positivliste ``ENV_NAMES`` aus der Umgebung des Servers – Zugangsdaten für E-Mail, Schlüssel und die
  Einstellungen der App erbt das Kind nicht;
* in jedem Ausgang ist das Kind beendet und eingesammelt (kein Zombie), und keiner der drei Lese- und Schreibfäden läuft weiter.

Kindseite – :func:`limit_memory` und :func:`limit_cpu` setzen unter POSIX ``RLIMIT_AS`` und ``RLIMIT_CPU`` (unter Windows gibt es das Modul ``resource``
nicht: dort schützt allein das Zeitlimit der Elternseite); :func:`peak_memory` nennt den größten Adressraum des Prozesses (Linux), mit dem ein Worker prüft, ob
die Grenze erreicht wurde; :func:`read_header` und :func:`is_timeout` lesen die Kopfzeile, mit der jeder Worker seine Anfrage bekommt (eine JSON-Zeile, danach
die Bytes der Datei bis zum Ende von stdin). :func:`physical_memory` nennt den Arbeitsspeicher des Rechners, wo sich das bestimmen lässt.
"""
import collections
import json
import logging
import math
import os
import signal
import subprocess
import threading
import time

try:
    import resource
except ImportError:                      # Windows
    resource = None

MEMORY_LIMIT = 768 * 1024 * 1024         # Adressraum eines Kindes (POSIX), wenn der Worker keinen eigenen Wert bekommt
CPU_MARGIN = 5                           # Sekunden Rechenzeit über dem Zeitlimit
MAX_HEADER_BYTES = 1024 * 1024           # die Kopfzeile eines Workers ist nie länger
MAX_TIMEOUT = 3600
STDERR_KEEP = 16 * 1024                  # so viel von stderr hält der Läufer (der Rest wird gelesen und verworfen)
READ_CHUNK = 64 * 1024
JOIN_TIMEOUT = 5                         # so lange wartet der Läufer am Ende auf jeden seiner Fäden
POLL_INTERVAL = 0.05                     # so oft sieht der Läufer nach, ob das Kind beendet ist, solange ein Rohr noch offen ist

#: Die Umgebung eines Kindes: genau diese Variablen, soweit der Server sie hat – was Python und seine Benutzer-Pakete zum Start brauchen.
#: PATH, HOME/USERPROFILE/APPDATA/LOCALAPPDATA (der Ordner der Benutzer-Pakete), SYSTEMROOT (ohne startet Python unter Windows nicht), TEMP/TMP/TMPDIR
#: (temporäre Dateien), LANG/LC_ALL/LC_CTYPE (Zeichensatz der Dateinamen), TZ (``datetime.now()`` wie im Server), PYTHONPATH/PYTHONHOME/PYTHONUSERBASE
#: (wo der Interpreter sucht). ``VIRTUAL_ENV`` gehört nicht dazu: Eine virtuelle Umgebung findet Python über ``sys.executable``.
ENV_NAMES = ('PATH', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'SYSTEMROOT', 'TEMP', 'TMP', 'TMPDIR',
             'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ', 'PYTHONPATH', 'PYTHONHOME', 'PYTHONUSERBASE')

# Ausgang eines Laufs (``Result.status``)
OK, TIME, OUTPUT, EXIT, START = 'ok', 'time', 'output', 'exit', 'start'

#: ``status``: ``OK`` (Rückgabecode 0), ``TIME`` (Zeitlimit überschritten), ``OUTPUT`` (mehr als ``max_output`` Bytes auf stdout), ``EXIT`` (Fehlercode oder
#: von einem Signal beendet), ``START`` (der Befehl ließ sich nicht starten). ``stdout``/``stderr``: höchstens die Bytes, die gehalten werden.
Result = collections.namedtuple('Result', 'status returncode stdout stderr')

_NEW_GROUP = {'start_new_session': True} if os.name == 'posix' else {}      # eigene Prozessgruppe: Was das Kind selbst startet, endet mit ihm
_log = logging.getLogger(__name__)


# ── Elternseite ──────────────────────────────────────────────────────────────
def child_env(source=None):
    """Die Umgebung für ein Kind: die Variablen aus ``ENV_NAMES``, die ``source`` (Vorgabe: ``os.environ``) hat – sonst nichts."""
    source = os.environ if source is None else source
    return {name: source[name] for name in ENV_NAMES if name in source}


def _kill(process):
    """Das Kind beenden – unter POSIX seine ganze Prozessgruppe, IMMER, auch wenn das Kind selbst schon beendet ist: Ein Enkel, den es gestartet hat, hielte sonst
    die Rohre offen (und liefe weiter). Gibt es die Gruppe nicht mehr, ist nichts zu tun. Solange ein Mitglied der Gruppe lebt, wird ihre Nummer nicht neu
    vergeben; eine Gruppe ohne Mitglied findet ``killpg`` nicht. Unter Windows gibt es keine Gruppe: Dort endet nur das Kind selbst."""
    try:
        if _NEW_GROUP:
            os.killpg(process.pid, signal.SIGKILL)
        elif process.poll() is None:
            process.kill()
    except ProcessLookupError:
        pass
    except OSError:
        try:
            if process.poll() is None:
                process.kill()
        except OSError:
            pass


def _feed(stream, parts):
    """Die Eingabe in stdin des Kindes schreiben und es schließen. Liest das Kind nicht (mehr), endet das Schreiben still."""
    try:
        for part in parts:
            stream.write(part)
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def _drain(stream, keep, held, on_overflow=None):
    """``stream`` bis zum Ende lesen und höchstens ``keep`` Bytes in ``held`` halten. Mehr Bytes werden ohne ``on_overflow`` gelesen und verworfen; mit
    ``on_overflow`` ruft das erste Byte darüber diese Funktion auf, und das Lesen endet."""
    try:
        while True:
            chunk = stream.read1(READ_CHUNK)
            if not chunk:
                return
            room = keep - len(held)
            if len(chunk) <= room:
                held += chunk
                continue
            held += chunk[:room]
            if on_overflow is not None:
                on_overflow()
                return
    except (OSError, ValueError):
        return


def run(command, parts, timeout, *, max_output, cwd=None, env=None, max_stderr=STDERR_KEEP):
    """``command`` mit der Eingabe ``parts`` (eine Folge von Bytes, nacheinander geschrieben) starten und ihr Ergebnis lesen.

    ``timeout``: Sekunden, hart – so lange darf der ganze Lauf höchstens dauern (Start, Schreiben, Lesen). ``max_output``: so viele Bytes von stdout werden
    höchstens gehalten. ``env``: die Umgebung des Kindes (Vorgabe: :func:`child_env`). Das Ergebnis nennt nur den Ausgang und die gehaltenen Bytes; der Läufer
    wirft nur bei falschen Argumenten (vor dem Start), nie wegen des Kindes."""
    parts = tuple(parts)
    if not all(isinstance(part, (bytes, bytearray, memoryview)) for part in parts):
        raise TypeError('Die Eingabe besteht aus Bytes.')
    deadline = time.monotonic() + timeout                 # ein ``timeout`` ohne Zahl scheitert hier, bevor etwas gestartet ist
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                                   env=child_env() if env is None else env, **_NEW_GROUP)
    except (OSError, ValueError) as error:
        _log.warning('Kindprozess nicht gestartet: %s', type(error).__name__)
        return Result(START, None, b'', b'')
    out, err = bytearray(), bytearray()
    overflow = threading.Event()

    def too_much():
        overflow.set()
        _kill(process)

    threads = [threading.Thread(target=_feed, args=(process.stdin, parts), name='childproc-in', daemon=True),
               threading.Thread(target=_drain, args=(process.stdout, max_output, out, too_much), name='childproc-out', daemon=True),
               threading.Thread(target=_drain, args=(process.stderr, max_stderr, err), name='childproc-err', daemon=True)]
    timed_out = False
    try:
        for thread in threads:
            thread.start()
        while threads[1].is_alive():                                   # stdout am Ende: das Kind ist fertig (oder hat zu viel geschrieben)
            left = deadline - time.monotonic()
            if left <= 0:
                timed_out = True
                break
            threads[1].join(min(left, POLL_INTERVAL))
            if threads[1].is_alive() and process.poll() is not None:
                break                                                  # das Kind ist beendet, aber ein Enkel hält das Rohr: ``_kill`` unten beendet ihn
        if not timed_out:
            try:
                process.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        _kill(process)
        process.wait()
        for thread in threads:
            if thread.is_alive():
                thread.join(JOIN_TIMEOUT)
        for thread, stream in zip(threads, (process.stdin, process.stdout, process.stderr)):
            if not thread.is_alive():                          # ein Faden, der nicht endet, hält seinen Strom – ihn zu schließen würde warten
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
    if overflow.is_set():
        status = OUTPUT
    elif timed_out:
        status = TIME
    elif process.returncode != 0:
        status = EXIT
    else:
        status = OK
    return Result(status, process.returncode, bytes(out), bytes(err))


# ── Kindseite ────────────────────────────────────────────────────────────────
def _limit(which: int, value: int):
    """Die Grenze ``which`` auf ``value`` setzen, nie über die bestehende harte Grenze hinaus; wo das System sie nicht erlaubt,
    bleibt es bei der vorhandenen. Liefert den Wert, der gesetzt ist – ``None``, wenn nichts gesetzt wurde."""
    try:
        hard = resource.getrlimit(which)[1]
        if hard != resource.RLIM_INFINITY:
            value = min(value, hard)
        resource.setrlimit(which, (value, value))
    except (ValueError, OSError):
        return None
    return value


def limit_memory(limit=None):
    """Den Adressraum des Prozesses auf ``limit`` Bytes begrenzen (Vorgabe: ``MEMORY_LIMIT``). Liefert die gesetzte Grenze in Bytes – ``None`` unter Windows
    und wo das System sie nicht zulässt."""
    if resource is None:
        return None
    return _limit(resource.RLIMIT_AS, MEMORY_LIMIT if limit is None else limit)


def peak_memory():
    """Der größte Adressraum, den dieser Prozess je hatte, in Bytes (Linux: ``VmPeak`` aus ``/proc/self/status``) – ``None``, wo es das nicht gibt."""
    try:
        with open('/proc/self/status', 'rb') as handle:
            for line in handle:
                if line.startswith(b'VmPeak:'):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def physical_memory():
    """Der Arbeitsspeicher des Rechners in Bytes (``os.sysconf``) – ``None``, wo er sich nicht bestimmen lässt (Windows, manche Systeme)."""
    try:
        page_size, pages = os.sysconf('SC_PAGE_SIZE'), os.sysconf('SC_PHYS_PAGES')
    except (AttributeError, ValueError, OSError):
        return None
    return page_size * pages if page_size > 0 and pages > 0 else None


def limit_cpu(timeout: float) -> None:
    """Die Rechenzeit des Prozesses auf ``timeout`` plus ``CPU_MARGIN`` Sekunden begrenzen. Unter Windows ohne Wirkung."""
    if resource is not None:
        _limit(resource.RLIMIT_CPU, math.ceil(timeout) + CPU_MARGIN)


def read_header(line: bytes):
    """Die Kopfzeile eines Workers als ``dict`` – ``None``, wenn sie keine Anfrage ist (ohne Zeilenende, zu lang, kein JSON-Objekt)."""
    if not line.endswith(b'\n') or len(line) > MAX_HEADER_BYTES:
        return None
    try:
        request = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return request if isinstance(request, dict) else None


def is_timeout(value) -> bool:
    """Ist ``value`` ein Zeitlimit, das ein Worker annimmt: eine Zahl (kein ``bool``) über 0 und höchstens ``MAX_TIMEOUT``?"""
    return not isinstance(value, bool) and isinstance(value, (int, float)) and 0 < value <= MAX_TIMEOUT
