# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Belegdateien (seit 2.5.11): Ablage, Datum, Pfadprüfung und Anzeige – ohne HTTP.

Jede Datei, die auf der Belege-Seite hochgeladen wird, bekommt sofort einen Eintrag (``Database.insert_receipt_with_file``) und
liegt unter ``<Datenordner des Benutzers>/Belege/<Jahr>/<Nummer>_<Name>``; ``Documents.Path`` steht relativ zum Datenordner (mit
``/``). Den Pfad setzt der Server, nie der Client. Ein Kontoauszug ist dort ein Beleg wie jede andere Datei: Er wird nur gelesen,
um das Belegdatum zu finden und auf den Import der Seite „Buchungen“ hinzuweisen (``receipt_date``), nie importiert und nie in
``pending_imports/`` abgelegt. Eine PDF liest dafür ein Kindprozess (``document_parser.parse_document_isolated``): Der Serverprozess öffnet sie nie
mit pdfplumber, und sie wird dafür nirgends abgelegt.

Der Inhalt wird VOR der Transaktion der Datenbank als Teildatei (``write_part``) in den Jahresordner geschrieben (``year_folder``
legt ihn an und prüft, dass er kein Link ist); in der Transaktion belegt ``reserve_name`` nur den Namen, und ``os.replace`` setzt
die Teildatei an ihren Platz – das Schreiben von bis zu 200 MB hält so keine Schreibsperre. Nie wird eine vorhandene Datei
überschrieben.

``stored_receipt_path`` ist die EINE Stelle, über die ein gespeicherter Pfad geöffnet oder gelöscht wird: Der Wert in der
Datenbank gilt nur innerhalb von ``Belege/`` und – für Bestand aus dem früheren Upload – ``Documents/`` des angemeldeten
Benutzers (Muster ``export/invoice_files.path_in_documents``). Alles andere gilt als nicht vorhanden; der Pfad steht dann nur im
Server-Log, nie in einer Antwort. Gelöscht wird zusätzlich nur, was der Upload selbst abgelegt hat (``_uploaded_shape``:
``Belege/<JJJJ>/<Name>``, kein Link) – nie der Bestand des früheren Uploads und nie, was der Kontoauszug-Import unter
``Belege/<Jahr>/Konten/`` und ``Belege/<Jahr>/general/`` ablegt.

Ablage ohne Überschreiben (auch für den Import der Seite „Buchungen“): ``place_new`` legt Inhalt unter einem Namen ab, den es noch nicht gibt
(``O_EXCL``, ein Link oder Ordner gleichen Namens zählt als vorhanden), ``same_content`` vergleicht eine vorhandene Datei, ohne einem Link zu
folgen, und ``safe_subfolder`` legt einen Unterordner an und lehnt einen Link auf dem Weg ab. Die Zwischenablage unter ``upload_tmp/`` räumt
``sweep_staging`` auf, wenn ein Prozessende etwas liegen ließ.

