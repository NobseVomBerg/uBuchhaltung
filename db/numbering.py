# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: numbering."""
import sqlite3
import os
import json
import re
import datetime
from collections import namedtuple
from decimal import Decimal
from money import to_minor, from_minor
from .invoice_versions import SENT_ROWS_SQL, is_iso_date

DEFAULT_NUMBER_FORMAT = '{yy}{l}{nnn}{s}'
# Die Belegarten, deren Nummer das Speichern vergibt, und der Buchstabe des Kreises, der beim ersten Speichern ohne Kreis entsteht
DOCUMENT_LETTERS = {'invoice': 'R', 'quote': 'A'}
RECEIPT_LETTER = 'B'
# Das Wort für die Nummer dieser Belegarten in den Meldungen eines Kreises (``NumberRangeError``)
DOCUMENT_NUMBER_NAMES = {'invoice': 'Rechnungsnummer', 'quote': 'Angebotsnummer'}
_NUMBER_TOKENS = re.compile(r'(\{yyyy\}|\{yy\}|\{l\}|\{nnn\}|\{nn\}|\{n\}|\{s\})')
# Mehr freie Nummern überspringt kein Kreis: Wer so viele belegte Nummern vor sich hat (oder eine
# Formatvorlage ohne Zähler), bekommt einen Fehler statt einer Endlosschleife
_MAX_SKIPPED_NUMBERS = 10000

NumberRange = namedtuple('NumberRange', 'id year letter suffix current fmt')
_COUNTER_TOKENS = ('{nnn}', '{nn}', '{n}')
# Die Kennung, unter der ``peek_next_number`` den Kreis eines Belegjahres nennt, den es noch nicht gibt (das Speichern legt ihn an):
# ``new:<JJJJ>`` – sie trägt das Jahr, damit die Buchungsmaske beim Speichern denselben Kreis meint wie beim Vorschlag (``new_range_year``)
NEW_RANGE = 'new:'
# Warum ein Beleg bei einem Wechsel des Jahres seine Nummer behält (``_receipt_renumbering``, ``Database.update_receipt``): Sie ist nicht die
# zuletzt vergebene ihres Kreises, ein anderer Beleg oder eine Buchung trägt sie, oder der Kreis des neuen Jahres liefert keine Nummer
KEPT_NOT_LAST = 'not_last'
KEPT_IN_USE = 'in_use'
KEPT_NO_COUNTER = 'no_counter'
# Größer wird eine laufende Nummer nie gewertet, und weiter reicht auch das Formular der Kreise nicht: Eine eigene Nummer wie „26R“ + 25 Neunen
# gilt als Text und hebt keinen Zähler – sonst stünde er so hoch, dass der nächste Schritt über die 64 Bit der Datenbank hinausginge
MAX_RUNNING = 999_999_999


def _current_year():
    """Das laufende Jahr – eine eigene Funktion, damit Tests es festlegen können."""
    return datetime.date.today().year


class NumberRangeError(ValueError):
    """Ein Nummernkreis liefert keine Nummer (Formatvorlage ohne Zähler, zu viele belegte
    Nummern hintereinander); ``str(exc)`` ist ein Klartext für die Oberfläche und nennt die Art
    des Belegs (``DOCUMENT_NUMBER_NAMES``: Rechnungsnummer, Angebotsnummer)."""


class NumberRangeExists(ValueError):
    """Einen Kreis dieser Art mit diesem Jahr, Buchstaben und Zusatz gibt es schon (``range_id``) – geschrieben ist nichts."""

    def __init__(self, range_id):
        super().__init__('Diesen Nummernkreis gibt es schon.')
        self.range_id = range_id


class NumberRangeChanged(ValueError):
    """Der Zähler steht nicht mehr, wo ihn das Formular beim Öffnen zeigte (``current``: wo er jetzt steht) – geschrieben ist nichts."""

    def __init__(self, current):
        super().__init__(f'Der Zählerstand hat sich inzwischen geändert (jetzt {current}).')
        self.current = current


def number_format_error(fmt):
    """Klartext, warum eine Formatvorlage keine Nummern liefern kann, sonst ``None``: Sie braucht genau
    einen Zähler (``{n}``, ``{nn}`` oder ``{nnn}``). Ohne Zähler hieße jede Nummer des Kreises gleich, mit
    mehreren bliebe offen, welcher zählt."""
    if sum(fmt.count(token) for token in _COUNTER_TOKENS) != 1:
        return ('Die Formatvorlage braucht genau einen Zähler: {n}, {nn} oder {nnn} '
                '(zum Beispiel {yy}{l}{nnn}{s}).')
    return None


def _has_year_token(fmt):
    """Enthält die Formatvorlage eine Jahreszahl (``{yy}`` oder ``{yyyy}``)? Nur dann haben die Nummern eines neuen Jahres einen eigenen
    Kreis, der wieder bei 1 beginnt – ohne Jahreszahl vergäbe ein zweiter Kreis dieselben Nummern noch einmal."""
    return '{yy}' in fmt or '{yyyy}' in fmt


def new_range_year(range_id):
    """Das Jahr aus der Kennung ``new:<JJJJ>`` (``NEW_RANGE``) eines noch nicht angelegten Kreises, die ``peek_next_number`` nennt – streng:
    genau vier ASCII-Ziffern hinter ``new:``, sonst ``None`` (dann gilt die Kennung als ungültig und verbraucht nichts)."""
    if isinstance(range_id, str) and re.fullmatch(re.escape(NEW_RANGE) + '[0-9]{4}', range_id):
        return int(range_id[len(NEW_RANGE):])
    return None


