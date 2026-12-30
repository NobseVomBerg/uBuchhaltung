# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Fahrten-Seite (Zeiten/Fahrten – Fahrtenbuch).

Layout analog pages_worktime.py: grid2Cols – links Fahrtenliste, rechts Formular.
Personen-Filter (Fahrer) im Header2 neben dem Unter-Tab-Submenü, Zeitraum-Filter
im Header3. Startpunkt leer ⇒ eigene Adresse; km werden bei bekannter Strecke
vorausgefüllt.
"""
import datetime
import html as _html
from urllib.parse import quote
from db import Database
from db.core import row_state
from . import masks
from .pages import THIS, Header1, Header2, Header3, Footer, message, on, script
from .period import period_filter_widget
from .pages_worktime import _persons, page_query, person_and_period, person_select, saved_note, zeiten_submenu

# Spaltenindizes Trips-Row (``db.trips.TRIP_COLUMNS``)
#   0 ID, 1 DriverID, 2 StartDate, 3 StartTime, 4 EndDate, 5 EndTime,
#   6 StartPoint, 7 Destination, 8 Vehicle, 9 Reason, 10 DistanceKm,
#   11 StartKm, 12 EndKm, 13 DocumentID, 14 CreatedAt


def _own_address(db: Database):
    """Eigene Adresse (Firmensitz) als einzeiliger String für den Startpunkt-Default."""
    r = db.get_own_contact()
    if not r:
        return ''
    parts = [r[5], f"{r[6] or ''} {r[7] or ''}".strip()]   # Straße, PLZ Ort
    return ", ".join(p for p in parts if p and p.strip())


#: Hinweis im Kasten der Lückenprüfung – steht immer da, auch ohne Prüfung und ohne Fahrzeuge
_CHECK_HINT = (
    'Lückenlos muss ein Fahrtenbuch nur sein, wenn die private Nutzung nach der Fahrtenbuchmethode ermittelt wird '
    '– dann für das ganze Jahr (bzw. ab der Anschaffung oder bis zum Verkauf des Fahrzeugs). Für die pauschale '
    'Versteuerung (1 %-Regelung, bei Elektrofahrzeugen 0,25 %), die Abrechnung nach Kilometerpauschale, anderweitig '
    'abgerechnete Fahrten oder als Gedächtnisstütze genügen einzelne Fahrten. Die Prüfung hier ist ein Hilfsmittel, '
    'keine Steuerberatung.')


def _count(n, singular, plural):
    return f'{n} {singular if n == 1 else plural}'


#: Ohne wählbare Person (frische Installation) steht dieser Satz über dem Formular
NO_DRIVER = 'Es gibt noch keine Person als Fahrer. Bitte unter Stammdaten anlegen.'


def PageTrips(db: Database, person_id=None, date_from=None, date_to=None,
              edit_id=None, error_msg=None, check_vehicle=None, check_year=None, saved=None):
    """Fahrten-Seite rendern. ``check_vehicle`` und ``check_year`` (beide nötig) lassen das Fahrtenbuch dieses
    Fahrzeugs in diesem Jahr auf Lücken prüfen; die Seite zeigt das Ergebnis im Kasten unter der Fahrtenliste.
    ``saved``: der Tag einer eben gespeicherten Fahrt, die nicht in der Liste steht (``saved_note``)."""
    persons = _persons(db, db.fetch_trip_drivers())

    person_id, date_from, date_to = person_and_period(persons, person_id, date_from, date_to)
    today = datetime.date.today()
    own_address = _own_address(db)

    here = page_query(person_id, date_from, date_to)

    # ── Kopfbereiche ─────────────────────────────────────────────────────────
    s = Header1('worktime')

    # Header2: Unter-Tab-Submenü + Fahrer-Auswahl
    select = person_select('🚗 Fahrer:', '/trips', persons, person_id, date_from, date_to)
    s += Header2(zeiten_submenu('trips') + ' &nbsp; ' + select)

    # Header3: Zeitraum-Filter
    s += Header3(period_filter_widget(date_from, date_to, '/trips',
                                      extra_params={'person': person_id}))

    # ── Daten für die Tabelle aufbereiten ────────────────────────────────────
    entries = list(db.fetch_trips(person_id, date_from, date_to)) if person_id else []
    total_km = 0

    def fmt_date(value):
        try:
            return datetime.date.fromisoformat(str(value)).strftime('%d.%m.%Y')
        except (ValueError, TypeError):
            return value or ''

    # Jeder Wert der Zeile wird beim Einsetzen maskiert, auch Daten, Uhrzeiten und Zahlen: Die Spalten nehmen in SQLite jeden Wert
    attr = lambda value: _html.escape('' if value is None else str(value), quote=True)

    def entry_row(e):
        nonlocal total_km
        km = e[10]
        if km:
            total_km += km
        start_point = _html.escape(e[6] or own_address or '–')
        dest = _html.escape(e[7] or '')
        when = attr(fmt_date(e[2]))
        if e[3]:
            when += f' {attr(e[3])}'
        data = (f'data-id="{e[0]}" data-startdate="{attr(e[2])}" data-starttime="{attr(e[3])}" '
                f'data-enddate="{attr(e[4])}" data-endtime="{attr(e[5])}" '
                f'data-startpoint="{_html.escape(e[6] or "")}" '
                f'data-destination="{_html.escape(e[7] or "")}" '
                f'data-vehicle="{_html.escape(e[8] or "")}" '
                f'data-reason="{_html.escape(e[9] or "")}" '
                f'data-km="{attr(km)}" '
                f'data-startkm="{attr(e[11])}" '
                f'data-endkm="{attr(e[12])}" '
                f'data-document="{attr(e[13])}" data-state="{row_state([e])}"')
        return (
            f'<tr {data}>'
            f'<td>{when}</td>'
            f'<td>{start_point} → {dest}</td>'
            f'<td>{_html.escape(e[8] or "")}</td>'
            f'<td>{_html.escape(e[9] or "")}</td>'
            f'<td style="text-align:right;">{attr(km)}</td>'
            f'<td>'
            f'<a href="#" class="action-icon" title="Bearbeiten" '
            f'{on("click", "trEditFromRow", THIS)}>&#9998;</a> '
            f'<a href="#" class="action-icon delete-icon" title="Löschen" '
            f'{on("click", "appConfirmPost", f"/trips/delete{here}&id={e[0]}", "Fahrt wirklich löschen?")}>'
            f'&#128465;</a>'
            f'</td></tr>'
        )

    rows_html = ''.join(entry_row(e) for e in entries)
    if not rows_html:
        rows_html = ('<tr><td colspan="6" class="muted" style="text-align:center;">'
                     'Keine Fahrten im Zeitraum.</td></tr>')

    sum_row = (f'<tr class="wt-sum"><td colspan="4" style="text-align:right;">'
               f'Summe ({len(entries)} Fahrten):</td>'
               f'<td style="text-align:right;">{total_km}</td><td></td></tr>')

    # ── Zwei-Spalten-Layout ──────────────────────────────────────────────────
    s += '<div class="grid2Cols gridMain">'

    s += '<div class="gridLeftCol"><table>'
    s += ('<tr><th>Datum</th><th>Strecke</th><th>Fahrzeug</th><th>Grund</th>'
          '<th>km</th><th>Aktionen</th></tr>')
    s += rows_html
    s += sum_row
    s += '</table>'
    s += _logbook_check_box(db, person_id, date_from, date_to, today, fmt_date, check_vehicle, check_year)
    s += '</div>'

    s += _trips_form(db, person_id, date_from, date_to, own_address)

    s += '</div><!-- Ende grid2Cols -->'

    # ── Client-Daten + JS ────────────────────────────────────────────────────
    last = db.get_last_trip(person_id) if person_id else None
    template = {'vehicle': (last[8] if last else '') or ''}
    trips_data = {
        'ownAddress': own_address,
        'knownRoutes': db.get_known_routes(person_id) if person_id else {},
        'template': template,
        'today': today.isoformat(),
    }
    preload = None
    if edit_id:
        e = db.get_trip_by_id(edit_id)
        if e and e[1] == person_id:
            preload = {
                'id': e[0], 'startdate': str(e[2]), 'starttime': e[3] or '',
                'enddate': e[4] or '', 'endtime': e[5] or '',
                'startpoint': e[6] or '', 'destination': e[7] or '',
                'vehicle': e[8] or '', 'reason': e[9] or '',
                'km': e[10] if e[10] is not None else '',
                'startkm': e[11] if e[11] is not None else '',
                'endkm': e[12] if e[12] is not None else '',
                'document': e[13] if e[13] is not None else '', 'state': row_state([e]),
            }
    s += script('entry_mask') + script('trips', **trips_data, preload=preload)

    if error_msg:
        s += message(error_msg)
    else:
        s += message(saved_note(saved, date_from, date_to), 'info', stay=True)

    s += Footer()
    return s


def _logbook_check_box(db, person_id, date_from, date_to, today, fmt_date, check_vehicle, check_year):
    """Kasten „Fahrtenbuch auf Lücken prüfen“ (linke Spalte, unter der Fahrtenliste): der feste Hinweis, ein
    GET-Formular (Fahrzeug, Jahr) und – nur nach einer Anfrage – das Ergebnis. Rein lesend."""
    esc = lambda value: _html.escape(str(value), quote=True)
    vehicles = db.get_all_vehicles()
    s = '<div class="rectRounded">'
    s += '<h2>Fahrtenbuch auf Lücken prüfen</h2>'
    s += f'<p class="hint">{esc(_CHECK_HINT)}</p>'

    asked = bool(check_vehicle and check_year)
    if vehicles:
        wanted = str(check_vehicle or '').strip().casefold()
        options = ''
        for vehicle in vehicles:
            selected = ' selected' if asked and vehicle.casefold() == wanted else ''
            options += f'<option value="{esc(vehicle)}"{selected}>{esc(vehicle)}</option>'
        # Vorbelegt mit dem Jahr der Anfrage, sonst dem Jahr des Zeitraums (nur ein Jahr aus vier ASCII-Ziffern)
        year_text = str(date_to or '')[:4]
        year = today.year
        if asked:
            year = check_year
        elif len(year_text) == 4 and year_text.isascii() and year_text.isdigit():
            year = int(year_text)
        year = min(max(int(year), 1900), 2999)
        person = '' if person_id is None else person_id
        # person, from und to halten Fahrer und Zeitraum, wenn die Seite nach dem Prüfen neu geladen wird
        s += ('<form method="GET" action="/trips" class="rowWithObjects">'
              f'<input type="hidden" name="person" value="{esc(person)}">'
              f'<input type="hidden" name="from" value="{esc(date_from)}">'
              f'<input type="hidden" name="to" value="{esc(date_to)}">'
              f'<label>Fahrzeug: <select name="check_vehicle">{options}</select></label>'
              f'<label>Jahr: <input type="number" name="check_year" min="1900" max="2999" step="1" '
              f'value="{year}"></label>'
              '<input type="submit" value="Prüfen" class="coloredButton btn-sm bg-blue">'
              '</form>')

    if asked:
        check = db.trip_logbook_check(check_vehicle, check_year)
        s += _logbook_check_result(check, check_vehicle, check_year, date_from, date_to, fmt_date)
    s += '</div>'
    return s


def _logbook_check_result(check, vehicle, year, date_from, date_to, fmt_date):
    """Ergebnis der Lückenprüfung (``Database.trip_logbook_check``) als HTML."""
    esc = lambda value: _html.escape(str(value), quote=True)
    trips, without, gaps_count = check['trips'], check['without_odometer'], check['gaps_count']
    first = '–' if check['first_start_km'] is None else f"{check['first_start_km']} km"
    last = '–' if check['last_end_km'] is None else f"{check['last_end_km']} km"
    s = f'<h3>{esc(vehicle)} im Jahr {esc(year)}</h3>'
    s += f"<p>{_count(trips, 'Fahrt', 'Fahrten')}, zusammen {check['total_km']} km.</p>"
    s += f'<p>Fahrten ohne vollständigen Tachostand: {without}</p>'
    s += f'<p>Erster Tachostand: {first}, letzter Tachostand: {last}</p>'

    if trips == 0:
        return s + '<p>Keine Fahrten mit diesem Fahrzeug im Jahr.</p>'
    if gaps_count == 0:
        if without == 0:
            return s + '<p>Keine Lücken zwischen den Tachoständen.</p>'
        return s + ('<p>Zwischen den Fahrten mit Tachostand gibt es keine Lücken – '
                    f"{_count(without, 'Fahrt hat', 'Fahrten haben')} keinen vollständigen Tachostand.</p>")

    s += ('<table><tr><th>Datum vorher</th><th>Tacho Ende</th><th>Datum danach</th><th>Tacho Start</th>'
          '<th>Differenz</th><th>Dazwischen</th><th>Aktionen</th></tr>')
    period = f"&from={quote(date_from, safe='')}&to={quote(date_to, safe='')}"
    for gap in check['gaps']:
        diff = gap['diff']
        meaning = 'fehlen' if diff > 0 else 'Überschneidung'
        between = ''
        if gap['between']:
            between = f"dazwischen {_count(gap['between'], 'Fahrt', 'Fahrten')} ohne Tachostand"
        # Adresse aus prozentkodierten Teilen: kein Zeichen, das ein Attribut beenden könnte
        edit = (f"/trips/edit?id={quote(str(gap['next_id']), safe='')}"
                f"&person={quote(str(gap['next_driver']), safe='')}{period}")
        s += (f"<tr><td>{esc(fmt_date(gap['prev_date']))}</td><td>{esc(gap['prev_end_km'])}</td>"
              f"<td>{esc(fmt_date(gap['next_date']))}</td><td>{esc(gap['next_start_km'])}</td>"
              f'<td>{diff:+d} km {meaning}</td><td>{between}</td>'
              f'<td><a href="{edit}">Bearbeiten</a></td></tr>')
    s += '</table>'
    if gaps_count > len(check['gaps']):
        s += f"<p>… und {gaps_count - len(check['gaps'])} weitere</p>"
    return s


def _trips_form(db, person_id, date_from, date_to, own_address):
    """Eingabeformular (rechte Spalte) mit Button-Leiste oben."""
    vehicles = db.get_vehicles(person_id) if person_id else []
    datalist = ''.join(f'<option value="{_html.escape(v)}">' for v in vehicles)
    ph = _html.escape(own_address) if own_address else 'eigene Adresse'

    # Beleg-Auswahl (Documents): ID, Number, Date, Filename, Path, Info
    doc_opts = '<option value="">– kein Beleg –</option>'
    for d in db.fetch_receipts():
        label = d[1] or d[3] or f'Beleg {d[0]}'      # Number, sonst Filename
        if d[2]:
            label += f' ({d[2]})'                    # Datum
        doc_opts += f'<option value="{d[0]}">{_html.escape(str(label))}</option>'

    s = '<div class="gridRightCol gridMiddle" style="order:2" id="trRightCol">'

    hint = f'<p class="hint">{NO_DRIVER}</p>' if person_id is None else ''
    s += f'''<form method="POST" action="/trips/add" id="trForm" class="grid1Col gridMiddle">
        {masks.id_field()}{masks.state_field(None)}
        <input type="hidden" name="id" id="trId" value="" autocomplete="off">
        <input type="hidden" name="person_id" value="{'' if person_id is None else person_id}">
        <input type="hidden" name="from" value="{_html.escape(date_from, quote=True)}">
        <input type="hidden" name="to" value="{_html.escape(date_to, quote=True)}">
    <div class="rectRounded">
        <h2 id="trFormTitle">Neue Fahrt</h2>
        {hint}
        <div class="rowWithObjects" id="trEditButtons" style="display:none;">
            <input type="submit" id="trSubmit" value="💾 Speichern" class="coloredButton btn-sm bg-green">
            <button type="button" id="trCopyBtn" class="coloredButton btn-sm bg-gray" {on('click', 'trCopyAsNew')} style="display:none;" title="Diese Fahrt als Vorlage für eine neue nehmen – gespeichert wird erst mit „Speichern“">📋 Als neu kopieren</button>
            <button type="button" class="coloredButton btn-sm bg-gray" {on('click', 'trCancel')}>✖ Abbrechen</button>
        </div>
    </div>

    <div class="rectRounded">
        <table class="form-table">
            <tr><td>Start-Datum:</td><td><input type="date" name="start_date" id="trStartDate" {on('change', 'trOnStartDateChange')}></td></tr>
            <tr><td>Start-Uhrzeit:</td><td><input type="time" name="start_time" id="trStartTime"></td></tr>
            <tr><td>End-Datum:</td><td><input type="date" name="end_date" id="trEndDate" {on('change', 'trOnEndDateChange')}></td></tr>
            <tr><td>End-Uhrzeit:</td><td><input type="time" name="end_time" id="trEndTime"></td></tr>
            <tr><td>Startpunkt:</td><td><input type="text" name="start_point" id="trStartPoint" maxlength="500" placeholder="{ph}" {on('change', 'trOnRouteChange')}></td></tr>
            <tr><td>Ziel:</td><td><input type="text" name="destination" id="trDestination" maxlength="500" placeholder="Zieladresse/-ort" {on('change', 'trOnRouteChange')}></td></tr>
            <tr><td>Fahrzeug:</td><td><input type="text" name="vehicle" id="trVehicle" maxlength="500" list="trVehicleList" placeholder="z.B. Kennzeichen"><datalist id="trVehicleList">{datalist}</datalist></td></tr>
            <tr><td>Grund:</td><td><input type="text" name="reason" id="trReason" maxlength="500" placeholder="Anlass der Fahrt"></td></tr>
            <tr><td>Tacho Start (km):</td><td><input type="number" name="start_km" id="trStartKm" min="0" step="1" placeholder="optional" {on('change', 'trComputeKm')}></td></tr>
            <tr><td>Tacho Ende (km):</td><td><input type="number" name="end_km" id="trEndKm" min="0" step="1" placeholder="optional" {on('change', 'trComputeKm')}></td></tr>
            <tr><td>gefahrene km:</td><td><input type="number" name="distance_km" id="trDistance" min="0" step="1" {on('change', 'trOnKmEdit')}></td></tr>
            <tr><td>Beleg:</td><td><select name="document_id" id="trDocument">{doc_opts}</select></td></tr>
        </table>
    </div>
    </form>'''
    s += '</div><!-- Ende gridRightCol -->'
    return s


