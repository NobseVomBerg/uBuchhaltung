# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Bestand leeren – die Datenbank des angemeldeten Benutzers vor einem Neuaufbau (typisch: erneuter Import der WISO-Datenbank).

Gedacht für die Anfangszeit, in der man mit Importen und Sicherungen probiert: **Alles geht, nur die Einrichtung bleibt.**
Nur die Datenbank, ohne HTTP und ohne Dateien: Sperre, Sicherung, Dateien und Meldungen hält ``server/stock_reset.py``.

* **Geleert:** alle Zeilen in ``Bookings`` (Buchungssätze, Bank- und Kassenbewegungen, auch von Hand erfasste) samt
  ``BankTransactionDetails``, ``BookingExports``, ``BookingSources``, ``BookingTaxDates``, ``YearEndBookings``, ``BookingDocuments``; alle Zahlungszuordnungen; Anlagen samt AfA-Plan; alle
  Rechnungen und Angebote samt Positionen, Protokoll (``InvoiceCorrections``) und Fassungen (``InvoiceDocumentVersions``) – auch
  versendete und gesperrte; alle Belege samt Lesungen; Arbeitszeiten; Fahrten; alle Kontakte außer der eigenen Firma bzw. Person
  (``ContactType = 'own'``) samt ihren Adressen, Details, Typen und Rollen.
* **Zurückgesetzt:** die Zähler aller Nummernkreise auf 0 (Entscheidung des Owners: Das Leeren ist ein Werkzeug der Anfangszeit,
  der Rückweg ist die Sicherung – auch die Nummer einer gelöschten, schon versendeten Rechnung wird danach wieder vergeben).
  Format, Buchstabe und Präfix bleiben.
* **Bleibt:** die eigene Firma (samt DATEV-Nummern und Logo), Zahlungskonten, Kontenrahmen (mit eigenen Anpassungen; vom Import
  angelegte Konten legt der Re-Import per ``INSERT OR IGNORE`` ohnehin an), Kategorien, Artikel, Anlagenkategorien,
  Steuerschlüssel, Steuersätze, Einstellungen. IDs zählen weiter (``sqlite_sequence`` bleibt): Eine neue Rechnung bekommt nie die
  ID einer gelöschten, und ihr Ordner ``Fassungen/<ID>`` gehört nie einer neuen.

Danach ist ``Bookings`` leer, und der Import aus der WISO-Datenbank läuft ohne die Rückfrage für einen vorhandenen Bestand
(``wiso_import_stock``). Alles läuft in EINER Transaktion (``BEGIN IMMEDIATE``, Fremdschlüssel an); zeigt danach ein Verweis ins
Leere, der es vorher nicht tat, wird zurückgerollt. Die Schreibbefehle gehen erst nach dem Commit ins Replay-Log. :data:`TABLES`
ordnet jede Tabelle der Datenbank zu (``tests/test_stock_reset.py`` prüft, dass keine fehlt – eine neue Tabelle muss hier
eingeordnet werden).
"""
import collections

#: Jede Tabelle der Datenbank und was das Leeren mit ihr tut: ``empty`` (alle Zeilen), ``own`` (nur die eigene Firma bzw. Person
#: bleibt), ``counters`` (nur die Zähler auf 0), ``keep`` (unberührt)
TABLES = {
    'Bookings': 'empty',
    'BankTransactionDetails': 'empty',
    'BookingExports': 'empty',
    'BookingSources': 'empty',
    'BookingTaxDates': 'empty',
    'YearEndBookings': 'empty',
    'BookingDocuments': 'empty',
    'InvoicePayments': 'empty',
    'Assets': 'empty',
    'AssetDepreciations': 'empty',
    'Invoices': 'empty',
    'InvoiceItems': 'empty',
    'InvoiceCorrections': 'empty',
    'InvoiceDocumentVersions': 'empty',
    'Documents': 'empty',
    'DocumentReadings': 'empty',
    'WorkTimes': 'empty',
    'Trips': 'empty',
    'Contacts': 'own',
    'ContactAddresses': 'own',
    'PersonDetails': 'own',
    'CompanyDetails': 'own',
    'ContactTypeLinks': 'own',
    'PersonRoles': 'own',
    'NumberRanges': 'counters',
    'ChartOfAccounts': 'keep',
    'Categories': 'keep',
    'Accounts': 'keep',
    'Articles': 'keep',
    'AssetCategories': 'keep',
    'TaxKeys': 'keep',
    'TaxRates': 'keep',
    'Settings': 'keep',
}

#: Die Zähler des Leerens (Vorschau und Ergebnis) in der Reihenfolge der Meldung
COUNT_KEYS = ('entries', 'bank', 'assets', 'invoices', 'quotes', 'receipts', 'contacts', 'worktimes', 'trips')

_COUNT_SQL = {
    'entries': "SELECT COUNT(*) FROM Bookings WHERE COALESCE(BookingType, 'entry') <> 'bank'",
    'bank': "SELECT COUNT(*) FROM Bookings WHERE BookingType = 'bank'",
    'assets': 'SELECT COUNT(*) FROM Assets',
    'invoices': "SELECT COUNT(*) FROM Invoices WHERE DocumentType <> 'quote'",
    'quotes': "SELECT COUNT(*) FROM Invoices WHERE DocumentType = 'quote'",
    'receipts': 'SELECT COUNT(*) FROM Documents',
    'contacts': "SELECT COUNT(*) FROM Contacts WHERE ContactType <> 'own'",
    'worktimes': 'SELECT COUNT(*) FROM WorkTimes',
    'trips': 'SELECT COUNT(*) FROM Trips',
}

#: Die Befehle des Leerens in der Reihenfolge der Fremdschlüssel (``BankTransactionDetails``, ``BookingExports``, ``BookingSources``, ``BookingTaxDates``, ``YearEndBookings``, Positionen und die
#: Untertabellen der Kontakte gehen zusätzlich per Kaskade; ein Selbstverweis – ``ParentBooking_ID``, ``Assets.Parent_ID`` – gilt erst
#: am Ende der Anweisung)
_STATEMENTS = (
    'DELETE FROM InvoicePayments',
    'DELETE FROM AssetDepreciations',
    'DELETE FROM Assets',
    'DELETE FROM BookingDocuments',
    'DELETE FROM Bookings',
    'DELETE FROM Trips',
    'DELETE FROM WorkTimes',
    'DELETE FROM DocumentReadings',
    'DELETE FROM Documents',
    'DELETE FROM InvoiceItems',
    'DELETE FROM InvoiceCorrections',
    'DELETE FROM InvoiceDocumentVersions',
    'UPDATE Invoices SET SourceQuoteId = NULL WHERE SourceQuoteId IS NOT NULL',
    'DELETE FROM Invoices',
    # Eine Person, die bleibt (die eigene – oder eine verwaiste Zeile aus Handarbeit), verliert nur die Zuordnung zu einer Firma,
    # die geht; die Personen, die gehen, nehmen ihre Zeile per Kaskade mit
    "UPDATE PersonDetails SET CompanyContactID = NULL WHERE CompanyContactID IS NOT NULL "
    "AND ContactID NOT IN (SELECT ID FROM Contacts WHERE ContactType <> 'own') "
    "AND CompanyContactID IN (SELECT ID FROM Contacts WHERE ContactType <> 'own')",
    "DELETE FROM Contacts WHERE ContactType <> 'own'",
)
_COUNTERS_SQL = 'UPDATE NumberRanges SET CurrentNumber = 0 WHERE COALESCE(CurrentNumber, 0) <> 0'

_LOG = 'Bestand leeren'

ResetResult = collections.namedtuple('ResetResult', 'counts documents receipt_paths')
ResetResult.__doc__ = """Ergebnis von :meth:`StockResetMixin.reset_stock`.

