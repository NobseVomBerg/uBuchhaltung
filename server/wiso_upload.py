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
gerade ein Import läuft (Markerdatei ``.importing``, höchstens ``STALE_AFTER`` alt) oder gerade eine Datei ankommt (Markerdatei
``.uploading``, höchstens ``UPLOAD_STALE_AFTER`` alt). Der Import löscht seinen Ordner in jedem Fall (``discard``).

``store`` prüft den freien Platz nicht nur zu Beginn der Anfrage (``enough_space``), sondern auch beim Schreiben: Mehrere Uploads
zugleich bestehen die Prüfung sonst jeder für sich und füllen die Platte gemeinsam. Ausnahmen (``UploadFailed``,
``UploadIncomplete``) tragen nur feste Sätze, nie den Text einer Ursache oder einen Pfad: Die Ursache hängt als ``__cause__``
daran, der Aufrufer schreibt sie ins Server-Log.
"""
import os
import re
import secrets
import shutil
import tempfile
import time
from contextlib import suppress

import userctx

MAX_WISO_DB_BODY = 2 * 1024 ** 3        # größte Datei je Upload (Bytes)
CHUNK = 1024 * 1024                     # so viel liest ``store`` auf einmal von der Verbindung
FREE_SPACE_MARGIN = 64 * 1024 * 1024    # so viel Platz muss nach dem Upload mindestens frei bleiben
SPACE_CHECK_EVERY = 16 * 1024 * 1024    # ``store`` prüft den freien Platz vor dem ersten Byte und nach so vielen geschriebenen Bytes erneut
STALE_AFTER = 6 * 3600                  # ein Marker ``.importing``, der älter ist, schützt seinen Ordner nicht mehr (Sekunden)
UPLOAD_STALE_AFTER = 3600               # ebenso ein Marker ``.uploading`` (Sekunden); ``store`` frischt ihn auf, ein älterer stammt von einem Prozessabbruch

#: Dateinamen, die WISO Mein Büro im DB-Verzeichnis anlegt – unter diesen Namen liegen die Uploads
WISO_CLIENT_DB = 'DB1.FDB'
WISO_STANDARD_DB = 'DB0.FDB'
SLOT_FILES = {'client': WISO_CLIENT_DB, 'standard': WISO_STANDARD_DB}

#: Im Demo-Modus ist der Import abgeschaltet (Route, Handler und Seite sagen denselben Satz)
DEMO_REFUSED = 'Im Demo-Modus ist der Import aus der WISO-Datenbank abgeschaltet.'

#: Der Satz der Antwort, wenn der freie Platz nicht reicht: vor dem Lesen des Bodys (Route) wie beim Schreiben (``UploadNoSpace``)
NO_SPACE_TEXT = 'Nicht genug freier Speicherplatz für den Upload.'

IMPORTING = '.importing'
UPLOADING = '.uploading'
_TOKEN = re.compile(r'[0-9a-f]{32}')


class UploadIncomplete(Exception):
    """Es kamen weniger Bytes an, als der Kopf versprach (oder die Verbindung brach ab). Der Text ist fest, die Ursache (falls es
    eine Ausnahme gab) hängt als ``__cause__`` daran."""


class UploadFailed(Exception):
    """Die Datei ließ sich nicht schreiben (Platte voll, Ordner verschwunden, keine Rechte, im Ordner läuft ein Import). Der Text ist
    fest: Er nennt nie den Text der Ursache oder einen Pfad, die Ursache hängt als ``__cause__`` daran."""


class UploadNoSpace(UploadFailed):
    """Der freie Platz reicht für den Rest der Datei plus ``FREE_SPACE_MARGIN`` nicht mehr."""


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


def _fresh(folder, name, stale_after, now):
    """Trägt ``folder`` den Marker ``name`` und ist er höchstens ``stale_after`` Sekunden alt? Gelesen wird die Änderungszeit des
    Markers selbst (``lstat``), ein Link wird nie verfolgt."""
    try:
        modified = os.lstat(os.path.join(folder, name)).st_mtime
    except OSError:
        return False
    return now - modified < stale_after


def _importing(folder, now):
    return _fresh(folder, IMPORTING, STALE_AFTER, now)


def _uploading(folder, now):
    return _fresh(folder, UPLOADING, UPLOAD_STALE_AFTER, now)


def _touch(path):
    """Den Marker ``path`` anlegen bzw. seine Änderungszeit auffrischen. Ein Link dort wird nie verfolgt (``O_NOFOLLOW``, wie
    ``tempfile.mkstemp`` die Temporärdatei anlegt)."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        os.write(descriptor, b'\0')                 # eine Änderung der Datei setzt die Zeit, auf jedem Betriebssystem
    finally:
        os.close(descriptor)


