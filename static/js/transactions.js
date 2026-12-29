// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Buchungsliste (pages_transactions.PageTransactions): Teilbuchungen aufklappen, Suche und Filter, Kontenauswahl, Klick auf eine Zeile.

// Teilbuchungen stehen in der Liste nur, solange ihre Zeile offen ist. Als Text (<script type="text/html">) stehen alle am Ende der Tabelle, die einer Zeile hintereinander
function childRows(group) {
    const text = document.querySelector('#transactionsTable script').textContent, start = "<tr class='child-row' data-parent-group='" + group + "'>";
    const own = text.slice(text.indexOf(start), text.indexOf('</tr>', text.lastIndexOf(start)));
    return Array.from(new DOMParser().parseFromString('<table>' + own + '</table>', 'text/html').querySelectorAll('tr'), child => document.importNode(child, true));
}
function toggleGroup(row) {
    const open = openRows(row);
    if (open.length) open.forEach(child => child.remove());
    else row.after(...childRows(row.dataset.groupId));
    row.querySelector('.split-toggle-icon').textContent = open.length ? '▶' : '▼';
}
function openRows(row) {
    const rows = [];
    for (let next = row.nextElementSibling; next && next.classList.contains('child-row'); next = next.nextElementSibling) rows.push(next);
    return rows;
}

// Ein Hörer an der Tabelle statt Skript an jeder Zeile: Er gilt auch für Zeilen, die erst beim Aufklappen oder nach einem Import entstehen
document.getElementById('transactionsTable').addEventListener('click', event => {
    const link = event.target.closest('a'), row = event.target.closest('tr');
    if (link && link.dataset.ask) {
        event.preventDefault();
        appConfirmPost('/transactions/delete?id=' + link.dataset.id, link.dataset.ask);
    } else if (link) {
        if (event.ctrlKey || event.metaKey || event.shiftKey) return;          // neuer Tab, neues Fenster: Das macht der Browser
        event.preventDefault();
        openEditForm(link.getAttribute('href'));
    } else if (row && (row.classList.contains('split-row') || event.target.closest('.split-toggle-icon'))) {
        toggleGroup(row);
    }
});
// Empfänger, Text, Konto und Beleg-Nr. sind gekürzt: Kommt der Zeiger auf so eine Zelle, wird ihr Text zum Hinweistext
document.getElementById('transactionsTable').addEventListener('mouseover', event => {
    const cell = event.target.closest('td');
    if (cell && !cell.title && [1, 2, 6, 8].includes(cell.cellIndex)) cell.title = cell.textContent;
});

// Kompakt/Voll-Umschalter: Kompakt = einzeilig mit Ellipsis (CSS),
// Voll = Verwendungszweck bricht mehrzeilig um. Wahl bleibt im
// localStorage erhalten.
function applyRowMode(full) {
    const tbl = document.getElementById('transactionsTable');
    if (!tbl) return;
    tbl.classList.toggle('rows-full', full);
    const btn = document.getElementById('rowModeBtn');
    if (btn) btn.textContent = full ? '▤ Voll' : '▤ Kompakt';
}
function toggleRowMode() {
    const tbl = document.getElementById('transactionsTable');
    const full = tbl && !tbl.classList.contains('rows-full');
    try { localStorage.setItem('txRowMode', full ? 'full' : 'compact'); } catch (e) {}
    applyRowMode(full);
}
try { applyRowMode(localStorage.getItem('txRowMode') === 'full'); } catch (e) {}

function filterTransactions() {
    const txSearch       = (document.getElementById('txSearch').value || '').toLowerCase();
    const currencyFilter = document.getElementById('currencyFilter').value;
    const amountOf       = id => { const value = parseFloat(document.getElementById(id).value); return isNaN(value) ? null : value; };
    const minAmount      = amountOf('minAmount');
    const maxAmount      = amountOf('maxAmount');

    const allCb = document.getElementById('account_all');
    const showAllAccounts = allCb && allCb.checked;

    const checkedAccounts = new Set();
    if (!showAllAccounts) {
        document.querySelectorAll('input[type="checkbox"][id^="account_"]:not(#account_all):checked').forEach(cb => {
            checkedAccounts.add(cb.id.replace('account_', ''));
        });
    }

    document.querySelectorAll('.transaction-row').forEach(row => {
        const rowAmount = parseFloat(row.getAttribute('data-amount'));
        const cells     = row.children;
        // Empfänger und Text stehen in den Zellen; nur wo die Suche mehr lesen soll (Teilbuchungen), trägt die Zeile ein Attribut
        const finds     = (name, cell) => (row.getAttribute(name) ?? cells[cell].textContent).toLowerCase().includes(txSearch);

        let show = true;
        if (txSearch && !finds('data-recipient', 1) && !finds('data-text', 2)) show = false;
        if (currencyFilter && cells[4].textContent !== currencyFilter) show = false;
        if (minAmount !== null && rowAmount < minAmount) show = false;
        if (maxAmount !== null && rowAmount > maxAmount) show = false;
        // Kontofilter: "Alle" = kein Filter; sonst nur gewählte Konten
        if (!showAllAccounts && !checkedAccounts.has(row.getAttribute('data-account-id'))) show = false;

        row.style.display = show ? '' : 'none';
        if (!show && openRows(row).length) toggleGroup(row);
    });
}

function toggleAllAccounts() {
    const allCb = document.getElementById('account_all');
    const checked = allCb ? allCb.checked : true;
    document.querySelectorAll('input[type="checkbox"][id^="account_"]:not(#account_all)')
        .forEach(cb => { cb.checked = checked; });
    updateAcctMenuLabel();
    filterTransactions();
}

function syncAllAccountsAndFilter() {
    const accountCbs = document.querySelectorAll('input[type="checkbox"][id^="account_"]:not(#account_all)');
    const allCb = document.getElementById('account_all');
    if (allCb) {
        allCb.checked = Array.from(accountCbs).every(cb => cb.checked);
    }
    updateAcctMenuLabel();
    filterTransactions();
}

window.addEventListener('pageshow', () => { updateAcctMenuLabel(); filterTransactions(); });         // nach „Zurück“ stehen Suchtext und Auswahl noch da

// ── Konten-Dropdown (kompaktes Overlay statt langer Checkbox-Leiste) ──
function toggleAcctMenu(ev) {
    ev.stopPropagation();
    const p = document.getElementById('acctMenuPanel');
    p.style.display = (p.style.display === 'block') ? 'none' : 'block';
}
function updateAcctMenuLabel() {
    const all = document.getElementById('account_all');
    const cbs = document.querySelectorAll('input[type="checkbox"][id^="account_"]:not(#account_all)');
    const checked = Array.from(cbs).filter(cb => cb.checked).length;
    const label = document.getElementById('acctMenuLabel');
    if (!label) return;
    if (all && all.checked || checked === cbs.length) label.textContent = '(alle)';
    else if (checked === 0) label.textContent = '(keine)';
    else label.textContent = '(' + checked + '/' + cbs.length + ')';
}
// Panel schließen, wenn außerhalb des Buttons/Panels geklickt wird
document.addEventListener('click', function(ev) {
    const btn = document.getElementById('acctMenuBtn');
    const panel = document.getElementById('acctMenuPanel');
    if (!panel) return;
    if (panel.contains(ev.target) || (btn && btn.contains(ev.target))) return;
    panel.style.display = 'none';
});
document.addEventListener('DOMContentLoaded', updateAcctMenuLabel);
