# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Betriebswirtschaftliche Auswertung (``GET /bwa``, ``GET /bwa/pdf``, ``GET /bwa/csv``).

Die Seite zeigt einen Monat und – aufgelaufen – die Zeit seit dem 1. Januar, wahlweise mit Anteilen oder im Vergleich mit dem
Vorjahr; unter jeder Zeile lassen sich ihre Konten aufklappen. Gerechnet wird in ``db.bwa`` (eine Umgruppierung der EÜR), hier
steht nur das Lesen der Adresse und das HTML. Die Seite schreibt nichts in den Bestand: keine Einstellung, keine Datei (das Cookie
des gemeinsamen Zeitraums setzt die Route wie bei jeder Seite mit Zeitraum).

Jeder Wert aus Datenbank oder Adresse steht maskiert im HTML (``html.escape``); die Daten des Skripts gehen über ``script_json``.
Die Seite nimmt den gemeinsamen Zeitraum (``from``/``to`` in der Adresse, sonst das Cookie, sonst das laufende Jahr – ``period.resolve_period``)
und leitet ihren Monat daraus ab (``period.period_month``); ihre Menüzeile ist ``period_filter_widget`` mit Monatsknöpfen der Art
``always``. Nur die Darstellung (``variant``) liest ``read_variant`` aus der Adresse. Das PDF und die CSV lesen ``year``, ``month`` und ``variant`` streng
(``parse_year``, ``parse_month``, ``parse_variant``, ``read_pdf_query``): ein Schlüssel, der mehrfach vorkommt, ist ungültig.

