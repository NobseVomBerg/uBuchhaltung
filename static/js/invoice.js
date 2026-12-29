// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Maske einer Rechnung (pages_invoice._invoice_form_html), nach documents.js: Kopf, Zahlungsbedingungen, Skonto, Speichern, Dokumente. Die Daten nennen eigene Firmen, Kunden,
// Bankkonten und Artikel nach ihrer ID.

const INVOICE_DATA = JSON.parse(document.getElementById('invoice_data').textContent);
const {ownCompaniesData, customersData, banksData, articlesData} = INVOICE_DATA;


// Set today's date only for new invoices
const invoiceDate = document.getElementById('invoice_date').value;
if (!invoiceDate) {
    document.getElementById('invoice_date').value = docToday();
}

// Leistungsdatum (Pflicht, § 14 UStG): mit dem Rechnungsdatum vorbelegen
// und mitlaufen lassen, solange der Nutzer es nicht selbst angefasst hat.
(function () {
    const inv = document.getElementById('invoice_date');
    const del = document.getElementById('delivery_date');
    let touched = !!del.value && del.value !== inv.value;
    // Eine versendete Rechnung ohne Leistungsdatum (Import) bleibt ohne: Vorbelegt nur im Entwurf
    if (!del.value && document.getElementById('invoice_locked').value !== 'true') del.value = inv.value;
    del.addEventListener('input', () => { touched = true; });
    inv.addEventListener('change', () => { if (!touched) del.value = inv.value; });
})();

// Die gespeicherte Leitweg-ID gehört zu diesem Kunden
const loadedCustomerId = document.getElementById('customer_select').value;
const loadedRouteId = document.getElementById('buyer_route_id').value;

// Vorausgewählte Werte beim Laden übernehmen – in JEDEM Modus: auch eine
// neue Rechnung hat eine vorausgewählte eigene Firma (bisher fehlte dort
// das Logo), eine Kopie zusätzlich Kunde und Bankverbindung.
updateOwnCompany();
updateCustomerAddress();
updateBankDetails();
calculateTotals();

// Stand beim Laden: Eine versendete Rechnung schickt beim Speichern nur, was der Nutzer davon ändert
const initialOpenFields = {
    paymentTerms: document.getElementById('payment_terms').value,
    orderNumber: document.getElementById('order_number').value,
    buyerReference: document.getElementById('buyer_route_id').value,
    deliveryDate: document.getElementById('delivery_date').value,
    serviceDateEnd: document.getElementById('service_date_end').value
};

// Kontakt- und Bankdaten stammen aus den Stammdaten und kommen als DOM-Knoten
// in die Seite (Text bleibt Text, nie Markup). Eine Zeile ist ein Text oder
// [Beschriftung, Wert]; zwischen den Zeilen steht je ein <br>-Knoten.
function setLines(box, lines) {
    box.textContent = '';
    lines.forEach(function(line, i) {
        if (i > 0) box.appendChild(document.createElement('br'));
        if (Array.isArray(line)) {
            const label = document.createElement('span');
            label.className = 'footer-label';
            label.textContent = line[0];
            box.appendChild(label);
            box.appendChild(document.createTextNode(' ' + line[1]));
        } else {
            box.appendChild(document.createTextNode(line));
        }
    });
}
// Hinweistext (kursiv) statt Daten, z. B. wenn noch keine eigene Firma angelegt ist
function setHint(box, text) {
    const hint = document.createElement('em');
    hint.textContent = text;
    box.textContent = '';
    box.appendChild(hint);
}

