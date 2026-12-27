# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Die mobilen Seiten unter ``/m`` (``docs/regeln/mobil.md``): eigenes Gerüst, eigene Stylesheet-Datei ``mobil.css``.

Die Seiten sind für das Handy im selben Netz gedacht. Sie rechnen und prüfen nichts selbst: Die Kennzahlen kommen aus
``pages_dashboard.load_dashboard_data``, geschrieben wird nur über die Prüfstellen der Seiten für den PC. Jeder Wert aus der
Datenbank oder der Anfrage wird beim Einsetzen maskiert.
"""
import html as _html
import re
from datetime import date, timedelta

import demo
import userctx
from db import Database
from version import APP_VERSION

from . import masks
from . import upload_handler
from .pages_dashboard import HISTORY_FIRST_YEAR, kpi_lines, load_dashboard_data, stored_basis
from .pages_worktime import KIND_LABELS, KINDS, NOTE_MAX_LENGTH, compute_minutes, format_hours
from .pages_worktime import _persons as worktime_persons
from .pages_trips import _own_address as trip_own_address

HOME = '/m'                         # Startseite der mobilen Seiten – das feste Ziel nach der mobilen Anmeldung
LOGIN = '/login?m=1'                # mobile Anmeldeseite – das feste Ziel ohne Sitzung und nach dem Abmelden
STYLESHEET = '/mobil.css'
MANIFEST = '/manifest.webmanifest'  # Startbildschirm: Name, Startadresse und Symbole der mobilen Seiten
TOUCH_ICON = '/apple-touch-icon.png'
THEME_COLOUR = '#1565C0'            # wie theme_color im Manifest und --mAccent (hell) in mobil.css
RECEIPT = HOME + '/receipt'         # Beleg fotografieren oder als Datei übergeben
WORKTIME = HOME + '/worktime'       # Arbeitszeit eintragen
WORKTIME_ADD = WORKTIME + '/add'    # die Aktion der Seite (nur POST)
TRIP = HOME + '/trip'               # Fahrt eintragen
TRIP_ADD = TRIP + '/add'            # die Aktion der Seite (nur POST)

# Die Knöpfe der Knopfleiste: (Adresse, Beschriftung). Eine Seite steht erst hier, wenn es sie gibt.
NAV = ((HOME, 'Kennzahlen'), (RECEIPT, 'Beleg'), (WORKTIME, 'Arbeitszeit'), (TRIP, 'Fahrt'))

_YEAR = re.compile(r'[0-9]{4}')     # nur ASCII-Ziffern (``\d`` nähme auch andere Ziffernzeichen an)

# Token aus dem Meta-Tag an schreibende ``fetch``-Aufrufe hängen (wie der Fuß der Seiten für den PC). Formulare tragen das Token
# als verstecktes Feld vom Server (``csrf_field``) und brauchen dafür kein Skript.
_SCRIPT = '''<script>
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
</script>'''


def is_mobile_path(path: str) -> bool:
    """Gehört die Adresse (ohne Query) zu den mobilen Seiten? Genau ``/m`` oder alles unter ``/m/`` – nie ein bloßer
    Präfixvergleich: ``/masterdata`` und ``/mobil.css`` sind keine mobilen Seiten."""
    return path == HOME or path.startswith(HOME + '/')


def wants_mobile(values) -> bool:
    """Trägt die Anfrage das Merkmal der mobilen Anmeldung – genau EIN Wert ``m=1``? ``values`` ist die gelesene Query bzw. das
    gelesene Formular (``parse_qs``). Das Merkmal wählt nur zwischen zwei festen Adressen und zwei Gerüsten; es ist nie selbst
    ein Ziel."""
    return values.get('m') == ['1']


def wants_remember(values) -> bool:
    """Ist im Formular der mobilen Anmeldung „Auf diesem Gerät angemeldet bleiben“ angehakt – genau EIN Wert ``remember=1``?"""
    return values.get('remember') == ['1']


def _esc(value) -> str:
    return _html.escape(str(value if value is not None else ''), quote=True)


def csrf_field() -> str:
    """Das CSRF-Token der Anmeldung als verstecktes Formularfeld (leer ohne Anmeldung)."""
    return f"<input type='hidden' name='csrf' value='{_esc(userctx.get_csrf_token())}'>"


def shell(title: str, body: str, signed_in: bool = True, script: str = '') -> str:
    """Das Gerüst jeder mobilen Seite: Viewport, nur ``mobil.css``, Kopfzeile (Name der App, angemeldeter Benutzer), Inhalt,
    Knopfleiste und der Link zur großen Ansicht. Ohne Anmeldung (``signed_in=False``, die Anmeldeseite) gibt es weder Token
    noch Benutzer, Knopfleiste oder Link. ``body`` ist fertiges HTML, ``script`` das fertige Skript einer Seite (ein fester
    Text ohne Werte) – es steht nach dem Skript des Gerüsts."""
    user = userctx.get_user() if signed_in else None
    token = userctx.get_csrf_token() if signed_in else ''
    out = ("<!DOCTYPE html>\n<html lang='de'>\n <head>\n  <meta charset='UTF-8'>\n"
           "  <meta name='viewport' content='width=device-width, initial-scale=1'>\n"
           f"  <title>{_esc(title)}</title>\n"
           f"  <meta name='csrf-token' content='{_esc(token)}'>\n"
           f"  <link rel='stylesheet' href='{STYLESHEET}?v={APP_VERSION}'>\n"
           "  <link rel='icon' sizes='32x32' href='/favicon.ico'>\n"
           f"  <link rel='manifest' href='{MANIFEST}'>\n"
           f"  <link rel='apple-touch-icon' href='{TOUCH_ICON}'>\n"
           f"  <meta name='theme-color' content='{THEME_COLOUR}'>\n"
           " </head>\n <body>\n")
    if demo.is_active():
        out += f"  <div class='mBanner'>{_esc(demo.BANNER_TEXT)}</div>\n"
    brand = f"<a class='mBrand' href='{HOME}'>uBuchhaltung</a>" if signed_in else "<span class='mBrand'>uBuchhaltung</span>"
    out += f"  <header class='mTop'>{brand}<span class='mUser'>{_esc(user or '')}</span></header>\n"
    out += f"  <main class='mMain'>\n{body}\n  </main>\n"
    if signed_in:
        if NAV:
            out += ("  <nav class='mNav'>"
                    + ''.join(f"<a class='mButton mPrimary' href='{_esc(href)}'>{_esc(label)}</a>" for href, label in NAV)
                    + "</nav>\n")
        out += "  <footer class='mFoot'><a href='/'>Gro&szlig;e Ansicht</a></footer>\n"
    return out + _SCRIPT + ("\n" + script if script else '') + "\n </body>\n</html>"


def PageMobileLogin(error_msg=None, username="", remember=True) -> str:
    """Die Anmeldeseite im mobilen Gerüst. Das Formular trägt das Merkmal ``m=1``: Danach geht es nach ``/m``, ein Fehlversuch
    zeigt wieder diese Seite. ``remember``: ob „Auf diesem Gerät angemeldet bleiben“ angehakt ist – beim ersten Aufruf ja, nach
    einem Fehlversuch so, wie es abgeschickt wurde."""
    error = f"<p class='mError'>{_esc(error_msg)}</p>" if error_msg else ''
    checked = ' checked' if remember else ''
    body = (f"   <h1>Anmeldung</h1>\n   {error}\n"
            "   <form method='POST' action='/login' class='mBox'>\n"
            "    <input type='hidden' name='m' value='1'>\n"
            f"    <label class='mField'><span>Benutzer</span><input type='text' name='username' value='{_esc(username)}'"
            " autocomplete='username' autocapitalize='none' autocorrect='off' spellcheck='false' required></label>\n"
            "    <label class='mField'><span>Passwort</span><input type='password' name='password'"
            " autocomplete='current-password' required></label>\n"
            f"    <label class='mCheck'><input type='checkbox' name='remember' value='1'{checked}>"
            "<span>Auf diesem Ger&auml;t angemeldet bleiben</span></label>\n"
            "    <button type='submit' class='mButton mPrimary'>Anmelden</button>\n"
            "   </form>\n"
            f"   <p class='mMuted'>uBuchhaltung {_esc(APP_VERSION)}</p>")
    return shell("uBuchhaltung – Anmeldung", body, signed_in=False)


def read_year(query, today: date) -> int:
    """Das Jahr der Kennzahlen aus der Adresse (``year=``): streng vier ASCII-Ziffern, nicht vor ``HISTORY_FIRST_YEAR`` und
    nicht nach dem laufenden Jahr – alles andere ist das laufende Jahr, nie ein Fehler."""
    values = query.get('year', [])
    if len(values) == 1 and _YEAR.fullmatch(values[0]) and HISTORY_FIRST_YEAR <= int(values[0]) <= today.year:
        return int(values[0])
    return today.year


def _year_switch(year: int, today: date) -> str:
    earlier = (f"<a href='{HOME}?year={year - 1}'>&lsaquo; {year - 1}</a>" if year > HISTORY_FIRST_YEAR else '<span></span>')
    later = f"<a href='{HOME}?year={year + 1}'>{year + 1} &rsaquo;</a>" if year < today.year else '<span></span>'
    return f"   <div class='mYears'>{earlier}<span class='mYearNow'>{year}</span>{later}</div>\n"


def _tiles(data) -> str:
    out = ''
    for _key, name, css, amount, subs, negative in kpi_lines(data):          # alle Teile sind schon maskiert
        tone = ' mNegative' if negative else ''
        out += (f"<div class='mTile {css}'><div class='mTileLabel'>{name}</div>"
                f"<div class='mTileValue{tone}'>{amount}</div>"
                + ''.join(f"<div class='mTileSub'>{sub}</div>" for sub in subs) + "</div>")
    return f"   <div class='mTiles'>{out}</div>\n"


def _logout_form() -> str:
    """Abmelden ist eine Aktion: POST mit Token, das Merkmal ``m=1`` führt danach zur mobilen Anmeldung. Bei automatischer
    Anmeldung gibt es keine Sitzung, die man beenden könnte – dann fehlt der Knopf (wie am PC)."""
    if not userctx.auth_enabled() or userctx.auto_login_active():
        return ''
    return (f"   <form method='POST' action='/logout'>{csrf_field()}<input type='hidden' name='m' value='1'>"
            "<button type='submit' class='mButton'>Abmelden</button></form>\n")


def PageMobileHome(db: Database, year: int, today: date) -> str:
    """Die Startseite ``/m``: die Kennzahlen eines Kalenderjahres mit dem Vorjahr daneben – alle Konten, wie das Dashboard ohne
    Kontenauswahl und auf derselben Grundlage (``pages_dashboard.stored_basis``: die Kacheln heißen und rechnen wie dort). Rein
    lesend; das Cookie des Zeitraums wird weder gelesen noch gesetzt."""
    data = load_dashboard_data(db, f'{year:04d}-01-01', f'{year:04d}-12-31', None, today, history=False, basis=stored_basis(db))
    # Die Überschrift nennt die Grundlage wie die Übersicht am PC (``Basis.label``: Geldbewegungen, EÜR, BWA)
    heading = f"Kennzahlen &ndash; {_html.escape(data.basis.label, quote=True)}"
    body = f"   <h1>{heading}</h1>\n{_year_switch(year, today)}{_tiles(data)}{_logout_form()}"
    return shell("uBuchhaltung", body)


# ── Beleg (/m/receipt) ────────────────────────────────────────────────────────────────────
# Grenzen, die die Seite nennt
RECEIPT_LIMITS = (
    'Eine Datei ist ein Beleg.',
    'Fotos werden abgelegt, aber nicht gelesen.',
    'Die Datei bleibt unverändert.',
    'Anhang aus einer Mail oder einer anderen App: erst im Handy speichern, dann „Datei wählen“.',
)

# Das Skript der Seite: lädt jede gewählte Datei einzeln über ``POST /receipts/upload`` hoch (wie die Belege-Seite am PC) und lässt
# den angelegten Beleg danach über ``POST /receipts/read`` lesen. Bricht die Verbindung beim Hochladen ab, fragt es über
# ``POST /wiso/fdb-upload-result`` nach dem Satz, den der Server zur Kennung im Kopf ``X-Upload-Attempt`` gemerkt hat (nur lesend; das
# Skript der PC-Seiten mit denselben Helfern lädt diese Seite nicht). Es enthält keinen Wert vom Server; was auf der Seite erscheint
# (Dateiname, Sätze der Antwort), geht nur über ``textContent``/``createElement``. Nur ``var`` und ``function``.
_NEW_ID_JS = '''  // Eine Kennung (32 Hex-Zeichen, kein Geheimnis): eines Uploads – der Server merkt den Satz seiner Ablehnung unter ihr – oder einer Maske (server/masks.py)
  function newAttempt() {
    var bytes = (window.crypto && window.crypto.getRandomValues) ? window.crypto.getRandomValues(new Uint8Array(16)) : null;
    var id = '';
    for (var i = 0; i < 16; i++) {
      var value = bytes ? bytes[i] : Math.floor(Math.random() * 256);
      id += (value < 16 ? '0' : '') + value.toString(16);
    }
    return id;
  }
'''

_RECEIPT_JS = r'''<script>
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

''' + _NEW_ID_JS + r'''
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
</script>'''


def PageMobileReceipt() -> str:
    """Die Seite ``/m/receipt``: ein Foto aufnehmen oder Dateien wählen und als Belege ablegen. Kein eigener Schreibweg – das
    Skript nutzt ``POST /receipts/upload`` und ``POST /receipts/read`` der Belege-Seite. Im Demo-Modus steht der feste Satz statt
    der Dateiauswahl da (die Routen lehnen ohnehin ab)."""
    body = "   <h1>Beleg</h1>\n"
    if demo.is_active():
        body += f"   <p class='mBox'>{_esc(upload_handler.RECEIPTS_DEMO_REFUSED)}</p>\n"
        return shell("uBuchhaltung – Beleg", body)
    limits = ''.join(f"<li>{_esc(text)}</li>" for text in RECEIPT_LIMITS)
    body += ("   <div class='mFiles'>\n"
             "    <label class='mButton mPrimary mFile'>Foto aufnehmen"
             "<input type='file' id='mCamera' accept='image/*' capture='environment'></label>\n"
             "    <label class='mButton mFile'>Datei w&auml;hlen"
             "<input type='file' id='mFiles' accept='application/pdf,image/*,.pdf,.xml,text/xml,application/xml' multiple></label>\n"
             "   </div>\n"
             "   <div id='mUploadStatus' class='mBox mStatus' role='status' hidden><p id='mUploadText'></p>"
             "<progress id='mUploadBar' class='mProgress' max='1' value='0' hidden></progress></div>\n"
             "   <div id='mUploadResults'></div>\n"
             f"   <ul class='mMuted mList'>{limits}</ul>\n")
    return shell("uBuchhaltung – Beleg", body, script=_RECEIPT_JS)


# ── Arbeitszeit (/m/worktime) ─────────────────────────────────────────────────────────────
MESSAGE_MAX = 300                    # so viele Zeichen einer Meldung aus der Adresse (``error=``) zeigt eine Seite höchstens
WORKTIME_NO_PERSON = 'Bitte eine Person wählen.'
_LOCATION_LABELS = {'own': 'eigener Ort', 'customer': 'Ort des Kunden'}

# „Speichern“ schickt das Formular ab, ohne die Seite zu verlassen: Lehnt der Server ab, steht sein Satz über dem Knopf, und die Eingaben bleiben. Solange die
# Antwort aussteht, schickt ein zweiter Tipp nichts (der Server prüft trotzdem selbst). Ist die Anmeldung abgelaufen (Weiterleitung auf eine andere Seite) oder
# das Token veraltet (403), hat der Server noch nichts getan: Dann geht das Formular den gewöhnlichen Weg, und der Browser zeigt, was los ist. Nach jeder anderen
# Antwort kann der Eintrag schon gespeichert sein – ein zweites Abschicken legte ihn doppelt an. Hat diese Maske schon gespeichert („Zurück“ im Browser), sagt es
# der Server (409, ``server/masks.py``), und der Nutzer entscheidet, ob aus ihr noch ein Eintrag entstehen soll.
_SUBMIT_ONCE_JS = '''<script>
(function () {
''' + _NEW_ID_JS + '''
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
</script>'''


# Wie am PC (``wtOnKindChange``, ``wtOnKindChosen``): Beginn, Ende, Pause und Arbeitsort gehören nur zur Art „Arbeit“. Bei jeder anderen Art sind die Felder
# gesperrt und werden nicht mitgeschickt – sonst stünden die Angaben des letzten Arbeitstags in einem Urlaubstag. Auch sein Kunde fällt weg, wenn der Nutzer ihn
# nicht selbst gewählt hat: Ein Urlaubstag mit einem Kunden stünde nur auf dessen Stundenzettel. Zurück zur Arbeit ist er wieder da. Ein frei eingetragener
# Arbeitsort gehört zum Kunden des letzten Eintrags: Für einen anderen gilt dessen Ort, und der Text darunter sagt es.
_WORKTIME_KIND_JS = '''<script>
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
</script>'''


def read_message(query):
    """Die Meldung einer Seite aus der Adresse (``error=``, von der Aktion der Seite gesetzt): genau EIN Wert, höchstens
    ``MESSAGE_MAX`` Zeichen – sonst keine. Sie erscheint nur als maskierter Text."""
    values = query.get('error', [])
    return values[0][:MESSAGE_MAX] if len(values) == 1 and values[0].strip() else None


def _options(pairs, selected) -> str:
    """``<option>``-Zeilen aus (Wert, Beschriftung); beide werden maskiert."""
    return ''.join(f"<option value='{_esc(value)}'{' selected' if str(value) == str(selected) else ''}>{_esc(label)}</option>"
                   for value, label in pairs)


def _worktime_rows(entries, customer_names) -> str:
    """Die Einträge eines Tages als Zeilen: Zeit, Art, Kunde und – bei Arbeit – die Stunden (aus Minuten)."""
    rows = ''
    for entry in entries:
        kind = entry[3] or 'work'
        start, end = entry[5] or '', entry[6] or ''
        span = f"{start}–{end}" if start and end else 'ohne Uhrzeit'
        parts = [span, KIND_LABELS.get(kind, str(kind))]
        if entry[4] is not None and customer_names.get(entry[4]):
            parts.append(customer_names[entry[4]])
        hours = f"{format_hours(compute_minutes(start, end, entry[7]))} h" if kind == 'work' else ''
        rows += f"<li><span>{_esc(' · '.join(parts))}</span><span>{_esc(hours)}</span></li>"
    return rows


def PageMobileWorktime(db: Database, person_id, today: date, saved: bool = False, error_msg=None) -> str:
    """Die Seite ``/m/worktime``: einen Arbeitszeit-Eintrag anlegen (nur anlegen – ändern und löschen bleiben am PC), darunter
    die Einträge von heute und die Summe der Woche (Montag bis Sonntag, aus Minuten).

    ``person_id`` kommt aus der Adresse; ist sie keine der wählbaren Personen (``pages_worktime._persons``), gilt die erste.
    Das Formular ist wie am PC mit dem letzten Arbeitseintrag der Person vorbelegt (Kunde, Beginn, Ende, Pause, Arbeitsort);
    den Arbeitsort trägt es unsichtbar mit und nennt ihn. Gespeichert wird über ``POST /m/worktime/add`` – dieselbe Prüfstelle
    wie am PC (``handlers._wt_store``)."""
    persons = worktime_persons(db)
    ids = [row[0] for row in persons]
    if person_id not in ids:
        person_id = ids[0] if ids else None
    body = "   <h1>Arbeitszeit</h1>\n"
    if saved:
        body += "   <p class='mBox mOk' role='status'>Gespeichert.</p>\n"
    if error_msg:
        body += f"   <p class='mError' role='alert'>{_esc(error_msg)}</p>\n"
    if person_id is None:
        body += "   <p class='mBox'>Es gibt noch keine Person für die Arbeitszeit. Bitte am PC unter Stammdaten anlegen.</p>\n"
        return shell("uBuchhaltung – Arbeitszeit", body)
    body += _person_switch(WORKTIME, persons, person_id)

    customers = list(db.fetch_contacts(contact_type='customer'))
    customer_names = {row[0]: row[3] or f"ID {row[0]}" for row in customers}
    last = db.get_last_worktime_for_person(person_id)
    mode = (last[8] if last else None) or 'customer'
    city = (last[9] if last else None) or ''
    if mode not in _LOCATION_LABELS and mode != 'other':
        mode = 'customer'                     # ein Wert aus älterem Bestand, den das Formular nicht kennt
    place = _LOCATION_LABELS.get(mode) or (f"Sonstiger: {city}" if city else 'Sonstiger')
    origin = ' (wie beim letzten Eintrag)' if last else ''
    customer_pairs = [('', '– kein Kunde –')] + [(cid, name) for cid, name in customer_names.items()]
    body += (f"   <form method='POST' action='{WORKTIME_ADD}' class='mBox' data-once>\n"
             f"    {csrf_field()}{masks.id_field()}\n"
             f"    <input type='hidden' name='person_id' value='{_esc(person_id)}'>\n"
             f"    <input type='hidden' name='location_mode' value='{_esc(mode)}'>\n"
             f"    <input type='hidden' name='location_city' value='{_esc(city if mode == 'other' else '')}'>\n"
             f"    <label class='mField'><span>Datum</span><input type='date' name='date' value='{_esc(today.isoformat())}' required></label>\n"
             f"    <label class='mField'><span>Art</span><select name='kind'>{_options(KINDS, 'work')}</select></label>\n"
             "    <div class='mPair'>\n"
             f"     <label class='mField'><span>Beginn</span><input type='time' name='start_time' value='{_esc(last[5] if last else '')}'></label>\n"
             f"     <label class='mField'><span>Ende</span><input type='time' name='end_time' value='{_esc(last[6] if last else '')}'></label>\n"
             "    </div>\n"
             "    <label class='mField'><span>Pause (Minuten)</span><input type='number' name='pause_minutes' min='0' max='1440'"
             f" step='1' inputmode='numeric' value='{_esc((last[7] if last else 0) or 0)}'></label>\n"
             f"    <label class='mField'><span>Kunde</span><select name='customer_id'>"
             f"{_options(customer_pairs, (last[4] if last else '') or '')}</select></label>\n"
             f"    <label class='mField'><span>Notiz</span><textarea name='note' rows='2' maxlength='{NOTE_MAX_LENGTH}'></textarea></label>\n"
             f"    <p class='mMuted' id='mPlace' data-mode='{_esc(mode)}' data-customer='{_esc((last[4] if last else '') or '')}'>"
             f"Arbeitsort: {_esc(place)}{origin}. &Auml;ndern am PC.</p>\n"
             "    <button type='submit' class='mButton mPrimary'>Speichern</button>\n"
             "   </form>\n")

    monday = today - timedelta(days=today.weekday())
    week = list(db.fetch_worktimes(person_id, monday.isoformat(), (monday + timedelta(days=6)).isoformat()))
    todays = [entry for entry in week if str(entry[2]) == today.isoformat()]
    minutes = sum(compute_minutes(entry[5], entry[6], entry[7]) for entry in week if (entry[3] or 'work') == 'work')
    body += "   <h2>Heute</h2>\n"
    body += (f"   <ul class='mBox mRows'>{_worktime_rows(todays, customer_names)}</ul>\n" if todays
             else "   <p class='mMuted'>Noch kein Eintrag.</p>\n")
    body += f"   <p class='mSum'><span>Diese Woche</span><span>{_esc(format_hours(minutes))} h</span></p>\n"
    return shell("uBuchhaltung – Arbeitszeit", body, script=_SUBMIT_ONCE_JS + "\n" + _WORKTIME_KIND_JS)


# ── Fahrt (/m/trip) ───────────────────────────────────────────────────────────────────────
TRIPS_SHOWN = 5                      # so viele der letzten Fahrten des Fahrers zeigt die Seite
_ISO_DAY = re.compile(r'([0-9]{4})-([0-9]{2})-([0-9]{2})')


def _german_day(value) -> str:
    """Ein ISO-Datum als ``TT.MM.JJJJ``; alles andere unverändert als Text."""
    found = _ISO_DAY.fullmatch(str(value or ''))
    return f"{found.group(3)}.{found.group(2)}.{found.group(1)}" if found else str(value or '')


def _person_switch(action: str, persons, person_id) -> str:
    """Das GET-Formular, das die Person wechselt – nur, wenn es mehrere gibt. Ohne Skript."""
    if len(persons) < 2:
        return ''
    names = [(row[0], row[3] or f"ID {row[0]}") for row in persons]
    return (f"   <form method='GET' action='{action}' class='mSwitch'>\n"
            f"    <label class='mField'><span>Person</span><select name='person'>{_options(names, person_id)}</select></label>\n"
            "    <button type='submit' class='mButton'>Wechseln</button>\n   </form>\n")


def _trip_rows(trips, own_address) -> str:
    """Fahrten als Zeilen: Datum, Start → Ziel und die Strecke. Ein leerer Start ist die eigene Adresse (wie am PC)."""
    rows = ''
    for trip in trips:
        route = f"{trip[6] or own_address or '–'} → {trip[7] or '–'}"
        km = f"{trip[10]} km" if trip[10] is not None else ''
        rows += f"<li><span>{_esc(_german_day(trip[2]))} · {_esc(route)}</span><span>{_esc(km)}</span></li>"
    return rows


def PageMobileTrip(db: Database, person_id, today: date, saved: bool = False, error_msg=None) -> str:
    """Die Seite ``/m/trip``: eine Fahrt anlegen (nur anlegen – ändern und löschen bleiben am PC), darunter die letzten Fahrten
    des Fahrers.

    ``person_id`` kommt aus der Adresse; ist sie keine der wählbaren Personen, gilt die erste. Das Fahrzeug ist wie am PC mit
    dem der letzten Fahrt vorbelegt; ein leerer Start heißt „eigene Adresse“ (sie steht als Platzhalter im Feld). Gespeichert
    wird über ``POST /m/trip/add`` – dieselbe Prüfstelle wie am PC (``handlers._trip_fields``). Die Regel „Bleibt locker“ gilt:
    kein Anschluss an die Vorfahrt, weder Fehler noch Hinweis."""
    persons = worktime_persons(db)
    ids = [row[0] for row in persons]
    if person_id not in ids:
        person_id = ids[0] if ids else None
    body = "   <h1>Fahrt</h1>\n"
    if saved:
        body += "   <p class='mBox mOk' role='status'>Gespeichert.</p>\n"
    if error_msg:
        body += f"   <p class='mError' role='alert'>{_esc(error_msg)}</p>\n"
    if person_id is None:
        body += "   <p class='mBox'>Es gibt noch keine Person als Fahrer. Bitte am PC unter Stammdaten anlegen.</p>\n"
        return shell("uBuchhaltung – Fahrt", body)
    body += _person_switch(TRIP, persons, person_id)

    own_address = trip_own_address(db)
    last = db.get_last_trip(person_id)
    vehicles = ''.join(f"<option value='{_esc(name)}'>" for name in db.get_vehicles(person_id))
    body += (f"   <form method='POST' action='{TRIP_ADD}' class='mBox' data-once>\n"
             f"    {csrf_field()}{masks.id_field()}\n"
             f"    <input type='hidden' name='person_id' value='{_esc(person_id)}'>\n"
             f"    <label class='mField'><span>Datum</span><input type='date' name='start_date' value='{_esc(today.isoformat())}' required></label>\n"
             f"    <label class='mField'><span>Start (leer = eigene Adresse)</span><input type='text' name='start_point' maxlength='500'"
             f" placeholder='{_esc(own_address or 'eigene Adresse')}'></label>\n"
             "    <label class='mField'><span>Ziel</span><input type='text' name='destination' maxlength='500' required></label>\n"
             "    <label class='mField'><span>Anlass</span><input type='text' name='reason' maxlength='500'></label>\n"
             "    <label class='mField'><span>Fahrzeug</span><input type='text' name='vehicle' maxlength='500' list='mVehicles'"
             f" value='{_esc((last[8] if last else '') or '')}'></label>\n"
             f"    <datalist id='mVehicles'>{vehicles}</datalist>\n"
             "    <label class='mField'><span>Strecke (km)</span><input type='number' name='distance_km' min='0' step='1'"
             " inputmode='numeric'></label>\n"
             "    <div class='mPair'>\n"
             "     <label class='mField'><span>Tacho Start</span><input type='number' name='start_km' min='0' step='1'"
             " inputmode='numeric'></label>\n"
             "     <label class='mField'><span>Tacho Ende</span><input type='number' name='end_km' min='0' step='1'"
             " inputmode='numeric'></label>\n"
             "    </div>\n"
             "    <p class='mMuted'>Sind beide Tachost&auml;nde angegeben, z&auml;hlt ihre Differenz als Strecke.</p>\n"
             "    <button type='submit' class='mButton mPrimary'>Speichern</button>\n"
             "   </form>\n")

    recent = list(db.fetch_trips(person_id))[-TRIPS_SHOWN:][::-1]
    body += "   <h2>Letzte Fahrten</h2>\n"
    body += (f"   <ul class='mBox mRows'>{_trip_rows(recent, own_address)}</ul>\n" if recent
             else "   <p class='mMuted'>Noch keine Fahrt.</p>\n")
    return shell("uBuchhaltung – Fahrt", body, script=_SUBMIT_ONCE_JS)
