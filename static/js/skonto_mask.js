// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Skonto in der Buchungsmaske, nach skonto.js: der Haken skontoBox (Formularfeld skonto) in der versteckten Zeile skontoRow. skoMask liest die gewählte Option der Auswahl invoice_id
// (data-skonto-open, data-skonto-limit), das Betragsfeld amount und data-used der Zeile, zeigt den Haken nur, wo der Rest nach dem Betrag ins Skonto der gewählten Rechnung passt
// (skoRest), und nimmt ihn beim Verstecken zurück.
// Der Stift einer anderen Buchung spielt das Skript im selben Fenster neu ein: oben nur var und function, nie const oder let.

function skoMask() {
  var select = document.querySelector('select[name="invoice_id"]'), row = document.getElementById('skontoRow');
  var box = document.getElementById('skontoBox'), amount = document.getElementById('amount'), label = document.getElementById('skontoRest');
  if (!select || !row || !box || !amount || !label) { return; }
  var option = select.options[select.selectedIndex], rest = 0;
  if (option && option.hasAttribute('data-skonto-limit')) {
    rest = skoRest(skoCents(option.getAttribute('data-skonto-open')), skoCents(option.getAttribute('data-skonto-limit')),
                   skoCents(amount.value) - skoCents(row.getAttribute('data-used')));
  }
  skoShow(row, box, label, rest);
}
function skoMaskInit() {
  var select = document.querySelector('select[name="invoice_id"]'), amount = document.getElementById('amount');
  var take = document.querySelector('#invoiceSuggestion button');
  if (select) { select.addEventListener('change', skoMask); }
  if (amount) { amount.addEventListener('input', skoMask); }
  if (take) { take.addEventListener('click', skoMask); }       // „Übernehmen“ setzt den Wert der Auswahl ohne Änderungsereignis (suggestInvoice läuft zuerst)
  skoMask();
}
skoMaskInit();
