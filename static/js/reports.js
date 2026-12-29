// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Das Skript jeder Auswertung: der Download (die Adressen stehen in den Daten der Seite, das Häkchen „mit Kontennachweis“ gilt für jede Datei) und das Aufklappen der
// Konten – Zeilen mit data-report-parent, das Symbol davor hat die ID report-icon-<Schlüssel>. Nur var und function, Werte nur über textContent und Eigenschaften.

var REPORT_DATA = JSON.parse(document.getElementById('reports_data').textContent);
function reportFile(kind) {
  var box = document.getElementById('reportAccounts');
  appDownload(REPORT_DATA[kind] + (box ? '&accounts=' + (box.checked ? '1' : '0') : ''));
}
function reportSetGroup(key, open) {
  var rows = document.querySelectorAll('tr[data-report-parent="' + key + '"]');
  for (var i = 0; i < rows.length; i++) { rows[i].hidden = !open; }
  var icon = document.getElementById('report-icon-' + key);
  if (icon) { icon.textContent = open ? '\u25BC' : '\u25B6'; }
}
function reportToggle(key) {
  var first = document.querySelector('tr[data-report-parent="' + key + '"]');
  reportSetGroup(key, !!first && first.hidden);
}
function reportToggleAll() {
  var icons = document.querySelectorAll('.split-toggle-icon[id^="report-icon-"]');
  var open = false;
  for (var i = 0; i < icons.length; i++) {
    var first = document.querySelector('tr[data-report-parent="' + icons[i].id.substring(12) + '"]');
    if (first && first.hidden) { open = true; }
  }
  for (var j = 0; j < icons.length; j++) { reportSetGroup(icons[j].id.substring(12), open); }
}
