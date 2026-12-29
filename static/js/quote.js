// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Maske eines Angebots (pages_quote._quote_form_html), nach documents.js. Die Daten nennen eigene Firmen, Kunden und Artikel nach ihrer ID.

const QUOTE_DATA = JSON.parse(document.getElementById('quote_data').textContent);
const {ownCompaniesData, customersData, articlesData} = QUOTE_DATA;

if (!document.getElementById('quote_date').value) {
    document.getElementById('quote_date').value = docToday();
}
const isEditMode = document.getElementById('is_edit_mode').value === 'true';

function updateOwnCompany() {
    const id = document.getElementById('own_company_select').value;
    const logo = document.getElementById('company_logo');
    const sender = document.getElementById('sender_line');
    if (!id) { logo.src=''; logo.style.display='none'; sender.textContent='Eigene Adresse in Kontakte anlegen (Typ: own)'; return; }
    const c = ownCompaniesData[id];
    if (!c) return;
    logo.onerror = function() { logo.style.display = 'none'; };
    if (c.logo) { logo.src=c.logo; logo.style.display=''; } else { logo.src=''; logo.style.display='none'; }
    const dn = c.company || c.name;
    sender.textContent = dn + ' · ' + c.street + ' · ' + c.postal + ' ' + c.city;
}
function updateCustomerAddress() {
    const id = document.getElementById('customer_select').value;
    const disp = document.getElementById('customer_address_display');
    const num = document.getElementById('customer_number');
    if (!id) { disp.textContent=''; num.value=''; return; }
    const c = customersData[id];
    if (!c) return;
    const dn = c.company || c.name;
    let a = dn + '\n';
    if (c.address_line1) a += c.address_line1 + '\n';
    if (c.street) a += c.street + '\n';
    if (c.postal || c.city) a += (c.postal + ' ' + c.city).trim();
    disp.textContent = a; num.value = c.customer_number;
}

// Fett und kursiv in den Texten; richKeep hält beim Druck auf den Knopf den Text im Fokus, sonst wäre die Markierung weg
function richStyle(name) { document.execCommand(name); }
function richKeep() { return false; }

document.getElementById('tax_rate').addEventListener('input', calculateTotals);
document.querySelectorAll('.invoice-item-row').forEach(attachCalculationListeners);
calculateTotals();
artMark();
updateOwnCompany();
if (isEditMode) { updateCustomerAddress(); }

// Was die Maske aus ihren Feldern ableitet, neu bestimmen
function docRefresh() {
    updateOwnCompany();
    updateCustomerAddress();
    mixHeadChange();                   // der Satz im Kopf und alle Summen
    artMark();
}

