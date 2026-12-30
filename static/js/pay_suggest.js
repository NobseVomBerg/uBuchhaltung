// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Der Kasten „Zahlungseingänge zu offenen Rechnungen“ (pages_transactions._payment_suggestions_html).
// „Zuordnen“ ruft den bestehenden Weg (POST /invoice/link-payment, ohne Betrag: so viel wie möglich); das Skript der Fußzeile hängt das CSRF-Token
// an. Erfolg: die Seite unter derselben Adresse neu laden – der Vorschlag ist dann weg. Fehler: der Klartext der Antwort über appMsg (textContent),
// die Zeile bleibt. Nur var und function; die IDs stehen als Zahl im Aufruf. Mit Skonto: Bei einem Vorschlag mit dem Betrag nach Abzug des Skontos steht neben
// „Zuordnen“ der Knopf „Mit Skonto zuordnen“ – er ruft payAssign(…, true) und schickt skonto: true, sonst nie; der Klick ist die Entscheidung. Beide Knöpfe der Zeile sind
// gesperrt, solange die Anfrage läuft (ein Doppelklick ordnet nicht doppelt zu, auch nicht über den anderen Knopf).
// „Alle eindeutigen zuordnen“: payAssignAll fragt über appConfirm nach und ordnet dann die Zeilen mit data-certain="1" NACHEINANDER über denselben Weg zu
// (payLink, nie mit Skonto, mit dem gezeigten Betrag data-amount als amount_paid und exact: true: Hat sich der Stand inzwischen geändert, lehnt der Server die Zeile ab, statt weniger
// zuzuordnen); solange es läuft, sind alle Knöpfe des Kastens gesperrt. Gelingt alles, lädt die Seite neu wie bei payAssign; sonst verschwinden die gelungenen Zeilen, die Knöpfe sind wieder frei
// (der Sammelknopf zählt die übrigen Zeilen neu und entfällt unter zwei), appMsg nennt, wie viele zugeordnet wurden, wie viele nicht und den ersten Grund (nur als Text), und refreshTable() – wo die
// Seite es kennt – holt Liste, Abzeichen und Kasten neu.

var PAY_DATA = JSON.parse(document.getElementById('pay_suggest_data').textContent);
function payReload() {
    // ohne eine alte Meldung in der Adresse neu laden (``err`` einer abgelehnten Aktion, ``msg`` eines Speicherns, nach dem noch etwas offen war)
    var query = new URLSearchParams(window.location.search);
    query.delete('err');
    query.delete('msg');
    var rest = query.toString();
    window.location.href = window.location.pathname + (rest ? '?' + rest : '');
}
function payLock(buttons, locked) {
    var i;
    for (i = 0; i < buttons.length; i++) { buttons[i].disabled = locked; }
}
function payLink(invoiceId, bookingId, skonto, exactAmount) {
    // ordnet zu und liefert den Grund einer Ablehnung als Text, bei Erfolg ''; scheitert nie. Mit exactAmount nur genau dieser Betrag (der gezeigte): Hat sich der Stand geändert, lehnt der Server ab
    var request = {invoice_id: invoiceId, transaction_id: bookingId};
    if (skonto === true) { request.skonto = true; }
    if (exactAmount !== undefined) { request.amount_paid = exactAmount; request.exact = true; }
    return fetch('/invoice/link-payment', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(request)
    }).then(function (r) { return r.json(); }).then(function (data) {
        return data.success ? '' : (data.error || PAY_DATA.failed);
    }).catch(function (error) { return appErrorText(error, PAY_DATA.failed); });
}
function payAssign(invoiceId, bookingId, button, skonto) {
    var cell = button.parentNode, buttons = cell && cell.querySelectorAll ? cell.querySelectorAll('button') : [button];
    payLock(buttons, true);      // ein Doppelklick ordnet nicht doppelt zu
    payLink(invoiceId, bookingId, skonto).then(function (problem) {
        if (!problem) { payReload(); return; }
        payLock(buttons, false);
        appMsg(problem, 'error');
    });
}
function payAssignRows(rows, index, outcome) {
    if (index >= rows.length) { return Promise.resolve(outcome); }
    var row = rows[index];
    return payLink(parseInt(row.getAttribute('data-invoice'), 10), parseInt(row.getAttribute('data-booking'), 10), false,
                   parseFloat(row.getAttribute('data-amount'))).then(function (problem) {
        if (problem) { outcome.failed += 1; outcome.first = outcome.first || problem; } else { outcome.done.push(row); }
        return payAssignRows(rows, index + 1, outcome);
    });
}
function payAssignAll(button) {
    var box = document.getElementById('paySuggest'), rows = box ? box.querySelectorAll('tr[data-certain="1"]') : [];
    if (!rows.length) { return; }
    appConfirm(rows.length + ' Zahlungseingänge den genannten Rechnungen zuordnen?', function () {
        var buttons = box.querySelectorAll('button');
        payLock(buttons, true);
        payAssignRows(rows, 0, {done: [], failed: 0, first: ''}).then(function (outcome) {
            var i;
            if (!outcome.failed) { payReload(); return; }
            for (i = 0; i < outcome.done.length; i++) { outcome.done[i].parentNode.removeChild(outcome.done[i]); }
            // übrig sind die Zeilen, die nicht gingen: Der Sammelknopf zählt sie neu und entfällt unter zwei (ein einzelner Rest hat seinen eigenen Knopf)
            if (outcome.failed < 2) { button.parentNode.removeChild(button); } else { button.textContent = button.textContent.replace(/\d+/, String(outcome.failed)); }
            payLock(buttons, false);
            appMsg(outcome.done.length + ' zugeordnet, ' + outcome.failed + ' nicht: ' + outcome.first, 'error');
            if (typeof refreshTable === 'function') { refreshTable(); }      // die Liste und die Abzeichen (und dieser Kasten) sind danach frisch
        });
    });
}
