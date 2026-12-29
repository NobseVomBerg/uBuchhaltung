# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Umsatzsteuer-Voranmeldung (``GET /ustva``, ``GET /ustva/pdf``).

Die Seite zeigt die Kennzahlen 81, 86, 66 und 83 eines Monats oder Quartals – zum Übertragen in den Vordruck, die App übermittelt nichts –, darunter die
Abstimmung mit der EÜR und alles, was die Seite keiner Kennzahl sicher zuordnet („Nicht zugeordnet“); unter den Zeilen mit Konten lassen sich diese
aufklappen. Bei 81 und 86 steht die Steuer so, wie der Vordruck sie aus den vollen Euro rechnet; die gebuchte Umsatzsteuer, die Rundungsdifferenz und die
Konten zeigen die gebuchte Steuer. Die Vorsteuer zählt nach dem Vorsteuer-Datum der Sätze, nicht nach der Zahlung; die Abstimmung zeigt den Unterschied zur EÜR, und
ein Hinweis nennt die Vorsteuer, deren Zahlung in einem anderen Zeitraum liegt, ein zweiter die Vorsteuer dieses Zeitraums, die nach ihrem Vorsteuer-Datum in einem anderen zählt (``input_elsewhere``).
Die Hinweise und ein Link neben dem Knopf zum PDF führen zur Seite für das Vorsteuer-Datum (``INPUT_TAX_PATH``), auf der es gepflegt wird – diese Seite bleibt rein lesend. Gerechnet wird in ``db.ustva`` und ``Database.get_ustva`` (dieselben Sätze wie die EÜR), hier steht nur das HTML. Die Seite schreibt nichts
in den Bestand: keine Einstellung, keine Datei (das Cookie des gemeinsamen Zeitraums setzt die Route wie bei jeder Seite mit Zeitraum). Zahlen zeigt sie nur
bei Ist-Versteuerung (``Database.get_vat_method``); sonst steht ein fester Satz da und ``get_ustva`` läuft nicht.

Die Seite nimmt den gemeinsamen Zeitraum (``from``/``to`` in der Adresse, sonst das Cookie, sonst das laufende Jahr – ``period.resolve_period``) und leitet
ihren Monat daraus ab (``period.period_month``); ihre Menüzeile ist ``period_filter_widget`` mit Monatsknöpfen der Art ``always``. Nur der Anmeldezeitraum
(``art``: ``monat`` oder ``quartal``) kommt aus der Adresse (``read_kind``) und steht als Auswahl im Inhalt; bei einem Quartal gilt das Quartal dieses Monats.
Das PDF liest ``year``, ``month`` und ``art`` streng (``read_ustva_pdf_query``): ein Schlüssel, der mehrfach vorkommt, ist ungültig, ein Quartal braucht
den Monat 3, 6, 9 oder 12.

