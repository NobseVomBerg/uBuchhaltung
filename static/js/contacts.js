// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Formular eines Kontakts (pages_contacts._contact_form): Logo hochladen, Anzeigename und Kürzel vorschlagen, Besteuerungsart nur beim Typ „Eigen“.
// Das Skript läuft beim Öffnen über den Stift noch einmal: oben nur var und function, nie const oder let.

var CONTACT_DATA = JSON.parse(document.getElementById('contacts_data').textContent);

// Promise des laufenden Logo-Uploads (null wenn keiner läuft)
// var statt let: das Formular wird beim Edit per AJAX neu eingefügt und
// dieses Script im selben globalen Kontext erneut ausgefuehrt – let/const
// wuerfen dann "already declared" und legten Datei-Picker + Kuerzel lahm.
var _logoUploadPromise = null;

function updateLogoPath(input, inputId, previewId) {
    if (!input.files || !input.files[0]) return;
    const file = input.files[0];
    const field = document.getElementById(inputId);
    // Vorschau aus dem lokalen File (zeigt sofort, dass es geklappt hat)
    const reader = new FileReader();
    reader.onload = function(e) {
        document.getElementById(previewId).innerHTML =
            '<img src="' + e.target.result + '" class="logo-preview">';
    };
    reader.readAsDataURL(file);
    // Browser geben den echten Pfad nicht preis → Datei hochladen und den
    // serverseitig gespeicherten Pfad ins Feld übernehmen. Während des Uploads
    // den Speichern-Button sperren (verhindert leeres Speichern).
    const saveBtn = document.querySelector('button[type="submit"][form="contact_form"]');
    if (saveBtn) saveBtn.disabled = true;
    const fd = new FormData();
    fd.append('logofile', file);
    // Lehnt der Server ab, während der Browser noch sendet, kommt seine Antwort nicht an: Die Kennung im Kopf lässt den Satz
    // seiner Ablehnung nachfragen (appUploadReason). Ohne Satz bleibt es bei der Meldung des Browsers. Speichern und
    // _logoUploadPromise sind erst nach der Nachfrage wieder frei (finally).
    const attempt = appUploadAttempt();
    _logoUploadPromise = fetch('/masterdata/contacts/upload-logo', {method: 'POST', headers: {'X-Upload-Attempt': attempt}, body: fd})
        .then(r => r.json())
        .then(d => {
            if (d.success) {
                if (field) field.value = d.path;
            } else {
                alert('Logo-Upload fehlgeschlagen: ' + (d.error || 'Unbekannter Fehler'));
            }
        })
        .catch(err => appUploadReason(attempt).then(reason => alert('Logo-Upload fehlgeschlagen: ' + (reason || err))))
        .finally(() => { if (saveBtn) saveBtn.disabled = false; _logoUploadPromise = null; });
}

// Datei-Input verdrahten (robuster als Inline-onchange) + Submit-Guard.
(function() {
    const fi = document.getElementById('logo_file_input');
    if (fi) fi.addEventListener('change', function() {
        updateLogoPath(this, 'field_logo', 'logo_preview_div');
    });
    const form = document.getElementById('contact_form');
    if (form) form.addEventListener('submit', function(ev) {
        if (_logoUploadPromise) {
            ev.preventDefault();
            _logoUploadPromise.then(function() { appSubmit(form); });
        }
    });
})();

// Auto-populate Anzeigename placeholder
function refreshDisplayNameHint() {
    const display = document.getElementById('field_display_name');
    if (!display || display.value.trim() !== '') return;
    let hint = '';
    const et = CONTACT_DATA.entityType;
    if (et === 'company') {
        const cn = document.getElementById('field_company_name');
        if (cn) hint = cn.value.trim();
    } else {
        const title  = document.querySelector('input[name="title"]');
        const fn     = document.getElementById('field_first_name');
        const ln     = document.getElementById('field_last_name');
        const parts  = [];
        if (title && title.value.trim()) parts.push(title.value.trim());
        if (fn    && fn.value.trim())    parts.push(fn.value.trim());
        if (ln    && ln.value.trim())    parts.push(ln.value.trim());
        hint = parts.join(' ');
    }
    display.placeholder = hint || '(wird automatisch gesetzt)';
}

['field_company_name','field_first_name','field_last_name'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('input', refreshDisplayNameHint);
});
var titleEl = document.querySelector('input[name="title"]');
if (titleEl) titleEl.addEventListener('input', refreshDisplayNameHint);

refreshDisplayNameHint();

