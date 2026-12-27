# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Datensicherung und Wiederherstellung des Benutzer-Datenverzeichnisses.

Backups landen in <UserDir>/backup/ als JJJJMMTT_Backup.7zip (7-Zip-Format;
ohne installiertes 7-Zip als .zip via stdlib). Bei mehreren Sicherungen am
selben Tag wird eine laufende Nummer angehängt (JJJJMMTT_Backup_2.7zip).

Die Datenbank wird nie roh kopiert, sondern über die SQLite-Backup-API
konsistent gezogen (auch bei laufendem Server). Das backup/-Verzeichnis
selbst, (defensiv) users/ und upload_tmp/ (Zwischenordner des Uploads der
WISO-Datenbank, siehe server/wiso_upload.py) sind von "alle Daten"
ausgenommen; ebenso die Begleitdateien der Live-Datenbank
(buch.db-journal/-wal/-shm): Ein Journal neben dem Schnappschuss würde ihn
beim Öffnen verändern.

Was in der Liste steht, ist fertig: Ein Archiv entsteht unter <Name>.part und
bekommt seinen Namen zuletzt. Was zu "alle Daten" gehört, bestimmt mit und
ohne 7-Zip derselbe Durchlauf (``_data_files``, er folgt Links auf Ordner); nach
dem Packen wird das Archiv aufgelistet und damit verglichen. Eine Datei, die fehlt,
verhindert die Sicherung nicht – die Meldung nennt sie (``Created.missing``,
``problem_text``). Eine beschädigte Datenbank wird gesichert, das Archiv heißt
JJJJMMTT_Backup_beschaedigt und steht nicht im Formular der Wiederherstellung.

Wiederherstellen prüft erst, dann ersetzt es: Ein 7-Zip-Archiv wird vor dem
Entpacken aufgelistet (nur 7z-Format, keine Links, keine absoluten oder
aufwärts führenden Pfade), dann in ein Zwischenverzeichnis backup/restore_*
entpackt und dort geprüft (keine symbolischen Links, Datenbank lesbar und nicht
neuer als das Programm). Erst danach werden die Daten ersetzt. Bei "vorher
löschen" wird der vorherige Stand nach backup/replaced_* verschoben und erst
nach vollständigem Erfolg gelöscht, bei einem Fehler zurückgelegt; beim
Überschreiben kommt buch.db als letzte Datei. Scheitert schon das Entpacken
oder Prüfen, ist das Datenverzeichnis unverändert. Beide Zwischenverzeichnisse
liegen in backup/ – das wird nie gesichert oder gelöscht. Liegt backup/ oder ein
Unterordner auf einem anderen Dateisystem (Volume, Link), wird statt
umbenannt kopiert.

Sicherung und Wiederherstellung sperren sich je Datenverzeichnis: Läuft eine,
wird die zweite abgelehnt (nicht gewartet).

Meldungen für den Nutzer kommen nur aus ``BackupRefused`` (und ihrer Unterklasse
``BackupNotFound``): Klartext ohne Serverpfade, ohne Ausgabe von 7-Zip und ohne Text einer
Systemausnahme – der volle Fehler steht im Server-Log (Verkettung ``from e``, ``print``).

Herunterladen (``GET /backup/download``): ``downloadable_backups`` nennt die Dateien in backup/, die
sich holen lassen (die Archive und die Kopien vor einer Programm-Umstellung – nie restore_*, replaced_*,
Teildateien oder Links), ``open_download`` öffnet eine davon und ``copy_to`` liefert sie in Stücken
aus (nie ganz im Speicher: eine Sicherung kann Gigabyte groß sein).

Löschen (``POST /backup/delete``): ``delete_backup`` entfernt genau eine Datei aus dieser Liste – dieselbe Positivliste,
dieselben Prüfungen wie beim Herunterladen, und nur, solange keine Sicherung und keine Wiederherstellung läuft.

Grenzen beim Entpacken: Anzahl der Einträge, größte Einzeldatei und freier Platz werden vor dem ersten entpackten Byte geprüft
(``_check_extract_size``, aus der Liste von 7-Zip bzw. dem Zentralverzeichnis des zip) und danach noch einmal am entpackten Baum
(``_check_staging``).

