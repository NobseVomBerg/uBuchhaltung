// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Was die Seite eines Belegs und die Buchungsmaske teilen: Belege und Buchungen als Tabelle zeigen. Werte aus der Datenbank gehen nur über textContent und createElement in die Seite,
// nie als Markup. Nur var und function: Die Maske spielt das Skript bei jedem Öffnen neu ein.

function linkEl(tag, text, className) {
    var el = document.createElement(tag);
    if (text !== undefined && text !== null) el.textContent = String(text);
    if (className) el.className = className;
    return el;
}
function linkRow(cells) {
    var tr = document.createElement('tr');
    cells.forEach(function (cell) {
        var td = document.createElement('td');
        if (cell instanceof Node) td.appendChild(cell);
        else td.textContent = (cell === undefined || cell === null) ? '' : String(cell);
        tr.appendChild(td);
    });
    return tr;
}
function linkButton(text, color, onClick) {
    var b = linkEl('button', text, 'coloredButton btn-sm ' + color);
    b.type = 'button';
    b.addEventListener('click', onClick);
    return b;
}
function linkAnchor(text, href, newTab) {
    var a = linkEl('a', text);
    a.href = href;
    if (newTab) { a.target = '_blank'; a.rel = 'noopener'; }
    return a;
}
function linkActions(nodes) {
    var span = document.createElement('span');
    nodes.forEach(function (node, i) { if (i) span.appendChild(document.createTextNode(' | ')); span.appendChild(node); });
    return span;
}
function linkWho(b) { return [b.recipient, b.text].filter(function (t) { return t; }).join(' · '); }
function linkTable(target, header, rows, emptyText) {
    target.textContent = '';
    if (!rows.length) { target.appendChild(linkEl('p', emptyText, 'muted')); return; }
    var table = document.createElement('table');
    var head = document.createElement('tr');
    header.forEach(function (name) { head.appendChild(linkEl('th', name)); });
    table.appendChild(head);
    rows.forEach(function (row) { table.appendChild(row); });
    target.appendChild(table);
}
function linkAnswer(response) {
    return response.text().then(function (text) {
        var data = null;
        try { var parsed = JSON.parse(text); if (parsed && typeof parsed === 'object') data = parsed; } catch (e) { data = null; }
        if (!response.ok || data === null || data.success !== true) {
            throw new Error(data && data.error ? data.error
                : 'Der Server hat die Anfrage abgelehnt (Status ' + response.status + ').');
        }
        return data;
    });
}
function linkFail(error) {
    appMsg(error instanceof TypeError || !error || !error.message
        ? 'Die Verbindung zum Server ist fehlgeschlagen.' : error.message, 'error');
}
function linkSearch(url, query, target, header, toRow, still) {
    /* still (optional): eine Funktion ohne Argumente – gibt sie false, gehört die Antwort nicht mehr zur geöffneten Seite, und nichts wird gezeichnet */
    fetch(url + '?q=' + encodeURIComponent(query.trim()))
        .then(linkAnswer)
        .then(function (data) {
            if (still && !still()) return;
            linkTable(target, header, (data.results || []).map(toRow), 'Keine Treffer.');
        })
        .catch(linkFail);
}
function linkPost(url, bookingId, documentId) {
    return fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
                       body: JSON.stringify({bookingId: bookingId, documentId: documentId})}).then(linkAnswer);
}
function linkStale(data) {
    /* Die Verknüpfung ist gespeichert, aber der Server konnte die Listen danach nicht lesen: nichts neu zeichnen, ein Hinweis genügt */
    if (!data.stale) return false;
    appMsg('Gespeichert – bitte die Seite neu laden.', 'info');
    return true;
}
function linkDoneText(data) {
    var text = data.created ? 'Zugeordnet' : 'Die Verknüpfung bestand schon';
    if (data.numberTaken && data.hasEntries) {
        return text + ' – die Bankbewegung trägt jetzt die Beleg-Nr. ' + data.documentNumber
            + '; ihre Buchungssätze behalten ihre eigenen Nummern.';
    }
    if (data.numberTaken) return text + ' – die Buchung trägt jetzt die Beleg-Nr. ' + data.documentNumber + '.';
    if (data.numberInUse) {
        return text + '. Die Beleg-Nr. wurde nicht übernommen: Eine andere Buchung trägt bereits diese oder eine ähnliche Nummer.';
    }
    return text + '.';
}
function linkUndoneText(data) {
    return data.removed ? 'Verknüpfung gelöst – die Beleg-Nr. der Buchung bleibt.' : 'Die Verknüpfung bestand nicht (mehr).';
}
function linkFileActions(doc) {
    var nodes = [];
    var id = encodeURIComponent(String(doc.id));
    if (doc.file === 'ok' && doc.inline) nodes.push(linkAnchor('Ansehen', '/receipts/file?id=' + id + '&inline=1', true));
    if (doc.file === 'ok') {
        var download = linkAnchor('Herunterladen', '#', false);
        download.addEventListener('click', function (e) { e.preventDefault(); appDownload('/receipts/file?id=' + id); });
        nodes.push(download);
    }
    return nodes;
}
