// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Kontoauszüge hochladen, die Vorschau des Imports zeigen und die gewählten Umsätze übernehmen (pages_transactions.PageTransactions).

['dragenter', 'dragover', 'dragleave', 'drop'].forEach(eventName => {
    document.body.addEventListener(eventName, (e) => {
        e.preventDefault();
        e.stopPropagation();
    }, false);
});

// Die Ablage (#dropZone, #fileInput, #uploadStatus) steht im rechten Bereich, den openEditForm austauscht – danach sind es
// neue Elemente. Darum hängen die Hörer am body (nicht an document: die Schleife oben stoppt die Ereignisse dort) und suchen die Ablage
// bei jedem Ereignis neu; ein Hörer an einem Element ginge mit dem Austausch verloren. Im Demo-Modus fehlen Ablage und Dateiauswahl:
// Die Hörer finden dann nichts und tun nichts.
const dropZoneOf = (e) => {
    const target = e.target && e.target.nodeType === 3 ? e.target.parentElement : e.target;   // ein Textknoten als Ziel: sein Element
    return target && target.closest ? target.closest('#dropZone') : null;
};
document.body.addEventListener('dragenter', (e) => { const zone = dropZoneOf(e); if (zone) zone.classList.add('hover'); });
document.body.addEventListener('dragleave', (e) => { const zone = dropZoneOf(e); if (zone) zone.classList.remove('hover'); });
document.body.addEventListener('drop', (e) => {
    const zone = dropZoneOf(e);
    if (!zone) return;
    zone.classList.remove('hover');
    uploadFiles(e.dataTransfer.files);
});
document.body.addEventListener('change', (e) => {
    if (e.target && e.target.id === 'fileInput') uploadFiles(e.target.files);
});

let currentImportId = null;

// Die Vorschau besteht aus Knoten, nie aus Markup: Was aus Datei oder Datenbank kommt (Dateiname, Empfänger, Zweck, Befund-Schlüssel),
// geht nur über textContent oder dataset in die Seite.
function str(v) { return (v === null || v === undefined) ? '' : String(v); }
function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = str(text);
    return node;
}
function button(cls, text) {
    const node = el('button', 'coloredButton btn-sm ' + cls, text);
    node.type = 'button';
    return node;
}
function clip(v, n) { v = str(v); return v.length > n ? v.substring(0, n) : v; }
function fmtAmount(a) {
    if (a === null || a === undefined || a === '') return '';
    var n = Number(a);
    if (isNaN(n)) return String(a);
    if (n === 0) n = 0;                             // −0 (ein Auszug schreibt „0,00 S“) steht als 0,00 da, nicht als −0,00
    return n.toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' €';
}
// Betrag als Suchtext der Auswahl: deutsch formatiert („1.234,56 €“) und als Zahl („1234.56“) – kein HTML
function amountSearchText(a) {
    if (a === null || a === undefined || a === '') return '';
    var n = Number(a);
    if (isNaN(n)) return String(a);
    return n.toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' € ' + String(n);
}

