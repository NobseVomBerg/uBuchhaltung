# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: receipts."""
import sqlite3
import os
import json
import traceback
from collections import namedtuple
from decimal import Decimal
from money import to_minor, from_minor
from .core import DeleteRefused, RecordChanged, add_fold_function, fold_text, reference_texts, row_state, search_limit
from .invoice_versions import is_iso_date
from .numbering import KEPT_NO_COUNTER

#: Ergebnis von ``update_receipt``: ob es den Beleg gab (``found``), die Nummer, die danach gespeichert ist (``number``), ob er eine neue bekam
#: (``renumbered``; ``old_number`` ist dann die bisherige), warum er seine behielt, obwohl sein Datum das Jahr wechselte (``kept``: ``None``,
#: ``numbering.KEPT_NOT_LAST``, ``numbering.KEPT_IN_USE`` oder ``numbering.KEPT_NO_COUNTER``), ob seine Datei mit der Nummer umzog (``moved``)
#: und ob er überhaupt eine gespeicherte Datei hat (``has_file``: sonst gibt es nichts, was bei der alten Nummer liegen bliebe)
ReceiptUpdate = namedtuple('ReceiptUpdate', 'found number renumbered old_number kept moved has_file')

#: Die gespeicherten Dateipfade, jeder einmal: der Belege und der Dokumente von Rechnungen und Angeboten (``stored_file_paths``, Datensicherung)
RECEIPT_PATHS = "SELECT Path FROM Documents WHERE COALESCE(Path, '') <> ''"
DOCUMENT_PATHS = ("SELECT PDFPath FROM Invoices WHERE COALESCE(PDFPath, '') <> '' "
                  "UNION SELECT XMLPath FROM Invoices WHERE COALESCE(XMLPath, '') <> ''")


def _year_changed(old_date, new_date):
    """Liegen die beiden Daten in verschiedenen Jahren? Nur, wenn beide ein ISO-Datum sind (``is_iso_date``) – sonst ``False``: Ein Datum, das
    sich nicht lesen lässt, löst nie eine neue Nummer aus."""
    return is_iso_date(old_date) and is_iso_date(new_date) and old_date[:4] != new_date[:4]


def receipt_state(row):
    """Der Änderungsstand eines Belegs (``row_state``). ``row``: seine Zeile aus ``Documents`` (``fetch_receipts``, ``get_receipt_by_id``)."""
    return row_state([row])


