// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Was ein Element bei einem Ereignis tut (pages.on), im Kopf jeder Seite für den PC: Ein Attribut data-click, data-change … nennt eine Funktion und ihre Werte, nie Code. Rufen lässt
// sich so nur, was hier steht; die Funktion selbst steht in dem Skript, das dahinter genannt ist.

var APP_ACTIONS = [
  'appAsk', 'appClick', 'appConfirmPost', 'appDownload', 'appGo', 'appHide', 'appPost', 'appSend', 'appToggle', 'openEditForm',  // app.js
  'toggleSkrMenu',  // accounts.js
  'filterArticles',  // articles.js
  'chooseMethod', 'prefillFromCategory', 'updatePreview',  // assets.js
  'txReceiptKey', 'txReceiptSearch',  // booking_receipts.js
  'syncDashAccounts', 'toggleAllDashAccounts',  // dashboard.js
  'addFreeRow', 'calculateTotals', 'mixHeadChange', 'mixToggle', 'removeRow', 'searchKey',  // documents.js
  'ustvaInputSet',  // input_tax.js
  'downloadPDF', 'generatePDF', 'saveInvoice', 'toggleXRechnungFields', 'updateBankDetails', 'updateCustomerAddress', 'updateOwnCompany',  // invoice.js
  'cancelInvoice', 'copyInvoiceAsNew', 'rebuildPayments', 'reissueInvoice', 'setInvoiceStatus',  // invoice_actions.js
  'applyInvoiceFilters', 'deleteInvoiceDraft', 'downloadInvoiceDocs',  // invoices.js
  'payAssign', 'payAssignAll',  // pay_suggest.js
  'bookPayment', 'deletePayment', 'linkPayment', 'skoInvoiceRow',  // payments.js
  'convertQuote', 'generateQuotePDF', 'richKeep', 'richStyle', 'saveQuote', 'setQuoteStatus',  // quote.js
  'applyQuoteFilters', 'deleteQuote', 'handleQuotePDF',  // quotes.js
  'receiptBookingKey', 'receiptBookingSearch', 'receiptRead', 'receiptTakeDate',  // receipt.js
  'readReceipts',  // receipt_upload.js
  'editReceiptFromRow', 'filterReceipts', 'resetReceiptForm',  // receipts.js
  'reportFile', 'reportToggle', 'reportToggleAll',  // reports.js
  'splitAdd', 'splitAdopt', 'splitAmount', 'splitNumbers', 'splitRemove', 'splitTax', 'splitTitle',  // split_editor.js
  'buildRangeDeleteSql', 'executeSql',  // sql_console.js
  'applySuggestion', 'suggestInvoice',  // suggest.js
  'filterTransactions', 'syncAllAccountsAndFilter', 'toggleAcctMenu', 'toggleAllAccounts', 'toggleRowMode',  // transactions.js
  'trCancel', 'trComputeKm', 'trCopyAsNew', 'trEditFromRow', 'trOnEndDateChange', 'trOnKmEdit', 'trOnRouteChange', 'trOnStartDateChange',  // trips.js
  'wtCancel', 'wtCopyAsNew', 'wtEditFromRow', 'wtNewForDay', 'wtOnCustomerChange', 'wtOnDateChange', 'wtOnKindChosen', 'wtOnLocModeChange', 'wtOnPauseMinutes',  // worktime.js
  'wtOnPauseText', 'wtOpenPdf', 'wtOpenZip', 'wtUpdateHours',
];

/* Ein Skript ließ sich nicht laden, oder eine Funktion fehlt: Ohne den Satz täte ein Knopf still nichts, und eine Maske rechnete nicht. Beim Laden der Seite kommt er zuletzt, sonst
   stünde eine Meldung aus der Adresse („Gespeichert“) an seiner Stelle. */
function appIncomplete() {
  var text = 'Die Seite ist nicht vollständig geladen. Bitte neu laden, bevor etwas gespeichert wird.';
  if (window.appMsg) appMsg(text, 'error'); else alert(text);
}
document.addEventListener('error', function(event) {
  if (event.target.localName !== 'script') return;
  if (document.readyState === 'complete') appIncomplete(); else window.addEventListener('load', appIncomplete);
}, true);

/* Ein Hörer je Ereignis am Dokument, vor allen anderen (Capture). Vom Ziel nach oben ruft er, was die Elemente nennen: this ist das Element, die Rückgabe false hält den Browser auf,
   stopPropagation beendet die Runde. Ein gesperrtes Element tut nichts; ein Link auf # führt nirgendwohin. Fehlt die Funktion, hält er den Browser auch auf: Ein Formular, das erst
   fragen sollte, ginge sonst ohne die Frage hinaus.
   Nur, was jemand selbst auslöst: kein focus und blur, die kommen auch beim Laden der Seite.
   In einem Text zum Bearbeiten (contenteditable) steht Fremdes, denn Eingefügtes bringt sein HTML mit: Darin tut nichts etwas, weder ein Aufruf noch ein Formular oder ein Link. */
(function() {
  function inText(element) { return !!(element && element.closest && element.closest('[contenteditable]')); }
  function given(value, element, event) {
    if (!value || !value.$) return value;
    return value.$ === 'this' ? element : value.$ === 'value' ? element.value : event;
  }
  function act(event) {
    if (inText(event.target) || inText(event.submitter)) {
      if (event.type === 'click' || event.type === 'submit') event.preventDefault();
      return;
    }
    var path = event.composedPath();
    for (var i = 0; i < path.length && !event.cancelBubble; i++) {
      var element = path[i], call = element.getAttribute && element.getAttribute('data-' + event.type);
      if (!call || element.matches(':disabled')) continue;
      if (event.type === 'click' && element.getAttribute('href') === '#') event.preventDefault();
      call = JSON.parse(call);
      var action = APP_ACTIONS.indexOf(call[0]) < 0 ? null : window[call[0]];
      if (typeof action !== 'function') { event.preventDefault(); appIncomplete(); throw new Error('Keine Funktion ' + call[0]); }
      if (action.apply(element, call.slice(1).map(function(value) { return given(value, element, event); })) === false) event.preventDefault();
    }
  }
  ['click', 'change', 'input', 'submit', 'keydown', 'mousedown'].forEach(function(type) { document.addEventListener(type, act, true); });
})();
