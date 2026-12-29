// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Belege hochladen und lesen (pages_receipts.PageReceipts) – beides gibt es nur außerhalb des Demo-Modus. Mehrere Belege liest readReceipts nacheinander: der Knopf über der
// Liste und der Upload (showUploadResult) rufen es auf. Was auf der Seite erscheint, geht nur über textContent.

// Prevent default browser behavior for drag and drop on entire page
['dragenter', 'dragover', 'dragleave', 'drop'].forEach(eventName => {
    document.body.addEventListener(eventName, (e) => {
        e.preventDefault();
        e.stopPropagation();
    }, false);
});

const dropZone = document.getElementById('dropZone');
const fileInput = document.getElementById('fileInput');
const uploadStatus = document.getElementById('uploadStatus');
const UPLOAD_BUSY = 'Gerade werden Belege hochgeladen oder gelesen – bitte warten.';
let uploadBusy = false;
let uploadSending = false;

// Ein Upload zurzeit, vom Abschicken bis zum Ende des Lesens: Danach lädt die Seite neu oder öffnet den Beleg und bräche einen zweiten
// Upload ab, ohne dass es jemand sieht. Frei wird die Ablage darum nur, wenn die Seite stehen bleibt.
// autocomplete="off" am Knopf: Sonst merkt sich Firefox „gesperrt“ über das Neuladen hinweg.
function setUploadBusy(busy) {
    uploadBusy = busy;
    document.getElementById('fileButton').disabled = busy;
    if (!busy) fileInput.value = '';               // dieselbe Datei lässt sich noch einmal wählen
}
// Wer die Seite verlässt, während die Dateien noch unterwegs sind, wird gefragt. Kommt sie über „Zurück“ gesperrt wieder, lädt sie neu.
window.addEventListener('beforeunload', (e) => { if (uploadSending) { e.preventDefault(); e.returnValue = ''; } });
window.addEventListener('pageshow', (e) => { if (e.persisted && uploadBusy) location.reload(); });

// Drag & Drop Events
dropZone.addEventListener('dragenter', (e) => {
    e.preventDefault();
    e.stopPropagation();
    dropZone.classList.add('hover');
});

dropZone.addEventListener('dragover', (e) => {
    e.preventDefault();
    e.stopPropagation();
});

dropZone.addEventListener('dragleave', (e) => {
    e.preventDefault();
    e.stopPropagation();
    dropZone.classList.remove('hover');
});

dropZone.addEventListener('drop', (e) => {
    e.preventDefault();
    e.stopPropagation();
    dropZone.classList.remove('hover');
    const files = e.dataTransfer.files;
    uploadFiles(files);
});

// File Input Change
fileInput.addEventListener('change', (e) => {
    uploadFiles(e.target.files);
});

// Was der Server antwortet (Dateinamen, Fehlertexte), sind Daten und kein HTML:
// nur als Text einsetzen, nie als Markup.
function addUploadNote(text, cssClass) {
    const note = document.createElement('p');
    if (cssClass) note.className = cssClass;
    note.textContent = text;
    uploadStatus.appendChild(note);
}

function showUploadStatus(text, cssClass) {
    uploadStatus.textContent = '';
    addUploadNote(text, cssClass);
}

// Das Datum eines angelegten Belegs als TT.MM.JJJJ – nur, wenn die Antwort ein ISO-Datum nennt, sonst null.
function germanDate(iso) {
    if (typeof iso !== 'string' || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(iso)) return null;
    return iso.slice(8) + '.' + iso.slice(5, 7) + '.' + iso.slice(0, 4);
}

