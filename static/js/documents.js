// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Bausteine der Masken von Rechnung und Angebot (pages_invoice.mixed_tax_script), vor dem Skript der Seite (invoice.js, quote.js) – dort steht articlesData.
// Nur var und function; Werte nur über .value, .textContent und createElement, nie als Markup.

var DOCUMENTS_DATA = JSON.parse(document.getElementById('documents_data').textContent);

// ── Steuersatz aus den Stammdaten ──
// Eine Option der Auswahl trägt, was ihr Eintrag mitbringt, in Attributen: data-rate (der Satz als Prozentzahl), data-entry
// (die ID des Eintrags; 0: der gespeicherte Stand, dessen Eintrag es nicht mehr gibt – der Server lehnt ihn immer ab), data-exempt und data-reason (steuerfrei und sein
// Grund). Eine Option ohne diese Attribute trägt nur einen Satz: ihr Wert (so schickt die Maske den Payload von früher, ohne ID).

// Der Satz einer Option als Text (Prozentzahl).
function mixOptionRate(option) {
    var rate = option.getAttribute('data-rate');
    return rate === null ? option.value : rate;
}

// Die ID des Eintrags einer Option (0: gespeicherter Stand) oder null: Die Option trägt nur einen Satz.
function mixOptionEntry(option) {
    var entry = option.getAttribute('data-entry');
    return entry === null ? null : parseInt(entry, 10);
}

function mixOptionExempt(option) {
    return option.hasAttribute('data-exempt');
}

// Die gewählte Option eines Auswahlfelds oder null.
function mixChosen(select) {
    return select ? (select.options[select.selectedIndex] || null) : null;
}

// Gibt es unter den Optionen der Liste eine mit diesem Wert?
function mixListed(value) {
    for (var i = 0; i < MIX_RATES.length; i++) {
        if (MIX_RATES[i].value === value) return true;
    }
    return false;
}

// Das Feld „Mehrwertsteuer“ im Kopf (ohne das Häkchen „Steuersatz je Position“): die gewählte Option, ihre ID für den Payload und der Satz im versteckten Feld.
function mixHeadChosen() {
    return mixChosen(document.getElementById('tax_choice'));
}

// Die ID des Eintrags, den der Kopf gewählt hat, oder null (ein Satz ohne Eintrag): Nur sie geht als taxRateId mit.
function mixHeadEntry() {
    var option = mixHeadChosen();
    return option ? mixOptionEntry(option) : null;
}

// Die ID des Eintrags einer Zeile oder null.
function mixRowEntry(row) {
    var option = mixChosen(row.querySelector('.item-tax'));
    return option ? mixOptionEntry(option) : null;
}

// Wählt der Nutzer im Kopf einen Eintrag, trägt das versteckte Feld seinen Satz, und die Summen ziehen nach.
function mixHeadChange() {
    var option = mixHeadChosen();
    var field = document.getElementById('tax_rate');
    if (option && field) field.value = mixOptionRate(option);
    calculateTotals();
}

// Der Hinweis unter den Auswahlfeldern: der Grund jedes gewählten steuerfreien Eintrags, so wie er auf der Rechnung steht (ohne Umsatzsteuerausweis nichts).
function mixNote() {
    var note = document.getElementById('tax_note');
    if (!note) return;
    var tax = document.getElementById('show_tax');
    var chosen = [];
    if (tax && tax.checked) {
        if (mixOn()) {
            var rows = document.querySelectorAll('.invoice-item-row');
            for (var i = 0; i < rows.length; i++) chosen.push(mixChosen(rows[i].querySelector('.item-tax')));
        } else {
            chosen.push(mixHeadChosen());
        }
    }
    var reasons = [];
    for (var j = 0; j < chosen.length; j++) {
        var reason = chosen[j] && mixOptionExempt(chosen[j]) ? chosen[j].getAttribute('data-reason') : '';
        if (reason && reasons.indexOf(reason) < 0) reasons.push(reason);
    }
    note.textContent = reasons.length ? 'Grund der Steuerbefreiung (steht so auf der Rechnung): ' + reasons.join(' | ') : '';
    note.hidden = !reasons.length;
}

// ── Steuersatz je Position ──
// Die wählbaren Steuersätze kommen vom Server (die Einträge der Stammdaten), hier steht
// kein Satz im Quelltext: [{value, label}, …] – bei einem Eintrag, den der Satz allein nicht trägt, dazu rate, id und – steuerfrei – exempt und reason
var MIX_RATES = DOCUMENTS_DATA.rates;

// Ist „Steuersatz je Position“ eingeschaltet? Das Häkchen gilt nur zusammen mit „Umsatzsteuer ausweisen“.
function mixOn() {
    var box = document.getElementById('mixed_tax');
    var tax = document.getElementById('show_tax');
    return !!(box && tax && box.checked && tax.checked);
}

// Ein Satz als Auswahlwert (die Prozentzahl als Text): dieselbe Regel wie tax_groups.rate_pct (ein Wert zwischen 0 und 1 gilt als Bruch);
// ohne lesbare Zahl ''.
function mixKey(value) {
    var number = parseFloat(value);
    if (isNaN(number)) return '';
    if (number > 0 && number < 1) number = number * 100;
    return String(Math.round(number * 100) / 100);
}

// Kennt die Liste diesen Satz als Option, die nur einen Satz trägt (ohne ID: die Vorbelegung)? Nur so eine lässt sich über den Satz allein wählen – einen Eintrag mit
// eigenem Konto oder Grund wählt der Nutzer selbst.
function mixKnown(key) {
    for (var i = 0; i < MIX_RATES.length; i++) {
        if (MIX_RATES[i].id === undefined && MIX_RATES[i].value === key) return true;
    }
    return false;
}

// Der Wert, den eine neue Zeile bekommt: die Option, die das Feld „Mehrwertsteuer“ im Kopf gewählt hat (auch ein Eintrag mit ID), solange das versteckte Feld noch ihren
// Satz trägt; sonst die Option für den Satz im Feld, wenn die Liste ihn kennt, sonst die erste der Liste.
function mixDefaultRate() {
    var field = document.getElementById('tax_rate');
    var key = field ? mixKey(field.value) : '';
    var head = mixHeadChosen();
    if (head && mixListed(head.value) && mixKey(mixOptionRate(head)) === key) return head.value;
    if (mixKnown(key)) return key;
    return MIX_RATES.length ? MIX_RATES[0].value : '';
}

