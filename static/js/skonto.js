// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// „Rest als Skonto ausbuchen“ (Rechnungsseite: payments.js; Buchungsmaske: skonto_mask.js): Beträge in ganzen Cent, aus den data-Attributen im Punkt-Format und aus dem Betragsfeld.
// Nur var und function (Präfix sko), gesetzt wird nur über textContent, hidden und checked. skoRest ist die EINE Regel.

// Skonto: Beträge in ganzen Cent. skoRest: der Rest nach der Zahlung (offen minus Zahlung), wenn er größer 0 und höchstens das Skonto ist – sonst 0
function skoCents(text) {
  var value = parseFloat(text);
  return isNaN(value) ? 0 : Math.round(value * 100);
}
function skoEuro(cents) {
  var abs = Math.abs(cents), whole = String(Math.floor(abs / 100)), fraction = ('0' + (abs % 100)).slice(-2), grouped = '';
  while (whole.length > 3) { grouped = '.' + whole.slice(-3) + grouped; whole = whole.slice(0, -3); }
  return (cents < 0 ? '-' : '') + whole + grouped + ',' + fraction + ' €';
}
function skoRest(open, limit, amount) {
  var paid = Math.min(open, amount), rest = open - paid;
  return paid > 0 && rest > 0 && rest <= limit ? rest : 0;
}
function skoShow(row, box, label, rest) {
  row.hidden = rest <= 0;
  if (rest <= 0) { box.checked = false; }
  label.textContent = rest > 0 ? skoEuro(rest) : '';
}
