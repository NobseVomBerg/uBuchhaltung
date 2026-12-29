# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Arbeitszeiten-Seite (Zeiten/Arbeitszeiten).

Layout analog pages_receipts.py: grid2Cols – links Monatstabelle, rechts Formular.
Personen-Filter (Mitarbeiter + eigene Person), Zeitraum-Filter (Monat/Jahr), Kunden-Filter
(``customer_filter``/``entry_matches_customer``: dieselbe Regel für Seite und Stundenzettel).
"""
import calendar
import datetime
import html as _html
import re
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import quote
from db import Database
from . import masks
from .pages import Header1, Header2, Header3, Footer, script_json
from .period import parse_iso_date, period_filter_widget

# Arbeitszeit-Arten (Kind) und fachliche Labels
KINDS = [
    ('work',     'Arbeit'),
    ('vacation', 'Urlaub'),
    ('sick',     'Krank'),
    ('holiday',  'Feiertag'),
]
KIND_LABELS = dict(KINDS)

# So viele Zeichen (``len`` des Textes, ohne Leerraum am Rand) darf die Notiz eines neuen oder geänderten Eintrags haben: das
# Formular begrenzt das Feld (``maxlength``), der Server lehnt Längeres ab (``handlers._wt_note_valid``). Bestand bleibt, wie er ist.
NOTE_MAX_LENGTH = 300

# Ebenso der Pausentext und der frei eingegebene Arbeitsort („Sonstiger“; bei „eigener Ort“ und „Ort des Kunden“ kommt er aus dem Kontakt und wird nicht gemessen):
# ``len`` des Textes ohne Leerraum am Rand, das Formular begrenzt das Feld, der Server lehnt Längeres ab (``handlers._wt_refusal``).
PAUSE_TEXT_MAX_LENGTH = 300
LOCATION_MAX_LENGTH = 200

WEEKDAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So']

# Spaltenindizes WorkTimes-Row
#   0 ID, 1 PersonID, 2 Date, 3 Kind, 4 CustomerID, 5 StartTime, 6 EndTime,
#   7 PauseMinutes, 8 LocationMode, 9 LocationCity, 10 Note


def zeiten_submenu(active):
    """Gemeinsames Header2-Submenü für den Zeiten-Bereich (Arbeitszeiten / Fahrten).

    active: 'worktime' | 'trips'
    """
    def part(href, label, key):
        if key == active:
            return f'<span class="activePage">{label}</span>'
        return f'<a href="{href}">{label}</a>'
    return ' | '.join([
        part('/worktime', 'Arbeitszeiten', 'worktime'),
        part('/trips', 'Fahrten', 'trips'),
    ])


def saved_note(day, date_from, date_to, filtered=False):
    """Der Satz nach dem Speichern eines Eintrags, der nicht in der Liste der Seite steht – ohne ihn wirkte er verloren. ``None``, wenn es nichts zu sagen gibt.

    ``day`` ist der Tag des Eintrags aus der Adresse (``saved=``; die Handler setzen es nur in diesem Fall) und zählt nur als ISO-Datum. Liegt er außerhalb des
    angezeigten Zeitraums, nennt der Satz das; sonst kann es nur an der Auswahl „Kunde“ liegen (``filtered``)."""
    if parse_iso_date(day) is None:
        return None
    if not date_from <= day <= date_to:
        reason = 'Der Tag liegt außerhalb des angezeigten Zeitraums.'
    elif filtered:
        reason = 'Der Eintrag passt nicht zur Auswahl „Kunde“ und fehlt darum in der Liste.'
    else:
        return None
    return f'Gespeichert für den {day[8:]}.{day[5:7]}.{day[:4]}. {reason}'


def note_script(text):
    """Das Skript, das ``text`` nach dem Laden am Seitenrand zeigt, bis der Nutzer die Seite verlässt oder ihn anklickt; ohne Text nichts."""
    if not text:
        return ''
    return ('<script>document.addEventListener("DOMContentLoaded",function(){'
            'appMsg(' + script_json(text) + ',"info",true);});</script>')


DAY_MINUTES = 24 * 60

# [0-9] statt \d: int() und \d ließen auch Ziffern anderer Schriften („٠٨:٠٠“) als Uhrzeit durch
_CLOCK_TIME = re.compile(r'([0-9]{1,2}):([0-9]{2})')


def clock_minutes(value):
    """'HH:MM' (auch 'H:MM') → Minuten seit Mitternacht; ``None``, wenn es keine Uhrzeit ist
    (Stunde 0–23, Minute 0–59, nur ASCII-Ziffern, kein Leerraum)."""
    if not isinstance(value, str):
        return None
    found = _CLOCK_TIME.fullmatch(value)
    if found is None:
        return None
    hours, minutes = int(found.group(1)), int(found.group(2))
    if hours > 23 or minutes > 59:
        return None
    return hours * 60 + minutes


def crosses_midnight(start, end):
    """Beide Zeiten gültig und das Ende vor dem Beginn: Der Eintrag endet am Folgetag."""
    start_min, end_min = clock_minutes(start), clock_minutes(end)
    return start_min is not None and end_min is not None and end_min < start_min


def compute_minutes(start, end, pause_min):
    """Arbeitsminuten = Dauer − Pause, nie unter 0.

    Liegt das Ende vor dem Beginn, endet der Eintrag am Folgetag (+ 24 h); Ende = Beginn sind
    0 Minuten, kein 24-Stunden-Tag. Leere, fehlende oder ungültige Zeiten ergeben 0; eine
    negative oder nicht lesbare Pause zählt als 0."""
    start_min, end_min = clock_minutes(start), clock_minutes(end)
    if start_min is None or end_min is None:
        return 0
    if end_min < start_min:
        end_min += DAY_MINUTES
    try:
        pause = int(pause_min or 0)
    except (TypeError, ValueError, OverflowError):
        pause = 0
    return max(0, end_min - start_min - max(pause, 0))


def compute_hours(start, end, pause_min):
    """Stunden einer Zeile für die Anzeige. Summen entstehen aus ``compute_minutes``, nie aus
    diesen gerundeten Werten (3 × 20 min sind 1,00 h, nicht 0,99 h)."""
    return round(compute_minutes(start, end, pause_min) / 60, 2)


def workdays_label(count):
    """'1 Arbeitstag' bzw. 'n Arbeitstage' für die Summenzeile von Seite und Stundenzettel."""
    return f'{count} Arbeitstag' if count == 1 else f'{count} Arbeitstage'


def format_hours(minutes):
    """Minuten als Stunden mit zwei Nachkommastellen, kaufmännisch gerundet aus der ganzen
    Zahl, deutsch mit Komma ('1,00')."""
    hours = (Decimal(minutes) / 60).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return f'{hours:.2f}'.replace('.', ',')


CUSTOMER_ALL = ''          # kein Filter: jeder Eintrag
CUSTOMER_NONE = 'none'     # nur Einträge ohne Kunde

# Nur ASCII-Ziffern und keine führende Null: ``\d`` träfe in Python auch Ziffern anderer Schriften
_CUSTOMER_ID = re.compile(r'[1-9][0-9]{0,18}')


def customer_filter(value):
    """Kundenfilter aus Adresse oder Formular streng lesen: ``''`` (alle), ``'none'`` (ohne Kunde) oder die ID eines Kunden als
    ``int`` (positive Ganzzahl aus ASCII-Ziffern, in 64 Bit). Alles andere – auch ein Wert, der keine Zeichenkette ist – ergibt
    ``None`` = ungültig. Die Seite liest das als „nicht angegeben“; der Stundenzettel lehnt es ab, denn ein Zettel für alle darf
    nie entstehen, weil ein Kundenwert unlesbar war."""
    if not isinstance(value, str):
        return None
    # ohne ``strip``: Leerraum ist kein leerer Wert – ``customer=%20`` gälte sonst als „alle“
    if value in (CUSTOMER_ALL, CUSTOMER_NONE):
        return value
    if _CUSTOMER_ID.fullmatch(value) is None:
        return None
    number = int(value)
    return number if number <= 2 ** 63 - 1 else None


def entry_matches_customer(entry, selected):
    """Gehört ``entry`` (Zeile aus ``fetch_worktimes``) zum Filter ``selected`` (Ergebnis von ``customer_filter``)? Die EINE Regel
    für die Liste der Seite und den Stundenzettel.

    ``''``: jeder Eintrag. ``'none'``: die Einträge ohne Kunde. Eine Kunden-ID: die Einträge dieses Kunden und die Einträge einer
    anderen Art als „Arbeit“ (Urlaub, Krank, Feiertag …) ohne Kunden – die stehen auf jedem Kundenzettel. Arbeitseinträge anderer
    Kunden und Arbeitseinträge ohne Kunde gehören nie dazu. Kein Kunde heißt ``None``, ``''`` oder ``0`` in Spalte 4."""
    if selected == CUSTOMER_ALL:
        return True
    customer = entry[4] or None
    if selected == CUSTOMER_NONE:
        return customer is None
    if customer is None:
        # nur die Abwesenheiten des Formulars (Urlaub, Krank, Feiertag …): Eine unbekannte Art – nur über die SQL-Konsole
        # oder aus Altbestand – steht auf keinem Kundenzettel, nur unter „Alle“ und „ohne Kunde“
        kind = entry[3] or 'work'
        return kind != 'work' and kind in KIND_LABELS
    return customer == selected


def customer_query(selected):
    """``&customer=…`` für eine Adresse (prozentkodiert), wenn ein Filter gesetzt ist (``selected`` wie von ``customer_filter``
    geliefert), sonst nichts."""
    return '' if selected == CUSTOMER_ALL else f"&customer={quote(str(selected), safe='')}"


# Externe Kontaktrollen – Personen mit (nur) solchen Rollen sind keine internen
# Personen und tauchen nicht im Arbeitszeiten-Filter auf.
_EXTERNAL_TYPE_KEYS = {
    'customer', 'supplier', 'prospect', 'partner',
    'service_provider', 'bank', 'insurance', 'authority', 'freelancer',
}


def _persons(db: Database, with_entries=()):
    """Auswählbare Personen für die Arbeitszeiterfassung (dedupliziert, nach Name):

    - der eigene Kontakt ('own'),
    - alle Mitarbeiter (Typ 'employee'),
    - sonstige *interne* natürliche Personen (entity_type='person' ohne externe Rolle
      wie Kunde/Lieferant) – damit ist auch die eigene Person als Kontakt wählbar.

    ``with_entries``: die IDs der Kontakte, die auf der Seite Einträge haben. Wer davon keine solche Person (mehr) ist – etwa ein früherer Mitarbeiter –, steht
    hinter den anderen: Seine Einträge bleiben erreichbar, die erste Wahl der Seite ist er nur, wenn es sonst niemanden gibt.
    """
    seen = {}
    for r in db.fetch_contacts(contact_type='own'):
        seen[r[0]] = r
    for r in db.fetch_contacts(contact_type='employee'):
        seen[r[0]] = r
    for r in db.fetch_contacts(entity_type='person'):
        type_keys = {t for t in (r[27] or '').split(',') if t}
        if not (type_keys & _EXTERNAL_TYPE_KEYS):   # rein interne Person
            seen[r[0]] = r
    former = [row for row in (db.get_contact_by_id(contact_id) for contact_id in set(with_entries) - set(seen)) if row is not None]
    return [row for rows in (seen.values(), former) for row in sorted(rows, key=lambda r: ((r[3] or '').lower(), r[0]))]


def _form_customers(db: Database, person_id, selected):
    """Die Kunden der Auswahl im Formular: alle Kontakte vom Typ „Kunde“, dahinter die, die keiner (mehr) sind, aber an einem Eintrag der Person stehen oder in der
    Kopfzeile gewählt sind (``selected``). Fehlte so einer, verlöre ein Eintrag seinen Kunden, sobald jemand etwas anderes an ihm ändert."""
    customers = list(db.fetch_contacts(contact_type='customer'))
    others = db.fetch_worktime_customers(person_id) if person_id else set()
    if isinstance(selected, int):
        others.add(selected)
    former = [row for row in (db.get_contact_by_id(contact_id) for contact_id in others - {row[0] for row in customers}) if row is not None]
    return customers + sorted(former, key=lambda r: ((r[3] or '').lower(), r[0]))


def _hhmm(value):
    return str(value or '')


def _customer_filter_select(db: Database, customers, entries, selected, person_id, date_from, date_to):
    """Auswahl „Kunde“ in der Kopfzeile: „Alle“, dann alphabetisch die Kunden, die im Zeitraum an einem der ``entries`` (alle
    Einträge der Person, ungefiltert) stehen, dazu der gewählte – auch ohne Eintrag im Zeitraum –, zuletzt „ohne Kunde“. Ein
    gewählter Kunde, den es nicht gibt, bleibt gewählt („Kunde n (unbekannt)“): Der Filter fällt nie still auf „Alle“ zurück."""
    names = {c[0]: (c[3] or f'ID {c[0]}') for c in customers}
    ids = {e[4] for e in entries if e[4]}
    if isinstance(selected, int):
        ids.add(selected)
    options = []
    for cid in ids:
        if cid in names:
            name = names[cid]
        else:                                   # kein Kunde (mehr), aber ein Kontakt – oder gar nicht vorhanden
            row = db.get_contact_by_id(cid)
            if row is not None:
                name = row[3] or f'ID {cid}'
            else:
                name = f'Kunde {cid} (unbekannt)' if cid == selected else f'ID {cid}'
        options.append((cid, name))
    options.sort(key=lambda option: (option[1].casefold(), str(option[0])))
    options = [(CUSTOMER_ALL, 'Alle')] + options + [(CUSTOMER_NONE, 'ohne Kunde')]
    html_options = ''.join(
        f'<option value="{_html.escape(str(value), quote=True)}"{" selected" if value == selected else ""}>'
        f'{_html.escape(name)}</option>' for value, name in options)
    # Zeitraum prozentkodiert wie bei der Personenauswahl; der gewählte Wert kommt aus dem Feld selbst
    return ('<label>Kunde:</label> '
            f"<select id=\"wtCustomerFilter\" data-shown onchange=\"window.location.href='/worktime?person={person_id}"
            f"&from={quote(date_from, safe='')}&to={quote(date_to, safe='')}"
            f"&customer=' + encodeURIComponent(this.value)\">{html_options}</select>")


#: Ohne wählbare Person (frische Installation) steht dieser Satz über dem Formular
NO_PERSON = 'Es gibt noch keine Person für die Arbeitszeit. Bitte unter Stammdaten anlegen.'


def person_and_period(persons, person_id, date_from, date_to):
    """Wen und was eine Seite unter „Zeiten“ zeigt: ``(Person, von, bis)`` – eine gültige ID, sonst die erste Person; ohne Zeitraum der laufende Monat."""
    person_ids = [p[0] for p in persons]
    if person_id not in person_ids:
        person_id = person_ids[0] if person_ids else None
    if not date_from or not date_to:
        today = datetime.date.today()
        date_from = f'{today.year}-{today.month:02d}-01'
        date_to = f'{today.year}-{today.month:02d}-{calendar.monthrange(today.year, today.month)[1]:02d}'
    return person_id, date_from, date_to


def page_query(person_id, date_from, date_to):
    """Person und Zeitraum einer Seite unter „Zeiten“ für die Adresse. Der Zeitraum kommt aus Adresse oder Cookie: In Adressen (auch innerhalb von
    JavaScript-Zeichenketten) steht er prozentkodiert, in HTML-Attributen maskiert."""
    return f'?person={person_id}&from={quote(date_from, safe="")}&to={quote(date_to, safe="")}'


def person_select(label, path, persons, person_id, date_from, date_to):
    """Die Auswahl der Person in der zweiten Menüzeile; ein Wechsel lädt die Seite ``path`` mit demselben Zeitraum."""
    options = ''.join(f'<option value="{p[0]}" {"selected" if p[0] == person_id else ""}>{_html.escape(p[3] or f"ID {p[0]}")}</option>' for p in persons)
    return (f'<label>{label}</label> '
            f"<select data-shown onchange=\"window.location.href='{path}?person=' + this.value "
            f"+ '&from={quote(date_from, safe='')}&to={quote(date_to, safe='')}'\">{options}</select>")


def PageWorkTimes(db: Database, person_id=None, date_from=None, date_to=None,
                  edit_id=None, error_msg=None, customer=CUSTOMER_ALL, saved=None):
    """Arbeitszeiten-Seite rendern.

    ``customer`` ist der schon gelesene Kundenfilter (``customer_filter``: ``''``, ``'none'`` oder eine Kunden-ID); für einen
    ungültigen Wert übergibt der Aufrufer ``''``. Der Filter wirkt auf Liste und Summe, nicht auf die leeren Tage der
    Monatsansicht. ``saved``: der Tag eines eben gespeicherten Eintrags, der nicht in der Liste steht (``saved_note``)."""
    persons = _persons(db, db.fetch_worktime_persons())

    person_id, date_from, date_to = person_and_period(persons, person_id, date_from, date_to)
    d_from = datetime.date.fromisoformat(date_from)
    d_to = datetime.date.fromisoformat(date_to)
    single_month = (d_from.year == d_to.year and d_from.month == d_to.month)

    customers = _form_customers(db, person_id, customer)
    own = db.get_own_contact()
    own_city = (own[7] if own else '') or ''
    customer_city = {str(c[0]): (c[7] or '') for c in customers}
    customer_names = {c[0]: c[3] for c in customers}

    # Kundenfilter: Liste und Summe zeigen nur die passenden Einträge; die Auswahl in der Kopfzeile nennt die Kunden aller
    # Einträge des Zeitraums (``all_entries``). ``filter_text`` ist der Filter für Formular und Adressen ('' = keiner).
    all_entries = list(db.fetch_worktimes(person_id, date_from, date_to)) if person_id else []
    entries = [e for e in all_entries if entry_matches_customer(e, customer)]
    filter_text = '' if customer == CUSTOMER_ALL else str(customer)

    here = page_query(person_id, date_from, date_to) + customer_query(customer)

    # ── Kopfbereiche ─────────────────────────────────────────────────────────
    s = Header1('worktime')

    # Header2: Personen-Filter (setzt den Kundenfilter zurück) und Kunden-Filter
    select = person_select('👤 Person:', '/worktime', persons, person_id, date_from, date_to)
    customer_select = _customer_filter_select(db, customers, all_entries, customer, person_id, date_from, date_to)
    s += Header2(zeiten_submenu('worktime') + ' &nbsp; ' + select + ' &nbsp; ' + customer_select)

    # Header3: zentraler Zeitraum-Filter (Von/Bis + Jahr + Monat inkl. Monats-
    # Toggle). Person und – wenn gesetzt – Kundenfilter werden als Zusatzparameter mitgeführt.
    s += Header3(period_filter_widget(date_from, date_to, '/worktime',
                                      extra_params={'person': person_id, 'customer': filter_text}))

    # ── Daten für die Tabelle aufbereiten ────────────────────────────────────
    by_date = {}
    for e in entries:
        by_date.setdefault(str(e[2]), []).append(e)

    total_minutes = 0
    workdays = set()          # Kalendertage mit mindestens einem Arbeitseintrag über 0 Minuten

    def date_label(d: datetime.date):
        return f'{d.day:02d}' if single_month else d.strftime('%d.%m')

    def entry_row(d: datetime.date, e):
        nonlocal total_minutes
        weekend = d.weekday() >= 5
        wd = WEEKDAYS[d.weekday()]
        kind = e[3] or 'work'
        start = _hhmm(e[5])
        end = _hhmm(e[6])
        pause = e[7] or 0
        minutes = compute_minutes(start, end, pause) if kind == 'work' else 0
        hours = compute_hours(start, end, pause) if kind == 'work' else 0.0
        if minutes > 0:
            total_minutes += minutes
            workdays.add(d)
        start_html = _html.escape(start)
        end_html = _html.escape(end)
        end_cell = end_html + (' (+1)' if crosses_midnight(start, end) else '')
        info = '' if kind == 'work' else _html.escape(str(KIND_LABELS.get(kind, kind)))
        if kind != 'work' and e[4]:             # mit Kunden steht sie nur auf dessen Stundenzettel, ohne auf jedem
            info += f' (nur für {_html.escape(customer_names.get(e[4]) or f"ID {e[4]}")})'
        if kind == 'work' and e[9]:
            info = _html.escape(e[9])           # Arbeitsort als Info bei Arbeit
        note = _html.escape(e[10] or '')
        row_cls = ' class="wt-weekend"' if weekend else ''
        pausetext = e[11] if len(e) > 11 else ''
        pause_html = _html.escape(str(pause), quote=True)
        data = (f'data-id="{e[0]}" data-date="{_html.escape(str(e[2]), quote=True)}" data-kind="{_html.escape(str(kind), quote=True)}" '
                f'data-customer="{_html.escape(str(e[4] or ""), quote=True)}" data-start="{start_html}" data-end="{end_html}" '
                f'data-pause="{pause_html}" data-locmode="{_html.escape(str(e[8] or "customer"), quote=True)}" '
                f'data-loccity="{_html.escape(e[9] or "")}" '
                f'data-note="{_html.escape(e[10] or "")}" '
                f'data-pausetext="{_html.escape(pausetext or "")}"')
        hours_txt = f'{hours:.2f}'.replace('.', ',') if kind == 'work' else '–'
        return (
            f'<tr{row_cls} {data}>'
            f'<td>{wd}</td><td>{date_label(d)}</td>'
            f'<td>{start_html}</td><td>{end_cell}</td><td>{pause_html if start else ""}</td>'
            f'<td style="text-align:right;">{hours_txt}</td>'
            f'<td>{info}</td><td>{note}</td>'
            f'<td>'
            f'<a href="#" class="action-icon" title="Bearbeiten" '
            f'onclick="wtEditFromRow(this); return false;">&#9998;</a> '
            f'<a href="javascript:void(0);" class="action-icon delete-icon" title="Löschen" '
            f"onclick=\"appConfirmPost('/worktime/delete{here}&id={e[0]}', 'Eintrag wirklich löschen?')\">"
            f'&#128465;</a>'
            f'</td></tr>'
        )

    def empty_row(d: datetime.date):
        weekend = d.weekday() >= 5
        wd = WEEKDAYS[d.weekday()]
        row_cls = ' class="wt-weekend"' if weekend else ''
        return (
            f'<tr{row_cls}>'
            f'<td>{wd}</td><td>{date_label(d)}</td>'
            f'<td></td><td></td><td></td><td></td><td></td><td></td>'
            f'<td><a href="#" class="action-icon" title="Eintrag anlegen" '
            f"onclick=\"wtNewForDay('{d.isoformat()}'); return false;\">&#10010;</a></td>"
            f'</tr>'
        )

    # Tabellenzeilen erzeugen
    rows_html = ''
    if single_month:
        for day in range(d_from.day, d_to.day + 1):
            d = datetime.date(d_from.year, d_from.month, day)
            day_entries = by_date.get(d.isoformat(), [])
            if day_entries:
                for e in day_entries:
                    rows_html += entry_row(d, e)
            else:
                rows_html += empty_row(d)
    else:
        for e in entries:
            d = datetime.date.fromisoformat(str(e[2]))
            rows_html += entry_row(d, e)

    workday_count = len(workdays)
    total_txt = format_hours(total_minutes)
    sum_row = (f'<tr class="wt-sum"><td colspan="5" style="text-align:right;">'
               f'Summe ({workdays_label(workday_count)}):</td>'
               f'<td style="text-align:right;">{total_txt}</td>'
               f'<td colspan="3"></td></tr>')

    # ── Zwei-Spalten-Layout ──────────────────────────────────────────────────
    s += '<div class="grid2Cols gridMain">'

    # LINKS: Tabelle
    s += '<div class="gridLeftCol"><table>'
    s += ('<tr><th>Tag</th><th>Datum</th><th>Start</th><th>Ende</th><th>Pause</th>'
          '<th>Std.</th><th>Info</th><th>Notiz</th><th>Aktionen</th></tr>')
    s += rows_html
    s += sum_row
    s += '</table></div>'

    # RECHTS: Formular
    s += _worktime_form(person_id, date_from, date_to, customers, filter_text)

    s += '</div><!-- Ende grid2Cols -->'

    # ── Client-Daten + JS ────────────────────────────────────────────────────
    last = db.get_last_worktime_for_person(person_id) if person_id else None
    template = None
    if last:
        template = {
            'customer': str(last[4] or ''),
            'start': last[5] or '',
            'end': last[6] or '',
            'pause': last[7] or 0,
            'locmode': last[8] or 'customer',
            'loccity': last[9] or '',
            'pausetext': (last[11] if len(last) > 11 else '') or '',
        }
    wt_data = {
        'customerCity': customer_city,
        'ownCity': own_city,
        'template': template,
        'today': datetime.date.today().isoformat(),
        'pdfBase': (f'/worktime/pdf?person={person_id}&from={quote(date_from, safe="")}&to={quote(date_to, safe="")}'
                    f'{customer_query(customer)}'),
        # das ZIP ist immer „je Kunde“: derselbe Zeitraum, nie der Kundenfilter der Seite
        'zipBase': f'/worktime/zip?person={person_id}&from={quote(date_from, safe="")}&to={quote(date_to, safe="")}',
        # Kunde des Filters: Ein neuer Eintrag gehört dann zu ihm (wtClear); bei „ohne Kunde“ und ohne Filter leer
        'filterCustomer': str(customer) if isinstance(customer, int) else '',
        # Filter „ohne Kunde“: Die Vorlage des letzten Eintrags setzt dann keinen Kunden ein (wtApplyTemplate)
        'filterNoCustomer': customer == CUSTOMER_NONE,
    }
    s += '<script>\nconst WT_DATA = ' + script_json(wt_data) + ';\n'
    s += _WORKTIME_JS + '</script>'

    # Bei /worktime/edit: Eintrag direkt ins Formular laden
    if edit_id:
        e = db.get_worktime_by_id(edit_id)
        if e and e[1] == person_id:
            preload = {
                'id': e[0], 'date': str(e[2]), 'kind': e[3] or 'work',
                'customer': str(e[4] or ''), 'start': e[5] or '', 'end': e[6] or '',
                'pause': e[7] or 0, 'locmode': e[8] or 'customer',
                'loccity': e[9] or '', 'note': e[10] or '',
                'pausetext': (e[11] if len(e) > 11 else '') or '',
            }
            s += ('<script>document.addEventListener("DOMContentLoaded",function(){'
                  'wtLoadEntry(' + script_json(preload) + ');});</script>')

    # Fehlermeldung (z.B. Überschneidung) über die appMsg-Bar einblenden
    if error_msg:
        s += ('<script>document.addEventListener("DOMContentLoaded",function(){'
              'appMsg(' + script_json(error_msg) + ',"error");});</script>')
    else:
        s += note_script(saved_note(saved, date_from, date_to, filtered=customer != CUSTOMER_ALL))

    s += Footer()
    return s


def _worktime_form(person_id, date_from, date_to, customers, filter_text=''):
    """Eingabeformular (rechte Spalte) mit Button-Leiste oben + PDF-Export. ``filter_text`` ist der Kundenfilter der Seite
    (leer = keiner); das versteckte Feld ``customer`` bringt ihn beim Speichern mit zurück."""
    customer_opts = '<option value="">– kein Kunde –</option>'
    for c in customers:
        customer_opts += f'<option value="{c[0]}">{_html.escape(c[3] or f"ID {c[0]}")}</option>'

    kind_opts = ''.join(f'<option value="{k}">{lbl}</option>' for k, lbl in KINDS)

    # Zwei-Box-Aufbau wie /masterdata/articles: oben Titel + Buttons (eigene Box),
    # darunter das Formular (eigene Box); das <form> umspannt beide Boxen.
    s = '<div class="gridRightCol gridMiddle" style="order:2" id="wtRightCol">'

    hint = f'<p class="hint">{NO_PERSON}</p>' if person_id is None else ''
    s += f'''<form method="POST" action="/worktime/add" id="wtForm" class="grid1Col gridMiddle">
        {masks.id_field()}
        <input type="hidden" name="id" id="wtId" value="">
        <input type="hidden" name="person_id" value="{'' if person_id is None else person_id}">
        <input type="hidden" name="from" value="{_html.escape(date_from, quote=True)}">
        <input type="hidden" name="to" value="{_html.escape(date_to, quote=True)}">
        <input type="hidden" name="customer" value="{_html.escape(filter_text, quote=True)}">
    <!-- Box 1: Titel und Knöpfe -->
    <div class="rectRounded">
        <h2 id="wtFormTitle">Neuer Eintrag</h2>
        {hint}
        <div class="rowWithObjects">
            <button type="button" class="coloredButton btn-sm bg-indigo" onclick="wtOpenPdf()" title="Angezeigten Zeitraum als PDF">📄 PDF</button>
            <button type="button" class="coloredButton btn-sm bg-indigo" onclick="wtOpenZip()" title="Je Kunde ein Stundenzettel für den angezeigten Zeitraum, zusammen als ZIP">ZIP je Kunde</button>
            <label title="Die Notiz jedes Eintrags steht in der Info-Spalte des Stundenzettels"><input type="checkbox" id="wtPdfNotes" checked> Mit Notiz</label>
            <label title="Der Arbeitsort jedes Arbeitstags steht in der Info-Spalte des Stundenzettels"><input type="checkbox" id="wtPdfLocation" checked> Mit Arbeitsort</label>
            <label title="Im Monatszettel auch die Tage ohne Eintrag auflisten"><input type="checkbox" id="wtPdfEmptyDays" checked> Mit leeren Tagen</label>
        </div>
        <div class="rowWithObjects" id="wtEditButtons" style="display:none;">
            <input type="submit" id="wtSubmit" value="💾 Speichern" class="coloredButton btn-sm bg-green">
            <button type="button" id="wtCopyBtn" class="coloredButton btn-sm bg-gray" onclick="wtCopyAsNew()" style="display:none;" title="Diesen Eintrag als Vorlage für einen neuen nehmen – gespeichert wird erst mit „Speichern“">📋 Als neu kopieren</button>
            <button type="button" class="coloredButton btn-sm bg-gray" onclick="wtCancel()">✖ Abbrechen</button>
        </div>
    </div>

    <!-- Box 2: Formularfelder -->
    <div class="rectRounded">
        <table class="form-table">
            <tr><td>Datum:</td><td><input type="date" name="date" id="wtDate" onchange="wtOnDateChange()"></td></tr>
            <tr><td>Art:</td><td><select name="kind" id="wtKind" onchange="wtOnKindChosen()">{kind_opts}</select></td></tr>
            <tr><td>Kunde:</td><td><select name="customer_id" id="wtCustomer" onchange="wtOnCustomerChange()">{customer_opts}</select></td></tr>
            <tr><td>Startzeit:</td><td><input type="time" name="start_time" id="wtStart" onchange="wtUpdateHours()"></td></tr>
            <tr><td>Endzeit:</td><td><input type="time" name="end_time" id="wtEnd" onchange="wtUpdateHours()"></td></tr>
            <tr><td>Pausen:</td><td><input type="text" name="pause_text" id="wtPauseText" maxlength="{PAUSE_TEXT_MAX_LENGTH}" placeholder="z.B. 12:00-12:30" onchange="wtOnPauseText()"></td></tr>
            <tr><td>Pause (min):</td><td><input type="number" name="pause_minutes" id="wtPause" min="0" value="0" onchange="wtOnPauseMinutes()"></td></tr>
            <tr><td>Stunden:</td><td><span id="wtHoursPreview" class="muted">0,00</span> <span id="wtNextDayHint" class="muted"></span></td></tr>
            <tr><td>Arbeitsort:</td><td>
                <label><input type="radio" name="location_mode" value="own" onchange="wtOnLocModeChange()"> eigener Ort</label><br>
                <label><input type="radio" name="location_mode" value="customer" checked onchange="wtOnLocModeChange()"> Ort des Kunden</label><br>
                <label><input type="radio" name="location_mode" value="other" onchange="wtOnLocModeChange()"> Sonstiger:</label>
                <input type="text" name="location_city" id="wtLocCity" maxlength="{LOCATION_MAX_LENGTH}" placeholder="Stadt/Dorf">
            </td></tr>
            <tr><td>Notiz:</td><td><input type="text" name="note" id="wtNote" maxlength="{NOTE_MAX_LENGTH}" placeholder="Was wurde gemacht?"></td></tr>
        </table>
    </div>
    </form>'''
    s += '</div><!-- Ende gridRightCol -->'
    return s


# JS als reine Zeichenkette (keine f-String-Klammern) – WT_DATA wird davor injiziert.
_WORKTIME_JS = r'''
// Was die App selbst einsetzt, weicht dem Nutzer, nie umgekehrt: Was er im laufenden Eintrag angefasst hat (Namen der Felder), füllt die Vorlage nicht,
// und der Wechsel der Art leert es nicht.
let wtTouched = new Set();
function wtIsWork() { return document.getElementById('wtKind').value === 'work'; }
// Der geladene Eintrag behält seinen Ort, solange Auswahl und Kunde dieselben sind – auch nach einem Umzug (dieselbe Regel wie _wt_resolve_city auf dem Server)
let wtStored = null;            // {customer, mode, city} des geladenen Eintrags, bei einem neuen null
let wtFreePlace = '';           // der Ort unter „Sonstiger“ (eingetragen, gespeichert oder aus der Vorlage): Er kommt wieder, wenn die Auswahl zurückkehrt
function wtSetLocCity() {
    const mode = document.querySelector('input[name="location_mode"]:checked').value;
    const cid = document.getElementById('wtCustomer').value;
    const city = document.getElementById('wtLocCity');
    city.readOnly = mode !== 'other';
    if (mode === 'other') { if (wtFreePlace) city.value = wtFreePlace; return; }
    const kept = wtStored && wtStored.city && wtStored.mode === mode && (mode === 'own' || wtStored.customer === cid);
    city.value = kept ? wtStored.city : (mode === 'own' ? WT_DATA.ownCity : WT_DATA.customerCity[cid]) || '';
}
function wtOnLocModeChange() { wtSetLocCity(); }
function wtOnCustomerChange() {
    wtTouched.add('customer_id');
    wtOnDateChange();           // ein freier Ort der Vorlage gehört zu ihrem Kunden
    const mode = document.querySelector('input[name="location_mode"]:checked').value;
    if (mode === 'customer') wtSetLocCity();
}
function wtOnKindChange() {
    // Zeiten, Pause und Arbeitsort gehören nur zur Arbeit: Gesperrte Felder werden nicht mitgeschickt
    const work = wtIsWork();
    ['wtStart','wtEnd','wtPause','wtPauseText','wtLocCity'].forEach(id => document.getElementById(id).disabled = !work);
    document.querySelectorAll('input[name="location_mode"]').forEach(radio => { radio.disabled = !work; });
    wtUpdateHours();
    if (!work) {
        document.getElementById('wtHoursPreview').textContent = '0,00';
        document.getElementById('wtNextDayHint').textContent = '';
    }
}
// Urlaub, Krank und Feiertag ohne Kunden stehen auf jedem Stundenzettel, mit einem nur auf seinem. Wird aus Arbeit so ein Tag, fällt darum der Kunde weg, den
// der Nutzer nicht selbst gewählt hat (Vorlage, Auswahl der Kopfzeile, geladener Arbeitstag) – zurück zur Arbeit steht er wieder da.
let wtWasWork = true, wtLeftCustomer = '';
function wtOnKindChosen() {
    const customer = document.getElementById('wtCustomer');
    const chosen = wtTouched.has(customer.name);
    if (wtWasWork && !wtIsWork() && !chosen) { wtLeftCustomer = customer.value; customer.value = ''; }
    if (!wtWasWork && wtIsWork() && !chosen && !customer.value) customer.value = wtLeftCustomer;
    wtWasWork = wtIsWork();
    wtOnKindChange(); wtSetLocCity();
    wtOnDateChange();           // die Art vor dem Datum gewählt: Die Vorlage kommt erst mit der Arbeit
}
function wtClockMinutes(value) {
    // 'HH:MM' → Minuten seit Mitternacht, sonst null (wie compute_minutes auf dem Server)
    const m = /^([0-9]{1,2}):([0-9]{2})$/.exec(value);
    if (!m) return null;
    const h = parseInt(m[1], 10), min = parseInt(m[2], 10);
    return (h > 23 || min > 59) ? null : h * 60 + min;
}
function wtUpdateHours() {
    const s = wtClockMinutes(document.getElementById('wtStart').value);
    const e = wtClockMinutes(document.getElementById('wtEnd').value);
    let p = parseInt(document.getElementById('wtPause').value || '0', 10);
    if (!(p > 0)) p = 0;
    let minutes = 0;
    if (s !== null && e !== null) {
        // Ende vor Beginn: Der Eintrag endet am Folgetag; Ende = Beginn sind 0 Minuten
        minutes = Math.max(0, (e < s ? e + 1440 : e) - s - p);
    }
    document.getElementById('wtHoursPreview').textContent = (minutes / 60).toFixed(2).replace('.', ',');
    const hint = document.getElementById('wtNextDayHint');
    if (hint) hint.textContent = (s !== null && e !== null && e < s) ? '(Ende am Folgetag)' : '';
}
function wtPauseMinutesFromText(txt) {
    // Summiert alle Zeitbereiche, z.B. "12:00-12:30" oder "10-10.15, 12:00-12:30" (dieselbe Regel wie _wt_pause_minutes_from_text auf dem Server)
    let total = 0;
    const re = /(\d{1,2})(?:[:.](\d{2}))?\s*(?:-|–|bis)\s*(\d{1,2})(?:[:.](\d{2}))?/g;
    let m;
    while ((m = re.exec(txt)) !== null) {
        const s = parseInt(m[1], 10) * 60 + (m[2] ? parseInt(m[2], 10) : 0);
        const e = parseInt(m[3], 10) * 60 + (m[4] ? parseInt(m[4], 10) : 0);
        if (e > s) total += (e - s);
    }
    return total;
}
function wtOnPauseText() {
    // Pausentext automatisch in Minuten umrechnen (Anforderung 5)
    const txt = document.getElementById('wtPauseText').value;
    const min = wtPauseMinutesFromText(txt);
    if (min > 0) document.getElementById('wtPause').value = min;
    wtUpdateHours();
}
function wtOnPauseMinutes() {
    // Von Hand geänderte Minuten gelten: Ein Pausentext, der andere ergibt, passt nicht mehr dazu – und der Server rechnete aus ihm
    const text = document.getElementById('wtPauseText');
    const min = wtPauseMinutesFromText(text.value);
    if (min > 0 && min !== (parseInt(document.getElementById('wtPause').value, 10) || 0)) {
        text.value = '';
        appMsg('Das Feld „Pausen“ ist geleert: Es gelten die Minuten.', 'info');
    }
    wtUpdateHours();
}
function wtOpenPdf() {
    let url = WT_DATA.pdfBase;      // trägt Person, Zeitraum und – wenn gesetzt – den Kundenfilter
    // alle Schalter sind beim Laden an; die Adresse nennt immer alle (der Server druckt nur, was sie verlangt)
    url += '&notes=' + (document.getElementById('wtPdfNotes').checked ? '1' : '0');
    url += '&location=' + (document.getElementById('wtPdfLocation').checked ? '1' : '0');
    url += '&empty=' + (document.getElementById('wtPdfEmptyDays').checked ? '1' : '0');
    // PDF inline in neuem Tab anzeigen (statt die Seite zu ersetzen)
    window.open(url + '&inline=1', '_blank');
}
function wtOpenZip() {
    let url = WT_DATA.zipBase;      // trägt Person und Zeitraum, nie den Kundenfilter: Das ZIP hat je Kunde einen Zettel
    url += '&notes=' + (document.getElementById('wtPdfNotes').checked ? '1' : '0');
    url += '&location=' + (document.getElementById('wtPdfLocation').checked ? '1' : '0');
    url += '&empty=' + (document.getElementById('wtPdfEmptyDays').checked ? '1' : '0');
    // holen und speichern (appDownload): Die Seite bleibt stehen, eine Ablehnung (keine Arbeitszeiten im Zeitraum) steht als Meldung da
    appDownload(url);
}
function wtSetMode(mode) {
    const r = document.querySelector('input[name="location_mode"][value="'+mode+'"]');
    if (r) r.checked = true;
}
function wtResetFormChrome(isNew) {
    document.getElementById('wtForm').action = isNew ? '/worktime/add' : '/worktime/update';
    document.getElementById('wtFormTitle').textContent = isNew ? 'Neuer Eintrag' : 'Eintrag bearbeiten';
}
// ── Dirty-Erkennung: Speichern/Abbrechen nur bei Änderungen einblenden ────
let wtBaseline = '';
function wtSnapshot() {
    const mode = (document.querySelector('input[name="location_mode"]:checked')||{}).value || '';
    return [
        document.getElementById('wtId').value,
        document.getElementById('wtDate').value,
        document.getElementById('wtKind').value,
        document.getElementById('wtCustomer').value,
        document.getElementById('wtStart').value,
        document.getElementById('wtEnd').value,
        document.getElementById('wtPause').value,
        mode,
        document.getElementById('wtLocCity').value,
        document.getElementById('wtNote').value,
        document.getElementById('wtPauseText').value
    ].join('|');
}
function wtSetBaseline() { wtBaseline = wtSnapshot(); }
function wtCheckDirty() {
    // Beim Bearbeiten eines vorhandenen Eintrags sofort sichtbar; beim Neuanlegen
    // erst, sobald etwas geändert wurde.
    const editing = !!document.getElementById('wtId').value;
    const show = editing || (wtSnapshot() !== wtBaseline);
    document.getElementById('wtEditButtons').style.display = show ? '' : 'none';
    // „Als neu kopieren“ gibt es nur für einen geladenen Eintrag
    document.getElementById('wtCopyBtn').style.display = editing ? '' : 'none';
}
// Wie „Als neu kopieren“ der Rechnung: Der geladene Eintrag wird zur Vorlage eines neuen. Alle Angaben bleiben, das Datum
// ist das von heute; gespeichert wird nichts, bevor der Nutzer „Speichern“ wählt. Der Ausgangseintrag bleibt, wie er ist.
let wtIsCopy = false;
function wtCopyAsNew() {
    if (!document.getElementById('wtId').value) return;
    document.getElementById('wtId').value = '';
    document.getElementById('wtDate').value = WT_DATA.today;
    wtResetFormChrome(true);
    document.getElementById('wtFormTitle').textContent = 'Neuer Eintrag (Kopie)';
    wtIsCopy = true;            // die Vorlage des letzten Eintrags füllt eine Kopie nicht auf (wtOnDateChange)
    wtBaseline = '';            // gilt als geändert: „Speichern“ bleibt sichtbar
    wtStored = null; wtSetLocCity();    // ein neuer Eintrag bekommt den Ort, den der Kunde heute hat …
    wtOnPauseText(); wtOnKindChange();  // … und die Minuten, die sein Pausentext nennt: So rechnet ihn der Server
    wtCheckDirty();
    document.getElementById('wtDate').focus();
}
function wtCancel() {
    // Abbrechen → Formular leeren (zurück zum leeren Neu-Zustand)
    wtClear();
}
function wtClear() {
    // Formular vollständig leeren (neuer Eintrag, ohne Vorlage)
    wtIsCopy = false;
    wtTouched = new Set(); wtStored = null; wtFreePlace = ''; wtWasWork = true; wtLeftCustomer = '';
    document.getElementById('wtId').value = '';
    document.getElementById('wtDate').value = '';
    document.getElementById('wtKind').value = 'work';
    // bei gesetztem Kundenfilter gehört ein neuer Eintrag zu diesem Kunden
    document.getElementById('wtCustomer').value = WT_DATA.filterCustomer || '';
    document.getElementById('wtStart').value = '';
    document.getElementById('wtEnd').value = '';
    document.getElementById('wtPause').value = 0;
    document.getElementById('wtPauseText').value = '';
    document.getElementById('wtNote').value = '';
    wtSetMode('customer');
    wtOnKindChange(); wtSetLocCity(); wtUpdateHours();
    wtResetFormChrome(true);
    wtSetBaseline(); wtCheckDirty();
}
function wtApplyTemplate() {
    // Vorlage (letzter Arbeitseintrag), nur für Arbeit: in die leeren Felder, die der Nutzer nicht angefasst hat – auch nicht, um sie zu leeren
    const t = WT_DATA.template;
    if (!t || !wtIsWork()) return;
    const field = id => document.getElementById(id);
    const free = id => !wtTouched.has(field(id).name);
    const fill = (id, value) => { if (free(id) && !field(id).value) field(id).value = value || ''; };
    // bei Filter „ohne Kunde“ bleibt der Kunde leer – der neue Eintrag verschwände sonst nach dem Speichern aus der Liste
    if (!WT_DATA.filterNoCustomer) fill('wtCustomer', t.customer);
    fill('wtStart', t.start);
    fill('wtEnd', t.end);
    if (free('wtPause') && free('wtPauseText')) {      // Minuten und Text der Pause gehören zusammen; nennt der Text welche, gelten sie
        field('wtPause').value = t.pause || 0;
        field('wtPauseText').value = t.pausetext || '';
        wtOnPauseText();
    }
    if (!wtTouched.has('location_mode') && free('wtLocCity')) {
        // ein frei eingetragener Ort gilt nur für den Kunden der Vorlage, für einen anderen dessen Ort
        const foreign = t.locmode === 'other' && field('wtCustomer').value !== (t.customer || '');
        wtSetMode(foreign ? 'customer' : t.locmode || 'customer');
        wtFreePlace = t.locmode === 'other' && !foreign ? t.loccity || '' : '';
        field('wtLocCity').value = wtFreePlace;
    }
    wtSetLocCity(); wtUpdateHours();
}
function wtOnDateChange() {
    // Vorlage nur bei NEUEM Eintrag und erst nach Datumseingabe (Anforderung 1.1)
    // … und nie bei einer Kopie: Sie trägt die Angaben ihres Ausgangseintrags, auch die leeren
    if (!wtIsCopy && !document.getElementById('wtId').value && document.getElementById('wtDate').value) {
        wtApplyTemplate();
    }
    wtCheckDirty();
}
function wtNewForDay(dateStr) {
    // Schnell-Anlegen für einen konkreten Tag (Vorlage sofort anwenden)
    wtClear();
    document.getElementById('wtDate').value = dateStr;
    wtApplyTemplate();
    wtCheckDirty();
    document.getElementById('wtFormTitle').scrollIntoView({behavior:'smooth'});
}
function wtLoadEntry(d) {
    wtIsCopy = false;
    wtTouched = new Set(d.kind !== 'work' && d.customer ? ['customer_id'] : []);        // der Kunde einer gespeicherten Abwesenheit ist gewählt
    wtLeftCustomer = ''; wtWasWork = d.kind === 'work';
    wtStored = {customer: d.customer || '', mode: d.locmode || 'customer', city: d.loccity || ''};
    wtFreePlace = d.locmode === 'other' ? d.loccity || '' : '';
    document.getElementById('wtId').value = d.id;
    document.getElementById('wtDate').value = d.date;
    document.getElementById('wtKind').value = d.kind;
    document.getElementById('wtCustomer').value = d.customer || '';
    document.getElementById('wtStart').value = d.start || '';
    document.getElementById('wtEnd').value = d.end || '';
    document.getElementById('wtPause').value = d.pause || 0;
    document.getElementById('wtPauseText').value = d.pausetext || '';
    wtSetMode(d.locmode || 'customer');
    // eine Notiz vom Handy kann mehrere Zeilen haben: Dieses Feld ließe die Umbrüche weg und klebte die Wörter zusammen
    document.getElementById('wtNote').value = (d.note || '').replace(/\s*[\r\n]+\s*/g, ' ');
    wtOnKindChange();
    // bei 'other' den gespeicherten Ort übernehmen, sonst aus Modus ableiten
    if ((d.locmode||'customer') === 'other') {
        document.getElementById('wtLocCity').readOnly = false;
        document.getElementById('wtLocCity').value = d.loccity || '';
    } else { wtSetLocCity(); }
    wtResetFormChrome(false);
    wtSetBaseline(); wtCheckDirty();
}
function wtEditFromRow(el) {
    const r = el.closest('tr');
    wtLoadEntry({
        id: r.dataset.id, date: r.dataset.date, kind: r.dataset.kind,
        customer: r.dataset.customer, start: r.dataset.start, end: r.dataset.end,
        pause: r.dataset.pause, locmode: r.dataset.locmode,
        loccity: r.dataset.loccity, note: r.dataset.note, pausetext: r.dataset.pausetext
    });
    document.getElementById('wtFormTitle').scrollIntoView({behavior:'smooth'});
}
// Ausgangszustand, und jede Eingabe merken
document.addEventListener('DOMContentLoaded', function() {
    const c = document.getElementById('wtForm');
    const changed = event => {
        wtTouched.add(event.target.name);
        if (event.target.id === 'wtLocCity') wtFreePlace = event.target.value;
        wtCheckDirty();
    };
    c.addEventListener('input', changed);
    c.addEventListener('change', changed);
    c.addEventListener('submit', function(event) { event.preventDefault(); appSubmit(this); });
    if (!document.getElementById('wtId').value) wtClear();
});
'''