// Der Wert einer Artikelzeile: Trägt GENAU EINE Option der Liste den Satz des Artikels (vom Server als Satz geliefert) – mit oder ohne ID eines Eintrags der Stammdaten –, ist es
// diese. Bei keiner oder mehreren die Option, die den Satz allein trägt (die Vorbelegung), sonst wie eine neue Zeile.
function mixArticleRate(article) {
    var key = article.mixRate;
    var wanted = key ? mixKey(key) : '';
    var found = '';
    var count = 0;
    for (var i = 0; wanted !== '' && i < MIX_RATES.length; i++) {
        var rate = MIX_RATES[i].rate === undefined ? MIX_RATES[i].value : MIX_RATES[i].rate;
        if (mixKey(rate) === wanted) {
            found = MIX_RATES[i].value;
            count++;
        }
    }
    if (count === 1) return found;
    return (key && mixKnown(key)) ? key : mixDefaultRate();
}

// Die Zelle „USt“ einer neuen Zeile: dieselben Optionen wie die Zeilen, die der Server schreibt, mit denselben Attributen; ``key`` ist der Wert der gewählten.
function mixAddCell(row, key) {
    var select = document.createElement('select');
    select.className = 'item-tax';
    for (var i = 0; i < MIX_RATES.length; i++) {
        var option = document.createElement('option');
        option.value = MIX_RATES[i].value;
        option.textContent = MIX_RATES[i].label;
        if (MIX_RATES[i].id !== undefined) {
            option.setAttribute('data-rate', MIX_RATES[i].rate);
            option.setAttribute('data-entry', String(MIX_RATES[i].id));
        }
        if (MIX_RATES[i].exempt) {
            option.setAttribute('data-exempt', '1');
            option.setAttribute('data-reason', MIX_RATES[i].reason);
        }
        select.appendChild(option);
    }
    select.value = key;
    var cell = document.createElement('td');
    cell.className = 'mixedTaxCol';
    cell.appendChild(select);
    row.insertBefore(cell, row.querySelector('.item-price').parentNode);
}

// Wählt der Nutzer in einer Zeile einen Satz, hält die Zeile ihn fest (auch wenn das Häkchen später neu gesetzt wird), und die Summen ziehen nach.
function mixAttach(row) {
    var select = row.querySelector('.item-tax');
    if (!select) return;
    select.addEventListener('change', function () {
        row.setAttribute('data-mix-pinned', '1');
        calculateTotals();
    });
}

// Das Häkchen wurde gesetzt oder entfernt. Beim Einschalten bekommt jede Zeile, deren Satz der Nutzer nicht selbst gewählt hat, den Vorgabesatz.
function mixToggle() {
    var box = document.getElementById('mixed_tax');
    if (box && box.checked) {
        var key = mixDefaultRate();
        var rows = document.querySelectorAll('.invoice-item-row');
        for (var i = 0; i < rows.length; i++) {
            var select = rows[i].querySelector('.item-tax');
            if (select && key && !rows[i].hasAttribute('data-mix-pinned')) select.value = key;
        }
    }
    calculateTotals();
}

// Hält die Maske in Ordnung: Das Häkchen gibt es nur mit „Umsatzsteuer ausweisen“ (ohne dieses ist es aus und gesperrt, in einer gesperrten Rechnung
// bleibt es gesperrt), die Spalte „USt“ steht nur mit dem Häkchen da (Klasse an der Tabelle), und die Summenzeilen der Tabelle werden um die Spalte breiter.
function mixSync() {
    var box = document.getElementById('mixed_tax');
    var tax = document.getElementById('show_tax');
    var table = document.querySelector('.invoice-items');
    if (!box || !tax || !table) return;
    if (!tax.checked) box.checked = false;
    box.disabled = !!(tax.disabled || !tax.checked);
    var on = mixOn();
    if (on) table.classList.add('mixedTaxOn'); else table.classList.remove('mixedTaxOn');
    var cells = table.querySelectorAll('tfoot td[colspan]');
    for (var i = 0; i < cells.length; i++) {
        if (!cells[i].hasAttribute('data-span')) cells[i].setAttribute('data-span', cells[i].getAttribute('colspan'));
        cells[i].setAttribute('colspan', String(Number(cells[i].getAttribute('data-span')) + (on ? 1 : 0)));
    }
}

// Die Steuer einer Satzgruppe in Cent: Nettosumme (Cent) mal Satz, kaufmännisch gerundet (halb weg von null) – so, wie der Server es tut (tax_groups.group_tax), und nur mit ganzen
// Zahlen, nie mit Zwischenwerten als Kommazahl. Zweistufig (money.tax_from_net rundet auf Minor Units, round_minor danach auf den Cent) für eine Gruppe ohne Eintrag der
// Stammdaten; EINMAL gerundet (``exact``, EN 16931: das Netto mal der Satz, dann auf den Cent) für eine Gruppe, deren Positionen die Momentaufnahme eines Eintrags tragen.
function mixTax(net, percent, exact) {
    if (isNaN(percent) || !isFinite(net)) return 0;
    var rate = artDecimal(percent);
    var product = BigInt(net) * rate.units;
    var places = rate.places + 2;                      // Nachkommastellen des Produkts in Cent: die des Satzes und zwei für das Prozent
    return Number(exact ? artRound(product, places, 0) : artRound(artRound(product, places, 2), 2, 0));
}

// Die Beschriftung des Satzes der gewählten Option in der Summenzeile: „steuerfrei“ für einen steuerfreien Eintrag, sonst der Satz mit Komma (ohne lesbaren Satz der Text
// der Option, bei der leeren Auswahl „– wählen –“).
function mixLabel(select) {
    var option = mixChosen(select);
    if (!option) return '';
    if (mixOptionExempt(option)) return 'steuerfrei';
    var rate = mixOptionRate(option);
    return isNaN(parseFloat(rate)) ? option.textContent : rate.replace('.', ',') + ' %';
}

// Die Satzgruppen, nach Satz absteigend; Beträge in Cent (ganze Zahlen). Das Netto einer Position ist die Zahl, die ihre Zeile zeigt. Eine Gruppe rechnet einstufig
// (``exact``), wenn jede ihrer Positionen die Momentaufnahme eines Eintrags trägt (die Option hat eine ID) – wie der Server.
function mixGroups() {
    var rows = document.querySelectorAll('.invoice-item-row');
    var byKey = {};
    var groups = [];
    for (var i = 0; i < rows.length; i++) {
        var select = rows[i].querySelector('.item-tax');
        if (!select) continue;
        var option = mixChosen(select);
        var key = option ? mixOptionRate(option) : select.value;
        if (!Object.prototype.hasOwnProperty.call(byKey, key)) {
            byKey[key] = {key: key, percent: parseFloat(key), label: mixLabel(select), net: 0, tax: 0, exact: true};
            groups.push(byKey[key]);
        }
        if (!option || mixOptionEntry(option) === null) byKey[key].exact = false;
        byKey[key].net += rowCents(rows[i]);
    }
    groups.sort(function (a, b) {
        return (isNaN(b.percent) ? -1e9 : b.percent) - (isNaN(a.percent) ? -1e9 : a.percent);
    });
    for (var j = 0; j < groups.length; j++) groups[j].tax = mixTax(groups[j].net, groups[j].percent, groups[j].exact);
    return groups;
}

