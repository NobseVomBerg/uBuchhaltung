# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Zwischenablage für den Upload der WISO-Datenbank (Import aus der Datenbank, seit 2.3.7).

Der Browser legt ``DB1.FDB`` (Mandant, Pflicht) und optional ``DB0.FDB`` (Standard-Kontenrahmen) je als rohen Body über
``POST /wiso/fdb-upload`` ab (``server/app.py``); das Formular des Imports nennt danach nur noch die Kennung des Ordners
(``upload``). Die Dateien liegen unter ``<Datenordner des Benutzers>/upload_tmp/wiso_fdb/<Kennung>/`` – ``upload_tmp`` ist von
Datensicherung und Wiederherstellung ausgenommen (``server/backup.py``) – und tragen FESTE Namen: Der Dateiname des Browsers
wird nie verwendet. Die Kennung (``secrets.token_hex(16)``: 32 Kleinbuchstaben und Ziffern) ist die einzige Eingabe, die einen
Pfad bestimmt; alles andere ergibt keinen.

Je Benutzer wartet höchstens EIN Upload: ``begin()`` räumt vorher alle anderen Ordner weg (``sweep``), außer einem, in dem
gerade ein Import läuft (Markerdatei ``.importing``, höchstens ``STALE_AFTER`` alt) oder gerade eine Datei ankommt (mindestens
ein Marker ``.uploading-<32 Hex-Zeichen>``, höchstens ``UPLOAD_STALE_AFTER`` alt). Jeder ``store`` legt seinen eigenen Marker an
und entfernt nur ihn; ``begin(uploading=True)`` legt den ersten schon mit dem Ordner an, bis ``store`` seinen eigenen trägt. Der
Import löscht seinen Ordner in jedem Fall (``discard``).

``store`` prüft den freien Platz nicht nur zu Beginn der Anfrage (``enough_space``), sondern auch beim Schreiben, und zwar für
ALLE laufenden Uploads zusammen: Jeder meldet vor dem ersten Byte an, wie viel er noch schreiben will (``pending_bytes``), und jede
Prüfung zieht die Reste der anderen ab. Ausnahmen (``UploadFailed``, ``UploadIncomplete``) tragen nur feste Sätze, nie den Text
einer Ursache oder einen Pfad: Die Ursache hängt als ``__cause__`` daran, der Aufrufer schreibt sie ins Server-Log.

