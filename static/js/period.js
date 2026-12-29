// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Felder Von und Bis der dritten Menüzeile (period.period_filter_widget). Ein Tag aus dem Kalender lädt gleich; beim Tippen meldet der Browser nach jeder Ziffer ein anderes
// gültiges Datum, geladen wird dann erst mit Enter oder wenn beide Felder verlassen sind. Verlassen durch einen Druck auf einen Knopf oder Link: Der gilt, die Seite lädt
// nicht – sonst ginge der Klick ins Leere, oder eine Maske, die er abschickt, verlöre ihre Antwort. Die Felder zeigen immer den Zeitraum der Seite, solange niemand in ihnen steht.

var PERIOD_DATA = JSON.parse(document.getElementById('period_data').textContent);

function gotoPeriod() {
    const [from, to] = periodFields(), f = from.value, t = to.value;
    if (f !== from.defaultValue || t !== to.defaultValue) window.location.href = PERIOD_DATA.path + '?from=' + f + '&to=' + t + PERIOD_DATA.extra;
}

var periodTyped = false, periodPressed = null;
function periodFields() { return [document.getElementById('dateFrom'), document.getElementById('dateTo')]; }
function periodWrong() { return periodFields().find(function (field) { return !field.checkValidity(); }); }
function periodLeft(event) {
    var fields = periodFields(), wrong = periodWrong();
    if (fields.includes(event.relatedTarget) || document.activeElement === event.target) return;      /* noch in der Zeile, oder nur das Fenster gewechselt */
    if (!wrong && !periodPressed) { gotoPeriod(); return; }
    if (fields.some(function (field) { return field.value !== field.defaultValue; })) appMsg(wrong ? PERIOD_DATA.wrongDate : PERIOD_DATA.notTaken, 'warn');
    fields.forEach(function (field) { field.value = field.defaultValue; });
}
document.addEventListener('pointerdown', function (event) {
    periodTyped = false;
    periodPressed = event.target.closest('a, button, input[type="submit"], input[type="button"], [data-click], .split-row, #transactionsTable .split-toggle-icon');
}, true);
periodFields().forEach(function (field) {
    field.addEventListener('keydown', function (event) {
        if (event.key !== 'Enter') { periodTyped = true; periodPressed = null; }
        else if (periodWrong()) periodWrong().reportValidity();
        else gotoPeriod();
    });
    field.addEventListener('change', function () {                 /* liegt Von nach Bis, fehlt noch das andere Feld */
        if (!periodTyped && !periodWrong() && periodFields()[0].value <= periodFields()[1].value) gotoPeriod();
    });
    field.addEventListener('blur', periodLeft);
});