// Doppel-Uploads verhindern: während Upload/Analyse läuft, weitere
// Datei-Auswahl bzw. Drops ignorieren und den Auswahl-Button sperren.
let uploadBusy = false;
// Knopf, Statusbereich und Dateifeld der Ablage werden bei jedem Gebrauch neu gesucht (siehe oben): Die Maske kann auch während des
// Hochladens wechseln. Fehlt ein Element (Demo-Modus, Maske gerade getauscht), entfällt der Schritt.
function dropZoneButton() {
    const zone = document.getElementById('dropZone');
    return zone ? zone.querySelector('button') : null;
}
function clearUploadStatus() {
    const box = document.getElementById('uploadStatus');
    if (box) box.replaceChildren();
}
function clearPicker() {
    const picker = document.getElementById('fileInput');
    if (picker) picker.value = '';   // gleiche Datei erneut wählbar
}
// Die Karten der Vorschau, die noch niemand importiert hat (eine importierte verschwindet)
function openCards() { return Array.from(document.querySelectorAll('#importPreview [id^="beleg-"]')); }
function uploadFiles(files) {
    if (files.length === 0) return;
    if (uploadBusy) { appMsg('Upload läuft bereits – bitte warten.', 'warn'); return; }
    // Eine neue Vorschau ersetzt die alte: nie unter einem laufenden Import weg, und eine noch nicht importierte nur auf Nachfrage
    if (importBusy) { clearPicker(); appMsg('Ein Import läuft noch – bitte die Datei danach noch einmal hochladen.', 'warn'); return; }
    const open = openCards().length;
    if (open && !confirm((open === 1 ? 'Ein Kontoauszug in der Vorschau ist' : open + ' Kontoauszüge in der Vorschau sind')
                         + ' noch nicht importiert. Der neue Upload ersetzt die Vorschau. Trotzdem hochladen?')) { clearPicker(); return; }
    uploadBusy = true;
    lockPreview();
    const startButton = dropZoneButton();
    if (startButton) startButton.disabled = true;
    const waitBox = document.getElementById('uploadStatus');
    if (waitBox) waitBox.replaceChildren(el('p', '', 'Lade hoch & analysiere ...'));
    const formData = new FormData();
    for (let i = 0; i < files.length; i++) { formData.append('files', files[i]); }
    // Lehnt der Server ab, während der Browser noch sendet, kommt seine Antwort nicht an: Die Kennung im Kopf lässt den Satz
    // seiner Ablehnung nachfragen (appUploadReason). Ohne Satz bleibt es bei der Meldung des Browsers. Gesperrt bleibt die Ablage
    // bis nach der Nachfrage (finally).
    const attempt = appUploadAttempt();
    fetch('/upload_receipts', { method: 'POST', headers: { 'X-Upload-Attempt': attempt }, body: formData })
        .then(r => r.json())
        .then(data => {
            clearUploadStatus();
            if (data.error) { appMsg('Fehler: ' + data.error, 'error'); return; }
            renderPreview(data);
        })
        .catch(err => appUploadReason(attempt).then(reason => {
            clearUploadStatus();
            appMsg('Fehler beim Hochladen: ' + (reason || err), 'error');
        }))
        .finally(() => {
            uploadBusy = false;
            lockPreview();
            const endButton = dropZoneButton();
            if (endButton) endButton.disabled = false;
            clearPicker();
        });
}

// Befund-Schlüssel der Plausibilitätsprüfung (importers/plausibility.py);
// incomplete und ref_differs kommen aus der Vorschau (server/import_preview.py)
var WARN_LABELS = {
    amount: 'Betrag?', date: 'Datum?', daterange: 'Datum weit weg?',
    empty: 'leer', boiler: 'Kopf-/Fußzeile?', huge: 'Betrag zu groß?',
    incomplete: 'ohne Datum/Betrag – wird nicht importiert',
    ref_differs: 'gleiches Datum und gleicher Betrag, aber andere Bankreferenz als die vorhandene Bewegung'
};

// Befunde, die den ganzen Beleg betreffen (BankStatement.warnings)
var FILE_WARN_LABELS = {
    balance: 'Saldo stimmt nicht: Anfangssaldo + Umsätze ≠ Schlusssaldo – Datei prüfen!',
    split_mismatch: 'Einzelbeträge einer Sammelbuchung ergeben nicht den Gesamtbetrag.',
    skipped_status: 'Nicht gebuchte Umsätze wurden übergangen.',
    bad_entry: 'Mindestens ein Umsatz war nicht lesbar und fehlt.',
    no_iban: 'Keine IBAN im Beleg erkannt.',
    no_transactions: 'Keine Umsätze erkannt.',
    foreign_currency: 'Der Auszug lautet nicht auf Euro – seine Umsätze werden nicht importiert.',
    no_balance: 'Anfangs- oder Schlusssaldo nicht gefunden – die Vollständigkeit des Auszugs ist nicht geprüft.',
    unparsed: 'Mindestens eine Zeile des Auszugs ließ sich nicht lesen – Umsätze können fehlen.',
    no_year: 'Das Jahr des Auszugs wurde nicht erkannt – bitte die Buchungsdaten prüfen.',
    parse_error: 'Der Auszug ließ sich nicht vollständig lesen – Umsätze können fehlen.'
};