// Update own company data (logo, sender line, footer)
function updateOwnCompany() {
    const companyId = document.getElementById('own_company_select').value;
    const logoImg = document.getElementById('company_logo');
    const senderLine = document.getElementById('sender_line');
    const footerAddress = document.getElementById('footer_company_address');
    const footerContact = document.getElementById('footer_company_contact');

    if (!companyId) {
        // Reset to default
        logoImg.src = '';
        logoImg.style.display = 'none';
        senderLine.textContent = 'Eigene Adresse in Kontakte anlegen (Typ: own)';
        setHint(footerAddress, 'Eigene Firmendaten in Kontakte anlegen');
        setHint(footerContact, 'Kontaktdaten fehlen');
        return;
    }

    const company = ownCompaniesData[companyId];
    if (company) {
        // Update logo
        if (company.logo) {
            logoImg.src = company.logo;
            logoImg.style.display = '';
            logoImg.onerror = function() { this.style.display = 'none'; };
        } else {
            logoImg.src = '';
            logoImg.style.display = 'none';
        }

        // Update sender line (OHNE Zusatzzeile – aus Platzgründen)
        const displayName = company.company || company.name;
        senderLine.textContent = displayName + ' · ' + company.street + ' · ' + company.postal + ' ' + company.city;

        // Update footer address (MIT Zusatzzeile, falls vorhanden)
        const addressLines = [displayName];
        if (company.address_line1) addressLines.push(company.address_line1);
        addressLines.push(company.street);
        addressLines.push(company.postal + ' ' + company.city);
        setLines(footerAddress, addressLines);

        // Update footer contact
        // Die Webseite steht wie im PDF nur da, wenn es eine gibt (unter der E-Mail)
        setLines(footerContact, [
            ['Tel', company.phone || '-'],
            ['E-Mail', company.email || '-'],
            ...(company.website ? [['Web', company.website]] : []),
            ['UStIdNr', company.tax_id || '-']
        ]);
    }
}

// Update customer address
function updateCustomerAddress() {
    const customerId = document.getElementById('customer_select').value;
    const addressDisplay = document.getElementById('customer_address_display');
    const customerNumberField = document.getElementById('customer_number');
    const buyerRouteIdField = document.getElementById('buyer_route_id');

    // Eine versendete Rechnung behält ihre gespeicherte Anschrift und Leitweg-ID: Das Formular
    // überschreibt beim Laden nichts aus den Stammdaten (nur die Kundennummer wird angezeigt)
    if (document.getElementById('invoice_locked').value === 'true') {
        const savedCustomer = customersData[customerId];
        customerNumberField.value = savedCustomer ? savedCustomer.customer_number : '';
        return;
    }

    const customer = customersData[customerId];
    // Leitweg-ID: Die des Kunden gilt (nicht änderbar). Hat er keine, ist das Feld frei; beim geladenen Kunden steht der gespeicherte Wert darin
    const ownRouteId = customer ? customer.buyer_route_id : '';
    buyerRouteIdField.readOnly = !customer || ownRouteId !== '';
    buyerRouteIdField.value = ownRouteId || (customer && customerId === loadedCustomerId ? loadedRouteId : '');

    if (!customerId) {
        addressDisplay.textContent = '';
        customerNumberField.value = '';
        return;
    }

    if (customer) {
        const displayName = customer.company || customer.name;
        let address = displayName + '\n';
        if (customer.address_line1) address += customer.address_line1 + '\n';
        if (customer.street) address += customer.street + '\n';
        if (customer.postal || customer.city) address += (customer.postal + ' ' + customer.city).trim();

        addressDisplay.textContent = address;
        customerNumberField.value = customer.customer_number;
    }
}

// Update bank details
function updateBankDetails() {
    const bankId = document.getElementById('bank_account_select').value;
    const bankDetails = document.getElementById('bank_details');

    if (!bankId) {
        bankDetails.textContent = '';
        return;
    }

    const bank = banksData[bankId];
    if (bank) {
        setLines(bankDetails, [
            ['Bank', bank.bank_name],
            ['IBAN', bank.iban],
            ['BIC', bank.bic]
        ]);
    }
}

// Toggle XRechnung fields visibility
function toggleXRechnungFields() {
    const fields = document.getElementById('xrechnung_fields');
    const toggle = document.getElementById('xrechnung_toggle');
    if (fields.style.display === 'none') {
        fields.style.display = 'block';
        toggle.textContent = '▼';
    } else {
        fields.style.display = 'none';
        toggle.textContent = '▶';
    }
}

// Das Zahlungsziel der Maske – Anzeige und Speichern lesen es hier: eine lesbare ganze Zahl bleibt, wie sie ist (auch 0 = sofort fällig),
// ein leeres oder unlesbares Feld ist 14 (die Vorgabe der Maske)
function readPaymentTermDays() {
    const days = parseInt(document.getElementById('payment_term_days').value);
    return Number.isNaN(days) ? 14 : days;
}

