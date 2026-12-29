// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Seite Daten (pages_miscellaneous.PageMiscellaneous) und die Seite, die bei unbrauchbarer Datenbank an ihrer Stelle steht (PageDatabaseUnusable). Welche Kästen da sind, hängt von
// Sitzung und Modus ab: Jeder Teil prüft, ob es seinen gibt. miscMsg ist die Meldung einer Weiterleitung (?msg=) – sie erscheint nur als Text.

var DATA_PAGE = JSON.parse(document.getElementById('data_page_data').textContent);
var miscMsg = DATA_PAGE.message;
// Das Ergebnis einer Aktion aus der Adresse (?backup=ok) – nur zu Kästen, die diese Sitzung hat (results)
function dataResult(name) { return DATA_PAGE.results.indexOf(name) < 0 ? null : new URLSearchParams(window.location.search).get(name); }

// ── DATEV-Export: Stapel holen ──
// Der Stapel wird geholt und gespeichert, damit die Seite die Hinweise zum Stapel zeigen kann, die keine Rückfrage auslösen (Kopf X-Datev-Hint). Eine Weiterleitung (Ablehnung,
// Rückfrage, Anmeldung) wird befolgt. Ohne Skript sendet das Formular wie immer.
(function() {
    const form = document.querySelector('form[action="/datev/export"]');
    const note = document.getElementById('datevStackHint');
    if (!form || !note || !window.fetch) return;
    const failed = DATA_PAGE.datevFailed;
    const denied = DATA_PAGE.datevDenied;
    /* Wert eines Antwortkopfs, den der Server prozentkodiert hat – leer, wenn er sich nicht lesen lässt */
    function plain(value) {
        try { return value ? decodeURIComponent(value) : ''; } catch (e) { return ''; }
    }
    form.addEventListener('submit', function(e) {
        e.preventDefault();
        const button = form.querySelector('button[type="submit"]');
        button.disabled = true;
        note.hidden = true;
        note.textContent = '';
        fetch(form.action, {method: 'POST', body: new URLSearchParams(new FormData(form))}).then(function(r) {
            if (r.redirected) { window.location.href = r.url; return null; }
            if (r.status === 403) { appMsg(denied, 'error'); return null; }
            if (!r.ok) throw new Error('status');
            const hint = plain(r.headers.get('X-Datev-Hint'));
            const name = plain(r.headers.get('X-Filename'));
            return r.blob().then(function(blob) {
                const objUrl = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = objUrl;
                a.download = name || 'EXTF_Buchungsstapel.csv';
                document.body.appendChild(a);
                a.click();
                a.remove();
                setTimeout(function() { URL.revokeObjectURL(objUrl); }, 60000);
                if (hint) {
                    note.textContent = hint;
                    note.hidden = false;
                }
            });
        }).catch(function(error) {
            appMsg(appErrorText(error, failed), 'error');
        }).then(function() {
            button.disabled = false;
        });
    });
})();

// ── DATEV-Export: Ergebnis ──
(function() {
    const p = new URLSearchParams(window.location.search);
    const status = p.get('datev_export'), place = document.getElementById('datevResult');
    if (!place) return;
    if (status === 'error') {
        const div = document.createElement('div');
        div.style = 'margin-top:10px; padding:8px 14px; background:#f8d7da; color:#721c24; border-radius:4px; display:inline-block;';
        div.textContent = '❌ DATEV-Export Fehler: ' + miscMsg;
        place.append(div);
    } else if (status === 'confirm') {
        const div = document.createElement('div');
        div.style = 'margin-top:10px; padding:8px 14px; background:#fff3cd; color:#856404; border-radius:4px; display:inline-block;';
        div.textContent = '⚠️ DATEV-Export: ' + miscMsg;
        place.append(div);
    }
})();

// ── WISO-Textexport: Größe der Datei ──
// Eine Datei über der Grenze lehnt der Server ab, ohne den Body zu lesen – die Antwort käme im Browser nicht an. Darum prüft die Seite die Größe vor dem Absenden; das Formular
// bleibt ein gewöhnliches Formular (kein Skript sendet es).
(function() {
    const MAX_BYTES = DATA_PAGE.maxTextBytes;
    const TOO_BIG = DATA_PAGE.textTooBig;
    const form = document.querySelector('form[action="/wiso/import"]');
    const picker = form ? form.querySelector('input[name="csvfile"]') : null;
    if (!form || !picker) return;
    form.addEventListener('submit', function(event) {
        const file = picker.files && picker.files[0];
        if (!file || file.size <= MAX_BYTES) return;
        event.preventDefault();
        appMsg(TOO_BIG, 'error');
    });
})();