Bekommt ein Beleg wegen eines Datums in einem anderen Jahr eine neue Nummer (``Database.update_receipt``), zieht seine Datei mit:
``movable_path`` entscheidet nach den Bedingungen des Löschens (Form des Uploads, reguläre Datei, kein anderer Beleg zeigt auf sie),
``move_for_number`` legt sie unter dem Namen mit der neuen Nummer in den Jahresordner des neuen Kreises (nie wird eine vorhandene Datei
überschrieben), ``move_back`` legt sie an ihren alten Platz zurück, wenn danach etwas scheitert.
"""
import collections
import datetime
import hashlib
import os
import re
import secrets
import shutil
import stat
import sys
import time
import traceback
import unicodedata

import userctx
from export.pdf_core import LOGO_CONTENT_TYPES, cut_bytes, logo_content_matches, logo_extension
from .period import parse_iso_date

BELEGE_DIR = 'Belege'                  # hier legt der Upload ab
LEGACY_DIR = 'Documents'               # hier legte der frühere Upload ab: Bestand bleibt les- und herunterladbar
STAGING_DIR = ('upload_tmp', 'receipts')     # Altbestand: Dort liegt nichts Neues mehr (eine PDF liest ein Kindprozess über ihre Bytes); ``sweep_staging`` räumt, was noch darin liegt, weiter ab (``upload_tmp`` sichert die Datensicherung nicht)
STATEMENT_STAGING_DIR = ('upload_tmp', 'statements')    # Zwischenablage des Imports der Seite „Buchungen“: ein Ordner je Datei
STAGING_MAX_AGE = 3600                 # so alt (Sekunden seit der letzten Änderung) muss ein Rest in der Zwischenablage sein, bevor ``sweep_staging`` ihn entfernt: Das Lesen einer PDF dauert höchstens Minuten, eine Stunde schützt jeden laufenden Upload
READ_NAME = 'beleg.pdf'                # unter diesem Namen liest das Kind eine PDF für ``receipt_date``: Die Importer erkennen eine Bank auch am Dateinamen, der des Uploads bestimmt hier nie, ob ein Beleg ein Kontoauszug ist

NAME_LIMIT = 120                       # so lang ist der bereinigte Name einer hochgeladenen Datei höchstens (Zeichen, ohne die Nummer davor)
EXTENSION_LIMIT = 20                   # davon die Endung mit Punkt höchstens
NAME_BYTES = 200                       # so lang ist der ganze abgelegte Name (Nummer, ``_``, Name) höchstens (Bytes in UTF-8) – bleibt mit ``_1000`` unter den 255 eines Dateinamens
NUMBER_BYTES = 60                      # davon die Nummer höchstens (Bytes in UTF-8)
DISPLAY_NAME_LIMIT = 255               # so lang ist ``Documents.Filename`` höchstens
STORED_PATH_LIMIT = 1024               # so lang ist ein gespeicherter Pfad höchstens (Zeichen): ein längerer Wert gilt als kein Pfad
HEAD_BYTES = 16                        # so viele Anfangsbytes genügen, um PDF und die Bilder der Positivliste zu erkennen
MAX_NAME_TRIES = 1000                  # so viele Namen probiert ``reserve_name`` (``_2`` … ``_1000``)
PART_SUFFIX = '.part'                  # so enden die Teildateien, die ``write_part`` im Jahresordner anlegt

NOT_FOUND = 'Diesen Beleg gibt es nicht.'
NO_FILE = 'Zu diesem Beleg liegt keine Datei vor.'
FOREIGN = 'Belege lassen sich nur über die Seite „Belege“ öffnen.'
OPEN_FAILED = 'Die Datei konnte nicht geöffnet werden – Einzelheiten stehen im Server-Log.'

# So heißen die Reste in der Zwischenablage: eine Datei ``<32 Hex-Zeichen>.pdf`` (Altbestand des Belegupload) bzw. ein Ordner ``<32 Hex-Zeichen>`` (Import der Seite „Buchungen“)
_STAGED_FILE = re.compile(r'[0-9a-f]{32}\.pdf')
_STAGED_FOLDER = re.compile(r'[0-9a-f]{32}')
# Erlaubt im Dateinamen einer abgelegten Datei – alles andere wird ``_``
_OUTSIDE = re.compile(r'[^A-Za-z0-9ÄÖÜäöüß ._()-]')
# Namen, unter denen Windows ein Gerät öffnet, auch mit Endung („NUL.pdf“): Als Dateiname bekämen sie nie eine Datei
_DEVICE_NAMES = frozenset({'CON', 'PRN', 'AUX', 'NUL', *(f'COM{n}' for n in range(1, 10)), *(f'LPT{n}' for n in range(1, 10))})
# So heißen die Ordner des Kontoauszug-Imports im Jahresordner (``Belege/<Jahr>/Konten/<Bank>/``, ``Belege/<Jahr>/general/``): Eine Datei,
# die ohne Rücksicht auf Groß-/Kleinschreibung genauso heißt, blockierte den Ordner
_IMPORT_FOLDERS = frozenset({'konten', 'general'})

OpenedReceipt = collections.namedtuple('OpenedReceipt', 'source size name inline removable')
# Eine Datei, die mit einer neuen Nummer umgezogen ist (``move_for_number``): der neue Wert für ``Documents.Path`` (relativ, mit ``/``) und
# der alte und der neue Platz auf der Platte (für ``move_back``)
MovedReceipt = collections.namedtuple('MovedReceipt', 'relative source target')


class UnsafeFolder(OSError):
    """Ein Ordner der Ablage – der Jahresordner unter ``Belege/``, ``Konten/``, der Bankordner, ``Documents/`` – ist ein Link (oder liegt sonst nicht
    dort, wo er liegen soll): Dort wird nichts abgelegt."""


def _today():
    return datetime.date.today().isoformat()


def remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ── Namen ────────────────────────────────────────────────────────────────────
def display_name(original):
    """Der Name einer hochgeladenen Datei, wie er in ``Documents.Filename`` steht und angezeigt wird: nur der Name (``\\`` zählt
    als Trenner), Unicode in NFC (ein Umlaut ist EIN Zeichen; macOS schickt ihn als zwei), ohne Steuerzeichen und unsichtbare Formatzeichen
    (Unicode-Kategorien ``Cc`` und ``Cf``: auch die C1-Steuerzeichen und die Richtungsumkehr U+202E, die „gnp.pdf“ als „pdf.png“ erscheinen
    ließe) und ohne Leerraum am Rand, höchstens ``DISPLAY_NAME_LIMIT`` Zeichen; leer ergibt ``Beleg``."""
    name = unicodedata.normalize('NFC', os.path.basename(str(original or '').replace('\\', '/')))
    return ''.join(char for char in name if unicodedata.category(char) not in ('Cc', 'Cf')).strip()[:DISPLAY_NAME_LIMIT] or 'Beleg'


def download_name(shown, stored):
    """Der Name, unter dem der Browser die Datei eines Belegs speichert: der angezeigte (``shown``, ``Documents.Filename``), ohne ihn der auf der Platte (``stored``).
    Fehlt ihm die Endung der abgelegten Datei – der Name ist frei änderbar –, kommt sie dazu: Ohne sie öffnet der Rechner die Datei nicht."""
    name = str(shown or '').strip() or stored
    extension = os.path.splitext(stored)[1]
    return name if name.lower().endswith(extension.lower()) else name + extension


def safe_file_part(text):
    """``text`` als Teil eines Dateinamens: Unicode in NFC, jedes Zeichen außerhalb von ``[A-Za-z0-9ÄÖÜäöüß ._()-]`` (auch
    ``/`` und ``\\``) wird ``_``, Punkte und Leerzeichen am Rand fallen weg."""
    return _OUTSIDE.sub('_', unicodedata.normalize('NFC', str(text or ''))).strip('. ')


def safe_receipt_name(original):
    """Der Dateiname, unter dem eine hochgeladene Datei abgelegt wird – nie ein Pfad, nie ein Name, der aus dem Ordner führt:
    ``\\`` gilt als Trenner, nur der Name bleibt (``basename``), Unicode in NFC, jedes Zeichen außerhalb von
    ``[A-Za-z0-9ÄÖÜäöüß ._()-]`` wird ``_``, Punkte und Leerzeichen am Rand fallen weg, höchstens ``NAME_LIMIT`` Zeichen (die
    Endung bleibt), leer ergibt ``Beleg``. Der Name eines Windows-Geräts („NUL“, „COM1“ …) bekommt einen Unterstrich davor. Der
    Name, unter dem die Datei dann liegt, ist ``stored_file_name`` (mit der Nummer davor und der Grenze in Bytes)."""
    name = safe_file_part(os.path.basename(str(original or '').replace('\\', '/')))
    stem, extension = os.path.splitext(name)
    extension = extension[:EXTENSION_LIMIT]
    name = (stem[:max(1, NAME_LIMIT - len(extension))] + extension).strip('. ') or 'Beleg'
    if name.split('.', 1)[0].rstrip().upper() in _DEVICE_NAMES:
        name = '_' + name
    return name


def stored_file_name(number, original):
    """Der Name, unter dem eine hochgeladene Datei abgelegt wird: ``<Nummer>_<Name>`` (ohne Nummer nur ``<Name>``).

    Die Nummer geht durch ``safe_file_part`` und ist höchstens ``NUMBER_BYTES`` Bytes lang, der Name ist ``safe_receipt_name``; der
    ganze Name hat höchstens ``NAME_BYTES`` Bytes in UTF-8 – gekürzt wird der Stamm des Namens (zeichenweise, nie mitten in einem
    Zeichen), die Endung bleibt. Ein Name, der ohne Rücksicht auf Groß-/Kleinschreibung ``Konten`` oder ``general`` heißt (so
    heißen die Ordner des Kontoauszug-Imports im Jahresordner), bekommt wie ein Windows-Gerätename einen Unterstrich davor; nur
    der ganze Name ist reserviert, ``Konten.pdf`` ist frei."""
    prefix = cut_bytes(safe_file_part(number), NUMBER_BYTES)
    lead = f'{prefix}_' if prefix else ''
    stem, extension = os.path.splitext(safe_receipt_name(original))
    room = NAME_BYTES - len(lead.encode('utf-8')) - len(extension.encode('utf-8'))
    name = lead + cut_bytes(stem, room) + extension
    return '_' + name if name.casefold() in _IMPORT_FOLDERS else name


def year_folder(year):
    """Der Ordner ``<Datenordner des Benutzers>/Belege/<year>`` für neue Dateien – angelegt, wenn er fehlt. ``Belege/`` selbst darf
    ein Link sein (ein Ordner auf einem anderen Laufwerk, ``DEPLOYMENT.md``), der Jahresordner nicht: Sein aufgelöster Pfad muss
    genau ``<Belege, aufgelöst>/<year>`` sein, sonst ``UnsafeFolder`` – eine Datei läge sonst dort, wohin der Link zeigt."""
    belege = os.path.join(userctx.user_data_dir(), BELEGE_DIR)
    folder = os.path.join(belege, str(year))
    os.makedirs(folder, exist_ok=True)
    if os.path.normcase(os.path.realpath(folder)) != os.path.normcase(os.path.join(os.path.realpath(belege), str(year))):
        raise UnsafeFolder('Der Jahresordner der Belege ist ein Link.')
    return folder


def write_part(folder, content):
    """Den Inhalt in eine neue Teildatei (``<32 Hex-Zeichen>.part``) in ``folder`` schreiben; liefert ihren Pfad. Angelegt wird mit
    ``O_CREAT|O_EXCL|O_NOFOLLOW`` (nie eine vorhandene Datei); scheitert das Schreiben, bleibt keine Teildatei liegen."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    path = os.path.join(folder, secrets.token_hex(16) + PART_SUFFIX)
    descriptor = os.open(path, flags, 0o640)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(content)
    except BaseException:
        remove_quietly(path)
        raise
    return path