class ReceiptsMixin:
    def fetch_receipts(self):
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM Documents')
        rows = cursor.fetchall()
        conn.close()
        return rows
    def insert_receipt(self, number, date, filename, path, info):
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute('''
                INSERT INTO Documents (Number, Date, Filename, Path, Info)
                VALUES (?, ?, ?, ?, ?)
            ''', (number, date, filename, path, info))
            conn.commit()
        except sqlite3.IntegrityError as e:
            print("Error inserting receipt:", e)
            conn.rollback()
        finally:
            conn.close()
    def insert_receipt_entry(self, requested_number, date, filename, info):
        """Einen Beleg ohne Datei anlegen (Papierbeleg, Formular der Belege-Seite). Die Nummer kommt aus dem Kreis
        (``take_receipt_number``; gibt es für das Jahr des Belegs noch keinen, entsteht einer) und wird dabei verbraucht – beides
        in EINER Transaktion; ``requested_number`` ist eine eigene Nummer oder ``None``. Returns ``(ID, Nummer)``."""
        conn = self._get_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            number = self.take_receipt_number(conn, date, requested_number)
            cursor = conn.execute('INSERT INTO Documents (Number, Date, Filename, Path, Info) VALUES (?, ?, ?, ?, ?)',
                                  (number, date, filename, '', info))
            receipt_id = cursor.lastrowid
            conn.commit()
            return receipt_id, number
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
    def insert_receipt_with_file(self, date, original_name, info, content, requested_number=None):
        """Einen Beleg samt Datei anlegen: Nummer, Datei und Eintrag gehören zusammen.

        VOR der Transaktion: den Jahresordner ``<Datenordner>/Belege/<Jahr des Belegdatums>`` anlegen und prüfen (er darf kein Link
        sein, sonst ``UnsafeFolder``) und den Inhalt in eine Teildatei (``<32 Hex-Zeichen>.part``) in ihm schreiben – das Schreiben
        von bis zu 200 MB hält keine Schreibsperre. In EINER Transaktion (``BEGIN IMMEDIATE``): Nummer aus dem Kreis ziehen, den
        Namen ``<Nummer>_<Name>`` belegen (ohne Nummer nur der Name; nie wird eine vorhandene Datei überschrieben – ein belegter
        Name bekommt ``_2``, ``_3`` …), die Teildatei an seinen Platz setzen und den Eintrag schreiben, dessen ``Path`` relativ zum
        Datenordner des Benutzers steht (mit ``/``). Scheitert irgendein Schritt, auch das ``COMMIT``, ist der Zähler nicht
        verbraucht (und kein Kreis angelegt), es gibt keinen Eintrag, und weder die Datei noch die Teildatei bleibt liegen: Sie
        werden vor dem Zurückrollen entfernt, ein scheiterndes Zurückrollen verhindert das nicht und verdeckt die Ausnahme nicht.

        ``original_name`` ist der Name aus dem Upload (er wird für den Dateinamen bereinigt und, gekürzt, als ``Filename``
        gespeichert). Returns ``(ID, Nummer, relativer Pfad)``."""
        from server import receipt_files                    # ``server`` importiert diese Schicht: erst zur Laufzeit
        year = f'{self._year_of(date):04d}'                 # vier Ziffern, wie sie ``receipt_files._uploaded_shape`` verlangt
        folder = receipt_files.year_folder(year)
        part = receipt_files.write_part(folder, content)
        conn = target = None
        try:
            conn = self._get_connection()
            conn.execute('BEGIN IMMEDIATE')
            number = self.take_receipt_number(conn, date, requested_number)
            target, file_name = receipt_files.reserve_name(folder, receipt_files.stored_file_name(number, original_name))
            os.replace(part, target)                        # ersetzt nur die leere Datei, die ``reserve_name`` eben selbst angelegt hat
            part = None
            relative = '/'.join((receipt_files.BELEGE_DIR, year, file_name))
            cursor = conn.execute('INSERT INTO Documents (Number, Date, Filename, Path, Info) VALUES (?, ?, ?, ?, ?)',
                                  (number, date, receipt_files.display_name(original_name), relative, info))
            receipt_id = cursor.lastrowid
            conn.commit()
            return receipt_id, number, relative
        except BaseException:
            for leftover in (target, part):
                if leftover is not None:
                    receipt_files.remove_quietly(leftover)
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    traceback.print_exc()                   # die Dateien sind weg; die ursprüngliche Ausnahme geht weiter
            raise
        finally:
            if conn is not None:
                conn.close()
    def update_receipt(self, receipt_id, number, date, filename, info, loaded_state=None):
        """Nummer, Datum, Dateiname und Info eines Belegs ändern – in EINER Transaktion (``BEGIN IMMEDIATE``). Returns ein ``ReceiptUpdate``;
        gibt es den Beleg nicht, wird nichts geschrieben (``found`` ist ``False``). ``loaded_state``: der Änderungsstand, den die Maske beim Öffnen
        gezeigt hat (``receipt_state``); steht der Beleg inzwischen anders da, ist es :class:`RecordChanged`, und nichts ist geschrieben. ``None`` prüft nichts.

        * **Die Nummer ist von Hand geändert** (anders als gespeichert, ohne Leerraum am Rand verglichen): Sie wird so gespeichert, und die
          Zähler ziehen nach – die bisherige Nummer geht zurück (``release_receipt_number``: nur die zuletzt vergebene ihres Kreises, die
          sonst keiner trägt), die neue hebt den Zähler jedes Kreises, zu dessen Vorlage sie passt, nur nach oben. Es entsteht nie ein Kreis,
          und es wird nie umnummeriert, auch wenn das Datum das Jahr wechselt: Die Hand gewinnt.
        * **Die Nummer bleibt, das Datum wechselt in ein anderes Jahr** (beide ein ISO-Datum): Der Beleg bekommt die nächste Nummer des Kreises
          des neuen Jahres in SEINER Reihe (``take_receipt_number(like=…)``: derselbe Buchstabe und Zusatz; den Kreis legt sie bei Bedarf an,
          und er beginnt bei der größten schon vergebenen laufenden Nummer), und der Zähler seines bisherigen Kreises geht um eins zurück –
          aber nur, wenn seine Nummer die zuletzt vergebene dieses Kreises ist und kein anderer Beleg und keine Buchung sie trägt
          (``_receipt_renumbering``; sonst bleibt die Nummer, ``kept`` sagt, warum, und nichts anderes ändert sich). Liefert die Vorlage des
          Kreises im neuen Jahr keinen Zähler, bleibt alles, wie es war (``KEPT_NO_COUNTER``). Eine Datei, die der Upload abgelegt hat, zieht mit
          um (``receipt_files.move_for_number``): in den Ordner des Jahres des neuen Datums (wie beim Upload), unter dem Namen mit der neuen
          Nummer, nur wenn kein anderer Beleg auf sie zeigt. Ob sie umziehen darf (``movable_path``: liest alle Pfade der Belege), wird VOR der
          Schreibsperre geprüft; in der Transaktion zählt das nur, solange ihr Pfad unverändert ist. Lässt sie sich nicht verschieben, bleibt sie,
          wo sie ist (``moved`` ist ``False``), und der Beleg wird trotzdem umnummeriert. Scheitert danach etwas, auch das ``COMMIT``, liegt die
          Datei wieder am alten Platz, und nichts ist geändert.
        * **Sonst** werden nur Nummer, Datum, Dateiname und Info geschrieben; der Pfad bleibt, wie er ist."""
        from server import receipt_files                    # ``server`` importiert diese Schicht: erst zur Laufzeit
        typed = (number or '').strip()
        # Ob die Datei mit einer neuen Nummer umziehen darf, liest alle Pfade der Belege: vor der Schreibsperre, nur wenn eine neue Nummer in Frage
        # kommt (unveränderte Nummer, anderes Jahr) – in der Transaktion zählt es nur, solange der Pfad derselbe ist
        peek = self._get_connection()
        try:
            before = peek.execute('SELECT Number, Date, Path FROM Documents WHERE ID = ?', (receipt_id,)).fetchone()
        finally:
            peek.close()
        source = source_path = None
        if (before is not None and typed and typed == (before[0] or '').strip() and _year_changed(before[1], date)
                and str(before[2] or '').strip()):
            source_path, source = before[2], receipt_files.movable_path(self, before[2], receipt_id)
        conn = self._get_connection()
        moved = None
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT * FROM Documents WHERE ID = ?', (receipt_id,)).fetchone()
            if row is None:
                conn.rollback()
                return ReceiptUpdate(False, '', False, '', None, False, False)
            if loaded_state is not None and receipt_state(row) != loaded_state:
                raise RecordChanged()
            stored, stored_date, path = (row[1] or '').strip(), row[2], row[4]        # Documents: ID, Number, Date, Filename, Path, Info
            has_file = bool(str(path or '').strip())
            plan = kept = new_number = None
            if typed == stored and stored and _year_changed(stored_date, date):
                plan, kept = self._receipt_renumbering(conn, receipt_id, stored, date)
            if plan is not None:
                old, running = plan
                conn.execute('SAVEPOINT renumber_receipt')
                conn.execute('UPDATE NumberRanges SET CurrentNumber = CurrentNumber - 1 WHERE ID = ? AND CurrentNumber = ?',
                             (old.id, running))
                new_number = self.take_receipt_number(conn, date, like=old)
                if not new_number:                         # die Vorlage des Kreises im neuen Jahr liefert keinen Zähler: nichts davon gilt
                    conn.execute('ROLLBACK TO renumber_receipt')
                    kept = KEPT_NO_COUNTER
                conn.execute('RELEASE renumber_receipt')
            if new_number:
                if source is not None and path == source_path:
                    moved = receipt_files.move_for_number(source, stored, new_number, int(date[:4]))
                conn.execute('UPDATE Documents SET Number = ?, Date = ?, Filename = ?, Info = ?, Path = ? WHERE ID = ?',
                             (new_number, date, filename, info, moved.relative if moved is not None else path, receipt_id))
            else:
                conn.execute('UPDATE Documents SET Number = ?, Date = ?, Filename = ?, Info = ? WHERE ID = ?',
                             (number, date, filename, info, receipt_id))
                if typed != stored:                        # erst die bisherige Nummer zurückgeben (die Zeile trägt sie nicht mehr), dann die neue anrechnen
                    if stored:
                        self.release_receipt_number(conn, stored)
                    if typed:
                        self._lift_counters(conn, self._ranges_of(conn, 'receipt_company'), typed)
            conn.commit()
            if new_number:
                return ReceiptUpdate(True, new_number, True, stored, None, moved is not None, has_file)
            return ReceiptUpdate(True, number, False, stored, kept, False, has_file)
        except BaseException:
            if moved is not None:
                receipt_files.move_back(moved)              # erst die Datei zurücklegen, dann zurückrollen (wie beim Anlegen)
            try:
                conn.rollback()
            except Exception:
                traceback.print_exc()                       # die Datei liegt wieder da; die ursprüngliche Ausnahme geht weiter
            raise
        finally:
            conn.close()
    def get_receipt_by_number(self, number):
        """Get a single receipt by number"""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM Documents WHERE Number = ?', (number,))
        row = cursor.fetchone()
        conn.close()
        return row
    def get_receipt_by_id(self, receipt_id):
        """Genau EINEN Beleg über seine ID lesen (die Belegnummer ist nicht eindeutig); ``None``, wenn es ihn nicht gibt."""
        conn = self._get_connection()
        try:
            return conn.execute('SELECT * FROM Documents WHERE ID = ?', (receipt_id,)).fetchone()
        finally:
            conn.close()
    def search_receipts(self, text, date_prefix, limit):
        """Belege für die Suche an der Buchung – rein lesend: Rohzeilen ``(ID, Number, Date, Filename, Path, Info)``, jüngste
        zuerst, höchstens ``limit`` (begrenzt auf 1 bis ``SEARCH_LIMIT_MAX``).

        Gefunden wird, was ``text`` in Nummer, Dateiname oder Info enthält – ohne Rücksicht auf die Schreibweise, auch bei Umlauten
        und ß (``ub_fold`` + ``INSTR``: ``LIKE`` faltet in SQLite nur ASCII, und ``%`` und ``_`` sind hier gewöhnliche Zeichen) –,
        dazu die Belege, deren Datum mit ``date_prefix`` beginnt (``JJJJ``, ``JJJJ-MM``, ``JJJJ-MM-TT``; ``None``, wenn die Eingabe
        keines ist). Ohne ``text`` gibt es keine Bedingung: die jüngsten Belege."""
        needle = fold_text(text or '')
        select = 'SELECT ID, Number, Date, Filename, Path, Info FROM Documents'
        order = ' ORDER BY Date DESC, ID DESC LIMIT :n'
        if needle:
            sql = (select + ' WHERE INSTR(ub_fold(Number), :t) > 0 OR INSTR(ub_fold(Filename), :t) > 0'
                            ' OR INSTR(ub_fold(Info), :t) > 0'
                            ' OR (:d IS NOT NULL AND SUBSTR(Date, 1, LENGTH(:d)) = :d)' + order)
            params = {'t': needle, 'd': date_prefix, 'n': search_limit(limit)}
        else:
            sql, params = select + order, {'n': search_limit(limit)}
        conn = self._get_connection()
        try:
            add_fold_function(conn)
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()
    def stored_file_paths(self):
        """Alle gespeicherten Dateipfade, roh und rein lesend: die der Belege (``Documents.Path``) und die der Dokumente von Rechnungen und
        Angeboten (``Invoices.PDFPath``, ``XMLPath``) – ohne leere Werte, jeder Wert höchstens einmal. Wer prüft, ob eine Datei zu einem Beleg
        gehört (die Reste einer Wiederherstellung), löst sie selbst auf."""
        conn = self._get_connection()
        try:
            return [path for (path,) in conn.execute(f'{RECEIPT_PATHS} UNION {DOCUMENT_PATHS}')]
        finally:
            conn.close()
    def receipt_link_counts(self):
        """Je Beleg die Zahl seiner verknüpften Buchungen: ``{ID des Belegs: Zahl}`` – Belege ohne Verknüpfung fehlen."""
        conn = self._get_connection()
        try:
            return {document_id: count for document_id, count in conn.execute(
                'SELECT Document_ID, COUNT(*) FROM BookingDocuments GROUP BY Document_ID')}
        finally:
            conn.close()
    def delete_receipt(self, receipt_id):
        """Genau EINEN Beleg löschen (über seine ID – die Belegnummer ist nicht eindeutig, mehrere Belege können sie tragen).
        Nicht, solange Buchungen, Anlagen oder Fahrten auf ihn verweisen (``DeleteRefused`` mit Klartext, nichts gelöscht); die
        Belege mit derselben Nummer bleiben in jedem Fall. Prüfung und Löschen laufen in einer Transaktion.

        Die Lesung des Belegs (``DocumentReadings``, abgeleitete Daten) zählt nicht als Verweis: Sie geht mit dem Beleg, nach einer
        Ablehnung bleibt sie stehen.

        Trug der Beleg die zuletzt vergebene Nummer seines Kreises, geht der Zähler um eins zurück (``release_receipt_number``,
        in derselben Transaktion: abgelehnt oder gescheitert ändert sich auch der Zähler nicht).

        Returns den gespeicherten Pfad des gelöschten Belegs (``None``: es gab ihn nicht oder er hatte keinen) – die Datei
        räumt der Aufrufer weg (``server/receipt_files.remove_receipt_file``)."""
        conn = self._get_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            used = reference_texts(conn, [
                ('SELECT COUNT(DISTINCT Booking_ID) FROM BookingDocuments WHERE Document_ID = ?',
                 (receipt_id,), 'Buchung', 'Buchungen'),
                ('SELECT COUNT(*) FROM Assets WHERE Document_ID = ?', (receipt_id,), 'Anlage', 'Anlagen'),
                ('SELECT COUNT(*) FROM Trips WHERE DocumentID = ?', (receipt_id,), 'Fahrt', 'Fahrten'),
            ])
            if used:
                raise DeleteRefused('Der Beleg lässt sich nicht löschen, solange andere Daten auf ihn verweisen: '
                                    + ', '.join(used) + '.')
            row = conn.execute('SELECT Number, Path FROM Documents WHERE ID = ?', (receipt_id,)).fetchone()
            conn.execute('DELETE FROM DocumentReadings WHERE Document_ID = ?', (receipt_id,))
            conn.execute('DELETE FROM Documents WHERE ID = ?', (receipt_id,))
            if row is not None:
                self.release_receipt_number(conn, row[0])
            conn.commit()
            return row[1] if row is not None else None
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
