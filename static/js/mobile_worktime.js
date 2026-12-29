// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Seite /m/worktime. Wie am PC (wtOnKindChange, wtOnKindChosen): Beginn, Ende, Pause und Arbeitsort gehören nur zur Art „Arbeit“. Bei jeder anderen Art sind die Felder
// gesperrt und werden nicht mitgeschickt – sonst stünden die Angaben des letzten Arbeitstags in einem Urlaubstag. Auch sein Kunde fällt weg, wenn der Nutzer ihn
// nicht selbst gewählt hat: Ein Urlaubstag mit einem Kunden stünde nur auf dessen Stundenzettel. Zurück zur Arbeit ist er wieder da. Ein frei eingetragener
// Arbeitsort gehört zum Kunden des letzten Eintrags: Für einen anderen gilt dessen Ort, und der Text darunter sagt es.

(function () {
  var kind = document.querySelector('select[name="kind"]');
  if (!kind) return;
  var customer = document.querySelector('select[name="customer_id"]');
  var place = document.getElementById('mPlace');
  var shown = place.textContent;
  var chosen = false;
  var left = '';
  var wasWork = true;
  function where() {
    var foreign = place.dataset.mode === 'other' && customer.value !== place.dataset.customer;
    document.querySelector('[name="location_mode"]').value = foreign ? 'customer' : place.dataset.mode;
    place.textContent = foreign ? 'Arbeitsort: Ort des Kunden. Ändern am PC.' : shown;
  }
  function lock() {
    wasWork = kind.value === 'work';
    ['start_time', 'end_time', 'pause_minutes', 'location_mode', 'location_city'].forEach(function (name) {
      document.querySelector('[name="' + name + '"]').disabled = !wasWork;
    });
    place.hidden = !wasWork;
    where();
  }
  customer.addEventListener('change', function () { chosen = true; where(); });
  kind.addEventListener('change', function () {
    var work = kind.value === 'work';
    if (wasWork && !work && !chosen) { left = customer.value; customer.value = ''; }
    if (!wasWork && work && !chosen && !customer.value) customer.value = left;
    lock();
  });
  window.addEventListener('pageshow', function () {         /* „Zurück“ setzt die Felder wieder ein, ohne dass jemand sie ändert */
    var work = kind.value === 'work';
    if (customer.value !== (work ? place.dataset.customer : '')) chosen = true;
    if (!work && !chosen) left = place.dataset.customer;
    lock();
  });
  lock();
})();
