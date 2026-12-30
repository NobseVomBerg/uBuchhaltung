// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 unsix IT Engineering
// Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
// Das Grundskript jeder Seite für den PC, am Ende der Seite (pages.Footer): Rückfrage, Meldung am Rand, Abschicken ohne die Seite zu verlassen, Bearbeiten in der
// rechten Spalte, Download, Upload-Versuch und das CSRF-Token an jeder Anfrage. Die mobilen Seiten laden es nicht (mobile.js).

/* Rückfrage; optional mit Datumsfeld (dateField: {label, value, min, max, error}; min und max sind optional): Der
   Dialog bleibt offen und nennt dateField.error, bis das Datum gültig ist (nicht leer, nicht vor min, nicht nach
   max); onOk bekommt es als Text JJJJ-MM-TT. */
function appConfirm(text, onOk, dateField) {
  document.getElementById('app_confirm_text').textContent = text;
  var row = document.getElementById('app_confirm_date_row');
  var date = document.getElementById('app_confirm_date');
  var problem = document.getElementById('app_confirm_date_error');
  row.hidden = !dateField;
  problem.textContent = '';
  if (dateField) {
    document.getElementById('app_confirm_date_label').textContent = dateField.label;
    date.min = dateField.min || '';
    date.max = dateField.max || '';
    date.value = dateField.value || '';
  }
  document.getElementById('app_confirm_ok').onclick = function() {
    if (dateField && (!date.value || (date.min && date.value < date.min) || (date.max && date.value > date.max))) {
      problem.textContent = dateField.error || 'Bitte ein gültiges Datum angeben.';
      return;
    }
    document.getElementById('app_confirm').style.display = 'none';
    onOk(dateField ? date.value : undefined);
  };
  document.getElementById('app_confirm').style.display = 'flex';
}
/* Verlässt ein Formular die Seite, schickt ein zweiter Klick nichts, bis die Antwort da ist: Der Browser bräche die erste Anfrage nur ab, ausgeführt hätte der Server
   sie trotzdem. Nach 15 Sekunden geht der Knopf wieder – wer das Laden abgebrochen hat, steht noch auf der Seite. true: Es ist schon etwas unterwegs. */
var appLeftAt = null;
function appLeaving() {
  if (appLeftAt !== null && Date.now() - appLeftAt < 15000) return true;
  appLeftAt = Date.now();
  return false;
}
/* Aktion mit Seiteneffekt (Löschen …) als POST abschicken – nie als Link/GET. */
function appPost(url, fields) {
  if (appLeaving()) return;
  var f = document.createElement('form');
  f.method = 'post'; f.action = url; f.hidden = true;
  Object.keys(fields || {}).forEach(function (name) {
    var x = document.createElement('input');
    x.type = 'hidden'; x.name = name; x.value = fields[name];
    f.appendChild(x);
  });
  var meta = document.querySelector('meta[name="csrf-token"]');
  if (meta && meta.content) {
    var i = document.createElement('input');
    i.type = 'hidden'; i.name = 'csrf'; i.value = meta.content;
    f.appendChild(i);
  }
  document.body.appendChild(f);
  f.submit();
}
function appConfirmPost(url, text, fields) {
  appConfirm(text, function() { appPost(url, fields); });
}
/* Was Knöpfe und Felder in vielen Seiten tun (pages.on). appGo öffnet eine Seite; mit value – der Wahl des Nutzers – und after setzt sich ihre Adresse zusammen. */
function appGo(url, value, after) { window.location.href = value === undefined ? url : url + encodeURIComponent(value) + (after || ''); }
function appAsk(question) { return confirm(question); }                                   /* vor dem Abschicken eines Formulars: ohne Zustimmung geht es nicht hinaus */
function appSend(field) { field.form.submit(); }
function appClick(id) { document.getElementById(id).click(); }
function appHide(id) { document.getElementById(id).style.display = 'none'; }
function appToggle(id) { document.getElementById(id).style.display = document.getElementById(id).style.display === 'none' ? 'block' : 'none'; }
/* Die Felder, wie der Browser sie mit dem Formular schickte: jeder Zeilenumbruch als CR LF (URLSearchParams allein ließe ihn, wie er im Feld steht) */
function appFields(form) {
  var fields = new URLSearchParams();
  Array.from(new FormData(form)).forEach(function(field) { fields.append(field[0], String(field[1]).replace(/\r\n?|\n/g, '\r\n')); });
  return fields;
}
/* Ein Formular abschicken, ohne die Seite zu verlassen: Lehnt der Server ab (mit einem Satz oder mit error= oder err= in der Adresse), steht sein Satz als Meldung da
   und die Eingaben bleiben – ebenso, wenn die Anmeldung abgelaufen oder der Server nicht erreichbar ist. Nimmt er an, geht es zu der Seite, auf die er leitet.
   Solange eine Antwort aussteht, schickt ein zweiter Klick nichts. Hat die Maske schon gespeichert („Zurück“ im Browser), nimmt der
   Server sie nicht noch einmal an (409, server/masks.py): Dann entscheidet der Nutzer, ob aus ihr noch ein Eintrag entstehen soll. */