function mixRateRow(group) {
    var row = document.createElement('tr');
    row.className = 'totals-row mixRateRow';
    var name = document.createElement('td');
    name.setAttribute('colspan', '6');
    name.setAttribute('data-span', '5');
    name.textContent = (group.label === 'steuerfrei' ? group.label.charAt(0).toUpperCase() + group.label.slice(1) : 'Mehrwertsteuer ' + group.label) + ' auf ' + fmtDe(group.net / 100) + ' € netto:';
    var amount = document.createElement('td');
    var strong = document.createElement('strong');
    strong.textContent = fmtDe(group.tax / 100) + ' €';
    amount.appendChild(strong);
    var spare = document.createElement('td');
    spare.className = 'no-pdf';
    row.appendChild(name);
    row.appendChild(amount);
    row.appendChild(spare);
    return row;
}

// Der Summenblock, den calculateTotals am Ende ruft: Mit dem Häkchen steht an der Stelle der einen Steuerzeile je Satz eine Zeile; Netto, Steuer und
// Gesamtbetrag kommen aus den Gruppen (die Steuer je Gruppe auf den Cent gerundet, nie je Position). Das ist nur die Anzeige: Maßgeblich rechnet der Server.
// Ohne das Häkchen bleibt die Steuerzeile, wie calculateTotals sie rechnet; der Hinweis zum Grund einer Steuerbefreiung (``mixNote``) folgt in beiden Fällen dem Stand.
function mixTotals() {
    mixSync();
    var table = document.querySelector('.invoice-items');
    if (!table) return;
    var old = table.querySelectorAll('.mixRateRow');
    for (var i = 0; i < old.length; i++) old[i].parentNode.removeChild(old[i]);
    var anchor = document.getElementById('tax_row');
    mixNote();
    var selects = table.querySelectorAll('.item-tax');
    for (var k = 0; k < selects.length; k++) {         // eine lange Bezeichnung zeigt das Feld nur zum Teil: ganz im Tooltip
        var chosen = mixChosen(selects[k]);
        selects[k].title = chosen ? chosen.textContent : '';
    }
    if (!mixOn() || !anchor) return;
    anchor.style.display = 'none';
    var groups = mixGroups();
    var net = 0;
    var tax = 0;
    for (var j = 0; j < groups.length; j++) {
        net += groups[j].net;
        tax += groups[j].tax;
        anchor.parentNode.insertBefore(mixRateRow(groups[j]), anchor);
    }
    showTotals(net, tax);
}

// Der Satz einer Zeile als Zahl (Prozent), so, wie das Formular ihn schickt – ohne Wahl NaN (im JSON null: der Server fragt dann nach).
function mixRowRate(row) {
    var select = row.querySelector('.item-tax');
    var option = mixChosen(select);
    return parseFloat(option ? mixOptionRate(option) : select.value);
}

// Beim Laden: Eine Rechnung mit Steuersatz je Position behält die Sätze ihrer Zeilen, auch wenn das Häkchen aus- und wieder eingeschaltet wird.
function mixInit() {
    if (!mixOn()) return;
    var rows = document.querySelectorAll('.invoice-item-row');
    for (var i = 0; i < rows.length; i++) rows[i].setAttribute('data-mix-pinned', '1');
}
mixInit();

// ── Abweichung vom Artikel ──
// Nur die Anzeige: liest die Zeilen und schreibt nur Klassen und Tooltips – Payload, Summen und Sperre bleiben, wie sie sind. Die Seiten rufen artMark nach dem Laden und nach
// dem Hinzufügen und Entfernen einer Zeile; alles andere (Eingaben in einer Zeile, „Steuersatz je Position“, „Umsatzsteuer ausweisen“, „Mehrwertsteuer“ im Kopf) löst es über
// die Ereignisse der Tabelle aus. Das „+“ (POST /articles/quick-add) gibt es nur an einer Zeile OHNE Artikel und legt aus ihr einen NEUEN Artikel an – ein vorhandener wird nie
// geändert, und an einer Zeile, die von ihrem Artikel abweicht, übernähme es den Tippfehler als neuen Artikel und schaltete die Warnung ab.
var ART_TEXTS = DOCUMENTS_DATA.texts;

// Die Artikel nach normalisiertem Namen (artNames), einmal aufgebaut und nicht je Zeile und Tastendruck; null: noch nicht aufgebaut. Wer articlesData ändert, setzt es zurück (artSend).
var artIndex = null;

// Ein Text zum Vergleich der Namen: Leerraum zusammengefasst und außen entfernt, Kleinbuchstaben (dieselbe Regel wie article_key auf dem Server beim Anlegen).
function artNorm(text) {
    return String(text === null || text === undefined ? '' : text).replace(/\s+/g, ' ').trim().toLowerCase();
}

// Eine Einheit zum Vergleich: außen ohne Leerraum, Kleinbuchstaben.
function artLow(text) {
    return String(text === null || text === undefined ? '' : text).trim().toLowerCase();
}

// Beginnt der Text mit einem Buchstaben, einer Ziffer oder einem Zeichen, das zum Buchstaben gehört (Akzent)? Dann endet ein Name davor nicht an einer Wortgrenze.
function artWordStart(text) {
    return /^[\p{L}\p{M}\p{N}]/u.test(text);
}

// Beginnt der Text (normalisiert) mit diesem Namen (normalisiert), und danach folgt das Ende oder ein Zeichen, das kein Buchstabe und keine Ziffer ist?
function artStarts(text, name) {
    return name !== '' && text.indexOf(name) === 0 && !artWordStart(text.slice(name.length));
}