// Das Ergebnis steht je Datei als Text da (Beleg angelegt, darunter das Datum mit seiner Herkunft und ein Hinweis – oder der
// Fehler). Ein Datum, das sich nicht aus der Datei lesen ließ (eingesetzt ist der Tag des Uploads), ist eine Warnung. Danach
// werden die angelegten Belege gelesen (readReceipts, Fortschritt über der Liste; der Upload selbst liest nie); die Meldungen
// bleiben stehen. Die Liste lädt nur neu, wenn es keinen Fehler, keinen Hinweis und keine Warnung gab – sonst verschwände die
// Meldung, bevor jemand sie liest; dann holt ein Knopf die Liste. Wurde genau EINE Datei hochgeladen und ist sie ohne Hinweis
// angelegt, öffnet sich nach dem Lesen ihr Beleg: Datum und Nummer sind gleich zu prüfen (die Seite des Belegs sagt, woher das
// Datum stammt).
function showUploadResult(response, data) {
    if (!response.ok || data === null || data.error || data.success === false) {
        setUploadBusy(false);
        showUploadStatus('Fehler beim Hochladen: ' + (data && data.error ? data.error
            : 'Der Server hat die Anfrage abgelehnt (Status ' + response.status + ').'), 'errorColor');
        return;
    }
    uploadStatus.textContent = '';
    let problem = false;
    const created = [];
    (data.files || []).forEach(entry => {
        if (entry.status === 'created') {
            addUploadNote('✓ ' + entry.filename + ' – Beleg ' + (entry.number ? entry.number + ' ' : '') + 'angelegt');
            if (typeof entry.id === 'number') created.push(entry.id);
            const day = germanDate(entry.date);
            if (day && entry.dateRead) {
                addUploadNote('Datum aus der Datei (' + day + ')');
            } else if (day) {
                problem = true;
                addUploadNote('Datum nicht erkannt – Tag des Uploads eingesetzt (' + day + ')', 'warnColor');
            }
            if (entry.hint) {
                problem = true;
                addUploadNote(entry.hint, 'warnColor');
            }
        } else {
            problem = true;
            addUploadNote('✗ ' + entry.filename + ': ' + entry.error, 'errorColor');
        }
    });
    const afterwards = () => {
        if (problem) {
            setUploadBusy(false);
            const refresh = document.createElement('button');
            refresh.type = 'button';
            refresh.className = 'coloredButton btn-sm bg-gray';
            refresh.textContent = 'Liste aktualisieren';
            refresh.addEventListener('click', () => location.reload());
            uploadStatus.appendChild(refresh);
        } else {
            setTimeout(() => location.reload(), 3000);
        }
    };
    const files = data.files || [];
    const single = files.length === 1 && files[0].status === 'created' && typeof files[0].id === 'number' && !files[0].hint
        ? files[0] : null;
    const openReceipt = () => {
        location.href = '/receipts/edit?id=' + encodeURIComponent(single.id) + '&uploaded=1&date_read=' + (single.dateRead ? '1' : '0');
    };
    if (created.length) readReceipts(created, single ? openReceipt : afterwards);
    else afterwards();
}

function uploadFiles(files) {
    if (files.length === 0) return;
    if (uploadBusy) { appMsg(UPLOAD_BUSY, 'warn'); return; }
    setUploadBusy(true);
    showUploadStatus('Wird hochgeladen …');

    const formData = new FormData();
    for (let i = 0; i < files.length; i++) {
        formData.append('files', files[i]);
    }

    // Lehnt der Server ab, während der Browser noch sendet, kommt seine Antwort nicht an: Die Kennung im Kopf lässt den Satz
    // seiner Ablehnung nachfragen (appUploadReason). Ohne Satz bleibt es bei der Meldung des Browsers.
    const attempt = appUploadAttempt();
    uploadSending = true;
    fetch('/receipts/upload', {
        method: 'POST',
        headers: {'X-Upload-Attempt': attempt},
        body: formData
    })
    .then(response => response.text().then(text => {
        uploadSending = false;
        let data = null;
        try {
            const parsed = JSON.parse(text);
            if (parsed && typeof parsed === 'object') data = parsed;
        } catch (e) {
            data = null;
        }
        showUploadResult(response, data);
    }))
    .catch(error => {
        uploadSending = false;
        appUploadReason(attempt).then(reason => {
            setUploadBusy(false);
            showUploadStatus('Fehler beim Hochladen: ' + (reason || error), 'errorColor');
        });
    });
}