var appSubmitting = false;
function appSubmit(form, submitter) {
  var check = ' – die Eingaben stehen noch hier. Vor dem nächsten Versuch bitte prüfen, ob sie schon angekommen sind.';
  if (appSubmitting) return;
  appSubmitting = true;
  var action = submitter && submitter.hasAttribute('formaction') ? submitter.formAction : form.action;
  fetch(action, {method: 'POST', headers: {'X-App-Submit': '1'}, body: appFields(form)}).then(function(response) {
    var ours = (response.headers.get('Content-Type') || '').indexOf('application/json') === 0;
    return (ours ? response.json() : Promise.resolve({location: response.redirected ? response.url : ''})).then(function(answer) {
      if (answer.error && response.status === 409) {
        appSubmitting = false;
        appConfirm(answer.error + ' Noch einen Eintrag daraus anlegen?', function() {
          form.elements['mask_id'].value = appUploadAttempt();
          appSubmit(form, submitter);
        });
        return;
      }
      if (answer.error) throw appReadable(answer.error);
      if (!answer.location) {                         /* nur eine Weiterleitung heißt „gespeichert“, aber nur 4xx heißt „nicht gespeichert“ */
        throw appReadable(response.status >= 400 && response.status < 500 ? 'Der Server hat die Eingaben nicht angenommen (Status ' + response.status + ').'
          : 'Der Server hat unerwartet geantwortet (Status ' + response.status + ')' + check);
      }
      var target = new URL(answer.location, window.location.href), refusal = target.searchParams.get('error') || target.searchParams.get('err');
      if (refusal) throw appReadable(refusal);
      /* Der Datensatz der Maske ist geändert – außer ein Knopf hat aus ihr einen neuen gemacht („Als neu anlegen“). Ist das Ziel dieselbe Adresse, ersetzt der Browser den
         Eintrag im Verlauf: Dann führt kein „Zurück“ zu dieser Maske */
      var state = form.elements['loaded_state'];
      if (state && state.value && action === form.action && target.href !== window.location.href) history.replaceState(Object.assign({}, history.state, {appSaved: true}), '');
      window.location.href = answer.location;
    });
  }).catch(function(error) {
    appSubmitting = false;
    appMsg(appErrorText(error, 'Das Speichern ließ sich nicht abschließen' + check), 'error');
  });
}
/* „Zurück“ setzt die zuletzt gewählten Felder wieder ein – mit der aufgehobenen Seite oder nach dem Laden, kurz vor pageshow. Ein Feld mit data-shown (Zeitraum, Konten,
   Darstellung, Person …) gehört aber zu den Zahlen der Seite: Es zeigt wieder den Wert, mit dem sie geladen ist. */
function appShown() {
  document.querySelectorAll('[data-shown]').forEach(function(field) {
    if (field.options) Array.from(field.options).forEach(function(option) { option.selected = option.defaultSelected; });
    else if (field.type === 'checkbox') field.checked = field.defaultChecked;
    else field.value = field.defaultValue;
  });
}
/* Der Stift tauscht nur die Maske und schreibt ihre Adresse in den Verlauf (appOpened). „Zurück“ zwischen solchen Einträgen ändert bloß die Adresse: Die Seite lädt dann, was dort steht. */
var appAddress = window.location.href.split('#')[0];
function appOpened(url) {
  history.pushState({}, '', url);
  appAddress = window.location.href.split('#')[0];
}
window.addEventListener('popstate', function() {
  var address = window.location.href.split('#')[0];
  if (address !== appAddress) window.location.replace(address);
});
/* Der Stift einer Liste: url ist die Seite der Maske. Mit part=form schickt der Server nur ihren rechten Bereich (pages.form_part), und nur der wird getauscht. Seine Knoten kommen mit
   importNode herüber, seine Skripte laufen neu. Bis sie gelaufen sind, gelten noch die Daten der vorigen Maske: So lange nimmt der Bereich
   keine Eingabe an (inert), und die nächste Maske wartet. Kommt etwas anderes (ein Fehler, die Anmeldung) oder fehlt ein Skript, öffnet der Browser die Seite selbst. Nach zwei schnellen
   Klicks gilt der letzte, gleich welche Antwort zuerst da ist. */