def sweep(keep=None):
    """Alle Zwischenordner unter ``upload_root()`` entfernen – außer ``keep`` und einem, in dem ein Import läuft (frischer
    Marker ``.importing``) oder gerade eine Datei ankommt (frischer Marker ``.uploading``). Ein Link dort wird nur selbst
    entfernt, nie sein Ziel."""
    root = upload_root()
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


def begin():
    """Neuen Zwischenordner anlegen (vorher ``sweep``) und seine Kennung liefern; ``UploadFailed``, wenn er sich nicht
    anlegen lässt (kein Schreibrecht, Platte voll)."""
    sweep()
    root = upload_root()
    token = secrets.token_hex(16)
    try:
        os.makedirs(root, exist_ok=True)
        os.mkdir(os.path.join(root, token), 0o700)
    except OSError as exc:
        raise UploadFailed('Der Zwischenordner ließ sich nicht anlegen.') from exc
    return token


def enough_space(length):
    """Reicht der freie Platz für ``length`` Bytes plus ``FREE_SPACE_MARGIN``? Gemessen wird dort, wo der Zwischenordner liegt
    (oder liegen wird)."""
    folder = os.path.abspath(upload_root())
    while not os.path.isdir(folder) and os.path.dirname(folder) != folder:
        folder = os.path.dirname(folder)
    return shutil.disk_usage(folder).free >= length + FREE_SPACE_MARGIN


def _remove_quietly(path):
    with suppress(OSError):
        os.remove(path)


def _checkpoint(folder, remaining):
    """Vor dem ersten Byte und nach jeweils ``SPACE_CHECK_EVERY`` geschriebenen Bytes (und vor dem Umbenennen): den Marker
    ``.uploading`` auffrischen (``sweep`` lässt den Ordner dann in Ruhe), prüfen, dass im Ordner kein Import läuft (er liest
    dieselben Dateien), und – wenn noch etwas zu schreiben ist – ob der freie Platz für ``remaining`` Bytes plus
    ``FREE_SPACE_MARGIN`` reicht."""
    _touch(os.path.join(folder, UPLOADING))
    if _importing(folder, time.time()):
        raise UploadFailed('Im Zwischenordner läuft ein Import.')
    if remaining and not enough_space(remaining):
        raise UploadNoSpace(NO_SPACE_TEXT)


def store(token, slot, rfile, length):
    """``length`` Bytes aus ``rfile`` unter dem festen Namen von ``slot`` in den Zwischenordner ``token`` schreiben.

    In Stücken von ``CHUNK`` in eine Temporärdatei (``*.part``), erst nach der vollen Länge per ``os.replace`` an ihren
    Platz. Solange geschrieben wird, trägt der Ordner den Marker ``.uploading``. Vor dem ersten Byte und nach jeweils
    ``SPACE_CHECK_EVERY`` Bytes prüft ``store`` den freien Platz für den Rest (``UploadNoSpace``) und frischt den Marker auf;
    läuft in dem Ordner ein Import, schreibt es nichts hinein (``UploadFailed``). Kommen weniger Bytes an
    (``UploadIncomplete``) oder scheitert das Schreiben (``UploadFailed``), bleibt weder eine Temporärdatei noch der Marker
    liegen – auch bei jeder anderen Ausnahme."""
    folder = upload_dir(token)
    if folder is None:
        raise UploadFailed('Der Zwischenordner existiert nicht mehr.')
    target = os.path.join(folder, SLOT_FILES[slot])
    part = None
    try:
        _checkpoint(folder, length)
        handle, part = tempfile.mkstemp(dir=folder, suffix='.part')
        with os.fdopen(handle, 'wb') as out:
            remaining, unchecked = length, 0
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
                if remaining and unchecked >= SPACE_CHECK_EVERY:
                    unchecked = 0
                    _checkpoint(folder, remaining)
        _checkpoint(folder, 0)
        os.replace(part, target)
    except OSError as exc:
        raise UploadFailed('Die Datei ließ sich nicht schreiben.') from exc
    finally:
        if part is not None:
            _remove_quietly(part)                       # nach ``os.replace`` gibt es sie nicht mehr
        _remove_quietly(os.path.join(folder, UPLOADING))


def mark_importing(token):
    """Den Zwischenordner als „Import läuft“ kennzeichnen: ``sweep`` lässt ihn bis ``STALE_AFTER`` in Ruhe. Ein Link an der Stelle
    des Markers wird nie verfolgt (``_touch``: ``OSError``)."""
    folder = upload_dir(token)
    if folder is not None:
        _touch(os.path.join(folder, IMPORTING))


def discard(token):
    """Den Zwischenordner zu ``token`` samt Inhalt entfernen; bei einer ungültigen oder unbekannten Kennung geschieht nichts."""
    folder = upload_dir(token)
    if folder is not None:
        for marker in (IMPORTING, UPLOADING):                 # bleibt Rest liegen (Windows), räumt ihn der nächste ``sweep``
            _remove_quietly(os.path.join(folder, marker))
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