def reserve_name(folder, name):
    """Den Namen ``name`` in ``folder`` belegen: eine leere Datei anlegen (``O_CREAT|O_EXCL|O_NOFOLLOW``) – nie eine vorhandene
    überschreiben: Gibt es den Namen schon (auch als Link oder Ordner), kommt ``_2``, ``_3`` … vor die Endung. Die leere Datei
    gehört dem Aufrufer; er ersetzt sie (``os.replace``) durch die Teildatei oder entfernt sie wieder. Returns ``(Pfad,
    Dateiname)``; sind ``MAX_NAME_TRIES`` Namen belegt, ``FileExistsError``."""
    stem, extension = os.path.splitext(name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    for attempt in range(1, MAX_NAME_TRIES + 1):
        candidate = name if attempt == 1 else f'{stem}_{attempt}{extension}'
        path = os.path.join(folder, candidate)
        try:
            os.close(os.open(path, flags, 0o640))
        except FileExistsError:
            continue
        return path, candidate
    raise FileExistsError(f'Kein freier Dateiname nach {MAX_NAME_TRIES} Versuchen.')


def place_new(folder, name, content):
    """Den Inhalt unter ``name`` in ``folder`` ablegen und den Pfad liefern – nie über etwas, das schon so heißt: ``FileExistsError`` (auch für einen
    Link oder Ordner dieses Namens). Der Inhalt wird zuerst als Teildatei geschrieben (``write_part``), der Name mit ``O_CREAT|O_EXCL|O_NOFOLLOW`` als
    leere Datei belegt und erst dann ersetzt (``os.replace``): Die Datei steht nie halb geschrieben da, und zwischen Prüfung und Ablegen kann nichts
    dazwischenkommen. Scheitert ein Schritt, bleiben weder die Teildatei noch der eigene Platzhalter liegen."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    part = write_part(folder, content)
    target = os.path.join(folder, name)
    reserved = False
    try:
        os.close(os.open(target, flags, 0o640))
        reserved = True
        os.replace(part, target)
    except BaseException:
        remove_quietly(part)
        if reserved:
            remove_quietly(target)
        raise
    return target


def same_content(path, content):
    """Hat die Datei ``path`` genau diesen Inhalt (SHA-256, in Stücken gelesen)? ``None``, wenn es keine reguläre Datei ist – ein Link, ein Ordner, eine Pipe,
    nichts – oder sie sich nicht öffnen lässt. Geöffnet wird mit ``O_NOFOLLOW`` und ohne zu warten; einem Link folgt der Vergleich nie."""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        regular = stat.S_ISREG(os.fstat(descriptor).st_mode)
    except BaseException:
        os.close(descriptor)
        raise
    if not regular:
        os.close(descriptor)
        return None
    digest = hashlib.sha256()
    with os.fdopen(descriptor, 'rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.digest() == hashlib.sha256(content).digest()


def safe_subfolder(base_real, *parts):
    """``<base_real>/<parts>`` – angelegt, wenn er fehlt. ``base_real`` ist ein aufgelöster Pfad (``realpath``). Der aufgelöste Pfad des Ordners muss
    genau ``<base_real>/<parts>`` sein, sonst ``UnsafeFolder``: Ein Teil des Wegs ist ein Link (oder liegt sonst anderswo), und eine Datei läge dort, wohin
    er zeigt – wie bei ``year_folder``. Ein Link, der schon da ist, wird erkannt, bevor darunter etwas angelegt wird."""
    folder = base_real
    for part in parts:
        folder = os.path.join(folder, part)
        if os.path.islink(folder):
            raise UnsafeFolder('Ein Ordner auf dem Weg der Ablage ist ein Link.')
    os.makedirs(folder, exist_ok=True)
    if os.path.normcase(os.path.realpath(folder)) != os.path.normcase(os.path.join(os.path.realpath(base_real), *parts)):
        raise UnsafeFolder('Ein Ordner auf dem Weg der Ablage ist ein Link.')
    return folder


def sweep_staging(now=None):
    """Reste in der Zwischenablage des angemeldeten Benutzers entfernen, die ein Prozessende liegen ließ: in ``upload_tmp/receipts/`` (Altbestand, es wird
    nichts mehr hineingelegt) die Dateien ``<32 Hex-Zeichen>.pdf``, in ``upload_tmp/statements/`` die Ordner ``<32 Hex-Zeichen>``, deren letzte Änderung
    (``lstat``) länger als ``STAGING_MAX_AGE`` Sekunden vor ``now`` (Vorgabe: jetzt) liegt. Alles mit einem anderen Namen bleibt; ein Link wird selbst
    entfernt, nie verfolgt. Ein Fehler hält nichts auf – der Rest bleibt für das nächste Mal."""
    limit = (time.time() if now is None else now) - STAGING_MAX_AGE
    for parts, pattern in ((STAGING_DIR, _STAGED_FILE), (STATEMENT_STAGING_DIR, _STAGED_FOLDER)):
        folder = os.path.join(userctx.user_data_dir(), *parts)
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if pattern.fullmatch(name) is None:
                continue
            path = os.path.join(folder, name)
            try:
                info = os.lstat(path)
                if info.st_mtime >= limit:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)
            except OSError:
                continue


# ── Datum und Art ────────────────────────────────────────────────────────────
def _iso_date(value):
    """``value`` (ein Datum oder ein Text) als ISO-Datum, wenn es ein gültiges ist (Jahr 1900–2200), sonst ``None``."""
    if isinstance(value, datetime.datetime):
        value = value.date()
    if isinstance(value, datetime.date):
        value = value.isoformat()
    return parse_iso_date(value)


def _read_pdf(content):
    """``(als Kontoauszug erkannt, Datum oder None)``. Gelesen wird im Kindprozess (``document_parser.parse_document_isolated``, Name ``READ_NAME``); die
    PDF wird dafür nirgends abgelegt. Scheitert das Lesen (Zeit, besetzt, Speicher, Absturz, Ausgabe), ist es „kein Datum, kein Auszug“ mit einer Logzeile, die nur
    den Grund nennt. Vorher räumt ``sweep_staging`` die Reste der Zwischenablage ab (auch den Altbestand unter ``upload_tmp/receipts/``)."""
    from importers import document_parser
    sweep_staging()
    try:
        parsed = document_parser.parse_document_isolated(READ_NAME, content) or {}
    except document_parser.StatementReadError as exc:
        print(f'Beleg-Upload: PDF nicht gelesen ({exc.reason})', file=sys.stderr)
        return False, None
    return 'transactions' in parsed, parsed.get('document_date') or parsed.get('date')


def _read_camt(name, content):
    from importers.camt import parse_upload
    statements = parse_upload(str(name), content)
    dates = (_iso_date(statement.document_date) for _label, statement in statements)
    return bool(statements), next((day for day in dates if day), None)


def _read_dkb_csv(content):
    from importers.dkb_csv import parse_csv
    return True, parse_csv(content).document_date


def receipt_date(name, content):
    """Datum, Art und Herkunft des Datums eines hochgeladenen Belegs: ``(JJJJ-MM-TT, ist_Kontoauszug, aus_der_Datei)``.

    Ein erkannter Kontoauszug (PDF der Volksbank oder DKB, CAMT als XML oder ZIP, Umsatzliste der DKB als CSV) liefert sein
    Belegdatum, wenn er eines nennt; sonst das Datum, das ein PDF nennt, sonst gilt der Tag des Uploads. ``aus_der_Datei`` sagt, woher
    das Datum stammt: ``True``, wenn die Datei ein gültiges Datum genannt hat (ein ISO-Datum der Jahre 1900–2200, ``_iso_date``),
    ``False``, wenn der Tag des Uploads eingesetzt ist – die Seite sagt es dem Nutzer (``dateRead`` in der Antwort des Uploads). Die
    Datei wird dafür nur gelesen – nie importiert, nie abgelegt. Jede Ausnahme beim Lesen heißt nur „kein Datum, kein Auszug“ (im Log
    steht eine Zeile mit dem Namen der Ausnahme, beim Lesen einer PDF im Kindprozess mit dem festen Grund, nie ein Dateiinhalt): Der Beleg entsteht trotzdem."""
    lower = str(name or '').lower()
    recognised, found = False, None
    try:
        if lower.endswith('.pdf'):
            recognised, found = _read_pdf(content)
        elif lower.endswith(('.xml', '.zip')):
            recognised, found = _read_camt(name, content)
        elif lower.endswith('.csv'):
            recognised, found = _read_dkb_csv(content)
    except Exception as exc:
        recognised, found = False, None
        print(f'Beleg-Upload: nicht als Kontoauszug gelesen ({type(exc).__name__})', file=sys.stderr)
    day = _iso_date(found)
    return day or _today(), recognised, day is not None


# ── Gespeicherter Pfad ───────────────────────────────────────────────────────
def _candidate(path):
    """Der Pfad zu einem gespeicherten Wert, Links nicht aufgelöst – oder ``None``, wenn der Wert kein brauchbarer Pfad ist (kein
    Text, leer, NUL, über ``STORED_PATH_LIMIT`` Zeichen: ein sehr langer, tief verschachtelter Wert bremste sonst jede Liste, die ihn
    auflöst).

    Ein relativer Wert hängt am Datenordner des Benutzers – außer er liegt schon vom Arbeitsverzeichnis aus darin (und das
    Arbeitsverzeichnis selbst nicht): So schreibt der Umzug von 1.x (``server/layout.py``) die Pfade alter Belege um
    (``./data/users/<Name>/Documents/…``, wie die Pfade der Rechnungen). Die Prüfung auf ``Belege/`` und ``Documents/`` des Benutzers
    bleibt in beiden Fällen dieselbe (``stored_receipt_path``)."""
    if not isinstance(path, str) or not path.strip() or '\0' in path or len(path) > STORED_PATH_LIMIT:
        return None
    if os.path.isabs(path):
        return path
    base = userctx.user_data_dir()
    try:
        base_abs = os.path.abspath(base)
        from_cwd = os.path.abspath(path)
        if _inside(from_cwd, base_abs) and not _inside(os.getcwd(), base_abs):
            return from_cwd
    except OSError:                    # Arbeitsverzeichnis nicht mehr da: wie jeder andere relative Wert
        pass
    return os.path.join(base, path)


def _resolve(path):
    candidate = _candidate(path)
    if candidate is None:
        return None
    try:
        return os.path.realpath(candidate)
    except (OSError, ValueError):
        return None


def _inside(real, root):
    try:
        return os.path.normcase(os.path.commonpath([real, root])) == os.path.normcase(root)
    except ValueError:                 # anderes Laufwerk unter Windows …
        return False


def _uploaded_shape(path):
    """Der aufgelöste Pfad, wenn der gespeicherte Wert genau die Form hat, in der der Upload ablegt – sonst ``None``. Nur eine solche
    Datei löscht ``remove_receipt_file`` (und nur für sie fragt die Seite „und seine Datei“).

    Die Form: ein relativer Wert, mit ``/`` getrennt genau ``Belege/<JJJJ>/<Name>`` (``<JJJJ>`` vier ASCII-Ziffern, ``<Name>`` nicht
    leer, ohne ``\\``, nicht ``.`` oder ``..``) UND der aufgelöste Pfad ist genau ``<Belege, aufgelöst>/<JJJJ>/<Name>``: weder die Datei
    noch der Jahresordner ist ein Link (``Belege/`` selbst darf einer sein). Was der Kontoauszug-Import unter ``Belege/<Jahr>/Konten/`` und
    ``…/general/`` ablegt, hat diese Form nicht, ebenso wenig ein absoluter Pfad, ``..`` im Wert oder der Bestand in ``Documents/``."""
    if not isinstance(path, str):
        return None
    parts = path.split('/')
    if len(parts) != 3 or parts[0] != BELEGE_DIR or not re.fullmatch('[0-9]{4}', parts[1]):
        return None
    name = parts[2]
    if not name or '\\' in name or name in ('.', '..'):
        return None
    real = _resolve(path)
    if real is None:
        return None
    expected = os.path.join(os.path.realpath(os.path.join(userctx.user_data_dir(), BELEGE_DIR)), parts[1], name)
    return real if os.path.normcase(real) == os.path.normcase(expected) else None


def stored_receipt_path(path, log=True):
    """Der aufgelöste Pfad (Links und ``..`` aufgelöst) zu dem Wert, der in ``Documents.Path`` steht – nur, wenn er in ``Belege/``
    oder ``Documents/`` des angemeldeten Benutzers liegt; sonst ``None``. Wovon aus ein relativer Wert gilt, sagt ``_candidate``.
    Ein Wert, der keine Datei nennt (``None``, leer oder nur Leerraum), ergibt ``None`` ohne Meldung; jeder andere abgelehnte
    Wert steht mit einer Zeile im Server-Log (``log=False`` für Listen: eine Zeile je Beleg füllte das Log)."""
    real = _resolve(path)
    if real is not None:
        base = userctx.user_data_dir()
        for folder in (BELEGE_DIR, LEGACY_DIR):
            if _inside(real, os.path.realpath(os.path.join(base, folder))):
                return real
    if log and not (path is None or (isinstance(path, str) and not path.strip())):
        print(f'Belegpfad außerhalb der Beleg-Ordner ignoriert: {path!r}', file=sys.stderr)
    return None


def inline_type(name, head):
    """Der Inhaltstyp, mit dem eine Datei im Browser ANGEZEIGT werden darf – sonst ``None``: nur wenn Endung UND Anfangsbytes
    passen. Ein PDF (``%PDF-``) und die Rasterbilder der Positivliste der Logos (``export/pdf_core.LOGO_CONTENT_TYPES``: PNG,
    JPG, GIF, WEBP). Alles andere – auch SVG, HTML und XML – wird nur heruntergeladen: Es liefe als Skript im Ursprung der App."""
    if os.path.splitext(str(name or ''))[1].lower() == '.pdf':
        return 'application/pdf' if head.startswith(b'%PDF-') else None
    extension = logo_extension(name)
    if extension and logo_content_matches(extension, head):
        return LOGO_CONTENT_TYPES[extension]
    return None


def open_receipt(path, log=True):
    """Die Datei eines Belegs zum Lesen öffnen: ``OpenedReceipt(source, size, name, inline, removable)`` – das Dateiobjekt (der
    Aufrufer schließt es), die Größe der geöffneten Datei, ihr Name auf der Platte, der Inhaltstyp, mit dem sie angezeigt werden
    darf (``inline_type``, sonst ``None``), und ob ``remove_receipt_file`` sie mit dem Beleg löscht (``_uploaded_shape``: die Form,
    in der der Upload ablegt, ``Belege/<Jahr>/<Name>``). ``None``, wenn es keine Datei gibt: kein gültiger Pfad
    (``stored_receipt_path``), nichts da oder keine reguläre Datei (ein Link, ein Ordner, eine Pipe).

    Geöffnet wird mit ``O_NOFOLLOW`` (ein Link, der erst nach der Prüfung an die Stelle der Datei tritt, scheitert) und ohne zu
    warten (eine Pipe hielte das Öffnen sonst auf); gelesen wird danach wartend."""
    real = stored_receipt_path(path, log)
    if real is None:
        return None
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    try:
        descriptor = os.open(real, flags)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        regular = stat.S_ISREG(info.st_mode)
        if regular and hasattr(os, 'O_NONBLOCK'):
            os.set_blocking(descriptor, True)
    except BaseException:
        os.close(descriptor)
        raise
    if not regular:
        os.close(descriptor)
        return None
    source = os.fdopen(descriptor, 'rb', buffering=0)
    try:
        head = source.read(HEAD_BYTES)
        source.seek(0)
    except BaseException:
        source.close()
        raise
    name = os.path.basename(real)
    return OpenedReceipt(source, info.st_size, name, inline_type(name, head), _uploaded_shape(path) is not None)


def file_info(stored):
    """Was die Seite zur Datei eines Belegs weiß: ``None`` (kein Pfad gespeichert), ``False`` (ein Pfad ist gespeichert, gilt aber
    nicht oder die Datei fehlt) oder ``OpenedReceipt`` (schon geschlossen: es zählen Name, ``inline`` und ``removable``).
    Der Pfad selbst erscheint nie auf der Seite."""
    if stored is None or (isinstance(stored, str) and not stored.strip()):
        return None
    try:
        opened = open_receipt(stored, log=False)
    except OSError:
        return False
    if opened is None:
        return False
    opened.source.close()
    return opened


# ── Löschen ──────────────────────────────────────────────────────────────────
def _shared(db, real, exclude_id=None):
    """Zeigt ein (anderer) Beleg auf dieselbe aufgelöste Datei? ``exclude_id``: dieser Beleg zählt nicht mit (er zieht selbst um)."""
    sql, args = "SELECT Path FROM Documents WHERE Path IS NOT NULL AND Path != ''", ()
    if exclude_id is not None:
        sql, args = sql + ' AND ID != ?', (exclude_id,)
    conn = db._get_connection()
    try:
        rows = conn.execute(sql, args).fetchall()
    finally:
        conn.close()
    same = os.path.normcase(real)
    return any(resolved is not None and os.path.normcase(resolved) == same
               for resolved in (_resolve(value) for (value,) in rows))


def remove_receipt_file(db, path):
    """Die Datei eines gelöschten Belegs entfernen – nur, wenn der gespeicherte Pfad genau die Form hat, in der der Upload ablegt
    (``_uploaded_shape``: ``Belege/<JJJJ>/<Name>``; nicht der Bestand des früheren Uploads in ``Documents/`` und nicht, was der
    Kontoauszug-Import unter ``Belege/<Jahr>/Konten/`` oder ``…/general/`` ablegt), er selbst eine reguläre Datei ist (kein Link)
    und kein anderer Beleg auf dieselbe aufgelöste Datei zeigt (die Zeile des gelöschten Belegs ist beim Aufruf schon weg). Ein
    Fehlschlag wird nur protokolliert. Returns ``True``, wenn die Datei gelöscht wurde."""
    try:
        real = stored_receipt_path(path)
        if real is None:
            return False
        if _uploaded_shape(path) is None:
            print(f'Belegdatei hat nicht die Form {BELEGE_DIR}/<Jahr>/<Name> einer hochgeladenen Datei, nicht entfernt: {path!r}',
                  file=sys.stderr)
            return False
        if not stat.S_ISREG(os.lstat(_candidate(path)).st_mode):
            print(f'Belegdatei ist keine reguläre Datei, nicht entfernt: {path!r}', file=sys.stderr)
            return False
        if _shared(db, real):
            print(f'Belegdatei gehört auch zu einem anderen Beleg, nicht entfernt: {path!r}', file=sys.stderr)
            return False
        os.remove(real)
        return True
    except FileNotFoundError:
        return False                   # sie ist schon weg
    except Exception:
        traceback.print_exc()
        return False


# ── Umziehen mit einer neuen Nummer ──────────────────────────────────────────
def movable_path(db, path, own_id):
    """Der aufgelöste Pfad der Datei eines Belegs, wenn sie mit einer neuen Nummer umziehen darf – sonst ``None`` (sie bleibt, wo sie ist). Es
    gelten die Bedingungen des Löschens (``remove_receipt_file``): Der gespeicherte Pfad hat genau die Form, in der der Upload ablegt
    (``_uploaded_shape``), die Datei selbst ist eine reguläre Datei (kein Link), und kein ANDERER Beleg zeigt auf dieselbe aufgelöste Datei
    (``own_id`` ist der Beleg, der umzieht). Ein Fehlschlag steht nur im Server-Log. Es wird nur gelesen."""
    try:
        source = _uploaded_shape(path)
        if source is None or not stat.S_ISREG(os.lstat(source).st_mode) or _shared(db, source, own_id):
            return None
        return source
    except OSError as exc:
        print(f'Belegdatei zieht nicht mit der neuen Nummer um ({type(exc).__name__}): {path!r}', file=sys.stderr)
        return None


def _without_number(name, number):
    """Der Name einer abgelegten Datei ohne die Nummer davor (``<Nummer>_``, wie ``stored_file_name`` sie setzt); trägt er sie nicht, bleibt er ganz."""
    lead = cut_bytes(safe_file_part(number), NUMBER_BYTES)
    return name[len(lead) + 1:] if lead and name.startswith(lead + '_') else name


def move_for_number(source, old_number, new_number, year):
    """Die Datei ``source`` (der aufgelöste Pfad aus ``movable_path``) eines Belegs, der eine neue Nummer bekommt, in den Jahresordner ``year``
    (``Belege/<JJJJ>``) legen – das Jahr des neuen Belegdatums, wie beim Upload, nicht das des Kreises – unter dem bisherigen Namen ohne die alte
    Nummer davor, mit der neuen davor (``stored_file_name``). Nie wird eine vorhandene Datei überschrieben (``reserve_name``: ein belegter Name
    bekommt ``_2``, ``_3`` …).

    Returns ``MovedReceipt``. Bei jedem Fehler – ein Jahresordner, der ein Link ist, kein freier Name, das Verschieben selbst – oder wenn ``year``
    keinen Ordner ``<JJJJ>`` ergibt (die Datei hätte danach nicht mehr die Form des Uploads) ``None``: Die Datei bleibt, wo sie ist, kein
    Platzhalter bleibt liegen, und der Grund steht nur im Server-Log."""
    label = f'{year:04d}' if isinstance(year, int) and not isinstance(year, bool) else ''
    if not re.fullmatch('[0-9]{4}', label):
        return None
    target = None
    try:
        folder = year_folder(label)
        target, file_name = reserve_name(folder, stored_file_name(new_number, _without_number(os.path.basename(source), old_number)))
        os.replace(source, target)         # ersetzt nur die leere Datei, die ``reserve_name`` eben selbst angelegt hat
    except OSError as exc:
        if target is not None:
            remove_quietly(target)
        print(f'Belegdatei zieht nicht mit der neuen Nummer um ({type(exc).__name__}): {source!r}', file=sys.stderr)
        return None
    return MovedReceipt('/'.join((BELEGE_DIR, label, file_name)), source, target)


def move_back(moved):
    """Die Datei, die ``move_for_number`` umgezogen hat, an ihren alten Platz zurücklegen – bestmöglich: Ein Fehlschlag steht nur im Server-Log."""
    try:
        os.replace(moved.target, moved.source)
    except OSError as exc:
        print(f'Belegdatei ließ sich nicht an ihren alten Platz zurücklegen ({type(exc).__name__}): {moved.source!r}', file=sys.stderr)