// Rechnungsdatum („JJJJ-MM-TT“) plus Tage als „JJJJ-MM-TT“ – die Anzeige und der Rückfall beim Speichern rechnen die Fälligkeit hier. new Date liest das Datum als
// Mitternacht UTC, darum wird in UTC gerechnet und gelesen: mit Ortszeit ergäbe Zahlungsziel 0 westlich von UTC den Vortag und ein Ziel über den Beginn der Sommerzeit
// einen Tag zu früh. Ein Datum, das sich nicht rechnen lässt (absurd großes Ziel), bleibt leer.
function dueDateAfter(invoiceDate, days) {
    const date = new Date(invoiceDate);
    date.setUTCDate(date.getUTCDate() + days);
    if (Number.isNaN(date.getTime())) return '';
    const year = date.getUTCFullYear();
    const month = String(date.getUTCMonth() + 1).padStart(2, '0');
    const day = String(date.getUTCDate()).padStart(2, '0');
    return year + '-' + month + '-' + day;
}

// Beide stehen als „JJJJ-MM-TT“ da; ein leeres Feld liegt nie davor
function dueTooEarly(due) {
    return due !== '' && due < document.getElementById('invoice_date').value;
}

// Fälligkeit = Rechnungsdatum + Zahlungsziel. Eine Fälligkeit von Hand (data-by-hand) bleibt stehen, und das Zahlungsziel folgt ihr – auch wenn sich danach das
// Rechnungsdatum ändert; wer ein Zahlungsziel einträgt, lässt wieder die Maske rechnen
function updatePaymentDueDate() {
    const invoiceDate = document.getElementById('invoice_date').value;
    const due = document.getElementById('payment_due_date');
    if (!invoiceDate) return;
    if (due.hasAttribute('data-by-hand')) {
        const term = document.getElementById('payment_term_days');
        term.value = (Date.parse(due.value) - Date.parse(invoiceDate)) / 86400000;       // beide sind Mitternacht UTC: ganze Tage
        updatePaymentText();
        updatePaymentHint();
    } else {
        due.value = dueDateAfter(invoiceDate, readPaymentTermDays());
    }
}
document.getElementById('payment_due_date').addEventListener('input', function() {
    this.removeAttribute('data-by-hand');
    if (!this.value) {                                // geleert oder halb getippt: nichts einsetzen, solange jemand tippt
        updatePaymentHint();
        return;
    }
    this.setAttribute('data-by-hand', '1');
    updatePaymentDueDate();
});
document.getElementById('payment_term_days').addEventListener('input', function() {
    document.getElementById('payment_due_date').removeAttribute('data-by-hand');
});

document.getElementById('invoice_date').addEventListener('change', updatePaymentDueDate);
document.getElementById('payment_term_days').addEventListener('input', updatePaymentDueDate);

// Initial due date calculation (eine versendete Rechnung ohne Fälligkeit bleibt ohne)
if (document.getElementById('invoice_locked').value !== 'true') updatePaymentDueDate();

function skontoSet() {
    return parseFloat(document.getElementById('discount_percentage').value) > 0
           && parseInt(document.getElementById('discount_days').value) > 0;
}

// Der Zahlungshinweis folgt Zahlungsziel und Skonto, solange er ein Standardtext ist (db/payment_terms.py); einen eigenen Text ändert die Maske nie
const paymentTexts = INVOICE_DATA.paymentTexts;
function updatePaymentText() {
    const terms = document.getElementById('payment_terms');
    const known = terms.value.trim().replace(/von \d+ Tagen/, 'von {days} Tagen');
    if (terms.disabled || !Object.values(paymentTexts).includes(known)) return;
    const days = readPaymentTermDays();
    terms.value = skontoSet() ? paymentTexts.skonto : days <= 0 ? paymentTexts.now
                  : days === 1 ? paymentTexts.one : paymentTexts.many.replace('{days}', days);
}
// Ein eigener Text, der dem Zahlungsziel oder der Zahlungsart widerspricht, und eine Fälligkeit vor dem Rechnungsdatum: Hinweis darunter (Entwurf)
function updatePaymentHint() {
    const text = document.getElementById('payment_terms').value;
    const days = readPaymentTermDays();
    const skontoDays = skontoSet() ? parseInt(document.getElementById('discount_days').value) : null;
    const named = Array.from(text.matchAll(/(\d+)\s*(?:Kalender)?Tag/gi), m => parseInt(m[1])).filter(n => n !== skontoDays);
    const notes = [];
    if (dueTooEarly(document.getElementById('payment_due_date').value)) notes.push('Die Fälligkeit liegt vor dem Rechnungsdatum.');
    if (named.length && !named.includes(days)) {
        notes.push('Der Zahlungshinweis nennt eine andere Frist als das Zahlungsziel (' + days + (days === 1 ? ' Tag).' : ' Tage).'));
    }
    const means = document.getElementById('payment_means');
    if (['10', '48'].includes(means.value) && /überweis/i.test(text)) {
        notes.push('Der Zahlungshinweis bittet um eine Überweisung, die Zahlungsart ist „' + means.options[means.selectedIndex].textContent + '“.');
    }
    const hint = document.getElementById('payment_terms_hint');
    hint.textContent = notes.join(' ');
    hint.hidden = !notes.length || document.getElementById('invoice_locked').value === 'true';
}
['payment_term_days', 'discount_percentage', 'discount_days'].forEach(function(id) {
    document.getElementById(id).addEventListener('input', updatePaymentText);
});
['payment_term_days', 'discount_percentage', 'discount_days', 'payment_terms', 'payment_means'].forEach(function(id) {
    document.getElementById(id).addEventListener('input', updatePaymentHint);
});
updatePaymentHint();

