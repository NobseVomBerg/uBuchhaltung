// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Die Seite /m/receipt (pages_mobile.PageMobileReceipt): lädt jede gewählte Datei einzeln über POST /receipts/upload hoch (wie die Belege-Seite am PC) und lässt den angelegten
// Beleg danach über POST /receipts/read lesen. Bricht die Verbindung beim Hochladen ab, fragt es über POST /wiso/fdb-upload-result nach dem Satz, den der Server zur Kennung
// im Kopf X-Upload-Attempt gemerkt hat (nur lesend). Was auf der Seite erscheint (Dateiname, Sätze der Antwort), geht nur über textContent/createElement. Nur var und function.

(function () {
  var BUSY_WAIT = 2000;        // Millisekunden, bis derselbe Beleg erneut angefragt wird, wenn der Server noch einen anderen liest
  var MAX_ATTEMPTS = 30;       // so oft wird derselbe Beleg höchstens angefragt
  var HEIC = 'Dieses Fotoformat (HEIC) lässt sich nicht anzeigen und nicht lesen – nicht hochgeladen. Bitte als JPG aufnehmen.';
  var camera = document.getElementById('mCamera');
  var picker = document.getElementById('mFiles');
  var status = document.getElementById('mUploadStatus');
  var statusText = document.getElementById('mUploadText');
  var bar = document.getElementById('mUploadBar');
  var results = document.getElementById('mUploadResults');
  var meta = document.querySelector('meta[name="csrf-token"]');
  var token = meta ? meta.content : '';
  var running = false;

  function line(parent, text, cssClass) {
    var p = document.createElement('p');
    p.textContent = text;
    if (cssClass) p.className = cssClass;
    parent.appendChild(p);
  }

  function parse(text) {
    var data = null;
    try { data = JSON.parse(text); } catch (e) { data = null; }
    return (data && typeof data === 'object') ? data : null;
  }

  // Das Datum eines angelegten Belegs als TT.MM.JJJJ – nur, wenn die Antwort ein ISO-Datum nennt, sonst null.
  function germanDate(iso) {
    if (typeof iso !== 'string' || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(iso)) return null;
    return iso.slice(8) + '.' + iso.slice(5, 7) + '.' + iso.slice(0, 4);
  }

  // HEIC nach Endung ODER Typ: Die Datei ließe sich weder anzeigen noch lesen, sie wird gar nicht erst hochgeladen.
  function isHeic(file) {
    var name = String(file.name || '').toLowerCase();
    var type = String(file.type || '').toLowerCase();
    return /\.(heic|heif)$/.test(name) || /^image\/(heic|heif)/.test(type);
  }

  function setBusy(busy) {
    running = busy;
    [camera, picker].forEach(function (input) {
      input.disabled = busy;
      input.parentNode.classList.toggle('mBusy', busy);
    });
  }

  function progress(text, loaded, total) {
    status.hidden = false;
    statusText.textContent = text;
    bar.hidden = !(total > 0);
    if (total > 0) { bar.max = total; bar.value = loaded; }
  }


  // Der Satz, den der Server zu einem abgebrochenen Upload gemerkt hat. done(Satz oder '') – genau einmal, nie ein Fehler nach außen,
  // nach höchstens 5 Sekunden: Die Frist gilt für die Antwort selbst, ein AbortController (wo es ihn gibt) bricht die Anfrage zusätzlich ab.
  function askReason(attempt, done) {
    var finished = false;
    var timer = null;
    var controller = (typeof AbortController === 'function') ? new AbortController() : null;
    function finish(reason) {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      done(reason);
    }
    timer = setTimeout(function () {
      finish('');
      if (controller) controller.abort();
    }, 5000);
    Promise.resolve()
      .then(function () {
        var init = {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({attempt: attempt})};
        if (controller) init.signal = controller.signal;
        return fetch('/wiso/fdb-upload-result', init);
      })
      .then(function (response) { return response.status === 200 ? response.text() : ''; })
      .then(parse)
      .catch(function () { return null; })
      .then(function (data) { finish((data && typeof data.reason === 'string') ? data.reason : ''); });
  }

  // Eine Datei hochladen. done(Status, Antwort als Objekt oder null, Adresse der Antwort, Satz des Servers zum Abbruch);
  // Status 0 = keine Verbindung – dann nennt der vierte Wert den Satz, den der Server zur Ablehnung gemerkt hat, oder ''.
  function upload(file, onProgress, done) {
    var xhr = new XMLHttpRequest();
    var form = new FormData();
    var attempt = newAttempt();
    form.append('files', file, file.name);
    xhr.open('POST', '/receipts/upload');
    if (token) xhr.setRequestHeader('X-CSRF-Token', token);
    xhr.setRequestHeader('X-Upload-Attempt', attempt);
    xhr.upload.onprogress = function (event) { if (event.lengthComputable) onProgress(event.loaded, event.total); };
    xhr.onload = function () { done(xhr.status, parse(xhr.responseText), String(xhr.responseURL || ''), ''); };
    xhr.onerror = function () { askReason(attempt, function (reason) { done(0, null, '', reason); }); };
    xhr.send(form);
  }

  // Einen Beleg lesen lassen. done(Antwort als Objekt oder null) – nie ein Fehler nach außen.
  function readOne(id, attempt, done) {
    fetch('/receipts/read', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({documentId: id})})
      .then(function (response) { return response.text(); })
      .then(parse)
      .catch(function () { return null; })
      .then(function (data) {
        if (data && data.busy && attempt < MAX_ATTEMPTS) {
          setTimeout(function () { readOne(id, attempt + 1, done); }, BUSY_WAIT);
          return;
        }
        done(data);
      });
  }

  function showReading(box, data) {
    if (data && data.success === true && data.reading && typeof data.reading.statusLabel === 'string') {
      var text = 'Lesung: ' + data.reading.statusLabel;
      if (data.reading.sourceLabel) text += ' (' + data.reading.sourceLabel + ')';
      line(box, text, data.reading.status === 'ok' ? '' : 'mMuted');
    } else {
      line(box, (data && typeof data.error === 'string' && data.error) ? data.error
        : 'Der Beleg ist abgelegt, ließ sich aber nicht lesen.', 'mWarn');
    }
  }

  // Die Antwort des Uploads für EINE Datei zeigen; liefert die ID des angelegten Belegs oder null.
  function showUpload(box, code, data, url, reason) {
    var entry = (data && data.success === true && Array.isArray(data.files)) ? data.files[0] : null;
    if (code === 0) {
      line(box, reason || 'Keine Verbindung zum Server – nicht hochgeladen.', 'mError');
    } else if (!data && url.indexOf('/login') !== -1) {
      line(box, 'Die Anmeldung ist abgelaufen – nicht hochgeladen. Bitte die Seite neu laden und anmelden.', 'mError');
    } else if (!entry) {
      line(box, (data && typeof data.error === 'string' && data.error) ? data.error
        : 'Der Server hat die Anfrage abgelehnt (Status ' + code + ').', 'mError');
    } else if (entry.status !== 'created') {
      line(box, (typeof entry.error === 'string' && entry.error) ? entry.error : 'Die Datei wurde nicht abgelegt.', 'mError');
    } else {
      line(box, 'Beleg ' + (entry.number ? entry.number + ' ' : '') + 'angelegt.', 'mOk');
      var day = germanDate(entry.date);
      if (day && entry.dateRead) line(box, 'Datum aus der Datei (' + day + ').');
      else if (day) line(box, 'Datum nicht erkannt – Tag des Uploads eingesetzt (' + day + '). Bitte am PC prüfen.', 'mWarn');
      if (typeof entry.hint === 'string' && entry.hint) line(box, entry.hint, 'mWarn');
      return typeof entry.id === 'number' ? entry.id : null;
    }
    return null;
  }

  function run(files) {
    if (running || !files.length) return;
    setBusy(true);
    results.textContent = '';
    var position = 0;
    var created = 0;

    function finish() {
      progress(created + ' von ' + files.length + (files.length === 1 ? ' Datei' : ' Dateien') + ' als Beleg angelegt.', 0, 0);
      camera.value = '';
      picker.value = '';
      setBusy(false);
    }

    function next() {
      if (position >= files.length) { finish(); return; }
      var file = files[position];
      var label = 'Datei ' + (position + 1) + ' von ' + files.length;
      var box = document.createElement('div');
      box.className = 'mBox mResult';
      line(box, String(file.name || 'Datei'), 'mResultName');
      results.appendChild(box);
      position += 1;
      if (isHeic(file)) {
        line(box, HEIC, 'mError');
        next();
        return;
      }
      progress(label + ' wird hochgeladen …', 0, file.size || 0);
      upload(file, function (loaded, total) { progress(label + ' wird hochgeladen …', loaded, total); },
        function (code, data, url, reason) {
          var id = showUpload(box, code, data, url, reason);
          if (id === null) { next(); return; }
          created += 1;
          progress(label + ' wird gelesen …', 0, 0);
          readOne(id, 1, function (reading) { showReading(box, reading); next(); });
        });
    }
    next();
  }

  function chosen(event) { run(Array.prototype.slice.call(event.target.files || [])); }
  camera.addEventListener('change', chosen);
  picker.addEventListener('change', chosen);
})();