// Die Artikel nach normalisiertem Namen. Namen unter 3 Zeichen fehlen (sie nehmen an der Namenssuche nicht teil); tragen mehrere Artikel denselben normalisierten Namen, gilt der mit der
// kleinsten ID (zwei verschiedene Namen derselben Länge können nie beide der Anfang desselben Textes sein: weitere gleich lange Treffer gibt es nicht). Aufgebaut wird beim ersten Gebrauch
// und neu, wenn articlesData ein anderes Objekt ist (die Tests setzen es neu) oder artSend einen Artikel dazugelegt hat.
function artNames() {
    if (artIndex !== null && artIndex.source === articlesData) return artIndex.names;
    var names = new Map();
    var keys = Object.keys(articlesData);
    for (var i = 0; i < keys.length; i++) {
        var article = articlesData[keys[i]];
        var name = artNorm(article.name);
        if (Array.from(name).length < 3) continue;
        var known = names.get(name);
        if (known === undefined || Number(article.id) < Number(known.id)) names.set(name, article);
    }
    artIndex = {source: articlesData, names: names};
    return names;
}

// Der Artikel einer Zeile oder null. 1. Trägt die Zeile data-article-id (frisch aus der Artikelsuche gewählt), gibt es den Artikel und beginnt die Beschreibung noch mit seinem Namen
// (artStarts): dieser – wer die Beschreibung auf etwas anderes umschreibt, hat einen anderen Artikel gemeint. 2. Sonst der Artikel mit dem LÄNGSTEN Namen, mit dem die Beschreibung
// beginnt und nach dem das Ende oder ein Zeichen folgt, das kein Buchstabe und keine Ziffer ist („Beratung“ trifft nicht „Beratungspaket“). Dafür wird nur gefragt, ob ein Anfang der
// Beschreibung bis zu einer Wortgrenze ein Name ist – der Aufwand hängt an der Länge des Texts, nicht an der Zahl der Artikel. Rein: nichts wird geschrieben.
function artFind(row) {
    var field = row.querySelector('.item-description');
    var text = artNorm(field ? field.value : '');
    var id = row.getAttribute('data-article-id');
    if (id !== null && Object.prototype.hasOwnProperty.call(articlesData, id) && artStarts(text, artNorm(articlesData[id].name))) return articlesData[id];
    var names = artNames();
    var ends = [];
    var boundary = /[^\p{L}\p{M}\p{N}]/gu;
    var hit;
    while ((hit = boundary.exec(text)) !== null) ends.push(hit.index);
    ends.push(text.length);
    for (var i = ends.length - 1; i >= 0; i--) {
        var article = names.get(text.slice(0, ends[i]));
        if (article !== undefined) return article;
    }
    return null;
}