function statusBadge(status) {
    if (status === 'error') return el('span', 'badge bg-red', 'Konto nicht gefunden');
    if (status === 'warn')  return el('span', 'badge bg-orange', 'Hinweise');
    return el('span', 'badge bg-green', 'OK');
}

// Das Ergebnis eines Uploads zeigen. Kam ein Kontoauszug mit Umsätzen dazu, ersetzt seine Vorschau die alte (deren Datei auf dem Server
// entfällt); sonst bleiben die offenen Karten stehen, darüber steht nur, was mit den Dateien war.
function renderPreview(data) {
    const host = document.getElementById('importPreview');
    const files = data.files || [];
    const others = data.other_files || [];
    const parts = [];

    if (others.length) {
        const box = el('div', 'rectRounded');
        box.id = 'uploadNotes';
        others.forEach(o => {
            if (o.status === 'error' || o.status === 'warning')
                box.append(el('div', 'errorColor', '⚠ ' + str(o.filename) + ': ' + str(o.error)));
            else if (o.status === 'organized')
                box.append(el('div', '', str(o.filename) + ': kein Kontoauszug erkannt, keine Umsätze importiert – abgelegt (' + str(o.path) + ')'));
            else
                box.append(el('div', '', str(o.filename) + ': kein unterstütztes Format, keine Umsätze importiert – abgelegt'));
        });
        parts.push(box);
    }

    if (!files.length) {
        if (others.length) appMsg('Kein Kontoauszug mit Umsätzen erkannt – es wurde nichts importiert.', 'warn');
        if (openCards().length) Array.from(host.childNodes).forEach(node => { if (node.id !== 'uploadNotes') parts.push(node); });
        else discardImport();
        host.replaceChildren(...parts);
        return;
    }
    discardImport();
    currentImportId = data.import_id;

    const importable = files.filter(f => f.status !== 'error').length;
    const head = el('div', 'rectRounded rowWithObjects');
    head.append(el('strong', '', files.length + ' Kontoauszug/-auszüge erkannt'), ' ');
    if (importable > 1) head.append(button('bg-green btnImportAll', 'Alle importieren'), ' ');
    head.append(button('bg-gray btnDismiss', 'Verwerfen'));
    parts.push(head);

    files.forEach(f => { parts.push(renderCard(f)); });
    host.replaceChildren(...parts);
}

