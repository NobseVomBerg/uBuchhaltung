// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Formular einer Anlage (pages_assets._asset_form): Die Kategorie belegt Nutzungsdauer und Methode vor, den AfA-Plan darunter rechnet der Server (GET /assets/plan).
// Das Skript läuft beim Öffnen über den Stift noch einmal: oben nur var und function, nie const oder let.

var ASSET_DATA = JSON.parse(document.getElementById('assets_data').textContent);
var assetCategories = ASSET_DATA.assetCategories;
var assetPlanRequest = assetPlanRequest || 0;           // nur die jüngste Antwort gilt

function prefillFromCategory() {
    const form = document.getElementById('asset_form').elements, category = assetCategories[form['asset_category_id'].value];
    if (!category || !document.getElementById('afa_preview')) return;
    form['useful_life_years'].value = category.years;
    form['depreciation_method'].value = category.method === 'linear' ? 'linear' : 'degressive';
    form['depreciation_method'].dataset.both = category.method === 'both' ? '1' : '';
    updatePreview();
}

// Die Methode selbst gewählt: Der Hinweis auf beide Methoden gilt nicht mehr
function chooseMethod(select) {
    select.dataset.both = '';
    updatePreview();
}
function updatePreview() {
    const form = document.getElementById('asset_form').elements, box = document.getElementById('afa_preview');
    if (!box) return;                                    // die AfA einer Erweiterung steckt im Plan der Hauptanlage
    const method = form['depreciation_method'], rate = form['degressive_rate'], linear = method.value === 'linear';
    document.getElementById('degressive_row').hidden = rate.disabled = linear;
    // Ein Satz, den der Nutzer eingetragen hat oder der gespeichert ist, bleibt. Der vorgeschlagene gehört zu den alten Angaben: Er ist weg, bis die Antwort den neuen bringt
    const own = rate.value !== (rate.dataset.proposed || '') ? rate.value : '';
    if (!own) rate.value = rate.dataset.proposed = '';
    const turn = ++assetPlanRequest;
    fetch('/assets/plan?' + new URLSearchParams({asset: ASSET_DATA.assetId, price: form['purchase_price'].value, date: form['purchase_date'].value,
            years: form['useful_life_years'].value, method: method.value, rate: own, status: form['status'] ? form['status'].value : ''})).then(r => r.json()).then(answer => {
        if (turn !== assetPlanRequest) return;
        if (!answer.success) throw new Error(answer.error);
        if (method.dataset.both && answer.possible === linear) {      // die Kategorie erlaubt beides: degressiv nur, wo es möglich ist
            method.value = linear ? 'degressive' : 'linear';
            updatePreview();
            return;
        }
        if (!own && !rate.value) rate.value = rate.dataset.proposed = answer.rate;
        const note = document.getElementById('degressive_note');
        note.textContent = answer.note;
        note.className = answer.warn ? 'warnColor' : 'muted';
        document.getElementById('afa_table').replaceChildren(...answer.rows.map(row => {
            const line = document.createElement('tr');
            line.append(...row.map((text, column) => {
                const cell = document.createElement('td');
                cell.textContent = text;
                if (column > 0 && column < 4) cell.className = column === 1 ? 'num planWide' : 'num';
                return cell;
            }));
            return line;
        }));
        box.style.display = answer.rows.length ? 'block' : 'none';
    }).catch(() => { if (turn === assetPlanRequest) box.style.display = 'none'; });
}
