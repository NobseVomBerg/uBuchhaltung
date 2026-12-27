# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Document Parser for receipts and bank statements
Supports PDF parsing with text extraction and OCR fallback
"""
import errno
import logging
import os
import re
import json
import secrets
import shutil
import stat
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
from datetime import datetime
from typing import Dict, List, Optional, Tuple
try:
    import pdfplumber
    PDFPLUMBER_AVAILABLE = True
except ImportError:
    pdfplumber = None
    PDFPLUMBER_AVAILABLE = False
from pathlib import Path

import childproc
from importers import pdftext, wire
from importers.pdftext import WORD_START, foreign_iban as read_foreign_iban, spaced_name
from money import parse_amount

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_log = logging.getLogger(__name__)

# ── SQL-Log-Rotation ─────────────────────────────────────────────────────────
# Audit-Logs (sql_operations.log/.sql) werden ab dieser Größe rotiert und
# komprimiert archiviert (7-Zip falls installiert, sonst gzip). Archive werden
# nie automatisch gelöscht (Audit-Trail).
SQL_LOG_MAX_BYTES = 5 * 1024 * 1024

_rotate_lock = threading.Lock()
_sevenzip_path = ''   # '' = noch nicht gesucht, None = nicht vorhanden


def _find_sevenzip():
    """7-Zip-Binary suchen (PATH, dann Windows-Standardpfade). Ergebnis gecacht."""
    global _sevenzip_path
    if _sevenzip_path == '':
        found = None
        for name in ('7z', '7zz', '7za', '7zr'):   # 7zz = offizielles Linux-Binary (Debian-Paket "7zip")
            p = shutil.which(name)
            if p:
                found = p
                break
        if found is None and os.name == 'nt':
            for p in (r'C:\Program Files\7-Zip\7z.exe',
                      r'C:\Program Files (x86)\7-Zip\7z.exe'):
                if os.path.isfile(p):
                    found = p
                    break
        _sevenzip_path = found
    return _sevenzip_path


def compress_rotated_log(path):
    """Rotierte Log-Datei komprimieren: 7-Zip falls verfügbar, sonst gzip.

    Löscht das Original nur nach erfolgreicher Kompression; schlägt sie fehl,
    bleibt die unkomprimierte Datei liegen (kein Datenverlust im Audit-Trail).
    """
    try:
        exe = _find_sevenzip()
        if exe:
            import subprocess
            result = subprocess.run(
                [exe, 'a', '-bd', '-y', path + '.7z', path],
                capture_output=True, timeout=300)
            if result.returncode == 0 and os.path.isfile(path + '.7z'):
                os.remove(path)
                return path + '.7z'
        import gzip
        with open(path, 'rb') as src, gzip.open(path + '.gz', 'wb') as dst:
            shutil.copyfileobj(src, dst)
        os.remove(path)
        return path + '.gz'
    except Exception:
        return None  # Original bleibt unkomprimiert erhalten


def _rotate_if_needed(path):
    """Log-Datei ab SQL_LOG_MAX_BYTES wegrotieren (Zeitstempel-Name) und im
    Hintergrund komprimieren. Thread-sicher; no-op wenn Datei fehlt/klein ist."""
    try:
        if os.path.getsize(path) < SQL_LOG_MAX_BYTES:
            return
    except OSError:
        return
    with _rotate_lock:
        try:
            if os.path.getsize(path) < SQL_LOG_MAX_BYTES:
                return  # anderer Thread hat bereits rotiert
        except OSError:
            return
        dirname, fname = os.path.split(path)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        rotated = os.path.join(dirname, f"{stamp}_{fname}")
        n = 1
        while os.path.exists(rotated) or os.path.exists(rotated + '.7z') or os.path.exists(rotated + '.gz'):
            rotated = os.path.join(dirname, f"{stamp}-{n}_{fname}")
            n += 1
        os.replace(path, rotated)
    threading.Thread(target=compress_rotated_log, args=(rotated,), daemon=True).start()


# ── SQL-Protokoll: Zerlegung und Maske ───────────────────────────────────────
_SQL_OPENER = re.compile(r"['\"`\[]|--|/\*")
_SQL_WHITESPACE = re.compile(r'[ \t\n\f\r]+')                      # der Leerraum der SQLite-Zerlegung: nicht ``str.split`` (kein NBSP) und kein ``\v`` (für SQLite ein ungültiges Zeichen)
_log_mask = None                                                 # (Muster, Übersetzungstabelle) der maskierten Zeichen: beim ersten Bedarf gebaut (``_log_mask_tables``)
_LOG_ESCAPES = {'\n': '\\n', '\r': '\\r', '\t': '\\t'}


def sql_pieces(sql):
    """Der SQL-Text als Liste von Stücken ``(Art, Text)``; aneinandergehängt ergeben sie den Text. Arten: ``'quoted'`` (Zeichenkette oder
    Bezeichner in Anführungszeichen: ``'…'``, ``"…"``, ```…```, ``[…]``; ein verdoppeltes Zeichen steht darin), ``'comment'`` (``--`` bis
    einschließlich Zeilenende, ``/* … */``) und ``'code'`` (alles andere). Wer einen Befehl umformt – Kommentare entfernen, Leerraum
    zusammenfassen –, fasst nur ``'code'`` an: Der Inhalt der anderen Stücke gehört zum Wert oder zum Kommentar. Ein nicht geschlossenes
    Stück reicht bis zum Ende."""
    pieces, code, position = [], 0, 0
    while True:
        opener = _SQL_OPENER.search(sql, position)
        if opener is None:
            break
        start = opener.start()
        char = sql[start]
        if char == '-':
            end = sql.find('\n', start)
            end, kind = (len(sql) if end == -1 else end + 1), 'comment'
        elif char == '/':
            end = sql.find('*/', start + 2)
            end, kind = (len(sql) if end == -1 else end + 2), 'comment'
        elif char == '[':
            end = sql.find(']', start + 1)
            end, kind = (len(sql) if end == -1 else end + 1), 'quoted'
        else:
            end, kind = start + 1, 'quoted'
            while True:
                end = sql.find(char, end)
                if end == -1:
                    end = len(sql)
                    break
                end += 1
                if not sql.startswith(char, end):
                    break
                end += 1
        if start > code:
            pieces.append(('code', sql[code:start]))
        pieces.append((kind, sql[start:end]))
        code = position = end
    if code < len(sql):
        pieces.append(('code', sql[code:]))
    return pieces


def _log_mask_tables():
    """Das Muster und die Übersetzungstabelle der Zeichen, die das lesbare Protokoll maskiert: jedes Steuerzeichen (Unicode-Kategorie ``Cc``), jedes Formatzeichen
    (``Cf``: Richtungsumschalter, Nullbreite-Zeichen, BOM) und die Zeilen- und Absatztrenner U+2028/U+2029 – so, wie die Unicode-Daten dieses Python sie kennen.
    Gebaut wird beim ersten Text, der überhaupt ein nicht druckbares Zeichen trägt (ein Durchlauf über alle Codepunkte, rund 0,1 s), einmal je Prozess; danach
    arbeiten ein Muster und eine Tabelle in C, und nur ein getroffenes Zeichen kostet einen Aufruf."""
    global _log_mask
    if _log_mask is None:
        codes = [code for code in range(0x110000) if unicodedata.category(chr(code)) in ('Cc', 'Cf') or code in (0x2028, 0x2029)]
        table = {code: _LOG_ESCAPES.get(chr(code)) or (f'\\x{code:02x}' if code < 0x100 else f'\\u{code:04x}' if code < 0x10000 else f'\\U{code:08x}')
                 for code in codes}
        runs = []
        for code in codes:
            if runs and runs[-1][1] == code - 1:
                runs[-1][1] = code
            else:
                runs.append([code, code])
        pattern = re.compile('[' + ''.join(f'\\U{first:08x}' + (f'-\\U{last:08x}' if last > first else '') for first, last in runs) + ']')
        _log_mask = (pattern, table)
    return _log_mask


def _mask_log_text(text):
    """``text`` für eine Zeile des lesbaren Protokolls: Zeilenumbruch, Wagenrücklauf, Tabulator und jedes andere Steuerzeichen (auch Zeilentrenner wie
    U+2028) und jedes Formatzeichen (Unicode-Kategorie ``Cf``: Richtungsumschalter, Nullbreite-Zeichen, BOM) stehen sichtbar als ``\\n``, ``\\r``, ``\\t``,
    ``\\xNN``, ``\\uNNNN`` bzw. ``\\UNNNNNNNN`` da – ein Wert kann so keine Zeile und keinen Eintrag vortäuschen und im Protokoll nichts umordnen oder
    verstecken.

    Gewöhnlicher Text läuft ohne Umweg durch: ``str.isprintable`` ist für jedes dieser Zeichen falsch (Kategorien ``Cc``, ``Cf``, ``Zl``, ``Zp``), ein druckbarer Text
    – auch mit Umlauten und Emojis – hat also nichts zu maskieren und kommt unverändert zurück. Nur sonst sucht das Muster (``_log_mask_tables``) die Zeichen, und
    allein sie werden ersetzt; alle anderen, auch geschützte Leerzeichen, bleiben."""
    text = str(text)
    if text.isprintable():
        return text
    pattern, table = _log_mask_tables()
    return pattern.sub(lambda match: table[ord(match.group())], text)


def _compact_pieces(sql):
    """Die Stücke von ``sql`` (``sql_pieces``) mit zusammengefasstem Leerraum: Nur in ``'code'`` wird Leerraum zu einem Leerzeichen und fällt an den
    Enden des Befehls weg. Zeichenketten, Bezeichner in Anführungszeichen und Kommentare bleiben Byte für Byte."""
    pieces = [(kind, _SQL_WHITESPACE.sub(' ', text) if kind == 'code' else text) for kind, text in sql_pieces(sql)]
    if pieces and pieces[0][0] == 'code':
        pieces[0] = ('code', pieces[0][1].lstrip(' '))
    if pieces and pieces[-1][0] == 'code':
        pieces[-1] = ('code', pieces[-1][1].rstrip(' '))
    return pieces


def _readable_text(sql):
    """Der Befehl für das lesbare Protokoll: Leerraum wie im Nachspiel-Protokoll zusammengefasst (eine mehrzeilige, eingerückte Vorlage steht in
    einer Zeile), dann maskiert (``_mask_log_text``). Ein Zeilenumbruch in einer Zeichenkette oder einem Kommentar bleibt, wo er ist, und steht
    sichtbar als ``\\n`` da."""
    return _mask_log_text(''.join(text for _, text in _compact_pieces(sql)))


def _replay_text(sql):
    """Der Befehl für das Nachspiel-Protokoll: Leerraum außerhalb von Zeichenketten, Bezeichnern in Anführungszeichen und Kommentaren wird zu einem
    Leerzeichen und fällt an den Enden weg. Deren Inhalt bleibt Byte für Byte, damit ein Nachspielen dieselben Werte schreibt. Ein Zeilenkommentar am
    Ende behält sein Zeilenende – sonst verschluckte er das ``;`` dahinter."""
    pieces = _compact_pieces(sql)
    replay = ''.join(text for _, text in pieces)
    if pieces and pieces[-1][0] == 'comment' and pieces[-1][1].startswith('--') and not replay.endswith('\n'):
        replay += '\n'
    return replay


class DocumentExists(FileExistsError):
    """Ein Beleg gleichen Namens mit anderem Inhalt liegt schon in der Ablage.

    Der Text ist Klartext für den Nutzer: Er nennt nur den Dateinamen des Uploads, nie einen Serverpfad – anders als die
    ``FileExistsError`` des Betriebssystems, deren Text einen Pfad trägt. Nur diesen Text gibt der Upload weiter."""


# ── Lesen im Kindprozess ─────────────────────────────────────────────────────
# Eine hochgeladene PDF liest nie der Serverprozess: ``parse_document_isolated`` startet ``python -m importers.worker`` über ``childproc.run`` (hartes
# Zeitlimit, Speichergrenze, begrenzt gelesene Ausgabe, knappe Umgebung). Jede Grenze wird bei jedem Aufruf gelesen – die Tests verkleinern sie.
# Es liest höchstens EIN Kind zugleich je Serverprozess (``_read_lock``): Parallele Uploads belegten sonst je bis zu ``STATEMENT_MEMORY_LIMIT`` Adressraum
# und ``STATEMENT_READ_TIMEOUT`` Sekunden. Ein zweiter Aufruf wartet auf den ersten, und seine Wartezeit zählt in sein eigenes Zeitlimit.
# Die Leser geben jede Seite nach dem Lesen frei (``page.close()``): Der Speicher hängt nicht von der Seitenzahl ab. Gemessen (``make_pdf``, Zeit und größter
# Adressraum des Kindes): Auszug aus 200 Seiten mit 4400 Buchungen 9 s, 73 MiB; dicht (15 Buchungen je Seite) 200, 400 und 640 Seiten 17, 34 und 55 s, 74, 80
# und 89 MiB; DKB 200 Seiten 11 s, 71 MiB; 200 Seiten reiner Text 12 s, 78 MiB; ein Scan von 190 MB (Bilder, nie dekodiert) 0,5 s, 246 MiB; eine einzelne Seite mit 100 000 Zeichen 270 MiB (rund 2 KiB je Zeichen); Ergebnis bis 1,9 MB (640 Seiten).
STATEMENT_READ_TIMEOUT = 120                       # Sekunden, hart: mindestens das Siebenfache des Auszugs von 200 Seiten (9 bis 17 s)
STATEMENT_MEMORY_LIMIT = 512 * 1024 ** 2           # Adressraum des Kindes (POSIX): das 6,5-fache des Auszugs von 200 Seiten (78 MiB), mehr als das Doppelte eines Scans von 190 MB
STATEMENT_MAX_FILE_BYTES = 200 * 1024 * 1024       # größte Datei, wie die Upload-Grenze (``server.app.MAX_UPLOAD_BODY``)
STATEMENT_MAX_OUTPUT_BYTES = 32 * 1024 * 1024      # größtes Ergebnis: mehr als das Fünfzehnfache des größten gemessenen (1,9 MB; höchstens 64 MiB)
STDERR_LOG_CHARS = 500
_NEUTRAL_NAME = 'dokument.pdf'                     # der Name, wenn der gegebene keiner ist (leer, ``.``, ``..``)
_read_lock = threading.Lock()                      # höchstens ein lesendes Kind des Auszug-Workers je Serverprozess


class StatementReadError(Exception):
    """Das Lesen einer PDF im Kindprozess ist gescheitert. ``reason`` ist eine feste Kennung, nie ein Text des Kindes: ``time`` (Zeitlimit überschritten),
    ``busy`` (das Zeitlimit war beim Warten auf das Lesen eines anderen Aufrufs verbraucht: kein Kind wurde gestartet, die Datei wurde nicht gelesen),
    ``memory_or_crash`` (nicht gestartet, mit Fehlercode oder von einem Signal beendet – auch bei erschöpftem Speicher, auch wenn das Kind die Grenze
    erreicht hat, ``importers.worker.EXIT_MEMORY``), ``output`` (Ausgabe zu groß oder nicht das Ergebnis des Parsers), ``too_large`` (die Datei ist größer
    als ``STATEMENT_MAX_FILE_BYTES``). Ein Fehlschlag ist nie ein leerer Auszug und nie ein allgemeines Dokument: Wer liest, bekommt diese Ausnahme."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _plain_name(name):
    """Der Name, unter dem das Kind die Datei ablegt: nur der Name (``\\`` gilt als Trenner), ohne NUL, nie leer, ``.`` oder ``..``."""
    plain = os.path.basename(str(name or '').replace('\\', '/')).replace('\0', '_')
    return plain if plain not in ('', '.', '..') else _NEUTRAL_NAME


