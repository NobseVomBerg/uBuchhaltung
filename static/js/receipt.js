// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Seite eines Belegs (pages_receipts.PageReceiptEdit), nach links.js. Der Kasten „Gelesen“: „Lesen“/„Neu lesen“ (POST /receipts/read, danach lädt die Seite neu) und
// „Gelesenes Datum übernehmen“ (setzt nur den Wert des Datumsfelds – gespeichert wird über das Formular). Darunter die verknüpften Buchungen und die Vorschläge: RECEIPT_SUGGEST
// ist null, wenn die Seite keinen Bereich „Vorschläge“ hat (kein Beleg mit Lesung ok), sonst {list, empty}: die Vorschläge in der Form der Route /receipts/suggestions und der
// Satz für „keine Vorschläge“ (die Route nennt ihn bei jeder Antwort als empty, das Skript übernimmt ihn vor dem Zeichnen). Nur var und function; Werte aus der Datenbank
// nur über textContent, createElement oder .value, nie als Markup.

var RECEIPT_DATA = JSON.parse(document.getElementById('receipt_data').textContent);
var RECEIPT_LINK_ID = RECEIPT_DATA.id, RECEIPT_LINKED = RECEIPT_DATA.linked, RECEIPT_SUGGEST = RECEIPT_DATA.suggest;

// ── Gelesen ──
function receiptRead(button) {
    button.disabled = true;
    fetch('/receipts/read', {method: 'POST', headers: {'Content-Type': 'application/json'},
                             body: JSON.stringify({documentId: Number(button.dataset.id)})})
        .then(function (response) {
            return response.text().then(function (text) {
                var data = null;
                try { data = JSON.parse(text); } catch (e) { data = null; }
                if (data && typeof data === 'object' && data.success === true) { location.reload(); return; }
                button.disabled = false;
                appMsg(data && data.error ? data.error : 'Der Server hat die Anfrage abgelehnt (Status ' + response.status + ').', 'error');
            });
        })
        .catch(function (error) {
            button.disabled = false;
            appMsg(appErrorText(error, 'Die Verbindung zum Server ist fehlgeschlagen.'), 'error');
        });
}
function receiptTakeDate(button) {
    document.getElementById('receiptDate').value = button.dataset.date;
    document.getElementById('receiptDateHint').textContent = 'Datum eingetragen – noch nicht gespeichert (oben „Beleg aktualisieren“ wählen).';
}

// ── Verknüpfte Buchungen und Vorschläge ──
function receiptLinkedIds() { return RECEIPT_LINKED.map(function (b) { return b.id; }); }
function receiptLinksRender(bookings) {
    RECEIPT_LINKED = bookings;
    linkTable(document.getElementById('receiptLinks'),
        ['Datum', 'Empfänger / Text', 'Betrag', 'Beleg-Nr.', 'Art', 'Verknüpfung', ''],
        bookings.map(function (b) {
            return linkRow([b.date, linkWho(b), b.amount + ' ' + b.currency, b.documentNumber, b.kindLabel, b.relationLabel,
                linkActions([linkAnchor('Öffnen', '/transactions/edit?id=' + encodeURIComponent(String(b.id)), false),
                             linkButton('Lösen', 'bg-gray', function () { receiptDetach(b.id); })])]);
        }), 'Keine verknüpften Buchungen.');
}
function receiptBookingRow(b) {
    /* eine Buchung als Zeile mit „Zuordnen“ (oder „zugeordnet“) – für die Treffer der Suche und die Vorschläge */
    return linkRow([b.date, linkWho(b), b.amount + ' ' + b.currency, b.documentNumber, b.kindLabel,
        receiptLinkedIds().indexOf(b.id) >= 0 ? linkEl('span', 'zugeordnet', 'muted')
            : linkButton('Zuordnen', 'bg-green', function () { receiptAttach(b.id); })]);
}
function receiptBookingKey(event) {
    if (event.key === 'Enter') { event.preventDefault(); receiptBookingSearch(); }
}
function receiptBookingSearch() {
    linkSearch('/transactions/search', document.getElementById('receiptBookingQuery').value,
        document.getElementById('receiptBookingResults'), ['Datum', 'Empfänger / Text', 'Betrag', 'Beleg-Nr.', 'Art', ''],
        receiptBookingRow);
}
function receiptSuggestionsDraw(list) {
    /* je Vorschlag die Zeile eines Treffers, in der Zelle „Empfänger / Text“ darunter klein die Begründungen */
    var rows = list.map(function (item) {
        var row = receiptBookingRow(item.booking);
        row.children[1].appendChild(linkEl('span', item.reasons.join(' · '), 'readingQuote muted'));
        return row;
    });
    linkTable(document.getElementById('receiptSuggestionList'),
        ['Datum', 'Empfänger / Text', 'Betrag', 'Beleg-Nr.', 'Art', ''], rows, RECEIPT_SUGGEST.empty);
}
function receiptSuggestionsLoad() {
    /* die Liste neu holen, nachdem zugeordnet oder gelöst wurde (dann ändert sie sich); ohne Bereich gibt es nichts zu tun */
    if (!RECEIPT_SUGGEST) return;
    fetch('/receipts/suggestions?id=' + encodeURIComponent(String(RECEIPT_LINK_ID)))
        .then(linkAnswer)
        .then(function (data) {
            /* der Satz für die leere Liste hängt vom Stand ab (zugeordnet / kein Betrag / nichts gefunden): vor dem Zeichnen übernehmen */
            if (typeof data.empty === 'string') RECEIPT_SUGGEST.empty = data.empty;
            receiptSuggestionsDraw(data.suggestions || []);
        })
        .catch(linkFail);
}
function receiptAttach(bookingId) {
    linkPost('/bookings/link-document', bookingId, RECEIPT_LINK_ID).then(function (data) {
        if (linkStale(data)) return;
        receiptLinksRender(data.bookings);
        appMsg(linkDoneText(data), data.numberInUse ? 'info' : (data.created ? 'success' : 'info'));
        /* die Treffer nur neu holen, wenn schon gesucht wurde – wer aus einem Vorschlag zuordnet, hat nicht gesucht */
        if (document.getElementById('receiptBookingResults').children.length) receiptBookingSearch();
        receiptSuggestionsLoad();
    }).catch(linkFail);
}
function receiptDetach(bookingId) {
    appConfirm('Verknüpfung lösen? Die Beleg-Nr. der Buchung bleibt.', function () {
        linkPost('/bookings/unlink-document', bookingId, RECEIPT_LINK_ID).then(function (data) {
            if (linkStale(data)) return;
            receiptLinksRender(data.bookings);
            appMsg(linkUndoneText(data), data.removed ? 'success' : 'info');
            receiptSuggestionsLoad();
        }).catch(linkFail);
    });
}
receiptLinksRender(RECEIPT_LINKED);
if (RECEIPT_SUGGEST) receiptSuggestionsDraw(RECEIPT_SUGGEST.list);
