// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Liste der Angebote (pages_quote.PageQuote): PDF erzeugen und öffnen, löschen, filtern. Umwandeln: convertQuote in quote.js, das die Maske daneben mitbringt.

var QUOTES_DATA = JSON.parse(document.getElementById('quotes_data').textContent);

function handleQuotePDF(quoteId, pdfExists) {
    if (docOpenBlocked(quoteId, true)) return;
    function _do() {
        const viewer = window.open('about:blank', '_blank');  // im Klick-Kontext -> kein Popup-Blocker
        fetch('/quote/pdf_generate?id=' + quoteId, {method: 'POST'})
            .then(r => r.json())
            .then(d => {
                appMsg(d.success ? ('PDF erstellt: ' + d.filename + (d.warning ? ' (' + d.warning + ')' : '')) : ('Fehler: ' + (d.error || '?')), d.success ? (d.warning ? 'warn' : 'success') : 'error');
                if (d.success && viewer) viewer.location = '/quote/pdf_download?id=' + quoteId + '&inline=1';
                else if (viewer) viewer.close();
            })
            .catch(e => { if (viewer) viewer.close(); appMsg('Fehler: ' + e, 'error'); });
    }
    if (pdfExists) {
        appConfirm('PDF existiert bereits. Überschreiben und neu generieren?', _do);
    } else {
        _do();
    }
}
function deleteQuote(quoteId) {
    appConfirmPost('/quote/delete?id=' + quoteId, QUOTES_DATA.deleteQuestion);
}
function applyQuoteFilters() {
    const status = document.getElementById('statusFilter').value;
    const search = document.getElementById('searchQuery').value;
    const p = new URLSearchParams();
    if (status && status !== 'all') p.append('status', status);
    if (search) p.append('search', search);
    window.location.href = '/quote' + (p.toString() ? '?' + p.toString() : '');
}