// ── WISO-Textexport: Ergebnis ──
(function() {
    const p = new URLSearchParams(window.location.search);
    const status = p.get('wiso_import'), place = document.getElementById('wisoTextResult');
    if (!status || !place) return;
    const file = p.get('file');
    const div = document.createElement('div');
    div.style = 'margin-top:10px; padding:8px 14px; border-radius:4px; display:inline-block;';
    let msg;
    if (status === 'ok') {
        let warn = false;
        msg = '✅ Import abgeschlossen: '
                + p.get('imported') + ' importiert, '
                + p.get('updated')  + ' aktualisiert, '
                + p.get('skipped')  + ' übersprungen';
        const lk = parseInt(p.get('linked') || '0');
        const rv = parseInt(p.get('resolved') || '0');
        if (lk > 0) msg += ', ' + lk + ' verknüpft';
        if (rv > 0) msg += ', ' + rv + ' Debitoren aufgelöst';
        for (const [name, text, one] of [['not_found', ' nicht zugeordnet'], ['missing', ' Konten fehlen im Kontenrahmen', ' Konto fehlt im Kontenrahmen'],
                                         ['unclear', ' ohne sicheres Konto'], ['held', ' noch nicht gebucht'], ['possible', ' möglicherweise doppelt'],
                                         ['conflicts', ' in abweichender Form'], ['err_count', ' nicht gelesen']]) {
            const count = parseInt(p.get(name) || '0');
            if (count > 0) { msg += ', ' + count + (count === 1 && one || text); warn = true; }
        }
        msg += '. Siehe Details unten.';
        div.style.background = warn ? '#fff3cd' : '#d4edda';
        div.style.color      = warn ? '#856404' : '#155724';
    } else {
        div.style.background = '#f8d7da';
        div.style.color = '#721c24';
        msg = '❌ Fehler: ' + miscMsg;
    }
    // Dateiname als erste Zeile in derselben Box (append = Textknoten, kein HTML)
    if (file) {
        div.append('📄 Verarbeitete Datei: ' + file);
        div.appendChild(document.createElement('br'));
    }
    div.append(msg);
    place.append(div);
})();