// Skonto gesetzt, der Zahlungshinweis sagt aber „ohne Abzug“: Hinweis unter dem Skonto-Feld (Text über textContent)
function updateSkontoHint() {
    const terms = document.getElementById('payment_terms');
    const text = terms.value.toLowerCase();
    const contradicts = skontoSet() && !terms.disabled && (text.includes('ohne jeden abzug') || text.includes('ohne abzug'));
    const hint = document.getElementById('skonto_hint');
    hint.textContent = contradicts ? 'Der Zahlungshinweis sagt „ohne Abzug“ – bitte zum Skonto passend ändern.' : '';
    hint.hidden = !contradicts;
}
['discount_percentage', 'discount_days', 'payment_terms'].forEach(function(id) {
    document.getElementById(id).addEventListener('input', updateSkontoHint);
});
updateSkontoHint();

// Attach listeners to tax rate
document.getElementById('tax_rate').addEventListener('input', calculateTotals);

// Attach listeners to initial row
document.querySelectorAll('.invoice-item-row').forEach(attachCalculationListeners);

// Initial calculation
calculateTotals();
artMark();

// Initialize own company (load logo and data for preselected company)
updateOwnCompany();

// Was die Maske aus ihren Feldern ableitet, neu bestimmen; eine eingegebene Leitweg-ID bleibt
function docRefresh() {
    const routeId = document.getElementById('buyer_route_id');
    const typed = routeId.value;
    updateOwnCompany();
    updateCustomerAddress();
    if (!routeId.readOnly) routeId.value = typed;
    updateBankDetails();
    mixHeadChange();                   // der Satz im Kopf und alle Summen
    artMark();
    updatePaymentHint();
    updateSkontoHint();
}

function showConfirm(text, onOk) { appConfirm(text, onOk); }