function renderCard(f) {
    const fileNo = Number(f.file_index);
    const detId = 'det-' + fileNo;
    const card = el('div', 'rectRounded');
    card.id = 'beleg-' + fileNo;

    const title = el('div');
    title.append(el('strong', '', f.filename), ' ', statusBadge(f.status));
    card.append(title);

    const account = el('div', 'muted');
    account.append((f.bank_code || '') + ' · ' + (f.iban || 'IBAN?') + ' · ' + clip(f.document_date, 10) + ' · Konto: ',
                   f.account_name ? str(f.account_name) : el('span', 'errorColor', 'nicht gefunden'));
    card.append(account);

    card.append(el('div', 'muted', Number(f.total) + ' erkannt · ' + Number(f.new_count) + ' neu · ' +
         Number(f.dup_count) + ' mögliche Duplikate' +
         (f.dup_upload_count ? ' (davon ' + Number(f.dup_upload_count) + ' bereits in anderer Datei dieses Uploads' +
              (f.dup_upload_differs_count ? ', davon ' + Number(f.dup_upload_differs_count) + ' mit abweichendem Text' : '') + ')' : '')));

    (f.warnings || []).forEach(w => {
        card.append(el('div', 'errorColor', '⚠ ' + str(FILE_WARN_LABELS[w] || w)));
    });

    // Befunde der Plausibilitätsprüfung (importers/plausibility.py)
    if (f.problems && f.problems.length) {
        const note = el('div', 'muted');
        note.append(el('em', '', 'Auffällige Buchungen:'));
        card.append(note);
        const problems = el('table');
        f.problems.forEach(p => {
            let tags = [];
            if (p.dup) tags.push(p.dup_source === 'upload'
                ? 'in anderer Datei dieses Uploads' + (p.text_differs ? ' – Text weicht ab, bitte prüfen' : '')
                : 'Duplikat');
            (p.warn || []).forEach(w => tags.push(WARN_LABELS[w] || w));
            const row = el('tr', 'row-open');
            [clip(p.date, 10), clip(p.recipient, 30), clip(p.reference, 40), fmtAmount(p.amount), tags.join(', ')]
                .forEach(text => row.append(el('td', '', text)));
            problems.append(row);
        });
        card.append(problems);
    }

    // Einzelne Umsätze lassen sich nur bei einem gemischt genutzten Konto auswählen (f.selectable, vom Server); sonst gibt es keine Kästchen.
    // Mit Auswahl steht die Liste beim Anzeigen offen – zugeklappt fände man die Kästchen nicht, obwohl der Import-Knopf
    // schon „n ausgewählt“ sagt; der Knopf klappt sie weiter zu und auf.
    const rows = f.transactions || [];
    const chosenAtStart = rows.filter(t => t.importable).length;
    // Verdächtige Duplikate (andere Bankreferenz, ``forceable``) lassen sich doch importieren: ein Kästchen je Zeile, nie vorab angehakt – mit ihnen steht die Liste offen, auch ohne Auswahl.
    const hasForce = rows.some(t => t.forceable);
    const toggle = button('bg-gray btnToggleDet', f.selectable ? 'Umsätze auswählen' : 'Alle Einzelbuchungen');
    toggle.dataset.target = detId;
    card.append(toggle);
    const det = el('div');
    det.id = detId;
    if (!hasForce && !f.selectable) det.style.display = 'none';
    card.append(det);
    if (f.selectable) {
        const tools = el('div', 'rowWithObjects');
        const search = el('input', 'selSearch');
        search.type = 'search';
        search.dataset.idx = fileNo;
        search.setAttribute('placeholder', 'Suchen in Datum, Empfänger, Zweck, Betrag');
        search.setAttribute('aria-label', 'Umsätze durchsuchen');
        const selAll = button('bg-gray btnSelAll', 'Alle');
        selAll.dataset.idx = fileNo;
        const selNone = button('bg-gray btnSelNone', 'Keine');
        selNone.dataset.idx = fileNo;
        const count = el('span', 'muted', chosenAtStart + ' von ' + chosenAtStart + ' ausgewählt');
        count.id = 'selcount-' + fileNo;
        tools.append(search, selAll, selNone, count);
        det.append(tools);
    } else if (f.status !== 'error') {
        det.append(el('div', 'muted hint', 'Einzelne Umsätze auswählen: in den Stammdaten des Bankkontos den Haken „Reines Geschäftskonto“ entfernen.'));
    }
    const table = el('table', f.selectable ? 'selTable' : '');
    const header = el('tr');
    if (f.selectable) header.append(el('th', 'selCell'));
    ['Datum', 'Empfänger', 'Zweck', 'Betrag'].forEach(name => header.append(el('th', '', name)));
    if (hasForce) header.append(el('th'));
    table.append(header);
    rows.forEach(t => {
        const row = el('tr');
        if (f.selectable) {
            row.className = 'selRow' + (t.importable ? '' : ' row-open');
            row.dataset.hay = [t.date, t.recipient, t.reference, amountSearchText(t.amount)].join(' ').toLowerCase();
            const box = el('input', 'selBox');
            box.type = 'checkbox';
            box.dataset.idx = fileNo;
            box.dataset.i = Number(t.index);
            if (t.importable) box.checked = true; else box.disabled = true;
            const boxCell = el('td', 'selCell');
            boxCell.append(box);
            row.append(boxCell, el('td', '', t.date), el('td', '', t.recipient), el('td', '', t.reference), el('td', '', fmtAmount(t.amount)));
        } else {
            if (t.dup) row.className = 'row-open';
            row.append(el('td', '', clip(t.date, 10)), el('td', '', clip(t.recipient, 30)), el('td', '', clip(t.reference, 40)),
                       el('td', '', fmtAmount(t.amount)));
        }
        if (hasForce) {
            const forceCell = el('td');
            if (t.forceable) {
                const force = el('input', 'forceBox');
                force.type = 'checkbox';
                force.dataset.idx = fileNo;
                force.dataset.i = Number(t.index);
                const label = el('label');
                label.append(force, ' trotzdem importieren');
                forceCell.append(label);
            }
            row.append(forceCell);
        }
        table.append(row);
    });
    det.append(table);

    if (f.status === 'error') {
        card.append(el('div', 'errorColor', 'Import nicht möglich – Bankkonto zu dieser IBAN anlegen.'));
    } else {
        const importButton = button('bg-green btnImportBeleg', 'Importieren (' +
            (f.selectable ? chosenAtStart + ' ausgewählt' : Number(f.new_count) + ' neu') + ')');
        importButton.id = 'btnimp-' + fileNo;
        importButton.dataset.idx = fileNo;
        if (hasForce && !f.selectable) importButton.dataset.new = Number(f.new_count);
        const importRow = el('div');
        importRow.append(importButton);
        card.append(importRow);
    }
    return card;
}

