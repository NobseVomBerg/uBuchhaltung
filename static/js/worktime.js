// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Seite Arbeitszeiten (pages_worktime.PageWorkTimes): Eintrag in das Formular laden, Vorlage des letzten Eintrags, Stunden rechnen, Pause, Arbeitsort,
// Stundenzettel als PDF und ZIP. WT_DATA sind die Daten der Seite.

const WT_DATA = JSON.parse(document.getElementById('worktime_data').textContent);
// Was die App selbst einsetzt, weicht dem Nutzer, nie umgekehrt: Was er im laufenden Eintrag angefasst hat (Namen der Felder), füllt die Vorlage nicht,
// und der Wechsel der Art leert es nicht.
let wtTouched = new Set();
function wtIsWork() { return document.getElementById('wtKind').value === 'work'; }
// Der geladene Eintrag behält seinen Ort, solange Auswahl und Kunde dieselben sind – auch nach einem Umzug (dieselbe Regel wie _wt_resolve_city auf dem Server)
let wtStored = null;            // {customer, mode, city} des geladenen Eintrags, bei einem neuen null
let wtFreePlace = '';           // der Ort unter „Sonstiger“ (eingetragen, gespeichert oder aus der Vorlage): Er kommt wieder, wenn die Auswahl zurückkehrt
function wtSetLocCity() {
    const mode = document.querySelector('input[name="location_mode"]:checked').value;
    const cid = document.getElementById('wtCustomer').value;
    const city = document.getElementById('wtLocCity');
    city.readOnly = mode !== 'other';
    if (mode === 'other') { if (wtFreePlace) city.value = wtFreePlace; return; }
    const kept = wtStored && wtStored.city && wtStored.mode === mode && (mode === 'own' || wtStored.customer === cid);
    city.value = kept ? wtStored.city : (mode === 'own' ? WT_DATA.ownCity : WT_DATA.customerCity[cid]) || '';
}
function wtOnLocModeChange() { wtSetLocCity(); }
function wtOnCustomerChange() {
    wtTouched.add('customer_id');
    wtOnDateChange();           // ein freier Ort der Vorlage gehört zu ihrem Kunden
    const mode = document.querySelector('input[name="location_mode"]:checked').value;
    if (mode === 'customer') wtSetLocCity();
}
function wtOnKindChange() {
    // Zeiten, Pause und Arbeitsort gehören nur zur Arbeit: Gesperrte Felder werden nicht mitgeschickt
    const work = wtIsWork();
    ['wtStart','wtEnd','wtPause','wtPauseText','wtLocCity'].forEach(id => document.getElementById(id).disabled = !work);
    document.querySelectorAll('input[name="location_mode"]').forEach(radio => { radio.disabled = !work; });
    wtUpdateHours();
    if (!work) {
        document.getElementById('wtHoursPreview').textContent = '0,00';
        document.getElementById('wtNextDayHint').textContent = '';
    }
}
// Urlaub, Krank und Feiertag ohne Kunden stehen auf jedem Stundenzettel, mit einem nur auf seinem. Wird aus Arbeit so ein Tag, fällt darum der Kunde weg, den
// der Nutzer nicht selbst gewählt hat (Vorlage, Auswahl der Kopfzeile, geladener Arbeitstag) – zurück zur Arbeit steht er wieder da.
let wtWasWork = true, wtLeftCustomer = '';
function wtOnKindChosen() {
    const customer = document.getElementById('wtCustomer');
    const chosen = wtTouched.has(customer.name);
    if (wtWasWork && !wtIsWork() && !chosen) { wtLeftCustomer = customer.value; customer.value = ''; }
    if (!wtWasWork && wtIsWork() && !chosen && !customer.value) customer.value = wtLeftCustomer;
    wtWasWork = wtIsWork();
    wtOnKindChange(); wtSetLocCity();
    wtOnDateChange();           // die Art vor dem Datum gewählt: Die Vorlage kommt erst mit der Arbeit
}
function wtClockMinutes(value) {
    // 'HH:MM' → Minuten seit Mitternacht, sonst null (wie compute_minutes auf dem Server)
    const m = /^([0-9]{1,2}):([0-9]{2})$/.exec(value);
    if (!m) return null;
    const h = parseInt(m[1], 10), min = parseInt(m[2], 10);
    return (h > 23 || min > 59) ? null : h * 60 + min;
}
function wtUpdateHours() {
    const s = wtClockMinutes(document.getElementById('wtStart').value);
    const e = wtClockMinutes(document.getElementById('wtEnd').value);
    let p = parseInt(document.getElementById('wtPause').value || '0', 10);
    if (!(p > 0)) p = 0;
    let minutes = 0;
    if (s !== null && e !== null) {
        // Ende vor Beginn: Der Eintrag endet am Folgetag; Ende = Beginn sind 0 Minuten
        minutes = Math.max(0, (e < s ? e + 1440 : e) - s - p);
    }
    document.getElementById('wtHoursPreview').textContent = (minutes / 60).toFixed(2).replace('.', ',');
    const hint = document.getElementById('wtNextDayHint');
    if (hint) hint.textContent = (s !== null && e !== null && e < s) ? '(Ende am Folgetag)' : '';
}
function wtPauseMinutesFromText(txt) {
    // Summiert alle Zeitbereiche, z.B. "12:00-12:30" oder "10-10.15, 12:00-12:30" (dieselbe Regel wie _wt_pause_minutes_from_text auf dem Server)
    let total = 0;
    const re = /(\d{1,2})(?:[:.](\d{2}))?\s*(?:-|–|bis)\s*(\d{1,2})(?:[:.](\d{2}))?/g;
    let m;
    while ((m = re.exec(txt)) !== null) {
        const s = parseInt(m[1], 10) * 60 + (m[2] ? parseInt(m[2], 10) : 0);
        const e = parseInt(m[3], 10) * 60 + (m[4] ? parseInt(m[4], 10) : 0);
        if (e > s) total += (e - s);
    }
    return total;
}
function wtOnPauseText() {
    // Pausentext automatisch in Minuten umrechnen (Anforderung 5)
    const txt = document.getElementById('wtPauseText').value;
    const min = wtPauseMinutesFromText(txt);
    if (min > 0) document.getElementById('wtPause').value = min;
    wtUpdateHours();
}
function wtOnPauseMinutes() {
    // Von Hand geänderte Minuten gelten: Ein Pausentext, der andere ergibt, passt nicht mehr dazu – und der Server rechnete aus ihm
    const text = document.getElementById('wtPauseText');
    const min = wtPauseMinutesFromText(text.value);
    if (min > 0 && min !== (parseInt(document.getElementById('wtPause').value, 10) || 0)) {
        text.value = '';
        appMsg('Das Feld „Pausen“ ist geleert: Es gelten die Minuten.', 'info');
    }
    wtUpdateHours();
}
function wtOpenPdf() {
    let url = WT_DATA.pdfBase;      // trägt Person, Zeitraum und – wenn gesetzt – den Kundenfilter
    // alle Schalter sind beim Laden an; die Adresse nennt immer alle (der Server druckt nur, was sie verlangt)
    url += '&notes=' + (document.getElementById('wtPdfNotes').checked ? '1' : '0');
    url += '&location=' + (document.getElementById('wtPdfLocation').checked ? '1' : '0');
    url += '&empty=' + (document.getElementById('wtPdfEmptyDays').checked ? '1' : '0');
    // PDF inline in neuem Tab anzeigen (statt die Seite zu ersetzen)
    window.open(url + '&inline=1', '_blank');
}
function wtOpenZip() {
    let url = WT_DATA.zipBase;      // trägt Person und Zeitraum, nie den Kundenfilter: Das ZIP hat je Kunde einen Zettel
    url += '&notes=' + (document.getElementById('wtPdfNotes').checked ? '1' : '0');
    url += '&location=' + (document.getElementById('wtPdfLocation').checked ? '1' : '0');
    url += '&empty=' + (document.getElementById('wtPdfEmptyDays').checked ? '1' : '0');
    // holen und speichern (appDownload): Die Seite bleibt stehen, eine Ablehnung (keine Arbeitszeiten im Zeitraum) steht als Meldung da
    appDownload(url);
}
function wtSetMode(mode) {
    const r = document.querySelector('input[name="location_mode"][value="'+mode+'"]');
    if (r) r.checked = true;
}
// state ist der Änderungsstand des geladenen Eintrags (server/masks.py): Hat ihn ein anderes Fenster inzwischen geändert, lehnt der Server das Speichern ab. Ein neuer hat keinen.
function wtResetFormChrome(isNew, state) {
    const form = document.getElementById('wtForm');
    form.action = isNew ? '/worktime/add' : '/worktime/update';
    form.elements['loaded_state'].value = state || '';
    document.getElementById('wtFormTitle').textContent = isNew ? 'Neuer Eintrag' : 'Eintrag bearbeiten';
}
// ── Dirty-Erkennung: Speichern/Abbrechen nur bei Änderungen einblenden ────
let wtBaseline = '';
function wtSnapshot() {
    const mode = (document.querySelector('input[name="location_mode"]:checked')||{}).value || '';
    return entryState('wt', ['Id', 'Date', 'Kind', 'Customer', 'Start', 'End', 'Pause', 'LocCity', 'Note', 'PauseText']) + '|' + mode;
}
function wtSetBaseline() { wtBaseline = wtSnapshot(); }
function wtCheckDirty() { entryButtons('wt', wtSnapshot() !== wtBaseline); }
// Wie „Als neu kopieren“ der Rechnung: Der geladene Eintrag wird zur Vorlage eines neuen. Alle Angaben bleiben, das Datum
// ist das von heute; gespeichert wird nichts, bevor der Nutzer „Speichern“ wählt. Der Ausgangseintrag bleibt, wie er ist.
let wtIsCopy = false;
function wtCopyAsNew() {
    if (!document.getElementById('wtId').value) return;
    document.getElementById('wtId').value = '';
    document.getElementById('wtDate').value = WT_DATA.today;
    wtResetFormChrome(true);
    document.getElementById('wtFormTitle').textContent = 'Neuer Eintrag (Kopie)';
    wtIsCopy = true;            // die Vorlage des letzten Eintrags füllt eine Kopie nicht auf (wtOnDateChange)
    wtBaseline = '';            // gilt als geändert: „Speichern“ bleibt sichtbar
    wtStored = null; wtSetLocCity();    // ein neuer Eintrag bekommt den Ort, den der Kunde heute hat …
    wtOnPauseText(); wtOnKindChange();  // … und die Minuten, die sein Pausentext nennt: So rechnet ihn der Server
    wtCheckDirty();
    document.getElementById('wtDate').focus();
}
function wtCancel() {
    // Abbrechen → Formular leeren (zurück zum leeren Neu-Zustand)
    wtClear();
}
function wtClear() {
    // Formular vollständig leeren (neuer Eintrag, ohne Vorlage)
    wtIsCopy = false;
    wtTouched = new Set(); wtStored = null; wtFreePlace = ''; wtWasWork = true; wtLeftCustomer = '';
    document.getElementById('wtId').value = '';
    document.getElementById('wtDate').value = '';
    document.getElementById('wtKind').value = 'work';
    // bei gesetztem Kundenfilter gehört ein neuer Eintrag zu diesem Kunden
    document.getElementById('wtCustomer').value = WT_DATA.filterCustomer || '';
    document.getElementById('wtStart').value = '';
    document.getElementById('wtEnd').value = '';
    document.getElementById('wtPause').value = 0;
    document.getElementById('wtPauseText').value = '';
    document.getElementById('wtNote').value = '';
    wtSetMode('customer');
    wtOnKindChange(); wtSetLocCity(); wtUpdateHours();
    wtResetFormChrome(true);
    wtSetBaseline(); wtCheckDirty();
}
function wtApplyTemplate() {
    // Vorlage (letzter Arbeitseintrag), nur für Arbeit: in die leeren Felder, die der Nutzer nicht angefasst hat – auch nicht, um sie zu leeren
    const t = WT_DATA.template;
    if (!t || !wtIsWork()) return;
    const field = id => document.getElementById(id);
    const free = id => !wtTouched.has(field(id).name);
    const fill = (id, value) => { if (free(id) && !field(id).value) field(id).value = value || ''; };
    // bei Filter „ohne Kunde“ bleibt der Kunde leer – der neue Eintrag verschwände sonst nach dem Speichern aus der Liste
    if (!WT_DATA.filterNoCustomer) fill('wtCustomer', t.customer);
    fill('wtStart', t.start);
    fill('wtEnd', t.end);
    if (free('wtPause') && free('wtPauseText')) {      // Minuten und Text der Pause gehören zusammen; nennt der Text welche, gelten sie
        field('wtPause').value = t.pause || 0;
        field('wtPauseText').value = t.pausetext || '';
        wtOnPauseText();
    }
    if (!wtTouched.has('location_mode') && free('wtLocCity')) {
        // ein frei eingetragener Ort gilt nur für den Kunden der Vorlage, für einen anderen dessen Ort
        const foreign = t.locmode === 'other' && field('wtCustomer').value !== (t.customer || '');
        wtSetMode(foreign ? 'customer' : t.locmode || 'customer');
        wtFreePlace = t.locmode === 'other' && !foreign ? t.loccity || '' : '';
        field('wtLocCity').value = wtFreePlace;
    }
    wtSetLocCity(); wtUpdateHours();
}
function wtOnDateChange() {
    // Vorlage nur bei NEUEM Eintrag und erst nach Datumseingabe (Anforderung 1.1)
    // … und nie bei einer Kopie: Sie trägt die Angaben ihres Ausgangseintrags, auch die leeren
    if (!wtIsCopy && !document.getElementById('wtId').value && document.getElementById('wtDate').value) {
        wtApplyTemplate();
    }
    wtCheckDirty();
}
function wtNewForDay(dateStr) {
    // Schnell-Anlegen für einen konkreten Tag (Vorlage sofort anwenden)
    wtClear();
    document.getElementById('wtDate').value = dateStr;
    wtApplyTemplate();
    wtCheckDirty();
    document.getElementById('wtFormTitle').scrollIntoView({behavior:'smooth'});
}
function wtLoadEntry(d) {
    wtIsCopy = false;
    wtTouched = new Set(d.kind !== 'work' && d.customer ? ['customer_id'] : []);        // der Kunde einer gespeicherten Abwesenheit ist gewählt
    wtLeftCustomer = ''; wtWasWork = d.kind === 'work';
    wtStored = {customer: d.customer || '', mode: d.locmode || 'customer', city: d.loccity || ''};
    wtFreePlace = d.locmode === 'other' ? d.loccity || '' : '';
    document.getElementById('wtId').value = d.id;
    document.getElementById('wtDate').value = d.date;
    document.getElementById('wtKind').value = d.kind;
    document.getElementById('wtCustomer').value = d.customer || '';
    document.getElementById('wtStart').value = d.start || '';
    document.getElementById('wtEnd').value = d.end || '';
    document.getElementById('wtPause').value = d.pause || 0;
    document.getElementById('wtPauseText').value = d.pausetext || '';
    wtSetMode(d.locmode || 'customer');
    // eine Notiz vom Handy kann mehrere Zeilen haben: Dieses Feld ließe die Umbrüche weg und klebte die Wörter zusammen
    document.getElementById('wtNote').value = (d.note || '').replace(/\s*[\r\n]+\s*/g, ' ');
    wtOnKindChange();
    // bei 'other' den gespeicherten Ort übernehmen, sonst aus Modus ableiten
    if ((d.locmode||'customer') === 'other') {
        document.getElementById('wtLocCity').readOnly = false;
        document.getElementById('wtLocCity').value = d.loccity || '';
    } else { wtSetLocCity(); }
    wtResetFormChrome(false, d.state);
    wtSetBaseline(); wtCheckDirty();
}
function wtEditFromRow(el) {
    const r = el.closest('tr');
    wtLoadEntry({
        id: r.dataset.id, date: r.dataset.date, kind: r.dataset.kind,
        customer: r.dataset.customer, start: r.dataset.start, end: r.dataset.end,
        pause: r.dataset.pause, locmode: r.dataset.locmode,
        loccity: r.dataset.loccity, note: r.dataset.note, pausetext: r.dataset.pausetext, state: r.dataset.state
    });
    document.getElementById('wtFormTitle').scrollIntoView({behavior:'smooth'});
}
// Ausgangszustand, und jede Eingabe merken
document.addEventListener('DOMContentLoaded', function() {
    const c = document.getElementById('wtForm');
    const changed = event => {
        wtTouched.add(event.target.name);
        if (event.target.id === 'wtLocCity') wtFreePlace = event.target.value;
        wtCheckDirty();
    };
    c.addEventListener('input', changed);
    c.addEventListener('change', changed);
    c.addEventListener('submit', function(event) { event.preventDefault(); appSubmit(this); });
    if (!document.getElementById('wtId').value) wtClear();
});
// Bei /worktime/edit: der Eintrag steht gleich im Formular
if (WT_DATA.preload) document.addEventListener('DOMContentLoaded', function() { wtLoadEntry(WT_DATA.preload); });
