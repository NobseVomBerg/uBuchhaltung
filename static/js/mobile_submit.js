// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// „Speichern“ schickt das Formular ab, ohne die Seite zu verlassen: Lehnt der Server ab, steht sein Satz über dem Knopf, und die Eingaben bleiben. Solange die
// Antwort aussteht, schickt ein zweiter Tipp nichts (der Server prüft trotzdem selbst). Ist die Anmeldung abgelaufen (Weiterleitung auf eine andere Seite) oder
// das Token veraltet (403), hat der Server noch nichts getan: Dann geht das Formular den gewöhnlichen Weg, und der Browser zeigt, was los ist. Nach jeder anderen
// Antwort kann der Eintrag schon gespeichert sein – ein zweites Abschicken legte ihn doppelt an. Hat diese Maske schon gespeichert („Zurück“ im Browser), sagt es
// der Server (409, server/masks.py), und der Nutzer entscheidet, ob aus ihr noch ein Eintrag entstehen soll.

(function () {
  var CHECK = ' – die Eingaben stehen noch hier. Vor dem nächsten Versuch bitte prüfen, ob sie schon angekommen sind.';
  Array.prototype.forEach.call(document.querySelectorAll('form[data-once]'), function (form) {
    var button = form.querySelector('button[type="submit"]');
    var sent = false;
    function lock(on) { sent = button.disabled = on; }
    function refused(text) {
      var note = document.createElement('p');
      note.className = 'mError';
      note.setAttribute('role', 'alert');
      note.textContent = text;
      form.insertBefore(note, button);
      lock(false);
    }
    function again(text) {
      lock(false);
      if (!window.confirm(text + ' Noch einen Eintrag daraus anlegen?')) return;
      form.elements['mask_id'].value = newAttempt();
      send();
    }
    function send() {
      if (sent) return;
      lock(true);
      Array.prototype.forEach.call(document.querySelectorAll('[role="status"], [role="alert"]'), function (note) { note.remove(); });
      fetch(form.action, {method: 'POST', body: new URLSearchParams(new FormData(form))}).then(function (response) {
        var address = new URL(response.url);
        var refusal = address.searchParams.get('error');
        if (response.status === 409) response.text().then(again);
        else if (response.status === 403 || (response.redirected && address.pathname !== window.location.pathname)) form.submit();
        else if (!response.redirected) refused('Der Server hat unerwartet geantwortet (Status ' + response.status + ')' + CHECK);
        else if (refusal) refused(refusal);
        else window.location.href = response.url;
      }, function () { refused('Keine Antwort vom Server' + CHECK); });
    }
    form.addEventListener('submit', function (event) { event.preventDefault(); send(); });
    /* „Zurück“ holt die Seite so, wie sie verlassen wurde (persisted) – am Ende des Ladens dagegen kann schon eine Antwort ausstehen */
    window.addEventListener('pageshow', function (event) { lock(sent && !event.persisted); });
  });
})();