// ── Belege lesen ──
// Nacheinander je Beleg EINE Anfrage an /receipts/read – der Server liest immer nur einen zurzeit. Den
// Fortschritt zeigt der Kasten #readBox, nur als Text. Eine Anfrage, die scheitert, zählt und hält die Schleife nicht an – außer die
// Anmeldung ist abgelaufen: Dann scheiterte jede weitere, der Kasten sagt es und bleibt stehen.
var READ_BUSY_WAIT = 2000;       // Millisekunden, bis derselbe Beleg erneut angefragt wird, wenn der Server noch einen anderen liest
var READ_MAX_ATTEMPTS = 30;      // so oft wird derselbe Beleg höchstens angefragt, danach geht es mit dem nächsten weiter

function readOne(id) {
    // Die Antwort als Objekt – oder null (kein Netz, kein JSON): Dieses Versprechen wird nie abgelehnt. Ist die Anmeldung abgelaufen, kommt
    // der Fehler selbst an (appReadable mit expired).
    return fetch('/receipts/read', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                    body: JSON.stringify({documentId: id})})
        .then(function (response) { return response.text(); })
        .then(function (text) {
            var data = null;
            try { data = JSON.parse(text); } catch (e) { data = null; }
            return (data && typeof data === 'object') ? data : null;
        })
        .catch(function (error) { return error && error.expired ? error : null; });
}

function readReceipts(ids, done) {
    // done gibt nur der Upload mit, er hält die Ablage schon gesperrt. Der Knopf über der Liste sperrt sie selbst: Danach lädt die Seite neu.
    if (!done) {
        if (uploadBusy) { appMsg(UPLOAD_BUSY, 'warn'); return; }
        setUploadBusy(true);
    }
    var box = document.getElementById('readBox');
    var counts = {read: 0, unreadable: 0, failed: 0};
    var position = 0;
    var attempts = 0;
    var cancelled = false;
    var expired = '';
    var progress = document.createElement('p');
    var cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'coloredButton btn-sm bg-gray';
    cancel.textContent = 'Abbrechen';
    cancel.addEventListener('click', function () { cancelled = true; });
    box.hidden = false;
    box.textContent = '';
    box.appendChild(progress);
    box.appendChild(cancel);

    function finish() {
        var text = counts.read + ' gelesen, ' + counts.unreadable + ' nicht lesbar';
        if (counts.failed) text += ', ' + counts.failed + ' fehlgeschlagen';
        if (cancelled || expired) text += ' (abgebrochen)';
        var summary = document.createElement('p');
        summary.textContent = text + '.';
        box.textContent = '';
        box.appendChild(summary);
        if (expired) {
            var reason = document.createElement('p');
            reason.className = 'errorColor';
            reason.textContent = expired;
            box.appendChild(reason);
            setUploadBusy(false);
            return;
        }
        if (typeof done === 'function') done(text);
        else setTimeout(function () { location.reload(); }, 2000);
    }

    function next() {
        if (cancelled || position >= ids.length) { finish(); return; }
        attempts += 1;
        progress.textContent = 'Lese Beleg ' + (position + 1) + ' von ' + ids.length + ' …';
        readOne(ids[position]).then(function (data) {
            if (data && data.expired) { expired = data.message; finish(); return; }
            if (data && data.busy && attempts < READ_MAX_ATTEMPTS) {
                setTimeout(next, READ_BUSY_WAIT);
                return;
            }
            if (data && data.success === true) {
                if (data.reading && data.reading.status === 'ok') counts.read += 1; else counts.unreadable += 1;
            } else {
                counts.failed += 1;
            }
            position += 1;
            attempts = 0;
            next();
        });
    }
    next();
}
