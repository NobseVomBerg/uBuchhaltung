// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Kontenauswahl in der zweiten Menüzeile des Dashboards. Ohne ein Konto lädt sie nicht: Die Adresse hieße „alle“.

function _buildDashURL() {
    const f = document.getElementById('dateFrom').value;
    const t = document.getElementById('dateTo').value;
    let url = '/dashboard?from=' + f + '&to=' + t;
    const allCb = document.getElementById('account_all');
    if (!allCb.checked) {
        document.querySelectorAll(
            'input[type="checkbox"][id^="dacct_"]:checked'
        ).forEach(cb => { url += '&acct=' + cb.value; });
    }
    return url;
}
function loadDashAccounts() {
    if (document.querySelector('input[type="checkbox"][id^="dacct_"]:checked')) window.location.href = _buildDashURL();
    else appMsg('Bitte mindestens ein Konto wählen.', 'info');
}
function toggleAllDashAccounts() {
    const allCb = document.getElementById('account_all');
    document.querySelectorAll('input[type="checkbox"][id^="dacct_"]')
        .forEach(cb => { cb.checked = allCb.checked; });
    loadDashAccounts();
}
function syncDashAccounts() {
    const cbs = document.querySelectorAll(
        'input[type="checkbox"][id^="dacct_"]');
    const allCb = document.getElementById('account_all');
    allCb.checked = Array.from(cbs).every(cb => cb.checked);
    loadDashAccounts();
}