Der Server ist EIN Prozess: Ein Lock (``_folders``) umschließt jede Entscheidung über Zwischenordner und Marker – das Räumen in
``sweep`` (Entscheiden und Entfernen), das Anlegen von Ordner und Marker, das Auffrischen der Marker und bei ``store`` die letzte
Prüfung samt Umbenennen –, damit keine Prüfung zwischen dem Prüfen und dem Handeln eines anderen Threads fällt.
"""
import errno
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time
from contextlib import suppress

import userctx

MAX_WISO_DB_BODY = 2 * 1024 ** 3        # größte Datei je Upload (Bytes)
CHUNK = 1024 * 1024                     # so viel liest ``store`` auf einmal von der Verbindung
FREE_SPACE_MARGIN = 64 * 1024 * 1024    # so viel Platz muss nach allen laufenden Uploads mindestens frei bleiben
SPACE_CHECK_EVERY = 16 * 1024 * 1024    # ``store`` läuft den Prüfpunkt vor dem ersten Byte und nach so vielen geschriebenen Bytes
MARKER_REFRESH_AFTER = 60               # … und je gelesenem Stück, wenn seit dem letzten Prüfpunkt so viele Sekunden vergangen sind (``time.monotonic``)
STALE_AFTER = 6 * 3600                  # ein Marker ``.importing``, der älter ist, schützt seinen Ordner nicht mehr (Sekunden)
UPLOAD_STALE_AFTER = 3600               # ebenso ein Marker ``.uploading-…`` (Sekunden); ``store`` frischt ihn auf, ein älterer stammt von einem Prozessabbruch

#: Dateinamen, die WISO Mein Büro im DB-Verzeichnis anlegt – unter diesen Namen liegen die Uploads
WISO_CLIENT_DB = 'DB1.FDB'
WISO_STANDARD_DB = 'DB0.FDB'
SLOT_FILES = {'client': WISO_CLIENT_DB, 'standard': WISO_STANDARD_DB}

#: Im Demo-Modus ist der Import abgeschaltet (Route, Handler und Seite sagen denselben Satz)
DEMO_REFUSED = 'Im Demo-Modus ist der Import aus der WISO-Datenbank abgeschaltet.'

#: Der Satz der Antwort, wenn der freie Platz nicht reicht: vor dem Lesen des Bodys (Route) wie beim Schreiben (``UploadNoSpace``)
NO_SPACE_TEXT = 'Nicht genug freier Speicherplatz für den Upload.'

IMPORTING = '.importing'
UPLOADING = '.uploading-'               # Anfang des Namens der Marker eines ladenden Uploads: ``.uploading-<32 Hex-Zeichen>``
_TOKEN = re.compile(r'[0-9a-f]{32}')
_UPLOAD_MARKER = re.compile(re.escape(UPLOADING) + r'[0-9a-f]{32}')
_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_NONBLOCK = getattr(os, 'O_NONBLOCK', 0)

#: Ein Lock je Prozess um jede Entscheidung über Zwischenordner und Marker (siehe oben). Wiedereintrittsfähig: ``begin`` ruft ``sweep``.
_folders = threading.RLock()
#: Die Bytes, die alle laufenden ``store`` dieses Prozesses noch schreiben wollen, und der Lock darum (``pending_bytes``).
_bytes = threading.RLock()
_unwritten = 0

#: Der Grund eines gescheiterten Uploads zum Nachfragen (``note_failure``/``failure``): (Benutzer, Versuch) -> (Zeitpunkt, fester Satz).
#: Höchstens ``FAILURES_PER_USER`` je Benutzer, jeder höchstens ``FAILURE_KEEP`` Sekunden (``time.monotonic``); nur im Speicher des Prozesses.
#: Gilt für alle Uploads, nicht nur für die WISO-Datenbank (die Kennung steht dort in der Adresse, sonst im Kopf ``X-Upload-Attempt``).
FAILURE_KEEP = 300
FAILURES_PER_USER = 8
_failures = {}
_failures_lock = threading.Lock()


class UploadIncomplete(Exception):
    """Es kamen weniger Bytes an, als der Kopf versprach (oder die Verbindung brach ab). Der Text ist fest, die Ursache (falls es
    eine Ausnahme gab) hängt als ``__cause__`` daran."""


class UploadFailed(Exception):
    """Die Datei ließ sich nicht schreiben (Platte voll, Ordner verschwunden, keine Rechte, im Ordner läuft ein Import). Der Text ist
    fest: Er nennt nie den Text der Ursache oder einen Pfad, die Ursache hängt als ``__cause__`` daran."""


class UploadNoSpace(UploadFailed):
    """Der freie Platz reicht für den Rest der Datei, die Reste der anderen laufenden Uploads und ``FREE_SPACE_MARGIN`` nicht mehr."""


def note_failure(attempt, text, now=None):
    """Den festen Satz ``text`` merken, mit dem der Upload-Versuch ``attempt`` des angemeldeten Benutzers scheitert – die Seite fragt danach
    (``failure``): Lehnt der Server ab, während der Browser noch sendet, schließt er die Verbindung, und seine Antwort kommt im Browser
    nicht an. ``attempt`` ist die Kennung, die die Seite je Anfrage würfelt (32 Hex-Zeichen, kein Geheimnis; bei der WISO-Datenbank in der
    Adresse, bei jedem anderen Upload im Kopf ``X-Upload-Attempt``); in anderer Form wird nichts gemerkt. Gemerkt wird nur der Satz der
    Antwort, nie der Text einer Ausnahme oder ein Pfad. ``now``: ``time.monotonic()``."""
    if not valid_token(attempt):
        return
    now = time.monotonic() if now is None else now
    user = userctx.get_user()
    with _failures_lock:
        for key in [key for key, (noted, _) in _failures.items() if now - noted >= FAILURE_KEEP]:
            del _failures[key]
        _failures.pop((user, attempt), None)
        own = [key for key in _failures if key[0] == user]              # in der Reihenfolge des Merkens: der älteste zuerst
        for key in own[:max(0, len(own) - FAILURES_PER_USER + 1)]:
            del _failures[key]
        _failures[(user, attempt)] = (now, text)


def failure(attempt, now=None):
    """Der Satz, den ``note_failure`` zum Versuch ``attempt`` des angemeldeten Benutzers gemerkt hat – ``''``, wenn es keinen gibt, er
    älter als ``FAILURE_KEEP`` ist oder die Kennung nicht die Form hat. Der Versuch eines anderen Benutzers ist nie zu sehen."""
    if not valid_token(attempt):
        return ''
    now = time.monotonic() if now is None else now
    with _failures_lock:
        noted, text = _failures.get((userctx.get_user(), attempt), (None, ''))
    return text if noted is not None and now - noted < FAILURE_KEEP else ''


def upload_root():
    """Ordner, unter dem die Zwischenordner des angemeldeten Benutzers liegen."""
    return os.path.join(userctx.user_data_dir(), 'upload_tmp', 'wiso_fdb')


def valid_token(token):
    return isinstance(token, str) and _TOKEN.fullmatch(token) is not None


def folder_path(token):
    """Pfad des Zwischenordners zu ``token`` – gleich, ob es ihn gibt – oder ``None``, wenn die Kennung ungültig ist."""
    return os.path.join(upload_root(), token) if valid_token(token) else None


def upload_dir(token):
    """Zwischenordner zu ``token`` oder ``None``: Die Kennung muss gültig sein, der Ordner existieren, direkt unter
    ``upload_root()`` liegen und kein Link sein."""
    path = folder_path(token)
    if path is None or os.path.islink(path) or not os.path.isdir(path):
        return None
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(upload_root()):
        return None
    return path


def _fresh(path, stale_after, now):
    """Ist ``path`` eine reguläre Datei (kein Link, kein Ordner) und höchstens ``stale_after`` Sekunden alt? Gelesen wird die
    Änderungszeit der Datei selbst (``lstat``), ein Link wird nie verfolgt."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and now - info.st_mtime < stale_after


