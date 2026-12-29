// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Zahlungen einer Rechnung zuordnen und lösen (pages_invoice): Eingänge auf der Rechnung, Erstattungen auf der Stornorechnung, Auszahlungen auf einer Rechnung mit negativem Betrag –
// alle über POST /invoice/link-payment und /invoice/delete-payment. PAYMENTS_DATA: die Rechnung, die Rückfrage beim Entfernen, die Sätze, wenn es scheitert, und skontoRows.

var PAYMENTS_DATA = JSON.parse(document.getElementById('payments_data').textContent);

// Das gewählte Erlöskonto ('' = es gibt kein Feld: die Kontierung ergibt sich aus der Rechnung bzw. aus ihren Zahlungen; null = Feld ohne Wahl, der Nutzer wurde
// darauf hingewiesen)
function revenueCoaChoice() {
    const field = document.getElementById('revenueCoa');
    if (!field) return '';
    if (!field.value) {
        showMessage('Bitte ein Erlöskonto wählen.', 'error');
        return null;
    }
    return field.value;
}
function bookPayment(link) {
    const coa = revenueCoaChoice();
    if (coa === null) return false;
    link.href = '/transactions?from_invoice=' + PAYMENTS_DATA.invoiceId
        + (coa ? '&revenue_coa_id=' + encodeURIComponent(coa) : '');
    return true;
}
// Eine Bankbewegung dieser Rechnung zuordnen: ein Eingang als Zahlung, ein Ausgang als Erstattung oder Auszahlung
function linkPayment(bookingId, button) {
    const amount = parseFloat(document.getElementById('payAmount_' + bookingId).value);
    if (!amount || amount <= 0) {
        showMessage('Betrag muss größer 0 sein.', 'error');
        return;
    }
    const coa = revenueCoaChoice();
    if (coa === null) return;
    const payload = {invoice_id: PAYMENTS_DATA.invoiceId, transaction_id: bookingId,
                     amount_paid: amount};
    if (coa) payload.revenue_coa_id = parseInt(coa, 10);
    const skontoBox = document.getElementById('paySkonto_' + bookingId);
    if (skontoBox && skontoBox.checked) payload.skonto = true;   // nur mit dem Haken, nie von sich aus
    button.disabled = true;   // ein Doppelklick ordnet nicht doppelt zu
    fetch('/invoice/link-payment', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload)
    })
    .then(r => r.json())
    .then(data => {
        if (data.success) { location.reload(); }
        else {
            button.disabled = false;
            showMessage('Fehler: ' + (data.error || 'Unbekannt'), 'error');
        }
    })
    .catch(error => {
        button.disabled = false;
        showMessage('Fehler: ' + appErrorText(error, PAYMENTS_DATA.linkFailed), 'error');
    });
}
function deletePayment(paymentId) {
    showConfirm(PAYMENTS_DATA.question, function() {
        fetch('/invoice/delete-payment', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({payment_id: paymentId})
        })
        .then(r => r.json())
        .then(data => {
            if (data.success) { location.reload(); }
            else { showMessage('Fehler: ' + (data.error || 'Unbekannt'), 'error'); }
        })
        .catch(error => { showMessage('Fehler: ' + appErrorText(error, PAYMENTS_DATA.removeFailed), 'error'); });
    });
}

// ── Skonto ──
// Je Kandidat der Zeile „Vorhandene Buchung verknüpfen“ ein Häkchen (paySkonto_<ID der Bewegung>, nach skonto.js). Die Werte stehen als data-Attribute: am Absatz mit der Frist
// (paySkontoInfo: data-open der offene Betrag, data-limit das Skonto, Euro im Punkt-Format) und an der Zeile des Häkchens (data-free: der freie Rest der Bewegung – der Betrag der Zahlung
// ist höchstens er, wie beim Zuordnen). skontoRows: die IDs der Bewegungen; ohne Skonto fehlt es.
function skoInvoiceRow(id) {
  var info = document.getElementById('paySkontoInfo'), row = document.getElementById('paySkontoRow_' + id);
  var box = document.getElementById('paySkonto_' + id), input = document.getElementById('payAmount_' + id);
  var label = document.getElementById('paySkontoRest_' + id);
  if (!info || !row || !box || !input || !label) { return; }
  var paid = Math.min(skoCents(input.value), skoCents(row.getAttribute('data-free')));
  skoShow(row, box, label, skoRest(skoCents(info.getAttribute('data-open')), skoCents(info.getAttribute('data-limit')), paid));
}
function skoInvoiceInit() {
  for (var i = 0; i < PAYMENTS_DATA.skontoRows.length; i++) { skoInvoiceRow(PAYMENTS_DATA.skontoRows[i]); }
}
if (PAYMENTS_DATA.skontoRows) skoInvoiceInit();