``counts``: was gelöscht wurde (:data:`COUNT_KEYS`) und ``counters`` (zurückgesetzte Nummernkreise). ``documents``: die gelöschten
Rechnungen und Angebote als Zeilen ``SELECT * FROM Invoices`` – für die Dateien (``export.invoice_files.stored_invoice_path``).
``receipt_paths``: die gespeicherten Pfade der gelöschten Belege."""


class ResetRefused(RuntimeError):
    """Das Leeren ist abgebrochen, nichts ist geändert. Die Meldung ist Klartext für den Nutzer."""


FOREIGN_KEYS_BROKEN = ('Das Leeren wurde abgebrochen, weil danach Verweise ins Leere gezeigt hätten – es wurde nichts '
                       'geändert. Einzelheiten stehen im Server-Log.')


class StockResetMixin:
    """Bestand leeren: Vorschau (Zähler) und Leeren in EINER Transaktion."""

    def reset_stock_preview(self) -> dict:
        """Was das Leeren träfe – rein lesend, für den Kasten auf der Seite *Daten* (Schlüssel :data:`COUNT_KEYS`)."""
        conn = self._get_connection()
        try:
            return {key: conn.execute(_COUNT_SQL[key]).fetchone()[0] for key in COUNT_KEYS}
        finally:
            conn.close()

    def reset_stock(self) -> ResetResult:
        """Den Bestand leeren (siehe Modul). EINE Transaktion; scheitert ein Schritt oder zeigt danach ein Fremdschlüssel ins Leere,
        der es vorher nicht tat, ist nichts geändert (``ResetRefused`` bzw. die Ausnahme der Datenbank). Ein schon vorher kaputter
        Verweis (von Hand geschrieben) hält das Leeren nicht auf. Das Replay-Log bekommt die Befehle erst nach dem Commit.

        Dateien fasst die Methode nicht an: Sie liefert die gelöschten Rechnungen/Angebote und die Pfade der gelöschten Belege
        (:class:`ResetResult`), aufräumen tut der Aufrufer nach dem Commit."""
        with self.transaction() as tx:
            conn = tx.conn
            conn.execute('BEGIN IMMEDIATE')
            # Was schon vorher ins Leere zeigte (von Hand geschrieben), hält das Leeren nicht auf – nur, was es selbst verursachte
            dangling_before = set(conn.execute('PRAGMA foreign_key_check').fetchall())
            counts = {key: conn.execute(_COUNT_SQL[key]).fetchone()[0] for key in COUNT_KEYS}
            documents = conn.execute('SELECT * FROM Invoices ORDER BY ID').fetchall()
            receipt_paths = [row[0] for row in conn.execute(
                "SELECT Path FROM Documents WHERE COALESCE(Path, '') <> '' ORDER BY ID")]
            for sql in _STATEMENTS:
                conn.execute(sql)
                tx.log.append((sql, (), _LOG))
            counts['counters'] = conn.execute(_COUNTERS_SQL).rowcount
            tx.log.append((_COUNTERS_SQL, (), _LOG))
            broken = sorted(set(conn.execute('PRAGMA foreign_key_check').fetchall()) - dangling_before, key=repr)
            if broken:
                print(f'Bestand leeren abgebrochen: Fremdschlüssel zeigen ins Leere: {broken[:20]!r}')
                raise ResetRefused(FOREIGN_KEYS_BROKEN)
        return ResetResult(counts, documents, receipt_paths)