function saveQuote(){
    const quoteId = document.getElementById('quote_id').value;
    const isEdit = quoteId !== '';
    const status = document.getElementById('quote_status_value')?.value || 'draft';
    const ownId = document.getElementById('own_company_select').value;
    if (!ownId) { showMessage('Bitte eigene Firma auswählen.', 'error'); return; }
    const custId = document.getElementById('customer_select').value;
    if (!custId) { showMessage('Bitte Kunde auswählen.', 'error'); return; }
    const number = document.getElementById('quote_number').value.trim();
    if (!number) { showMessage('Bitte Angebotsnummer eingeben.', 'error'); return; }
    const date = document.getElementById('quote_date').value;
    if (!date) { showMessage('Bitte Angebotsdatum wählen.', 'error'); return; }
    // Leistungsdatum und Ende des Leistungszeitraums sind freiwillig; ein Ende braucht einen Beginn und liegt nicht davor (der Server prüft es ebenso)
    const deliveryDate = document.getElementById('delivery_date').value;
    const serviceDateEnd = document.getElementById('service_date_end').value;
    if (serviceDateEnd && (!deliveryDate || serviceDateEnd < deliveryDate)) {
        showMessage(QUOTE_DATA.servicePeriodMessage, 'error');
        document.getElementById('service_date_end').focus();
        return;
    }
    // Steuersatz NaN-sicher lesen (0% darf nicht zu 19% werden).
    // Kleinunternehmer (§19): keine USt -> effektiver Satz 0, Flag showTax=false.
    const showTax = document.getElementById('show_tax').checked;
    const _tr = parseFloat(document.getElementById('tax_rate').value);
    const taxRate = showTax ? (isNaN(_tr) ? 19 : _tr) : 0;
    // Steuersatz je Position: Jede Position schickt den Satz ihrer Auswahl, dazu kommt taxMode; ohne das Häkchen bleibt alles, wie es war
    const mixed = mixOn();
    if (!docRowsReady()) return;
    const items = [];
    document.querySelectorAll('.invoice-item-row').forEach((row,i)=>{
        const desc = rowText(row);
        if (!desc.trim()) return;
        const item = {
            position: i+1,
            quantity: rowQuantity(row),
            unit: row.querySelector('.item-unit').value,
            description: desc,
            unitPrice: rowPrice(row),
            taxRate: mixed ? mixRowRate(row) : taxRate
        };
        // Ein Steuersatz aus den Stammdaten, den der Satz allein nicht trägt, geht mit seiner ID mit (als letzter Schlüssel der Position)
        if (mixed && mixRowEntry(row) !== null) item.taxRateId = mixRowEntry(row);
        items.push(item);
    });
    if (!items.length) { showMessage('Bitte mindestens eine Position hinzufügen.', 'error'); return; }
    const data = {
        quoteNumber: number, quoteDate: date,
        customerId: parseInt(custId), ownCompanyId: parseInt(ownId),
        validUntil: document.getElementById('valid_until').value || null,
        deliveryDate: deliveryDate || null,
        serviceDateEnd: serviceDateEnd || null,
        introText: document.getElementById('intro_text_editor').innerHTML || null,
        closingText: document.getElementById('closing_text_editor').innerHTML || null,
        taxRate: taxRate/100, showTax: showTax, status: status, items: items,
        // Die vorgeschlagene Nummer: bleibt sie unverändert, vergibt der Server beim Speichern frisch
        numberSuggestion: isEdit ? null : (document.getElementById('number_suggestion').value || null)
    };
    if (mixed) data.taxMode = 'mixed';
    if (isEdit) {
        data.quoteId = parseInt(quoteId);
        data.loadedState = document.getElementById('loaded_state').value;
    } else {
        data.maskId = document.getElementById('mask_id').value;
    }
    // Ohne das Häkchen schickt der Kopf den Eintrag, den der Satz allein nicht trägt, als letzten Schlüssel (alle Positionen tragen ihn); ohne Steuerausweis nie
    if (!mixed && showTax && mixHeadEntry() !== null) data.taxRateId = mixHeadEntry();
    if (docSending) return;
    docSending = true;
    const sent = docState();
    fetch('/quote/save', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(data)})
        .then(r=>r.json())
        .then(d=>{
            docSending = false;
            if (docAgain(d, 'ein Angebot', saveQuote)) return;
            if (!d.success) { showMessage('Fehler beim Speichern: '+(d.error||'?'), 'error'); return; }
            docSaved(sent, function() {
                if (d.quote_number) document.getElementById('quote_number').value = d.quote_number;
                // Ein zweites Speichern, bevor neu geladen ist, ändert dieses Angebot, statt ein weiteres anzulegen
                document.getElementById('quote_id').value = String(d.quote_id);
                if (d.loadedState) document.getElementById('loaded_state').value = d.loadedState;
            });
            // Gespeichert, aber mit Hinweis (veraltetes PDF; der Vorschlag war inzwischen vergeben – dann gilt die Nummer des Servers): kurz anzeigen, dann weiter
            if (d.quote_number) {
                docDone('/quote?id=' + d.quote_id, 'Gespeichert mit der Angebotsnummer ' + d.quote_number + ' (der Vorschlag ' + number + ' war inzwischen vergeben).', 'info', 3500);
            } else {
                docDone('/quote?id=' + d.quote_id, d.warning, 'warn', 4000);
            }
        })
        .catch(e=>{ docSending = false; showMessage('Fehler: '+e, 'error'); });
}

function generateQuotePDF(){
    const id = document.getElementById('quote_id').value;
    if (!id) { showMessage('Bitte Angebot zuerst speichern.', 'warn'); return; }
    if (docBlocked(true)) return;
    const exists = document.getElementById('pdf_exists').value === 'true';
    function _run() {
        const viewer = window.open('about:blank', '_blank');  // im Klick-Kontext -> kein Popup-Blocker
        fetch('/quote/pdf_generate?id='+id, {method:'POST'}).then(r=>r.json())
            .then(d=>{ if(d.success){ document.getElementById('pdf_exists').value='true'; showMessage('PDF erstellt: '+d.filename+(d.warning ? ' ('+d.warning+')' : ''), d.warning ? 'warn' : 'success');
                                      if (viewer) viewer.location = '/quote/pdf_download?id='+id+'&inline=1'; }
                      else { if (viewer) viewer.close(); showMessage('Fehler: '+(d.error||'?'), 'error'); } })
            .catch(e=>{ if (viewer) viewer.close(); showMessage('Fehler: '+e, 'error'); });
    }
    if (exists) { appConfirm('PDF existiert bereits. Überschreiben?', _run); } else { _run(); }
}
function setQuoteStatus(id){
    const ns = document.getElementById('statusChangeSelect').value;
    if (docBlocked(ns === 'sent')) return;
    fetch('/quote/status', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({quote_id:id, status:ns})})
        .then(r=>r.json()).then(d=>{ if(d.success) location.reload(); else showMessage('Fehler: '+(d.error||'?'), 'error'); });
}
function convertQuote(id){
    if (docOpenBlocked(id)) return;                    // auch das Symbol der Liste ruft hier
    appConfirm('Aus diesem Angebot eine Rechnung erstellen? Das Angebot wird als "Umgewandelt" markiert.', function() {
        appPost('/quote/convert', {quote_id: id});
    });
}

docRemember(QUOTE_DATA.savedState);