document.addEventListener('click', function(e) {
    const tgl = e.target.closest('.btnToggleDet');
    if (tgl) { const d = document.getElementById(tgl.dataset.target); if (d) d.style.display = (d.style.display === 'none' ? 'block' : 'none'); return; }
    const imp = e.target.closest('.btnImportBeleg');
    if (imp) { importBeleg(imp.dataset.idx); return; }
    if (e.target.closest('.btnImportAll')) { importAll(); return; }
    if (e.target.closest('.btnDismiss')) { dismissPreview(); return; }
    const selAll = e.target.closest('.btnSelAll');
    if (selAll) { setSelection(selAll.dataset.idx, true); return; }
    const selNone = e.target.closest('.btnSelNone');
    if (selNone) { setSelection(selNone.dataset.idx, false); return; }
});
document.addEventListener('change', function(e) {
    const box = e.target.closest ? e.target.closest('.selBox') : null;
    if (box) updateSelection(box.dataset.idx);
    const forceBox = e.target.closest ? e.target.closest('.forceBox') : null;
    if (forceBox) updateForce(forceBox.dataset.idx);
});
document.addEventListener('input', function(e) {
    const search = e.target.closest ? e.target.closest('.selSearch') : null;
    if (search) filterRows(search.dataset.idx, search.value);
});

