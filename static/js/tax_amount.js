// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Der Stift einer anderen Buchung spielt das Skript im selben Fenster neu ein: oben nur var und function, nie const oder let.

// Automatische Berechnung des Steuerbetrags.
// amount ist der BRUTTO-Betrag; berechnet wird die darin
// enthaltene USt: tax = brutto * satz / (100 + satz).
// Das Feld bleibt manuell überschreibbar (Skonto, Mischsätze).
function calculateTax() {
    const amount = parseFloat(document.getElementById('amount').value) || 0;
    const rateField = document.getElementById('tax_rate').value;
    const taxRate = parseFloat(rateField) || 0;
    if (amount !== 0 && taxRate !== 0) {
        const taxAmount = amount * taxRate / (100 + taxRate);
        document.getElementById('tax_amount').value = taxAmount.toFixed(2);
    } else if (rateField.trim() === '' || taxRate === 0) {
        // Steuersatz geleert/0: alten Steuerbetrag mit entfernen –
        // sonst rechnet die EÜR (Netto = Betrag − Steuer) mit
        // einem Betrag, zu dem es keinen Satz mehr gibt.
        document.getElementById('tax_amount').value = '';
    }
}
document.getElementById('amount').addEventListener('input', calculateTax);
document.getElementById('tax_rate').addEventListener('input', calculateTax);
