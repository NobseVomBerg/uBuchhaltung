// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Liste der Rechnungen (pages_invoice.PageInvoice): herunterladen, einen Entwurf löschen, filtern.

var INVOICES_DATA = JSON.parse(document.getElementById('invoices_data').textContent);

// Vorhandene Dokumente herunterladen – hier wird nichts neu erzeugt. Erzeugt wird im Formular bzw. automatisch beim Versenden.
function downloadInvoiceDocs(invoiceId, hasPdf, hasXml) {
    if (docOpenBlocked(invoiceId, true)) return;
    if (!hasPdf && !hasXml) {
        appMsg('Kein PDF vorhanden - bitte in der Rechnung erzeugen.', 'error');
        return;
    }
    if (hasPdf) appDownload('/invoice/pdf_download?id=' + invoiceId);
    if (hasXml) appDownload('/invoice/xml_download?id=' + invoiceId);
}

// Löschen gibt es nur für Entwürfe (POST, nach Rückfrage); war die Rechnung schon einmal versendet,
// sagt die Rückfrage, was bleibt
function deleteInvoiceDraft(invoiceId, sentBefore) {
    appConfirmPost('/invoice/delete?id=' + invoiceId,
                   sentBefore ? INVOICES_DATA.deleteSentQuestion : INVOICES_DATA.deleteQuestion);
}

function applyInvoiceFilters() {
    const dateFrom = document.getElementById('dateFrom').value;
    const dateTo = document.getElementById('dateTo').value;
    const status = document.getElementById('statusFilter').value;
    const search = document.getElementById('searchQuery').value;

    // Build query string
    const params = new URLSearchParams();
    if (dateFrom) params.append('date_from', dateFrom);
    if (dateTo) params.append('date_to', dateTo);
    if (status && status !== 'all') params.append('status', status);
    if (search) params.append('search', search);

    // Preserve currently selected invoice in grid view
    const currentId = new URLSearchParams(window.location.search).get('id');
    if (currentId) params.append('id', currentId);
    // Reload page with filters
    window.location.href = '/invoice' + (params.toString() ? '?' + params.toString() : '');
}