// Auswahl einzelner Umsätze (nur Karten mit Kästchen = gemischt genutztes Konto): Der Stand liegt in den Kästchen.
// Alle/Keine wirken auf die sichtbaren (nicht weggefilterten), auswählbaren Zeilen.
function selectionOf(idx) {
    const boxes = document.querySelectorAll('#det-' + idx + ' .selBox');
    if (!boxes.length) return null;       // Karte ohne Auswahl: der Beleg wird ganz importiert
    const chosen = [];
    boxes.forEach(b => { if (b.checked) chosen.push(Number(b.dataset.i)); });
    return chosen;
}
function updateSelection(idx) {
    const boxes = document.querySelectorAll('#det-' + idx + ' .selBox');
    if (!boxes.length) return;
    let n = 0, m = 0;
    boxes.forEach(b => { if (!b.disabled) { m++; if (b.checked) n++; } });
    const forced = forceOf(idx).length;
    const count = document.getElementById('selcount-' + idx);
    if (count) count.textContent = n + ' von ' + m + ' ausgewählt';
    const btn = document.getElementById('btnimp-' + idx);
    if (btn) { btn.textContent = 'Importieren (' + n + ' ausgewählt' + (forced ? ', ' + forced + ' trotzdem' : '') + ')'; btn.disabled = importBusy || uploadBusy || n + forced === 0; }
}
// Verdächtige Duplikate (andere Bankreferenz): die Positionen, deren Kästchen „trotzdem importieren“ angehakt ist – das Feld ``force`` des Imports
function forceOf(idx) {
    const chosen = [];
    document.querySelectorAll('#det-' + idx + ' .forceBox').forEach(b => { if (b.checked) chosen.push(Number(b.dataset.i)); });
    return chosen;
}
// Eine Karte ohne Auswahl, aber mit verdächtigen Zeilen: Der Knopf nennt die angehakten (die Zahl der neuen steht am Knopf)
function updateForce(idx) {
    if (document.querySelectorAll('#det-' + idx + ' .selBox').length) { updateSelection(idx); return; }
    const btn = document.getElementById('btnimp-' + idx);
    if (!btn || btn.dataset.new === undefined) return;
    const forced = forceOf(idx).length;
    btn.textContent = 'Importieren (' + btn.dataset.new + ' neu' + (forced ? ', ' + forced + ' trotzdem' : '') + ')';
}
function setSelection(idx, checked) {
    document.querySelectorAll('#det-' + idx + ' .selRow:not(.selHidden) .selBox:not(:disabled)')
        .forEach(b => { b.checked = checked; });
    updateSelection(idx);
}
function filterRows(idx, query) {
    const words = String(query).toLowerCase().split(' ').filter(w => w);
    document.querySelectorAll('#det-' + idx + ' .selRow').forEach(r => {
        const hay = r.dataset.hay || '';
        r.classList.toggle('selHidden', !words.every(w => hay.includes(w)));
    });
}

// Während ein Import oder ein Upload läuft, alle Import-/Verwerfen-Buttons sperren – Doppelklicks lösen sonst parallele Requests und
// Fehlermeldungen aus, und ein Upload tauscht die Vorschau aus.
let importBusy = false;
function lockPreview() {
    const busy = importBusy || uploadBusy;
    document.querySelectorAll('.btnImportBeleg, .btnImportAll, .btnDismiss')
        .forEach(b => { b.disabled = busy; });
    if (!busy) document.querySelectorAll('.btnImportBeleg').forEach(b => updateSelection(b.dataset.idx));
}
function setImportBusy(busy) {
    importBusy = busy;
    lockPreview();
}

function postImport(params) {
    const body = new URLSearchParams();
    body.append('import_id', currentImportId);
    if (params.file_index !== undefined) body.append('file_index', params.file_index);
    if (params.selection && Object.keys(params.selection).length) body.append('selection', JSON.stringify(params.selection));
    if (params.force && Object.keys(params.force).length) body.append('force', JSON.stringify(params.force));
    return fetch('/confirm_transactions', { method: 'POST', headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: body }).then(r => r.json());
}

function importBeleg(idx) {
    if (importBusy || uploadBusy) return;
    setImportBusy(true);
    const chosen = selectionOf(idx);
    const forced = forceOf(idx);
    postImport({ file_index: idx, selection: chosen === null ? null : { [idx]: chosen }, force: forced.length ? { [idx]: forced } : null }).then(data => {
        if (!data.ok) { appMsg('Fehler: ' + (data.error || 'Import fehlgeschlagen'), 'error'); return; }
        const res = (data.results || [])[0] || {};
        if (res.account_found === false) { appMsg(res.error || 'Konto nicht gefunden', 'error'); return; }
        appMsg(res.inserted + ' neu importiert'
               + (res.forced ? ' (davon ' + res.forced + ' trotzdem importiert)' : '')
               + (res.skipped ? ', ' + res.skipped + ' Duplikate übersprungen'
                    + (res.skipped_upload ? ' (davon ' + res.skipped_upload + ' aus anderer Datei dieses Uploads)' : '') : '')
               + (res.text_updated ? ', ' + res.text_updated + ' Texte vervollständigt' : '')
               + (res.skipped_invalid ? ', ' + res.skipped_invalid + ' ohne Datum/Betrag nicht importiert' : '')
               + (res.skipped_unselected ? ', ' + res.skipped_unselected + ' nicht ausgewählt' : ''), 'success');
        const card = document.getElementById('beleg-' + idx);
        if (card) card.remove();
        refreshTable();
    }).catch(err => appMsg('Fehler beim Import: ' + err, 'error'))
      .finally(() => setImportBusy(false));
}