Jeder Wert aus Datenbank oder Adresse steht maskiert im HTML (``html.escape``); die Daten des Skripts gehen über ``script_json``.
"""
import datetime
from dataclasses import dataclass
from urllib.parse import quote

from db import Database
from db.bwa import format_amount
from db.euer import german_date
from db.ustva import (COLUMN_BASE, COLUMN_KZ, COLUMN_LABEL, COLUMN_TAX, COLUMN_WHOLE, KIND_LABELS, KIND_MONTH, KIND_QUARTER, LABEL_83, LABEL_ROUNDING_DIFFERENCE,
                      LABEL_VAT_BOOKED, LABEL_VAT_TOTAL, RECON_COLUMNS, RECON_HEADING, UNASSIGNED_COLUMNS, UNASSIGNED_HEADING, UNASSIGNED_NONE_TEXT,
                      UNASSIGNED_SUM_LABEL, UNBALANCED_LABEL, UNBOOKED_LABEL, USTVA_DATE_TEXT, USTVA_HINT_TEXT, USTVA_KIND_LABEL, USTVA_KINDS,
                      USTVA_INPUT_ELSEWHERE_TEXT, USTVA_INPUT_LINK_LABEL, USTVA_INPUT_SHIFT_TEXT, USTVA_NOT_SHOWN_TEXT, USTVA_OPEN_PERIOD_TEXT, USTVA_RECON_TEXT,
                      USTVA_ROUNDING_TEXT, USTVA_SIGN_TEXT, USTVA_SMALL_BUSINESS_TEXT, USTVA_SOLL_TEXT, USTVA_TITLE, USTVA_UNASSIGNED_TEXT, USTVA_UNSET_TEXT, Figure, UstvaReport,
                      account_label, format_recon, format_whole, input_elsewhere, is_calendar_quarter, period_label, ustva_period)
from .pages import Footer, Header1, Header2, Header3, esc as _esc
from .pages_bwa import (INVALID_PERIOD_ERROR, TOGGLE_ALL_BUTTON, _single, account_row, choice_form, file_buttons, group_row, numbers, read_month, report_script,
                        reports_submenu)
from .period import MONTHS_ALWAYS, period_filter_widget

USTVA_PDF_FAILED_TEXT = 'Die Umsatzsteuer-Voranmeldung ließ sich nicht als PDF erstellen.'
INPUT_TAX_PATH = '/ustva/input-tax'          # die Seite für das Vorsteuer-Datum (Adresse wie die des PDF: ``year``, ``month``, ``art``)


@dataclass(frozen=True)
class UstvaQuery:
    """Was angezeigt wird: Jahr, Monat und Anmeldezeitraum (bei ``quartal`` ist der Monat immer 3, 6, 9 oder 12 – der letzte des Quartals)."""
    year: int
    month: int
    kind: str


def read_kind(qs: dict, date_from: str, date_to: str) -> str:
    """Der Anmeldezeitraum, den die Seite zeigt: ``art`` genau einmal in der Adresse und ``monat`` oder ``quartal`` – dieser Wert; sonst ``quartal``, wenn der
    gemeinsame Zeitraum genau ein Kalenderquartal ist, und sonst ``monat``. Ohne Hinweis."""
    _, text = _single(qs, 'art')
    if isinstance(text, str) and text in USTVA_KINDS:
        return text
    return KIND_QUARTER if is_calendar_quarter(date_from, date_to) else KIND_MONTH


def read_ustva_pdf_query(qs: dict) -> tuple[UstvaQuery | None, str | None]:
    """Die Adresse des PDF lesen: ``(Abfrage, None)`` oder ``(None, Fehlertext)``. Jahr und Monat sind Pflicht; ``art`` ist ``monat``, wenn sie fehlt, und
    ein Fehler, wenn sie mehrfach vorkommt oder unbekannt ist. Ein Quartal braucht den Monat 3, 6, 9 oder 12 – nichts wird getauscht oder korrigiert."""
    period = read_month(qs)
    if period is None:
        return None, INVALID_PERIOD_ERROR
    kind_given, kind_text = _single(qs, 'art')
    kind = KIND_MONTH
    if kind_given:
        if kind_text not in USTVA_KINDS:
            return None, INVALID_PERIOD_ERROR
        kind = kind_text
    if kind == KIND_QUARTER and period[1] not in (3, 6, 9, 12):
        return None, INVALID_PERIOD_ERROR
    return UstvaQuery(*period, kind), None


def input_tax_address(query: UstvaQuery) -> str:
    """Die Adresse der Seite für das Vorsteuer-Datum zu einem Monat oder Quartal – dieselben Werte wie beim PDF, jeder kodiert (in einem HTML-Attribut zusätzlich zu maskieren)."""
    return (f'{INPUT_TAX_PATH}?year={quote(str(query.year), safe="")}&month={quote(str(query.month), safe="")}&art={quote(str(query.kind), safe="")}')


def _figure_rows(figure: Figure, with_base: bool) -> str:
    """Eine Kennzahl und – hinter ihr, zugeklappt – ihre Konten. In der Zeile der Kennzahl steht die Steuer des Vordrucks (``form_tax``), in den Zeilen der Konten
    die gebuchte Steuer. ``with_base`` false (Kz 66): nur die Steuer."""
    key = _esc(figure.key)
    base = [format_amount(figure.base), format_whole(figure.base)] if with_base else ['', '']
    row = group_row(key, figure.label, numbers([*base, format_amount(figure.form_tax)]), bool(figure.accounts), f'<td>{_esc(figure.kz)}</td>')
    for line in figure.accounts:
        row += account_row(key, f'<td></td><td>{_esc(account_label(line))}</td>' + numbers([format_amount(line.base) if with_base else '', '', format_amount(line.tax)]))
    return row


def _tax_row(label: str, minor: int) -> str:
    """Eine Zeile ohne Konten und ohne Kennzahl, nur mit dem Betrag in der Steuerspalte (unter der Summe der Umsatzsteuer: gebuchte Umsatzsteuer und
    Rundungsdifferenz – sie stehen immer da, auch bei 0,00)."""
    return f'<tr><td></td><td>{_esc(label)}</td>{numbers(["", "", format_amount(minor)])}</tr>'


def _figures_table(report: UstvaReport) -> str:
    s = ('<table class="bwaTable"><thead><tr>'
         f'<th>{_esc(COLUMN_KZ)}</th><th>{_esc(COLUMN_LABEL)}</th><th class="num">{_esc(COLUMN_BASE)}</th>'
         f'<th class="num">{_esc(COLUMN_WHOLE)}</th><th class="num">{_esc(COLUMN_TAX)}</th></tr></thead><tbody>')
    for figure in report.figures:
        s += _figure_rows(figure, True)
    s += f'<tr class="bwaSum"><td></td><td>{_esc(LABEL_VAT_TOTAL)}</td>{numbers(["", "", format_amount(report.form_vat_total)])}</tr>'
    s += _tax_row(LABEL_VAT_BOOKED, report.vat_total) + _tax_row(LABEL_ROUNDING_DIFFERENCE, report.rounding_difference)
    s += _figure_rows(report.input_tax, False)
    s += f'<tr class="bwaSum bwaResult"><td>83</td><td>{_esc(LABEL_83)}</td>{numbers(["", "", format_amount(report.prepayment)])}</tr>'
    return s + '</tbody></table>'


def _reconciliation_table(report: UstvaReport) -> str:
    """Die Abstimmung: die GEBUCHTE Steuer der Kennzahlen, dazu die Vorsteuer, die hier in Kz 66 zählt, in der EÜR aber in einem anderen Zeitraum steht, und die, die die EÜR hier hat und die in einem
    anderen Zeitraum in Kz 66 zählt, gegen Umsatzsteuer abzüglich Vorsteuer laut EÜR, mit der Abweichung – eine Wertezeile (ein Wert, den die EÜR nicht als ganze Zahl liefert, steht als „–“ da)."""
    heads = ''.join(f'<th class="num">{_esc(label)}</th>' for label in RECON_COLUMNS)
    values = numbers(format_recon(value) for value in (report.recon_page, report.input_shift_in, report.input_shift_out, report.recon_euer, report.recon_difference))
    return (f'<table class="reportTable"><thead><tr><th colspan="{len(RECON_COLUMNS)}">{_esc(RECON_HEADING)}</th></tr><tr>{heads}</tr></thead>'
            f'<tbody><tr>{values}</tr></tbody></table>')


def _unassigned_table(report: UstvaReport) -> str:
    """„Nicht zugeordnet“: je Grund Anzahl, Netto und Steuer mit den Konten dahinter; Bankbewegungen ohne Satz und Bankbewegungen, deren Sätze nicht ihren Betrag
    ergeben, stehen als eigene Zeilen, zählen aber nicht in der Summe (sie sind kein Satz)."""
    s = f'<table class="bwaTable"><thead><tr><th colspan="4">{_esc(UNASSIGNED_HEADING)}</th></tr><tr><th>{_esc(UNASSIGNED_COLUMNS[0])}</th>'
    s += ''.join(f'<th class="num">{_esc(label)}</th>' for label in UNASSIGNED_COLUMNS[1:]) + '</tr></thead><tbody>'
    for group in report.unassigned:
        key = _esc(f'n-{group.key}')
        s += group_row(key, group.label, numbers([group.count, format_amount(group.net), format_amount(group.tax)]), bool(group.accounts))
        for line in group.accounts:
            s += account_row(key, f'<td>{_esc(account_label(line))}</td>' + numbers([line.count, format_amount(line.base), format_amount(line.tax)]))
    if report.unbooked_count:
        s += f'<tr><td>{_esc(UNBOOKED_LABEL)}</td>{numbers([report.unbooked_count, format_amount(report.unbooked_amount), ""])}</tr>'
    if report.unbalanced_count:
        s += f'<tr><td>{_esc(UNBALANCED_LABEL)}</td>{numbers([report.unbalanced_count, format_amount(report.unbalanced_amount), ""])}</tr>'
    if not report.unassigned and not report.unbooked_count and not report.unbalanced_count:
        s += f'<tr><td colspan="4">{_esc(UNASSIGNED_NONE_TEXT)}</td></tr>'
    s += f'<tr class="bwaSum"><td>{_esc(UNASSIGNED_SUM_LABEL)}</td>{numbers(["", format_amount(report.unassigned_net), format_amount(report.unassigned_tax)])}</tr>'
    return s + '</tbody></table>'


def PageUstva(db: Database, query: UstvaQuery, date_from: str | None = None, date_to: str | None = None, today: datetime.date | None = None) -> str:
    """Die Seite zu einem Monat oder Quartal (``query``); ``date_from``/``date_to`` ist der gemeinsame Zeitraum der Menüzeile (ohne ihn der Zeitraum der
    Abfrage), ``today`` bestimmt dort das laufende Jahr und ob der Zeitraum noch läuft. Nur bei Ist-Versteuerung stehen Zahlen da."""
    period_from, period_to = ustva_period(query.year, query.month, query.kind)
    if date_from is None or date_to is None:
        date_from, date_to = period_from, period_to
    s = Header1('bwa')
    s += Header2(reports_submenu('ustva'))
    s += Header3(period_filter_widget(date_from, date_to, '/ustva', extra_params={'art': None if query.kind == KIND_MONTH else query.kind},
                                      months=MONTHS_ALWAYS, today=today))
    s += '<div class="rectRounded">'
    s += (f'<h3>{_esc(USTVA_TITLE)} – {_esc(period_label(query.year, query.month, query.kind))} '
          f'({_esc(german_date(period_from))} – {_esc(german_date(period_to))})</h3>')
    method = db.get_vat_method()
    if method != 'ist':
        s += f'<p class="hint warnColor">{_esc(USTVA_SOLL_TEXT if method == "soll" else USTVA_UNSET_TEXT)}</p>'
        s += f'<p class="hint">{_esc(USTVA_SMALL_BUSINESS_TEXT)}</p>'
        return s + '</div>' + Footer()
    report = db.get_ustva(query.year, query.month, query.kind)
    s += f'<p class="hint">{_esc(USTVA_HINT_TEXT)} {_esc(USTVA_DATE_TEXT)} {_esc(USTVA_ROUNDING_TEXT)}</p>'
    if report.date_to > (today or datetime.date.today()).isoformat():
        s += f'<p class="hint warnColor">{_esc(USTVA_OPEN_PERIOD_TEXT)}</p>'
    if report.unassigned or report.unbooked_count or report.unbalanced_count:
        s += f'<p class="hint warnColor">{_esc(USTVA_UNASSIGNED_TEXT)}</p>'
    if report.has_small_business:
        s += f'<p class="hint">{_esc(USTVA_SMALL_BUSINESS_TEXT)}</p>'
    input_tax_link = f'<a href="{_esc(input_tax_address(query))}">{_esc(USTVA_INPUT_LINK_LABEL)}</a>'
    if report.input_hint_count:
        hint = USTVA_INPUT_SHIFT_TEXT.format(count=report.input_hint_count, tax=format_amount(report.input_hint_tax))
        s += f'<p class="hint warnColor">{_esc(hint)} {input_tax_link}</p>'
    elsewhere_count, elsewhere_tax = input_elsewhere(report)
    if elsewhere_count:
        hint = USTVA_INPUT_ELSEWHERE_TEXT.format(count=elsewhere_count, tax=format_amount(elsewhere_tax))
        s += f'<p class="hint warnColor">{_esc(hint)} {input_tax_link}</p>'
    s += ('<div class="rowWithObjects">' + file_buttons('pdf') + TOGGLE_ALL_BUTTON + input_tax_link
          + choice_form('/ustva', date_from, date_to, USTVA_KIND_LABEL, 'art', KIND_LABELS, query.kind) + '</div>')
    s += f'<div class="splitScroll">{_figures_table(report)}</div>'          # in einem schmalen Fenster rollt die Tabelle in sich
    s += f'<div class="splitScroll">{_reconciliation_table(report)}</div>'
    s += f'<p class="hint">{_esc(USTVA_RECON_TEXT)}</p>'
    s += f'<div class="splitScroll">{_unassigned_table(report)}</div>'
    s += f'<p class="hint">{_esc(USTVA_NOT_SHOWN_TEXT)} {_esc(USTVA_SIGN_TEXT)}</p>'
    s += '</div>'
    s += report_script(pdf=f'/ustva/pdf?year={query.year}&month={query.month}&art={query.kind}')
    s += Footer()
    return s
