// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Der Abschnitt „Belege“ der Buchungsmaske (pages_transactions._receipt_links_block), nach links.js. Werte aus der Datenbank nur über textContent/createElement, nie als Markup.
// txTakeNumber setzt die Nummer des Belegs in das Feld Beleg-Nr. der Maske – aber nur in ein leeres. Eine Antwort gehört zur geöffneten Buchung: Die Maske wird beim Öffnen einer
// anderen (oder neuen) Buchung ausgetauscht, #txReceipts trägt data-booking; txStill(<ID beim Aufruf>) fragt, ob die Maske noch dieselbe ist – sonst fasst die Antwort weder die
// Liste noch das Feld Beleg-Nr. noch die Meldung an.
// TX_PROPOSE (null oder die festen Texte des Knopfs) gibt es nur in der Maske einer Bankbewegung: Dort steht an jedem Beleg der Art receipt der Knopf „Als Buchungssatz“. txPropose
// fragt /transactions/receipt-proposal und trägt die Antwort in eine NEUE Zeile des leeren Editors ein (suggestAppendRow in suggest.js) – nie in einen Editor mit Zeilen (vor der
// Anfrage und nach der Antwort geprüft), nie als Speichern; Text und Beleg-Nr. der Zeile sind, was gerade oben in der Maske steht (splitTop, splitNumbers).
// Der Stift einer anderen Buchung spielt das Skript im selben Fenster neu ein: oben nur var und function, alles andere ließe sich dort nicht zweimal anlegen.

var TX_LINK_DATA = JSON.parse(document.getElementById('booking_receipts_data').textContent);
var TX_LINK_BOOKING_ID = TX_LINK_DATA.id, TX_RECEIPTS = TX_LINK_DATA.receipts, TX_PROPOSE = TX_LINK_DATA.propose;

function txReceiptIds() { return TX_RECEIPTS.map(function (d) { return d.id; }); }
function txStill(bookingId) {
    var box = document.getElementById('txReceipts');
    return !!box && box.dataset.booking === String(bookingId);
}
function txReceiptsRender(docs) {
    TX_RECEIPTS = docs;
    linkTable(document.getElementById('txReceipts'), ['Nr.', 'Datum', 'Dateiname', 'Verknüpfung', ''],
        docs.map(function (d) {
            var actions = linkFileActions(d);
            actions.push(linkAnchor('Beleg', '/receipts/edit?id=' + encodeURIComponent(String(d.id)), true));
            if (TX_PROPOSE && d.relation === 'receipt') {
                var b = linkButton(TX_PROPOSE.button, 'bg-blue', function () { txPropose(d.id); });
                b.title = TX_PROPOSE.title;
                actions.push(b);
            }
            actions.push(linkButton('Lösen', 'bg-gray', function () { txDetach(d.id); }));
            return linkRow([d.number, d.date, d.filename, d.relationLabel, linkActions(actions)]);
        }), 'Keine verknüpften Belege.');
}
function txReceiptKey(event) {
    if (event.key === 'Enter') { event.preventDefault(); txReceiptSearch(); }
}
function txReceiptSearch() {
    var bookingId = TX_LINK_BOOKING_ID;
    linkSearch('/receipts/search', document.getElementById('txReceiptQuery').value,
        document.getElementById('txReceiptResults'), ['Nr.', 'Datum', 'Dateiname', 'Info', ''],
        function (d) {
            return linkRow([d.number, d.date, d.filename, d.info, txReceiptIds().indexOf(d.id) >= 0
                ? linkEl('span', 'zugeordnet', 'muted') : linkButton('Zuordnen', 'bg-green', function () { txAttach(d.id); })]);
        }, function () { return txStill(bookingId); });
}
function txTakeNumber(number) {
    /* Die Buchung trägt jetzt die Nummer des Belegs: Das leere Feld der Maske zieht mit – sonst leerte das nächste Speichern
       sie wieder. Ein eingetipptes, noch nicht gespeichertes Feld bleibt, wie es ist. */
    var form = document.querySelector('form[action="/transactions/add"]');
    var field = form ? form.elements['document_nr'] : null;
    if (field && !field.value.trim()) field.value = number;
    if (typeof splitNumbers === 'function') splitNumbers();                /* neue Zeilen des Editors tragen sie mit */
}
function txKeepState(data) {
    /* Das Zuordnen kann die Buchung ändern (Beleg-Nr.): Der Änderungsstand der Maske zieht mit – sonst hielte das nächste Speichern sie für veraltet. Nur, wenn sie
       vorher den gespeicherten Stand zeigte: Was ein anderes Fenster geändert hat, fällt weiter auf. */
    var form = document.querySelector('form[action="/transactions/add"]');
    var field = form ? form.elements['loaded_state'] : null;
    if (field && field.value === data.stateBefore) field.value = data.stateAfter;
}
function txAttach(documentId) {
    var bookingId = TX_LINK_BOOKING_ID;
    linkPost('/bookings/link-document', bookingId, documentId).then(function (data) {
        if (!txStill(bookingId)) return;
        txKeepState(data);
        if (linkStale(data)) return;
        txReceiptsRender(data.documents);
        if (data.numberTaken) txTakeNumber(data.documentNumber);
        appMsg(linkDoneText(data), data.numberInUse ? 'info' : (data.created ? 'success' : 'info'));
        txReceiptSearch();
    }).catch(linkFail);
}
function txDetach(documentId) {
    var bookingId = TX_LINK_BOOKING_ID;
    appConfirm('Verknüpfung lösen? Die Beleg-Nr. der Buchung bleibt.', function () {
        linkPost('/bookings/unlink-document', bookingId, documentId).then(function (data) {
            if (!txStill(bookingId)) return;
            if (linkStale(data)) return;
            txReceiptsRender(data.documents);
            appMsg(linkUndoneText(data), data.removed ? 'success' : 'info');
        }).catch(linkFail);
    });
}
function txPropose(documentId) {
    var bookingId = TX_LINK_BOOKING_ID;
    if (!TX_PROPOSE || typeof suggestAppendRow !== 'function' || !document.getElementById('splitTable')) return;
    if (splitRows().length) { suggestNote(TX_PROPOSE.hasRows, 'warnColor'); return; }
    suggestNote(TX_PROPOSE.busy);
    fetch('/transactions/receipt-proposal?id=' + encodeURIComponent(String(bookingId))
          + '&document=' + encodeURIComponent(String(documentId)))
        .then(linkAnswer)
        .then(function (data) {
            if (!txStill(bookingId)) return;
            if (!data.ok || !data.row) { suggestNote(data.message, 'warnColor'); return; }
            if (splitRows().length) { suggestNote(TX_PROPOSE.hasRows, 'warnColor'); return; }
            var row = data.row;
            row.text = splitTop('text');
            var tr = suggestAppendRow(row);
            var hints = (data.hints || []).slice();
            var sel = tr.querySelector('[name=split_coa]');
            if (row.coa_id && sel.value !== String(row.coa_id)) { sel.value = ''; hints.push(TX_PROPOSE.hidden); }
            if (sel.selectedOptions && sel.selectedOptions[0]) sel.title = sel.selectedOptions[0].text;
            splitRecalc();
            suggestNote([data.message].concat(data.reasons || [], hints).join(' · '), hints.length ? 'warnColor' : 'successColor');
        })
        .catch(function (error) {
            if (!txStill(bookingId)) return;
            suggestNote('');
            linkFail(error);
        });
}
txReceiptsRender(TX_RECEIPTS);