// ── Kürzel-Logik ─────────────────────────────────────────────────────

function _buildAbbreviation() {
    const et = CONTACT_DATA.entityType;
    if (et === 'person') {
        const fn = (document.getElementById('field_first_name')?.value || '').trim();
        const ln = (document.getElementById('field_last_name')?.value  || '').trim();
        if (!fn && !ln) return '';
        const lnParts = ln.split(/[-\s]+/).filter(p => p.length > 0);
        const fnParts = fn.split(/[-\s]+/).filter(p => p.length > 0);
        let raw = '';
        if (lnParts.length > 1) {
            raw = (fnParts[0]?.[0] || '') + lnParts[0][0] + lnParts[1][0];
        } else if (fnParts.length > 1) {
            raw = fnParts[0][0] + fnParts[1][0];
        } else {
            raw = (fnParts[0]?.[0] || '') + (lnParts[0]?.[0] || '');
        }
        return raw.toUpperCase();
    } else {
        const cn = (document.getElementById('field_company_name')?.value || '').trim();
        if (!cn) return '';
        const words = cn.split(/\s+/).filter(w => w.length > 0);
        let raw = '';
        if (words.length >= 3) {
            raw = words[0][0] + words[1][0] + words[2][0];
        } else if (words.length === 2) {
            raw = words[0].slice(0, 2) + words[1][0];
        } else {
            raw = cn.slice(0, 3);
        }
        return raw.toUpperCase();
    }
}

function checkAbbreviationUnique() {
    const abbr     = document.getElementById('field_abbreviation');
    const feedback = document.getElementById('abbreviation_feedback');
    if (!abbr || !feedback) return;
    const value = abbr.value.trim();
    if (!value) { feedback.textContent = ''; abbr.style.borderColor = ''; return; }
    const excludeId = CONTACT_DATA.contactId;
    const url = '/masterdata/contacts/check-abbreviation?value=' + encodeURIComponent(value)
                + (excludeId ? '&exclude_id=' + excludeId : '');
    fetch(url)
        .then(r => r.json())
        .then(data => {
            feedback.textContent = '';
            if (data.exists) {
                // Der Vorschlag ist vom eingegebenen Kürzel abgeleitet: nur als Text einsetzen
                feedback.appendChild(document.createTextNode('\u26A0 Bereits vergeben \u2192 '));
                const link = document.createElement('a');
                link.href = '#';
                link.textContent = data.suggestion;
                link.addEventListener('click', function(ev) {
                    ev.preventDefault();
                    useAbbrevSuggestion(data.suggestion);
                });
                feedback.appendChild(link);
                feedback.style.color = '#c00';
                abbr.style.borderColor = '#c00';
            } else {
                feedback.textContent = '\u2713';
                feedback.style.color = 'green';
                abbr.style.borderColor = '';
            }
        })
        .catch(() => { feedback.textContent = ''; });
}

function useAbbrevSuggestion(s) {
    const abbr = document.getElementById('field_abbreviation');
    if (abbr) {
        abbr.value = s;
        abbr.dataset.userModified = 'true';
        checkAbbreviationUnique();
    }
}

function autoFillAbbreviation() {
    const abbr = document.getElementById('field_abbreviation');
    if (!abbr || abbr.dataset.userModified === 'true') return;
    const generated = _buildAbbreviation();
    if (generated) {
        abbr.value = generated;
        checkAbbreviationUnique();
    }
}

(function initAbbrevField() {
    const abbr = document.getElementById('field_abbreviation');
    if (!abbr) return;
    if (abbr.value.trim()) {
        abbr.dataset.userModified = 'true';
        checkAbbreviationUnique();
    }
    abbr.addEventListener('input', function() {
        this.value = this.value.toUpperCase();
        this.dataset.userModified = 'true';
        checkAbbreviationUnique();
    });
})();

['field_company_name','field_first_name','field_last_name'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('blur', autoFillAbbreviation);
});

// ── Besteuerungsart: nur beim Typ „Eigen“ sichtbar und gesendet ───────

(function initVatMethodRow() {
    const row    = document.getElementById('vat_method_row');
    const select = row && row.querySelector('select');
    const ownBox = document.querySelector('input[name="type_keys"][value="own"]');
    if (!select || !ownBox) return;
    function syncVatMethodRow() {
        row.hidden = !ownBox.checked;
        select.disabled = !ownBox.checked;
    }
    ownBox.addEventListener('change', syncVatMethodRow);
    syncVatMethodRow();
})();
