// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Was sich mit einer gespeicherten Rechnung tun lässt (pages_invoice._invoice_form_html): Status setzen, kopieren, stornieren – mit „Stornieren und neu ausstellen“ entsteht dazu
// der Entwurf der neuen Rechnung –, neu ausstellen und die Zuordnung der Zahlungen neu aufbauen. Die Rückfragen stehen in den Daten der Seite, null: Den Knopf dazu gibt es nicht.
// Nie innerHTML: Jeder Wert einer Antwort (Texte der Sätze, Befunde) wird als Text eingesetzt – ein Verwendungszweck mit Markup bleibt Text.

var INVOICE_ACTIONS = JSON.parse(document.getElementById('invoice_actions_data').textContent);

// Fehlt der E-Rechnung etwas (null: nichts, oder das Versenden erzeugt kein Dokument), fragt „Versenden“ vorher nach
const einvoiceSendQuestion = INVOICE_ACTIONS.sendQuestion;
function setInvoiceStatus(invId) {
  var ns = document.getElementById('statusChangeSelect').value;
  if (docBlocked(ns === 'sent')) return;       // „Versendet“ erzeugt das Dokument und sperrt die Rechnung
  var change = function(confirmed) {
    fetch('/invoice/status', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({invoice_id: invId, status: ns, confirm_exported: confirmed === true})}).then(r => r.json())
    .then(data => {
      // Das Zurückholen einer Rechnung, deren Forderung schon in einem DATEV-Export stand, ist eine Rückfrage, kein Fehler
      if (!data.success && data.confirm === 'exported') { appConfirm(data.error, function() { change(true); }); return; }
      if (!data.success) { showMessage('Fehler: ' + (data.error || '?'), 'error'); return; }
      // „Versendet“ erzeugt das PDF automatisch: ein Hinweis, falls das nicht geklappt hat, sonst direkt neu laden
      var note = [data.warning, data.hint].filter(Boolean).join(' ');
      if (note) { showMessage(note, data.warning ? 'warn' : 'info'); setTimeout(function() { location.reload(); }, 3500); }
      else { location.reload(); }
    });
  };
  if (ns === 'sent' && einvoiceSendQuestion) appConfirm(einvoiceSendQuestion, change); else change();
}
// Identische Rechnung als neue Rechnung öffnen: frisches Datum, neue Rechnungsnummer
function copyInvoiceAsNew(invId) {
  if (docBlocked()) return;
  window.location.href = '/invoice?copy_from=' + invId;
}

// Stornieren: Es entsteht eine Stornorechnung (eigener Beleg); danach öffnet sich ihre Seite
// (mit reissue: die des Entwurfs der neuen Rechnung)
function cancelInvoice(invId, reissue) {
  if (docBlocked()) return;
  appConfirm(reissue ? INVOICE_ACTIONS.reissueQuestion : INVOICE_ACTIONS.cancelQuestion, function(day) {
    var request = reissue ? {invoiceId: invId, date: day, reissue: true} : {invoiceId: invId, date: day};
    fetch('/invoice/cancel', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(request)}).then(r => r.json())
    .then(data => {
      if (!data.success) { showMessage('Fehler: ' + (data.error || '?'), 'error'); return; }
      var target = '/invoice?id=' + (data.replacement_id ? data.replacement_id : data.storno_id);
      var note = [data.warning, data.hint].filter(Boolean).join(' ');
      if (note) { showMessage(note, data.warning ? 'warn' : 'info'); setTimeout(function() { window.location.href = target; }, 3500); }
      else { window.location.href = target; }
    })
    .catch(function(err) { showMessage('Fehler: ' + err.message, 'error'); });
  }, INVOICE_ACTIONS.cancelDate);
}

// Neu ausstellen: Es entsteht der Entwurf einer neuen Rechnung; danach öffnet sich seine Seite
function reissueInvoice(invId) {
  appConfirm(INVOICE_ACTIONS.newDraftQuestion, function() {
    fetch('/invoice/reissue', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({invoiceId: invId})}).then(r => r.json())
    .then(data => {
      if (!data.success) { showMessage('Fehler: ' + (data.error || '?'), 'error'); return; }
      window.location.href = '/invoice?id=' + data.replacement_id;
    })
    .catch(function(err) { showMessage('Fehler: ' + err.message, 'error'); });
  });
}

// ── Zuordnung neu aufbauen ──
// Probelauf (ändert nichts), Plan ansehen, dann bestätigen.
// Die Prüfsumme des gezeichneten Plans steht am Kasten (data-check) und geht mit der Ausführung zurück; jede Zeichnung ersetzt sie, ein Plan ohne Aktionen bekommt keinen Knopf zum
// Ausführen. Der Hinweis zu EÜR und Umsatzsteuer (plan.warning) steht nur, wenn der Plan neue Buchungssätze enthält; der Knopf immer, wenn es Aktionen gibt.
function rebuildElement(tag, text, className) {
  var node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}