Reste abgebrochener Wiederherstellungen (``restore_leftovers``): ``backup/replaced_*`` und ``*.restore_tmp`` neben ihrem Ziel. Sie werden
nie automatisch entfernt; ``remove_restore_leftovers`` entfernt nur, was die Seite „Daten“ auf Wunsch angehakt hat.
"""
import collections
import errno
import os
import pathlib
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import unicodedata
import zipfile
import zlib
from contextlib import closing, contextmanager, suppress
from datetime import datetime

import version
from db.receipts import DOCUMENT_PATHS, RECEIPT_PATHS
from db.schema import same_content
from importers.document_parser import _find_sevenzip

from . import wiso_upload

# Verzeichnisse, die nie mitgesichert oder beim Wiederherstellen gelöscht oder überschrieben werden.
# 'tests' = Artefakte des letzten pytest-Laufs (data/tests/, siehe tests/conftest.py);
# 'upload_tmp' = Zwischenordner des Uploads der WISO-Datenbank (server/wiso_upload.py): hunderte MB, nur flüchtig.
# Sicherung, „vorher löschen“ und Überschreiben lesen dieselbe Liste.
_EXCLUDED_DIRS = ('backup', 'users', 'tests', 'upload_tmp')

# Begleitdateien der Live-Datenbank: Sie gehören zu genau dieser Datei und würden eine
# andere (Schnappschuss, zurückgespielte Datenbank) beim Öffnen verändern bzw. beschädigen.
_DB_SIDECARS = ('buch.db-journal', 'buch.db-wal', 'buch.db-shm')

# Pfad mit Laufwerksbuchstaben in einer Archivliste. Unter Windows ist jedes „X:“ am Anfang
# ein Laufwerk (auch „C:x“, relativ zum Arbeitsverzeichnis dort); anderswo ist „R: oben.pdf“
# ein gewöhnlicher Dateiname, und nur „X:\…“/„X:/…“ sieht nach einem fremden Pfad aus.
_DRIVE_PATH = re.compile(r'[A-Za-z]:' if os.name == 'nt' else r'[A-Za-z]:([\\/]|$)')

# Alle 7-Zip-Aufrufe laufen mit stdin=DEVNULL: Ein passwortgeschütztes Archiv ließe 7-Zip
# sonst bis zum Zeitlimit auf eine Eingabe warten (und so lange die Sperre halten).
# Zeitlimit: Auflisten SEVENZIP_SECONDS, Packen und Entpacken dazu eine Sekunde je SEVENZIP_BYTES_PER_SECOND (ein kleines NAS mit langsamer Platte)
SEVENZIP_SECONDS = 600
SEVENZIP_BYTES_PER_SECOND = 500_000

_LINKS_REJECTED = ('Archiv enthält symbolische Links und wird aus '
                   'Sicherheitsgründen nicht zurückgespielt.')


class BackupRefused(RuntimeError):
    """Abgelehnt mit Klartext für den Nutzer – nie Serverpfade, nie Ausgabe von 7-Zip oder Text eines ``OSError``
    (der volle Fehler steht über die Verkettung im Server-Log)."""


class BackupNotFound(FileNotFoundError, BackupRefused):
    """Die genannte Sicherung gibt es nicht (oder nicht als reguläre Datei in backup/)."""


BUSY = ('Für dieses Datenverzeichnis läuft bereits eine Sicherung '
        'oder Wiederherstellung – bitte deren Ergebnis abwarten.')
NOT_FOUND = 'Die gewählte Sicherung wurde nicht gefunden.'
UNSAFE_PATH = ('Unsicherer Pfad im Archiv (absolut, mit „..“ oder mit Zeilenumbruch) – '
               'die Sicherung wird nicht zurückgespielt.')
DAMAGED = ('Die Datenbank ist beschädigt: Eine Sicherung davon lässt sich nicht zurückspielen. Bitte die älteren Sicherungen behalten '
           'und die letzte unbeschädigte zurückspielen.')
WHY_MISSING = ('Mögliche Gründe: nicht lesbar, größer als 2 GB, ein Link ins Leere oder schon im Datenordner nicht vorhanden. '
               'Einzelheiten stehen im Server-Log.')
NO_DATABASE = 'Die Datenbank ist nicht in das Archiv gelangt – die Sicherung wurde verworfen.'
EXTRACT_FAILED = ('Das Archiv ließ sich nicht entpacken – es ist beschädigt, verschlüsselt oder unvollständig, oder im '
                  'Ordner backup/ fehlen Platz oder Schreibrechte. Am Datenverzeichnis wurde nichts geändert. '
                  'Einzelheiten stehen im Server-Log.')
OVERLAY_DB_FAILED = ('Wiederherstellen abgebrochen: Die übrigen Dateien sind zurückgespielt, beim Ersetzen der Datenbank ist '
                     'ein Fehler aufgetreten – sie ist vermutlich noch die bisherige. Bitte die Ursache beheben '
                     '(Einzelheiten stehen im Server-Log) und erneut zurückspielen.')
OVERLAY_SIDECARS_LEFT = ('Die Sicherung ist zurückgespielt, aber eine Begleitdatei der bisherigen Datenbank (buch.db-journal, '
                         'buch.db-wal oder buch.db-shm) ließ sich nicht entfernen. Bitte uBuchhaltung beenden und diese Dateien '
                         'im Datenordner löschen, bevor weitergearbeitet wird. Einzelheiten stehen im Server-Log.')


def _grouped(number):
    return f'{number:,}'.replace(',', ' ')


# Grenzen beim Entpacken (vor dem ersten Byte, dann noch einmal am entpackten Baum); sie werden bei jedem Aufruf gelesen
MAX_RESTORE_ENTRIES = 200_000                          # Dateien und Ordner in einem Archiv
MAX_RESTORE_FILE_BYTES = 2 * 1024 ** 3                 # die größte Einzeldatei, die die App annimmt (WISO-Datenbank, ``MAX_WISO_DB_BODY``)
RESTORE_SPACE_MARGIN = wiso_upload.FREE_SPACE_MARGIN   # so viel Platz muss nach dem Entpacken frei bleiben
RESTORE_TOO_MANY = (f'Die Sicherung enthält mehr als {_grouped(MAX_RESTORE_ENTRIES)} Einträge und wird nicht zurückgespielt. '
                    'Am Datenverzeichnis wurde nichts geändert.')
TOO_MANY = (f'Der Datenordner enthält mehr als {_grouped(MAX_RESTORE_ENTRIES)} Dateien und Ordner: Eine Sicherung davon lässt sich nicht über '
            'die App zurückspielen.')
DATABASE_TOO_LARGE = (f'Die Datenbank ist größer als {MAX_RESTORE_FILE_BYTES // 1024 ** 3} GB: Eine Sicherung davon lässt sich nicht über die App '
                      'zurückspielen.')
RESTORE_FILE_TOO_LARGE = (f'Eine Datei in der Sicherung ist größer als {MAX_RESTORE_FILE_BYTES // 1024 ** 3} GB – die Sicherung wird '
                          'nicht zurückgespielt. Am Datenverzeichnis wurde nichts geändert.')
RESTORE_NO_SPACE = ('Für das Entpacken der Sicherung ist nicht genug Platz frei. '
                    'Am Datenverzeichnis wurde nichts geändert.')

# So endet die Kopie, die ``_move_file`` neben dem Ziel anlegt, bevor sie es ersetzt; nach einem Abbruch bleibt sie liegen
RESTORE_TMP_SUFFIX = '.restore_tmp'

# Sperre je Datenverzeichnis (Schlüssel: aufgelöster Pfad). Zwei gleichzeitige Läufe würden
# einander die Zwischenordner wegräumen bzw. eine Sicherung ein halb ersetztes Verzeichnis lesen.
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


@contextmanager
def _exclusive(user_dir, wait=0):
    """Sicherung oder Wiederherstellung für ``user_dir`` allein ausführen. Läuft dort schon
    eine, wird abgelehnt statt gewartet. ``wait`` (Sekunden) gilt nur dem kurzen Öffnen eines
    Downloads: Zwei davon zur selben Zeit sollen einander nicht ablehnen."""
    key = os.path.realpath(user_dir)
    with _locks_guard:
        lock = _locks.setdefault(key, threading.Lock())
    if not (lock.acquire(timeout=wait) if wait > 0 else lock.acquire(blocking=False)):
        raise BackupRefused(BUSY)
    try:
        yield
    finally:
        lock.release()


def backup_dir(user_dir):
    d = os.path.join(user_dir, 'backup')
    os.makedirs(d, exist_ok=True)
    return d


def _encodable(name):
    """Lässt sich der Dateiname als UTF-8 schreiben? Ein Name aus anderen Bytes (das Dateisystem liefert ihn mit
    Ersatzzeichen) ließe sich weder auf der Seite zeigen noch in eine Adresse setzen – er wird nicht angeboten."""
    try:
        name.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


def restorable_backups(user_dir):
    """Die Archive für das Formular der Wiederherstellung (``BackupEntry``), neueste zuerst: aus ``downloadable_backups`` ohne die Kopien vor einer
    Programm-Umstellung und ohne die Archive, deren Datenbank schon beim Sichern beschädigt war – diese lehnt das Zurückspielen ab."""
    return [entry for entry in downloadable_backups(user_dir) if entry.kind == 'archive' and DAMAGED_MARK not in entry.name]


def list_backups(user_dir):
    """Die Namen aus :func:`restorable_backups`."""
    return [entry.name for entry in restorable_backups(user_dir)]


# So heißt ein Archiv oder eine aufgehobene Datenbank, bis sie vollständig ist. Nur die eigenen Reste räumt die nächste Sicherung weg (``.tmp`` hängt 7-Zip an) –
# nie die Teildatei einer Programm-Umstellung
PART_SUFFIX = '.part'
_PARTIAL_ARCHIVE = re.compile(r'[0-9]{8}_(Backup\w*\.(7zip|zip)\.(part|tmp)(\..+)?|ersetzt(_[0-9]+)?_buch\.db\.part)', re.ASCII)
DAMAGED_MARK = '_beschaedigt'


def _drop_partial_archives(user_dir):
    """Reste eines Abbruchs (``_PARTIAL_ARCHIVE``) aus backup/ entfernen – nur unter ``_exclusive``: Dann schreibt dort niemand."""
    folder = backup_dir(user_dir)
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if _PARTIAL_ARCHIVE.fullmatch(name) and os.path.isfile(path) and not os.path.islink(path):
            with suppress(OSError):
                os.remove(path)


def _next_archive_path(user_dir, ext, damaged=False):
    """Freien Archivnamen bestimmen: JJJJMMTT_Backup[_beschaedigt][_n].<ext>. Vergeben ist auch, was mit ``.part`` daliegt (ein Link dieses Namens).

    Verglichen wird ohne Groß-/Kleinschreibung: Auf einem Dateisystem, das sie nicht unterscheidet, träfe der neue Name sonst
    eine vorhandene Datei (``20261120_BACKUP.ZIP``)."""
    d = backup_dir(user_dir)
    stamp = datetime.now().strftime('%Y%m%d')
    base = f'{stamp}_Backup' + (DAMAGED_MARK if damaged else '')
    existing = {os.path.splitext(f.removesuffix(PART_SUFFIX))[0].casefold() for f in os.listdir(d)}
    name, n = base, 1
    while name.casefold() in existing:
        n += 1
        name = f'{base}_{n}'
    return os.path.join(d, name + ext)


def _reports(failure, *codes):
    """Trägt die Ausnahme einen dieser Fehler von SQLite (ohne die Unterart)?"""
    code = getattr(failure, 'sqlite_errorcode', None)
    return isinstance(failure, sqlite3.DatabaseError) and code is not None and code & 0xFF in codes


def is_damage(failure):
    """Meldet SQLite mit dieser Ausnahme eine beschädigte Datei – nicht: gesperrt, kein Platz, keine Rechte?"""
    return _reports(failure, sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _readonly(db_path):
    return sqlite3.connect(pathlib.Path(os.path.abspath(db_path)).as_uri() + '?mode=ro', uri=True)


def is_damaged(db_path):
    """Ist diese Datenbank beschädigt? Die Ausnahme einer Anfrage sagt nicht, welche Datei sie meint (``is_damage``). Gründlicher als beim Sichern: Auch ein Index, der
    nicht zu seiner Tabelle passt, lässt eine Abfrage so scheitern."""
    try:
        with closing(_readonly(db_path)) as conn:
            return conn.execute('PRAGMA integrity_check(1)').fetchone() != ('ok',)
    except sqlite3.DatabaseError as failure:            # gesperrt, keine Rechte, nicht da: sagt nichts darüber
        return is_damage(failure)


def _snapshot_db(db_path, dest_path):
    """Konsistente Kopie der SQLite-DB via Backup-API (transaktionssicher). Returns ``True``, wenn sie unbeschädigt ist. Kann SQLite die Datei gar nicht lesen,
    ist es eine Kopie Byte für Byte: Vielleicht lässt sich daraus noch etwas retten."""
    try:
        with closing(sqlite3.connect(db_path)) as src, closing(sqlite3.connect(dest_path)) as dst:
            src.backup(dst)
        unharmed, _version, tables = _database_state(dest_path)
        return unharmed and bool(tables)
    except sqlite3.DatabaseError as failure:
        if not is_damage(failure):
            raise
        shutil.copyfile(db_path, dest_path)
        return False


def _unsafe_member(path):
    """Ein Pfad, den ein Archiv nicht tragen darf: absolut, mit Laufwerk oder mit ``..`` – das Zurückspielen lehnt ein Archiv mit einem solchen Eintrag ganz ab."""
    return bool(path.startswith(('/', '\\')) or _DRIVE_PATH.match(path) or '..' in re.split(r'[/\\]', path))


DataFiles = collections.namedtuple('DataFiles', 'files unusable folders')
DataFiles.__doc__ = """Was zu „alle Daten“ gehört, Pfade relativ zum Datenordner mit ``/``: ``files`` mit ihrer Größe, ``unusable`` (lässt sich nicht sichern) mit
dem Grund, ``folders``: die Ordner, auch leere."""


def _data_files(user_dir):
    """Den Datenordner durchgehen: :class:`DataFiles`. Nicht dabei sind die Ordner aus ``_EXCLUDED_DIRS``, die Live-Datenbank (sie kommt als
    Schnappschuss) und ihre Begleitdateien, alle nur auf der obersten Ebene: ``Belege/tests/`` gehört dazu.

    Einem Link auf einen Ordner wird gefolgt (``Belege/`` auf einem anderen Laufwerk). Nicht sichern lassen sich ein Ordner ohne Leserecht,
    ein Link ins Leere, auf einen der ausgenommenen Ordner oder in einen, in dem er selbst liegt, was weder Datei noch Ordner ist, und was
    das Zurückspielen ablehnt (ein unzulässiger Name, eine zu große Datei): Damit käme aus dem ganzen Archiv nichts zurück."""
    files, unusable, folders = {}, {}, set()
    pending = [('', tuple(os.path.realpath(os.path.join(user_dir, name)) for name in _EXCLUDED_DIRS))]
    while pending:
        folder, above = pending.pop()
        path = os.path.join(user_dir, *folder.split('/'))
        real = os.path.realpath(path)
        if real in above:
            unusable[folder] = 'Link im Kreis oder auf einen ausgenommenen Ordner'
            continue
        try:
            names = os.listdir(path)
        except OSError as failure:
            unusable[folder] = str(failure)
            continue
        folders.add(folder)
        for name in names:
            if not folder and (name in _EXCLUDED_DIRS or os.path.normcase(name) in ('buch.db', *_DB_SIDECARS)):
                continue
            relative = f'{folder}/{name}' if folder else name
            try:
                info = os.stat(os.path.join(path, name))
            except (OSError, ValueError) as failure:
                unusable[relative] = str(failure)
                continue
            if re.search(r'[\r\n]', name) or _unsafe_member(relative):
                unusable[relative] = 'ein Name, den das Archiv nicht tragen darf'
            elif stat.S_ISDIR(info.st_mode):
                pending.append((relative, above + (real,)))
            elif not stat.S_ISREG(info.st_mode):
                unusable[relative] = 'weder Datei noch Ordner'
            elif info.st_size > MAX_RESTORE_FILE_BYTES:
                unusable[relative] = 'zu groß, das Zurückspielen lehnte das Archiv ab'
            else:
                files[relative] = info.st_size
    return DataFiles(files, unusable, folders - {''})


def _sevenzip_seconds(size):
    """Zeitlimit für das Packen oder Entpacken von ``size`` Bytes."""
    return SEVENZIP_SECONDS + size / SEVENZIP_BYTES_PER_SECOND


def _pack_sevenzip(sevenzip, target, user_dir, db_copy, data):
    """Schnappschuss und Dateien mit 7-Zip packen, in einem Aufruf: Ein zweiter schriebe das Archiv neu. Genannt werden der Schnappschuss (er liegt trotz
    vollem Pfad oben im Archiv) und die Einträge der obersten Ebene, dazu als Ausnahme, was sich weiter unten nicht sichern lässt; ``-spd`` nimmt ``*`` und
    ``?`` darin wörtlich, nach ``--`` ist nichts mehr ein Schalter. Eine Warnung (Datei nicht lesbar) steht nur im Server-Log – was fehlt, ergibt der
    Vergleich danach. ``RuntimeError``, wenn 7-Zip scheitert."""
    top = sorted({name.split('/')[0] for name in (*data.files, *data.folders)})
    left_out = ['-x!' + name.replace('/', os.sep) for name in sorted(data.unusable) if '/' in name]
    done = subprocess.run([sevenzip, 'a', '-bd', '-t7z', '-spd', '-y', *left_out, target, '--', db_copy, *top], cwd=user_dir, capture_output=True,
                          timeout=_sevenzip_seconds(os.path.getsize(db_copy) + sum(data.files.values())), stdin=subprocess.DEVNULL)
    output = done.stderr.decode(errors='replace')
    if done.returncode not in (0, 1):
        raise RuntimeError(f'7-Zip-Fehler: {output[:2000]}')
    if done.returncode:
        print(f'7-Zip-Warnung beim Sichern: {output[:2000]}', file=sys.stderr)


def _pack_zip(target, user_dir, db_copy, data):
    """Schnappschuss und Dateien ohne 7-Zip packen. Eine Datei, die sich nicht (ganz) lesen lässt, kommt nicht ins Archiv, auch nicht ihr Anfang; ein Fehler beim
    Schreiben des Archivs (voller Datenträger) bricht ab."""
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.write(db_copy, 'buch.db')
        for name in sorted(data.files):
            path, broken = os.path.join(user_dir, *name.split('/')), None
            if not _encodable(name):
                print(f'Datei nicht gesichert, ein zip kann den Namen nicht tragen: {name!r}', file=sys.stderr)
                continue
            try:
                source = open(path, 'rb')
            except OSError as failure:
                print(f'Datei nicht gesichert: {name!r}: {failure}', file=sys.stderr)
                continue
            with source:
                try:
                    info = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)       # ein Datum vor 1980 kennt das Format nicht
                except OSError as failure:                                                      # gerade gelöscht
                    print(f'Datei nicht gesichert: {name!r}: {failure}', file=sys.stderr)
                    continue
                info.compress_type = zipfile.ZIP_DEFLATED
                with archive.open(info, 'w', force_zip64=info.file_size > 2 ** 30) as entry:
                    while True:
                        try:
                            chunk = source.read(1 << 20)
                        except OSError as failure:
                            broken = failure
                            break
                        if not chunk:
                            break
                        entry.write(chunk)
            if broken:
                archive.infolist().remove(info)                 # was schon geschrieben ist, bleibt als Lücke in der Datei: Das Verzeichnis des Archivs kennt es nicht
                archive.NameToInfo.pop(info.filename, None)
                print(f'Datei nicht gesichert: {name!r}: {broken}', file=sys.stderr)


def _pack(user_dir, db_copy, data, damaged):
    """Packen und den Pfad der Teildatei zurückgeben: mit 7-Zip, und wenn keines da ist oder es an diesem Bestand scheitert, ohne. Ein Lesefehler mitten in einer
    Datei (ein defekter Sektor) kostet bei 7-Zip das ganze Archiv – ohne 7-Zip fehlt nur diese Datei."""
    sevenzip = _find_sevenzip()
    if sevenzip:
        part = _next_archive_path(user_dir, '.7zip', damaged) + PART_SUFFIX
        try:
            _pack_sevenzip(sevenzip, part, user_dir, db_copy, data)
            return part
        except (RuntimeError, OSError) as failure:
            print(f'{failure}\nDie Sicherung wird ohne 7-Zip gepackt.', file=sys.stderr)
            _drop_partial_archives(user_dir)
    part = _next_archive_path(user_dir, '.zip', damaged) + PART_SUFFIX
    _pack_zip(part, user_dir, db_copy, data)
    return part


def _missing(expected, members, user_dir, db_copy):
    """Was in der Sicherung fehlt, als ``{Pfad relativ zum Datenordner: Grund}``: was der Durchlauf gesehen hat (``expected``, mit dem Grund, wenn er einen
    kennt), im Archiv nicht steht und noch da ist, und jede Datei, die der Schnappschuss nennt und die nicht im Archiv steht – ein Beleg stünde nach dem
    Zurückspielen ohne sie da. Was inzwischen gelöscht ist und die Datenbank nicht nennt (die Zwischendatei eines Imports), fehlt niemandem."""
    missing, gone = {}, []
    for name in expected.keys() - members:
        try:
            os.lstat(os.path.join(user_dir, *name.split('/')))
        except (FileNotFoundError, NotADirectoryError):
            gone.append(name)
            continue
        except OSError:                                 # nicht nachzusehen heißt nicht gelöscht
            pass
        missing[name] = expected[name] or 'nicht lesbar'
    try:
        with closing(sqlite3.connect(db_copy)) as conn:
            receipts, documents = ([path for (path,) in conn.execute(query)] for query in (RECEIPT_PATHS, DOCUMENT_PATHS))
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'InvoiceDocumentVersions'").fetchone():
                receipts += [f'invoices/{path}' for (path,) in conn.execute('SELECT RelPath FROM InvoiceDocumentVersions')]
    except sqlite3.Error as failure:
        print(f'Die Dateipfade der gesicherten Datenbank ließen sich nicht lesen: {failure}', file=sys.stderr)
        return missing | dict.fromkeys(gone, 'während der Sicherung gelöscht')
    saved = referenced_paths(user_dir, [os.path.join(user_dir, *name.split('/')) for name in members])
    settled = saved | referenced_paths(user_dir, [os.path.join(user_dir, *name.split('/')) for name in missing])           # im Archiv oder schon genannt
    respelled, movable = {_folded(path) for path in saved}, set(documents)
    for path in dict.fromkeys(receipts + documents):
        if not isinstance(path, str) or not path.strip() or '\0' in path:
            continue
        places, parts = referenced_paths(user_dir, [path, path.replace('\\', '/')]), re.split(r'[/\\]', path)
        if places & settled or any(_folded(place) in respelled and os.path.exists(place) for place in places):
            continue
        # Nach einem Umzug des Datenordners nennt die Datenbank für Rechnungen und Angebote noch den alten Ort: Die App findet das Dokument dann im heutigen Ordner
        # unter demselben Jahr und Namen (``invoice_files._file_elsewhere``). Einen Beleg oder eine Fassung öffnet sie nur am Pfad
        if path in movable and '/'.join(parts[-3:]) in members:
            continue
        missing[parts[-1] if os.path.isabs(path) or _DRIVE_PATH.match(path) else path] = (
            'steht in der Datenbank, liegt aber nicht im Datenordner' if any(map(os.path.exists, places)) else 'steht in der Datenbank, die Datei gibt es nicht')
    return missing


def _folded(path):
    """Ein Pfad ohne Groß-/Kleinschreibung und in einer Form der Umlaute: Manches Dateisystem (macOS, SMB) öffnet eine Datei auch unter einer anderen Schreibweise."""
    return unicodedata.normalize('NFC', path).casefold()


def _flush(path):
    """Die Datei auf die Platte schreiben lassen, bevor sie ihren Namen bekommt: Nach einem Stromausfall trüge sonst eine leere Datei den Namen einer Sicherung."""
    with open(path, 'r+b') as handle:
        os.fsync(handle.fileno())


Created = collections.namedtuple('Created', 'path size members missing refused')
Created.__doc__ = """Eine fertige Sicherung. ``path``, ``size``: das Archiv; ``members``: die Dateien darin (wie ``archive_members``); ``missing``: Dateien und Ordner, die
hineingehören und fehlen, als sortierte Pfade relativ zum Datenordner; ``refused``: warum das Zurückspielen das Archiv ablehnt (``DAMAGED``, ``DATABASE_TOO_LARGE``,
``TOO_MANY``), sonst leer."""


def problem_text(created):
    """Was die Meldung zu einer Sicherung außer ihrem Namen sagen muss: warum sie sich nicht zurückspielen lässt und welche Dateien fehlen (die ersten drei,
    die Zahl dazu). Leer, wenn alles stimmt."""
    texts = [created.refused] if created.refused else []
    if created.missing:
        shown = ', '.join('„' + (name if len(name) <= 80 else name[:40] + '…' + name[-39:]) + '“' for name in created.missing[:3])
        start = ('In der Sicherung fehlt: ' if len(created.missing) == 1 else 'In der Sicherung fehlen: ' if len(created.missing) <= 3 else
                 f'In der Sicherung fehlen {len(created.missing)} Dateien oder Ordner, darunter: ')
        texts.append(f'{start}{shown}. {WHY_MISSING}')
    return ' '.join(texts).encode('utf-8', 'replace').decode('utf-8')          # ein Name aus anderen Bytes: Die Meldung steht in einer Adresse


def create_backup(user_dir, db_path, scope='all', intact=False):
    """Eine Sicherung anlegen. ``scope``: ``'db'`` (nur Datenbank) oder ``'all'`` (alle Daten). Returns :class:`Created`.

    Das Archiv entsteht unter ``<Name>.part`` und bekommt seinen Namen erst, wenn es vollständig ist, die Datenbank darin steht und es auf der Platte liegt.
    Eine beschädigte Datenbank wird gesichert, ebenso ein Bestand, der dem Zurückspielen zu groß ist (``Created.refused``); mit ``intact`` ist beides
    ``BackupRefused``, bevor etwas gepackt wird.
    """
    with _exclusive(user_dir):
        # Absolute Pfade: der 7z-Aufruf läuft mit cwd=user_dir – ein relativer
        # Archivpfad würde dort doppelt aufgelöst und das Archiv landet daneben
        user_dir = os.path.abspath(user_dir)
        db_path = os.path.abspath(db_path)
        _drop_partial_archives(user_dir)

        with tempfile.TemporaryDirectory() as tmp:
            db_copy = os.path.join(tmp, 'buch.db')
            damaged = not _snapshot_db(db_path, db_copy)
            # Erst danach nachsehen, was da ist: So ist jede Datei dabei, die der Schnappschuss schon nennt
            data = _data_files(user_dir) if scope == 'all' else DataFiles({}, {}, set())
            refused = (DAMAGED if damaged else DATABASE_TOO_LARGE if os.path.getsize(db_copy) > MAX_RESTORE_FILE_BYTES else
                       TOO_MANY if len(data.files) + len(data.folders) + 1 > MAX_RESTORE_ENTRIES else '')
            if refused and intact:
                raise BackupRefused(refused)
            try:
                part = _pack(user_dir, db_copy, data, damaged)
                members = archive_members(part)
                if 'buch.db' not in members:
                    raise BackupRefused(NO_DATABASE)
                missing = _missing(dict.fromkeys(data.files, '') | data.unusable, members, user_dir, db_copy) if scope == 'all' else {}
                _flush(part)
                size = os.path.getsize(part)
                archive = part.removesuffix(PART_SUFFIX)
                if os.path.lexists(archive):                            # während des Packens dazugekommen, etwa von Hand hineinkopiert
                    archive = _next_archive_path(user_dir, os.path.splitext(archive)[1], damaged)
                os.replace(part, archive)
            except BaseException:
                _drop_partial_archives(user_dir)
                raise
        for name, reason in sorted(missing.items()):
            print(f'Nicht in der Sicherung {os.path.basename(archive)}: {name!r} ({reason})', file=sys.stderr)
        return Created(archive, size, members, sorted(missing), refused)


class _SourceNotEmptied(OSError):
    """Ein Verzeichnis ist vollständig ans Ziel kopiert, seine Quelle ließ sich danach aber
    nicht (ganz) leeren. Nur in diesem Fall steht am Ziel verlässlich der ganze Bestand –
    bei jedem anderen Fehler von ``_move_entry`` ist die Quelle unberührt."""


def _remove_entry(path):
    """Datei, Link oder Verzeichnis (samt Inhalt) löschen. Ein Einhängepunkt (Volume) lässt
    sich nicht entfernen (EBUSY): Sein Inhalt wird gelöscht, das leere Verzeichnis bleibt."""
    if os.path.isdir(path) and not os.path.islink(path):
        for name in os.listdir(path):
            _remove_entry(os.path.join(path, name))
        try:
            os.rmdir(path)
        except OSError as e:
            if e.errno != errno.EBUSY:
                raise
    else:
        os.remove(path)


def _move_file(src, dst):
    """Datei nach ``dst`` verschieben und dabei eine vorhandene ersetzen.

    Auf ein anderes Dateisystem (EXDEV, z. B. einzeln eingebundenes Volume) geht
    ``os.replace`` nicht: Dann erst neben dem Ziel kopieren und von dort ersetzen, damit
    ``dst`` nie halb geschrieben dasteht.
    """
    try:
        os.replace(src, dst)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    tmp = dst + RESTORE_TMP_SUFFIX
    try:
        shutil.copy2(src, tmp, follow_symlinks=False)
        os.replace(tmp, dst)
    except BaseException:
        with suppress(OSError):
            os.remove(tmp)
        raise
    os.remove(src)


def _move_entry(src, dst):
    """Eintrag der obersten Ebene (Datei oder Verzeichnis) nach ``dst`` verschieben; ``dst``
    gibt es normalerweise noch nicht.

    ``os.rename`` scheitert, wenn Quelle und Ziel auf verschiedenen Dateisystemen liegen
    (EXDEV, z. B. ``backup/`` als Link auf ein anderes Laufwerk) oder ein Verzeichnis ein
    Einhängepunkt ist (EBUSY). Dann wird ein Verzeichnis kopiert – auch in ein vorhandenes,
    leeres Ziel hinein – und seine Quelle geleert; ein Einhängepunkt bleibt als leeres
    Verzeichnis stehen.
    """
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if e.errno not in (errno.EXDEV, errno.EBUSY):
            raise
    if os.path.islink(src) or not os.path.isdir(src):
        _move_file(src, dst)
        return
    # Kopieren ist nicht atomar wie rename: Bricht es ab, darf von einem neu angelegten
    # (oder leeren) Ziel nichts Halbes zurückbleiben – es würde sonst später für den
    # vollständigen Bestand gehalten und zurückgelegt. Die Quelle ist dann noch unberührt.
    fresh = not os.path.lexists(dst) or (
        os.path.isdir(dst) and not os.path.islink(dst) and not os.listdir(dst))
    try:
        shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
    except BaseException:
        if fresh:
            with suppress(OSError):
                _remove_entry(dst)
        raise
    try:
        _remove_entry(src)
    except OSError as e:
        raise _SourceNotEmptied(e.errno, f'Quelle ließ sich nach dem Kopieren nicht leeren: {e}') from e


def _check_7z_listing(sevenzip, archive):
    """7-Zip-Archiv auflisten, bevor es entpackt wird, und ablehnen, was nie in ein
    Datenverzeichnis gehört: absolute Pfade, Pfade mit ``..`` und Links. Erst das Entpacken
    wäre zu spät – ein Link im Archiv könnte spätere Einträge aus dem Zielverzeichnis hinaus
    schreiben lassen, bevor ``_check_staging`` ihn sieht.

    ``-t7z`` erzwingt das 7z-Format: Ein als ``.7zip`` getarntes tar oder zip wird sonst
    ebenfalls geöffnet (und entpackt), hier aber abgelehnt.

    Liefert ``(Anzahl der Einträge, Summe ihrer Größen, größte Einzeldatei)`` aus ``Path`` und ``Size`` der Liste – ``_check_extract_size``
    prüft sie vor dem Entpacken. Eine ``Size``, die keine Zahl aus ASCII-Ziffern ist, macht die Datei zu einem nicht lesbaren Archiv.
    """
    r = subprocess.run([sevenzip, 'l', '-slt', '-t7z', '--', archive],
                       capture_output=True, timeout=SEVENZIP_SECONDS, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise BackupRefused('Die Datei ist kein lesbares 7-Zip-Archiv.')
    in_entries = False
    count = total = largest = 0
    # Nur an \n trennen: str.splitlines träfe auch Zeichen wie U+0085 oder U+2028, die in
    # Dateinamen vorkommen dürfen – die Sicherung wäre dann nicht mehr zurückspielbar.
    for line in r.stdout.decode('utf-8', errors='replace').replace('\r\n', '\n').split('\n'):
        if line.strip() == '----------':
            in_entries = True    # davor steht der Kopf; sein „Path“ ist das Archiv selbst
            continue
        if not in_entries:
            continue
        if not line.strip():
            continue
        key, sep, value = line.partition(' = ')
        if not sep and not re.fullmatch(r'[A-Za-z][A-Za-z ]* =', line):
            # Jede Zeile eines Eintrags ist „Name = Wert“. Alles andere wäre die Fortsetzung
            # eines Dateinamens mit Zeilenumbruch – der Rest entginge der Pfadprüfung.
            raise BackupRefused(UNSAFE_PATH)
        if key == 'Path':
            count += 1
            if _unsafe_member(value):
                print(f'Sicherung abgelehnt, Pfad im Archiv: {value!r}', file=sys.stderr)
                raise BackupRefused(UNSAFE_PATH)
        elif key == 'Size':
            if not re.fullmatch(r'[0-9]{1,20}', value.strip()):
                raise BackupRefused('Die Datei ist kein lesbares 7-Zip-Archiv.')
            size = int(value)
            total += size
            largest = max(largest, size)
        elif key == 'Attributes':
            if any(re.fullmatch(r'l[-rwxsStT]{9}', token) for token in value.split()):
                raise BackupRefused(_LINKS_REJECTED)
        elif key in ('Symbolic Link', 'Hard Link') and value.strip():
            raise BackupRefused(_LINKS_REJECTED)
    if not in_entries:
        raise BackupRefused('Die Datei ist kein lesbares 7-Zip-Archiv.')
    return count, total, largest


def _check_extract_size(count, total, largest, staging):
    """Die Grenzen beim Entpacken prüfen, bevor etwas entpackt wird: höchstens ``MAX_RESTORE_ENTRIES`` Einträge, keine Datei über
    ``MAX_RESTORE_FILE_BYTES``, und nach dem Entpacken der ``total`` Bytes müssen noch ``RESTORE_SPACE_MARGIN`` Bytes frei sein (gemessen
    dort, wo ``staging`` liegt). Sonst ``BackupRefused`` mit festem Satz; am Datenverzeichnis ist dann nichts geändert."""
    if count > MAX_RESTORE_ENTRIES:
        raise BackupRefused(RESTORE_TOO_MANY)
    if largest > MAX_RESTORE_FILE_BYTES:
        raise BackupRefused(RESTORE_FILE_TOO_LARGE)
    folder = os.path.abspath(staging)
    while not os.path.isdir(folder) and os.path.dirname(folder) != folder:      # das Ziel kann erst beim Entpacken entstehen
        folder = os.path.dirname(folder)
    if shutil.disk_usage(folder).free < total + RESTORE_SPACE_MARGIN:
        raise BackupRefused(RESTORE_NO_SPACE)


def archive_members(archive):
    """Die Dateien eines eigenen Archivs (``create_backup``, auch noch unter ``.part``) als Menge relativer Pfade mit ``/`` – rein lesend. Damit
    vergleicht die Sicherung, was fehlt, und das Leeren des Bestands (``server/stock_reset.py``) löscht nur, was wirklich gesichert ist: Eine
    Warnung von 7-Zip (nicht lesbare Datei) gilt dort als Erfolg. ``BackupRefused``, wenn sich das Archiv nicht lesen lässt."""
    if archive.removesuffix(PART_SUFFIX).endswith('.zip'):
        try:
            with zipfile.ZipFile(archive) as zf:
                return {name.rstrip('/') for name in zf.namelist() if not name.endswith('/')}
        except (zipfile.BadZipFile, OSError) as exc:
            raise BackupRefused('Die Sicherung ließ sich nicht lesen.') from exc
    sevenzip = _find_sevenzip()
    if not sevenzip:
        raise BackupRefused('Kein 7-Zip installiert – die Sicherung lässt sich nicht lesen.')
    # -sccUTF-8: die Liste in UTF-8, nicht in der Codepage der Konsole – sonst fände sich „Müller.pdf“ nicht wieder
    r = subprocess.run([sevenzip, 'l', '-slt', '-sccUTF-8', '-t7z', '--', archive],
                       capture_output=True, timeout=SEVENZIP_SECONDS, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise BackupRefused('Die Sicherung ließ sich nicht lesen.')
    members, entry, entries = set(), {}, False
    # Nur an \n trennen (wie ``_check_7z_listing``): Dateinamen dürfen Zeichen wie U+2028 enthalten. Ein Eintrag endet an einer
    # Leerzeile und trägt jeden Schlüssel genau einmal, darunter immer „Path“, „Size“ und „Attributes“; ein Ordner hat ein „D“ im ersten
    # Wort seiner Attribute („D drwxr-xr-x“, schreibgeschützt „RD dr-xr-xr-x“). Streng gelesen: Eine Zeile, die nicht „Name = Wert“ ist, ein doppelter Schlüssel oder ein Eintrag ohne diese drei
    # Schlüssel wäre ein Dateiname mit Zeilenumbruch – dann gilt die Sicherung als nicht lesbar, statt dass ein Name sich als ein anderer
    # Eintrag ausgibt.
    for line in r.stdout.decode('utf-8', errors='surrogateescape').replace('\r\n', '\n').split('\n') + ['']:      # wie ``os.listdir`` die Namen liest
        if line.strip() == '----------':
            entries = True                   # davor steht der Kopf; sein „Path“ ist das Archiv selbst
            continue
        if not entries:
            continue
        if line.strip():
            if not re.fullmatch(r'[A-Za-z][A-Za-z ]* =( .*)?', line):
                raise BackupRefused('Die Sicherung ließ sich nicht lesen.')
            key, _sep, value = line.partition(' =')
            if key in entry:
                raise BackupRefused('Die Sicherung ließ sich nicht lesen.')
            entry[key] = value[1:] if value.startswith(' ') else value
            continue
        if entry:
            if not {'Path', 'Size', 'Attributes'} <= set(entry):
                raise BackupRefused('Die Sicherung ließ sich nicht lesen.')
            if 'D' not in entry['Attributes'].partition(' ')[0]:
                path = entry['Path']
                members.add(path.replace('\\', '/') if os.sep == '\\' else path)
        entry = {}
    return members


def _extract(archive, dest):
    """Archiv (.7zip/.7z mit 7-Zip, .zip per stdlib) nach ``dest`` entpacken."""
    sevenzip = _find_sevenzip()
    if sevenzip and archive.endswith(('.7zip', '.7z')):
        count, total, largest = _check_7z_listing(sevenzip, archive)
        _check_extract_size(count, total, largest, dest)
        r = subprocess.run([sevenzip, 'x', '-bd', '-y', '-t7z', f'-o{dest}', archive],
                           capture_output=True, timeout=_sevenzip_seconds(total), stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            print(f'7-Zip-Fehler beim Entpacken: {r.stderr.decode(errors="replace")[:2000]}', file=sys.stderr)
            raise BackupRefused(EXTRACT_FAILED)
    elif archive.endswith('.zip'):
        try:
            with zipfile.ZipFile(archive) as zf:
                # Größen aus dem Zentralverzeichnis: ``ZipExtFile`` liefert nie mehr als ``file_size`` Bytes
                infos = zf.infolist()
                _check_extract_size(len(infos), sum(info.file_size for info in infos),
                                    max((info.file_size for info in infos), default=0), dest)
                base = os.path.realpath(dest)
                for member in zf.namelist():
                    # Zip-Slip-Schutz: Ziel muss im Zielverzeichnis bleiben
                    target = os.path.realpath(os.path.join(dest, member))
                    if not (target == base or target.startswith(base + os.sep)):
                        print(f'Sicherung abgelehnt, Pfad im Archiv: {member!r}', file=sys.stderr)
                        raise BackupRefused(UNSAFE_PATH)
                zf.extractall(dest)
        except (zipfile.BadZipFile, zlib.error, EOFError):
            # BadZipFile: kein zip bzw. Prüfsumme falsch; zlib.error/EOFError: mitten im
            # Datenstrom beschädigt oder abgeschnitten
            raise BackupRefused('Archiv ist beschädigt und lässt sich nicht entpacken.') from None
    else:
        raise BackupRefused('Kein 7-Zip installiert – .7zip-Archiv kann nicht entpackt werden.')


def _drop_unwanted(staging):
    """Entfernt aus dem Zwischenverzeichnis, was nie zurückgespielt wird: Einträge der
    obersten Ebene, die von der Sicherung ausgenommen sind, und die Begleitdateien der Datenbank."""
    for name in os.listdir(staging):
        if name in _EXCLUDED_DIRS or name in _DB_SIDECARS:
            _remove_entry(os.path.join(staging, name))


def _database_state(db_file):
    """Eine Datenbankdatei nur lesend prüfen: ``(unversehrt, Stand des Schemas, Namen der Tabellen)`` – dieselbe Frage beim Sichern und beim Zurückspielen. Ein
    Fehler, der nichts über die Datei sagt (kein Platz, keine Rechte), ist eine Ausnahme."""
    try:
        with closing(_readonly(db_file)) as conn:
            check = conn.execute('PRAGMA quick_check').fetchall()
            user_version = conn.execute('PRAGMA user_version').fetchone()[0]
            tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.DatabaseError as failure:
        if not is_damage(failure):
            raise
        return False, 0, set()
    return check == [('ok',)], user_version, tables


# Ohne diese Tabellen ist es keine Datenbank der App; es gibt sie in jedem Stand
CORE_TABLES = {'Accounts', 'Bookings', 'ChartOfAccounts'}
# Die Ordner der App im Datenordner eines Benutzers
DATA_FOLDERS = {'Belege', 'Documents', 'invoices', 'quotes', 'logos'}


def _check_database(db_file):
    """Datenbank aus der Sicherung nur lesend prüfen: unversehrt, nicht leer, von der App und nicht neuer
    als das Programm."""
    try:
        unharmed, user_version, tables = _database_state(db_file)
    except sqlite3.DatabaseError as failure:
        raise BackupRefused('Die Datenbank in der Sicherung ließ sich nicht prüfen. Einzelheiten stehen im Server-Log.') from failure
    if not unharmed:
        raise BackupRefused('Die Datenbank in der Sicherung ist beschädigt.')
    if not tables:
        # Eine leere Datei gilt SQLite als gültige, leere Datenbank – zurückgespielt
        # ersetzte sie die Buchhaltung durch nichts
        raise BackupRefused('Die Datenbank in der Sicherung ist leer.')
    if not CORE_TABLES <= tables:
        raise BackupRefused('Die Datenbank in der Sicherung stammt nicht von uBuchhaltung.')
    if user_version > version.SCHEMA_VERSION:
        raise BackupRefused(
            f'Die Sicherung stammt aus einer neueren Programmversion '
            f'({version.describe_schema_version(user_version)}) und kann mit dieser Version '
            f'({version.describe_schema_version(version.SCHEMA_VERSION)}) nicht geöffnet werden.')


def _check_staging(staging, user_dir, wipe):
    """Entpacktes Archiv prüfen, bevor am Datenverzeichnis etwas geändert wird.

    Nimmt heraus, was nie zurückgespielt wird, und wirft ``BackupRefused`` mit Klartext,
    wenn die Sicherung nicht brauchbar ist.
    """
    # Links könnten beim Zurückspielen aus dem Datenverzeichnis hinausführen. Derselbe Durchlauf zählt auch für die Grenzen beim Entpacken
    # (Rückhalt zur Prüfung vor dem Entpacken, ``_check_extract_size``; den freien Platz prüft nur sie).
    entries = 0
    for root, dirs, files in os.walk(staging, followlinks=False):
        for name in dirs + files:
            path = os.path.join(root, name)
            if os.path.islink(path):
                raise BackupRefused(_LINKS_REJECTED)
            entries += 1
            if entries > MAX_RESTORE_ENTRIES:
                raise BackupRefused(RESTORE_TOO_MANY)
            info = os.lstat(path)
            if stat.S_ISREG(info.st_mode) and info.st_size > MAX_RESTORE_FILE_BYTES:
                raise BackupRefused(RESTORE_FILE_TOO_LARGE)

    if not os.path.isfile(os.path.join(staging, 'buch.db')):
        # Den Datenordner selbst gepackt statt seines Inhalts: Alles landete eine Ebene zu tief, und die Datenbank bliebe die heutige. Liegt eine unter den
        # Belegen oder Rechnungen, ist es nur eine Datei darin
        for root, dirs, files in os.walk(staging):
            if root == staging:
                dirs[:] = [name for name in dirs if name not in DATA_FOLDERS]
            if 'buch.db' in files:
                folder = os.path.relpath(root, staging).replace(os.sep, '/')
                raise BackupRefused(f'Die Datenbank liegt im Archiv in einem Unterordner („{folder if len(folder) <= 80 else folder[:79] + "…"}“). Bitte '
                                    'den Inhalt dieses Ordners packen, nicht den Ordner selbst. Am Datenverzeichnis wurde nichts geändert.')
    _drop_unwanted(staging)
    if not os.listdir(staging):
        raise BackupRefused('Archiv enthält keine Daten.')

    db_file = os.path.join(staging, 'buch.db')
    if os.path.isfile(db_file):
        _check_database(db_file)
        # Das nur lesende Öffnen einer Datenbank im WAL-Modus legt -wal/-shm neu an
        _drop_unwanted(staging)
    elif wipe:
        raise BackupRefused('Die Sicherung enthält keine Datenbank – ‚vorher löschen‘ '
                            'würde alle Daten entfernen.')

    if wipe and os.listdir(staging) == ['buch.db']:
        # Eine Sicherung „nur DB“ bringt keine Belege und übrigen Dateien mit zurück
        if any(name != 'buch.db' and name not in _DB_SIDECARS and name not in _EXCLUDED_DIRS
               for name in os.listdir(user_dir)):
            raise BackupRefused('Die Sicherung enthält nur die Datenbank – ‚vorher löschen‘ '
                                'würde alle Belege und übrigen Dateien entfernen. Bitte ohne '
                                '‚vorher löschen‘ zurückspielen.')

    if not wipe:
        # Überschreiben kann keine Datei über ein Verzeichnis legen (und umgekehrt)
        for root, dirs, files in os.walk(staging):
            rel_root = os.path.relpath(root, staging)
            for name in dirs + files:
                rel = os.path.normpath(os.path.join(rel_root, name))
                target = os.path.join(user_dir, rel)
                if not os.path.lexists(target):
                    continue
                if name in dirs and not os.path.isdir(target):
                    raise BackupRefused(f'Das Verzeichnis „{rel}“ aus der Sicherung lässt sich '
                                        f'nicht über eine vorhandene Datei zurückspielen.')
                if name not in dirs and os.path.isdir(target):
                    raise BackupRefused(f'Die Datei „{rel}“ aus der Sicherung lässt sich '
                                        f'nicht über ein vorhandenes Verzeichnis zurückspielen.')


def _replace_all(staging, user_dir):
    """Datenverzeichnis (außer backup/, users/, tests/, upload_tmp/) durch den Inhalt von ``staging`` ersetzen.

    Der vorherige Stand wird nach backup/replaced_* verschoben, nicht gelöscht: Erst wenn
    alles an seinem Platz ist, wird er entfernt; bei einem Fehler wird er zurückgelegt.
    """
    replaced = tempfile.mkdtemp(prefix='replaced_', dir=backup_dir(user_dir))
    moved_out, moved_in = [], []
    try:
        for name in os.listdir(user_dir):
            if name in _EXCLUDED_DIRS:
                continue
            try:
                _move_entry(os.path.join(user_dir, name), os.path.join(replaced, name))
            except _SourceNotEmptied:
                # Vollständig in replaced_*, die Quelle aber nur halb geleert: muss zurück
                moved_out.append(name)
                raise
            # Nur was vollständig drüben ist, wird im Fehlerfall zurückgelegt. Bricht das
            # Kopieren selbst ab, steht das Original noch unberührt da – eine halbe Kopie in
            # replaced_* darf nie darübergelegt werden (sie wird mit replaced_* verworfen).
            moved_out.append(name)
        for name in os.listdir(staging):
            try:
                _move_entry(os.path.join(staging, name), os.path.join(user_dir, name))
            except _SourceNotEmptied:
                pass              # vollständig angekommen; der Rest im Zwischenordner wird verworfen
            moved_in.append(name)
    except Exception as e:
        stuck = False
        for name in reversed(moved_in):
            try:
                _remove_entry(os.path.join(user_dir, name))
            except OSError:
                stuck = True
        for name in reversed(moved_out):
            if not os.path.lexists(os.path.join(replaced, name)):
                continue          # nicht verschoben (rename gescheitert): liegt noch an seinem Platz
            try:
                _move_entry(os.path.join(replaced, name), os.path.join(user_dir, name))
            except _SourceNotEmptied:
                pass              # vollständig zurück; replaced_* wird unten ohnehin entfernt
            except OSError:
                stuck = True
        if stuck:
            # replaced_* bleibt bewusst liegen: Dort steht, was nicht zurückgelegt werden konnte
            raise BackupRefused(
                'Wiederherstellen abgebrochen, und der vorherige Stand konnte nicht '
                f'vollständig zurückgelegt werden. Er liegt in backup/{os.path.basename(replaced)} '
                '– bitte von dort zurückkopieren und den Ordner erst danach löschen. '
                'Einzelheiten stehen im Server-Log.') from e
        shutil.rmtree(replaced, ignore_errors=True)
        raise BackupRefused(
            'Wiederherstellen abgebrochen, der vorherige Stand ist unverändert. '
            'Einzelheiten stehen im Server-Log.') from e
    shutil.rmtree(replaced, ignore_errors=True)


def _overlay(staging, user_dir):
    """Dateien der Sicherung über das Datenverzeichnis legen; Vorhandenes, das nicht in
    der Sicherung steht, bleibt liegen.

    Die Datenbank kommt als letzte Datei: Scheitert vorher etwas, ist sie noch die alte und
    passt zu den übrigen, unveränderten Dateien.
    """
    db_src = os.path.join(staging, 'buch.db')
    replaces_db = os.path.isfile(db_src)
    try:
        for root, dirs, files in os.walk(staging):
            rel_root = os.path.relpath(root, staging)
            target_root = user_dir if rel_root == '.' else os.path.join(user_dir, rel_root)
            os.makedirs(target_root, exist_ok=True)       # auch leere Verzeichnisse der Sicherung
            for name in files:
                if rel_root == '.' and name == 'buch.db':
                    continue
                _move_file(os.path.join(root, name), os.path.join(target_root, name))
    except OSError as e:
        # Überschreiben lässt sich nicht zurücknehmen – sagen, was der Stand ist
        raise BackupRefused(
            'Wiederherstellen abgebrochen: Ein Teil der Dateien ist bereits zurückgespielt'
            + (', die Datenbank ist noch die bisherige' if replaces_db else '')
            + '. Bitte die Ursache beheben (Einzelheiten stehen im Server-Log) und erneut zurückspielen.') from e
    if replaces_db:
        try:
            _move_file(db_src, os.path.join(user_dir, 'buch.db'))
        except OSError as e:
            raise BackupRefused(OVERLAY_DB_FAILED) from e
        # Journal/WAL gehören zur alten Datei und würden die zurückgespielte beschädigen
        left = None
        for name in _DB_SIDECARS:
            path = os.path.join(user_dir, name)
            try:
                if os.path.lexists(path):
                    os.remove(path)
            except OSError as e:
                left = e                                # die übrigen trotzdem entfernen
        if left is not None:
            raise BackupRefused(OVERLAY_SIDECARS_LEFT) from left


def has_archive(user_dir, archive_name):
    """Gibt es in backup/ eine reguläre Datei dieses Namens (kein Link)? Dieselbe Frage, die ``restore_backup`` als Erstes
    stellt – für Aufrufer, die sie beantwortet haben wollen, bevor sie etwas sperren."""
    archive = os.path.join(user_dir, 'backup', os.path.basename(archive_name))
    return os.path.isfile(archive) and not os.path.islink(archive)


NO_DATABASE_RESTORED = 'Das Archiv enthält keine Datenbank: Die Buchungen sind unverändert.'
FORMER_LOST = 'Die bisherige, nicht lesbare Datenbank ließ sich nicht aufheben. Einzelheiten stehen im Server-Log.'
SOUND_NOT_KEPT = ('Die heutige Datenbank ist unversehrt, aber neuer als das Programm oder gerade gesperrt, und ließ sich vor dem Ersetzen nicht im Ordner '
                  'backup/ aufheben (Platz, Schreibrechte). Am Datenverzeichnis wurde nichts geändert. Einzelheiten stehen im Server-Log.')
Restored = collections.namedtuple('Restored', 'database former lost', defaults=(None, False))
Restored.__doc__ = """Was ``restore_backup`` getan hat. ``database``: Die Datenbank ist ersetzt (sonst kamen nur Dateien zurück); ``former``: der Name, unter dem die
bisherige bei den Sicherungen liegt, sonst ``None``; ``lost``: Sie hätte dort liegen sollen, und das ist gescheitert (``_keep_unusable_database``)."""


def _keep_unusable_database(user_dir):
    """Lässt sich die heutige Datenbank nicht öffnen – beschädigt oder neuer als das Programm –, sie vor dem Ersetzen in backup/ aufheben
    (``JJJJMMTT_ersetzt[_n]_buch.db``): Was nach der letzten Sicherung dazukam, steht nur in ihr. Returns ``(Name oder None, ob das Aufheben gescheitert ist)``.
    Scheitert es bei einer beschädigten, geht es weiter: Auf einer sterbenden Platte zählt die Sicherung. Eine unversehrte (auch eine nur gesperrte) wird nie
    ersetzt, ohne aufgehoben zu sein (``BackupRefused``)."""
    path = os.path.join(user_dir, 'buch.db')
    if not os.path.exists(path):
        return None, False
    # Ein offenes Journal zurückrollen, wie es jedes Öffnen tut: Ohne es wäre die aufgehobene Datei halb geschrieben
    with suppress(sqlite3.Error), closing(sqlite3.connect(path)) as conn:
        conn.execute('PRAGMA user_version').fetchone()
    try:
        try:
            unharmed, user_version, _tables = _database_state(path)
            unharmed = unharmed and not is_damaged(path)
            if unharmed and user_version <= version.SCHEMA_VERSION:
                return None, False
        except sqlite3.DatabaseError as failure:                        # nicht zu prüfen: gesperrt ist nicht beschädigt, alles andere (Lesefehler, keine Rechte) wie beschädigt
            print(f'Die bisherige Datenbank ließ sich nicht prüfen: {failure}', file=sys.stderr)
            unharmed = _reports(failure, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        folder, stamp, number = backup_dir(user_dir), datetime.now().strftime('%Y%m%d'), 1
        name = f'{stamp}_ersetzt_buch.db'
        while os.path.lexists(os.path.join(folder, name)):
            number += 1
            name = f'{stamp}_ersetzt_{number}_buch.db'
        _put_aside(path, os.path.join(folder, name), unharmed)
        return name, False
    except (OSError, sqlite3.DatabaseError) as failure:
        if unharmed:
            raise BackupRefused(SOUND_NOT_KEPT) from failure
        print(f'Die bisherige Datenbank wurde vor dem Zurückspielen nicht aufgehoben: {failure}', file=sys.stderr)
        return None, True


def _put_aside(path, target, unharmed):
    """Die Datenbank ``path`` zusätzlich unter ``target`` führen, bevor eine andere Datei an ihre Stelle tritt: als zweiten Namen derselben Datei – das braucht
    keinen Platz –, wo es den nicht gibt (anderes Dateisystem), als Kopie. Steht ein Teil einer unversehrten noch in ``buch.db-wal``, als Schnappschuss."""
    wal = path + '-wal'
    pending = unharmed and os.path.exists(wal) and os.path.getsize(wal) > 0
    if not pending:
        with suppress(OSError, NotImplementedError):
            os.link(os.path.realpath(path), target)
            return
    part = target + PART_SUFFIX
    try:
        if pending:
            _snapshot_db(path, part)
            with closing(sqlite3.connect(part)) as conn:                # eine Datei für sich, ohne ``-wal`` und ``-shm`` daneben
                conn.execute('PRAGMA journal_mode = DELETE')
        else:
            shutil.copyfile(path, part)
        with suppress(OSError):
            shutil.copystat(path, part)                                 # auch die Rechte: Was nur der Benutzer lesen darf, bleibt so
        os.replace(part, target)
    except BaseException:
        with suppress(OSError):
            os.remove(part)
        raise


def _drop_needless_copy(user_dir, name, before):
    """Nach einem gescheiterten Zurückspielen: Steht die bisherige Datenbank (``before``: ihr ``os.stat``) noch oder wieder an ihrem Platz, ist die aufgehobene
    (``name``) überflüssig – sonst legte jeder Versuch eine weitere an."""
    path, kept = os.path.join(user_dir, 'buch.db'), os.path.join(user_dir, 'backup', name)
    with suppress(OSError):
        now = os.stat(path)
        # Größe und Zeit dazu: Manches Netzlaufwerk nennt für jede Datei dieselbe Nummer
        untouched = os.path.samestat(before, now) and (before.st_size, before.st_mtime_ns) == (now.st_size, now.st_mtime_ns)
        if untouched or same_content(kept, path):
            os.remove(kept)


def restore_backup(user_dir, archive_name, wipe=False):
    """Backup wiederherstellen – erst prüfen, dann ersetzen.

    archive_name: Dateiname (ohne Pfad) aus <UserDir>/backup/.

    Das Archiv wird zuerst in ein Zwischenverzeichnis backup/restore_* entpackt und
    dort geprüft (keine symbolischen Links, Datenbank lesbar und nicht neuer als das
    Programm). Scheitert das, wirft die Funktion ``BackupRefused`` (eine ``RuntimeError``) und das
    Datenverzeichnis ist unverändert; ein unbekanntes Archiv oder ein Link als Archiv ist ``BackupNotFound``.
    Nicht zurückgespielt werden backup/, users/, tests/ und upload_tmp/ sowie die
    Begleitdateien der Datenbank (buch.db-journal/-wal/-shm). Returns :class:`Restored`.

    wipe=True: vorhandene Daten (außer backup/, users/, tests/ und upload_tmp/) werden durch die
    Sicherung ersetzt, die dafür eine Datenbank enthalten muss. Besteht sie nur aus der
    Datenbank, wird abgelehnt, solange im Datenverzeichnis noch anderes liegt (Belege
    usw. gingen sonst verloren). Der vorherige Stand wird verschoben und erst nach
    Erfolg gelöscht; bei einem Fehler kommt er zurück.
    Sonst werden bestehende Dateien überschrieben und übrige bleiben liegen.
    """
    with _exclusive(user_dir):
        # Kein Pfad-Traversal: nur Basename, muss im backup-Verzeichnis liegen
        archive_name = os.path.basename(archive_name)
        archive = os.path.join(user_dir, 'backup', archive_name)
        if not os.path.isfile(archive) or os.path.islink(archive):
            raise BackupNotFound(NOT_FOUND)

        bdir = backup_dir(user_dir)
        # Reste abgebrochener Läufe (Absturz): in restore_* liegt nur entpackter Archivinhalt.
        # replaced_* wird nie automatisch gelöscht – nach einem Absturz steht dort der
        # vorherige Stand.
        for name in os.listdir(bdir):
            path = os.path.join(bdir, name)
            if name.startswith('restore_') and os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, ignore_errors=True)

        staging = tempfile.mkdtemp(prefix='restore_', dir=bdir)
        try:
            _extract(archive, staging)
            _check_staging(staging, user_dir, wipe)
            database = os.path.isfile(os.path.join(staging, 'buch.db'))
            former, lost = _keep_unusable_database(user_dir) if database else (None, False)
            before = os.stat(os.path.join(user_dir, 'buch.db')) if former else None
            try:
                (_replace_all if wipe else _overlay)(staging, user_dir)
            except BaseException:
                if former:
                    _drop_needless_copy(user_dir, former, before)
                raise
            return Restored(database, former, lost)
        finally:
            shutil.rmtree(staging, ignore_errors=True)


# ── Herunterladen ────────────────────────────────────────────────────────────
DOWNLOAD_CHUNK = 1024 * 1024
# So lange wartet das Öffnen eines Downloads auf die Sperre des Datenverzeichnisses (ein zweiter Download hält sie nur
# für das Öffnen; eine laufende Sicherung oder Wiederherstellung dauert länger – dann wird abgelehnt)
DOWNLOAD_WAIT_SECONDS = 5
# Höchste Dauer für das Senden EINES Stücks (``DOWNLOAD_CHUNK``): Ein Client, der nicht mehr liest, hält sonst die
# Verbindung und die offene Datei unbegrenzt
DOWNLOAD_SEND_TIMEOUT = 120

# Kopie der Datenbank vor einer Programm-Umstellung (db/schema.py ``_backup_before_migration``):
# JJJJMMTT_vor_<Version>[_n]_<Datei>; die Datei des Benutzers heißt buch.db.
_MIGRATION_NAME = re.compile(r'[0-9]{8}_vor_([0-9]+\.[0-9]+\.[0-9]+)(?:_[0-9]+)?_buch\.db')

# Die Datenbank, die sich nicht öffnen ließ und beim Zurückspielen ersetzt wurde (``_keep_unusable_database``)
_FORMER_NAME = re.compile(r'[0-9]{8}_ersetzt(?:_[0-9]+)?_buch\.db')

# kind: 'archive' (Archiv der Datensicherung), 'migration' (Kopie der Datenbank vor einer Umstellung, ``version`` nennt
# die Programmversion, auf die umgestellt wurde) oder 'former' (eine beim Zurückspielen ersetzte Datenbank)
BackupEntry = collections.namedtuple('BackupEntry', 'name kind size mtime version')

DOWNLOAD_NOT_FOUND = 'Diese Sicherung gibt es nicht.'
DOWNLOAD_FOREIGN = 'Sicherungen lassen sich nur über die Seite „Daten“ herunterladen.'
DELETE_FAILED = 'Die Sicherung ließ sich nicht löschen – Einzelheiten stehen im Server-Log.'


def _plain_name(name):
    """Ist ``name`` der Name einer Datei, die in backup/ liegen darf und sich herunterladen lässt? Nur ein reiner Dateiname
    (kein Pfadanteil, kein Laufwerk, kein NUL), nichts Verstecktes, keine Zwischenordner (restore_*, replaced_*) und keine
    Teildateien."""
    if not isinstance(name, str) or not 1 <= len(name) <= 255 or not _encodable(name):
        return False
    if name != os.path.basename(name) or any(char in name for char in ('/', '\\', '\0', ':')):
        return False
    return not (name.startswith(('.', 'restore_', 'replaced_')) or name.endswith(('.part', '.tmp')))


def downloadable_backups(user_dir):
    """Was in backup/ zum Herunterladen angeboten wird, neueste zuerst: die Archive der Datensicherung (wie ``list_backups``),
    die Kopien der Datenbank vor einer Programm-Umstellung und beim Zurückspielen ersetzte Datenbanken – nur reguläre Dateien, nie ein Ordner (restore_*, replaced_*)
    oder ein Link. backup/ wird dabei nicht angelegt (fehlt der Ordner, ist die Liste leer)."""
    try:
        scan = os.scandir(os.path.join(user_dir, 'backup'))
    except OSError:
        return []
    entries = []
    with scan:
        for entry in scan:
            name = entry.name
            if not _plain_name(name):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if name.endswith(('.7zip', '.7z', '.zip')) and 'Backup' in name:
                entries.append(BackupEntry(name, 'archive', info.st_size, info.st_mtime, None))
                continue
            if _FORMER_NAME.fullmatch(name):
                entries.append(BackupEntry(name, 'former', info.st_size, info.st_mtime, None))
            migration = _MIGRATION_NAME.fullmatch(name)
            if migration:
                entries.append(BackupEntry(name, 'migration', info.st_size, info.st_mtime, migration.group(1)))
    return sorted(entries, key=lambda item: (item.mtime, item.name), reverse=True)


def open_download(user_dir, name):
    """Eine Sicherung aus ``downloadable_backups`` zum Lesen öffnen: ``(Dateiobjekt, BackupEntry)``, wobei die Größe die der
    geöffneten Datei ist. Der Name wird kurz unter ``_exclusive`` geprüft und geöffnet (läuft dort gerade eine Sicherung oder
    Wiederherstellung, ``BackupRefused``); gelesen wird danach ohne die Sperre aus dem offenen Deskriptor – eine Datei, die
    inzwischen verschwindet, liefert sich trotzdem zu Ende. Alles, was nicht in der Liste steht oder beim Öffnen keine reguläre
    Datei direkt in backup/ ist (ein Link, ein anderer Ort), ist ``BackupNotFound``. Der Aufrufer schließt das Dateiobjekt."""
    if not _plain_name(name):
        raise BackupNotFound(DOWNLOAD_NOT_FOUND)
    with _exclusive(user_dir, wait=DOWNLOAD_WAIT_SECONDS):
        entry = next((item for item in downloadable_backups(user_dir) if item.name == name), None)
        if entry is None:
            raise BackupNotFound(DOWNLOAD_NOT_FOUND)
        path = os.path.join(user_dir, 'backup', name)
        # backup/ selbst darf ein Link sein (anderes Laufwerk), die Datei darin nicht
        if os.path.dirname(os.path.realpath(path)) != os.path.realpath(os.path.join(user_dir, 'backup')):
            raise BackupNotFound(DOWNLOAD_NOT_FOUND)
        if not hasattr(os, 'O_NOFOLLOW') and os.path.islink(path):
            raise BackupNotFound(DOWNLOAD_NOT_FOUND)
        try:
            # O_NOFOLLOW: Wird die Datei zwischen Liste und Öffnen durch einen Link ersetzt, scheitert das Öffnen.
            # O_NONBLOCK: Wäre es inzwischen eine Pipe, wartete das Öffnen sonst auf einen Schreiber (unter der Sperre);
            # an einer regulären Datei ändert es nichts, und alles andere lehnt die Prüfung darunter ab
            descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
                                 | getattr(os, 'O_BINARY', 0))
        except OSError:
            raise BackupNotFound(DOWNLOAD_NOT_FOUND) from None
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise BackupNotFound(DOWNLOAD_NOT_FOUND)
            if hasattr(os, 'O_NONBLOCK'):
                os.set_blocking(descriptor, True)       # gelesen wird wartend: Ein leeres Lesen gälte als Dateiende
            return os.fdopen(descriptor, 'rb', buffering=0), entry._replace(size=info.st_size)
        except BaseException:
            os.close(descriptor)
            raise


def copy_to(src, size, write, chunk=DOWNLOAD_CHUNK):
    """Höchstens ``size`` Bytes von ``src`` in Stücken bis ``chunk`` an ``write`` geben und die Zahl der gesendeten Bytes
    liefern. Ist die Datei kürzer geworden, als ``size`` es erwartet, endet die Schleife früher (die Zahl ist dann kleiner)."""
    sent = 0
    while sent < size:
        block = src.read(min(chunk, size - sent))
        if not block:
            break
        write(block)
        sent += len(block)
    return sent


# ── Löschen ──────────────────────────────────────────────────────────────────
def delete_backup(user_dir, name):
    """Eine Sicherung aus ``downloadable_backups`` löschen und ihren ``BackupEntry`` liefern (der Name darin stammt aus der Liste, nicht
    aus der Anfrage). Alles, was nicht in der Liste steht – ein unbekannter Name, ein Pfadanteil, restore_*/replaced_*, eine Teildatei, ein
    Ordner, ein Link –, ist ``BackupNotFound`` und bleibt unangetastet; ebenso eine Datei, die nicht direkt in backup/ liegt (``realpath``;
    backup/ selbst darf ein Link sein). Läuft für das Verzeichnis gerade eine Sicherung oder Wiederherstellung (``_exclusive``), wird
    abgelehnt (``BackupRefused``), ohne zu warten. Scheitert das Entfernen, hängt die Ursache an der Verkettung (``from e``: der Aufrufer
    schreibt sie ins Server-Log), die Meldung ist ``DELETE_FAILED``."""
    if not _plain_name(name):
        raise BackupNotFound(DOWNLOAD_NOT_FOUND)
    with _exclusive(user_dir):
        entry = next((item for item in downloadable_backups(user_dir) if item.name == name), None)
        if entry is None:
            raise BackupNotFound(DOWNLOAD_NOT_FOUND)
        path = os.path.join(user_dir, 'backup', name)
        if os.path.dirname(os.path.realpath(path)) != os.path.realpath(os.path.join(user_dir, 'backup')):
            raise BackupNotFound(DOWNLOAD_NOT_FOUND)
        try:
            os.remove(path)
        except FileNotFoundError:
            raise BackupNotFound(DOWNLOAD_NOT_FOUND) from None
        except OSError as e:
            raise BackupRefused(DELETE_FAILED) from e
        return entry


# ── Reste abgebrochener Wiederherstellungen ─────────────────────────────────
# ``folders``: die Ordner ``backup/replaced_*`` als ``BackupEntry`` (``kind`` ist ``'replaced'``, ``size`` ist die Größe samt Inhalt);
# ``temp_files``: die Pfade der Kopien ``*.restore_tmp`` relativ zum Datenordner (mit ``/``)
Leftovers = collections.namedtuple('Leftovers', 'folders temp_files')
# Beim Entfernen weicht die Zahl der Kopien von der Zahl ab, die die Seite gezeigt hat (``remove_restore_leftovers``)
LEFTOVERS_CHANGED = ('Die Reste haben sich inzwischen geändert – bitte die Seite neu laden. '
                     'Es wurde nichts entfernt.')


def referenced_paths(user_dir, stored):
    """Die aufgelösten Pfade (``realpath``, ``normcase``) zu den gespeicherten Dateipfaden ``stored`` – Belege und Dokumente der Rechnungen
    und Angebote, wie sie in der Datenbank stehen (``Database.stored_file_paths``). Ein relativer Wert zählt vom Arbeitsverzeichnis UND vom
    Datenordner aus: So ist jede Lesart erfasst, mit der eine Seite ihn öffnet."""
    found = set()
    for value in stored:
        if not isinstance(value, str) or not value or '\0' in value:
            continue
        for candidate in ((value,) if os.path.isabs(value) else (value, os.path.join(user_dir, value))):
            try:
                found.add(os.path.normcase(os.path.realpath(candidate)))
            except (OSError, ValueError):
                continue
    return found


def _folder_size(path):
    """Die Größe aller Dateien unter ``path`` (``lstat``, ohne einem Link zu folgen)."""
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
    return total


def restore_leftovers(user_dir, referenced):
    """Was eine abgebrochene Wiederherstellung liegen gelassen hat – rein lesend, es wird nichts angelegt: ``Leftovers``.

    * Ordner ``replaced_*`` direkt in ``backup/``: nur echte Ordner, kein Link. In einem solchen Ordner liegt der Stand vor der
      Wiederherstellung, er kann der einzige vollständige sein.
    * Kopien ``*.restore_tmp`` (``_move_file``) im Datenordner, ohne ``_EXCLUDED_DIRS`` und ohne einem Link zu folgen: nur reguläre
      Dateien, neben denen die Datei ohne die Endung liegt (das Ziel, das sie ersetzen sollte) und die kein Beleg und kein Dokument einer
      Rechnung ist (``referenced``: die Menge der aufgelösten Pfade aus ``referenced_paths``, oder eine Funktion, die sie liefert – sie
      wird nur gerufen, wenn es überhaupt Kopien gibt). So trifft es nie einen Beleg, der zufällig so heißt."""
    folders = []
    folder = os.path.join(user_dir, 'backup')
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    for name in names:
        if not name.startswith('replaced_') or not _encodable(name):
            continue
        path = os.path.join(folder, name)
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode):               # ``lstat``: ein Link ist kein Ordner
            folders.append(BackupEntry(name, 'replaced', _folder_size(path), info.st_mtime, None))
    copies = []
    for root, dirs, files in os.walk(user_dir, followlinks=False):
        if root == user_dir:
            dirs[:] = [name for name in dirs if name not in _EXCLUDED_DIRS]
        for name in files:
            if len(name) <= len(RESTORE_TMP_SUFFIX) or not name.endswith(RESTORE_TMP_SUFFIX):
                continue
            path = os.path.join(root, name)
            try:
                regular = stat.S_ISREG(os.lstat(path).st_mode)
            except OSError:
                continue
            if regular and os.path.lexists(path[:-len(RESTORE_TMP_SUFFIX)]):
                copies.append(path)
    temp_files = []
    if copies:
        known = referenced() if callable(referenced) else referenced
        temp_files = sorted(os.path.relpath(path, user_dir).replace(os.sep, '/') for path in copies
                            if os.path.normcase(os.path.realpath(path)) not in known)
    return Leftovers(folders, temp_files)


def remove_restore_leftovers(user_dir, folder_names, temp_files, referenced, temp_count):
    """Die ausgewählten Reste entfernen und ``(Zahl der Ordner, Zahl der Dateien)`` liefern. Die Liste wird unter ``_exclusive`` (ohne zu
    warten: läuft eine Sicherung oder Wiederherstellung, ``BackupRefused(BUSY)``) neu gebildet; entfernt wird nur, was darin steht –
    ein Ordner, dessen Name in ``folder_names`` steht, und mit ``temp_files`` alle Kopien. ``temp_count`` ist die Zahl der Kopien, die die Seite
    gezeigt hat (``None``: keine gültige Angabe): Mit ``temp_files`` muss die frisch gebildete Liste genau so viele nennen, sonst
    ``BackupRefused(LEFTOVERS_CHANGED)`` und nichts wird entfernt – auch kein Ordner; ohne ``temp_files`` zählt die Zahl nicht. Ein Link wird nie
    verfolgt (``_remove_entry``). Scheitert das Entfernen, ist die Ausnahme die des Betriebssystems; was davor entfernt war, bleibt entfernt."""
    with _exclusive(user_dir):
        found = restore_leftovers(user_dir, referenced)
        if temp_files and len(found.temp_files) != temp_count:
            raise BackupRefused(LEFTOVERS_CHANGED)
        chosen = set(folder_names)
        folders = [entry.name for entry in found.folders if entry.name in chosen]
        files = found.temp_files if temp_files else []
        for name in folders:
            _remove_entry(os.path.join(user_dir, 'backup', name))
        for relative in files:
            os.remove(os.path.join(user_dir, relative))
        return len(folders), len(files)