def _importing(folder, now):
    """Läuft in ``folder`` ein Import (frischer Marker ``.importing``)?"""
    return _fresh(os.path.join(folder, IMPORTING), STALE_AFTER, now)


def _upload_markers(folder):
    """Die Namen der Marker ladender Uploads in ``folder`` (``.uploading-<32 Hex-Zeichen>``), frisch oder nicht."""
    try:
        return [name for name in os.listdir(folder) if _UPLOAD_MARKER.fullmatch(name)]
    except OSError:
        return []


def _uploading(folder, now):
    """Kommt in ``folder`` gerade eine Datei an? Das gilt, wenn IRGENDEIN Marker ``.uploading-<32 Hex-Zeichen>`` eine frische reguläre
    Datei ist (höchstens ``UPLOAD_STALE_AFTER`` alt) – jeder ``store`` trägt seinen eigenen, ein Link oder Ordner dieses Namens zählt nicht."""
    return any(_fresh(os.path.join(folder, name), UPLOAD_STALE_AFTER, now) for name in _upload_markers(folder))


def _touch(path):
    """Die Änderungszeit des Markers ``path`` auffrischen; gibt es ihn nicht, wird er angelegt. Nur eine eigene reguläre Datei gilt
    als Marker, sonst ``OSError`` – und nichts wird angefasst: Ein Link wird nie verfolgt (``O_NOFOLLOW``), ein FIFO oder Gerät lässt
    den Aufruf nicht hängen (``O_NONBLOCK``), und eine Datei mit einem zweiten Namen (``st_nlink`` ungleich 1: ein harter Link auf eine
    fremde Datei) bleibt unverändert. Die Zeit wird über den Deskriptor gesetzt (``os.utime``, unter Windows ``_touch_handle``); es wird
    nichts geschrieben."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | _NOFOLLOW | _NONBLOCK, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError(errno.EINVAL, 'Der Marker ist keine eigene reguläre Datei.')
        if os.utime in os.supports_fd:
            os.utime(descriptor)
        elif os.name == 'nt':
            _touch_handle(descriptor)
        else:
            os.utime(path, follow_symlinks=False)
    finally:
        os.close(descriptor)


def _touch_handle(descriptor):
    """Unter Windows die Änderungszeit der geöffneten Datei auf jetzt setzen – über ihr Handle (``SetFileTime``), nie über den Pfad:
    ``os.utime`` nimmt dort weder einen Deskriptor noch ``follow_symlinks=False``, und über den Pfad träfe die Zeit, was inzwischen
    unter dem Namen liegt. Scheitert der Aufruf, ist es ein ``OSError``."""
    import ctypes
    import msvcrt
    from ctypes import wintypes
    ticks = int(time.time() * 10_000_000) + 116_444_736_000_000_000        # 100-ns-Schritte seit 1601-01-01 (FILETIME)
    stamp = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.SetFileTime.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
                                     ctypes.POINTER(wintypes.FILETIME))
    kernel32.SetFileTime.restype = wintypes.BOOL
    if not kernel32.SetFileTime(msvcrt.get_osfhandle(descriptor), None, None, ctypes.byref(stamp)):
        raise OSError(errno.EIO, 'Die Zeit des Markers ließ sich nicht setzen.')


def _new_marker(folder, name=None):
    """Einen neuen Marker ``.uploading-<32 Hex-Zeichen>`` in ``folder`` anlegen (Name aus ``secrets.token_hex(16)``, sonst ``name``) und
    seinen Pfad liefern. ``O_CREAT | O_EXCL | O_NOFOLLOW``: nie über einen vorhandenen Namen, auch nicht über einen Link. Der Aufrufer
    hält ``_folders``."""
    path = os.path.join(folder, name or UPLOADING + secrets.token_hex(16))
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _NONBLOCK, 0o600))
    return path


def sweep(keep=None):
    """Alle Zwischenordner unter ``upload_root()`` entfernen – außer ``keep`` und einem, in dem ein Import läuft (frischer
    Marker ``.importing``) oder gerade eine Datei ankommt (ein frischer Marker ``.uploading-…``). Ein Link dort wird nur selbst
    entfernt, nie sein Ziel. Entscheiden und Entfernen geschehen unter dem Lock der Ordner: Kein anderer Thread setzt dazwischen
    einen Marker."""
    root = upload_root()
    with _folders:
        try:
            names = os.listdir(root)
        except OSError:
            return
        now = time.time()
        for name in names:
            path = os.path.join(root, name)
            if name == keep:
                continue
            if os.path.islink(path):
                try:
                    os.remove(path)
                except OSError:
                    with suppress(OSError):
                        os.rmdir(path)              # Windows: Verzeichnis-Link
            elif os.path.isdir(path) and not (_importing(path, now) or _uploading(path, now)):
                shutil.rmtree(path, ignore_errors=True)


def begin(*, uploading=False):
    """Neuen Zwischenordner anlegen (vorher ``sweep``) und seine Kennung liefern; ``UploadFailed``, wenn er sich nicht
    anlegen lässt (kein Schreibrecht, Platte voll).

    ``uploading=True`` (die Route, die gleich danach ``store`` aufruft): Der Ordner trägt von Anfang an den Marker
    ``.uploading-<Kennung>``, in demselben Zug mit dem Anlegen unter dem Lock der Ordner – so räumt ihn kein zweiter Upload weg, bevor
    ``store`` seinen eigenen Marker gesetzt hat. Mit dem Ende des ersten ``store`` für diese Kennung entfällt er (in jedem Ausgang);
    kommt kein ``store``, schützt er den Ordner höchstens ``UPLOAD_STALE_AFTER`` lang."""
    root = upload_root()
    token = secrets.token_hex(16)
    with _folders:
        sweep()
        try:
            os.makedirs(root, exist_ok=True)
            folder = os.path.join(root, token)
            os.mkdir(folder, 0o700)
            if uploading:
                _new_marker(folder, UPLOADING + token)
        except OSError as exc:
            raise UploadFailed('Der Zwischenordner ließ sich nicht anlegen.') from exc
    return token


def pending_bytes():
    """Die Bytes, die alle laufenden ``store`` dieses Prozesses noch schreiben wollen: Jeder meldet vor dem ersten Byte seine Länge an,
    zieht mit jedem geschriebenen Stück ab und meldet den Rest in jedem Ausgang (Erfolg, Abbruch, Fehler) wieder ab."""
    with _bytes:
        return _unwritten


def _has_room(extra):
    """Reicht der freie Platz für ``extra`` Bytes zusätzlich zu allem, was die laufenden Uploads noch schreiben, und für
    ``FREE_SPACE_MARGIN``? Gemessen wird dort, wo der Zwischenordner liegt (oder liegen wird). Erst der Zähler, dann der Platz: Schreibt
    ein anderer Upload dazwischen, zählt sein Rest einmal zu viel (er steht schon im Platz), nie zu wenig."""
    folder = os.path.abspath(upload_root())
    while not os.path.isdir(folder) and os.path.dirname(folder) != folder:
        folder = os.path.dirname(folder)
    pending = pending_bytes()
    return shutil.disk_usage(folder).free >= extra + pending + FREE_SPACE_MARGIN


def enough_space(length):
    """Reicht der freie Platz für ``length`` Bytes, für alles, was die laufenden Uploads dieses Prozesses noch schreiben
    (``pending_bytes``), und für ``FREE_SPACE_MARGIN``? Gemessen wird dort, wo der Zwischenordner liegt (oder liegen wird)."""
    return _has_room(length)


def _announce(length):
    """``length`` Bytes zählen ab jetzt zu dem, was die laufenden Uploads noch schreiben – wenn sie mit allen anderen in den freien Platz
    passen (``UploadNoSpace``, nichts angemeldet). Prüfen und Anmelden geschehen in einem Zug unter dem Lock des Zählers: Von mehreren
    Uploads, die zugleich beginnen, besteht der erste, ein weiterer sieht dessen Rest."""
    global _unwritten
    with _bytes:
        if not _has_room(length):
            raise UploadNoSpace(NO_SPACE_TEXT)
        _unwritten += length


def _written(count):
    """``count`` Bytes sind geschrieben (oder gelten nicht mehr): Sie zählen nicht mehr zu dem, was noch zu schreiben ist."""
    global _unwritten
    with _bytes:
        _unwritten -= count


def _remove_quietly(path):
    with suppress(OSError):
        os.remove(path)


def _refuse_while_importing(folder):
    """``UploadFailed``, wenn in ``folder`` ein Import läuft: Er liest die Dateien des Ordners (``DB1.FDB``, ``DB0.FDB``), kein Upload
    ersetzt sie ihm unter den Händen."""
    if _importing(folder, time.time()):
        raise UploadFailed('Im Zwischenordner läuft ein Import.')


def _checkpoint(folder, marker):
    """Prüfpunkt während des Schreibens (nach jeweils ``SPACE_CHECK_EVERY`` Bytes oder ``MARKER_REFRESH_AFTER`` Sekunden): den Marker
    auffrischen (``sweep`` lässt den Ordner dann in Ruhe), prüfen, dass im Ordner kein Import läuft, und dass der freie Platz noch für
    alles reicht, was die laufenden Uploads – dieser eingeschlossen – noch schreiben, plus ``FREE_SPACE_MARGIN``."""
    with _folders:
        _touch(marker)
        _refuse_while_importing(folder)
    if not _has_room(0):
        raise UploadNoSpace(NO_SPACE_TEXT)


def store(token, slot, rfile, length):
    """``length`` Bytes aus ``rfile`` unter dem festen Namen von ``slot`` in den Zwischenordner ``token`` schreiben.

    In Stücken von ``CHUNK`` in eine Temporärdatei (``*.part``), erst nach der vollen Länge per ``os.replace`` an ihren Platz.
    Vor dem ersten Byte meldet ``store`` seine Länge bei den laufenden Uploads an (``pending_bytes``; ``UploadNoSpace``, wenn sie
    mit allen anderen nicht in den freien Platz passt) und legt seinen Marker ``.uploading-<32 Hex-Zeichen>`` an. Nach jeweils
    ``SPACE_CHECK_EVERY`` Bytes und nach jeweils ``MARKER_REFRESH_AFTER`` Sekunden läuft der Prüfpunkt: Marker auffrischen, Platz für
    alle laufenden Uploads, kein Import im Ordner (``UploadFailed``). Vor dem Umbenennen steht die letzte Prüfung unter dem Lock der
    Ordner: Danach setzt kein Import seinen Marker, bevor die Datei am Platz liegt. Kommen weniger Bytes an (``UploadIncomplete``)
    oder scheitert das Schreiben (``UploadFailed``), bleibt weder eine Temporärdatei noch der eigene Marker liegen (ebenso nicht der
    von ``begin(uploading=True)``: Er entfällt mit dem Ende des ersten ``store`` dieser Kennung), und der Rest ist bei den laufenden
    Uploads abgemeldet – auch bei jeder anderen Ausnahme."""
    folder = upload_dir(token)
    if folder is None:
        raise UploadFailed('Der Zwischenordner existiert nicht mehr.')
    target = os.path.join(folder, SLOT_FILES[slot])
    registered = 0                                      # was ``store`` noch bei den laufenden Uploads angemeldet hat
    marker = part = None
    try:
        _announce(length)
        registered = length
        with _folders:
            marker = _new_marker(folder)
            _refuse_while_importing(folder)
        handle, part = tempfile.mkstemp(dir=folder, suffix='.part')
        with os.fdopen(handle, 'wb') as out:
            remaining, unchecked, checked_at = length, 0, time.monotonic()
            while remaining:
                try:
                    chunk = rfile.read(min(CHUNK, remaining))
                except OSError as exc:                  # Verbindung abgebrochen
                    raise UploadIncomplete('Die Verbindung brach vor der erklärten Länge ab.') from exc
                if not chunk:
                    raise UploadIncomplete('Die Verbindung endete vor der erklärten Länge.')
                out.write(chunk)
                remaining -= len(chunk)
                unchecked += len(chunk)
                _written(len(chunk))
                registered -= len(chunk)
                if remaining and (unchecked >= SPACE_CHECK_EVERY or time.monotonic() - checked_at > MARKER_REFRESH_AFTER):
                    _checkpoint(folder, marker)
                    unchecked, checked_at = 0, time.monotonic()
        with _folders:
            _touch(marker)
            _refuse_while_importing(folder)
            os.replace(part, target)
    except OSError as exc:
        raise UploadFailed('Die Datei ließ sich nicht schreiben.') from exc
    finally:
        _written(registered)
        if part is not None:
            _remove_quietly(part)                       # nach ``os.replace`` gibt es sie nicht mehr
        if marker is not None:
            _remove_quietly(marker)
        _remove_quietly(os.path.join(folder, UPLOADING + token))      # der Marker von ``begin(uploading=True)``: mit dem Ende des ersten ``store`` entfällt er


def mark_importing(token):
    """Den Zwischenordner als „Import läuft“ kennzeichnen: ``sweep`` lässt ihn bis ``STALE_AFTER`` in Ruhe, und ``store`` schreibt
    nichts mehr hinein. Gesetzt unter dem Lock der Ordner; ein Link oder FIFO an der Stelle des Markers wird nie verfolgt bzw. lässt den
    Aufruf nicht hängen (``_touch``: ``OSError``)."""
    with _folders:
        folder = upload_dir(token)
        if folder is not None:
            _touch(os.path.join(folder, IMPORTING))


def discard(token):
    """Den Zwischenordner zu ``token`` samt Inhalt entfernen; bei einer ungültigen oder unbekannten Kennung geschieht nichts."""
    with _folders:
        folder = upload_dir(token)
        if folder is not None:
            for name in [IMPORTING, *_upload_markers(folder)]:      # bleibt Rest liegen (Windows), räumt ihn der nächste ``sweep``
                _remove_quietly(os.path.join(folder, name))
            shutil.rmtree(folder, ignore_errors=True)


def files(token):
    """``(Mandantendatei, Standardkontenrahmen oder None)`` des Zwischenordners – ``(None, None)``, wenn es den Ordner oder
    ``DB1.FDB`` nicht gibt."""
    folder = upload_dir(token)
    if folder is None:
        return None, None
    client = os.path.join(folder, WISO_CLIENT_DB)
    if not os.path.isfile(client):
        return None, None
    standard = os.path.join(folder, WISO_STANDARD_DB)
    return client, (standard if os.path.isfile(standard) else None)
