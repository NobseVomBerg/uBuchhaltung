# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Receipts page (Belege: Upload, Anzeige und Bearbeitung)
"""
import datetime
import traceback
from urllib.parse import quote
import demo
import receipt_reading
from db import Database
from db.receipts import receipt_state
from . import masks
from . import receipt_files
from . import receipt_links
from . import receipt_reader
from .pages import Header1, Header2, Header3, Footer, message, script, script_json, esc as _esc
from .pages_worktime import saved_note
from .period import period_filter_widget
from .upload_handler import RECEIPTS_DEMO_REFUSED

NO_FILE_TEXT = 'keine Datei'
FILE_OUTSIDE_TEXT = 'Datei nicht im Belegordner'
DELETE_QUESTION = "'Beleg wirklich löschen?'"          # als Argument im onclick (Anführungszeichen gehören dazu)
UNREAD_CELL_TEXT = 'ungelesen'                         # Spalte „Gelesen“: eine Datei ohne Lesung
READING_HINT = 'Gelesene Werte sind eine Lesung der Datei – bitte prüfen.'
SUGGESTIONS_HINT = 'Vorschläge beruhen auf der Lesung der Datei: Betrag, Rechnungsnummer, Name und Datum. Bitte prüfen.'
NO_SUGGESTIONS_TEXT = 'Keine passende Buchung gefunden.'
NO_AMOUNT_TEXT = 'Ohne gelesenen Betrag gibt es keine Vorschläge.'
LINKED_TEXT = 'Der Beleg ist bereits einer Buchung zugeordnet.'
MISMATCH_CHECKS = (receipt_reader.SUM_CHECK_TEXTS['mismatch'], receipt_reader.RATE_CHECK_TEXTS['mismatch'])   # Proben, die nicht stimmen: Warnfarbe
MSG_MAX_LENGTH = 500                                   # so lang ist die Meldung einer Weiterleitung (``?msg=``) höchstens, die die Seite zeigt
# Die Seite eines Belegs nach dem Upload einer einzelnen Datei (``/receipts/edit?id=<n>&uploaded=1&date_read=0|1``; ``app._uploaded_param`` liest
# die Adresse, ``PageReceiptEdit(uploaded=…)`` bekommt eine der beiden Herkünfte): das Datum stammt aus der Datei – oder es ließ sich nicht
# lesen, und eingesetzt ist der Tag des Uploads (Warnfarbe). Dahinter steht jeweils der Satz zum Jahr: Die Nummer wird beim Speichern nur neu
# vergeben, wenn der Nummernkreis nach Jahren zählt (``Database.update_receipt``).
UPLOADED_READ = 'read'
UPLOADED_UPLOAD_DAY = 'upload_day'
UPLOADED_TEXTS = {
    UPLOADED_READ: 'Beleg hochgeladen. Das Datum stammt aus der Datei – bitte Datum und Nummer prüfen.',
    UPLOADED_UPLOAD_DAY: ('Beleg hochgeladen. Das Datum ließ sich nicht aus der Datei lesen, eingesetzt ist der Tag des Uploads – '
                          'bitte prüfen.'),
}
UPLOADED_YEAR_TEXT = ('Liegt das Datum in einem anderen Jahr, vergibt die App beim Speichern die Nummer neu, '
                      'sofern der Nummernkreis nach Jahren zählt.')


def _period_fields(period):
    """Der Zeitraum der Belegliste als versteckte Felder ihrer Formulare (``from``/``to``; ``None``: keine): Liegt der gespeicherte Beleg außerhalb, sagt es die Liste
    (``handlers._receipts_location``)."""
    if not period or None in period:
        return ''
    return ''.join(f'<input type="hidden" name="{name}" value="{_esc(day)}">' for name, day in zip(('from', 'to'), period))


def _file_text(info):
    """Der Text zur Datei eines Belegs (Formular und Seite zum Bearbeiten): ihr Name, ``keine Datei`` oder der Hinweis, dass ein
    gespeicherter Pfad nicht gilt."""
    if info is None:
        return NO_FILE_TEXT
    return FILE_OUTSIDE_TEXT if info is False else info.name


def _file_cell(info, id_url):
    """Die Zelle „Datei“ der Liste: ``–`` ohne Datei, der Hinweis bei einem Pfad, der nicht gilt, sonst „Ansehen“ (nur, wenn die Datei
    im Browser angezeigt werden darf: ``inline_type``) und „Herunterladen“. ``id_url`` ist die prozentkodierte ID des Belegs."""
    if info is None:
        return '–'
    if info is False:
        return f'<span class="muted">{FILE_OUTSIDE_TEXT}</span>'
    links = []
    if info.inline:
        links.append(f'<a href="/receipts/file?id={id_url}&amp;inline=1" target="_blank" rel="noopener">Ansehen</a>')
    links.append(f'<a href="javascript:void(0);" onclick="appDownload(\'/receipts/file?id={id_url}\')">Herunterladen</a>')
    return ' | '.join(links)


def _delete_question(number, info):
    """Das zweite Argument des ``appConfirmPost`` zum Löschen. Wird die Datei mitgelöscht (sie liegt in ``Belege/``), sagt die
    Rückfrage es und nennt die Nummer; die Nummer ist ein Wert aus der Datenbank: als JSON-Zeichenkette, im Attribut maskiert."""
    if not info or not info.removable:
        return DELETE_QUESTION
    label = f"Beleg {str(number or '').strip()}".strip()
    return _esc(script_json(f'{label} und seine Datei wirklich löschen?'))


def _read_cell(info, summary):
    """Die Zelle „Gelesen“ der Liste (mit der Klasse ``readCell``: eine Mindestbreite, damit der Text in einem schmalen Fenster nicht
    auf viele Zeilen umbricht): ``–`` ohne Datei, ``ungelesen`` ohne Lesung, sonst der Text zur Lesung (``receipt_reader.summary_text``)
    – maskiert. ``summary``: die Zeile des Belegs aus ``document_reading_summaries``."""
    if info is None:
        text = '–'
    else:
        text = _esc(UNREAD_CELL_TEXT if summary is None else receipt_reader.summary_text(summary))
    return f'<td class="readCell">{text}</td>'


def suggestions_empty_text(linked, reading):
    """Der Satz zu einer leeren Liste der Vorschläge – die eine Entscheidung für die Seite des Belegs und die Route
    ``/receipts/suggestions``: ``LINKED_TEXT``, wenn der Beleg schon an einer Buchung hängt (``linked``; dann gibt es keine Vorschläge),
    ``NO_AMOUNT_TEXT``, wenn die Lesung keinen Brutto nennt (oder es keine gibt: ``reading`` ist ``None``), sonst ``NO_SUGGESTIONS_TEXT``."""
    if linked:
        return LINKED_TEXT
    gross = reading.get('GrossMinor') if isinstance(reading, dict) else None
    return NO_SUGGESTIONS_TEXT if receipt_reader.amount_text(gross) is not None else NO_AMOUNT_TEXT


def _unread_box(count, ids):
    """Der Kasten über der Liste: wie viele Belege mit Datei noch nicht (oder nur mit älteren Regeln) gelesen sind, und der Knopf, der
    die ``ids`` (höchstens ``READ_BATCH``) nacheinander liest (``readReceipts``). Ohne ungelesene Belege ein versteckter, leerer Platz:
    Dort zeigt das Skript nach einem Upload seinen Fortschritt. Die IDs gehen über ``script_json`` ins ``onclick``."""
    if not ids:
        return '<div id="readBox" class="rectRounded" hidden></div>\n'
    one = count == 1
    text = (f'{count} {"Beleg" if one else "Belege"} mit Datei {"ist" if one else "sind"} '
            'noch nicht (oder nur mit älteren Regeln) gelesen.')
    if count > len(ids):
        text += f' Gelesen werden die nächsten {len(ids)}.'
    label = '1 ungelesenen Beleg lesen' if len(ids) == 1 else f'{len(ids)} ungelesene Belege lesen'
    return (f'<div id="readBox" class="rectRounded"><p>{_esc(text)}</p>'
            f'<button type="button" class="coloredButton btn-sm bg-blue" onclick="readReceipts({_esc(script_json(ids))})">'
            f'{_esc(label)}</button></div>\n')


def PageReceipts(db: Database, date_from=None, date_to=None, err=None, msg=None, saved=None):
    """Generate receipts page with upload functionality

    ``err``: Klartext, warum eine Aktion abgelehnt wurde (z. B. ein Beleg, auf den Buchungen verweisen, lässt sich
    nicht löschen); er kommt aus der Adresse und erscheint nur als Meldung am Seitenrand (``appMsg``).

    ``msg``: ein Hinweis nach einer Aktion, die gelungen ist (z. B. der Beleg hat wegen seines neuen Datums eine neue Nummer bekommen,
    ``handlers.receipt_update_message``); wie ``err`` aus der Adresse und nur als Meldung am Seitenrand, in der Art ``info``, auf
    ``MSG_MAX_LENGTH`` Zeichen gekürzt und ohne Zeitgeber (``appMsg(…, true)``: sie bleibt, bis man sie anklickt oder die Seite verlässt).

    ``saved``: der Tag eines eben gespeicherten Belegs, der nicht in der Liste steht (``saved_note``) – sein Satz steht hinter ``msg`` in derselben Meldung."""
    current_year = datetime.datetime.now().year

    rows = db.fetch_receipts()
    # Serverseitiger Zeitraum-Filter (Belegmenge klein → Python-Filter genügt)
    if date_from and date_to:
        rows = [r for r in rows if r[2] and date_from <= r[2] <= date_to]
    counts = db.receipt_link_counts()

    # Nächste Belegnummer vorschlagen, ohne den Zähler zu verbrauchen.
    # peek_next_number berücksichtigt das eingestellte NumberFormat – die
    # frühere Handrechnung hier hängte den Prefix immer vor die Nummer.
    next_receipt_number = db.peek_next_number('receipt_company', current_year)[0] or ''
    # Im Demo-Modus legt der Server keine Dateien eines Besuchers ab: statt der Ablage steht dort der Satz (und kein Skript)
    upload_allowed = not demo.is_active()
    # Die Lesung eines Belegs (Spalte „Gelesen“ aus EINER Abfrage); der Kasten zum Lesen der ungelesenen gibt es wie den Upload nur
    # außerhalb des Demo-Modus
    summaries = db.document_reading_summaries()
    read_box = ''
    if upload_allowed:
        version = receipt_reading.READER_VERSION
        unread = db.count_unread_receipts(version)
        read_box = _unread_box(unread, db.unread_receipt_ids(version, receipt_reader.READ_BATCH) if unread else [])

    s = Header1('receipts')
    # Suche nach Header2; Zeitraum (Von/Bis + Jahr + Monat) zentral in Header3.
    s += Header2(
        '<div class="rowWithObjects"><div>'
        '<label>🔍 Suche:</label> '
        '<input type="text" id="receiptSearch" oninput="filterReceipts()" '
        'placeholder="Nummer / Dateiname / Info" style="width: 200px;">'
        '</div></div>'
    )
    s += Header3(period_filter_widget(date_from, date_to, '/receipts'))
    
    # ── Zwei-Spalten-Layout: links scrollbare Belege, rechts Upload + Formular ──
    s += '''
    <div class="grid2Cols gridMain">

        <!-- LINKS: scrollbare Belegliste -->
        <div class="gridLeftCol">
    '''
    s += read_box
    s += '''
            <table>
                <tr><th>Nr.</th><th>Datum</th><th>Dateiname</th><th>Datei</th><th class="readCell">Gelesen</th><th>Info</th><th>Buchungen</th><th>Aktionen</th></tr>
        '''
    for row in rows:
        rid = _esc(row[0])
        n   = _esc(row[1])
        # Gelöscht wird über die ID des Belegs (die Nummer ist nicht eindeutig). In der Adresse innerhalb des onclick
        # steht sie prozentkodiert: Ein nur HTML-maskiertes Hochkomma löst der Browser dort wieder auf (gespeichertes Skript).
        id_url = quote(str(row[0]), safe='')
        dt  = _esc(row[2])
        fn  = _esc(row[3])
        inf = _esc(row[5])
        info = receipt_files.file_info(row[4])
        s += (f'<tr class="receipt-row" data-date="{dt}" data-id="{rid}" data-number="{n}" data-filename="{fn}" '
              f'data-file="{_esc(_file_text(info))}" data-info="{inf}" data-state="{receipt_state(row)}">')
        s += (f'<td>{n}</td><td>{dt}</td><td>{fn}</td><td>{_file_cell(info, id_url)}</td>'
              f'{_read_cell(info, summaries.get(row[0]))}<td>{inf}</td>')
        s += (f'<td><a href="/receipts/edit?id={id_url}" title="Verknüpfte Buchungen ansehen und zuordnen">'
              f'{counts.get(row[0], 0)}</a></td>')
        s += (f'<td>'
              f'<a href="#" class="action-icon" onclick="editReceiptFromRow(this); return false;" title="Bearbeiten">&#9998;</a>'
              f' <a href="javascript:void(0);" class="action-icon delete-icon" title="L\u00f6schen"'
              f' onclick="appConfirmPost(\'/receipts/delete?id={id_url}\', {_delete_question(row[1], info)})">&#128465;</a>'
              f'</td></tr>')
    s += '''
            </table>
        </div><!-- Ende linke Spalte -->

        <!-- RECHTS: Drag&Drop oben, Formular unten -->
        <div class="gridRightCol">

            <!-- Drag & Drop -->
            <div class="rectRounded">
                <h2>Belege hochladen</h2>
    '''
    if upload_allowed:
        s += '''
                <div id="dropZone">
                    <p>Dateien hier ablegen (Drag &amp; Drop)</p>
                    <input type="file" id="fileInput" multiple>
                    <button id="fileButton" autocomplete="off" onclick="document.getElementById('fileInput').click()">Oder Dateien ausw&auml;hlen</button>
                </div>
                <div id="uploadStatus"></div>
        '''
    else:
        s += f'<p>{_esc(RECEIPTS_DEMO_REFUSED)}</p>'
    s += '''
            </div>

            <!-- Neuer Beleg / Beleg bearbeiten -->
            <div class="rectRounded">
                <h2 id="receiptFormTitle">Neuer Beleg</h2>
                <form method="POST" action="/add_receipt" id="receiptForm" data-once>
                    <input type="hidden" name="id" id="editId" value="">
    '''
    s += masks.id_field() + masks.state_field(None) + _period_fields((date_from, date_to))
    # Der Vorschlag folgt der Formatvorlage des Nummernkreises (frei eintippbar): maskieren. Das versteckte Feld hält ihn fest:
    # Ist die Nummer beim Absenden noch der Vorschlag, vergibt der Server frisch (ein zweites Fenster kann ihn verbraucht haben).
    s += f'<input type="hidden" name="number_suggestion" value="{_esc(next_receipt_number)}">'
    s += '''
                    <table class="form-table">
    '''
    s += f'<tr><td>Nummer:</td><td><input type="text" name="number" id="editNumber" value="{_esc(next_receipt_number)}"></td></tr>'
    s += '''
                        <tr><td>Datum:</td><td><input type="date" name="date" id="editDate" required></td></tr>
                        <tr><td>Dateiname:</td><td><input type="text" name="filename" id="editFilename"
                            placeholder="JJJJMMTT Name (was gekauft wurde)"
                            title="Namenskonvention f&uuml;r eingehende Belege: JJJJMMTT Kunden-/Lieferantenname (kurze Liste der K&auml;ufe)"></td></tr>
                        <tr id="editFileRow" hidden><td>Datei:</td><td id="editFileText"></td></tr>
                        <tr id="editLinksRow" hidden><td>Buchungen:</td><td><a id="editLinks" href="/receipts">Verknüpfungen ansehen und zuordnen</a></td></tr>
                        <tr><td>Info:</td><td><input type="text" name="info" id="editInfo"></td></tr>
                        <tr><td></td><td>
                            <div id="btnNew">
                                <input type="submit" value="Beleg hinzuf&uuml;gen" class="coloredButton btn-sm bg-green">
                            </div>
                            <div id="btnEdit" style="display:none">
                                <input type="submit" value="Aktualisieren" class="coloredButton btn-sm bg-green">
                                <button type="button" class="coloredButton btn-sm bg-gray" onclick="resetReceiptForm()">Abbrechen</button>
                            </div>
                        </td></tr>
                    </table>
                </form>
            </div>

        </div><!-- Ende rechte Spalte -->
    </div><!-- Ende Zwei-Spalten-Layout -->
    '''
    if upload_allowed:
        s += script('receipt_upload')

    s += script('receipts')
    s += message(err)
    s += message(' '.join(text for text in ((msg or '')[:MSG_MAX_LENGTH], saved_note(saved, date_from, date_to)) if text), 'info', stay=True)
    s+= Footer()
    return s



def _reading_box(receipt, info, payload, read_allowed):
    """Der Kasten „Gelesen“ auf der Seite eines Belegs, serverseitig gebaut – jeder Wert maskiert. ``payload``: die Lesung als
    ``receipt_reader.reading_payload`` (``None``: noch nicht gelesen). Er nennt Status, Herkunft und Zeitpunkt, in einer Tabelle die
    gelesenen Felder (das Zitat aus dem Beleg bzw. der BT-Bezeichner der E-Rechnung klein darunter), die Proben (Summe, Steuer zum Satz;
    eine, die nicht stimmt, in Warnfarbe) und die Hinweise, dazu den festen Satz ``READING_HINT``. Den Knopf „Lesen“/„Neu lesen“ gibt es nur mit Datei und außerhalb des Demo-Modus; weicht
    das gelesene Datum vom Belegdatum ab, bietet „Gelesenes Datum übernehmen“ es für das Feld „Datum“ an – es ändert nur das Feld."""
    h = '    <div class="rectRounded" id="receiptReading">\n        <h2>Gelesen</h2>\n'
    if payload is None:
        h += f'        <p>{"Noch nicht gelesen." if info else "Ohne Datei gibt es nichts zu lesen."}</p>\n'
    else:
        parts = [payload['statusLabel'], payload['sourceLabel'], payload['readAt']]
        if payload['outdated']:
            parts.append('mit älteren Regeln gelesen')
        h += f'        <p>{_esc(" · ".join(part for part in parts if part))}</p>\n'
        if payload['fields']:
            h += '        <table class="form-table">\n'
            for field in payload['fields']:
                origin = f'„{field["quote"]}“' if field.get('quote') else field.get('ref')
                small = f'<span class="readingQuote muted">{_esc(origin)}</span>' if origin else ''
                h += f'            <tr><td>{_esc(field["label"])}</td><td>{_esc(field["value"])}{small}</td></tr>\n'
            h += '        </table>\n'
        for check in payload['checks']:
            css = ' class="warnColor"' if check in MISMATCH_CHECKS else ''
            h += f'        <p{css}>{_esc(check)}</p>\n'
        for note in payload['notes']:
            h += f'        <p class="warnColor">{_esc(note)}</p>\n'
        h += f'        <p class="hint">{_esc(READING_HINT)}</p>\n'
    controls = ''
    if info and read_allowed:
        label = 'Lesen' if payload is None else 'Neu lesen'
        controls += (f'<button type="button" class="coloredButton btn-sm bg-blue" data-id="{_esc(receipt[0])}" '
                     f'onclick="receiptRead(this)">{label}</button> ')
    day = payload['docDate'] if payload else None
    if day and day != str(receipt[2] or ''):
        german = datetime.date.fromisoformat(day).strftime('%d.%m.%Y')
        controls += (f'<button type="button" class="coloredButton btn-sm bg-green" data-date="{_esc(day)}" '
                     f'onclick="receiptTakeDate(this)">Gelesenes Datum übernehmen ({german})</button> '
                     '<span id="receiptDateHint" class="warnColor"></span>')
    if controls:
        h += f'        <p>{controls}</p>\n'
    return h + '    </div>\n'


def _suggestions_area(db, receipt_id, reading, payload):
    """Der Bereich „Vorschläge“ auf der Seite eines Belegs und seine Daten – ``(Markup, Daten)``. ``reading``: die gespeicherte Lesung
    (``Database.get_document_reading``), ``payload``: ihre Kurzform (``receipt_reader.reading_payload``).

    Ohne Lesung mit Status ``ok`` gibt es den Bereich gar nicht: ``('', None)``. Sonst steht im Markup die Überschrift, der Platz für die
    Liste (``#receiptSuggestionList``, das Skript zeichnet sie) und der feste Satz ``SUGGESTIONS_HINT``; die Daten sind ``{'list': die
    Vorschläge in der Form der Route ``/receipts/suggestions`` (``receipt_links.suggestions_payload``), 'empty': der Satz für „keine
    Vorschläge“}`` – ``suggestions_empty_text``: ``LINKED_TEXT``, wenn der Beleg schon an einer Buchung hängt (dann gibt es keine
    Vorschläge), ``NO_AMOUNT_TEXT``, wenn die Lesung keinen Brutto nennt (der Kasten „Gelesen“ zeigt dann keinen), sonst
    ``NO_SUGGESTIONS_TEXT``. Es wird nur vorgeschlagen; verknüpft wird erst auf Klick (``receiptAttach``)."""
    if payload is None or payload['status'] != 'ok':
        return '', None
    linked = False
    try:
        linked = db.receipt_is_linked(receipt_id)
        found = receipt_links.suggestions_payload(db.suggest_bookings_for_receipt(receipt_id))
    except Exception:                               # die Seite des Belegs hängt nicht an den Vorschlägen
        traceback.print_exc()                       # der volle Fehler nur ins Server-Log
        found = []
    data = {'list': found, 'empty': suggestions_empty_text(linked, reading)}
    area = ('<div id="receiptSuggestions">\n'
            '            <h3>Vorschläge</h3>\n'
            '            <div id="receiptSuggestionList"></div>\n'
            f'            <p class="hint">{_esc(SUGGESTIONS_HINT)}</p>\n'
            '        </div>')
    return area, data


def PageReceiptEdit(db: Database, receipt_id, uploaded=None, period=None):
    """Generate receipt edit page. ``receipt_id``: die ID des Belegs (die Belegnummer ist nicht eindeutig); eine unbekannte ID
    zeigt „Beleg nicht gefunden.“

    ``uploaded``: ``UPLOADED_READ`` oder ``UPLOADED_UPLOAD_DAY``, wenn die Belege-Seite diesen Beleg nach dem Upload einer einzelnen
    Datei geöffnet hat – dann steht über dem Formular ein Absatz mit festen Sätzen (``UPLOADED_TEXTS``, ``UPLOADED_YEAR_TEXT``; im
    zweiten Fall in Warnfarbe), sonst (``None``, jeder andere Wert) nichts.

    ``period``: der Zeitraum ``(von, bis)``, den die Belegliste gerade zeigt (``_period_fields``).

    Unter dem Formular steht der Kasten „Gelesen“ (die Lesung der Datei, ``_reading_box``), danach die verknüpften Buchungen, bei einer
    gelesenen Datei die Vorschläge (``_suggestions_area``) und eine Suche nach Buchungen zum Zuordnen (``receipt_links``): Die Daten
    kommen als JSON in den Skriptblock, das Skript baut die Tabellen nur über ``textContent``/``createElement``."""
    receipt = db.get_receipt_by_id(receipt_id)
    if not receipt:
        return "Beleg nicht gefunden."

    # Documents: ID(0), Number(1), Date(2), Filename(3), Path(4), Info(5)
    s = Header1('receipts')
    s+= Header2()
    s+= Header3()
    s+= "<h1>Beleg bearbeiten</h1>"
    if uploaded in UPLOADED_TEXTS:
        css = ' class="warnColor"' if uploaded == UPLOADED_UPLOAD_DAY else ''
        s += f'<p{css}>{_esc(UPLOADED_TEXTS[uploaded])} {_esc(UPLOADED_YEAR_TEXT)}</p>'
    info = receipt_files.file_info(receipt[4])
    id_url = quote(str(receipt[0]), safe='')
    # Ansehen und Herunterladen nur bei einer gültigen Datei (wie in der Liste); der Pfad steht nie auf der Seite
    file_links = f'<tr><td></td><td>{_file_cell(info, id_url)}</td></tr>' if info else ''
    # Jeder Wert stammt aus der Datenbank: in HTML maskiert, in den Adressen des onclick
    # prozentkodiert (ein nur HTML-maskiertes Hochkomma löst der Browser dort wieder auf).
    s+= f'''
        <form method="POST" action="/update_receipt" data-once>
            <input type="hidden" name="id" value="{_esc(receipt[0])}">
            {masks.state_field(receipt_state(receipt))}{_period_fields(period)}
            <table class="form-table">
                <tr><td>Nummer:</td><td><input type="text" name="number" value="{_esc(receipt[1])}"></td></tr>
                <tr><td>Datum:</td><td><input type="date" name="date" id="receiptDate" value="{_esc(receipt[2])}"></td></tr>
                <tr><td>Dateiname:</td><td><input type="text" name="filename" value="{_esc(receipt[3])}"></td></tr>
                <tr><td>Datei:</td><td>{_esc(_file_text(info))}</td></tr>
                {file_links}
                <tr><td>Info:</td><td><input type="text" name="info" value="{_esc(receipt[5])}"></td></tr>
                <tr><td></td><td><input type="submit" value="Beleg aktualisieren"></td></tr>
            </table>
        </form>
    '''

    # Die Lesung der Datei (nur serverseitig gerendert; „Lesen“ nur mit Datei und außerhalb des Demo-Modus)
    reading = db.get_document_reading(receipt[0])
    payload = receipt_reader.reading_payload(reading)
    s+= _reading_box(receipt, info, payload, not demo.is_active())

    # Die Vorschläge nur zu einer Datei, die sich lesen ließ (Lesung ``ok``): sonst gibt es den Bereich gar nicht
    suggestions_area, suggestions = _suggestions_area(db, receipt[0], reading, payload)

    # Verknüpfte Buchungen, Vorschläge und die Suche nach weiteren (``static/js/links.js`` und ``receipt.js``)
    s+= f'''
        <h2>Verknüpfte Buchungen</h2>
        <div id="receiptLinks"></div>
        {suggestions_area}
        <h3>Buchung suchen</h3>
        <div class="rowWithObjects">
            <input type="search" id="receiptBookingQuery" maxlength="{receipt_links.SEARCH_MAX_LENGTH}" placeholder="Empfänger, Text, Beleg-Nr., Betrag oder Datum"
                   onkeydown="if (event.key === 'Enter') {{ event.preventDefault(); receiptBookingSearch(); }}">
            <button type="button" class="coloredButton btn-sm bg-blue" onclick="receiptBookingSearch()">Buchung suchen</button>
        </div>
        <div id="receiptBookingResults"></div>
    '''
    s+= script('links') + script('receipt', id=int(receipt[0]), linked=receipt_links.linked_bookings(db, receipt[0]), suggest=suggestions)

    s+= Footer()
    return s