function importAll() {
    if (importBusy || uploadBusy) return;
    setImportBusy(true);
    const selection = {};
    const force = {};
    document.querySelectorAll('.btnImportBeleg').forEach(b => {
        const chosen = selectionOf(b.dataset.idx);
        if (chosen !== null) selection[b.dataset.idx] = chosen;
        const forced = forceOf(b.dataset.idx);
        if (forced.length) force[b.dataset.idx] = forced;
    });
    postImport({ selection: selection, force: force }).then(data => {
        if (!data.ok) { appMsg('Fehler: ' + (data.error || 'Import fehlgeschlagen'), 'error'); return; }
        let ins = 0, skip = 0, skipUp = 0, invalid = 0, failed = 0, txtUpd = 0, unsel = 0, forcedCount = 0;
        (data.results || []).forEach(r => { ins += r.inserted || 0; skip += r.skipped || 0; skipUp += r.skipped_upload || 0; invalid += r.skipped_invalid || 0; unsel += r.skipped_unselected || 0; txtUpd += r.text_updated || 0; forcedCount += r.forced || 0; if (r.account_found === false) failed++; });
        appMsg(ins + ' neu importiert' + (forcedCount ? ' (davon ' + forcedCount + ' trotzdem importiert)' : '') + (skip ? ', ' + skip + ' Duplikate'
                    + (skipUp ? ' (davon ' + skipUp + ' aus anderer Datei dieses Uploads)' : '') : '')
               + (txtUpd ? ', ' + txtUpd + ' Texte vervollständigt' : '')
               + (invalid ? ', ' + invalid + ' ohne Datum/Betrag nicht importiert' : '')
               + (unsel ? ', ' + unsel + ' nicht ausgewählt' : '')
               + (failed ? ', ' + failed + ' ohne Konto' : ''), failed ? 'warn' : 'success');
        dismissPreview();
        refreshTable();
    }).catch(err => appMsg('Fehler beim Import: ' + err, 'error'))
      .finally(() => setImportBusy(false));
}

// Die Datei der Vorschau auf dem Server entfernen (die Antwort ist gleichgültig: Fehlt sie, ist sie schon weg)
function discardImport() {
    if (currentImportId) {
        fetch('/import/discard', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                  body: JSON.stringify({importId: currentImportId})}).catch(() => {});
    }
    currentImportId = null;
}
function dismissPreview() {
    discardImport();
    document.getElementById('importPreview').replaceChildren();
}

function refreshTable() {
    fetch(window.location.href).then(r => r.text()).then(html => {
        const doc = new DOMParser().parseFromString(html, 'text/html');
        const fresh = doc.getElementById('transactionsTable');
        const cur = document.getElementById('transactionsTable');
        if (fresh && cur) cur.innerHTML = fresh.innerHTML;
        filterTransactions();
        // Nach einem Import stehen auch die Vorschläge „Zahlungseingänge zu offenen Rechnungen“ neu da (der Kasten steht außerhalb der Tabelle)
        const freshSuggest = doc.getElementById('paySuggest');
        const curSuggest = document.getElementById('paySuggest');
        if (freshSuggest && curSuggest) curSuggest.innerHTML = freshSuggest.innerHTML;
    });
}