# Die Nummern, die ein noch nicht angelegter Kreis kennen muss (``_used_running``): alle, und nur die, in denen der feste Anfang einer Nummer
# des Kreises vorkommt (``INSTR``; der Vergleich selbst läuft in Python). Ein Wert, der kein Text ist, gilt als sein Text. Gelesen als BLOB und in
# Python dekodiert (``_number_text``): Ein Wert mit ungültigem UTF-8 (nur per SQL-Konsole möglich) bricht so weder Upload noch Vorschlag ab –
# als Text gelesen, wirft SQLite beim Dekodieren.
# Belege: die Belegnummern und die Beleg-Nr. der Buchungen
_USED_RECEIPT_NUMBERS = (
    ('SELECT CAST(Number AS BLOB) FROM Documents',
     'SELECT CAST(Number AS BLOB) FROM Documents WHERE INSTR(CAST(Number AS BLOB), CAST(? AS BLOB)) > 0'),
    ('SELECT CAST(DocumentNumber AS BLOB) FROM Bookings',
     'SELECT CAST(DocumentNumber AS BLOB) FROM Bookings WHERE INSTR(CAST(DocumentNumber AS BLOB), CAST(? AS BLOB)) > 0'),
)
# Rechnungen und Angebote (sie teilen sich die Tabelle und damit die eindeutige Nummer): die vorhandenen, und die Nummern, unter denen schon eine
# Rechnung versendet war – die Zeile im Protokoll bleibt, wenn die Rechnung gelöscht wird. Gesucht wird ohne Rücksicht auf Groß-/Kleinschreibung
_USED_DOCUMENT_NUMBERS = (
    ('SELECT CAST(InvoiceNumber AS BLOB) FROM Invoices',
     'SELECT CAST(InvoiceNumber AS BLOB) FROM Invoices WHERE INSTR(LOWER(InvoiceNumber), LOWER(?)) > 0'),
    (f'SELECT CAST(InvoiceNumber AS BLOB) FROM InvoiceCorrections WHERE {SENT_ROWS_SQL}',
     f'SELECT CAST(InvoiceNumber AS BLOB) FROM InvoiceCorrections WHERE INSTR(LOWER(InvoiceNumber), LOWER(?)) > 0 AND {SENT_ROWS_SQL}'),
)


def _number_text(value):
    """Eine als BLOB gelesene Nummer als Text, ohne Leerraum am Rand."""
    return bytes(value or b'').decode('utf-8', 'replace').strip()



