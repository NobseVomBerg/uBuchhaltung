// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Der Editor „Buchungssätze zu dieser Bankbewegung“ (pages_transactions): Zeilen anlegen, zuordnen und entfernen, Rest und Steuer rechnen. SPLIT_DATA: der Betrag der Bewegung ohne
// das, was ausgeblendete Spiegel schon bewegen, deren Wirkung und die Rückfrage am ✕ einer gesperrten Zeile.
// Der Stift einer anderen Buchung spielt das Skript im selben Fenster neu ein: oben nur var und function, nie const oder let.

var SPLIT_DATA = JSON.parse(document.getElementById('split_editor_data').textContent);
var SPLIT_BANK_AMOUNT = SPLIT_DATA.bankAmount, SPLIT_HIDDEN_EFFECT = SPLIT_DATA.hiddenEffect, SPLIT_LOCKED_CONFIRM = SPLIT_DATA.lockedConfirm;

function splitTop(name) {
    // Was oben in der Maske steht – jetzt, nicht beim Öffnen –, in EINER Zeile: Das Feld einer Zeile nimmt keinen Umbruch an
    const lines = document.querySelector('form[action="/transactions/add"]').elements[name].value.split(/[\r\n]+/);
    return lines.length < 2 ? lines[0] : lines.map(line => line.trim()).filter(Boolean).join(' ');
}
function splitRows() {
    return [...document.querySelectorAll('#splitTable tr.splitRow')];
}
function splitBankRows() {
    // Umbuchungen (data-nobank) bewegen kein Geld auf dem
    // Bankkonto und bleiben deshalb aus der Summe heraus.
    return splitRows().filter(r => !r.dataset.nobank);
}
function splitEffect(r) {
    // data-sign: Übertrag mit dem Konto der Bank auf der anderen Seite zählt gegenläufig
    const sign = r.dataset.sign === undefined ? 1 : parseFloat(r.dataset.sign);
    return sign * (parseFloat(r.querySelector('.splitAmount').value) || 0);
}
function splitSum(without) {
    return splitBankRows().filter(r => !(without || []).includes(r)).reduce((sum, r) => sum + splitEffect(r), 0);
}
function splitRestText(without) {
    // Der offene Betrag für eine neue Zeile: in ganzen Cent, leer ohne Rest. ``without``: Zeilen, die ihr weichen
    const rest = Math.round((SPLIT_BANK_AMOUNT - splitSum(without)) * 100) / 100;
    return rest !== 0 ? rest.toFixed(2) : '';
}
function splitRecalc() {
    const sum = splitSum();
    const rest = Math.round((SPLIT_BANK_AMOUNT - sum) * 10000) / 10000;
    const el = document.getElementById('splitSummary');
    if (!splitRows().length) { el.textContent = ''; return; }
    // Kein Speicher-Block: ein offener Rest ist erlaubt und
    // wird in der Übersicht als "Rest" statt Haken angezeigt.
    var de = {minimumFractionDigits: 2, maximumFractionDigits: 4};
    el.textContent = 'Summe ' + sum.toLocaleString('de-DE', de) + ' von '
        + SPLIT_BANK_AMOUNT.toLocaleString('de-DE', de) + (rest === 0 ? ' ✓' : ' — Rest ' + rest.toLocaleString('de-DE', de))
        // der Übertrag zwischen eigenen Konten steht nicht im Editor: sagen, warum „von“ nicht der Betrag der Bewegung ist
        + (SPLIT_HIDDEN_EFFECT !== 0 ? ' (ohne den Übertrag von ' + SPLIT_HIDDEN_EFFECT.toLocaleString('de-DE', de) + ')' : '');
    el.className = rest === 0 ? 'successColor' : 'warnColor';
}
function splitTax(input) {
    const row = input.closest('tr');
    const amount = parseFloat(row.querySelector('.splitAmount').value) || 0;
    const rate = parseFloat(input.value) || 0;
    row.querySelector('.splitTax').value = amount !== 0 && rate !== 0 ? (amount * rate / (100 + rate)).toFixed(2) : '';
}
function splitAmount(input) {
    // Der Betrag ist brutto: Mit ihm ändert sich die enthaltene Steuer.
    // Ohne Steuersatz bleibt ein eingetragener Steuerbetrag stehen.
    const rate = input.closest('tr').querySelector('.splitRate');
    if (parseFloat(rate.value)) splitTax(rate);
    splitRecalc();
}
function splitLetters(index) {
    // A … Z, AA, AB …
    const last = String.fromCharCode(65 + index % 26);
    return index < 26 ? last : splitLetters(Math.floor(index / 26) - 1) + last;
}
function splitNumbers(only) {
    // Eine neue Zeile (data-docnr: was das Skript zuletzt eintrug) trägt die Beleg-Nr. von oben, bis jemand ihre ändert – mit data-letter
    // samt dem Buchstaben ihres Platzes oder, ist er vergeben, dem nächsten freien. ``only``: nur diese Zeile
    const base = splitTop('document_nr').trim(), rows = splitRows(), fields = rows.map(r => r.querySelector('[name=split_docnr]'));
    rows.forEach((row, index) => {
        if ((only && row !== only) || row.dataset.docnr !== fields[index].value) return;
        const taken = fields.filter((_, i) => i !== index).map(field => field.value.trim());
        let place = index;
        while (taken.includes(base + '_' + splitLetters(place))) place++;
        fields[index].value = base && row.dataset.letter ? base + '_' + splitLetters(place) : base;
        row.dataset.docnr = fields[index].value;
    });
}
function splitAdd() {
    const tpl = document.querySelector('#splitTable tr.splitTemplate');
    const row = tpl.cloneNode(true);
    row.className = 'splitRow';
    row.style.display = '';
    // Vorbefüllen mit Restbetrag und dem, was oben steht –
    // danach ist die Teilbuchung eigenständig, nur ihre Beleg-Nr. folgt noch (splitNumbers).
    row.querySelector('.splitAmount').value = splitRestText();
    row.querySelector('[name=split_text]').value = splitTop('text');
    row.dataset.docnr = '';
    row.dataset.letter = '1';
    tpl.parentNode.insertBefore(row, tpl);
    splitNumbers(row);
    splitRecalc();
}
function splitTitle(select) { select.title = select.selectedOptions[0].text; }              // der volle Kontoname: Die schmale Spalte schneidet ihn ab
function splitRemove(link) {
    const row = link.closest('tr');
    const drop = () => { row.remove(); splitRecalc(); };
    // Das Speichern entfernt mit einer gesperrten Zeile (Zahlungssatz) die ganze Zuordnung: erst nach der Rückfrage verschwindet die Zeile
    if (row.classList.contains('splitLocked')) { appConfirm(SPLIT_LOCKED_CONFIRM, drop); }
    else { drop(); }
}
function splitAdopt() {
    // Bestehende Buchung per ID zuordnen: Zeile mit ihrer ID
    // anlegen; das Speichern setzt ParentBooking_ID. Auch Steuersatz
    // und -betrag kommen in die Zeile – sonst bliebe sie leer und die
    // Buchung verlöre ihre Steuer.
    const sel = document.getElementById('adoptSelect');
    const opt = sel.options[sel.selectedIndex];
    if (!opt || !opt.value) return;
    const tpl = document.querySelector('#splitTable tr.splitTemplate');
    const row = tpl.cloneNode(true);
    row.className = 'splitRow';
    row.style.display = '';
    row.querySelector('[name=split_id]').value = opt.value;
    row.querySelector('[name=split_state]').value = opt.dataset.state;
    row.querySelector('.splitAmount').value = opt.dataset.amount;
    row.querySelector('[name=split_docnr]').value = opt.dataset.docnr || '';
    row.querySelector('[name=split_text]').value = opt.dataset.text || '';
    row.querySelector('[name=split_tax_rate]').value = opt.dataset.rate || '';
    row.querySelector('[name=split_tax_amount]').value = opt.dataset.tax || '';
    // Die Zeile zeigt jetzt die Steuer der Buchung: Leert der Nutzer beide Felder, ist das gewollt.
    // Ohne Steuer in der Option gibt es nichts zu leeren – die Marke bleibt leer.
    if (opt.dataset.rate || opt.dataset.tax) row.querySelector('[name=split_tax_shown]').value = '1';
    // Ein Wert mit Bruchteilen eines Cents steht mit vier Stellen da: Das Zahlenfeld muss ihn annehmen
    row.querySelectorAll('.splitAmount, .splitTax').forEach(function (input) {
        input.step = /[.][0-9]{3,}$/.test(input.value) ? '0.0001' : '0.01';
    });
    const coaSel = row.querySelector('[name=split_coa]');
    if (opt.dataset.coa) coaSel.value = opt.dataset.coa;
    tpl.parentNode.insertBefore(row, tpl);
    opt.remove();
    splitRecalc();
}
splitRecalc();
