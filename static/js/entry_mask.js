// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Was die Masken von Arbeitszeiten und Fahrtenbuch teilen (pages_worktime, pages_trips), vor dem Skript der Seite. prefix ist der Anfang ihrer IDs (wt, tr).

// Der Stand dieser Felder als ein Text: Weicht er vom gemerkten ab, ist etwas geändert
function entryState(prefix, names) { return names.map(name => document.getElementById(prefix + name).value).join('|'); }

// „Speichern“ und „Abbrechen“ stehen für einen geladenen Eintrag immer da, beim Neuanlegen erst, sobald etwas geändert ist. „Als neu kopieren“ gibt es nur für einen geladenen.
function entryButtons(prefix, changed) {
    const editing = !!document.getElementById(prefix + 'Id').value;
    document.getElementById(prefix + 'EditButtons').style.display = editing || changed ? '' : 'none';
    document.getElementById(prefix + 'CopyBtn').style.display = editing ? '' : 'none';
}