Das Untermenü der Auswertungen (``REPORT_PAGES``, ``reports_submenu``) steht hier und gilt für jede Seite darunter (BWA, EÜR, Summen- und
Saldenliste, Liquidität, Umsatzsteuer-Voranmeldung): Sie rufen alle ``Header1('bwa')`` auf, damit der Menüpunkt „Auswertungen“ markiert bleibt. Hier stehen auch die
Bausteine, die die anderen Auswertungen mitbenutzen: die Lesehilfen der Adresse (``read_month``), der Zeitraum und seine Menüzeile (``report_period``,
``reports_period_row``), die Auswahl neben den Knöpfen (``choice_form``), die Knöpfe und das Skript (``file_buttons``, ``report_script``) und die Zeilen mit
aufklappbaren Konten (``group_row``, ``account_row``).
"""
import calendar
from dataclasses import dataclass

from db import Database
from db.bwa import (DEFAULT_VARIANT, HINT_TEXT, OUTSIDE_HEADING, PERCENT_TEXT, SIGN_TEXT, TITLE, UNASSIGNED_TEXT, VARIANT_LABELS,
                    VARIANTS, BwaLine, BwaReport, block_headers, cells, column_labels, month_label, visible, visible_accounts)
from db.ustva import USTVA_MENU_LABEL
from .pages import Footer, Header1, Header2, Header3, script_json, esc as _esc
from .period import MONTHS_ALWAYS, period_filter_widget

MIN_YEAR, MAX_YEAR = 1900, 2999
INVALID_PERIOD_ERROR = 'Ungültiger Zeitraum.'
INVALID_VARIANT_ERROR = 'Ungültige Darstellung.'
PDF_FAILED_TEXT = 'Die Auswertung ließ sich nicht als PDF erstellen.'
BWA_CSV_FAILED_TEXT = 'Die Auswertung ließ sich nicht als CSV erstellen.'

# Die Seiten unter „Auswertungen“ (Schlüssel, Adresse, Bezeichnung im Untermenü); jede ruft Header1('bwa') auf, damit der Menüpunkt markiert bleibt
REPORT_PAGES = (('bwa', '/bwa', 'BWA'), ('euer', '/euer', 'EÜR'), ('susa', '/susa', 'Summen- und Saldenliste'),
                ('liquiditaet', '/liquiditaet', 'Liquidität'), ('ustva', '/ustva', USTVA_MENU_LABEL))


@dataclass(frozen=True)
class BwaQuery:
    """Was angezeigt wird: Jahr, Monat und Darstellung (die Seite leitet Jahr und Monat vom gemeinsamen Zeitraum ab, das PDF liest sie aus
    der Adresse)."""
    year: int
    month: int
    variant: str


def parse_year(text) -> int | None:
    """Genau vier ASCII-Ziffern, 1900 bis 2999 – sonst ``None``."""
    if isinstance(text, str) and len(text) == 4 and text.isascii() and text.isdigit():
        value = int(text)
        if MIN_YEAR <= value <= MAX_YEAR:
            return value
    return None


def parse_month(text) -> int | None:
    """Ein oder zwei ASCII-Ziffern, 1 bis 12 (``1`` und ``01`` gelten; ``001``, ``+1``, ``1.0``, Leerraum und Ziffern anderer
    Schriften nicht) – sonst ``None``."""
    if isinstance(text, str) and 1 <= len(text) <= 2 and text.isascii() and text.isdigit():
        value = int(text)
        if 1 <= value <= 12:
            return value
    return None


def parse_variant(text) -> str | None:
    """Genau ``jahr`` oder ``vorjahr`` – sonst ``None``."""
    return text if isinstance(text, str) and text in VARIANTS else None


def _single(qs: dict, name: str) -> tuple[bool, str | None]:
    """``(angegeben, Wert)``: Ein Schlüssel, der mehrfach vorkommt, ist angegeben und hat keinen gültigen Wert."""
    values = qs.get(name)
    if not values:
        return False, None
    return True, values[0] if len(values) == 1 else None


def read_month(qs: dict) -> tuple[int, int] | None:
    """``(Jahr, Monat)`` aus der Adresse eines Downloads: beide Pflicht und streng gelesen – sonst ``None``."""
    year, month = parse_year(_single(qs, 'year')[1]), parse_month(_single(qs, 'month')[1])
    return None if year is None or month is None else (year, month)


def read_variant(qs: dict) -> str:
    """Die Darstellung, die die Seite zeigt (BWA und Liquidität): ``jahr`` oder ``vorjahr``. Fehlt sie, kommt sie mehrfach vor oder ist sie
    unbekannt, gilt der Vorjahresvergleich – ohne Hinweis."""
    _, text = _single(qs, 'variant')
    return parse_variant(text) or DEFAULT_VARIANT


def read_pdf_query(qs: dict) -> tuple[BwaQuery | None, str | None]:
    """Die Adresse des PDF lesen: ``(Abfrage, None)`` oder ``(None, Fehlertext)``. Jahr und Monat sind Pflicht; die Darstellung
    ist der Vorjahresvergleich, wenn sie fehlt, und ein Fehler, wenn sie ungültig ist."""
    month = read_month(qs)
    if month is None:
        return None, INVALID_PERIOD_ERROR
    variant_given, variant_text = _single(qs, 'variant')
    if not variant_given:
        return BwaQuery(*month, DEFAULT_VARIANT), None
    variant = parse_variant(variant_text)
    if variant is None:
        return None, INVALID_VARIANT_ERROR
    return BwaQuery(*month, variant), None


def reports_submenu(active: str) -> str:
    """Das Untermenü der Auswertungen für ``Header2``: ein Link je Seite von ``REPORT_PAGES``, mit „ | “ getrennt; die aktive Seite
    (``active`` ist ihr Schlüssel) steht als Text, wie in den Stammdaten."""
    return ' | '.join(f'<span class="activePage">{_esc(label)}</span>' if key == active else f'<a href="{_esc(path)}">{_esc(label)}</a>'
                      for key, path, label in REPORT_PAGES)


def report_period(year: int, month: int, date_from: str | None, date_to: str | None) -> tuple[str, str]:
    """Der Zeitraum, den eine Monatsauswertung in ihrer Menüzeile führt: der gemeinsame Zeitraum der Seiten – ohne ihn (die Seite direkt
    aufgerufen) der Monat der Abfrage, vom 1. bis zum letzten Tag."""
    if date_from is not None and date_to is not None:
        return date_from, date_to
    last = calendar.monthrange(year, month)[1]
    return f'{year}-{month:02d}-01', f'{year}-{month:02d}-{last:02d}'


def reports_period_row(path: str, date_from: str, date_to: str, today, variant: str | None = None) -> str:
    """Die dritte Menüzeile einer Monatsauswertung (für ``Header3``): ``period_filter_widget`` mit Monatsknöpfen der Art ``always`` – immer
    ist genau ein Monat aktiv, den die Seite nach ``period_month`` zeigt. Die Darstellung steht in den Adressen der Knöpfe, solange sie nicht
    der Standard ist: Ein Zeitraumwechsel behält sie."""
    extra = {'variant': None if variant == DEFAULT_VARIANT else variant}
    return period_filter_widget(date_from, date_to, path, extra_params=extra, months=MONTHS_ALWAYS, today=today)


def choice_form(path: str, date_from: str, date_to: str, label: str, name: str, labels: dict, chosen: str) -> str:
    """Eine Auswahl (Darstellung, Anmeldezeitraum) als kleines GET-Formular für die Zeile mit dem PDF-Knopf im Inhalt – nicht in der Menüzeile: Ein Auswahlfeld
    ist höher, die Querlinie unter den Menüzeilen spränge. Der Zeitraum geht in versteckten Feldern mit, ein Wechsel lädt sofort neu (kein „Anzeigen“-Knopf)."""
    options = ''.join(f'<option value="{_esc(key)}"{" selected" if key == chosen else ""}>{_esc(text)}</option>' for key, text in labels.items())
    return (f'<form method="get" action="{_esc(path)}" class="rowWithObjects">'
            f'<input type="hidden" name="from" value="{_esc(date_from)}"><input type="hidden" name="to" value="{_esc(date_to)}">'
            f'<label>{_esc(label)} <select name="{_esc(name)}" onchange="this.form.submit()" data-shown>{options}</select></label></form>')


# Das Skript jeder Auswertung: der Download (die Adressen stehen nur im Skriptblock, das Häkchen „mit Kontennachweis“ gilt für jede Datei) und das Aufklappen der
# Konten – Zeilen mit data-report-parent, das Symbol davor hat die ID report-icon-<Schlüssel>. Nur var und function, Werte nur über textContent und Eigenschaften.
REPORT_JS = '''
function reportFile(kind) {
  var box = document.getElementById('reportAccounts');
  appDownload(REPORT_DATA[kind] + (box ? '&accounts=' + (box.checked ? '1' : '0') : ''));
}
function reportSetGroup(key, open) {
  var rows = document.querySelectorAll('tr[data-report-parent="' + key + '"]');
  for (var i = 0; i < rows.length; i++) { rows[i].hidden = !open; }
  var icon = document.getElementById('report-icon-' + key);
  if (icon) { icon.textContent = open ? '\\u25BC' : '\\u25B6'; }
}
function reportToggle(key) {
  var first = document.querySelector('tr[data-report-parent="' + key + '"]');
  reportSetGroup(key, !!first && first.hidden);
}
function reportToggleAll() {
  var icons = document.querySelectorAll('.split-toggle-icon[id^="report-icon-"]');
  var open = false;
  for (var i = 0; i < icons.length; i++) {
    var first = document.querySelector('tr[data-report-parent="' + icons[i].id.substring(12) + '"]');
    if (first && first.hidden) { open = true; }
  }
  for (var j = 0; j < icons.length; j++) { reportSetGroup(icons[j].id.substring(12), open); }
}
'''
ACCOUNTS_BOX = '<label><input type="checkbox" id="reportAccounts" checked> mit Kontennachweis</label>'
TOGGLE_ALL_BUTTON = '<button type="button" class="coloredButton bg-gray btn-sm" onclick="reportToggleAll()">Alle Konten auf-/zuklappen</button>'


def file_buttons(*kinds: str) -> str:
    """Die Download-Knöpfe einer Auswertung (``pdf``, ``csv``)."""
    return ''.join(f'<button type="button" class="coloredButton bg-blue btn-sm" onclick="reportFile(\'{kind}\')">{kind.upper()}</button>' for kind in kinds)


def report_script(**addresses: str) -> str:
    """Der Skriptblock einer Auswertung mit den Adressen ihrer Dateien (``pdf=…``, ``csv=…``)."""
    return f'<script>\nvar REPORT_DATA = {script_json(addresses)};{REPORT_JS}</script>'


def numbers(texts) -> str:
    return ''.join(f'<td class="num">{_esc(text)}</td>' for text in texts)


def group_row(key: str, label: str, values: str, has_accounts: bool, first_cells: str = '', row_class: str = '') -> str:
    """Eine Zeile mit dem Pfeil, der ihre Konten aufklappt; ohne Konten ein Pfeil, der nicht zu sehen ist (``bwaNoIcon``). ``key``: maskiert, wie an ``account_row``."""
    if has_accounts:
        return (f'<tr class="group-row" onclick="reportToggle(\'{key}\')">{first_cells}'
                f'<td><span class="split-toggle-icon" id="report-icon-{key}">▶</span> {_esc(label)}</td>{values}</tr>')
    return f'<tr{row_class}>{first_cells}<td><span class="split-toggle-icon bwaNoIcon">▶</span> {_esc(label)}</td>{values}</tr>'


def account_row(key: str, cells: str) -> str:
    """Ein Konto unter der Zeile ``key``, zugeklappt."""
    return f'<tr class="child-row" data-report-parent="{key}" hidden>{cells}</tr>'


def block_heads(report, size: int, labels) -> str:
    """Der Tabellenkopf von BWA und Liquidität: die Überschriften der beiden Blöcke (Monat, aufgelaufen) über je ``size`` Wertspalten, darunter deren Köpfe."""
    blocks = ''.join(f'<th class="bwaBlock" colspan="{size}">{_esc(heading)}</th>' for heading in block_headers(report))
    return (f'<table class="bwaTable"><thead><tr><th></th>{blocks}</tr><tr><th>Position</th>'
            + ''.join(f'<th class="num">{_esc(label)}</th>' for label in labels) + '</tr></thead><tbody>')


def _line_rows(report: BwaReport, line: BwaLine) -> str:
    """Die Zeile und – hinter ihr, zugeklappt – ihre Konten."""
    key = _esc(line.key)
    values = numbers(cells(report, line, line.values))
    if line.kind != 'group':
        css = 'bwaSum bwaResult' if line.kind == 'result' else 'bwaSum'
        return f'<tr class="{css}"><td>{_esc(line.label)}</td>{values}</tr>'
    accounts = visible_accounts(line)
    row = group_row(key, line.label, values, bool(accounts))
    for account in accounts:
        label = f'{account.number} {account.name}' if account.name else account.number
        row += account_row(key, f'<td>{_esc(label)}</td>{numbers(cells(report, line, account.values))}')
    return row


def _table(report: BwaReport) -> str:
    s = block_heads(report, 4, column_labels(report))
    for line in report.lines:
        if visible(report, line):
            s += _line_rows(report, line)
    if visible(report, report.outside):
        s += f'<tr><th colspan="9">{_esc(OUTSIDE_HEADING)}</th></tr>' + _line_rows(report, report.outside)
    return s + '</tbody></table>'


def PageBwa(db: Database, query: BwaQuery, date_from: str | None = None, date_to: str | None = None, today=None) -> str:
    """Die Seite zu einem Monat und einer Darstellung (``query``); ``date_from``/``date_to`` ist der gemeinsame Zeitraum der Menüzeile
    (ohne ihn der Monat der Abfrage), ``today`` bestimmt dort das laufende Jahr."""
    date_from, date_to = report_period(query.year, query.month, date_from, date_to)
    report = db.get_bwa(query.year, query.month, query.variant)
    s = Header1('bwa')
    s += Header2(reports_submenu('bwa'))
    s += Header3(reports_period_row('/bwa', date_from, date_to, today, query.variant))
    s += '<div class="rectRounded">'
    s += f'<h3>{_esc(TITLE)} – {_esc(month_label(query.year, query.month))}</h3>'
    s += f'<p class="hint">{_esc(HINT_TEXT)} {_esc(SIGN_TEXT)} {_esc(PERCENT_TEXT)}</p>'
    if visible(report, report.line('unassigned_income')) or visible(report, report.line('unassigned_expense')):
        s += f'<p class="hint">{_esc(UNASSIGNED_TEXT)}</p>'
    s += ('<div class="rowWithObjects">' + file_buttons('pdf', 'csv') + ACCOUNTS_BOX + TOGGLE_ALL_BUTTON
          + choice_form('/bwa', date_from, date_to, 'Darstellung', 'variant', VARIANT_LABELS, query.variant) + '</div>')
    s += f'<div class="splitScroll">{_table(report)}</div>'          # in einem schmalen Fenster rollt die Tabelle in sich
    s += '</div>'
    address = f'year={query.year}&month={query.month}&variant={query.variant}'
    s += report_script(pdf=f'/bwa/pdf?{address}', csv=f'/bwa/csv?{address}')
    s += Footer()
    return s