// Eine Dezimalzahl – der Text eines Zahlenfelds oder eine Zahl – als ganze Zahl (BigInt) und Zahl der Nachkommastellen: {units, places}. Der Text wird Ziffer für Ziffer gelesen, nie als
// Gleitkommazahl gerechnet (1.005 ist 1005 mit 3 Stellen, nicht 1.00499…); auch die Schreibweise mit Exponent (8.5e1). Leer oder keine Zahl: 0, wie die Summenrechnung der Maske es liest.
function artDecimal(value) {
    var match = /^\s*([+-]?)(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?\s*$/.exec(String(value));
    var fraction = match && match[3] ? match[3] : '';
    if (!match || match[2] + fraction === '') return {units: BigInt(0), places: 0};
    var places = fraction.length - (match[4] ? parseInt(match[4], 10) : 0);
    var units = BigInt(match[2] + fraction);
    if (places < 0) {
        units = units * BigInt('1' + '0'.repeat(Math.min(-places, 400)));
        places = 0;
    } else if (places > 400) {
        units = BigInt(0);
        places = 0;
    }
    return {units: match[1] === '-' ? -units : units, places: places};
}

// Eine Dezimalzahl als ganze Zahl mit genau so vielen Nachkommastellen (places ist mindestens ihre eigene Zahl).
function artScale(decimal, places) {
    return decimal.units * BigInt('1' + '0'.repeat(places - decimal.places));
}

// Weicht der Preis der Zeile vom Preis des Artikels ab? Genau dann, wenn der Unterschied mindestens einen halben Cent beträgt – in Dezimalzahlen gerechnet, ohne die Gleitkomma-Falle
// (85.005 gegen 85.01: als Gleitkomma ist die Differenz 0.00499…, in Dezimalzahlen genau 0.005).
function artPriceDiffers(rowValue, articleValue) {
    var row = artDecimal(rowValue);
    var article = artDecimal(articleValue);
    var places = Math.max(row.places, article.places, 3);
    var difference = artScale(row, places) - artScale(article, places);
    if (difference < BigInt(0)) difference = -difference;
    return difference * BigInt(2) >= BigInt('1' + '0'.repeat(places - 2));
}

// Eine ganze Zahl (BigInt) mit places Nachkommastellen auf target Stellen gerundet, ab der Hälfte weg von null (ROUND_HALF_UP wie in money.py).
function artRound(units, places, target) {
    if (places <= target) return units * BigInt('1' + '0'.repeat(target - places));
    var unit = BigInt('1' + '0'.repeat(places - target));
    var magnitude = units < BigInt(0) ? -units : units;
    var quotient = magnitude / unit;
    if (magnitude % unit * BigInt(2) >= unit) quotient = quotient + BigInt(1);
    return units < BigInt(0) ? -quotient : quotient;
}

// Ein Preis auf zwei Nachkommastellen, ab der Hälfte aufgerundet (wie money.round_to_cent auf dem Server: einmal und exakt), als Zahl; leer oder keine Zahl: 0. Das ist der Wert, den das
// „+“ schickt – und den die Rückfrage zeigt: EINE Funktion für beides.
function artPrice(value) {
    var decimal = artDecimal(value);
    return Number(artRound(decimal.units, decimal.places, 2)) / 100;
}

// Ein Satz (Prozentzahl als Text, wie mixKey ihn schreibt) für einen Tooltip, mit Dezimalkomma.
function artRateText(key) {
    return key.replace('.', ',') + ' %';
}

// Der Satz des Artikels als Auswahlwert: mixRate vom Server, sonst aus taxRate; '' – er lässt sich nicht lesen, dann gibt es nichts zu vergleichen.
function artArticleRate(article) {
    return article.mixRate ? mixKey(article.mixRate) : mixKey(article.taxRate);
}

// Die Bezeichnung der ersten Option der Auswahl einer Zeile, die diesen Satz trägt – sonst der Satz selbst.
function artOptionLabel(select, key) {
    var options = select ? select.options : [];
    for (var i = 0; i < options.length; i++) {
        if (mixKey(mixOptionRate(options[i])) === key) return options[i].textContent;
    }
    return artRateText(key);
}

// Die Abweichungen einer Zeile vom Artikel als Tooltip-Texte ('' = keine): Einheit, Netto-Einzelpreis, Satz der Auswahl der Zeile (tax, nur mit „Steuersatz je Position“) und
// Satz des Belegs (head, ohne das Häkchen; markiert wird die Zelle der Positionsnummer). Menge und Beschreibung werden nie verglichen; ohne Steuerausweis gibt es keine Steuer-Markierung.
function artDeviations(row, article) {
    var found = {unit: '', price: '', tax: '', head: ''};
    var unit = row.querySelector('.item-unit');
    if (unit && artLow(unit.value) !== artLow(article.unit)) found.unit = ART_TEXTS.article + article.unit;
    var price = row.querySelector('.item-price');
    if (price && artPriceDiffers(price.value, article.price)) found.price = ART_TEXTS.article + fmtDe(article.price);
    var tax = document.getElementById('show_tax');
    var wanted = artArticleRate(article);
    if (!tax || !tax.checked || wanted === '') return found;
    if (mixOn()) {
        var select = row.querySelector('.item-tax');
        var option = mixChosen(select);
        if (select && mixKey(option ? mixOptionRate(option) : select.value) !== wanted) found.tax = ART_TEXTS.article + artOptionLabel(select, wanted);
    } else {
        var own = mixKey(document.getElementById('tax_rate').value);
        if (own !== '' && own !== wanted) found.head = ART_TEXTS.article + artRateText(wanted) + ART_TEXTS.document + artRateText(own);
    }
    return found;
}

// Ein Feld markieren (text = der Tooltip bei einer Abweichung) oder die Markierung löschen (text = ''). Ohne Abweichung verschwinden Klasse und Tooltip; das Auswahlfeld des Satzes
// bekommt den Tooltip zurück, den mixTotals ihm gibt (die Bezeichnung der gewählten Option), die übrigen Felder haben keinen. Ein Feld ohne Markierung bleibt unberührt.
function artSet(field, text) {
    if (!field) return;
    if (text) {
        field.classList.add('itemDeviates');
        field.title = text;
    } else if (field.classList.contains('itemDeviates')) {
        field.classList.remove('itemDeviates');
        var chosen = field.classList.contains('item-tax') ? mixChosen(field) : null;
        field.title = chosen ? chosen.textContent : '';
    }
}

// Das „+“ einer Zeile (type=button) in ihrer letzten Zelle hinter dem ✕: angelegt wird es einmal, sichtbar ist es nur an einer Zeile mit itemCanSave (buch.css).
function artButton(row) {
    var found = row.querySelector('.itemAddArticle');
    if (found) return found;
    var cell = row.querySelector('td.no-pdf');
    if (!cell) return null;
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'itemAddArticle';
    button.textContent = '+';
    button.title = ART_TEXTS.add;
    button.addEventListener('click', function () { artAdd(row); });
    cell.appendChild(button);
    return button;
}

// Eine Zeile markieren: Mit Beschreibung und ohne Artikel trägt sie itemNoArticle (Rand links) und itemCanSave (zeigt das „+“), mit Artikel bekommt jedes Feld, das abweicht, itemDeviates und
// seinen Tooltip – aber kein „+“: Es übernähme den Tippfehler als neuen Artikel. Eine Zeile ohne Beschreibung bleibt ohne Markierung (das Speichern übergeht sie).
function artMarkRow(row) {
    var description = row.querySelector('.item-description');
    var named = !!description && artNorm(description.value) !== '';
    var article = named ? artFind(row) : null;
    var found = article ? artDeviations(row, article) : {unit: '', price: '', tax: '', head: ''};
    artSet(row.querySelector('.item-unit'), found.unit);
    artSet(row.querySelector('.item-price'), found.price);
    artSet(row.querySelector('.item-tax'), found.tax);
    artSet(row.querySelector('td:first-child'), found.head);
    var without = named && !article;
    if (without) row.classList.add('itemNoArticle'); else row.classList.remove('itemNoArticle');
    if (without) row.classList.add('itemCanSave'); else row.classList.remove('itemCanSave');
    artButton(row);
}

// Alle Zeilen markieren – nicht in einer gesperrten Rechnung (versendet, storniert, Stornorechnung): dort läuft nichts, und es gibt kein „+“.
function artMark() {
    var locked = document.getElementById('invoice_locked');
    if (locked && locked.value === 'true') return;
    var rows = document.querySelectorAll('.invoice-item-row');
    for (var i = 0; i < rows.length; i++) artMarkRow(rows[i]);
}

// Der Satz einer Zeile als Zahl (Prozent), wie das Speichern ihn schickt: ohne Steuerausweis 0, mit „Steuersatz je Position“ der der Auswahl, sonst der Satz des Belegs; ohne lesbaren Satz NaN.
function artRowRate(row) {
    var tax = document.getElementById('show_tax');
    if (!tax || !tax.checked) return 0;
    return mixOn() ? mixRowRate(row) : parseFloat(document.getElementById('tax_rate').value);
}

// Das „+“ wurde geklickt: nach Rückfrage (die Zeile als Text) die Position als neuen Artikel anlegen – nur eine Zeile ohne Artikel (itemCanSave), auch wenn das Stylesheet das „+“ nicht
// versteckt. Der Name ist die Beschreibung (Leerraum zusammengefasst, höchstens 200 Zeichen), der Preis der auf zwei Stellen gerundete (artPrice), den die Rückfrage zeigt.
function artAdd(row) {
    if (!row.classList.contains('itemCanSave')) return;
    var name = Array.from(row.querySelector('.item-description').value.replace(/\s+/g, ' ').trim()).slice(0, 200).join('').trim();
    var unit = row.querySelector('.item-unit').value.trim();
    var price = artPrice(row.querySelector('.item-price').value);
    var rate = artRowRate(row);
    var text = ART_TEXTS.question + name + ' · ' + unit + ' · ' + fmtDe(price) + ' € · ' + (isNaN(rate) ? '?' : String(rate).replace('.', ',')) + ' %';
    appConfirm(text, function () { artSend(row, {name: name, unit: unit, price: price, taxRate: rate}); });
}

// Den Artikel anlegen lassen (ein JSON-POST, das Token hängt die Fußzeile an). Gelingt es, kennt die Zeile ihn (data-article-id) und artMark läuft neu; sonst steht der Satz des Servers
// oder der feste Satz in der Meldung – nie der Text einer Ausnahme. Gibt das Versprechen zurück (die Tests warten darauf).
function artSend(row, article) {
    return fetch('/articles/quick-add', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(article)})
        .then(function (response) { return response.json(); })
        .then(function (data) {
            if (!data || !data.success || !data.article) {
                appMsg((data && data.error) || ART_TEXTS.failed, 'error');
                return;
            }
            articlesData[String(data.article.id)] = data.article;
            artIndex = null;
            row.setAttribute('data-article-id', String(data.article.id));
            artMark();
            appMsg(ART_TEXTS.saved, 'success');
        })
        .catch(function (error) { appMsg(appErrorText(error, ART_TEXTS.failed), 'error'); });
}

