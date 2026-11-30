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
from datetime import date

import demo
import userctx
from db import Database
from version import APP_VERSION

from .pages_dashboard import HISTORY_FIRST_YEAR, kpi_lines, load_dashboard_data

HOME = '/m'                         # Startseite der mobilen Seiten – das feste Ziel nach der mobilen Anmeldung
LOGIN = '/login?m=1'                # mobile Anmeldeseite – das feste Ziel ohne Sitzung und nach dem Abmelden
STYLESHEET = '/mobil.css'

# Die Knöpfe der Knopfleiste: (Adresse, Beschriftung). Eine Seite steht erst hier, wenn es sie gibt.
NAV = ()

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


def shell(title: str, body: str, signed_in: bool = True) -> str:
    """Das Gerüst jeder mobilen Seite: Viewport, nur ``mobil.css``, Kopfzeile (Name der App, angemeldeter Benutzer), Inhalt,
    Knopfleiste und der Link zur großen Ansicht. Ohne Anmeldung (``signed_in=False``, die Anmeldeseite) gibt es weder Token
    noch Benutzer, Knopfleiste oder Link. ``body`` ist fertiges HTML."""
    user = userctx.get_user() if signed_in else None
    token = userctx.get_csrf_token() if signed_in else ''
    out = ("<!DOCTYPE html>\n<html lang='de'>\n <head>\n  <meta charset='UTF-8'>\n"
           "  <meta name='viewport' content='width=device-width, initial-scale=1'>\n"
           f"  <title>{_esc(title)}</title>\n"
           f"  <meta name='csrf-token' content='{_esc(token)}'>\n"
           f"  <link rel='stylesheet' href='{STYLESHEET}?v={APP_VERSION}'>\n"
           "  <link rel='icon' sizes='32x32' href='/favicon.ico'>\n"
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
    return out + _SCRIPT + "\n </body>\n</html>"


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
    Kontenauswahl. Rein lesend; das Cookie des Zeitraums wird weder gelesen noch gesetzt."""
    data = load_dashboard_data(db, f'{year:04d}-01-01', f'{year:04d}-12-31', None, today, history=False)
    body = f"   <h1>Kennzahlen</h1>\n{_year_switch(year, today)}{_tiles(data)}{_logout_form()}"
    return shell("uBuchhaltung", body)
