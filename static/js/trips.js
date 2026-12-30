// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Das Fahrtenbuch (pages_trips.PageTrips): Fahrt in das Formular laden, bekannte Strecken und Kilometer vorschlagen. TRIPS_DATA sind die Daten der Seite.

const TRIPS_DATA = JSON.parse(document.getElementById('trips_data').textContent);
function trRouteKey() {
    const start = document.getElementById('trStartPoint').value.trim().toLowerCase();
    const dest  = document.getElementById('trDestination').value.trim().toLowerCase();
    return start + '|' + dest;
}
// True, wenn beide Tachostände gesetzt und plausibel sind (Ende ≥ Start).
function trOdoActive() {
    const sk = parseInt(document.getElementById('trStartKm').value, 10);
    const ek = parseInt(document.getElementById('trEndKm').value, 10);
    return !isNaN(sk) && !isNaN(ek) && ek >= sk;
}
// Tacho-Differenz hat Vorrang: sind beide Stände gesetzt, ergibt sich die
// gefahrene Strecke automatisch und das km-Feld wird gesperrt.
function trComputeKm() {
    const dist = document.getElementById('trDistance');
    if (trOdoActive()) {
        const sk = parseInt(document.getElementById('trStartKm').value, 10);
        const ek = parseInt(document.getElementById('trEndKm').value, 10);
        dist.value = ek - sk;
        dist.readOnly = true;
        trLastAutoKm = null;
    } else {
        dist.readOnly = false;
    }
    trCheckDirty();
}
// Merkt sich den zuletzt automatisch eingetragenen km-Wert (Strecken-Vorbelegung oder Vorlage einer Kopie),
// damit ein manuell gesetzter Wert nicht überschrieben wird.
let trLastAutoKm = null;
function trOnRouteChange() {
    if (trOdoActive()) { trCheckDirty(); return; }   // Tacho hat Vorrang
    const dest = document.getElementById('trDestination').value.trim();
    const km = dest ? TRIPS_DATA.knownRoutes[trRouteKey()] : undefined;
    const kmField = document.getElementById('trDistance');
    const cur = kmField.value.trim();
    // Ein automatischer Wert gehört zu seiner Strecke: Kennt die App die neue nicht, ist das Feld wieder leer
    if (cur === '' || cur === String(trLastAutoKm)) {
        kmField.value = km === undefined ? '' : km;
        trLastAutoKm = km === undefined ? null : km;
    }
    trCheckDirty();
}
// Die Kilometer der Vorlage gelten nur für ihre Strecke: Sie weichen einer anderen wie ein automatischer Wert
function trKmFromTemplate() { trLastAutoKm = document.getElementById('trDistance').value || null; }
function trOnKmEdit() {
    trLastAutoKm = null;   // manuelle Eingabe nicht mehr überschreiben
    trCheckDirty();
}
// So viele Tage nach dem Start endet die Fahrt, solange das Ende dem Start folgt: 0 = derselbe Tag, bei einer Kopie die Dauer der Vorlage.
// null: Der Nutzer hat einen anderen Tag gewählt (oder er steht so in den Büchern) – dann bleibt das Ende, wie es ist.
let trEndDays = 0;
function trOnStartDateChange() {
    // auch bei jedem Zwischenstand, den der Browser beim Tippen des Jahres meldet
    const sd = document.getElementById('trStartDate').value;
    if (sd && trEndDays !== null) document.getElementById('trEndDate').value = trEndDays ? trDayIso(trDayNumber(sd) + trEndDays) : sd;
    trCheckDirty();
}
function trEndDaysOf(start, end) { return !end || end === start ? 0 : null; }
function trOnEndDateChange() {
    trEndDays = trEndDaysOf(document.getElementById('trStartDate').value, document.getElementById('trEndDate').value);
    trCheckDirty();
}
// state ist der Änderungsstand der geladenen Fahrt (server/masks.py): Hat sie ein anderes Fenster inzwischen geändert, lehnt der Server das Speichern ab. Eine neue hat keinen.
function trResetFormChrome(isNew, state) {
    const form = document.getElementById('trForm');
    form.action = isNew ? '/trips/add' : '/trips/update';
    form.elements['loaded_state'].value = state || '';
    document.getElementById('trFormTitle').textContent = isNew ? 'Neue Fahrt' : 'Fahrt bearbeiten';
}
function trSnapshot() {
    return entryState('tr', ['Id', 'StartDate', 'StartTime', 'EndDate', 'EndTime', 'StartPoint', 'Destination', 'Vehicle', 'Reason', 'StartKm', 'EndKm', 'Distance', 'Document']);
}
let trBaseline = '';
function trSetBaseline() { trBaseline = trSnapshot(); }
function trCheckDirty() { entryButtons('tr', trSnapshot() !== trBaseline); }
// ISO-Datum als Tageszahl (UTC, ohne Sommerzeit-Sprung) bzw. zurück; kein ISO-Datum: NaN bzw. ''
function trDayNumber(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || '');
    return m ? Math.round(Date.UTC(+m[1], +m[2] - 1, +m[3]) / 86400000) : NaN;
}
function trDayIso(number) {
    return isNaN(number) ? '' : new Date(number * 86400000).toISOString().slice(0, 10);
}
// Wie „Als neu kopieren“ der Rechnung: Die geladene Fahrt wird zur Vorlage einer neuen. Strecke, Fahrzeug, Grund, Uhrzeiten
// und Kilometer bleiben, sie beginnt heute und dauert so viele Tage wie die Vorlage. Tachostände und Beleg gehören zu
// der einen Fahrt und bleiben leer. Gespeichert wird nichts, bevor der Nutzer „Speichern“ wählt.
function trCopyAsNew() {
    if (!document.getElementById('trId').value) return;
    const start = document.getElementById('trStartDate'), end = document.getElementById('trEndDate');
    const days = trDayNumber(end.value) - trDayNumber(start.value);
    const today = trDayNumber(TRIPS_DATA.today);
    if (end.value) end.value = trDayIso(today + (days > 0 ? days : 0));
    trEndDays = days > 0 ? days : 0;
    start.value = TRIPS_DATA.today;
    document.getElementById('trId').value = '';
    document.getElementById('trStartKm').value = '';
    document.getElementById('trEndKm').value = '';
    document.getElementById('trDocument').value = '';
    document.getElementById('trDistance').readOnly = false;
    trKmFromTemplate();
    trResetFormChrome(true);
    document.getElementById('trFormTitle').textContent = 'Neue Fahrt (Kopie)';
    trBaseline = '';            // gilt als geändert: „Speichern“ bleibt sichtbar
    trCheckDirty();
    start.focus();
}
function trCancel() { trClear(); }
function trClear() {
    ['trId','trStartDate','trStartTime','trEndDate','trEndTime',
     'trStartPoint','trDestination','trVehicle','trReason',
     'trStartKm','trEndKm','trDistance']
        .forEach(id => document.getElementById(id).value = '');
    document.getElementById('trDocument').value = '';
    document.getElementById('trDistance').readOnly = false;
    // Fahrzeug aus Vorlage (letzte Fahrt) vorbelegen
    if (TRIPS_DATA.template && TRIPS_DATA.template.vehicle) {
        document.getElementById('trVehicle').value = TRIPS_DATA.template.vehicle;
    }
    trLastAutoKm = null;
    trEndDays = 0;
    trResetFormChrome(true);
    trSetBaseline(); trCheckDirty();
}
function trLoadEntry(d) {
    document.getElementById('trId').value = d.id;
    document.getElementById('trStartDate').value = d.startdate || '';
    document.getElementById('trStartTime').value = d.starttime || '';
    document.getElementById('trEndDate').value = d.enddate || '';
    document.getElementById('trEndTime').value = d.endtime || '';
    document.getElementById('trStartPoint').value = d.startpoint || '';
    document.getElementById('trDestination').value = d.destination || '';
    document.getElementById('trVehicle').value = d.vehicle || '';
    document.getElementById('trReason').value = d.reason || '';
    document.getElementById('trStartKm').value = (d.startkm === '' || d.startkm === undefined) ? '' : d.startkm;
    document.getElementById('trEndKm').value = (d.endkm === '' || d.endkm === undefined) ? '' : d.endkm;
    document.getElementById('trDistance').value = (d.km === '' || d.km === undefined) ? '' : d.km;
    document.getElementById('trDocument').value = (d.document === '' || d.document === undefined) ? '' : d.document;
    trLastAutoKm = null;
    trEndDays = trEndDaysOf(d.startdate, d.enddate);
    trResetFormChrome(false, d.state);
    if (trOdoActive()) document.getElementById('trDistance').readOnly = true;
    else document.getElementById('trDistance').readOnly = false;
    trSetBaseline(); trCheckDirty();
}
// Dieselben Prüfungen wie der Server (_trip_fields in handlers.py), damit die Eingabe bei einem Fehler nicht verloren
// geht; maßgeblich bleibt der Server. Liefert den Text des ersten Verstoßes oder ''.
function trKmInvalid(id) {
    const v = document.getElementById(id).value.trim();
    return v !== '' && !(/^[0-9]+$/.test(v) && v.replace(/^0+/, '').length <= 7);
}
function trValidate() {
    const val = id => document.getElementById(id).value.trim();
    const sd = val('trStartDate'), ed = val('trEndDate'), st = val('trStartTime'), et = val('trEndTime');
    if (!sd || !val('trDestination')) return 'Bitte Fahrer, Start-Datum und Ziel angeben.';
    // Ein leeres End-Datum heißt: derselbe Tag
    if ((ed && ed < sd) || ((!ed || ed === sd) && st && et && et < st)) return 'Das Ende der Fahrt liegt vor dem Start.';
    if (['trStartKm', 'trEndKm', 'trDistance'].some(trKmInvalid)) return 'Kilometer bitte als ganze Zahl ab 0 angeben.';
    const sk = val('trStartKm'), ek = val('trEndKm');
    if (sk !== '' && ek !== '' && parseInt(ek, 10) < parseInt(sk, 10)) return 'Tacho Ende liegt unter Tacho Start.';
    return '';
}
function trEditFromRow(el) {
    const r = el.closest('tr');
    trLoadEntry({
        id: r.dataset.id, startdate: r.dataset.startdate, starttime: r.dataset.starttime,
        enddate: r.dataset.enddate, endtime: r.dataset.endtime,
        startpoint: r.dataset.startpoint, destination: r.dataset.destination,
        vehicle: r.dataset.vehicle, reason: r.dataset.reason, km: r.dataset.km,
        startkm: r.dataset.startkm, endkm: r.dataset.endkm, document: r.dataset.document, state: r.dataset.state
    });
    document.getElementById('trFormTitle').scrollIntoView({behavior:'smooth'});
}
document.addEventListener('DOMContentLoaded', function() {
    const c = document.getElementById('trForm');
    c.addEventListener('input', trCheckDirty);
    c.addEventListener('change', trCheckDirty);
    c.addEventListener('submit', function(e) {
        e.preventDefault();
        const err = trValidate();
        if (err) appMsg(err, 'error');
        else appSubmit(this);
    });
    if (!document.getElementById('trId').value) trClear();
});
// Bei /trips/edit: die Fahrt steht gleich im Formular
if (TRIPS_DATA.preload) document.addEventListener('DOMContentLoaded', function() { trLoadEntry(TRIPS_DATA.preload); });
