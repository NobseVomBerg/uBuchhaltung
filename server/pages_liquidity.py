# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Liquiditätsrechnung (``GET /liquiditaet``, ``GET /liquiditaet/pdf``).

Die Seite zeigt, wie aus dem Ergebnis eines Monats – und aufgelaufen der Zeit seit dem 1. Januar – die Veränderung der flüssigen Mittel wird:
Abschreibungen und Restbuchwerte zurück, Darlehen und Verbindlichkeiten, Anlagenzugänge und Privatentnahmen dazu, am Ende die Veränderung laut
Kontobewegungen und der Rest, den die Überleitung nicht erklärt („Nicht zugeordnet“). Wahlweise im Vergleich mit dem Vorjahr oder nur Monat und Jahr;
unter den Zeilen mit Konten lassen sich diese aufklappen. Gerechnet wird in ``db.liquidity`` und ``Database.get_liquidity`` (aus den Zeilen der EÜR,
dem Bericht der betriebswirtschaftlichen Auswertung und den Töpfen des Dashboards), hier steht nur das HTML. Die Seite schreibt nichts in den Bestand:
keine Einstellung, keine Datei (das Cookie des gemeinsamen Zeitraums setzt die Route wie bei jeder Seite mit Zeitraum).

Die Seite nimmt den gemeinsamen Zeitraum (``from``/``to`` in der Adresse, sonst das Cookie, sonst das laufende Jahr – ``period.resolve_period``) und
leitet ihren Monat daraus ab (``period.period_month``) – wie die betriebswirtschaftliche Auswertung (``pages_bwa``), deren Bausteine sie nutzt; ihre
Menüzeile ist ``period_filter_widget`` mit Monatsknöpfen der Art ``always``. Nur die Darstellung (``variant``) liest ``pages_bwa.read_variant`` aus der
Adresse, das PDF liest ``year``, ``month`` und ``variant`` streng (``pages_bwa.read_pdf_query``): ein Schlüssel, der mehrfach vorkommt, ist ungültig.
Jeder Wert aus Datenbank oder Adresse steht maskiert im HTML (``html.escape``); die Daten des Skripts gehen über ``script_json``.
"""

from db import Database
from db.bwa import month_label, visible_accounts
from db.liquidity import (BALANCED_TEXT, HINT_TEXT, MEMO, METHOD_TEXT, RESULT, ROUNDING_TEXT, SIGN_TEXT, SUM, TITLE, TRANSFER_TEXT, UNASSIGNED_TEXT,
                          UNBALANCED_TEXT, VARIANT_LABELS, LiquidityLine, LiquidityReport, account_label, balanced, block_size, cells, column_labels,
                          line_label, rounding_remainder, visible)
from .pages import Footer, Header1, Header2, Header3, esc as _esc
from .pages_bwa import (ACCOUNTS_BOX, TOGGLE_ALL_BUTTON, BwaQuery, account_row, block_heads, choice_form, file_buttons, group_row, numbers, report_period,
                        report_script, reports_period_row, reports_submenu)

LIQUIDITY_PDF_FAILED_TEXT = 'Die Liquiditätsrechnung ließ sich nicht als PDF erstellen.'


def _line_rows(report: LiquidityReport, line: LiquidityLine) -> str:
    """Die Zeile und – hinter ihr, zugeklappt – ihre Konten."""
    key = _esc(line.key)
    label = line_label(report, line)
    values = numbers(cells(report, line.values))
    if line.kind in (SUM, RESULT):
        css = 'bwaSum bwaResult' if line.kind == RESULT else 'bwaSum'
        return f'<tr class="{css}"><td>{_esc(label)}</td>{values}</tr>'
    if line.kind == MEMO:
        return f'<tr class="hint"><td>{_esc(label)}</td>{values}</tr>'
    accounts = visible_accounts(line)
    warn = ' class="warnColor"' if line.key == 'unassigned' and any(line.values.values()) else ''
    row = group_row(key, label, values, bool(accounts), row_class=warn)
    for account in accounts:
        row += account_row(key, f'<td>{_esc(account_label(account))}</td>{numbers(cells(report, account.values))}')
    return row


def _table(report: LiquidityReport) -> str:
    s = block_heads(report, block_size(report), column_labels(report))
    for line in report.lines:
        if visible(report, line):
            s += _line_rows(report, line)
    return s + '</tbody></table>'


def _reconciliation(report: LiquidityReport) -> str:
    """Der Satz zur Abstimmung unter der Tabelle: Die Überleitung geht auf – oder die Warnung, was „Nicht zugeordnet“ ist (und, wenn nötig, dass ein Rest
    unter einem halben Cent ein Rundungsrest ist). Dazu, wenn Überträge dastehen, der Satz, warum sie nicht enthalten sind."""
    s = ''
    if balanced(report):
        s += f'<p class="hint">{_esc(BALANCED_TEXT)}</p>'
    else:
        s += f'<p class="warnColor">{_esc(UNBALANCED_TEXT)}</p><p class="hint">{_esc(UNASSIGNED_TEXT)}</p>'
        if rounding_remainder(report):
            s += f'<p class="hint">{_esc(ROUNDING_TEXT)}</p>'
    if visible(report, report.line('memo_transfers')):
        s += f'<p class="hint">{_esc(TRANSFER_TEXT)}</p>'
    return s


def PageLiquidity(db: Database, query: BwaQuery, date_from: str | None = None, date_to: str | None = None, today=None) -> str:
    """Die Seite zu einem Monat und einer Darstellung (``query``); ``date_from``/``date_to`` ist der gemeinsame Zeitraum der Menüzeile
    (ohne ihn der Monat der Abfrage), ``today`` bestimmt dort das laufende Jahr."""
    date_from, date_to = report_period(query.year, query.month, date_from, date_to)
    report = db.get_liquidity(query.year, query.month, query.variant)
    s = Header1('bwa')
    s += Header2(reports_submenu('liquiditaet'))
    s += Header3(reports_period_row('/liquiditaet', date_from, date_to, today, query.variant))
    s += '<div class="rectRounded">'
    s += f'<h3>{_esc(TITLE)} – {_esc(month_label(query.year, query.month))}</h3>'
    s += f'<p class="hint">{_esc(HINT_TEXT)} {_esc(SIGN_TEXT)}</p>'
    s += f'<p class="hint">{_esc(METHOD_TEXT)}</p>'
    s += ('<div class="rowWithObjects">' + file_buttons('pdf') + ACCOUNTS_BOX + TOGGLE_ALL_BUTTON
          + choice_form('/liquiditaet', date_from, date_to, 'Darstellung', 'variant', VARIANT_LABELS, query.variant) + '</div>')
    s += f'<div class="splitScroll">{_table(report)}</div>'          # in einem schmalen Fenster rollt die Tabelle in sich
    s += _reconciliation(report)
    s += '</div>'
    s += report_script(pdf=f'/liquiditaet/pdf?year={query.year}&month={query.month}&variant={query.variant}')
    s += Footer()
    return s
