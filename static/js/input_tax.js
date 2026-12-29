// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Setzen und Zurücksetzen des Datums der Vorsteuer: ein POST mit JSON an die Route in den Daten der Seite (das Token hängt app.js an jeden fetch). Bei Erfolg lädt die Seite
// neu (derselbe Zeitraum, dieselbe Ansicht), sonst steht die Meldung des Servers am Rand und die Knöpfe der Zeile sind wieder frei. Die ID des Satzes steht als data-ustva-id
// an der Zeile. Nur var und function.

var USTVA_INPUT_DATA = JSON.parse(document.getElementById('input_tax_data').textContent);
function ustvaInputBusy(row, busy) {
  var buttons = row.querySelectorAll('button');
  for (var i = 0; i < buttons.length; i++) { buttons[i].disabled = busy; }
}
function ustvaInputSet(button, clear) {
  var row = button.closest('tr');
  var field = row.querySelector('input');
  var date = null;
  if (!clear) {
    date = field ? field.value : '';
    if (!date) { appMsg('Bitte ein Datum eintragen.', 'error'); return; }
  }
  ustvaInputBusy(row, true);
  fetch(USTVA_INPUT_DATA.set, {method: 'POST', headers: {'Content-Type': 'application/json'},
                               body: JSON.stringify({bookingId: Number(row.dataset.ustvaId), date: date})})
    .then(function (response) {
      return response.text().then(function (text) {
        var data = null;
        try { data = JSON.parse(text); } catch (e) { data = null; }
        if (data && typeof data === 'object' && data.success === true) { location.reload(); return; }
        ustvaInputBusy(row, false);
        appMsg(data && data.error ? data.error : 'Der Server hat die Anfrage abgelehnt (Status ' + response.status + ').', 'error');
      });
    })
    .catch(function (error) {
      ustvaInputBusy(row, false);
      appMsg(appErrorText(error, 'Die Verbindung zum Server ist fehlgeschlagen.'), 'error');
    });
}
