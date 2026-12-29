// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Das Grundskript jeder mobilen Seite (pages_mobile.shell): das Token aus dem Meta-Tag an schreibende fetch-Aufrufe hängen (wie app.js auf den Seiten für den PC; Formulare
// tragen es als verstecktes Feld vom Server) und die Kennung eines Uploads oder einer Maske.

(function() {
  var meta = document.querySelector('meta[name="csrf-token"]');
  var token = meta ? meta.content : '';
  if (!token) return;
  var plainFetch = window.fetch;
  window.fetch = function(input, init) {
    init = init || {};
    var method = (init.method || 'GET').toUpperCase();
    if (method !== 'GET' && method !== 'HEAD') {
      var headers = new Headers(init.headers || {});
      if (!headers.has('X-CSRF-Token')) headers.set('X-CSRF-Token', token);
      init.headers = headers;
    }
    return plainFetch(input, init);
  };
})();

// Eine Kennung (32 Hex-Zeichen, kein Geheimnis): eines Uploads – der Server merkt den Satz seiner Ablehnung unter ihr – oder einer Maske (server/masks.py)
function newAttempt() {
  var bytes = (window.crypto && window.crypto.getRandomValues) ? window.crypto.getRandomValues(new Uint8Array(16)) : null;
  var id = '';
  for (var i = 0; i < 16; i++) {
    var value = bytes ? bytes[i] : Math.floor(Math.random() * 256);
    id += (value < 16 ? '0' : '') + value.toString(16);
  }
  return id;
}
