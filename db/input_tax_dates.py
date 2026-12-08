# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: input_tax_dates – das Vorsteuer-Datum eines Buchungssatzes (Tabelle ``BookingTaxDates``: eine Zeile je Satz, dem jemand ein Datum gesetzt hat).

Das Vorsteuer-Datum ist der Tag, an dem Leistung und Rechnung vorliegen; die Umsatzsteuer-Voranmeldung zählt die Vorsteuer danach. Keine Zeile heißt: nicht gesetzt (der ganze Bestand). Es gibt das Datum nur an einem
Buchungssatz (``BookingType = 'entry'``), nie an einer Bankbewegung. Welcher Satz Vorsteuer trägt und welches Datum zählt, entscheidet nicht diese Schicht, sondern ``db/ustva.py``.

Gelesen wird streng (``get_input_tax_date``, ``get_input_tax_dates``, beide über ``read_input_tax_dates`` – dieselbe Lesart nutzt ``Database._ustva_read``): Was kein ISO-Datum ist (``invoice_versions.is_iso_date``: ein Kalendertag, den es gibt, Jahr 1900–2200, ohne Leerraum) – anderer Typ, anderer
Text, ein Tag außerhalb –, gilt als nicht gesetzt (``None``) und ist nie ein Fehler: Ein Wert, der per SQL-Konsole an der Anwendung vorbei in die Tabelle kam, sperrt keine Seite. Geschrieben wird in EINER Transaktion
(``BEGIN IMMEDIATE``), je Satz eine Zeile (ein neues Datum ersetzt das alte, ``None`` löscht die Zeile); das Replay-Log folgt nach dem Commit und nur, wenn sich etwas geändert hat."""
from .invoice_versions import is_iso_date

#: Die festen Sätze der Ablehnung: nie mit dem Datum oder der ID darin.
INPUT_TAX_DATE_INVALID = 'Ungültiges Datum.'
INPUT_TAX_DATE_ENTRY_ONLY = 'Ein Vorsteuer-Datum gibt es nur an einem Buchungssatz.'
INPUT_TAX_DATE_GONE = 'Diesen Buchungssatz gibt es nicht (mehr).'

# So viele IDs gehen in EINE Anweisung (SQLite begrenzt die Zahl der Variablen je Anweisung)
_ID_BLOCK = 500

# Gelesen als BLOB und nur, wenn die Zelle Text ist (wie ``db/settings.py``): Ein Text, der kein UTF-8 ist, ließe sonst schon das Lesen mit einem Fehler scheitern.
_VALUE = "CASE WHEN typeof(InputTaxDate) = 'text' THEN CAST(InputTaxDate AS BLOB) END"
_WRITE = 'INSERT OR REPLACE INTO BookingTaxDates (Booking_ID, InputTaxDate) VALUES (?, ?)'
_DELETE = 'DELETE FROM BookingTaxDates WHERE Booking_ID = ?'


class InputTaxDateRefused(ValueError):
    """Das Setzen eines Vorsteuer-Datums wird abgelehnt: Den Satz gibt es nicht (``INPUT_TAX_DATE_GONE``) oder er ist kein Buchungssatz (``INPUT_TAX_DATE_ENTRY_ONLY``). ``str(exc)`` ist der feste Klartext –
    nie der Text einer Systemausnahme. Nichts ist geschrieben."""

    @property
    def gone(self):
        """Der Fall „den Satz gibt es nicht“ (sonst: kein Buchungssatz) – für den Aufrufer, der beide Fälle verschieden meldet."""
        return str(self) == INPUT_TAX_DATE_GONE


def _read_value(raw):
    """Das Datum einer Zelle, gelesen mit ``_VALUE`` – ``None``, wenn sie kein ISO-Datum trägt."""
    try:
        text = None if raw is None else raw.decode('utf-8')
    except UnicodeDecodeError:
        return None
    return text if is_iso_date(text) else None


def read_input_tax_dates(conn, booking_ids=None) -> dict[int, str]:
    """``{Booking_ID: Datum}`` aus ``BookingTaxDates`` über eine vorhandene Verbindung oder einen Cursor – die EINE strenge Lesart (nur ein Wert, den ``invoice_versions.is_iso_date`` besteht; jeder
    andere gilt als nicht gesetzt), die ``get_input_tax_dates`` und die Voranmeldung (``Database._ustva_read``) teilen. ``booking_ids`` ``None`` liest die ganze Tabelle (eine einzige Abfrage:
    sie hat nur eine Zeile je Satz, dem jemand ein Datum gesetzt hat), sonst gehen die IDs in Blöcken zu 500 an die Datenbank. Rein lesend; löst wegen des Inhalts nie eine Ausnahme aus."""
    found = {}
    if booking_ids is None:
        queries = [(f'SELECT Booking_ID, {_VALUE} FROM BookingTaxDates', ())]
    else:
        ids = list(booking_ids)
        queries = [(f"SELECT Booking_ID, {_VALUE} FROM BookingTaxDates WHERE Booking_ID IN ({','.join('?' * len(block))})", block)
                   for block in (ids[start:start + _ID_BLOCK] for start in range(0, len(ids), _ID_BLOCK))]
    for sql, params in queries:
        for booking_id, raw in conn.execute(sql, params).fetchall():
            date = _read_value(raw)
            if date is not None:
                found[booking_id] = date
    return found


class InputTaxDatesMixin:
    def get_input_tax_date(self, booking_id) -> str | None:
        """Das Vorsteuer-Datum des Satzes ``booking_id`` als ISO-Text – oder ``None``, wenn keines gesetzt ist oder der gespeicherte Wert kein ISO-Datum ist (``invoice_versions.is_iso_date``).
        Rein lesend; löst wegen des Inhalts der Datenbank nie eine Ausnahme aus."""
        return next(iter(self.get_input_tax_dates([booking_id]).values()), None)

    def get_input_tax_dates(self, booking_ids) -> dict[int, str]:
        """``{Booking_ID: Datum}`` der Sätze in ``booking_ids``, denen ein Vorsteuer-Datum gesetzt ist – nur die lesbaren (``get_input_tax_date``); ein Satz ohne Datum steht nicht darin. Die IDs gehen in Blöcken zu
        500 an die Datenbank, in EINER Verbindung (``read_input_tax_dates``). Rein lesend."""
        ids = list(booking_ids)
        if not ids:
            return {}
        conn = self._get_connection()
        try:
            return read_input_tax_dates(conn, ids)
        finally:
            conn.close()

    def set_input_tax_date(self, booking_id, date) -> bool:
        """Das Vorsteuer-Datum des Satzes ``booking_id`` auf ``date`` (``'JJJJ-MM-TT'``) setzen – ein vorhandenes wird ersetzt – oder mit ``date=None`` zurücksetzen (die Zeile entfällt). Liefert ``True``, wenn sich
        etwas geändert hat, und ``False``, wenn der Satz schon so stand: Dann ist nichts geschrieben und nichts im Replay-Log.

        Ein ``date``, das kein ISO-Datum ist (``invoice_versions.is_iso_date``; auch eine Zahl oder Text anderer Form), ist ein ``ValueError`` mit ``INPUT_TAX_DATE_INVALID``. Sonst läuft alles in EINER
        Transaktion (``BEGIN IMMEDIATE``), die Prüfung im selben Stand wie das Schreiben: Gibt es den Satz nicht, ist es eine ``InputTaxDateRefused`` mit ``INPUT_TAX_DATE_GONE`` (``gone`` ist wahr); ist er kein
        Buchungssatz (``BookingType`` nicht ``'entry'``), eine mit ``INPUT_TAX_DATE_ENTRY_ONLY`` (``gone`` ist falsch). Bei jeder Ablehnung ist nichts geschrieben und keine Sperre gehalten. Das Replay-Log folgt nach dem Commit."""
        if date is not None and not is_iso_date(date):
            raise ValueError(INPUT_TAX_DATE_INVALID)
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            row = tx.conn.execute('SELECT BookingType FROM Bookings WHERE ID = ?', (booking_id,)).fetchone()
            if row is None:
                raise InputTaxDateRefused(INPUT_TAX_DATE_GONE)
            if row[0] != 'entry':
                raise InputTaxDateRefused(INPUT_TAX_DATE_ENTRY_ONLY)
            # Verglichen in der Datenbank: ein gespeicherter Wert anderen Typs (oder Text, der kein UTF-8 ist) gilt nie als dasselbe Datum und wird ersetzt
            stored = tx.conn.execute("SELECT typeof(InputTaxDate) = 'text' AND InputTaxDate = ? FROM BookingTaxDates WHERE Booking_ID = ?",
                                     (date, booking_id)).fetchone()
            if date is None:
                if stored is None:
                    return False
                sql, params, description = _DELETE, (booking_id,), 'Delete input tax date'
            else:
                if stored is not None and stored[0]:
                    return False
                sql, params, description = _WRITE, (booking_id, date), 'Set input tax date'
            tx.conn.execute(sql, params)
            tx.log.append((sql, params, description))
        return True