// Die Tabelle der Positionen hört auf input und change: Jede Eingabe in einer Zeile und jedes Umschalten im Fuß der Tabelle markiert neu (nach den Zuhörern der Felder selbst).
function artInit() {
    var table = document.querySelector('.invoice-items');
    if (!table) return;
    table.addEventListener('input', artMark);
    table.addEventListener('change', artMark);
}
artInit();

// ── Positionen und Summen ──
// EINMAL für beide Masken. Gerechnet wird wie beim Speichern (server.handlers.recompute_invoice_totals, tax_groups.group_tax): in ganzen Zahlen und mit denselben
// Rundungen, nie mit einer Kommazahl als Zwischenwert – was die Maske zeigt, wird auf den Cent gespeichert und gedruckt.

// Ein Betrag in Euro, deutsch geschrieben (Tausenderpunkt, Dezimalkomma): nur für die Anzeige, zurückgelesen wird er nie
function fmtDe(n) { return n.toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2}); }

// Die Menge einer Zeile – Anzeige und Speichern lesen sie hier: eine lesbare Zahl bleibt, wie sie ist (auch 0),
// ein leeres oder unlesbares Feld ist 1 (so rechnet der Server eine leere Menge)
function rowQuantity(row) {
    var quantity = parseFloat(row.querySelector('.item-quantity').value);
    return isFinite(quantity) ? quantity : 1;
}

// Der Einzelpreis einer Zeile – Anzeige und Speichern lesen ihn hier; ohne lesbare Zahl 0
function rowPrice(row) {
    return parseFloat(row.querySelector('.item-price').value) || 0;
}

// Die Bezeichnung einer Zeile, wie das Speichern sie schickt: Das einzeilige Feld zeigt einen mehrzeiligen Text mit Leerzeichen (data-text trägt ihn); solange ihn
// niemand ändert, geht er so zurück, wie er gespeichert ist
function rowText(row) {
    var field = row.querySelector('.item-description');
    var stored = field.getAttribute('data-text');
    return stored !== null && field.value === field.defaultValue ? stored : field.value;
}

// Das Netto einer Zeile in Cent, mit den Rundungen des Servers: der Preis auf vier Nachkommastellen, mal die Menge wieder auf vier, dann auf den Cent
function rowCents(row) {
    var price = artDecimal(rowPrice(row));
    var quantity = artDecimal(rowQuantity(row));
    var product = artRound(price.units, price.places, 4) * quantity.units;
    return Number(artRound(artRound(product, quantity.places, 0), 2, 0));
}

function calculateRowTotal(row) {
    var cents = rowCents(row);
    row.querySelector('.item-total').textContent = fmtDe(cents / 100) + ' €';
    return cents;
}

// Die Summen (Cent) unter der Tabelle; das Speichern einer Rechnung schickt sie in Euro mit, maßgeblich rechnet der Server
var docTotals = {net: 0, tax: 0, gross: 0};
function showTotals(net, tax) {
    docTotals = {net: net / 100, tax: tax / 100, gross: (net + tax) / 100};
    document.getElementById('sum_net').textContent = fmtDe(docTotals.net) + ' €';
    document.getElementById('tax_base').textContent = fmtDe(docTotals.net);
    document.getElementById('tax_amount').textContent = fmtDe(docTotals.tax) + ' €';
    var strong = document.createElement('strong');
    strong.textContent = fmtDe(docTotals.gross) + ' €';
    var gross = document.getElementById('sum_gross');
    gross.textContent = '';
    gross.appendChild(strong);
}

function calculateTotals() {
    var shown = document.getElementById('show_tax').checked;
    // Der Hinweis „vorbelegt ohne Umsatzsteuer“ gilt nur, solange das Häkchen aus ist
    var note = document.getElementById('tax_prefill_note');
    if (note) note.hidden = shown;
    // USt nur ausweisen, wenn das Häkchen gesetzt ist (Kleinunternehmer §19: keine Zeile)
    var line = document.getElementById('tax_row');
    if (line) line.style.display = shown ? '' : 'none';
    var net = 0;
    var rows = document.querySelectorAll('.invoice-item-row');
    for (var i = 0; i < rows.length; i++) net += calculateRowTotal(rows[i]);
    // Trägt der Kopf einen Eintrag der Stammdaten, gilt dessen Satz, und die Steuer wird EINMAL gerundet (wie die Momentaufnahme, die der Server daraus macht)
    var entry = mixHeadEntry() !== null;
    var rate = entry ? mixOptionRate(mixHeadChosen()) : document.getElementById('tax_rate').value;
    showTotals(net, shown ? mixTax(net, parseFloat(rate), entry) : 0);
    // Steuersatz je Position: eine Steuerzeile je Satz (ohne das Häkchen räumt der Aufruf nur auf)
    mixTotals();
}

// Eine Zeile einbinden: Menge und Preis rechnen neu, und ihre Felder bekommen einen Namen, den keine andere Zeile trägt (``docNames``)
var rowNumber = 0;
function attachCalculationListeners(row) {
    row.querySelector('.item-quantity').addEventListener('input', calculateTotals);
    row.querySelector('.item-price').addEventListener('input', calculateTotals);
    mixAttach(row);
    rowNumber++;
    ['quantity', 'unit', 'description', 'price', 'tax'].forEach(function (part) {
        row.querySelector('.item-' + part).setAttribute('name', 'row' + rowNumber + '_' + part);
    });
}

// Ein Eingabefeld einer neuen Zeile, wie der Server es in die vorhandenen schreibt
function rowField(part, type, value, width) {
    var field = document.createElement('input');
    field.setAttribute('type', type);
    field.className = 'item-' + part;
    if (type === 'number') {
        field.setAttribute('min', '0');
        field.setAttribute('step', '0.01');
    }
    field.style.width = width;
    field.value = value;
    return field;
}