var appEditing = null, appMask = Promise.resolve();
function openEditForm(url) {
  appEditing = url;
  fetch(url + (url.indexOf('?') < 0 ? '?' : '&') + 'part=form').then(function(response) {
    if (!response.ok) throw new Error('status ' + response.status);
    return response.text();
  }).then(function(html) {
    return appMask.then(function() {
      if (appEditing !== url) return;
      var fresh = new DOMParser().parseFromString(html, 'text/html').querySelector('.gridRightCol'), form = document.querySelector('.gridRightCol');
      if (!fresh || !form) throw new Error('keine Maske');
      form.replaceChildren.apply(form, Array.from(document.importNode(fresh, true).childNodes));
      form.inert = true;
      appOpened(url);
      appMask = Promise.all(Array.from(form.querySelectorAll('script[src]'), function(old) {
        var script = document.createElement('script'), done = new Promise(function(loaded, failed) { script.onload = loaded; script.onerror = failed; });
        script.async = false;                         /* in der Reihenfolge der Seite */
        script.src = old.getAttribute('src');
        old.replaceWith(script);
        return done;
      })).then(function() {
        form.inert = false;
        if (appEditing === url) appEditing = null;
      });
      return appMask;
    });
  }).catch(function() {
    if (appEditing === url) window.location.href = url;
  });
}
/* „Zurück“ holt die Seite so, wie sie verlassen wurde (persisted). Am Ende des Ladens kommt pageshow auch – da kann schon etwas unterwegs sein.
   Hat die Maske ihren Datensatz geändert (loaded_state, server/masks.py), lädt sie dabei neu: Sie zeigt noch den Stand davor, und ihr nächstes Speichern gälte als veraltet.
   Nicht mit reload(): Dabei setzt mancher Browser die alten Eingaben wieder ein. */
window.addEventListener('pageshow', function(event) {
  if (event.persisted) { appLeftAt = null; appSubmitting = false; }
  if (event.persisted || (performance.getEntriesByType('navigation')[0] || {}).type !== 'navigate') appShown();      /* sonst hat niemand etwas eingesetzt, und jemand kann schon tippen */
  if (history.state && history.state.appSaved) {
    history.replaceState(Object.assign({}, history.state, {appSaved: false}), '');
    window.location.replace(window.location.href.split('#')[0]);
  }
});
/* Jedes Formular, das etwas ändert, geht einmal hinaus: eine Maske mit data-once über appSubmit, jedes andere auf dem gewöhnlichen Weg. Hat die Seite das Abschicken
   selbst übernommen (preventDefault), geschieht hier nichts. */
document.addEventListener('submit', function(event) {
  var form = event.target;
  if (event.defaultPrevented || !form || (form.method || '').toLowerCase() !== 'post') return;
  if (form.hasAttribute('data-once')) {
    event.preventDefault();
    appSubmit(form, event.submitter);
  } else if (appLeaving()) {
    event.preventDefault();
  }
});
/* Meldung am Seitenrand. Sie verschwindet nach 5 Sekunden (Fehler nie) – mit ``stay`` auch nicht: Dann bleibt sie, bis man sie anklickt
   oder die Seite verlässt (so bleibt eine Meldung nach einer Aktion lesbar, die zu einer anderen Seite führte). */
var appMsgTimer = null;
function appMsg(text, type, stay) {
  type = type || 'info';
  var styles = {
    success: 'background:#d4edda;color:#155724;border:1px solid #c3e6cb',
    error:   'background:#f8d7da;color:#721c24;border:1px solid #f5c6cb',
    warn:    'background:#fff3cd;color:#856404;border:1px solid #ffc107',
    info:    'background:#d1ecf1;color:#0c5460;border:1px solid #bee5eb'
  };
  var bar = document.getElementById('app_msg');
  bar.setAttribute('style', (styles[type] || styles.info)
    + ';display:block;position:fixed;bottom:20px;right:20px;max-width:420px;'
    + 'padding:12px 18px;border-radius:5px;font-size:14px;'
    + 'box-shadow:0 2px 10px rgba(0,0,0,.2);z-index:10000;');
  bar.textContent = text;
  bar.onclick = function() { bar.style.display = 'none'; };
  clearTimeout(appMsgTimer);                           /* die Uhr der vorigen Meldung blendete sonst diese aus */
  if (type !== 'error' && !stay) appMsgTimer = setTimeout(function() { bar.style.display = 'none'; }, 5000);
}

