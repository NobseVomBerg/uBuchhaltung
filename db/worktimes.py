# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: worktimes."""
import sqlite3
from .core import refuse_older, row_state


class WorkTimesMixin:
    def fetch_worktimes(self, person_id, date_from=None, date_to=None):
        """Arbeitszeiten einer Person, optional auf Zeitraum [from, to] begrenzt.

        Sortiert nach Datum, dann Startzeit. Liefert sqlite3.Row-Liste.
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        sql = 'SELECT * FROM WorkTimes WHERE PersonID = ?'
        params = [person_id]
        if date_from and date_to:
            sql += ' AND Date >= ? AND Date <= ?'
            params.extend([date_from, date_to])
        sql += ' ORDER BY Date, StartTime'
        cursor.execute(sql, params)
        rows = cursor.fetchall()
        conn.close()
        return rows
    def fetch_worktime_persons(self):
        """Die Kontakt-IDs aller, die Arbeitszeiten haben."""
        return self._worktime_contacts('SELECT DISTINCT PersonID FROM WorkTimes')
    def fetch_worktime_customers(self, person_id):
        """Die Kontakt-IDs der Kunden an den Einträgen einer Person."""
        return self._worktime_contacts('SELECT DISTINCT CustomerID FROM WorkTimes WHERE PersonID = ? AND CustomerID IS NOT NULL', (person_id,))
    def _worktime_contacts(self, statement, values=()):
        conn = self._get_connection()
        try:
            return {row[0] for row in conn.execute(statement, values)}
        finally:
            conn.close()
    def get_worktime_by_id(self, worktime_id):
        """Einzelnen Arbeitszeit-Eintrag holen (oder None)."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM WorkTimes WHERE ID = ?', (worktime_id,))
        row = cursor.fetchone()
        conn.close()
        return row
    def get_last_worktime_for_person(self, person_id):
        """Neuester Arbeitszeit-Eintrag der Person (Vorlage für neue Einträge)."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM WorkTimes
            WHERE PersonID = ? AND Kind = 'work'
            ORDER BY Date DESC, ID DESC
            LIMIT 1
        ''', (person_id,))
        row = cursor.fetchone()
        conn.close()
        return row
    def insert_worktime(self, person_id, date, kind='work', customer_id=None,
                        start_time='', end_time='', pause_minutes=0,
                        location_mode='customer', location_city='', note='', pause_text=''):
        """Neuen Arbeitszeit-Eintrag anlegen. Liefert die neue ID (oder None)."""
        conn = self._get_connection()
        cursor = conn.cursor()
        new_id = None
        try:
            cursor.execute('''
                INSERT INTO WorkTimes
                    (PersonID, Date, Kind, CustomerID, StartTime, EndTime,
                     PauseMinutes, LocationMode, LocationCity, Note, PauseText)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (person_id, date, kind, customer_id, start_time, end_time,
                  pause_minutes, location_mode, location_city, note, pause_text))
            conn.commit()
            new_id = cursor.lastrowid
        except sqlite3.IntegrityError as e:
            print("Error inserting worktime:", e)
            conn.rollback()
        finally:
            conn.close()
        return new_id
    def save_worktime(self, fields, conflicts, person_id=None, worktime_id=None, loaded_state=None):
        """Einen Arbeitszeit-Eintrag anlegen (``person_id``) oder ändern (``worktime_id``) – Prüfung und Schreiben in EINER
        Transaktion (``BEGIN IMMEDIATE``): Zwei gleichzeitige Anfragen (Doppeltipp auf „Speichern“) legen nie zwei Einträge an,
        die nach der Regel des Aufrufers kollidieren. Was diese Regel nicht prüft (Einträge ohne Uhrzeiten), hält auch die
        Transaktion nicht auf.

        ``fields`` sind die Spalten wie bei ``insert_worktime`` (``date``, ``kind``, ``customer_id``, ``start_time``, ``end_time``,
        ``pause_minutes``, ``location_mode``, ``location_city``, ``note``, ``pause_text``) – fertig aufgelöst, hier wird nichts
        nachgeschlagen. ``conflicts(rows)`` bekommt die ÜBRIGEN Einträge der Person am Tag ``fields['date']`` (ohne den, der
        geändert wird), gelesen im selben Stand, und sagt, ob der neue Stand mit einem von ihnen kollidiert; die Regel dafür
        kennt der Aufrufer. Beim Ändern zählt die Person des Eintrags selbst (``PersonID`` bleibt unverändert), nie eine aus
        dem Formular. ``loaded_state``: der Änderungsstand, den die Maske zeigt (``row_state`` der Zeile, ``refuse_older``).

        Returns ``(Ergebnis, ID)``: ``'saved'`` mit der ID des Eintrags; sonst ist nichts geschrieben und die ID ``None``:
        ``'overlap'`` (``conflicts`` sagt ja), ``'missing'`` (der Eintrag, der geändert werden soll, existiert nicht) oder
        ``'failed'`` (die Datenbank lehnt den Satz ab, etwa weil es die Person nicht gibt). Ein Schlüssel in ``fields``, den
        die Tabelle nicht kennt, ist ein Fehler des Aufrufers (``ValueError``) – er fiele sonst still auf den Standardwert."""
        unknown = set(fields) - {'date', 'kind', 'customer_id', 'start_time', 'end_time', 'pause_minutes', 'location_mode',
                                 'location_city', 'note', 'pause_text'}
        if unknown:
            raise ValueError('Unbekannte Felder: ' + ', '.join(sorted(unknown)))
        values = (fields['date'], fields.get('kind', 'work'), fields.get('customer_id'), fields.get('start_time', ''),
                  fields.get('end_time', ''), fields.get('pause_minutes', 0), fields.get('location_mode', 'customer'),
                  fields.get('location_city', ''), fields.get('note', ''), fields.get('pause_text', ''))
        conn = self._get_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            if worktime_id is not None:
                row = conn.execute('SELECT * FROM WorkTimes WHERE ID = ?', (worktime_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return 'missing', None
                refuse_older(row_state([row]), loaded_state)
                person_id = row[1]
            others = conn.execute('SELECT * FROM WorkTimes WHERE PersonID = ? AND Date = ? AND ID IS NOT ? ORDER BY StartTime',
                                  (person_id, fields['date'], worktime_id)).fetchall()
            if conflicts(others):
                conn.rollback()
                return 'overlap', None
            try:
                if worktime_id is None:
                    saved_id = conn.execute('''
                        INSERT INTO WorkTimes
                            (PersonID, Date, Kind, CustomerID, StartTime, EndTime,
                             PauseMinutes, LocationMode, LocationCity, Note, PauseText)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (person_id,) + values).lastrowid
                else:
                    conn.execute('''
                        UPDATE WorkTimes
                        SET Date = ?, Kind = ?, CustomerID = ?, StartTime = ?, EndTime = ?,
                            PauseMinutes = ?, LocationMode = ?, LocationCity = ?, Note = ?, PauseText = ?
                        WHERE ID = ?
                    ''', values + (worktime_id,))
                    saved_id = worktime_id
            except sqlite3.IntegrityError as e:
                print("Error saving worktime:", e)                # der volle Fehler nur ins Server-Log
                conn.rollback()
                return 'failed', None
            conn.commit()
            return 'saved', saved_id
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
    def delete_worktime(self, worktime_id):
        """Arbeitszeit-Eintrag per ID löschen."""
        conn = self._get_connection()
        try:
            conn.execute('DELETE FROM WorkTimes WHERE ID = ?', (worktime_id,))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