// Eine neue Zeile am Ende der Tabelle; gibt sie zurück
function addRow(unit, description, price, rate, articleId) {
    var remove = document.createElement('button');
    remove.setAttribute('type', 'button');
    remove.setAttribute('data-click', '["removeRow", {"$": "this"}]');
    remove.style.color = 'red';
    remove.textContent = '✕';
    var row = document.createElement('tr');
    row.className = 'invoice-item-row';
    if (articleId !== undefined) row.setAttribute('data-article-id', articleId);
    var contents = [null, rowField('quantity', 'number', '1', '60px'), rowField('unit', 'text', unit, '60px'), rowField('description', 'text', description, '100%'),
                    rowField('price', 'number', price, '80px'), null, remove];
    var cells = contents.map(function (content) {
        var cell = document.createElement('td');
        if (content) cell.appendChild(content);
        row.appendChild(cell);
        return cell;
    });
    cells[4].appendChild(document.createTextNode(' €'));
    cells[5].className = 'item-total';
    cells[5].style.textAlign = 'right';
    cells[6].className = 'no-pdf';
    mixAddCell(row, rate);
    document.querySelector('.invoice-items tbody').appendChild(row);
    attachCalculationListeners(row);
    renumberRows();
    calculateTotals();
    artMark();
    return row;
}

// Eine freie Zeile
function addFreeRow() {
    return addRow('Stk.', '', '0', mixDefaultRate());
}

// Eine Zeile aus einem Artikel
function addArticleRow(articleId) {
    var article = articlesData[articleId];
    if (!article) return null;
    return addRow(article.unit, article.description ? article.name + ' - ' + article.description : article.name, article.price, mixArticleRate(article), articleId);
}

function removeRow(button) {
    button.closest('tr').remove();
    renumberRows();
    calculateTotals();
    artMark();
}

function renumberRows() {
    var rows = document.querySelectorAll('.invoice-item-row');
    for (var i = 0; i < rows.length; i++) rows[i].querySelector('td:first-child').textContent = i + 1;
}

// Die Artikelsuche unter der Tabelle: die Treffer zum getippten Text, zu bedienen mit der Maus oder mit Pfeiltasten, Eingabe und Esc. Der erste Treffer ist
// vorgewählt, sobald etwas getippt ist – beim bloßen Hineinklicken noch keiner, damit die Eingabetaste nicht irgendeinen Artikel übernimmt
function filterArticles(query) {
    var dropdown = document.getElementById('articleDropdown');
    var wanted = query.trim().toLowerCase();
    dropdown.textContent = '';
    Object.keys(articlesData).forEach(function (id) {
        var article = articlesData[id];
        if (article.name.toLowerCase().indexOf(wanted) < 0) return;
        var option = document.createElement('div');
        option.className = 'article-option';
        option.setAttribute('data-article-id', id);
        option.addEventListener('mousedown', function () { selectArticle(id); });
        var name = document.createElement('strong');
        name.textContent = article.name;
        var meta = document.createElement('span');
        meta.className = 'article-option-meta';
        meta.textContent = article.unit + ' · ' + fmtDe(article.price) + ' € · ' + String(article.taxRate).replace('.', ',') + ' %';
        option.appendChild(name);
        option.appendChild(meta);
        dropdown.appendChild(option);
    });
    dropdown.style.display = dropdown.querySelector('.article-option') ? 'block' : 'none';
    if (wanted) searchMark(0);
}

// Den Treffer an dieser Stelle vorwählen (hinter dem letzten kommt der erste)
function searchMark(index) {
    var options = document.querySelectorAll('#articleDropdown .article-option');
    if (!options.length) return;
    var wanted = (index + options.length) % options.length;
    for (var i = 0; i < options.length; i++) {
        if (i === wanted) options[i].classList.add('article-option-active'); else options[i].classList.remove('article-option-active');
    }
    options[wanted].scrollIntoView({block: 'nearest'});
}

// Beim Hineingehen in das Suchfeld klappt die Liste auf. Beim Verlassen verschwindet sie erst nach einem Augenblick: Ein Klick auf einen Treffer kommt noch an
var articleField = document.getElementById('articleComboInput');
if (articleField) {
    articleField.addEventListener('focus', function () { filterArticles(articleField.value); });
    articleField.addEventListener('blur', function () {
        setTimeout(function () { document.getElementById('articleDropdown').style.display = 'none'; }, 150);
    });
}
function searchKey(event) {
    var dropdown = document.getElementById('articleDropdown');
    var field = document.getElementById('articleComboInput');
    var options = dropdown.querySelectorAll('.article-option');
    var marked = -1;
    for (var i = 0; i < options.length; i++) if (options[i].classList.contains('article-option-active')) marked = i;
    var open = dropdown.style.display !== 'none';
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        if (!open) {
            filterArticles(field.value);
            marked = -1;
        }
        searchMark(event.key === 'ArrowDown' ? marked + 1 : Math.max(marked, 0) - 1);
    } else if (event.key === 'Enter') {
        event.preventDefault();
        if (open && marked >= 0) selectArticle(options[marked].getAttribute('data-article-id'));
    } else if (event.key === 'Escape' && open) {
        event.preventDefault();
        dropdown.style.display = 'none';
    }
}

function selectArticle(articleId) {
    addArticleRow(articleId);
    document.getElementById('articleComboInput').value = '';
    document.getElementById('articleDropdown').style.display = 'none';
}

// ── Maske und gespeicherter Stand ──
// Dokument, Status, Kopie, Umwandlung und Storno arbeiten mit dem, was gespeichert ist – der Nutzer sieht, was in der Maske steht. Weicht beides ab, warten diese
// Aktionen, bis gespeichert ist (docBlocked). Verglichen wird mit dem Stand der Felder am Ende des Ladens (docRemember).

