// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die SQL-Konsole der About-Seite (pages._about_sql_console): Befehle an POST /execute_sql, dazu die Vorlage „Zeitbereich löschen“.

function buildRangeDeleteSql() {
    const from = document.getElementById('range_del_from').value;
    const to   = document.getElementById('range_del_to').value;
    if (!from || !to) { sqlStatus([['errorColor', 'Bitte Von- und Bis-Datum angeben.']]); return; }
    if (from > to)    { sqlStatus([['errorColor', 'Von-Datum liegt nach dem Bis-Datum.']]); return; }
    const b = "SELECT ID FROM Bookings  WHERE DateBooking BETWEEN '" + from + "' AND '" + to + "'";
    const d = "SELECT ID FROM Documents WHERE Date        BETWEEN '" + from + "' AND '" + to + "'";
    const i = "SELECT ID FROM Invoices  WHERE InvoiceDate BETWEEN '" + from + "' AND '" + to + "'";
    const sql =
        "-- Zeitbereich löschen: " + from + " bis " + to + "\n" +
        "-- Reihenfolge beachtet Fremdschlüssel. Dateien im Dateisystem bleiben erhalten.\n" +
        "DELETE FROM InvoicePayments WHERE InvoiceID IN (" + i + ") OR BookingID IN (" + b + ");\n" +
        "DELETE FROM InvoiceItems WHERE InvoiceId IN (" + i + ");\n" +
        "DELETE FROM InvoiceCorrections WHERE InvoiceID IN (" + i + ");\n" +
        "DELETE FROM InvoiceDocumentVersions WHERE InvoiceID IN (" + i + ");\n" +
        "UPDATE Invoices SET SourceQuoteId = NULL WHERE SourceQuoteId IN (" + i + ");\n" +
        "UPDATE Invoices SET CancelsInvoiceId = NULL WHERE CancelsInvoiceId IN (" + i + ");\n" +
        "UPDATE Invoices SET ReplacesInvoiceId = NULL WHERE ReplacesInvoiceId IN (" + i + ");\n" +
        "DELETE FROM Invoices WHERE InvoiceDate BETWEEN '" + from + "' AND '" + to + "';  -- Rechnungen UND Angebote\n" +
        "DELETE FROM BookingDocuments WHERE Booking_ID IN (" + b + ") OR Document_ID IN (" + d + ");\n" +
        "UPDATE Assets SET Booking_ID = NULL WHERE Booking_ID IN (" + b + ");\n" +
        "UPDATE Assets SET Document_ID = NULL WHERE Document_ID IN (" + d + ");\n" +
        "UPDATE AssetDepreciations SET Booking_ID = NULL, Status = 'planned', BookedAt = NULL WHERE Booking_ID IN (" + b + ");\n" +
        "UPDATE Trips SET DocumentID = NULL WHERE DocumentID IN (" + d + ");\n" +
        "DELETE FROM DocumentReadings WHERE Document_ID IN (" + d + ");\n" +
        "-- Sätze außerhalb des Zeitraums unter einer Bankbewegung des Zeitraums bleiben erhalten (abgehängt, wie im Buchungssatz-Editor).\n" +
        "UPDATE Bookings SET ParentBooking_ID = NULL, Status = CASE WHEN Status = 'resolved' THEN NULL ELSE Status END WHERE ParentBooking_ID IN (" + b + ") AND DateBooking NOT BETWEEN '" + from + "' AND '" + to + "';\n" +
        "DELETE FROM Bookings WHERE DateBooking BETWEEN '" + from + "' AND '" + to + "';\n" +
        "DELETE FROM Documents WHERE Date BETWEEN '" + from + "' AND '" + to + "';";
    document.getElementById('sql_input').value = sql;
    sqlStatus([['', 'Lösch-Skript eingefügt — bitte prüfen, „Schreiben erlauben“ ankreuzen und „SQL ausführen“ klicken.']]);
}

// Meldungen nur über textContent: Fehlertexte kommen aus der Datenbank bzw. dem Server
function sqlStatus(parts) {
    const status = document.getElementById('sql_status');
    status.textContent = '';
    parts.forEach(function(part) {
        const span = document.createElement('span');
        if (part[0]) span.className = part[0];
        span.textContent = part[1];
        status.appendChild(span);
        status.appendChild(document.createTextNode(' '));
    });
}
async function sendSql(input, write) {
    const output = document.getElementById('sql_output');
    sqlStatus([['', '⏳ Wird ausgeführt...']]);
    try {
        const resp = await fetch('/execute_sql', {
            method: 'POST',
            headers: {'Content-Type': 'application/x-www-form-urlencoded'},
            body: 'sql_commands=' + encodeURIComponent(input) + (write ? '&write=1' : '')
        });
        const data = await resp.json();
        const parts = [];
        if (data.success_count > 0) parts.push(['successColor', data.success_count + ' von ' + data.total + ' Befehlen erfolgreich.']);
        if (data.errors && data.errors.length) parts.push(['errorColor', data.errors.join('; ')]);
        if (data.warnings && data.warnings.length) parts.push(['warnColor', data.warnings.join('; ')]);
        sqlStatus(parts);
        if (data.output) {
            output.style.display = 'block';
            output.value = data.output;
        } else {
            output.style.display = 'none';
            output.value = '';
        }
    } catch(e) {
        sqlStatus([['errorColor', 'Fehler: ' + e.message]]);
    } finally {
        if (write) document.getElementById('sql_write').checked = false;
    }
}
function executeSql() {
    const input = document.getElementById('sql_input').value;
    if (!input.trim()) { sqlStatus([['errorColor', 'Keine SQL-Befehle eingegeben.']]); return; }
    if (!document.getElementById('sql_write').checked) return sendSql(input, false);
    appConfirm('Die Befehle können Daten ändern oder löschen. Vorher eine Datensicherung anlegen. Ausführen?',
               function() { return sendSql(input, true); });
}
