// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Der Vorschlag der Buchungsmaske: füllt sie aus der Historie (GET /transactions/suggest), speichert aber nichts – der Nutzer bleibt im Formular und kann alles überschreiben.
// Der Stift einer anderen Buchung spielt das Skript im selben Fenster neu ein: oben nur var und function, nie const oder let.

var SUGGEST_DATA = JSON.parse(document.getElementById('suggest_data').textContent);
var SUGGEST_IS_BANK = SUGGEST_DATA.isBank, SUGGEST_TX_ID = SUGGEST_DATA.id;

// „Übernehmen“ neben der Auswahl der Rechnung: nur der Wert der Auswahl, kein Speichern
function suggestInvoice(button, id) { button.form.elements['invoice_id'].value = String(id); }

function suggestNote(msg, cls) {
    const el = document.getElementById('suggestNote');
    el.textContent = msg || '';
    el.className = cls || 'muted';
}

function applySuggestion() {
    const form = document.querySelector('form[action="/transactions/add"]');
    const recipient = (form.elements['recipient'] || {}).value || '';
    suggestNote('Suche in der Historie …');
    fetch('/transactions/suggest?id=' + SUGGEST_TX_ID
          + '&recipient=' + encodeURIComponent(recipient)
          + '&date=' + encodeURIComponent(form.elements['date'].value))
        .then(r => r.json())
        .then(d => {
            // Inzwischen steht eine andere Maske da: Die Antwort gehört nicht zu ihr
            if (form !== document.querySelector('form[action="/transactions/add"]')) return;
            if (!d.ok) { suggestNote(d.message || 'Kein Vorschlag möglich.', 'warnColor'); return; }
            // Eine vorhandene Beleg-Nr. bleibt: Sie ist die des Belegs
            const numbered = !!d.document_nr && !form.elements['document_nr'].value.trim();
            if (numbered) {
                form.elements['document_nr'].value = d.document_nr;
                if (SUGGEST_IS_BANK) splitNumbers();
                document.getElementById('suggestRangeId').value = d.range_id || '';
            }
            const onlyNumber = numbered ? ' Nur die Beleg-Nr. ist eingetragen.' : '';
            const rows = d.rows || [];
            if (!rows.length) { suggestNote((d.message || 'Keine Buchung zum Übernehmen.') + onlyNumber, 'warnColor'); return; }
            if (SUGGEST_IS_BANK && !splitRestText(suggestFreeRows())) {
                suggestNote('Die Bewegung ist schon ganz zugeordnet.' + onlyNumber, 'warnColor');
                return;
            }
            if (SUGGEST_IS_BANK && rows.length > 1) {
                if (!confirm(
                        'Die letzte Buchung von "' + d.source_recipient + '" war ein Split mit '
                        + rows.length + ' Teilbuchungen.\n\nAufteilung übernehmen? '
                        + 'Beträge müssen anschließend angepasst werden.')) {
                    suggestNote('Aufteilung nicht übernommen.' + onlyNumber);
                    return;
                }
            } else if (d.similar && !confirm(
                    'Von diesem Empfänger gibt es keine Buchung, nur eine von "' + d.source_recipient
                    + '".\n\nKonto und Steuersatz trotzdem übernehmen?')) {
                suggestNote('Nichts übernommen.' + onlyNumber);
                return;
            }
            if (SUGGEST_IS_BANK) suggestFillSplit(rows);
            else suggestFillForm(rows.find(r => !r.nobank) || rows[0]);
            suggestNote('Übernommen aus der Buchung vom ' + d.source_date
                        + ' (' + d.source_recipient + ') – nichts gespeichert.'
                        + (!SUGGEST_IS_BANK && rows.length > 1 ? ' Sie war eine Aufteilung – hier steht nur ihre erste Zahlung.' : ''),
                        'successColor');
        })
        .catch(error => suggestNote(appErrorText(error, 'Vorschlag konnte nicht geladen werden.'), 'errorColor'));
}

function suggestFillForm(row) {
    const form = document.querySelector('form[action="/transactions/add"]');
    if (row.coa_id && form.elements['coa_id']) form.elements['coa_id'].value = row.coa_id;
    const rateEl = document.getElementById('tax_rate');
    if (rateEl) { rateEl.value = row.tax_rate || ''; calculateTax(); }
}

// Die Zeilen, die einer Vorlage weichen. Eine gesperrte (Zahlungssatz) bleibt: Fiele sie aus dem Formular, entfernte das Speichern
// die ganze Zuordnung.
function suggestFreeRows() {
    return [...document.querySelectorAll('#splitTable tr.splitRow:not(.splitLocked)')];
}

function suggestFillSplit(rows) {
    // Ein Vorschlag ersetzt die Kontierung, er ergänzt sie nicht – aber nur, wenn die Bewegung ohne die vorhandenen Zeilen etwas
    // offen hat: Sonst fielen sie weg, und nichts käme an ihre Stelle (das Speichern löschte ihre Sätze).
    const free = suggestFreeRows();
    const open = splitRestText(free);
    if (!open) return;
    free.forEach(r => r.remove());
    if (rows.length === 1) {
        // Konto und Steuersatz kommen aus der Vorlage, Betrag, Steuer und Verwendungszweck aus DIESER Bewegung
        const row = suggestAppendRow(Object.assign({}, rows[0], {amount: open, text: splitTop('text')}));
        splitTax(row.querySelector('.splitRate'));
    } else {
        // Eine Aufteilung behält ihre Beträge samt Steuer: Die Rückfrage sagt, dass sie anzupassen sind
        rows.forEach(row => suggestAppendRow(row, true));
    }
    splitRecalc();
}

// Eine neue Zeile des Editors aus der Vorlage: für den Vorschlag aus der Historie (suggestFillSplit) und für den Buchungsvorschlag aus
// einem Beleg (txPropose). Sie trägt die Beleg-Nr. der Maske, mit ``letter`` samt Buchstabe (splitNumbers). Sie steht als letzte Funktion dieses
// Blocks – der Lauf in tests/test_split_editor_payment_rows_locked.py nimmt den Block ab suggestFillSplit bis zum Ende.
function suggestAppendRow(row, letter) {
    var tpl = document.querySelector('#splitTable tr.splitTemplate');
    var tr = tpl.cloneNode(true);
    tr.className = 'splitRow';
    tr.style.display = '';
    tr.querySelector('.splitAmount').value = row.amount || '';
    if (row.coa_id) tr.querySelector('[name=split_coa]').value = row.coa_id;
    // Umbuchung: Gegenkonto und Markierung mitnehmen, sonst
    // würde aus dem Privatanteil eine Bankbewegung.
    tr.querySelector('[name=split_counter_coa]').value = row.counter_coa_id || '';
    if (row.nobank) tr.dataset.nobank = '1';
    tr.querySelector('[name=split_tax_rate]').value = row.tax_rate || '';
    tr.querySelector('[name=split_tax_amount]').value = row.tax_amount || '';
    tr.querySelector('[name=split_text]').value = row.text || '';
    tr.dataset.docnr = '';
    if (letter) tr.dataset.letter = '1';
    tpl.parentNode.insertBefore(tr, tpl);
    splitNumbers(tr);
    return tr;
}