class NumberRangeMixin:
    @staticmethod
    def _apply_number_format(fmt: str, year: int, letter: str, number: int, suffix: str = '') -> str:
        """Apply a format template to produce a number string.

        Placeholders:
          {yyyy}  - 4-digit year (e.g. 2026)
          {yy}    -  2-digit year (e.g. 26)
          {l}     - letter (uppercase)
          {nnn}   - 3-digit zero-padded number (e.g. 001)
          {nn}    - 2-digit zero-padded number
          {n}     - unpadded number
          {s}     - suffix (appended as-is, empty when not set)

        Default template '{yy}{l}{nnn}{s}' produces '26F001' or '26F002_A'.

        Leerraum außen gehört nicht zur Nummer (ein Zusatz, der auf ein Leerzeichen endet): Man sähe ihn nicht, und die Masken schneiden ihn ab –
        der Vorschlag wäre sonst nicht die Nummer, die zurückkommt. Im Kreis bleibt er stehen: Mit ``{s}{yy}{l}{nnn}`` trennt er („RE 26R001“).
        """
        result = fmt if fmt else DEFAULT_NUMBER_FORMAT
        result = result.replace('{yyyy}', str(year))
        result = result.replace('{yy}', str(year)[-2:])
        result = result.replace('{l}', letter.upper())
        result = result.replace('{nnn}', f'{number:03d}')
        result = result.replace('{nn}', f'{number:02d}')
        result = result.replace('{n}', str(number))
        result = result.replace('{s}', suffix or '')
        return result.strip()
    def fetch_number_ranges(self, range_type=None):
        """Fetch all number ranges, optionally filtered by type
        
        Args:
            range_type: Optional filter ('invoice', 'receipt_company', 'receipt_category')
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        if range_type:
            cursor.execute('SELECT * FROM NumberRanges WHERE Type = ? ORDER BY Year DESC, Letter, Prefix', (range_type,))
        else:
            cursor.execute('SELECT * FROM NumberRanges ORDER BY Type, Year DESC, Letter, Prefix')
        rows = cursor.fetchall()
        conn.close()
        return rows
    def get_number_range(self, range_type, year, letter, prefix=''):
        """Get a specific number range"""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM NumberRanges 
            WHERE Type = ? AND Year = ? AND Letter = ? AND Prefix = ?
        ''', (range_type, year, letter, prefix))
        row = cursor.fetchone()
        conn.close()
        return row
    def get_number_range_by_id(self, range_id):
        """Get number range by ID"""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM NumberRanges WHERE ID = ?', (range_id,))
        row = cursor.fetchone()
        conn.close()
        return row
    @staticmethod
    def _refuse_existing_range(conn, range_type, year, letter, prefix, own_id=None):
        """Gibt es – außer ``own_id`` – schon einen Kreis dieser Art mit Jahr, Buchstabe und Zusatz: ``NumberRangeExists``."""
        row = conn.execute('SELECT ID FROM NumberRanges WHERE Type = ? AND Year = ? AND Letter = ? AND Prefix = ? AND ID IS NOT ?',
                           (range_type, year, letter, prefix, own_id)).fetchone()
        if row is not None:
            raise NumberRangeExists(row[0])

    def insert_number_range(self, range_type, year, letter, prefix='', current_number=0, description='', number_format=None):
        """Insert a new number range – ``NumberRangeExists``, wenn es ihn schon gibt.

        Args:
            range_type: 'invoice', 'receipt_company', or 'receipt_category'
            year: 4-digit year (will be stored as-is, displayed as 2-digit)
            letter: Single letter identifier (e.g., 'R' for Rechnung)
            prefix: Optional suffix for subdivision (e.g., '_A') – appended after the number
            current_number: Starting number (default: 0)
            description: Optional description
            number_format: Format template (default: ``DEFAULT_NUMBER_FORMAT``)
        """
        conn = self._get_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            self._refuse_existing_range(conn, range_type, year, letter, prefix)
            conn.execute('''
                INSERT INTO NumberRanges (Type, Year, Letter, Prefix, CurrentNumber, Description, NumberFormat)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (range_type, year, letter, prefix, current_number, description, number_format or DEFAULT_NUMBER_FORMAT))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
    def update_number_range(self, range_id, year, letter, prefix='', current_number=0, description='', number_format=None, loaded_number=None):
        """Einen Kreis ändern (die Art bleibt). Returns ``False``, wenn es ihn nicht gibt; ``NumberRangeExists``, wenn ein anderer schon so heißt.

        ``loaded_number`` ist der Zähler, den das Formular beim Öffnen zeigte. Hat ihn der Nutzer nicht geändert (``current_number`` ist derselbe), bleibt der
        Zähler, wo er steht: Er kann inzwischen weitergezählt haben, und zurückgesetzt vergäbe er dieselben Nummern noch einmal. Hat er ihn geändert, zählt das
        nur, wenn der Zähler noch dort steht (sonst ``NumberRangeChanged``). Ohne ``loaded_number`` wird ``current_number`` geschrieben, wie er ist."""
        conn = self._get_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT Type, COALESCE(CurrentNumber, 0) FROM NumberRanges WHERE ID = ?', (range_id,)).fetchone()
            if row is None:
                conn.rollback()
                return False
            range_type, counter = row
            if loaded_number is not None:
                if current_number == loaded_number:
                    current_number = counter
                elif counter != loaded_number:
                    raise NumberRangeChanged(counter)
            self._refuse_existing_range(conn, range_type, year, letter, prefix, range_id)
            conn.execute('''
                UPDATE NumberRanges
                SET Year = ?, Letter = ?, Prefix = ?, CurrentNumber = ?, Description = ?, NumberFormat = ?
                WHERE ID = ?
            ''', (year, letter, prefix, current_number, description, number_format or DEFAULT_NUMBER_FORMAT, range_id))
            conn.commit()
            return True
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
    def delete_number_range(self, range_id):
        """Delete number range"""
        conn = self._get_connection()
        try:
            conn.execute('DELETE FROM NumberRanges WHERE ID = ?', (range_id,))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
    def get_next_number(self, range_type, year, letter, prefix=''):
        """Get the next available number in a range and increment the counter

        Returns the full formatted number string (e.g., '26R001' or '26R001_A')
        """
        key = (range_type, year, letter, prefix)
        with self.transaction() as tx:
            cursor = tx.conn.cursor()

            # Atomares Hochzählen: Der UPDATE nimmt die Schreibsperre, das SELECT danach liest den eigenen
            # Stand – kein anderer Schreiber kommt dazwischen (kein RETURNING: das kennen ältere SQLite-Versionen nicht)
            cursor.execute('''
                UPDATE NumberRanges SET CurrentNumber = CurrentNumber + 1
                WHERE Type = ? AND Year = ? AND Letter = ? AND Prefix = ?
            ''', key)
            row = None
            if cursor.rowcount > 0:
                cursor.execute('SELECT CurrentNumber, NumberFormat FROM NumberRanges '
                               'WHERE Type = ? AND Year = ? AND Letter = ? AND Prefix = ?', key)
                row = cursor.fetchone()

            if row:
                next_num, number_format = row
            else:
                # Create new range for this combination
                next_num = 1
                number_format = DEFAULT_NUMBER_FORMAT
                cursor.execute('''
                    INSERT INTO NumberRanges (Type, Year, Letter, Prefix, CurrentNumber, Description, NumberFormat)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (range_type, year, letter, prefix, next_num, '', number_format))

        return self._apply_number_format(number_format, year, letter, next_num, prefix)
    def peek_next_number(self, range_type, year=None):
        """Nächste Nummer eines Kreises ANSEHEN, ohne den Zähler zu erhöhen.

        Für Vorschläge in Formularen: der Nutzer soll die Nummer sehen, ohne
        dass jeder Klick eine verbrennt. Verbraucht wird sie erst beim
        Speichern (Rechnungen und Angebote: ``allocate_document_number``, sonst consume_number).

        Bei Rechnungen und Angeboten ist der Vorschlag die Nummer, die ``allocate_document_number`` vergäbe – auch
        ohne Kreis des Jahres (``_peek_document_number``: dann ``(Nummer, None)``). Bei den Belegnummern
        (``receipt_company``) ist es die Nummer, die ``take_receipt_number`` vergäbe (``_peek_receipt_number``): auch
        ohne Kreis des Jahres – dann ``(Nummer, NEW_RANGE)``. Bei jeder anderen Art zählt der Kreis des angefragten
        Jahres, sonst der jüngste, ohne Kreis ``(None, None)``.
        Returns: (formatierte Nummer, range_id); liefert der Kreis keine Nummer (Formatvorlage ohne Zähler), ist sie
        ``None`` – das Ansehen wirft nie einen Fehler.
        """
        if range_type in DOCUMENT_LETTERS:
            return self._peek_document_number(range_type, year)
        if range_type == 'receipt_company':
            return self._peek_receipt_number(year)
        ranges = self.fetch_number_ranges(range_type)
        if not ranges:
            return None, None
        chosen = None
        if year is not None:
            chosen = next((r for r in ranges if r[2] == year), None)
        chosen = chosen or ranges[0]
        # Spalten: 0=ID, 2=Year, 3=Letter, 4=Prefix, 5=CurrentNumber, 7=NumberFormat
        fmt = chosen[7] if len(chosen) > 7 and chosen[7] else None
        number = self._apply_number_format(
            fmt or DEFAULT_NUMBER_FORMAT, chosen[2], chosen[3] or '',
            (chosen[5] or 0) + 1, chosen[4] or '')
        return number, chosen[0]

    # ── Kreise lesen, Nummern erkennen, den Kreis eines Jahres wählen (alle Belegarten) ───────

    @staticmethod
    def _ranges_of(conn, range_type):
        """Die Nummernkreise einer Belegart, jüngstes Jahr zuerst (wie ``fetch_number_ranges``)."""
        rows = conn.execute(
            "SELECT ID, Year, Letter, Prefix, CurrentNumber, NumberFormat FROM NumberRanges "
            "WHERE Type = ? ORDER BY Year DESC, Letter, Prefix", (range_type,)).fetchall()
        return [NumberRange(r[0], r[1], r[2] or '', r[3] or '', r[4] or 0,
                            r[5] or DEFAULT_NUMBER_FORMAT) for r in rows]

    @staticmethod
    def _number_range_of(row):
        """Der Kreis aus einer Zeile von ``SELECT * FROM NumberRanges`` (Spalten: 0=ID, 2=Year, 3=Letter, 4=Prefix, 5=CurrentNumber,
        7=NumberFormat)."""
        fmt = row[7] if len(row) > 7 and row[7] else None
        return NumberRange(row[0], row[2], row[3] or '', row[4] or '', row[5] or 0, fmt or DEFAULT_NUMBER_FORMAT)

    def _format_range_number(self, rng, number):
        return self._apply_number_format(rng.fmt, rng.year, rng.letter, number, rng.suffix)

    def _number_in_range(self, rng, text):
        """Die laufende Nummer, wenn ``text`` zur Formatvorlage des Kreises passt (Jahr, Buchstabe
        und Zusatz wie im Kreis), sonst ``None``. Leerraum außen zählt nicht, wie beim Bilden der Nummer (``_apply_number_format``)."""
        values = {'{yyyy}': str(rng.year), '{yy}': str(rng.year)[-2:], '{l}': rng.letter.upper(), '{s}': rng.suffix}
        counters, around = [], ['', '']                 # der Zähler und der feste Text davor und dahinter
        for part in _NUMBER_TOKENS.split(rng.fmt):
            if part in _COUNTER_TOKENS:
                counters.append({'{nnn}': r'(\d{3,})', '{nn}': r'(\d{2,})', '{n}': r'(\d+)'}[part])
            else:
                around[bool(counters)] += values.get(part, part)
        if len(counters) != 1:
            return None
        match = re.fullmatch(re.escape(around[0].lstrip()) + counters[0] + re.escape(around[1].rstrip()), text.strip())
        return int(match.group(1)) if match else None

    def _running_of(self, rng, text):
        """Die laufende Nummer von ``text`` im Kreis ``rng``: ``text`` passt zur Vorlage (``_number_in_range``) und die Nummer liegt in
        ``1 … MAX_RUNNING`` – sonst ``None``. Eine Nummer mit mehr Ziffern, als Python in eine Zahl wandelt, ist ebenfalls keine: Sie löst
        keinen Fehler aus."""
        try:
            running = self._number_in_range(rng, text)
        except ValueError:
            return None
        return running if running is not None and 0 < running <= MAX_RUNNING else None

    @staticmethod
    def _target_range(ranges, range_type, year, like=None):
        """Der Kreis, aus dem ein Beleg des Jahres ``year`` seine Nummer bekommt (``ranges``: ``_ranges_of``, jüngstes Jahr zuerst).

        Der Kreis des Jahres, wenn es ihn gibt (bei mehreren der erste nach Buchstabe und Zusatz). Sonst ein NOCH NICHT gespeicherter (``id`` ist
        ``None``; wer die Nummer vergibt, legt ihn an): ohne jeden Kreis einer mit dem Buchstaben der Art (``DOCUMENT_LETTERS``,
        ``RECEIPT_LETTER``), ohne Zusatz und mit der Standardvorlage, sonst einer mit Buchstabe, Zusatz und Vorlage des jüngsten Kreises, wenn dessen
        Vorlage eine Jahreszahl trägt. Trägt sie keine, zählt der jüngste Kreis weiter: Ein zweiter Kreis vergäbe dieselben Nummern noch einmal. Der
        Zähler des neuen Kreises ist 0 – er beginnt erst bei der größten laufenden Nummer, die es zu seiner Vorlage schon gibt, wenn man ihn mit
        ``_started_target`` nimmt.

        ``like``: ein Beleg, der in seiner Reihe bleibt (``Database.update_receipt``, Umnummerieren) – der Kreis, aus dem er seine Nummer
        hat. Dann zählt nur, was dieselbe Reihe ist: der Kreis des Jahres mit demselben Buchstaben UND Zusatz, sonst – bei einer Vorlage mit
        Jahreszahl – ein noch nicht gespeicherter mit Buchstabe, Zusatz und Vorlage von ``like``, sonst bleibt ``like`` selbst der Kreis."""
        if like is not None:
            same = next((r for r in ranges if r.year == year and r.letter == like.letter and r.suffix == like.suffix), None)
            if same is not None:
                return same
            return NumberRange(None, year, like.letter, like.suffix, 0, like.fmt) if _has_year_token(like.fmt) else like
        same = next((r for r in ranges if r.year == year), None)
        if same is not None:
            return same
        if not ranges:
            return NumberRange(None, year, DOCUMENT_LETTERS.get(range_type, RECEIPT_LETTER), '', 0, DEFAULT_NUMBER_FORMAT)
        base = ranges[0]
        if _has_year_token(base.fmt):
            return NumberRange(None, year, base.letter, base.suffix, 0, base.fmt)
        return base

    def _used_numbers(self, conn, range_type, rng):
        """Die Nummern, die es schon gibt und die zum Kreis ``rng`` gehören können, als Texte ohne Leerraum am Rand: bei Belegen ``Documents.Number`` und
        ``Bookings.DocumentNumber``, bei Rechnungen und Angeboten die vorhandenen und jede Nummer, unter der schon eine Rechnung versendet war
        (``_USED_DOCUMENT_NUMBERS``). Die Abfrage grenzt auf den festen Anfang der Nummern ein (die Vorlage mit Jahr, Buchstabe und Zusatz eingesetzt, bis
        vor den Zähler) und liest die Tabellen einmal. Keine Eingrenzung gibt es, wenn der Zähler am Anfang steht oder ein Umlaut davor: ``LOWER`` kennt in
        SQLite nur ASCII. Der Kreis braucht eine brauchbare Vorlage (``number_format_error``)."""
        head = rng.fmt[:min(rng.fmt.find(token) for token in _COUNTER_TOKENS if token in rng.fmt)]
        # ``_apply_number_format`` setzt für eine leere Vorlage die Standardvorlage ein: Steht der Zähler vorn, ist der feste Anfang leer
        fixed = self._apply_number_format(head, rng.year, rng.letter, 0, rng.suffix) if head else ''
        return [_number_text(value) for everything, narrowed in (_USED_DOCUMENT_NUMBERS if range_type in DOCUMENT_LETTERS else _USED_RECEIPT_NUMBERS)
                for (value,) in (conn.execute(narrowed, (fixed,)) if fixed and fixed.isascii() else conn.execute(everything))]

    def _used_running(self, conn, range_type, rng):
        """Die größte laufende Nummer, die es zur Vorlage des Kreises ``rng`` schon gibt (``_used_numbers``, ``_running_of``) – 0, wenn keine passt. So beginnt
        ein neu angelegter Kreis nicht bei 0, wenn seine Nummern schon vergeben sind (sein Vorgänger wurde gelöscht oder auf ein anderes Jahr umgestellt, eine
        Nummer wurde von Hand eingetragen): Er vergäbe sie sonst ein zweites Mal. Die allergrößte (``MAX_RUNNING``) zählt nicht: Hinter ihr käme keine mehr."""
        runnings = (self._running_of(rng, text) for text in self._used_numbers(conn, range_type, rng))
        return max((running for running in runnings if running is not None and running < MAX_RUNNING), default=0)

    def _started_target(self, conn, range_type, ranges, year, like=None):
        """``_target_range`` – ein noch nicht gespeicherter Kreis mit brauchbarer Vorlage beginnt aber bei der größten laufenden Nummer, die es zu
        seiner Vorlage schon gibt (``_used_running``), nicht bei 0: Sein Vorschlag, seine erste Nummer und seine Anlage rechnen alle damit."""
        target = self._target_range(ranges, range_type, year, like)
        if target.id is None and not number_format_error(target.fmt):
            target = target._replace(current=self._used_running(conn, range_type, target))
        return target

    def _lift_counters(self, conn, ranges, text):
        """Eine eigene Nummer hebt den Zähler jedes Kreises aus ``ranges``, zu dessen Vorlage sie passt, auf ihre laufende Nummer – nie
        nach unten und nur bis ``MAX_RUNNING`` (eine größere Nummer gilt als Text, der Zähler bleibt). Es entsteht nie ein Kreis."""
        for other in ranges:
            number = self._running_of(other, text)
            if number is not None:
                conn.execute('UPDATE NumberRanges SET CurrentNumber = ? WHERE ID = ? '
                             'AND COALESCE(CurrentNumber, 0) < ?', (number, other.id, number))

    # ── Rechnungs- und Angebotsnummern: vergeben beim ersten Speichern ───────
    # Der Zähler gehört zur Transaktion des Aufrufers: scheitert das Speichern, ist auch die Nummer
    # nicht verbraucht. Löscht der Nutzer einen Rechnungsentwurf, gibt ``release_invoice_number`` sie
    # zurück; ein gelöschtes Angebot lässt eine Lücke. Eine Nummer, unter der schon eine Rechnung versendet
    # war, vergibt kein Kreis noch einmal (``_next_free_number``), auch nicht mit zurückgesetztem Zähler.

    @staticmethod
    def _year_of(invoice_date):
        text = str(invoice_date or '')[:4]
        return int(text) if text.isdigit() else datetime.date.today().year

    def _next_free_number(self, conn, rng, range_type):
        """Die nächste Nummer des Kreises, die noch frei ist, mit ihrer laufenden Nummer – ohne den Zähler anzufassen. Belegt ist, was eine
        Rechnung oder ein Angebot trägt, und jede Nummer, unter der schon eine Rechnung versendet war, auch eine, die es nicht mehr gibt
        (``_used_numbers``). Verglichen wird, was auf dem Papier dieselbe Nummer wäre: ohne Leerraum außen (eine aus altem Bestand trägt ihn
        noch) und ohne Rücksicht auf Groß-/Kleinschreibung („26r001“ ist „26R001“). ``NumberRangeError`` bei einer Formatvorlage ohne
        (oder mit mehreren) Zähler, wenn der Zähler an seinem Ende steht (``MAX_RUNNING``) oder keine ganze Zahl ist
        (nur per SQL-Konsole möglich) und wenn zu viele Nummern hintereinander belegt sind; die Meldung nennt die Art
        des Belegs (``range_type``)."""
        noun = DOCUMENT_NUMBER_NAMES[range_type]
        if number_format_error(rng.fmt):
            raise NumberRangeError(f'Der Nummernkreis liefert keine {noun}. {number_format_error(rng.fmt)}')
        taken = {text.casefold() for text in self._used_numbers(conn, range_type, rng)}
        number = rng.current
        for _ in range(_MAX_SKIPPED_NUMBERS):
            if not isinstance(number, int) or number >= MAX_RUNNING:
                raise NumberRangeError(f'Der Nummernkreis liefert keine {noun}. Sein Zählerstand lässt sich nicht weiterzählen.')
            number += 1
            text = self._format_range_number(rng, number)
            if text.casefold() not in taken:
                return text, number
        raise NumberRangeError(f'Im Nummernkreis ist keine freie {noun} zu finden.')

    def _peek_document_number(self, range_type, year):
        """Der Vorschlag für eine neue Rechnung oder ein neues Angebot im Jahr ``year`` (ohne Angabe das laufende): genau die Nummer, die
        ``allocate_document_number`` vergäbe. Gibt es für das Jahr noch keinen Kreis, rechnet der Vorschlag mit dem, der beim
        Speichern entstünde (``_started_target``). Verbraucht wird nichts.
        Returns ``(Nummer, range_id)``: ``range_id`` ist ``None``, solange der Kreis des Jahres noch nicht angelegt ist, und die
        Nummer ``None``, wenn der Kreis keine liefert – das Ansehen wirft nie einen Fehler."""
        conn = self._get_connection()
        try:
            target = self._started_target(conn, range_type, self._ranges_of(conn, range_type), _current_year() if year is None else year)
            try:
                return self._next_free_number(conn, target, range_type)[0], target.id
            except NumberRangeError:
                return None, target.id
        finally:
            conn.close()

    def allocate_invoice_number(self, conn, invoice_date, requested=None):
        """Die Nummer einer neuen Rechnung vergeben – in der Transaktion von ``conn`` (siehe
        ``allocate_document_number``)."""
        return self.allocate_document_number(conn, 'invoice', invoice_date, requested)

    def allocate_document_number(self, conn, range_type, document_date, requested=None):
        """Die Nummer eines neuen Belegs der Art ``range_type`` vergeben (``invoice``: Rechnung, ``quote``: Angebot; jede andere
        Art ist ein ``ValueError``) – in der Transaktion von ``conn``.

        Der Kreis ergibt sich aus dem Jahr von ``document_date`` (``_target_range``).

        * ``requested`` fehlt, oder es ist der Vorschlag (``peek_next_number``): Vergeben wird die nächste freie Nummer des
          Kreises (``_next_free_number``: eine belegte und eine, unter der schon eine Rechnung versendet war, wird übersprungen),
          der Zähler steht danach auf ihr. Gibt es für das Jahr noch keinen Kreis der Art, zählt eine Vorlage ohne Jahreszahl im
          jüngsten Kreis weiter; sonst entsteht einer (Buchstabe, Zusatz und Vorlage des jüngsten Kreises der Art, ohne einen
          ``R`` bzw. ``A``), der hinter der größten Nummer beginnt, die es zu seiner Vorlage schon gibt (``_started_target``).
        * ``requested`` ist eine eigene Nummer: Sie wird so übernommen. Passt sie zur Vorlage eines
          Kreises, hebt sie dessen Zähler auf ihre laufende Nummer – nie nach unten und nur bis ``MAX_RUNNING``.

        Returns die Nummer. Ist eine eigene belegt, scheitert erst das Einfügen des Belegs (eindeutige
        Nummer)."""
        if range_type not in DOCUMENT_LETTERS:
            raise ValueError(f'Unbekannte Belegart für die Nummernvergabe: {range_type!r}')
        if not conn.in_transaction:
            conn.execute('BEGIN IMMEDIATE')
        requested = (requested or '').strip()
        ranges = self._ranges_of(conn, range_type)
        target = self._started_target(conn, range_type, ranges, self._year_of(document_date))
        if requested:
            try:                                # eine eigene Nummer legt keinen Kreis an: Der Vorschlag ist sie nur in einem, den es schon gibt
                is_proposal = target.id is not None and requested == self._next_free_number(conn, target, range_type)[0]
            except NumberRangeError:            # ein Kreis ohne brauchbare Vorlage hindert keine eigene Nummer
                is_proposal = False
            if not is_proposal:
                self._lift_counters(conn, ranges, requested)
                return requested
        text, running = self._next_free_number(conn, target, range_type)
        if target.id is None:
            conn.execute("INSERT INTO NumberRanges (Type, Year, Letter, Prefix, CurrentNumber, Description, NumberFormat) VALUES (?, ?, ?, ?, ?, '', ?)",
                         (range_type, target.year, target.letter, target.suffix, running, target.fmt))
        else:
            conn.execute('UPDATE NumberRanges SET CurrentNumber = ? WHERE ID = ?', (running, target.id))
        return text

    def release_invoice_number(self, conn, number):
        """Die Nummer eines gelöschten Entwurfs zurückgeben – in der Transaktion von ``conn``.

        Der Zähler geht um eins zurück, aber nur, wenn er genau auf dieser Nummer steht: Wurde
        danach schon eine höhere vergeben, bleibt die Lücke. Returns ``True``, wenn ein Zähler
        zurückging."""
        if not conn.in_transaction:
            conn.execute('BEGIN IMMEDIATE')
        released = False
        for rng in self._ranges_of(conn, 'invoice'):
            running = self._running_of(rng, number or '')
            if running is not None:
                released |= conn.execute(
                    'UPDATE NumberRanges SET CurrentNumber = CurrentNumber - 1 '
                    'WHERE ID = ? AND CurrentNumber = ?', (rng.id, running)).rowcount > 0
        return released

    def number_range_outlook(self):
        """Was die Seite der Nummernkreise zu jedem Kreis sagt: ``{range_id: (nächste Nummer, in Gebrauch)}``. Die nächste Nummer ist die, die er vergäbe
        (``None``, wenn er keine liefert); in Gebrauch ist er, wenn die Belege seines Jahres ihre Nummern von ihm bekommen (``_target_range``) – von mehreren
        Kreisen einer Art und eines Jahres ist es immer nur einer. Die Belegnummern der Kategorien vergibt die App nicht: Dort gilt jeder als in Gebrauch."""
        conn = self._get_connection()
        try:
            outlook = {}
            for (range_type,) in conn.execute('SELECT DISTINCT Type FROM NumberRanges').fetchall():
                ranges = self._ranges_of(conn, range_type)
                for rng in ranges:
                    try:
                        number = (self._next_free_number(conn, rng, range_type)[0] if range_type in DOCUMENT_LETTERS
                                  else None if number_format_error(rng.fmt) else self._format_range_number(rng, rng.current + 1))
                    except (ValueError, TypeError):             # auch ein Zählerstand, der keine ganze Zahl ist: Die Seite zeigt ihn, damit er sich berichtigen lässt
                        number = None
                    in_use = range_type == 'receipt_category' or self._target_range(ranges, range_type, rng.year).id == rng.id
                    outlook[rng.id] = (number, in_use)
            return outlook
        finally:
            conn.close()

    # ── Belegnummern: der Kreis ``receipt_company`` ──────────────────────────
    # Derselbe Kreis nummeriert die Beleg-Nr. der Buchungen (``peek_next_number``/``consume_number``): Belegnummern sind nicht
    # eindeutig. Jedes Belegjahr hat seinen Kreis (``_target_range``): Hat ein Beleg ein Datum in einem Jahr ohne Kreis, legt
    # ``take_receipt_number`` einen an – mit Buchstabe, Zusatz und Vorlage des jüngsten Kreises, dessen Vorlage eine Jahreszahl trägt. Er
    # beginnt hinter den Nummern, die schon zu seiner Vorlage passen (``_used_running``: Belege und Buchungen), sonst bei 1. Nie für ein Jahr,
    # das noch nicht begonnen hat oder das es nie gab (``_bounded_receipt_year``).

    @staticmethod
    def _bounded_receipt_year(year):
        """Das Jahr, das für die Nummer eines Belegs zählt: ein ganzes Jahr ab 1900, höchstens das laufende; alles andere (kein Jahr, 0, ein Jahr
        vor 1900) gilt als das laufende. Ein Jahr in der Zukunft (falsch gelesen, ein Tippfehler wie 2062) und eins vor 1900 legen nie einen
        Kreis für ein Jahr an, das noch nicht begonnen hat oder das es nie gab."""
        current = _current_year()
        if isinstance(year, int) and not isinstance(year, bool) and year >= 1900:
            return min(year, current)
        return current

    @staticmethod
    def _receipt_year(receipt_date):
        """Das Jahr, in dessen Kreis ein Beleg mit diesem Datum seine Nummer bekommt: das Jahr des Datums, wenn es ein gültiges ISO-Datum
        ist (``is_iso_date``: ein Kalendertag der Jahre 1900–2200), sonst – leer, „0202-05-01“, ein Text – das laufende; höchstens das
        laufende (``_bounded_receipt_year``)."""
        return NumberRangeMixin._bounded_receipt_year(int(receipt_date[:4]) if is_iso_date(receipt_date) else None)

    def _peek_receipt_number(self, year):
        """Der Vorschlag für den nächsten Beleg des Jahres ``year`` (ohne Angabe oder ungültig – 0, vor 1900 – das laufende, höchstens das
        laufende: ``_bounded_receipt_year``): genau die Nummer, die ``take_receipt_number`` vergäbe. Gibt es für das Jahr noch keinen Kreis,
        rechnet der Vorschlag mit dem, der beim Speichern entstünde (``_started_target``: er beginnt bei der größten schon vergebenen laufenden
        Nummer). Returns ``(Nummer, range_id)``: ``range_id`` ist ``new:<JJJJ>`` (``NEW_RANGE``), solange der Kreis des Jahres noch nicht
        angelegt ist – das Jahr gehört dazu, die Buchungsmaske bringt es beim Speichern zurück (``consume_receipt_number``) –, und die Nummer dann
        ``None``, wenn dessen Vorlage keinen Zähler liefert. Das Ansehen wirft nie einen Fehler und verbraucht nichts."""
        conn = self._get_connection()
        try:
            target = self._started_target(conn, 'receipt_company', self._ranges_of(conn, 'receipt_company'), self._bounded_receipt_year(year))
        finally:
            conn.close()
        if not isinstance(target.current, int):             # nur per SQL-Konsole möglich
            return None, target.id
        if target.id is not None:
            return self._format_range_number(target, target.current + 1), target.id
        number = None if number_format_error(target.fmt) else self._format_range_number(target, target.current + 1)
        return number, f'{NEW_RANGE}{target.year}'

    def take_receipt_number(self, conn, receipt_date, requested=None, like=None):
        """Die Nummer eines neuen Belegs vergeben – in der Transaktion von ``conn``.

        Genommen wird der Kreis des Jahres von ``receipt_date`` (``_receipt_year``, ``_target_range``; wie ``peek_next_number``); ``like`` hält
        einen Beleg in seiner Reihe (``_target_range``, Umnummerieren in ``Database.update_receipt``).

        * ``requested`` fehlt, oder es ist der Vorschlag (die nächste Nummer dieses Kreises): Der Zähler rückt um eins vor,
          die Nummer wird nach der Formatvorlage des Kreises gebildet. Gibt es für das Jahr des Belegs noch keinen Kreis „Belegnummern
          Firma“, entsteht jetzt einer – in der Transaktion des Aufrufers: Scheitert sie, ist auch er weg –, und die Nummer ist seine erste:
          Er beginnt bei der größten laufenden Nummer, die schon eine Belegnummer oder Beleg-Nr. zu seiner Vorlage trägt (``_used_running``),
          sonst bei 1. Das Jahr ist das des Belegdatums, höchstens das laufende (``_receipt_year``: nur ein gültiges ISO-Datum zählt, sonst gilt
          das laufende Jahr); liefert die Vorlage keinen Zähler, entsteht kein Kreis.
        * ``requested`` ist eine eigene Nummer: Sie wird so übernommen, ohne dass ein Kreis entsteht. Passt sie zur Vorlage eines
          Kreises, hebt sie dessen Zähler auf ihre laufende Nummer – nie nach unten und nur bis ``MAX_RUNNING`` (eine
          größere Nummer gilt als Text, der Zähler bleibt).

        Returns die Nummer; ``''``, wenn die Vorlage des Kreises keinen Zähler liefert (oder sein Zählerstand keine ganze Zahl ist)."""
        if not conn.in_transaction:
            conn.execute('BEGIN IMMEDIATE')
        ranges = self._ranges_of(conn, 'receipt_company')
        requested = (requested or '').strip()
        rng = self._started_target(conn, 'receipt_company', ranges, self._receipt_year(receipt_date), like)
        usable = not number_format_error(rng.fmt) and isinstance(rng.current, int)
        if requested and not (usable and requested == self._format_range_number(rng, rng.current + 1)):
            self._lift_counters(conn, ranges, requested)
            return requested
        if not usable:
            return ''
        if rng.id is None:
            cursor = conn.execute(
                "INSERT INTO NumberRanges (Type, Year, Letter, Prefix, CurrentNumber, Description, NumberFormat) "
                "VALUES ('receipt_company', ?, ?, ?, ?, 'Belegnummern Firma', ?)", (rng.year, rng.letter, rng.suffix, rng.current, rng.fmt))
            rng = rng._replace(id=cursor.lastrowid)
        conn.execute('UPDATE NumberRanges SET CurrentNumber = COALESCE(CurrentNumber, 0) + 1 WHERE ID = ?', (rng.id,))
        number = conn.execute('SELECT CurrentNumber FROM NumberRanges WHERE ID = ?', (rng.id,)).fetchone()[0]
        return self._format_range_number(rng, number)

    def consume_receipt_number(self, year, number):
        """Die Nummer nachziehen, die die Buchungsmaske vorschlug, als es den Kreis des Jahres ``year`` noch nicht gab (``peek_next_number`` nannte
        ``new:<JJJJ>``, ``new_range_year``): Gegenstück zu ``consume_number`` für diesen Fall, in einer eigenen Transaktion. Das Jahr kommt aus der
        Kennung des Vorschlags, nicht aus dem Datum der Buchung – sie darf in einem anderen Jahr liegen –, und gilt wie ein Belegjahr
        (``_bounded_receipt_year``: ab 1900, höchstens das laufende).

        Der Kreis ist der, den ``take_receipt_number`` für dieses Jahr nähme (``_started_target``). Ein gespeicherter Kreis wird – wie bei
        ``consume_number`` – nur nach oben auf die laufende Nummer von ``number`` gehoben, wenn sie zu seiner Vorlage passt. Ein noch nicht
        gespeicherter wird NUR angelegt, wenn ``number`` genau sein Vorschlag ist (seine nächste Nummer): Der Zähler steht danach darauf. Eine
        überschriebene Nummer legt keinen Kreis an – der spätere Kreis zählt sie trotzdem mit (``_used_running``).

        Returns: True, wenn ein Zähler gehoben oder ein Kreis angelegt wurde."""
        conn = self._get_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            target = self._started_target(conn, 'receipt_company', self._ranges_of(conn, 'receipt_company'), self._bounded_receipt_year(year))
            text = (number or '').strip()
            running = self._running_of(target, text)
            changed = False
            if running is not None and target.id is not None:
                changed = conn.execute('UPDATE NumberRanges SET CurrentNumber = ? WHERE ID = ? AND COALESCE(CurrentNumber, 0) < ?',
                                       (running, target.id, running)).rowcount > 0
            elif running is not None and text == self._format_range_number(target, target.current + 1):
                conn.execute(
                    "INSERT INTO NumberRanges (Type, Year, Letter, Prefix, CurrentNumber, Description, NumberFormat) "
                    "VALUES ('receipt_company', ?, ?, ?, ?, 'Belegnummern Firma', ?)",
                    (target.year, target.letter, target.suffix, running, target.fmt))
                changed = True
            conn.commit()
            return changed
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _receipt_renumbering(self, conn, receipt_id, number, new_date):
        """Soll der Beleg ``receipt_id`` mit der unveränderten Nummer ``number`` eine neue bekommen, weil sein Datum ``new_date`` in einem
        anderen Jahr liegt als bisher? In der Transaktion von ``conn``, rein lesend; dass das Jahr wechselt, ist Sache des Aufrufers.

        Returns ``(plan, kept)``. ``plan`` ist ``(bisheriger Kreis, laufende Nummer)``, wenn umnummeriert wird, sonst ``None``; ``kept`` nennt
        dann, warum die Nummer bleibt (``KEPT_NOT_LAST``, ``KEPT_IN_USE``), oder ist ``None``, wenn es nichts zu sagen gibt.

        Umnummeriert wird nur die zuletzt vergebene Nummer ihres Kreises (der Zähler steht genau auf ihr, in der Schreibweise, die der Kreis
        vergibt – ihr Zähler geht danach um eins zurück, es bleibt keine Lücke), und nur in ihrer Reihe: Das Ziel ist der Kreis des neuen Jahres
        mit demselben Buchstaben und Zusatz (``_target_range(like=…)``), und es muss ein anderer sein als der bisherige. Dazu trägt kein
        ANDERER Beleg und keine Buchung die Nummer (verglichen wie in ``release_receipt_number``). Passt die Nummer zu keinem Kreis oder wäre
        der Kreis des neuen Jahres der, zu dessen Vorlage sie passt, gibt es nichts zu tun und nichts zu sagen."""
        ranges = self._ranges_of(conn, 'receipt_company')
        year = self._receipt_year(new_date)
        fitting = [(rng, running) for rng in ranges if (running := self._running_of(rng, number)) is not None]
        last = next(((rng, running) for rng, running in fitting
                     if number == self._format_range_number(rng, running) and rng.current == running), None)
        if last is None:
            if not fitting or any(self._target_range(ranges, 'receipt_company', year, like=rng).id == rng.id for rng, _running in fitting):
                return None, None
            return None, KEPT_NOT_LAST
        old, running = last
        if self._target_range(ranges, 'receipt_company', year, like=old).id == old.id:
            return None, None
        if self._receipt_number_in_use(conn, number, exclude_document_id=receipt_id):
            return None, KEPT_IN_USE
        return (old, running), None

    @staticmethod
    def _receipt_number_in_use(conn, number, exclude_document_id=None):
        """Trägt ein Beleg oder eine Buchung (``Bookings.DocumentNumber``) diese Nummer? Verglichen wird ohne Leerraum am Rand und
        ohne Rücksicht auf Groß-/Kleinschreibung („26b001“ ist „26B001“). Die Abfrage grenzt mit ``INSTR(LOWER(…), LOWER(?))`` vor,
        der Vergleich selbst läuft in Python. ``exclude_document_id``: dieser Beleg zählt nicht mit (er ändert gerade seine Nummer)."""
        wanted = number.strip()
        documents, document_args = 'SELECT Number FROM Documents WHERE INSTR(LOWER(Number), LOWER(?)) > 0', (wanted,)
        if exclude_document_id is not None:
            documents, document_args = documents + ' AND ID != ?', (wanted, exclude_document_id)
        for sql, args in ((documents, document_args),
                          ('SELECT DocumentNumber FROM Bookings WHERE INSTR(LOWER(DocumentNumber), LOWER(?)) > 0', (wanted,))):
            if any((value or '').strip().casefold() == wanted.casefold() for (value,) in conn.execute(sql, args)):
                return True
        return False

    def release_receipt_number(self, conn, number):
        """Die Nummer eines gelöschten Belegs zurückgeben – in der Transaktion von ``conn``, NACH dem Löschen seiner Zeile.

        Der Zähler des Kreises, zu dessen Vorlage die Nummer passt, geht um eins zurück – aber nur, wenn die Nummer genau die ist,
        die der Kreis für ihre laufende Nummer vergibt („26B0001“ ist nicht „26B001“: die Nummer, die der Kreis vergäbe, ist
        damit nicht frei), er genau auf dieser Nummer steht (es war die zuletzt vergebene) und kein anderer Beleg und keine
        Buchung sie trägt (verglichen ohne Leerraum am Rand und ohne Rücksicht auf Groß-/Kleinschreibung: die Nummer ist nicht
        eindeutig und noch in Gebrauch). Eine Nummer mitten im Kreis bleibt eine Lücke und wird nie neu vergeben; umnummeriert
        wird nie, und es geht nie mehr als einen Schritt zurück. Returns ``True``, wenn ein Zähler zurückging."""
        if not conn.in_transaction:
            conn.execute('BEGIN IMMEDIATE')
        text = (number or '').strip()
        released = False
        in_use = None
        for rng in self._ranges_of(conn, 'receipt_company'):
            running = self._running_of(rng, text)
            if running is None or text != self._format_range_number(rng, running):
                continue
            if in_use is None:
                in_use = self._receipt_number_in_use(conn, text)
            if in_use:
                return False
            released |= conn.execute(
                'UPDATE NumberRanges SET CurrentNumber = CurrentNumber - 1 '
                'WHERE ID = ? AND CurrentNumber = ?', (rng.id, running)).rowcount > 0
        return released

    def consume_number(self, range_id, number):
        """Zähler nachziehen, wenn die gespeicherte Nummer über ihm liegt – er geht nie nach unten.

        Gegenstück zu peek_next_number: erst das Speichern verbraucht die Nummer. Passt die Nummer zur Formatvorlage des Kreises
        (Jahr, Buchstabe und Zusatz wie im Kreis) und liegt ihre laufende Nummer über dem Zähler (höchstens
        ``MAX_RUNNING``), steht der Zähler danach auf ihr. Das schließt den Vorschlag der Maske ein (die nächste Nummer),
        aber auch eine höhere: Seit das Löschen eines Belegs den Zähler zurücknehmen kann, läge eine gespeicherte Nummer sonst
        über dem Zähler, und der nächste Upload vergäbe sie noch einmal. Eine Nummer, die nicht zur Vorlage passt, nicht über
        dem Zähler liegt (ein anderer Weg hat weitergezählt) oder zu groß ist, lässt den Zähler stehen.

        Returns: True, wenn der Zähler erhöht wurde.
        """
        row = self.get_number_range_by_id(range_id)
        if not row:
            return False
        running = self._running_of(self._number_range_of(row), (number or '').strip())
        if running is None:
            return False
        conn = self._get_connection()
        try:
            cursor = conn.execute(
                'UPDATE NumberRanges SET CurrentNumber = ? WHERE ID = ? AND COALESCE(CurrentNumber, 0) < ?',
                (running, range_id, running))
            changed = cursor.rowcount > 0
            conn.commit()
            return changed
        finally:
            conn.close()

    def format_number(self, year, letter, suffix, number, number_format=None):
        """Format a number using the given template (default: ``DEFAULT_NUMBER_FORMAT``)"""
        return self._apply_number_format(number_format or DEFAULT_NUMBER_FORMAT, year, letter, number, suffix)
    def parse_number(self, number_str):
        """Parse a formatted number string back to components
        
        Returns: (year, letter, prefix, number) or None if invalid
        """
        import re
        # Pattern: 2-digit year, 1 letter, 3+ digits, optional prefix (_Letter)
        match = re.match(r'^(\d{2})([A-Z])(\d{3,})(_[A-Z])?$', number_str)
        if match:
            year_short = int(match.group(1))
            # Convert 2-digit year to 4-digit (assuming 2000s)
            year = 2000 + year_short if year_short < 100 else year_short
            letter = match.group(2)
            number = int(match.group(3))
            prefix = match.group(4) or ''
            return (year, letter, prefix, number)
        return None
    def get_current_number_info(self, range_type, year, letter, prefix=''):
        """Get info about the current state of a number range

        Returns: dict with 'current_number', 'next_number', 'formatted_next'
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute('''
            SELECT CurrentNumber, NumberFormat FROM NumberRanges
            WHERE Type = ? AND Year = ? AND Letter = ? AND Prefix = ?
        ''', (range_type, year, letter, prefix))
        row = cursor.fetchone()
        conn.close()

        current = row[0] if row else 0
        number_format = row[1] if row else DEFAULT_NUMBER_FORMAT
        next_num = current + 1

        return {
            'current_number': current,
            'next_number': next_num,
            'formatted_next': self._apply_number_format(number_format, year, letter, next_num, prefix)
        }