// ── WISO-Datenbank: hochladen ──
(function() {
    // Erst die Dateien hochladen (roh, je eine Anfrage; die Antwort nennt die Kennung des Zwischenordners), dann
    // das Formular mit dieser Kennung absenden. Der Dateiname des Browsers geht nie an den Server.
    const MAX_BYTES = DATA_PAGE.maxDatabaseBytes;
    const form = document.getElementById('wisoFdbForm');
    const client = document.getElementById('wisoFdbClient');
    const standard = document.getElementById('wisoFdbStandard');
    const hidden = document.getElementById('wisoFdbUpload');
    const button = document.getElementById('wisoFdbButton');
    const status = document.getElementById('wisoFdbStatus');
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (!form) return;
    let busy = false;        // ein Upload läuft
    let sending = false;     // zweiter submit-Durchlauf: Das Formular geht jetzt wirklich ab

    function show(text, isError) {
        status.hidden = false;
        status.className = isError ? 'errorColor' : 'hint';
        status.textContent = text;
    }
    function fail(text) {
        busy = false;
        button.disabled = false;
        show(text, true);
    }
    // Lehnt der Server ab, während der Browser noch sendet, schließt er die Verbindung – seine Antwort kommt hier dann nicht an,
    // nur der Abbruch. Jede Anfrage trägt darum eine gewürfelte Kennung (kein Geheimnis), unter der der Server den Satz
    // seiner Ablehnung merkt; nach einem Abbruch fragt die Seite ihn auf einer eigenen Verbindung ab.
    const LOST = 'Die Verbindung zum Server brach beim Upload ab. Einzelheiten stehen im Server-Log; '
                 + 'hinter einem Proxy kann auch dessen Größengrenze der Grund sein.';
    function newAttempt() {
        let id = '';
        for (let i = 0; i < 32; i++) id += Math.floor(Math.random() * 16).toString(16);
        return id;
    }
    function explain(attempt) {
        const ask = new XMLHttpRequest();
        let told = false;
        function tell(text) {
            if (told) return;
            told = true;
            fail(text || LOST);
        }
        function unknown() { tell(''); }
        ask.open('POST', '/wiso/fdb-upload-result');
        ask.setRequestHeader('Content-Type', 'application/json');
        if (meta && meta.content) ask.setRequestHeader('X-CSRF-Token', meta.content);
        ask.timeout = 5000;
        ask.addEventListener('load', function() {
            let answer = null;
            try { answer = JSON.parse(ask.responseText); } catch (e) { answer = null; }
            tell(ask.status === 200 && answer && typeof answer.reason === 'string' ? answer.reason : '');
        });
        ask.addEventListener('error', unknown);
        ask.addEventListener('abort', unknown);
        ask.addEventListener('timeout', unknown);
        ask.send(JSON.stringify({attempt: attempt}));
    }
    function upload(file, slot, token, onDone) {
        const name = slot === 'client' ? 'DB1.FDB' : 'DB0.FDB';
        const attempt = newAttempt();
        const xhr = new XMLHttpRequest();
        xhr.open('POST', '/wiso/fdb-upload?slot=' + slot + (token ? '&upload=' + encodeURIComponent(token) : '')
                         + '&attempt=' + attempt);
        xhr.setRequestHeader('Content-Type', 'application/octet-stream');
        if (meta && meta.content) xhr.setRequestHeader('X-CSRF-Token', meta.content);
        xhr.upload.addEventListener('progress', function(event) {
            if (event.lengthComputable && event.total > 0) {
                show(name + ' wird hochgeladen … ' + Math.floor(100 * event.loaded / event.total) + ' %', false);
            }
        });
        function cancelled() { explain(attempt); }
        xhr.addEventListener('error', cancelled);
        xhr.addEventListener('abort', cancelled);
        xhr.addEventListener('load', function() {
            let answer = null;
            try { answer = JSON.parse(xhr.responseText); } catch (e) { answer = null; }
            if (xhr.status === 200 && answer && answer.success === true && typeof answer.upload === 'string') {
                onDone(answer.upload);
            } else {
                fail(answer && typeof answer.error === 'string' && answer.error
                     ? answer.error : 'Der Upload ist fehlgeschlagen (Status ' + xhr.status + ').');
            }
        });
        xhr.send(file);
    }
    function send(token) {
        hidden.value = token;
        show('Import läuft …', false);
        if (meta && meta.content) {
            let field = form.querySelector('input[name="csrf"]');
            if (!field) {
                field = document.createElement('input');
                field.type = 'hidden';
                field.name = 'csrf';
                form.appendChild(field);
            }
            field.value = meta.content;
        }
        if (form.checkValidity && !form.checkValidity()) {
            // Während des Uploads geändert (z. B. das Pflicht-Kästchen): nichts absenden, neu versuchen lassen
            fail('Bitte die Angaben im Formular prüfen und erneut absenden.');
            if (form.reportValidity) form.reportValidity();
            return;
        }
        sending = true;
        if (form.requestSubmit) form.requestSubmit(); else form.submit();
    }
    form.addEventListener('submit', function(event) {
        if (sending) return;
        event.preventDefault();
        if (busy) return;
        const first = client.files && client.files[0];
        const second = standard.files && standard.files[0];
        if (!first) {
            show('Bitte die Mandantendatei DB1.FDB wählen.', true);
            return;
        }
        const limit = Math.floor(MAX_BYTES / 1073741824) + ' GB';
        if (first.size > MAX_BYTES || (second && second.size > MAX_BYTES)) {
            show((first.size > MAX_BYTES ? 'DB1.FDB' : 'DB0.FDB') + ' ist größer als ' + limit
                 + ' und lässt sich nicht hochladen.', true);
            return;
        }
        busy = true;
        button.disabled = true;
        upload(first, 'client', '', function(token) {
            if (second) upload(second, 'standard', token, function() { send(token); });
            else send(token);
        });
    });
})();