/* Echter Datei-Download: Datei holen und über einen temporären <a download> speichern. Ein bloßer Link auf den Server wäre ohne laufenden Server wertlos – so liegt die Datei
   anschließend wirklich beim Nutzer. Der Dateiname kommt prozentkodiert im Header X-Filename. notify(text, typ) meldet Fehler (Standard: appMsg); erfüllt mit dem
   Dateinamen bzw. null. */
function appDownload(url, notify) {
  notify = notify || appMsg;
  return fetch(url).then(function(r) {
    if (!r.ok) {
      return r.text().then(function(t) {
        throw new Error((t || '').trim() || 'Datei konnte nicht geladen werden.');
      });
    }
    var header = r.headers.get('X-Filename');
    var name = header ? decodeURIComponent(header) : 'download';
    return r.blob().then(function(blob) {
      var objUrl = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = objUrl;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function() { URL.revokeObjectURL(objUrl); }, 60000);
      return name;
    });
  }).catch(function(err) {
    notify(err.message, 'error');
    return null;
  });
}

/* Upload-Versuch: Lehnt der Server ab, während der Browser noch sendet, schließt er die Verbindung – seine Antwort kommt hier nicht an,
   nur der Abbruch. Jede Upload-Anfrage trägt darum eine gewürfelte Kennung im Kopf X-Upload-Attempt (32 Hex-Zeichen, kein Geheimnis);
   unter ihr merkt der Server den festen Satz seiner Ablehnung. appUploadReason fragt ihn nach dem Abbruch ab (eigene Verbindung):
   erfüllt mit dem Satz oder '', wenn der Server nichts gemerkt hat – nie abgelehnt und nie länger als 5 Sekunden. Die Frist gilt für
   die Antwort selbst (Promise.race); ein AbortController, wo es ihn gibt, bricht die Anfrage zusätzlich ab. */
function appUploadAttempt() {
  var bytes = (window.crypto && window.crypto.getRandomValues) ? window.crypto.getRandomValues(new Uint8Array(16)) : null;
  var id = '';
  for (var i = 0; i < 16; i++) {
    var value = bytes ? bytes[i] : Math.floor(Math.random() * 256);
    id += (value < 16 ? '0' : '') + value.toString(16);
  }
  return id;
}
function appUploadReason(attempt) {
  var controller = (typeof AbortController === 'function') ? new AbortController() : null;
  var timer = null;
  var limit = new Promise(function(resolve) {
    timer = setTimeout(function() {
      resolve('');
      if (controller) controller.abort();
    }, 5000);
  });
  var asked = Promise.resolve().then(function() {
    var init = {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({attempt: attempt})};
    if (controller) init.signal = controller.signal;
    return fetch('/wiso/fdb-upload-result', init);
  }).then(function(r) {
    return r.status === 200 ? r.json() : null;
  }).then(function(data) {
    return (data && typeof data.reason === 'string') ? data.reason : '';
  }).catch(function() {
    return '';
  });
  return Promise.race([asked, limit]).then(function(reason) {
    clearTimeout(timer);
    return reason;
  });
}

/* Ein Fehler, dessen Text der Nutzer lesen kann (auch als 'Fehler: ' + error), und der Satz zu einem Fehler: seiner, wenn er lesbar ist, sonst fallback. */
function appReadable(text) {
  var error = new Error(text);
  error.name = '';
  error.readable = true;
  return error;
}
function appErrorText(error, fallback) {
  return error && error.readable ? error.message : fallback;
}
window.addEventListener('unhandledrejection', function(event) {
  if (!event.reason || !event.reason.readable) return;        /* eine Anfrage, deren Fehler niemand zeigt */
  event.preventDefault();
  appMsg(event.reason.message, 'error');
});