// Save invoice to database
function saveInvoice() {
    // Check if we're editing an existing invoice
    const invoiceId = document.getElementById('invoice_id').value;
    const isEdit = invoiceId !== '';

    // Versendete Rechnung: Betraege, Positionen, Nummer, Datum und Kunde sind gesperrt (der Server
    // lehnt jede Aenderung daran ab) - geschickt wird nur, was sich noch aendern laesst UND was der
    // Nutzer geaendert hat; die Anschrift nur auf ausdruecklichen Wunsch (Kaestchen). Das Speichern
    // ist hier ein Berichtigen: nach Rueckfrage, mit der Fassung, die diese Maske geladen hat
    if (isEdit && document.getElementById('invoice_locked').value === 'true') {
        const current = {
            paymentTerms: document.getElementById('payment_terms').value,
            orderNumber: document.getElementById('order_number').value || null,
            buyerReference: document.getElementById('buyer_route_id').value || null,
            deliveryDate: document.getElementById('delivery_date').value || null,
            serviceDateEnd: document.getElementById('service_date_end').value || null
        };
        const changes = {invoiceId: parseInt(invoiceId),
                         documentVersion: parseInt(document.getElementById('document_version').value)};
        Object.keys(current).forEach(function(key) {
            if ((current[key] || '') !== (initialOpenFields[key] || '')) changes[key] = current[key];
        });
        const refresh = document.getElementById('refresh_address');
        if (refresh && refresh.checked) changes.refreshAddress = true;
        if (Object.keys(changes).length === 2) {         // nur die ID und die Fassung: nichts geändert
            showMessage('Es wurde nichts geändert.', 'info');
            return;
        }
        // Das Leistungsdatum ist Pflicht: geleert wird es nicht (ein leeres, unverändertes - Import - schon)
        if ('deliveryDate' in changes && !changes.deliveryDate) {
            showMessage(INVOICE_DATA.deliveryDateMessage, 'error');
            document.getElementById('delivery_date').focus();
            return;
        }
        // Das Ende des Leistungszeitraums liegt nicht vor dem Leistungsdatum (ein Ende am Beginn ist kein Zeitraum); geprüft nur, wenn eines von beiden geändert ist
        if (('serviceDateEnd' in changes || 'deliveryDate' in changes) && current.serviceDateEnd && current.deliveryDate
                && current.serviceDateEnd < current.deliveryDate) {
            showMessage(INVOICE_DATA.servicePeriodMessage, 'error');
            document.getElementById('service_date_end').focus();
            return;
        }
        showConfirm(INVOICE_DATA.correctQuestion, function() { sendInvoice(changes, isEdit, invoiceId); });
        return;
    }

    // Get selected own company ID
    const ownCompanyId = document.getElementById('own_company_select').value;
    if (!ownCompanyId) {
        showMessage('Bitte wählen Sie eine eigene Firma aus.', 'error');
        return;
    }

    // Get selected customer
    const customerId = document.getElementById('customer_select').value;
    if (!customerId) {
        showMessage('Bitte wählen Sie einen Kunden aus.', 'error');
        return;
    }

    // Get invoice number
    const invoiceNumber = document.getElementById('invoice_number').value.trim();
    if (!invoiceNumber) {
        showMessage('Bitte geben Sie eine Rechnungsnummer ein.', 'error');
        return;
    }

    // Get invoice date
    const invoiceDate = document.getElementById('invoice_date').value;
    if (!invoiceDate) {
        showMessage('Bitte wählen Sie ein Rechnungsdatum.', 'error');
        return;
    }

    if (!document.getElementById('delivery_date').value) {
        showMessage('Bitte geben Sie das Leistungsdatum an (Pflichtangabe nach § 14 UStG).', 'error');
        document.getElementById('delivery_date').focus();
        return;
    }
    // Das Ende des Leistungszeitraums liegt nicht vor dem Leistungsdatum (der Server prüft es ebenso)
    const serviceDateEnd = document.getElementById('service_date_end').value;
    if (serviceDateEnd && serviceDateEnd < document.getElementById('delivery_date').value) {
        showMessage(INVOICE_DATA.servicePeriodMessage, 'error');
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

    // Collect items
    if (!docRowsReady()) return;
    const items = [];
    document.querySelectorAll('.invoice-item-row').forEach((row, index) => {
        const description = rowText(row);
        if (description.trim()) {  // Only include rows with description
            const item = {
                position: index + 1,
                quantity: rowQuantity(row),
                unit: row.querySelector('.item-unit').value,
                description: description,
                unitPrice: rowPrice(row),
                totalPrice: rowCents(row) / 100,
                taxRate: mixed ? mixRowRate(row) : taxRate
            };
            // Ein Steuersatz aus den Stammdaten, den der Satz allein nicht trägt, geht mit seiner ID mit (als letzter Schlüssel der Position)
            if (mixed && mixRowEntry(row) !== null) item.taxRateId = mixRowEntry(row);
            items.push(item);
        }
    });

    if (items.length === 0) {
        showMessage('Bitte fügen Sie mindestens eine Position hinzu.', 'error');
        return;
    }

    // Get bank account ID
    const bankAccountId = document.getElementById('bank_account_select').value || null;

    // Get payment terms
    const paymentTermDays = readPaymentTermDays();
    const paymentTerms = document.getElementById('payment_terms').value;

    // Calculate due date
    const dueDateField = document.getElementById('payment_due_date').value;
    let dueDate = dueDateField;
    if (!dueDate && invoiceDate) {
        dueDate = dueDateAfter(invoiceDate, paymentTermDays);
    }

    // Collect invoice data
    const invoiceData = {
        invoiceNumber: invoiceNumber,
        // Die vorgeschlagene Nummer: bleibt sie unverändert, vergibt der Server beim Speichern frisch
        numberSuggestion: isEdit ? null : (document.getElementById('number_suggestion').value || null),
        invoiceDate: invoiceDate,
        customerId: parseInt(customerId),
        customerNumber: document.getElementById('customer_number').value,
        ownCompanyId: parseInt(ownCompanyId),
        buyerReference: document.getElementById('buyer_route_id').value || null,
        paymentTerms: paymentTerms,
        paymentTermsDays: paymentTermDays,
        dueDate: dueDate,
        bankAccountId: bankAccountId ? parseInt(bankAccountId) : null,
        netAmount: docTotals.net,
        taxRate: taxRate / 100,  // Convert percentage to decimal
        showTax: showTax,        // false = Kleinunternehmer (§19), keine USt-Zeile
        taxAmount: docTotals.tax,
        grossAmount: docTotals.gross,
        currency: 'EUR',
        items: items,
        // XRechnung optional fields
        orderNumber: document.getElementById('order_number').value || null,
        deliveryDate: document.getElementById('delivery_date').value || null,
        discountPercentage: parseFloat(document.getElementById('discount_percentage').value) || null,
        discountDays: parseInt(document.getElementById('discount_days').value) || null
    };

    // Leistungszeitraum und Zahlungsart gehen nur mit, wenn gesetzt (kein Ende bzw. Überweisung heißt: nichts schicken – der Server liest fehlend wie leer);
    // so bleibt der Payload ohne sie, wie er war
    if (serviceDateEnd) invoiceData.serviceDateEnd = serviceDateEnd;
    if (document.getElementById('payment_means').value) invoiceData.paymentMeans = document.getElementById('payment_means').value;

    if (mixed) invoiceData.taxMode = 'mixed';

    // Add invoice ID if editing
    if (isEdit) {
        invoiceData.invoiceId = parseInt(invoiceId);
        invoiceData.loadedState = document.getElementById('loaded_state').value;
    } else {
        invoiceData.maskId = document.getElementById('mask_id').value;
    }
    // Ohne das Häkchen schickt der Kopf den Eintrag, den der Satz allein nicht trägt, als letzten Schlüssel (alle Positionen tragen ihn); ohne Steuerausweis nie
    if (!mixed && showTax && mixHeadEntry() !== null) invoiceData.taxRateId = mixHeadEntry();

    // Eine Fälligkeit von Hand bleibt stehen, auch wenn das Rechnungsdatum danach wandert: Liegt sie davor, fragt die Maske und zeigt das Feld (bei den Zusatzdaten)
    if (dueTooEarly(dueDate)) {
        if (document.getElementById('xrechnung_fields').style.display === 'none') toggleXRechnungFields();
        showConfirm('Die Fälligkeit ' + dueDate.split('-').reverse().join('.') + ' liegt vor dem Rechnungsdatum. Trotzdem speichern?',
                    function() { sendInvoice(invoiceData, isEdit, invoiceId); });
        return;
    }
    sendInvoice(invoiceData, isEdit, invoiceId);
}

// Send to server
function sendInvoice(invoiceData, isEdit, invoiceId) {
    if (docSending) return;
    docSending = true;
    const sent = docState();
    fetch('/invoice/save', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(invoiceData)
    })
    .then(response => response.json())
    .then(data => {
        docSending = false;
        if (docAgain(data, 'eine Rechnung', saveInvoice)) return;
        if (data.success) {
            // Stay in grid view with this invoice selected
            const redirectId = isEdit ? invoiceId : String(data.invoice_id);
            const target = '/invoice?id=' + redirectId;
            // Der Vorschlag war inzwischen vergeben: die Maske zeigt die Nummer, die gilt
            const otherNumber = !isEdit && data.invoice_number && data.invoice_number !== invoiceData.invoiceNumber;
            docSaved(sent, function() {
                if (otherNumber) document.getElementById('invoice_number').value = data.invoice_number;
                // Ein zweites Speichern, bevor neu geladen ist, ändert diese Rechnung, statt eine weitere anzulegen
                document.getElementById('invoice_id').value = redirectId;
                if (data.loadedState) document.getElementById('loaded_state').value = data.loadedState;
                // Berichtigt: die Maske kennt jetzt die neue Fassung und vergleicht mit den Werten, die sie geschickt hat
                if (data.documentVersion) document.getElementById('document_version').value = data.documentVersion;
                Object.keys(initialOpenFields).forEach(function(key) { if (key in invoiceData) initialOpenFields[key] = invoiceData[key]; });
                // Das bisherige PDF zeigte den alten Stand und ist entfernt: Es gibt nichts mehr herunterzuladen
                if (data.documentRemoved) {
                    document.getElementById('pdf_exists').value = 'false';
                    document.getElementById('xml_exists').value = 'false';
                }
            });
            // Gespeichert, aber mit Hinweis (z. B. veraltetes PDF): kurz anzeigen, dann weiter
            if (data.warning) {
                docDone(target, data.warning, 'warn', 4000);
            } else if (otherNumber) {
                docDone(target, 'Gespeichert mit der Rechnungsnummer ' + data.invoice_number
                                + ' (der Vorschlag ' + invoiceData.invoiceNumber + ' war inzwischen vergeben).', 'info', 3500);
            } else if (data.documentVersion) {
                docDone(target, 'Berichtigt: Fassung ' + data.documentVersion
                                + '. Die neue Fassung muss dem Kunden erneut zugehen.', 'success', 2500);
            } else {
                docDone(target);
            }
        } else {
            showMessage('Fehler beim Speichern: ' + (data.error || 'Unbekannter Fehler'), 'error');
        }
    })
    .catch(err => {
        docSending = false;
        showMessage('Fehler beim Speichern: ' + err, 'error');
        console.error('Save error:', err);
    });
}

