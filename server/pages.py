# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
HTML page generation functions
All functions return complete HTML strings
"""
import hashlib
import html as _html
import json
import math
from db import Database
from db.invoices import InvoiceCol
from money import fmt_eur


def esc(value) -> str:
    """Einen Wert aus Datenbank, Adresse oder Formular für HTML-Text und -Attribute maskieren (NULL = leer)."""
    return _html.escape(str(value if value is not None else ''), quote=True)


def _readable(value):
    """``value`` mit einer Zahl aus 400 Stellen für Unendlich – der Browser liest sie als unendlich – und ``None`` für NaN. Ein Datenblock, den er nicht lesen kann, hielte das ganze
    Skript der Seite an; in der Datenbank steht so etwas nur von Hand."""
    if isinstance(value, dict):
        return {key: _readable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_readable(item) for item in value]
    if not isinstance(value, float) or math.isfinite(value):
        return value
    return None if math.isnan(value) else 10 ** 400 if value > 0 else -10 ** 400


def script_json(value) -> str:
    """JSON zum Einbetten in einen ``<script>``-Block.

    ``json.dumps`` lässt ``<``, ``>`` und ``&`` stehen: Ein ``</script>`` im Wert beendet
    den Block, und alles danach wäre HTML (XSS). Diese Zeichen und die Zeilentrenner
    U+2028/U+2029 (in älterem JavaScript ein Zeilenende innerhalb einer Zeichenkette)
    werden deshalb als ``\\uXXXX`` geschrieben; ``json.loads`` und ``JSON.parse`` lesen daraus
    wieder den ursprünglichen Wert. Unendlich und NaN kennt JSON nicht (``_readable``).

    Nur für ``<script>``-Blöcke. In einem HTML-Attribut beendete schon das ``"`` der
    JSON-Zeichenketten das Attribut: Was ein Element bei einem Ereignis tut, schreibt ``on``.
    """
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except ValueError:
        text = json.dumps(_readable(value), ensure_ascii=False)
    return (text.replace('<', '\\u003c')
            .replace('>', '\\u003e')
            .replace('&', '\\u0026')
            .replace('\N{LINE SEPARATOR}', '\\u2028')
            .replace('\N{PARAGRAPH SEPARATOR}', '\\u2029'))


def script(name: str, **data) -> str:
    """Ein Skript der App einbinden: ``static/js/<name>.js``, mit der Version im Link (der Browser hält es ein Jahr, eine neue Version bringt es neu mit). ``data``: die Werte,
    mit denen es arbeitet – ein JSON-Block mit der ID ``<name>_data`` davor, den der Browser nicht ausführt. Im Quelltext einer Seite steht nie Skript."""
    from version import APP_VERSION
    block = f'<script type="application/json" id="{name}_data">{script_json(data)}</script>\n' if data else ''
    return f'{block}<script src="/js/{name}.js?v={APP_VERSION}"></script>'


#: Was eine Funktion von einem Ereignis bekommt (``on``): das Element, seinen Wert, das Ereignis selbst
THIS, VALUE, EVENT = {'$': 'this'}, {'$': 'value'}, {'$': 'event'}


def on(event: str, function: str, *values) -> str:
    """Was ein Element bei einem Ereignis tut, als Attribut: ``on('click', 'deleteQuote', 12)`` gibt ``data-click='["deleteQuote", 12]'`` – nie Code, nur der Name einer Funktion und
    ihre Werte. Rufen lässt sich, was ``static/js/events.js`` aufzählt. Die Werte sind JSON und hier fertig maskiert, gleich woher sie kommen: vorher maskiert stünden sie falsch da."""
    call = script_json([function, *values]).replace("'", '\\u0027')
    return f"data-{event}='{call}'"


def message(text, kind: str = 'error', stay: bool = False) -> str:
    """Eine Meldung am Seitenrand, sobald die Seite steht (``appMsg``: ``kind`` ist ihre Art, mit ``stay`` bleibt sie bis zum Anklicken); ohne Text nichts. Der Text kommt oft aus der
    Adresse: Er steht als Daten in der Seite, nie als Skript."""
    return f'<script type="application/json" data-message>{script_json([str(text), kind, stay])}</script>' if text else ''


def logo_url(logo):
    """Gespeicherten Logo-Pfad in eine im Browser ladbare URL umwandeln.

    - http(s)-URLs bleiben unverändert.
    - relative Pfade (z.B. 'data/logos/x.png', 'seed_data/private/logo.png')
      werden absolut ('/data/logos/x.png') – der Server liefert diese Verzeichnisse aus.
    Backslashes (Windows) werden zu Slashes normalisiert.
    """
    if not logo:
        return ''
    l = str(logo).strip().replace('\\', '/')
    if l.startswith(('http://', 'https://', '/')):
        return l
    return '/' + l


def logo_on_server(logo):
    """Liegt das gespeicherte Logo als Datei dort, wo die URL aus logo_url()
    hinzeigt – kann der Browser es also von diesem Server laden?

    Gleiche Regeln wie der Static-Handler in ``server/app.py``: ``/data/logos/``
    löst den Dateinamen im logos-Verzeichnis des Nutzers auf, ``/seed_data/private/``
    liegt global, und beide liefern nur Bilddateien der Positivliste
    (``export.pdf_core.LOGO_CONTENT_TYPES``); alles andere (``/static/…``, ein Pfad vom
    eigenen PC, eine SVG-Datei) liefert der Server nicht aus. Returns True/False,
    ``None`` bei http(s)-URLs – die kommen von woanders und lassen sich hier nicht prüfen.
    """
    import os
    from urllib.parse import unquote
    from export.pdf_core import logo_extension
    url = logo_url(logo)
    if not url:
        return False
    if url.startswith(('http://', 'https://')):
        return None
    path = unquote(url.split('?', 1)[0])
    if path.startswith('/data/logos/'):
        import userctx
        name = os.path.basename(path)
        return (bool(name) and logo_extension(name) is not None
                and os.path.isfile(os.path.join(userctx.user_subdir('logos', create=False), name)))
    if path.startswith('/seed_data/private/'):
        # Wie der Static-Handler: nur Dateien, die wirklich unter seed_data/private
        # liegen – sonst verriete die Antwort, ob es beliebige Dateien gibt.
        base = os.path.realpath('seed_data/private')
        try:
            target = os.path.realpath(path[1:])
        except ValueError:                                  # z. B. ein NUL im gespeicherten Wert: keine Datei
            return False
        return (target.startswith(base + os.sep) and logo_extension(path) is not None
                and logo_extension(target) is not None and os.path.isfile(target))
    return False


def page_owner():
    """Für wen und von welcher Version der App eine Seite ist – als Fingerabdruck. Nur wenn er gleich geblieben ist, schickt die Seite eine Anfrage mit neuem Token noch einmal
    (``Footer``): Die Eingaben einer offenen Seite gehören nicht in die Bücher eines anderen Benutzers und nicht an eine andere Version."""
    from version import APP_VERSION
    import userctx as _userctx
    return hashlib.sha256(f'{APP_VERSION} {_userctx.get_user()}'.encode()).hexdigest()[:16]


def Header1(active_page=None):
    """Generate main header with navigation
    
    Args:
        active_page: Name of active page ('dashboard', 'bwa', 'receipts', 'transactions', 'skr', 'miscellaneous', 'about')
                     Active page will be highlighted without link
    """
    from version import APP_VERSION
    import userctx as _userctx
    s = "<!DOCTYPE html>\n"
    s+= "<html>\n <head>\n  <meta charset='UTF-8'>\n"
    s+= "  <title>uBuchhaltung</title>\n"
    # CSRF-Token für Formulare/fetch (leer in der Ersteinrichtung: noch keine Sitzung)
    s+= f"  <meta name='csrf-token' content='{_userctx.get_csrf_token()}'>\n"
    s+= f"  <meta name='page-owner' content='{page_owner()}'>\n"
    # ?v=… als Cache-Buster: erlaubt langes Browser-Caching (kein Flackern durch
    # Revalidierung beim Seitenwechsel), Updates kommen per Versions-Bump an
    s+= f"  <link rel='stylesheet' href='/buch.css?v={APP_VERSION}'>\n"
    s+= "  <link rel='icon' sizes='32x32' href='/favicon.ico'>\n"
    s+= f"  {script('events')}\n </head>\n <body>"
    import demo as _demo
    if _demo.is_active():
        s+= f"<div class='demoBanner'>{_html.escape(_demo.BANNER_TEXT)}</div>"
    
    # Build navigation menu with active page highlighting
    nav_items = []
    
    # Dashboard
    if active_page == 'dashboard':
        nav_items.append('<span class="activePage">Dashboard</span>')
    else:
        nav_items.append('<a href="/dashboard">Dashboard</a>')

    # Betriebswirtschaftliche Auswertung
    if active_page == 'bwa':
        nav_items.append('<span class="activePage">Auswertungen</span>')
    else:
        nav_items.append('<a href="/bwa">Auswertungen</a>')
    
    # Rechnung
    if active_page == 'invoice':
        nav_items.append('<span class="activePage">Rechnung</span>')
    else:
        nav_items.append('<a href="/invoice">Rechnung</a>')
    
    # Stammdaten (Master Data)
    if active_page == 'masterdata':
        nav_items.append('<span class="activePage">Stammdaten</span>')
    else:
        nav_items.append('<a href="/masterdata">Stammdaten</a>')
    
    # Belege
    if active_page == 'receipts':
        nav_items.append('<span class="activePage">Belege</span>')
    else:
        nav_items.append('<a href="/receipts">Belege</a>')
    
    # Buchungen
    if active_page == 'transactions':
        nav_items.append('<span class="activePage">Buchungen</span>')
    else:
        nav_items.append('<a href="/transactions">Buchungen</a>')
    
    
    # Anlagen
    if active_page == 'assets':
        nav_items.append('<span class="activePage">Anlagen</span>')
    else:
        nav_items.append('<a href="/assets">Anlagen</a>')

    # Zeiten (Arbeitszeiten, später auch Fahrten)
    if active_page == 'worktime':
        nav_items.append('<span class="activePage">Zeiten</span>')
    else:
        nav_items.append('<a href="/worktime">Zeiten</a>')

    # Daten (Sicherung, Wiederherstellung, DATEV-Export, WISO-Import; die Adresse bleibt /miscellaneous)
    if active_page == 'miscellaneous':
        nav_items.append('<span class="activePage">Daten</span>')
    else:
        nav_items.append('<a href="/miscellaneous">Daten</a>')
    
    # About
    if active_page == 'about':
        nav_items.append('<span class="activePage">About</span>')
    else:
        nav_items.append('<a href="/about">About</a>')
    
    s += ' | '.join(nav_items)

    # Angemeldeter Benutzer + Abmelden; bei automatischer Anmeldung gibt es keine
    # Sitzung, die man beenden könnte. Abmelden ist eine Aktion: POST, kein Link.
    import userctx
    _user = userctx.get_user()
    if userctx.auth_enabled() and _user:
        if userctx.auto_login_active():
            s += f'&nbsp;&nbsp;&nbsp; 👤 {_html.escape(_user)}'
        else:
            s += f'&nbsp;&nbsp;&nbsp; 👤 {_html.escape(_user)} · <a href="#" {on("click", "appPost", "/logout")}>Abmelden</a>'
    return s

def Header2(content=""):
    """Die zweite Kopfzeile: das Untermenü."""
    return f"<div class='header2'>{content or '&nbsp;'}</div>"

def Header3(content=""):
    """Die dritte Kopfzeile: Zeitraum und Filter."""
    return f"<div class='header3'>{content or '&nbsp;'}</div>"

#: So endet der rechte Bereich jeder Seite mit einer Maske (``.gridRightCol``)
FORM_END = '</div><!-- Ende gridRightCol -->'


def form_part(page):
    """Der rechte Bereich einer Seite allein: Mehr setzt der Stift nicht ein (``openEditForm``, ``part=form``). Anfang und Ende schreibt nur die Seite selbst – in einem Wert ist
    jedes ``<`` maskiert. Eine Seite ohne diesen Bereich (etwa „nicht gefunden“) bleibt ganz."""
    start, end = page.find('<div class="gridRightCol'), page.find(FORM_END)
    return page[start:end + len(FORM_END)] if 0 <= start < end else page


def Footer():
    """Das Ende jeder Seite für den PC: die gemeinsame Rückfrage, die Meldung am Seitenrand und das Grundskript (``static/js/app.js``)."""
    return '''
<div id="app_confirm" style="display:none;position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,.45);z-index:9999;align-items:center;justify-content:center;">
  <div class="modalBox">
    <p id="app_confirm_text" style="margin:0 0 22px;font-size:15px;line-height:1.4;"></p>
    <p id="app_confirm_date_row" class="modalField" hidden><label><span id="app_confirm_date_label"></span>
      <input type="date" id="app_confirm_date"></label><br><span id="app_confirm_date_error" class="errorColor"></span></p>
    <button id="app_confirm_ok" class="coloredButton bg-green">OK</button>
    <button class="coloredButton bg-gray" style="margin-left:10px;"
            ''' + on('click', 'appHide', 'app_confirm') + '''>Abbrechen</button>
  </div>
</div>
<div id="app_msg" style="display:none;position:fixed;bottom:20px;right:20px;max-width:420px;padding:12px 18px;border-radius:5px;font-size:14px;box-shadow:0 2px 10px rgba(0,0,0,.2);z-index:10000;"></div>
''' + script('app') + '\n</body></html>'

def _about_stats():
    """Der Abschnitt „Projekt in Zahlen“ der About-Seite aus ``project_stats.json`` (``server/project_stats.py``): streng gelesen, zur
    Laufzeit wird nichts gezählt. Fehlt die Datei oder ist sie ungültig, fehlt der Abschnitt – die Seite braucht ihn nicht. Jeder Wert
    aus der Datei steht maskiert im HTML."""
    from version import APP_VERSION
    from . import project_stats
    stats = project_stats.load_stats()
    if stats is None:
        return ''

    def count(number):
        return _html.escape(project_stats.format_count(number), quote=True)

    code, tests, data = stats['code'], stats['tests'], stats['data']
    rows = (
        ('Programmcode', f'{count(code["files"])} Dateien &middot; {count(code["lines"])} Zeilen &middot; '
                         f'davon {count(code["code_lines"])} ohne Leerzeilen und Kommentare'),
        ('Tests', f'{count(tests["files"])} Dateien &middot; {count(tests["lines"])} Zeilen &middot; '
                  f'davon {count(tests["code_lines"])} ohne Leerzeilen und Kommentare'),
        ('Tests (Anzahl)', f'{count(tests["functions"])} Testfunktionen &middot; {count(tests["cases"])} Testfälle'),
        ('Seed- und Beispieldaten', f'{count(data["files"])} Dateien &middot; {count(data["lines"])} Zeilen'),
    )
    version = _html.escape(stats['version'], quote=True)
    origin = f'Stand: Version {version}.' if stats['version'] == APP_VERSION else f'Die Zahlen stammen aus Version {version}.'
    s = '<br><br><div class="grid1Col700"><h2>Projekt in Zahlen</h2><table class="reportTable">'
    s += ''.join(f'<tr><td>{label}</td><td>{value}</td></tr>' for label, value in rows)
    s += f'</table><p class="hint">{origin} Gezählt mit tools/project_stats.py; Docstrings zählen als Kommentar.</p></div>'
    return s


#: Meldung der About-Seite, wenn der DB-Export gescheitert ist (``/about?export=error``): fest, der volle Fehler steht im Server-Log.
DB_EXPORT_FAILED_TEXT = 'Der DB-Export ist fehlgeschlagen – Einzelheiten stehen im Server-Log.'

#: Der Satz für einen Administrator in einer Sitzung mit „Angemeldet bleiben“: Die SQL-Konsole steht ihr nicht zur Verfügung (``auth.sql_console_remembered``).
#: Er steht fest hier, als Hinweis auf der About-Seite (``_about_console_remembered``) und als Antwort von ``POST /execute_sql`` (403).
CONSOLE_REMEMBERED_TEXT = 'Die SQL-Konsole steht in einer Sitzung mit „Angemeldet bleiben“ nicht zur Verfügung – bitte am PC neu anmelden.'

#: Derselbe Satz für die übrigen Werkzeuge des Administrators (``auth.admin_tools_remembered``): als Antwort von ``POST /db_export`` und ``POST /data/reset`` (403) und
#: als Hinweis im Kasten „Bestand leeren“ auf *Daten*. Der Satz steht nur hier.
FUNCTION_REMEMBERED_TEXT = 'Diese Funktion steht in einer Sitzung mit „Angemeldet bleiben“ nicht zur Verfügung – bitte am PC neu anmelden.'


def _digits(query, name):
    """Der Wert des Query-Parameters ``name`` als Zahl: genau ein Wert aus 1 bis 18 ASCII-Ziffern, sonst ``None``."""
    values = query.get(name, [])
    if len(values) == 1 and values[0].isascii() and values[0].isdigit() and len(values[0]) <= 18:
        return int(values[0])
    return None


def export_message(query):
    """Meldung zum DB-Export aus der Query der Weiterleitung (``Database.export_to_sql``, ``handlers.handle_db_export``): ``(Text, Art)``
    für ``appMsg`` bei ``?export=ok&tables=…&rows=…`` (beide Zahlen streng gelesen: der Text ist fest, die Zahlen kommen nur als Zahlen
    hinein) bzw. ``?export=error`` (``DB_EXPORT_FAILED_TEXT``); ``None``, wenn die Adresse keine nennt oder sie nicht streng passt."""
    status = query.get('export', [])
    if len(status) != 1:
        return None
    if status[0] == 'error':
        return DB_EXPORT_FAILED_TEXT, 'error'
    tables, rows = _digits(query, 'tables'), _digits(query, 'rows')
    if status[0] == 'ok' and tables is not None and rows is not None:
        return f'Export erfolgreich: {tables} Tabellen, {rows} Zeilen.', 'success'
    return None


def _about_database_overview(db):
    """Der Abschnitt „Datenbank-Übersicht“ der About-Seite (bis dahin auf der Seite Sonstiges): je Tabelle die Zahl der Einträge
    (``Database.get_table_statistics``), für jeden angemeldeten Benutzer. Jeder Wert steht maskiert da."""
    rows = ''.join(f'<tr><td>{_html.escape(str(name), quote=True)}</td><td class="num">{_html.escape(str(count), quote=True)}</td></tr>'
                   for name, count in db.get_table_statistics())
    return ('<br><br><div class="grid1Col700"><h2>Datenbank-Übersicht</h2><table class="reportTable">'
            f'<tr><th>Tabelle</th><th class="num">Anzahl Einträge</th></tr>{rows}</table></div>')


def _about_sql_console():
    """Der Kasten „SQL-Befehle ausführen“ samt der Vorlage „Zeitbereich löschen“ und seinem Skript – HTML und Skript wie bis dahin auf der
    Seite Sonstiges (gleiche IDs, gleiche Funktionen), nur ohne den Platz im Raster dort. Er geht an ``POST /execute_sql``
    (``handlers.handle_execute_sql``); die Seite zeigt ihn nur, wo ``auth.sql_console_allowed()`` gilt (anderswo ``_about_console_remembered`` bzw. nichts)."""
    s = '<div class="rectRounded">'
    s += '''
        <h2>SQL-Befehle ausführen</h2>
        Gib hier SQL-Befehle ein (mehrere Befehle durch Semikolon getrennt). Zeitgrenze je Anfrage: 60 Sekunden, sehr große Ausgaben werden gekürzt:<br>
        <textarea id="sql_input" rows="15" cols="100" class="textareaSql" placeholder="SELECT * FROM ChartOfAccounts WHERE AccountNumber = 6805;"></textarea>
        <div class="rowWithObjects">
            <label><input type="checkbox" id="sql_write" autocomplete="off">&nbsp;Schreiben erlauben</label>
        </div>
        <p class="hint">Ohne Haken läuft die Konsole nur lesend. Mit Haken laufen alle Befehle in einer Transaktion: Scheitert einer, wird nichts geändert.</p>
        <div>
            <button type="button" ''' + on('click', 'executeSql') + ''' class="coloredButton bg-orange">SQL ausführen</button>
            <span style="color: red; margin-left: 20px;">⚠️ Achtung: SQL-Befehle werden direkt ausgeführt!</span>
        </div>
        <br><br>
        <h3>Zeitbereich löschen</h3>
            <div>Erzeugt ein Lösch-Skript für Belege, Buchungen, Rechnungen und Angebote im Zeitraum und fügt es oben ins SQL-Feld ein.
                Zum Ausführen „Schreiben erlauben“ ankreuzen und obigen Button klicken. Dateien im Dateisystem bleiben erhalten.</div>
        <div>
            <label>Von:&nbsp;<input type="date" id="range_del_from"></label>
            <label>Bis:&nbsp;<input type="date" id="range_del_to"></label>
            <button type="button" ''' + on('click', 'buildRangeDeleteSql') + ''' class="coloredButton bg-blue">SQL erzeugen</button>
        </div>
        <div id="sql_status" style="margin-top: 10px;"></div>
        <textarea id="sql_output" rows="20" cols="100" readonly class="textareaSql" style="display: none;"></textarea>
        ''' + script('sql_console')
    s += '</div>'
    return s


def _about_console_remembered():
    """Der Hinweis statt der SQL-Konsole für einen Administrator in einer Sitzung mit „Angemeldet bleiben“ (``CONSOLE_REMEMBERED_TEXT``): ein Kasten mit dem festen
    Satz – ohne Eingabefeld, Knopf und Skript. Vorhandene Klassen."""
    return f'<div class="rectRounded"><p class="hint">{_html.escape(CONSOLE_REMEMBERED_TEXT, quote=True)}</p></div>'


def _about_db_export(query):
    """Der Kasten „DB-Export“ (``POST /db_export``) – er hängt an der SQL-Konsole und steht nur, wo sie steht. ``query``: die Query der Adresse; nennt
    sie das Ergebnis eines Exports (``export_message``), steht es nach dem Laden am Seitenrand (``message``)."""
    s = '<div class="rectRounded">'
    s += '''
        <h2>DB-Export</h2>
        <p>Exportiert alle Tabelleninhalte als INSERT-Statements in die Datei
        <code>db-export.sql</code> im Datenverzeichnis.
        Ein kleinerer Export lässt sich im SQL-Konsolenbereich einfügen (mit „Schreiben erlauben“);
        für ganze Bestände gibt es die Datensicherung.</p>
        <form method="POST" action="/db_export">
            <button type="submit" class="coloredButton bg-blue">&#x1F4BE; DB-Export</button>
        </form>
        '''
    s += message(*(export_message(query) or ('',)))
    s += '</div>'
    return s


def PageAbout(db=None, query=None):
    """Generate about page.

    Mit ``db`` (der Server übergibt sie immer) folgen auf „Projekt in Zahlen“ die Datenbank-Übersicht – für jeden angemeldeten Benutzer –
    und, nur für die, die die SQL-Konsole benutzen dürfen (``auth.sql_console_allowed``), ganz unten die SQL-Konsole und der DB-Export;
    wer sie nicht benutzen darf, sieht weder die Kästen noch ihre Skripte. Einzige Ausnahme: Ein Administrator in einer Sitzung mit „Angemeldet bleiben“
    (``auth.sql_console_remembered``) sieht an ihrer Stelle den festen Hinweis ``CONSOLE_REMEMBERED_TEXT``. Ohne ``db`` bleibt die Seite, wie sie war.
    ``query``: die Query der Adresse (``parse_qs``); sie trägt nur das Ergebnis eines DB-Exports (``export_message``)."""
    from version import APP_VERSION
    s = Header1('about')
    s+= Header2()
    s+= Header3()
    s+= "<h1>uBuchhaltung</h1>"
    s+= f'Version {APP_VERSION} <br>Deine einfache Buchführungssoftware, entwickelt von <a href="https://unsix.de">unsix</a>.<br><br>'
    s+= f'''Download auf GitHub: <a href="https://github.com/NobseVomBerg/uBuchhaltung">uBuchhaltung auf GitHub</a><br><br>
uBuchhaltung ist ein Open-Source-Projekt unter der AGPL-Lizenz, das mit Leidenschaft entwickelt wird, um Selbstständigen und kleinen
Unternehmen eine benutzerfreundliche Buchführungssoftware zu bieten, die die gängigsten Anforderungen direkt abdeckt und darüber
hinaus einfach erweiterbar ist. So kannst Du SKR-Konten nach Bedarf hinzufügen oder AFA-Abschreibungen anpassen.<br><br>
Wenn du Fragen hast, lies die MD-Files oder lass Dir das Projekt von einer KI Deiner Wahl kurz erklären.<br><br>
Lizenz: <a href="https://www.gnu.org/licenses/agpl-3.0">AGPL-3.0-or-later</a> &middot;
Kommerzielle Lizenz ohne AGPL-Pflichten: <span id="licenseContact"><noscript>E-Mail-Anzeige ben&ouml;tigt JavaScript</noscript></span>'''
    s+= script('about')
    s+= _about_stats()
    if db is not None:
        import auth as _auth
        s+= _about_database_overview(db)
        if _auth.sql_console_allowed():
            s+= '<br><br><div class="grid1Col gridMiddle">' + _about_sql_console() + _about_db_export(query or {}) + '</div>'
        elif _auth.sql_console_remembered():
            s+= '<br><br><div class="grid1Col gridMiddle">' + _about_console_remembered() + '</div>'
    s+= Footer()
    return s

def PageReminders(db: Database):
    """Generate reminders/dunning page for overdue invoices"""
    from datetime import date
    from decimal import Decimal

    today = date.today()

    def open_amount(inv):
        """Offener Betrag; Altbestand ohne AmountDue (NULL) gilt als voll offen."""
        due = inv[InvoiceCol.AMOUNT_DUE]
        return due if due is not None else (inv[InvoiceCol.SUM_GROSS] or Decimal(0))

    def due_date(inv):
        """Fälligkeitsdatum als date – None bei leerem oder ungültigem Eintrag."""
        try:
            return date.fromisoformat(str(inv[InvoiceCol.DUE_DATE]))
        except ValueError:
            return None

    def row(inv, amount, days_text, style=''):
        """Eine Rechnung in einer der beiden Tabellen."""
        buyer_name = str(inv[InvoiceCol.BUYER_COMPANY] or inv[InvoiceCol.BUYER_NAME] or '')[:30]
        texts = (inv[InvoiceCol.NUMBER], inv[InvoiceCol.DATE], inv[InvoiceCol.DUE_DATE], buyer_name)
        return (f"<tr{style}>" + ''.join(f"<td>{esc(text or '')}</td>" for text in texts)
                + f"<td style='text-align: right;'>{amount}</td><td>{days_text}</td>"
                f"<td><a href='/invoice/view?id={inv[InvoiceCol.ID]}'>Ansicht</a></td></tr>")

    overdue = db.get_overdue_invoices()
    due_soon = db.get_invoices_due_soon(days=7)
    
    s = Header1('invoice')
    from .pages_invoice import document_submenu
    s += Header2(document_submenu('reminders'))
    s += Header3()
    
    s += "<h2>Mahnwesen & Fälligkeiten</h2>"
    
    # Statistics
    total_overdue_amount = sum((open_amount(inv) for inv in overdue), Decimal(0))
    overdue_count = len(overdue)
    
    s += f'''
    <div style="margin-bottom: 20px; padding: 15px; background-color: #fff3cd; border-left: 4px solid #ffc107; border-radius: 5px;">
        <h3 style="margin-top: 0; color: #856404;">⚠️ Überfällige Rechnungen</h3>
        <p style="margin: 0;"><strong>{overdue_count} Rechnung(en)</strong> überfällig | 
        Offener Betrag: <strong style="color: #dc3545;">{fmt_eur(total_overdue_amount)}</strong></p>
    </div>
    '''
    
    if overdue:
        s += "<h3>Überfällige Rechnungen (Mahnung erforderlich)</h3>"
        s += "<table style='width: 100%;'>"
        s += "<tr><th>RE-Nr.</th><th>Datum</th><th>Fällig seit</th><th>Kunde</th><th>Betrag</th><th>Überfällig (Tage)</th><th>Aktionen</th></tr>"
        
        for inv in overdue:
            due = due_date(inv)
            
            # Calculate days overdue; ohne gültiges Fälligkeitsdatum gibt es keine Verzugstage
            if due is None:
                row_style = ""
                days_text = "–"
            else:
                days_overdue = (today - due).days
                # Color code by severity
                if days_overdue > 60:
                    row_style = "background-color: #f8d7da;"  # Red - 3rd reminder
                    severity = "🔴 Mahnstufe 3"
                elif days_overdue > 30:
                    row_style = "background-color: #fff3cd;"  # Yellow - 2nd reminder
                    severity = "🟡 Mahnstufe 2"
                else:
                    row_style = "background-color: #d1ecf1;"  # Blue - 1st reminder
                    severity = "🔵 Mahnstufe 1"
                days_text = f"{days_overdue} Tage<br><small>{severity}</small>"
            
            s += row(inv, f'<strong>{fmt_eur(open_amount(inv))}</strong>', days_text, f" style='{row_style}'")
        
        s += "</table>"
    else:
        s += "<p style='color: #28a745;'>✓ Keine überfälligen Rechnungen vorhanden.</p>"
    
    # Invoices due soon
    s += "<h3 style='margin-top: 30px;'>Rechnungen fällig in den nächsten 7 Tagen</h3>"
    
    if due_soon:
        s += "<table style='width: 100%;'>"
        s += "<tr><th>RE-Nr.</th><th>Datum</th><th>Fälligkeitsdatum</th><th>Kunde</th><th>Betrag</th><th>Verbleibende Tage</th><th>Aktionen</th></tr>"
        
        for inv in due_soon:
            due = due_date(inv)
            days_text = f"{(due - today).days} Tage" if due is not None else "–"
            
            s += row(inv, fmt_eur(open_amount(inv)), days_text)
        
        s += "</table>"
    else:
        s += "<p><em>Keine Rechnungen in den nächsten 7 Tagen fällig.</em></p>"
    
    s += Footer()
    return s