function docFields() {
    var fields = [];
    ['.invoice-container', '#xrechnung_fields'].forEach(function (box) {
        ['input', 'select', 'textarea', '[contenteditable]'].forEach(function (kind) {
            document.querySelectorAll(box + ' ' + kind).forEach(function (field) {
                if (field.id !== 'articleComboInput') fields.push(field);
            });
        });
    });
    return fields;
}
function docState() {
    return JSON.stringify(docFields().map(function (field) {
        if (field.getAttribute('type') === 'checkbox') return field.checked;
        if (field.getAttribute('type') === 'number') return parseFloat(field.value);       // 100.0 und 100 sind dieselbe Zahl
        return field.hasAttribute('contenteditable') ? field.innerHTML : field.value;
    }));
}
// Manche Browser setzen beim Neuladen frühere Eingaben wieder ein, noch bevor ein Skript läuft: Auch die sind nicht gespeichert
function docRefilled(field) {
    if (field.readOnly || field.disabled || field.getAttribute('type') === 'hidden' || field.hasAttribute('contenteditable')) return false;
    if (field.getAttribute('type') === 'checkbox') return field.checked !== field.hasAttribute('checked');
    if (field.tagName === 'SELECT') {
        var chosen = Array.prototype.findIndex.call(field.options, function (option) { return option.hasAttribute('selected'); });
        return field.options.length > 0 && field.selectedIndex !== Math.max(chosen, 0);
    }
    // ein einzeiliges Feld zeigt den Zeilenumbruch einer Bezeichnung nie, ein Datumsfeld nur einen Kalendertag: kein Unterschied
    var given = field.tagName === 'TEXTAREA' ? field.defaultValue : field.defaultValue.replace(/[\r\n]/g, '');
    if (field.getAttribute('type') === 'date' && !/^\d{4}-\d{2}-\d{2}$/.test(given)) given = '';
    return field.value !== given;
}
var docLoaded = null, docTexts = {}, docDirty = docFields().some(docRefilled);
var docSending = false;                 // „Speichern“ ist unterwegs: Ein zweiter Klick schickt nichts
// Aus dieser Maske ist schon ein Beleg entstanden („Zurück“ im Browser, eine verlorene Antwort): Der Server nimmt sie nicht noch einmal an und nennt ihn
// (savedId). Ob trotzdem noch einer entsteht (what), entscheidet der Nutzer – dann mit einer neuen Kennung
function docAgain(answer, what, save) {
    if (!answer.savedId) return false;
    appConfirm(answer.error + ' Trotzdem noch ' + what + ' anlegen?', function () {
        document.getElementById('mask_id').value = appUploadAttempt();
        save();
    });
    return true;
}
function docRemember(texts) {
    docTexts = texts;
    docLoaded = docState();
    docNames();
}
// Jedes Feld bekommt einen eigenen Namen: Nach „Zurück“ setzt der Browser frühere Eingaben nach dem Namen wieder ein – ohne einen nach der Reihenfolge, und nach einer neuen
// oder entfernten Zeile landete der Text einer Position in der Leitweg-ID. Versteckte Felder bleiben ohne: Welcher Beleg das ist, sagt nur der Server
function docNames() {
    docFields().forEach(function (field) {
        if (field.id && field.getAttribute('type') !== 'hidden') field.setAttribute('name', field.id);
    });
}
// Das geschieht erst nach den Skripten: Summen, Anschrift und Hinweise folgen dann den Eingaben, die dastehen (docRefresh gehört der Seite)
window.addEventListener('pageshow', function () { if (docChanged()) docRefresh(); });
// Eben gespeichert ist, was beim Absenden dastand (sent: docState() von da). own() setzt danach ein, was der Server vergeben hat (Nummer, ID, Fassung)
function docSaved(sent, own) {
    docDirty = docState() !== sent;
    own();
    docTexts.outdated = null;
    docLoaded = docState();
}
function docChanged() { return docDirty || (docLoaded !== null && docState() !== docLoaded); }
// true: Die Aktion wartet, der Grund steht in der Meldung. printed: Sie gibt den Beleg aus – dann zählt auch, was der Server als veraltet nennt
function docBlocked(printed) {
    var reason = docChanged() ? docTexts.unsaved : (printed ? docTexts.outdated : null);
    if (reason) showMessage(reason, 'warn');
    return !!reason;
}
// Dasselbe für ein Symbol der Liste: Nur der Beleg in dieser Maske kann ungespeicherte Änderungen haben
function docOpenBlocked(id, printed) {
    var own = document.getElementById('invoice_id') || document.getElementById('quote_id');
    return own.value === String(id) && docBlocked(printed);
}
// Heute als „JJJJ-MM-TT“ nach der Uhr des Nutzers: Der Tag in UTC ist nach Mitternacht noch der von gestern
function docToday() {
    var now = new Date();
    return now.getFullYear() + '-' + ('0' + (now.getMonth() + 1)).slice(-2) + '-' + ('0' + now.getDate()).slice(-2);
}
// Nach dem Speichern die Seite neu laden, mit einem Hinweis (text) erst nach delay – außer jemand schreibt schon weiter: Seine Eingaben gingen verloren
function docDone(target, text, type, delay) {
    if (docDirty) {
        showMessage((text ? text + ' ' : '') + 'Was seit dem Speichern geändert wurde, ist noch nicht gespeichert.', 'warn');
    } else if (text) {
        showMessage(text, type);
        setTimeout(function () { if (docState() === docLoaded) window.location.href = target; }, delay);
    } else {
        window.location.href = target;
    }
}
// Die Meldungszeile über dem Beleg: Ein Fehler bleibt stehen, bis die nächste Meldung kommt
var docMessageTimer = null;
function showMessage(text, type) {
    var bar = document.getElementById('invoice_msg') || document.getElementById('quote_msg');
    var styles = {
        success: 'background:#d4edda;color:#155724;border:1px solid #c3e6cb',
        error:   'background:#f8d7da;color:#721c24;border:1px solid #f5c6cb',
        warn:    'background:#fff3cd;color:#856404;border:1px solid #ffc107',
        info:    'background:#d1ecf1;color:#0c5460;border:1px solid #bee5eb'
    };
    bar.setAttribute('style', (styles[type] || styles.success) + ';display:block;padding:10px 16px;border-radius:4px;margin-bottom:10px;font-size:14px;');
    bar.textContent = text;
    clearTimeout(docMessageTimer);                  // die Uhr der vorigen Meldung blendete sonst diese aus
    if (type !== 'error') docMessageTimer = setTimeout(function () { bar.style.display = 'none'; }, 6000);
}
// Vor dem Speichern: Eine Position mit Preis, aber ohne Bezeichnung ist unvollständig – Meldung, nichts wird geschickt. Fehlt beides, ist die Zeile leer und
// verschwindet sichtbar, damit Maske und Beleg dieselben Nummern tragen (eine Zeile bleibt immer stehen)
function docRowsReady() {
    var rows = Array.prototype.slice.call(document.querySelectorAll('.invoice-item-row'));
    var blank = rows.filter(function (row) { return row.querySelector('.item-description').value.trim() === ''; });
    var priced = blank.filter(function (row) { return parseFloat(row.querySelector('.item-price').value); })[0];
    if (priced) {
        showMessage('Position ' + (rows.indexOf(priced) + 1) + ' hat einen Preis, aber keine Bezeichnung – bitte ergänzen oder die Zeile entfernen.', 'error');
        priced.querySelector('.item-description').focus();
        return false;
    }
    if (blank.length === rows.length) blank.shift();
    blank.forEach(function (row) { row.remove(); });
    if (blank.length) { renumberRows(); calculateTotals(); artMark(); }
    return true;
}