// ── WISO-Datenbank: Ergebnis ──
(function() {
    const p = new URLSearchParams(window.location.search);
    const status = p.get('wiso_fdb'), place = document.getElementById('wisoDatabaseResult');
    if (!status || !place) return;
    const div = document.createElement('div');
    div.style = 'margin-top:10px; padding:8px 14px; border-radius:4px; display:inline-block;';
    let msg;
    if (status === 'ok') {
        const missing = parseInt(p.get('missing_coa') || '0');
        const hints   = parseInt(p.get('hints') || '0');
        msg = '\u2705 Import abgeschlossen: ' + p.get('imported')
            + ' Buchungss\u00e4tze, ' + p.get('skipped') + ' \u00fcbersprungen, '
            + p.get('assets') + ' Anlagen mit ' + p.get('afa') + ' AfA-Zeilen';
        const lk = parseInt(p.get('linked') || '0');
        const cc = parseInt(p.get('created_coa') || '0');
        const rn = parseInt(p.get('invoices') || '0');
        const kd = parseInt(p.get('customers') || '0');
        const zl = parseInt(p.get('payments') || '0');
        const ad = parseInt(p.get('adopted') || '0');
        const pd = parseInt(p.get('possible') || '0');
        const rg = parseInt(p.get('regrouped') || '0');
        const op = parseInt(p.get('orphans') || '0');
        const nr = parseInt(p.get('refused') || '0');
        if (ad > 0) msg += ', ' + ad + ' aus dem CSV-Import wiedererkannt';
        if (pd > 0) msg += ', ' + pd + ' vorhandene Buchungen m\u00f6glicherweise doppelt \u2013 siehe Liste unten';
        if (rg > 0) msg += ', ' + rg + ' neu angelegte Buchungen wiedererkannt';
        if (op > 0) msg += ', ' + op + ' Buchungen nicht mehr in WISO vorhanden \u2013 siehe Liste unten';
        if (rn > 0) msg += ', ' + rn + ' Rechnungen mit '
            + p.get('items') + ' Positionen';
        if (kd > 0) msg += ', ' + kd + ' Kunden';
        if (zl > 0) msg += ', ' + zl + ' Zahlungen zugeordnet';
        if (lk > 0) msg += ', ' + lk + ' Bankbewegungen verkn\u00fcpft';
        if (cc > 0) msg += ', ' + cc + ' SKR-Konten angelegt';
        if (missing > 0) msg += ', ' + missing + ' Konten ohne Zuordnung';
        if (nr > 0) msg += ', ' + nr + (nr === 1 ? ' Punkt' : ' Punkte') + ' nicht \u00fcbernommen \u2013 siehe unten';
        div.style.background = (missing || hints || op || nr) ? '#fff3cd' : '#d4edda';
        div.style.color      = (missing || hints || op || nr) ? '#856404' : '#155724';
    } else if (status === 'incompatible') {
        div.style.background = '#fff3cd';
        div.style.color = '#856404';
        msg = '\u26a0\ufe0f Diese WISO-Datenbank passt nicht zum Importmodul: '
            + miscMsg
            + '. Es wurde nichts importiert.';
    } else {
        div.style.background = '#f8d7da';
        div.style.color = '#721c24';
        msg = '\u274c Fehler: ' + miscMsg;
    }
    div.append(msg);
    place.append(div);
})();

// ── Sicherung: Ergebnis ──
(function() {
    const p = new URLSearchParams(window.location.search);
    const status = dataResult('backup');
    if (!status) return;
    // Beschädigte Datenbank oder fehlende Datei: Die Sicherung liegt da, die Meldung sagt, was an ihr fehlt, und bleibt stehen
    const types = {ok: 'success', incomplete: 'warn', refused: 'error'};
    const type = types[status] || 'error', stay = status === 'incomplete' || status === 'refused';
    let text = 'Backup fehlgeschlagen: ' + miscMsg;
    if (types[status]) {
        const kb = Math.round(parseInt(p.get('size') || '0') / 1024);
        text = 'Backup erstellt: ' + p.get('file') + ' (' + kb + ' KB)' + (stay && miscMsg ? '. ' + miscMsg : '');
    }
    document.addEventListener('DOMContentLoaded', () => appMsg(text, type, stay));
})();

// ── Sicherung löschen: Ergebnis ──
(function() {
    // Löschen einer Sicherung: Der Vorspann steht fest, vom Server kommt nur der Name bzw. der Grund der Ablehnung
    const status = dataResult('backup_delete');
    if (!status || !miscMsg) return;
    const ok = status === 'ok';
    const text = (ok ? 'Sicherung gelöscht: ' : 'Sicherung nicht gelöscht: ') + miscMsg;
    document.addEventListener('DOMContentLoaded', () => appMsg(text, ok ? 'success' : 'error'));
})();

// ── Wiederherstellung: Ergebnis ──
(function() {
    const p = new URLSearchParams(window.location.search);
    const status = dataResult('restore');
    if (!status) return;
    // files: Das Archiv enthielt keine Datenbank. Steht ein Hinweis dabei, bleibt die Meldung stehen
    const types = {ok: 'success', files: 'warn'};
    const text = types[status] ? 'Backup wiederhergestellt: ' + p.get('file') + (miscMsg ? '. ' + miscMsg : '') : 'Wiederherstellung fehlgeschlagen: ' + miscMsg;
    document.addEventListener('DOMContentLoaded', () => appMsg(text, types[status] || 'error', !!(types[status] && miscMsg)));
})();

// ── Reste entfernen: Ergebnis ──
(function() {
    // Entfernen der Reste (Kasten darunter): Die Meldung steht hier, weil der Kasten nach dem Entfernen fehlen kann
    const status = dataResult('leftovers');
    if (!status || !miscMsg) return;
    document.addEventListener('DOMContentLoaded', () => appMsg(miscMsg, status === 'ok' ? 'success' : 'error'));
})();

// ── Bestand leeren: Ergebnis ──
(function() {
    // Der Vorspann steht fest, vom Server kommt nur der Rest
    const status = dataResult('reset');
    if (!status || !miscMsg) return;
    const ok = status === 'ok';
    const text = (ok ? 'Bestand geleert: ' : 'Bestand nicht geleert: ') + miscMsg;
    document.addEventListener('DOMContentLoaded', () => appMsg(text, ok ? 'success' : 'error'));
})();
