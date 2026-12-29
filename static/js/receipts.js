// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Belegliste (pages_receipts.PageReceipts): Suche und Bearbeiten eines Belegs im Formular daneben.

function editReceiptFromRow(el) {
    const row = el.closest('tr');
    document.getElementById('editId').value       = row.dataset.id;
    document.getElementById('receiptForm').elements['loaded_state'].value = row.dataset.state;
    document.getElementById('editNumber').value   = row.dataset.number;
    document.getElementById('editDate').value     = row.dataset.date;
    document.getElementById('editFilename').value = row.dataset.filename;
    document.getElementById('editInfo').value     = row.dataset.info;
    document.getElementById('editFileText').textContent = row.dataset.file;
    document.getElementById('editFileRow').hidden = false;
    document.getElementById('editLinks').href = '/receipts/edit?id=' + encodeURIComponent(row.dataset.id);
    document.getElementById('editLinksRow').hidden = false;
    document.getElementById('receiptForm').action           = '/update_receipt';
    document.getElementById('receiptFormTitle').textContent = 'Beleg bearbeiten';
    document.getElementById('btnNew').style.display  = 'none';
    document.getElementById('btnEdit').style.display = '';
    document.getElementById('receiptFormTitle').scrollIntoView({ behavior: 'smooth' });
}

function resetReceiptForm() {
    location.reload();
}

function filterReceipts() {
    const search = document.getElementById('receiptSearch').value.normalize('NFC').toLowerCase();

    document.querySelectorAll('.receipt-row').forEach(row => {
        const rowText = (
            (row.getAttribute('data-number') || '') + ' ' +
            (row.getAttribute('data-filename') || '') + ' ' +
            (row.getAttribute('data-info') || '')
        ).normalize('NFC').toLowerCase();                  // ein Umlaut kann als zwei Zeichen gespeichert sein (Dateien vom Mac)

        let show = true;
        if (search && !rowText.includes(search)) show = false;

        row.style.display = show ? '' : 'none';
    });
}
window.addEventListener('pageshow', () => filterReceipts());             // nach „Zurück“ steht der Suchtext noch da