def _memory_limit():
    """Der Adressraum, den dieser Aufruf dem Kind setzt: ``STATEMENT_MEMORY_LIMIT``, auf einem kleinen Rechner höchstens die Hälfte seines Arbeitsspeichers –
    aber nie weniger als ``childproc.MEMORY_LIMIT``. Lässt sich der Arbeitsspeicher nicht bestimmen, gilt die Konstante."""
    physical = childproc.physical_memory()
    if physical is None:
        return STATEMENT_MEMORY_LIMIT
    return min(STATEMENT_MEMORY_LIMIT, max(childproc.MEMORY_LIMIT, physical // 2))


def _log_child_stderr(returncode, stderr):
    detail = (stderr or b'')[:STDERR_LOG_CHARS * 4].decode('utf-8', 'replace').strip()[:STDERR_LOG_CHARS]
    if detail:
        _log.warning('Kontoauszug-Leser: Code %s, stderr: %s', returncode, detail)


def parse_document_isolated(name, data, timeout=None, command=None):
    """Dasselbe wie ``DocumentParser().parse_document(<Datei namens name mit dem Inhalt data>)`` – das Ergebnis ist Wert für Wert und Typ für Typ dasselbe –,
    aber im Kindprozess: Die Importer und pdfplumber laufen nie im Serverprozess. ``name`` ist der Dateiname, an dem die Importer die Bank miterkennen (nur der
    Name, ein Pfad wird abgeschnitten); ``timeout``: Sekunden, hart (Standard ``STATEMENT_READ_TIMEOUT``); ``command``: ein anderer Befehl statt des
    Workers (Tests, wie bei ``receipt_reading.isolated.read_isolated``).

    Es liest höchstens EIN Kind zugleich je Serverprozess: Ein Aufruf, der das Lesen eines anderen vorfindet, wartet auf dessen Ende. ``timeout`` gilt für den
    ganzen Aufruf – die Wartezeit zählt mit, dem Kind bleibt, was übrig ist; ist es verbraucht, bevor die Sperre frei wird, endet der Aufruf mit ``busy``, ohne
    dass ein Kind startet (die Datei wurde nicht gelesen; ein zweiter Versuch ist sinnvoll). Die Sperre ist in jedem Ausgang wieder frei. Die Speichergrenze
    des Kindes ist ``_memory_limit()``.

    Das Kind bekommt keinen Pfad des Servers, sondern die Bytes (über stdin) und einen leeren, privaten Ordner als temporäres Verzeichnis, den dieser Aufruf in
    jedem Ausgang entfernt – auch wenn das Kind beendet wurde und sein eigenes Aufräumen nicht mehr lief. Scheitert das Lesen, wirft die Funktion
    :class:`StatementReadError` mit der Kennung (``time``, ``busy``, ``memory_or_crash``, ``output``, ``too_large``): nie den Text des Kindes, nie ein Ergebnis, das ein
    Fehlschlag wäre. Was das Kind auf stderr schreibt, steht höchstens gekürzt im Log des Servers."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError('Die Datei besteht aus Bytes.')
    if len(data) > STATEMENT_MAX_FILE_BYTES:
        raise StatementReadError('too_large')
    timeout = STATEMENT_READ_TIMEOUT if timeout is None else timeout
    deadline = time.monotonic() + timeout                 # ein ``timeout`` ohne Zahl scheitert hier, bevor etwas geschieht
    head = json.dumps({'name': _plain_name(name), 'timeout': timeout, 'memory': _memory_limit()}).encode('ascii') + b'\n'
    if not _read_lock.acquire(timeout=min(max(0.0, deadline - time.monotonic()), threading.TIMEOUT_MAX)):
        raise StatementReadError('busy')                  # zu lange auf das Lesen eines anderen gewartet: es startet kein Kind
    try:
        remaining = deadline - time.monotonic()           # was von der Zeit des Aufrufs nach dem Warten übrig ist
        if remaining <= 0:
            raise StatementReadError('busy')
        scratch = tempfile.mkdtemp(prefix='ub-kind-')
        try:
            done = childproc.run(command or [sys.executable, '-m', 'importers.worker'], (head, data), remaining, max_output=STATEMENT_MAX_OUTPUT_BYTES,
                                 cwd=_ROOT, env={**childproc.child_env(), 'TMPDIR': scratch, 'TEMP': scratch, 'TMP': scratch})
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    finally:
        _read_lock.release()
    if done.status == childproc.TIME:
        raise StatementReadError('time')
    if done.status == childproc.OUTPUT:
        raise StatementReadError('output')
    if done.status in (childproc.EXIT, childproc.START):
        _log_child_stderr(done.returncode, done.stderr)
        raise StatementReadError('memory_or_crash')
    try:
        result = wire.loads(done.stdout)
        if result is not None and not isinstance(result, dict):
            raise ValueError('kein Ergebnis')
    except ValueError:
        _log_child_stderr(done.returncode, done.stderr)
        raise StatementReadError('output') from None
    _log_child_stderr(done.returncode, done.stderr)        # was die Importer ausgeben (``print``), steht wie im Serverprozess im Log
    return result


# ── Zwischenablage der Import-Vorschau ───────────────────────────────────────
# Jeder Upload von Kontoauszügen legt seine gelesenen Umsätze als ``pending_imports/<Kennung>.json`` ab, bis der Nutzer sie bestätigt oder verwirft.
# Die Kennung (32 Hex-Zeichen) ist zufällig und steht nur in der geöffneten Seite; Suche und Löschen kennen nur genau diese Form.
PENDING_DIR = 'pending_imports'
PENDING_ID = re.compile(r'[0-9a-f]{32}')
#: Die Namen, die das Aufräumen als Vorschau kennt: die Kennung und der ältere Name ``JJJJMMTT_HHMMSS_<Name>.json``
PENDING_NAME = re.compile(r'(?:[0-9a-f]{32}|[0-9]{8}_[0-9]{6}_.+)\.json')
#: So lange (Sekunden seit der letzten Änderung der Datei) bleibt eine Vorschau, die niemand bestätigt oder verworfen hat
PENDING_MAX_AGE = 7 * 24 * 3600


def pending_import_path(base_dir, import_id):
    """Der Pfad der Vorschau mit dieser Kennung unter ``base_dir`` – oder ``None``: Die Kennung ist genau 32 Hex-Zeichen (Kleinbuchstaben), und die Datei
    ist eine reguläre Datei (kein Link, kein Ordner). Eine ungültige und eine unbekannte Kennung sind nicht zu unterscheiden."""
    if not isinstance(import_id, str) or PENDING_ID.fullmatch(import_id) is None:
        return None
    path = os.path.join(base_dir, PENDING_DIR, import_id + '.json')
    try:
        return path if stat.S_ISREG(os.lstat(path).st_mode) else None
    except OSError:
        return None


def sweep_pending_imports(base_dir, now=None, max_age=None):
    """Die Vorschauen unter ``base_dir`` entfernen, deren letzte Änderung länger als ``max_age`` Sekunden (Vorgabe ``PENDING_MAX_AGE``) vor ``now``
    (Vorgabe: jetzt) liegt. Entfernt werden nur Namen der Vorschau (``PENDING_NAME``); ein Link wird selbst entfernt, nie verfolgt, ein Ordner nie.
    Liefert die Zahl der entfernten Einträge."""
    folder = os.path.join(base_dir, PENDING_DIR)
    limit = (time.time() if now is None else now) - (PENDING_MAX_AGE if max_age is None else max_age)
    removed = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    for name in names:
        if PENDING_NAME.fullmatch(name) is None:
            continue
        path = os.path.join(folder, name)
        try:
            info = os.lstat(path)
            if stat.S_ISDIR(info.st_mode) or info.st_mtime >= limit:
                continue
            os.remove(path)
            removed += 1
        except OSError:
            continue
    return removed


def _write_json_exclusive(path, data):
    """``data`` als JSON in eine NEUE Datei schreiben: ``O_EXCL`` (nie über eine vorhandene Datei), ``O_NOFOLLOW`` (nie über einen Link), nur für den
    Eigentümer lesbar. Scheitert das Schreiben, bleibt keine halbe Datei zurück."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    handle = os.open(path, flags, 0o600)
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, default=str)
    except BaseException:
        try:
            os.remove(path)
        except OSError:
            pass
        raise


def rewrite_pending_import(path, data):
    """Eine vorhandene Vorschau ersetzen, ohne dass sie je halb geschrieben dasteht: erst eine Teildatei NEBEN ihr (neue Kennung als Name, ``O_EXCL``),
    dann ``os.replace``. Ein Rest nach einem Abbruch trägt einen Namen der Vorschau und wird vom Aufräumen (``sweep_pending_imports``) entfernt."""
    part = os.path.join(os.path.dirname(path), secrets.token_hex(16) + '.json')
    _write_json_exclusive(part, data)
    try:
        os.replace(part, path)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise


# ── DKB statement (PDF): technical fields behind recipient and purpose ──────────────────────────────────────────────────────
# A booking's detail lines end with technical fields (``IBAN: … BIC: …``, ``EREF+…``, ``SVWZ+…``); everything from the first field on
# is cut off. A name that could be part of ordinary text only counts where it stands for itself – never inside a word (a name
# beginning with "Bic…", a purpose containing "…bica…", "…i Ban…" or "…ref:") –: IBAN only in front of a value of its form, BIC with a
# colon or in front of a value of its form, a key with a colon (``EREF:``) and the bare ``REF`` only at the start of a word. A key
# with its plus sign (``EREF+``, ``SVWZ+``) is a field also glued to the text before it – then with its letters unbroken, so that
# the end of one word and the start of the next never add up to a key. In doubt the text stays.
def _dkb_key(letters: str, marks: str = '[+:]'):
    """A key of the transfer data: at the start of a word followed by one of ``marks``, or – letters unbroken – directly by ``+``."""
    return re.compile(WORD_START + spaced_name(letters) + r'\s*' + marks + '|(?i:' + letters + r')\+')


_DKB_FIELDS = (
    re.compile(WORD_START + spaced_name('IBAN') + r'\s*:?\s*(?=[A-Z]\s*[A-Z]\s*\d\s*\d)'),                                     # only in front of an IBAN
    re.compile(WORD_START + spaced_name('BIC') + r'(?:\s*:|\s+(?=[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?(?![A-Za-z0-9])))'),         # with a colon, or in front of a BIC
    _dkb_key('MREF'),
    _dkb_key('EREF'),
    _dkb_key('CRED'),
    _dkb_key('KREF'),
    _dkb_key('SVWZ', r'\+'),
    re.compile(WORD_START + r'(?i:A\s*B\s*W\s*[AE])\s*\+|(?i:ABW[AE])\+'),
)
_DKB_FIELDS_OF_A_BOOKING = _DKB_FIELDS + (re.compile(WORD_START + spaced_name('REF') + r'\s*[+:]'),)


def _dkb_cut_fields(text: str, fields=_DKB_FIELDS) -> str:
    """``text`` up to the first technical field (see above); unchanged when there is none."""
    starts = [found.start() for found in (pattern.search(text) for pattern in fields) if found]
    return text[:min(starts)] if starts else text


# The amount at the end of a booking header: German form with a comma and two decimals, thousands points optional ("1.234,56" and
# "1234,56") – and standing for itself: the tail of a longer number ("12.34,56") is no amount. A header that ends in digits around a
# comma without being one carries an unreadable amount; it is reported, never read in part and never taken for a continuation.
_DKB_AMOUNT_AT_END = re.compile(r'(?<![\d.,])((?:\d{1,3}(?:\.\d{3})+|\d+),\d{2})\s*$')
_DKB_AMOUNT_LIKE_AT_END = re.compile(r'\d,\d+\s*$')
_DKB_AMOUNT_WORD = re.compile(r'^[\d.]+,\d{2}$')
_DKB_CREDIT_X0 = 500          # an amount word from here on stands in the credit column (Gutschrift)

# ── DKB statement (PDF): what belongs to a booking and what to the printed form ─────────────────────────────────────────────
# A booking's lines reach up to the next booking header of the page. Only behind the LAST header can something of the form follow: the balances
# and the footer of the bank. Everything above belongs to its booking, also a line "Seite 8 Verlag GmbH" or a transfer to the bank itself.
_DKB_HEADER = re.compile(r'^\d{2}\.\d{2}\. \d{2}\.\d{2}\. ')                   # "04.01. 04.01. …": how a booking begins
_DKB_FOOTER = re.compile(r'DEUTSCHE KREDITBANK AG\s+IBAN:')
_DKB_BALANCES = re.compile(r'ALTER KONTOSTAND')
# Both balances with their amounts, the old one at the start of a line: here the statement ends, whatever is printed below (the lines of an
# interest statement look like a booking header)
_DKB_BALANCE_BLOCK = re.compile(r'^ALTER KONTOSTAND\s+[\d.]+,\d{2}(?=(?:(?!ALTER KONTOSTAND)[\s\S]){0,120}?NEUER KONTOSTAND\s+[\d.]+,\d{2})', re.MULTILINE)
_DKB_FORM_LINE = re.compile(r'Bu\.Tag|Guthaben sind als|Seite \d+(?:\s*(?:von|/)\s*\d+)?$|.*(?:Kontoauszug Nummer|Kontonummer|ALTER KONTOSTAND|NEUER KONTOSTAND)')


def _dkb_page_lines(text: str) -> Tuple[List[str], int]:
    """The lines of a page without what stands behind its last booking (balances, footer), and the index of its last booking header (-1: none).

    Both balances with their amounts (``_DKB_BALANCE_BLOCK``) always end the page. The name of the bank with an IBAN is its footer – except
    directly under the last header, where the recipient stands, if the footer or the balances still follow: then it is a transfer to the
    bank itself."""
    block = _DKB_BALANCE_BLOCK.search(text)
    lines = (text[:block.start()] if block else text).split('\n')
    last = max((number for number, line in enumerate(lines) if _DKB_HEADER.match(line.strip())), default=-1)
    head, tail = lines[:last + 1], '\n'.join(lines[last + 1:])
    balances = _DKB_BALANCES.search(tail)
    footers = [found.start() for found in _DKB_FOOTER.finditer(tail)]
    if last >= 0 and footers and not tail[:footers[0]].strip() and (len(footers) > 1 or balances or block):
        del footers[0]                                # the recipient of the last booking, no footer
    ends = footers[:1] + ([balances.start()] if balances else [])
    return head + (tail[:min(ends)] if ends else tail).split('\n'), last


_DKB_HEAD_CHARS = 600         # the head of a page (and of a statement) is read this far
_DKB_HEAD_FIELDS = {
    'number': re.compile(r'Kontoauszug\s+Nummer\s*(\d+\s*/\s*\d{4})'),
    'period': re.compile(r'(vom\s+\d{2}\.\d{2}\.\d{4}\s+bis\s+\d{2}\.\d{2}\.\d{4})'),
    'account': re.compile(r'Kontonummer\s*(\d+)'),
    'iban': re.compile(r'IBAN\s+([A-Z]{2}(?: ?\d){20})(?!\d)'),
}


def _dkb_head_text(text: str) -> str:
    """The head of a page: what stands above the column titles or the first booking – a purpose may name another statement. ``''`` for a page
    with neither (an annex, a letter): it is no page of the table, whatever period or account it names."""
    lines = text.split('\n')
    end = next((number for number, line in enumerate(lines) if line.startswith('Bu.Tag') or _DKB_HEADER.match(line.strip())), 0)
    return '\n'.join(lines[:end])[:_DKB_HEAD_CHARS]


def _dkb_page_head(text: str) -> dict:
    """What the head of a page says about its statement (number, period, account, IBAN – only what is there), for
    ``pdftext.statement_sections``."""
    head = _dkb_head_text(text)
    found = {name: pattern.search(head) for name, pattern in _DKB_HEAD_FIELDS.items()}
    return {name: re.sub(r'\s', '', match.group(1)) for name, match in found.items() if match}


def _dkb_period(header: str):
    """The statement period of the header ("vom 05.12.2015 bis 04.01.2016") as ``(first, last)``; ``None`` when there is none, a day of it does not
    exist or it runs backwards."""
    found = re.search(r'vom\s+(\d{2}\.\d{2}\.\d{4})\s+bis\s+(\d{2}\.\d{2}\.\d{4})', header)
    if not found:
        return None
    try:
        first, last = (datetime.strptime(day, '%d.%m.%Y').date() for day in found.groups())
    except ValueError:
        return None
    return (first, last) if first <= last else None


def _dkb_booking_date(day_month: str, year_from: int, year_to: int, period=None) -> Optional[str]:
    """The ISO date of a booking day "TT.MM." in a statement of the years ``year_from`` to ``year_to``; ``None`` for a day that does not
    exist (31.02., 29.02. in the wrong year) – never today – and for one that ``period`` (first and last day) contains twice.

    Over a turn of the year the period decides (``pdftext.day_in_period``): the day lies in it, or – booked late – near to it. A period over
    more than two turns of the year contains every day several times. Without a readable period the months from October on belong to the
    earlier year."""
    if year_from == year_to or period is None:
        booked = pdftext.day_of(day_month, year_from if year_from != year_to and int(day_month[3:5]) >= 10 else year_to)
    elif year_to - year_from > 2:
        booked = None
    else:
        booked = pdftext.day_in_period(day_month, range(year_from, year_to + 1), *period)
    return booked.isoformat() if booked else None


class DocumentParser:
    def __init__(self, data_dir=None, log_dir=None):
        # Ohne explizite Pfade richtet sich die Ablage nach dem aktuellen Nutzer:
        # angemeldet ⇒ data/users/<user>/, ohne Benutzer-Kontext (Werkzeuge, Tests)
        # ⇒ ./data. Explizit übergebene Pfade gewinnen (z. B. Tests).
        if log_dir is None or data_dir is None:
            import userctx
            base = userctx.user_data_dir()
            if log_dir is None:
                log_dir = base
            if data_dir is None:
                data_dir = os.path.join(base, "Belege")
        self.data_dir = data_dir
        self.log_dir = log_dir
        os.makedirs(log_dir, exist_ok=True)
    
    def log_sql(self, sql_statement: str, parameters: tuple, description: str = ""):
        """Log SQL statements to file for audit trail.

        ``sql_operations.log`` (lesbar): Der Befehl steht mit zusammengefasstem Leerraum da (``_readable_text``; eine mehrzeilige Vorlage in
        einer Zeile), Zeilenumbrüche, andere Steuerzeichen und Formatzeichen in Beschreibung, Befehl und Parametern maskiert (``_mask_log_text``): Ein
        Eintrag belegt genau die Zeilen des Formats, kein Wert täuscht einen Kopf oder Eintrag vor, ein Umbruch im Wert bleibt sichtbar.
        ``sql_operations.sql`` (zum Nachspielen): ein Befehl samt ``;``; Zeichenketten, Bezeichner in Anführungszeichen und Kommentare
        bleiben Byte für Byte (``_replay_text``): Der Befehl steht da, wie ``log_sql`` ihn bekommt. Die Schreibwege der Datenbankschicht
        (``Database._log_sql``) setzen einen Text mit Steuerzeichen als ``CAST(X'<UTF-8 als Hex>' AS TEXT)`` ein (``db.core.log_sql_literal``), ihre Einträge
        sind einzeilig; ein Literal mit Zeilenumbruch, das ein Aufrufer selbst schreibt (ein Befehl der SQL-Konsole), verteilt den Eintrag auf mehrere Zeilen und
        wird beim Nachspielen derselbe. Ohne Zeilenübersetzung geschrieben (``newline=''``), sonst änderte Windows jeden Zeilenumbruch im Wert."""
        # Detailed log with timestamps and descriptions
        log_file = os.path.join(self.log_dir, "sql_operations.log")
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        _rotate_if_needed(log_file)

        with open(log_file, 'a', encoding='utf-8') as f:
            f.write(f"\n{'='*80}\n")
            f.write(f"Timestamp: {timestamp}\n")
            if description:
                f.write(f"Description: {_mask_log_text(description)}\n")
            f.write(f"SQL: {_readable_text(sql_statement)}\n")
            f.write(f"Parameters: {_mask_log_text(parameters)}\n")
            f.write(f"{'='*80}\n")

        # Compact SQL-only log (one statement per entry)
        sql_only_file = os.path.join(self.log_dir, "sql_operations.sql")
        _rotate_if_needed(sql_only_file)
        with open(sql_only_file, 'a', encoding='utf-8', newline='') as f:
            f.write(f"{_replay_text(sql_statement)};\n")
    
    def save_parsed_data(self, filename: str, parsed_data: Dict) -> str:
        """Gelesene Umsätze als Vorschau ablegen (``pending_imports/<Kennung>.json``) und die Kennung liefern.

        Zuerst räumt ``sweep_pending_imports`` die Vorschauen weg, die niemand mehr bestätigt hat. Die Kennung ist zufällig (32 Hex-Zeichen), die Datei wird neu
        angelegt (``O_EXCL``): Zwei Uploads teilen nie eine Datei. ``filename`` steht nur im Inhalt (``original_filename``), nie im Namen der Datei."""
        temp_dir = os.path.join(self.log_dir, PENDING_DIR)
        os.makedirs(temp_dir, exist_ok=True)
        sweep_pending_imports(self.log_dir)

        import_id = secrets.token_hex(16)
        json_file = os.path.join(temp_dir, import_id + '.json')

        # Add metadata
        parsed_data['import_id'] = import_id
        parsed_data['original_filename'] = filename
        parsed_data['parsed_at'] = datetime.now().isoformat()

        _write_json_exclusive(json_file, parsed_data)
        return import_id
        
    def organize_file(self, filepath: str, document_date: datetime, doc_type: str = "general", subdir: str = "") -> str:
        """
        Organize file into year/type/subdir structure
        Example: ./data/Belege/2026/Konten/VBR/filename.pdf

        Nie wird eine vorhandene Datei überschrieben, und kein Link wird verfolgt: Der Jahresordner entsteht über ``receipt_files.year_folder``
        (``data_dir`` ist der Standard ``Belege/``) bzw. ``safe_subfolder``, ``Konten`` und der Bankordner darunter über ``safe_subfolder`` (ein
        Link auf dem Weg ist ``UnsafeFolder``), das Ziel wird mit ``O_EXCL`` belegt, bevor die Datei
        dorthin zieht (``os.replace``; über Dateisystemgrenzen ``receipt_files.place_new``). Gibt es das Ziel schon (auch als Link oder Ordner),
        entscheidet allein der Inhalt: gleicher Inhalt (``same_content``) – die Quelle entfällt, das vorhandene Ziel gilt –, sonst ``DocumentExists``.
        Der Bankordner ist ``subdir`` nur aus ``[A-Za-z0-9_-]`` (höchstens 20 Zeichen), sonst ``unknown``.

        Geliefert wird der Pfad aus den nicht aufgelösten Teilen (``<data_dir>/<Jahr>/…/<Name>``), nie der aufgelöste Platz auf der Platte: Ist
        ``Belege/`` ein Link, nennte der aufgelöste Pfad in der Antwort des Imports die Lage seines Ziels auf dem Server.
        """
        from server import receipt_files
        year = document_date.year
        filename = os.path.basename(filepath)

        if doc_type == "bank_statement":
            parts = ("Konten", subdir if re.fullmatch(r'[A-Za-z0-9_-]{1,20}', subdir or '') else "unknown")
        else:
            parts = (doc_type,)
        import userctx
        standard = os.path.join(userctx.user_data_dir(), receipt_files.BELEGE_DIR)
        if os.path.normcase(os.path.abspath(self.data_dir)) == os.path.normcase(os.path.abspath(standard)):
            year_dir = receipt_files.year_folder(year)          # ``Belege/<Jahr>`` des Benutzers: wie beim Upload der Seite Belege
        else:
            year_dir = receipt_files.safe_subfolder(os.path.realpath(self.data_dir), str(year))
        target_dir = receipt_files.safe_subfolder(os.path.realpath(year_dir), *parts)
        target_path = os.path.join(target_dir, filename)
        shown_path = os.path.join(self.data_dir, str(year), *parts, filename)          # was geliefert wird: aus den nicht aufgelösten Teilen, nie ``target_path``

        # Die Datei liegt schon an ihrem Platz
        if os.path.normcase(os.path.realpath(filepath)) == os.path.normcase(os.path.join(os.path.realpath(target_dir), filename)):
            return shown_path
        if os.path.lexists(target_path):
            self._reuse_or_refuse(filepath, target_path, filename)
            return shown_path
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
        try:
            os.close(os.open(target_path, flags, 0o640))
        except FileExistsError:
            self._reuse_or_refuse(filepath, target_path, filename)
            return shown_path
        try:
            os.replace(filepath, target_path)        # ersetzt nur den leeren Platzhalter, den dieser Aufruf eben selbst angelegt hat
        except BaseException as exc:
            receipt_files.remove_quietly(target_path)
            if not (isinstance(exc, OSError) and exc.errno == errno.EXDEV):
                raise
            with open(filepath, 'rb') as handle:
                content = handle.read()
            try:
                receipt_files.place_new(target_dir, filename, content)
            except FileExistsError:
                self._reuse_or_refuse(filepath, target_path, filename)
                return shown_path
            os.remove(filepath)
        return shown_path

    @staticmethod
    def _reuse_or_refuse(filepath, target_path, filename):
        """Das Ziel gibt es schon: Hat es den Inhalt der Quelle, entfällt die Quelle und das Ziel gilt; sonst (anderer Inhalt, ein Link, ein Ordner)
        ``DocumentExists``. Es wird nichts überschrieben."""
        from server import receipt_files
        with open(filepath, 'rb') as handle:
            content = handle.read()
        if receipt_files.same_content(target_path, content) is True:
            os.remove(filepath)
            return
        raise DocumentExists(
            f"Datei '{filename}' existiert bereits mit unterschiedlichem Inhalt. "
            f"Bitte umbenennen oder vorhandene Datei prüfen."
        )

    # Extraktions-Helfer liegen in importers/pdftext.py – sie werden von allen
    # Importmodulen gebraucht und haben mit der Ablage-Logik hier nichts zu tun.
    def extract_text_from_pdf(self, filepath: str) -> str:
        """Gesamten Text eines PDFs lesen (siehe importers.pdftext)."""
        return pdftext.extract_text(filepath)

    def extract_iban(self, text: str) -> Optional[str]:
        """IBAN des Kontoinhabers aus dem Belegkopf (siehe importers.pdftext)."""
        return pdftext.extract_iban(text)

    def extract_date_from_text(self, text: str,
                               pattern: str = pdftext.DOCUMENT_DATE_PATTERN) -> Optional[datetime]:
        """Datum per Muster aus dem Text (siehe importers.pdftext)."""
        return pdftext.extract_date(text, pattern)

    def parse_bank_statement_vbr(self, filepath: str) -> Dict:
        """Volksbank-Rottweil-Auszug lesen (Abstraktionsschicht, todo #2).

        Die Bankeigenheiten stecken in importers/vbr.py; hier bleibt nur der
        alte Aufrufweg erhalten, damit bestehende Aufrufer nichts merken.
        """
        from importers.vbr import VbrImporter
        statement = VbrImporter().parse(filepath)
        result = statement.as_dict()
        result.pop('warnings', None)
        for row in result['transactions']:
            row.pop('warnings', None)
        return result

    def _parse_vbr_text(self, text: str, year: int = None) -> List[Dict]:
        """Delegiert an importers.vbr.parse_text (siehe dort)."""
        from importers.vbr import parse_text
        return parse_text(text, year)

    # ── DKB (Deutsche Kreditbank) parser ────────────────────────────

    def parse_bank_statement_dkb(self, filepath: str) -> Dict:
        """Parse DKB bank statement PDF.

        DKB statements have a two-column amount layout (Belastung /
        Gutschrift) without S/H suffixes, so we must use the x-position
        of each amount word to determine debit vs credit.

        A file may hold several statements (months joined into one PDF, two accounts): each is read for itself, with the years and the
        account of its own pages (``_dkb_page_head``); the further ones stand in ``following`` of the first, a list of the same dicts.

        Returns the same dict shape as ``parse_bank_statement_vbr``, plus ``text`` (the text of the statement's pages) and ``warnings`` (keys of ``importers.plausibility``):
        ``no_year`` – the header names no statement period, so the bookings carry the current year and must be checked;
        ``parse_error`` – reading failed part-way, bookings may be missing; ``unparsed`` – a line that looks like a booking
        header carries no readable amount. Nothing is guessed silently: a booking day that does not exist stays ``None``
        (see ``_parse_dkb_page``).
        """
        results = [self._dkb_result()]
        try:
            with pdfplumber.open(filepath) as pdf:
                texts = []
                for page in pdf.pages:
                    texts.append(page.extract_text() or '')
                    page.close()                    # frei geben: Der Speicher wächst nicht mit der Seitenzahl (der zweite Durchgang liest die Seite neu)
                sections = pdftext.statement_sections(texts, _dkb_page_head)
                results = [self._dkb_result() for _section in sections] or results
                for section, result in zip(sections, results):
                    self._read_dkb_statement([pdf.pages[number] for number in section], [texts[number] for number in section], result)
        except Exception as e:
            if pdftext.out_of_memory(e):
                raise MemoryError from e          # kein halb gelesener Auszug (siehe ``pdftext.out_of_memory``)
            self._dkb_broken(e, results[0])
        first, *following = results
        if following:
            first['following'] = following
        return first

    @staticmethod
    def _dkb_result() -> Dict:
        return {'iban': None, 'document_date': None, 'transactions': [], 'bank_code': 'DKB', 'warnings': []}

    @staticmethod
    def _dkb_broken(error, result):
        """Reading broke off: what was read so far stays in ``result``, but never without the finding."""
        print(f"Error parsing DKB statement: {error}")
        traceback.print_exc()
        result['warnings'].append('parse_error')

    def _read_dkb_statement(self, pages, texts: List[str], result: Dict):
        """Read ONE statement into ``result`` (see ``parse_bank_statement_dkb``): ``pages`` are its pages, ``texts`` their texts. Account and
        period come from the head of its first page that names one – never from a letter or an annex in front of it."""
        text = result['text'] = '\n'.join(texts)
        header = next((_dkb_head_text(page) for page in texts if _dkb_page_head(page)), (text + '\n')[:_DKB_HEAD_CHARS])
        problems: list = []

        # ── IBAN from header ──────────────────────────────
        # "Kontonummer 1234567890 / IBAN DE89 3704 0044 0532 0130 00"
        m = re.search(r'IBAN\s+([A-Z]{2}[\s\d]{15,})', header)
        if m:
            result['iban'] = re.sub(r'\s', '', m.group(1))

        # ── Date range from header ────────────────────────
        # "Kontoauszug Nummer 002 / 2016 vom 05.01.2016 bis 04.02.2016"
        m = re.search(r'vom\s+\d{2}\.\d{2}\.\d{4}\s+bis\s+(\d{2}\.\d{2}\.\d{4})', header)
        if m:
            try:
                result['document_date'] = datetime.strptime(m.group(1), '%d.%m.%Y')
            except ValueError:
                pass

        # Derive year range for DD.MM. -> full date conversion
        years = self._dkb_year_range(header)
        year_known = years is not None
        if not year_known:
            years = (datetime.now().year, datetime.now().year)      # reported below as ``no_year``, never silently
        year_from, year_to = years
        period = _dkb_period(header)

        # ── Parse each page ───────────────────────────────
        try:
            for page in pages:
                txns, continuation = self._parse_dkb_page(page, year_from, year_to, problems, period)
                if continuation and not result['transactions'] and 'unparsed' not in problems:
                    problems.append('unparsed')      # lines before the first booking of the statement: there is no booking they could continue
                # Merge continuation from page-spanning transaction
                if continuation and result['transactions']:
                    last_tx = result['transactions'][-1]
                    cont_text = '\n'.join(continuation)
                    cont_text = _dkb_cut_fields(cont_text)          # same technical fields as in ``_parse_dkb_page``
                    cont_clean = '\n'.join(
                        ln.strip() for ln in cont_text.split('\n')
                        if ln.strip())
                    if cont_clean:
                        if last_tx['reference']:
                            last_tx['reference'] += '\n' + cont_clean
                        else:
                            last_tx['reference'] = cont_clean
                    # Try to extract foreign IBAN from continuation
                    if not last_tx.get('foreign_iban'):
                        full_cont = ' '.join(continuation)
                        last_tx['foreign_iban'] = read_foreign_iban(full_cont)
                result['transactions'].extend(txns)
                page.close()
        except Exception as e:
            if pdftext.out_of_memory(e):
                raise MemoryError from e          # kein halb gelesener Auszug (siehe ``pdftext.out_of_memory``)
            self._dkb_broken(e, result)
        if not year_known and result['transactions']:                 # after the ``except``: also when reading broke off
            result['warnings'].append('no_year')
        result['warnings'].extend(problems)

    # ----------------------------------------------------------------
    @staticmethod
    def _dkb_year_range(header_text: str):
        """Return (year_from, year_to) from the DKB header range line, ``None`` when the header names no period.

        Example header:
          ``Kontoauszug Nummer 004 / 2016 vom 07.03.2016 bis 01.04.2016``
        """
        m = re.search(
            r'vom\s+\d{2}\.\d{2}\.(\d{4})\s+bis\s+\d{2}\.\d{2}\.(\d{4})',
            header_text)
        if m:
            return int(m.group(1)), int(m.group(2))
        return None

    # ----------------------------------------------------------------
    def _parse_dkb_page(self, page, year_from: int, year_to: int, problems: Optional[list] = None, period=None) -> tuple:
        """Parse a single DKB PDF page into transaction dicts.

        ``problems`` (optional list): gets ``'unparsed'`` (once) when a line that looks like a booking header carries no
        readable amount – after the first booking of the page, or anywhere when it ends like an amount without being one; it
        would vanish silently otherwise. A booking whose column cannot be read carries ``'amount': None``. ``period`` (first and last
        day of the statement) decides the year of a booking over a turn of the year (``_dkb_booking_date``).

        Returns (transactions, continuation_lines).
        continuation_lines: raw text lines overflowing from the
            previous page's last transaction (appears at the top of
            the page before the first real transaction).

        Strategy:
        1. Build a *credit set* from word-level x-positions: for every
           amount word whose x0 >= 500 we record its approximate y
           position as "credit".
        2. Walk ``extract_text()`` lines with the same DD.MM. DD.MM.
           regex used for VBR.  When we find a transaction header we
           look up whether the amount's y-row is in the credit set.
        """
        text = page.extract_text() or ''
        words = page.extract_words()

        # ── 1. Build credit-y set ─────────────────────────────────
        #   Amount words: right-aligned numbers with comma (e.g. 14.305,28)
        #   Threshold x0 >= 500 → Gutschrift column
        credit_tops: set = set()
        for w in words:
            if w['top'] < 160:
                continue  # skip header area
            if _DKB_AMOUNT_WORD.match(w['text']) and w['x0'] >= _DKB_CREDIT_X0:
                credit_tops.add(round(w['top']))

        # Every amount word of the page, wherever it stands: a booking finds its own date word by it, and a booking whose own
        # date word is missing reads its column from the words that show its amount.
        amount_words = [w for w in words if _DKB_AMOUNT_WORD.match(w['text'])]

        # ── 2. Map bu-tag date words to y-positions ───────────────
        bu_tag_tops: list = []          # (top, text) of every date word in the left column, in reading order
        for w in words:
            if re.match(r'^\d{2}\.\d{2}\.$', w['text']) and w['x0'] < 60:
                bu_tag_tops.append((round(w['top']), w['text']))

        # ── 3. Strip balances and footer behind the last booking ──
        lines, last_header = _dkb_page_lines(text)

        # ── 4. Iterate lines ──────────────────────────────────────
        transactions: List[Dict] = []
        continuation_lines: list = []  # overflow from prev page
        first_real_tx_found = False
        i = 0
        bu_tag_idx = 0  # index into bu_tag_tops

        def own_top(day, amount_text=None):
            """The y position of the line's own date word – the next one in the left column, if it names ``day`` and, for a booking
            (``amount_text``), if a word with this amount stands on its height. Only then the index moves on: a line that merely
            looks like a booking header (a detail line "01.01. 31.01. …", a date word outside the left column) never takes the
            date word of the booking after it, and a booking without a date word of its own never takes that of a booking of the
            same day with another amount – and with it its column."""
            nonlocal bu_tag_idx
            if bu_tag_idx >= len(bu_tag_tops) or bu_tag_tops[bu_tag_idx][1] != day:
                return None
            top = bu_tag_tops[bu_tag_idx][0]
            if amount_text is not None and not any(w['text'] == amount_text and abs(round(w['top']) - top) <= 1 for w in amount_words):
                return None
            bu_tag_idx += 1
            return top

        while i < len(lines):
            line = lines[i].strip()

            # Skip page header lines
            if (not line
                    or 'Kontoauszug Nummer' in line
                    or 'Kontonummer' in line
                    or line.startswith('Bu.Tag')
                    or 'Wir haben' in line):
                i += 1
                continue

            # ── Transaction header: DD.MM. DD.MM. type amount ─────
            match = re.match(
                r'^(\d{2}\.\d{2}\.) \d{2}\.\d{2}\. (.+)', line)

            if not match:
                i += 1
                continue

            bu_tag = match.group(1)            # e.g. "04.01."
            rest_of_line = match.group(2)

            # Extract trailing amount – strict German form, see ``_DKB_AMOUNT_AT_END``
            amount_match = _DKB_AMOUNT_AT_END.search(rest_of_line)
            try:
                # Ein Auszug schreibt Beträge immer mit Komma; „1.142“ ohne Komma wird nicht geraten
                amount_val = float(parse_amount(amount_match.group(1))) if amount_match else None
            except ValueError:
                amount_val = None

            if amount_val is None and _DKB_AMOUNT_LIKE_AT_END.search(rest_of_line):
                # The header ends like an amount without being one ("12.34,56", "12,5"): a booking whose amount cannot be
                # read – wherever it stands on the page. Its date word is used up, the statement says so.
                own_top(bu_tag)
                if problems is not None and 'unparsed' not in problems:
                    problems.append('unparsed')
                first_real_tx_found = True          # what follows belongs to this page, not to the booking before the page break
                i += 1
                continue

            if amount_val is None:
                # No valid amount → continuation from previous page
                if not first_real_tx_found:
                    continuation_lines.append(rest_of_line)
                    own_top(bu_tag)          # its date word is used up
                    # Collect subsequent non-date detail lines
                    j = i + 1
                    while j < len(lines):
                        nxt = lines[j].strip()
                        if (not nxt
                                or re.match(
                                    r'^\d{2}\.\d{2}\. \d{2}\.\d{2}\.',
                                    nxt)
                                or i >= last_header and (_DKB_FORM_LINE.match(nxt) or 'DEUTSCHE KREDITBANK' in nxt)):
                            break
                        continuation_lines.append(nxt)
                        j += 1
                    i = j
                    continue
                # A booking header without a readable amount after the first booking: it is no booking – but its date word is
                # used up (the following bookings keep their own column), and the statement says so.
                own_top(bu_tag)
                if problems is not None and 'unparsed' not in problems:
                    problems.append('unparsed')
                i += 1
                continue

            first_real_tx_found = True

            # Transaction type (between second date and amount)
            trans_type = rest_of_line[:amount_match.start()].strip()

            # ── Determine debit/credit via y-position ─────────────
            # Find the bu-tag y that corresponds to this line
            y_top = own_top(bu_tag, amount_match.group(1))

            if y_top is not None and y_top in credit_tops:
                amount = amount_val       # credit → positive
            elif y_top is not None:
                # Check +-1 tolerance
                if (y_top - 1) in credit_tops or (y_top + 1) in credit_tops:
                    amount = amount_val
                else:
                    amount = -amount_val  # debit → negative
            else:
                # No date word of its own in the date column: the column is read from the amount word itself – every word of
                # the page that shows this amount, wherever it stands, must stand on the same side (from ``_DKB_CREDIT_X0`` on:
                # credit). Otherwise the sign is unknown: the amount stays empty (finding ``amount``, the row is incomplete)
                # and is never guessed from the kind of booking.
                columns = {w['x0'] >= _DKB_CREDIT_X0 for w in amount_words if w['text'] == amount_match.group(1)}
                if len(columns) == 1:
                    amount = amount_val if columns.pop() else -amount_val
                else:
                    amount = None

            # ── Collect detail lines ──────────────────────────────
            recipient = ''
            reference_lines: list = []
            foreign_iban = ''
            all_detail_lines: list = []

            j = i + 1
            while j < len(lines):
                next_line = lines[j].strip()

                # Stop at next transaction
                if re.match(r'^\d{2}\.\d{2}\. \d{2}\.\d{2}\.', next_line):
                    break

                # Skip empty lines and – only behind the last booking of the page – lines of the printed form. The name of the
                # bank as the first line is the recipient.
                if (not next_line
                        or i >= last_header and (_DKB_FORM_LINE.match(next_line)
                                                 or 'DEUTSCHE KREDITBANK' in next_line and all_detail_lines)):
                    j += 1
                    continue

                all_detail_lines.append(next_line)
                j += 1

            # ── Extract IBAN ──────────────────────────────────────
            full_text_sl = ' '.join(all_detail_lines)
            foreign_iban = read_foreign_iban(full_text_sl)

            # ── Clean detail text (remove IBAN/BIC/REF fields) ────
            cleaned = _dkb_cut_fields('\n'.join(all_detail_lines), _DKB_FIELDS_OF_A_BOOKING)

            cleaned_lines = [
                ln.strip() for ln in cleaned.split('\n')
                if ln.strip()]

            # ── Derive recipient / reference ──────────────────────
            if trans_type.lower().startswith('abrechnung'):
                recipient = 'DKB'
                reference_lines = [trans_type]
            elif cleaned_lines:
                recipient = cleaned_lines[0]
                reference_lines = cleaned_lines[1:]
            else:
                recipient = trans_type

            # ── Build date ────────────────────────────────────────
            tx_date = _dkb_booking_date(bu_tag, year_from, year_to, period)      # ``None``: empty and reported (finding ``date``)

            reference = ('\n'.join(reference_lines)
                         if reference_lines else trans_type)

            transactions.append({
                'date': tx_date,
                'recipient': recipient if recipient else trans_type,
                'reference': reference,
                'amount': amount,
                'foreign_iban': foreign_iban,
            })

            i = j  # skip processed lines
            continue

        return transactions, continuation_lines

    def parse_document(self, filepath: str) -> Optional[Dict]:
        """Beleg einlesen: zuständiges Importmodul wählen und auswerten.

        Die Bankerkennung liegt in der Abstraktionsschicht (importers): jedes
        Modul erkennt seine eigenen Belege. Eine neue Bank anzubinden heißt
        deshalb, ein Modul zu schreiben – hier ändert sich nichts.

        Kontoauszüge liefern ``iban``/``document_date``/``transactions``
        (plus ``warnings`` je Bewegung aus der Plausibilitätsprüfung und
        ``following`` mit den weiteren Auszügen einer Datei, die mehrere
        enthält), alles andere das generische Dict. Gab die Datei keinen Text
        her, nennt dort ``problem`` den Grund (``pdftext.extract_text``) –
        auch wenn ihr Name nach einem Auszug klingt.

        Eine hochgeladene Datei liest der Serverprozess damit nie selbst: Er ruft ``parse_document_isolated``, und im Kindprozess
        (``importers.worker``) läuft diese Methode.
        """
        import importers

        problems: List[str] = []
        text = pdftext.extract_text(filepath, problems)
        statement = None if problems else importers.parse_statement(
            filepath, os.path.basename(filepath), text)
        if statement is not None:
            return statement.as_dict()

        result = {
            'type': 'generic',
            'text': text,
            'iban': pdftext.extract_iban(text),
            'date': pdftext.extract_date(text)
        }
        if problems:
            result['problem'] = problems[0]
        return result
    
    def process_and_organize(self, filepath: str) -> Tuple[str, Dict]:
        """
        Parse document and organize into correct directory structure
        Returns: (new_filepath, parsed_data)

        Gelesen wird im Kindprozess (``parse_document_isolated``): Scheitert das, wirft die Methode ``StatementReadError``, und nichts wird abgelegt. Im
        Serverprozess läuft nur das Ablegen (``organize_file``).
        """
        with open(filepath, 'rb') as handle:
            data = handle.read(STATEMENT_MAX_FILE_BYTES + 1)
        parsed = parse_document_isolated(os.path.basename(filepath), data)

        if not parsed:
            return filepath, {}
        
        # Organize file based on parsed data
        if parsed.get('document_date'):
            doc_type = "bank_statement" if 'transactions' in parsed else "general"
            subdir = parsed.get('bank_code', '')
            
            new_path = self.organize_file(
                filepath,
                parsed['document_date'],
                doc_type,
                subdir
            )
            return new_path, parsed
        
        return filepath, parsed