// PDF (und E-Rechnung) erzeugen und anschliessend echt herunterladen
function generatePDF() {
    const invoiceId = document.getElementById('invoice_id').value;
    if (!invoiceId) {
        showMessage('Bitte speichern Sie die Rechnung zuerst, bevor Sie ein PDF erstellen.', 'warn');
        return;
    }
    if (docBlocked(true)) return;
    const pdfExists = document.getElementById('pdf_exists').value === 'true';
    if (pdfExists && document.getElementById('invoice_locked').value === 'true') {
        downloadPDF();                 // das Dokument einer versendeten Rechnung bleibt, wie es ist
    } else if (pdfExists) {
        showConfirm('PDF-Datei existiert bereits. Überschreiben und neu generieren?', function() {
            _runPDFGeneration(invoiceId);
        });
    } else {
        _runPDFGeneration(invoiceId);
    }
}
function _runPDFGeneration(invoiceId) {
    fetch('/invoice/pdf_generate?id=' + invoiceId, {method: 'POST'})
        .then(response => response.json())
        .then(data => {
            if (data.success) {
                document.getElementById('pdf_exists').value = 'true';
                // Ein Entwurf, zu dem keine XRechnung entstand, hat auch keine frühere mehr; eine versendete Rechnung behält ihre
                if (data.xml_filename || document.getElementById('invoice_locked').value !== 'true') {
                    document.getElementById('xml_exists').value = String(!!data.xml_filename);
                }
                showMessage('PDF erstellt: ' + data.filename
                            + (data.warning ? ' (' + data.warning + ')' : ''), 'success');
                downloadInvoiceFiles(invoiceId, !!data.xml_filename);
            } else {
                showMessage('Fehler beim Erstellen der PDF: ' + (data.error || 'Unbekannter Fehler'), 'error');
            }
        })
        .catch(function(err) {
            showMessage('Fehler: ' + err.message, 'error');
        });
}
// Die abgelegten Dateien herunterladen: kein Server-Link, sondern die Datei selbst
function downloadInvoiceFiles(invoiceId, withXml) {
    const notify = function(text, type) { showMessage(text, type); };
    appDownload('/invoice/pdf_download?id=' + invoiceId, notify);
    if (withXml) appDownload('/invoice/xml_download?id=' + invoiceId, notify);
}
// Herunterladen ohne Neuerzeugung
function downloadPDF() {
    const invoiceId = document.getElementById('invoice_id').value;
    if (!invoiceId) {
        showMessage('Bitte speichern Sie die Rechnung zuerst.', 'warn');
        return;
    }
    if (docBlocked(true)) return;
    if (document.getElementById('pdf_exists').value !== 'true') {
        showMessage('Kein PDF vorhanden - bitte zuerst erzeugen.', 'error');
        return;
    }
    downloadInvoiceFiles(invoiceId,
        document.getElementById('xml_exists').value === 'true');
}

docRemember(INVOICE_DATA.savedState);