function rebuildList(texts) {
  var list = rebuildElement('ul');
  texts.forEach(function(text) { list.appendChild(rebuildElement('li', text)); });
  return list;
}
function rebuildTable(titles, lines, numeric) {
  var table = rebuildElement('table', null, 'refundTable');
  var head = rebuildElement('tr');
  titles.forEach(function(title, column) { head.appendChild(rebuildElement('th', title, numeric.indexOf(column) >= 0 ? 'num' : '')); });
  table.appendChild(head);
  lines.forEach(function(cells) {
    var line = rebuildElement('tr');
    cells.forEach(function(cell, column) { line.appendChild(rebuildElement('td', cell, numeric.indexOf(column) >= 0 ? 'num' : '')); });
    table.appendChild(line);
  });
  return table;
}
function renderRebuild(plan, invId) {
  var box = document.getElementById('rebuildPreview');
  box.textContent = '';
  box.setAttribute('data-check', plan.check);
  box.appendChild(rebuildElement('h4', 'Probelauf \u2013 es wurde nichts ge\u00e4ndert'));
  if (plan.nothingToDo) box.appendChild(rebuildElement('p', 'Es gibt nichts, was sich automatisch neu aufbauen l\u00e4sst.'));
  else box.appendChild(rebuildList(plan.actions.map(function(action) { return action.text; })));
  if (plan.rows.length) {
    box.appendChild(rebuildElement('h4', 'Neue Buchungss\u00e4tze'));
    box.appendChild(rebuildTable(['Datum', 'Konto', 'Gegenkonto', 'Betrag', 'Steuer', 'Text', 'in der E\u00dcR'],
      plan.rows.map(function(row) { return [row.date, row.account, row.counterAccount, row.amount, row.tax, row.text, row.euer ? 'ja' : '\u2013']; }), [3, 4]));
  }
  if (plan.euer.length) {
    box.appendChild(rebuildElement('h4', 'Wirkung auf die E\u00dcR'));
    box.appendChild(rebuildTable(['Datum', 'Erl\u00f6skonto', 'netto', 'Umsatzsteuer'],
      plan.euer.map(function(effect) { return [effect.date, effect.account, effect.net, effect.tax]; }), [2, 3]));
  }
  var invoice = plan.invoice;
  box.appendChild(rebuildElement('p', 'Offen: ' + invoice.dueBefore + ' \u2192 ' + invoice.dueAfter + ', Status: ' + invoice.statusBefore
    + (invoice.statusAfter !== invoice.statusBefore ? ' \u2192 ' + invoice.statusAfter : '')));
  if (plan.skipped.length) {
    box.appendChild(rebuildElement('h4', 'Nicht automatisch'));
    box.appendChild(rebuildList(plan.skipped));
  }
  if (plan.remaining.length) {
    box.appendChild(rebuildElement('h4', 'Danach meldet die Pr\u00fcfung weiterhin'));
    box.appendChild(rebuildList(plan.remaining));
  }
  if (!plan.nothingToDo) {
    if (plan.rows.length) box.appendChild(rebuildElement('p', plan.warning, 'warnColor'));
    var button = rebuildElement('button', 'Neu aufbauen', 'coloredButton btn-sm bg-green');
    button.setAttribute('type', 'button');
    button.addEventListener('click', function() { appConfirm(INVOICE_ACTIONS.rebuildQuestion, function() { rebuildPayments(invId, true); }); });
    box.appendChild(button);
  }
}
function rebuildPayments(invId, execute) {
  var box = document.getElementById('rebuildPreview');
  var request = {invoiceId: invId, execute: !!execute};
  var coa = document.getElementById('rebuildRevenueCoa');
  if (coa && coa.value) request.revenueCoaId = Number(coa.value);
  if (execute) request.check = box.getAttribute('data-check');
  fetch('/invoice/rebuild-payments', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(request)})
    .then(function(response) { return response.json().then(function(data) { return {status: response.status, data: data}; }); })
    .then(function(answer) {
      var data = answer.data;
      if (data.executed) {
        showMessage(data.message, 'info');
        setTimeout(function() { location.reload(); }, 1500);
        return;
      }
      if (data.plan) renderRebuild(data.plan, invId);
      if (data.success) return;
      if (data.needsRevenueCoa) showMessage(data.error, 'error');
      else if (answer.status === 409) showMessage(data.error, 'warn');
      else showMessage('Fehler: ' + (data.error || '?'), 'error');
    })
    .catch(function(err) { showMessage('Fehler: ' + err.message, 'error'); });
}