/* CSRF: Token aus dem Meta-Tag automatisch an alle POSTs anhängen.
   - Formulare: hidden-Feld 'csrf' beim Submit ergänzen (Capture-Phase,
     erfasst auch dynamisch nachgeladene Formulare). Ohne events.js geht keines
     hinaus: Niemand hätte gefragt, bevor es etwas löscht
   - fetch: X-CSRF-Token-Header für alle nicht-GET-Requests
   Ist der Token leer (Ersteinrichtung), passiert nichts.
   Außerdem sagt fetch, was los ist, statt technisch zu scheitern: Anmeldung abgelaufen (der Server leitet zur Anmeldeseite), Server nicht erreichbar,
   eine Antwort, die kein JSON ist. Nach einem Neustart des Servers oder einer neuen Anmeldung gilt das Token der Seite nicht mehr: Es wird neu geholt und
   die Anfrage EINMAL wiederholt (abgelehnt hat der Server sie, bevor er etwas getan hat) – nur für denselben Benutzer und dieselbe Version (page-owner). */
(function() {
  var meta = document.querySelector('meta[name="csrf-token"]');
  var token = meta ? meta.content : '';
  if (!token) return;
  var changed = 'Die Seite passt nicht mehr zur Anmeldung oder zur Version der App. Bitte in einem neuen Tab öffnen – die Eingaben stehen noch hier.';
  document.addEventListener('submit', function(e) {
    var f = e.target;
    if (e.defaultPrevented || !f || (f.method || '').toLowerCase() !== 'post') return;
    if (!window.APP_ACTIONS) { e.preventDefault(); appMsg('Die Seite ist nicht vollständig geladen. Bitte neu laden.', 'error'); return; }
    var i = f.querySelector('input[name="csrf"]');
    if (!i) {
      i = document.createElement('input');
      i.type = 'hidden'; i.name = 'csrf';
      f.appendChild(i);
    }
    i.value = token;
  }, true);
  var plainFetch = window.fetch;
  function answered(response) {
    if (response.redirected && new URL(response.url).pathname === '/login') {
      var expired = appReadable('Die Anmeldung ist abgelaufen. Bitte in einem neuen Tab anmelden und es dann hier noch einmal versuchen – die Eingaben stehen noch hier.');
      expired.expired = true;        /* wer mehrere Anfragen nacheinander schickt, hört hier auf */
      throw expired;
    }
    return response;
  }
  function noAnswer(text) {
    return function(error) { throw error && error.name === 'AbortError' ? error : appReadable(text); };
  }
  var offline = noAnswer('Der Server ist nicht erreichbar – die Eingaben stehen noch hier.');
  /* Was etwas ändert, kann angekommen sein: Dann ging nur die Antwort verloren, und ein zweiter Versuch legte es doppelt an */
  var unanswered = noAnswer('Keine Antwort vom Server – die Eingaben stehen noch hier. Vor dem nächsten Versuch bitte prüfen, ob sie schon angekommen sind.');
  function renew() {
    var owner = document.querySelector('meta[name="page-owner"]').content;
    return plainFetch('/about').then(answered, offline).then(function(response) { return response.text(); }).then(function(page) {
      var fresh = /<meta name='csrf-token' content='([0-9a-f]+)'>/.exec(page);
      if (!fresh || page.indexOf("<meta name='page-owner' content='" + owner + "'>") < 0) throw appReadable(changed);
      token = meta.content = fresh[1];
    });
  }
  function send(input, init, again) {
    var options = Object.assign({}, init);
    var method = (options.method || 'GET').toUpperCase();
    var changes = method !== 'GET' && method !== 'HEAD';
    if (changes) {
      var headers = new Headers(options.headers || {});
      if (!headers.has('X-CSRF-Token')) headers.set('X-CSRF-Token', token);
      options.headers = headers;
      /* ein Formular trägt das Token auch als Feld */
      if (again && options.body && typeof options.body.has === 'function' && options.body.has('csrf')) options.body.set('csrf', token);
    }
    return plainFetch(input, options).then(answered, changes ? unanswered : offline).then(function(response) {
      if (response.status === 403 && response.headers.get('X-CSRF-Stale')) {
        if (again) throw appReadable(changed);
        return renew().then(function() { return send(input, init, true); });
      }
      var json = response.json;
      response.json = function() {
        return json.call(response).catch(function() { throw appReadable('Der Server hat unerwartet geantwortet (Status ' + response.status + ').'); });
      };
      return response;
    });
  }
  window.fetch = function(input, init) { return send(input, init, false); };
})();
/* Meldungen, die der Server der Seite mitgibt (pages.message): Sie erscheinen, sobald die Seite steht. */
document.addEventListener('DOMContentLoaded', function() {
  document.querySelectorAll('script[data-message]').forEach(function(note) { appMsg.apply(null, JSON.parse(note.textContent)); });
});
