# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
PDF der Umsatzsteuer-Voranmeldung (A4 hoch, mehrseitig).

Die Seite (``server/pages_ustva.py``) und das PDF lesen denselben Bericht (``db.ustva.UstvaReport``); hier steht nur das Layout. Kein amtliches Formular: Die
Zeilen sind die Kennzahlen 81, 86, 66 und 83 mit Bemessungsgrundlage, vollen Euro und Steuer (bei 81 und 86 so, wie der Vordruck sie aus den vollen Euro
rechnet; unter der Umsatzsteuer stehen die gebuchte Umsatzsteuer und die Rundungsdifferenz, die Konten zeigen die gebuchte Steuer), darunter die Abstimmung mit
der EÜR und alles, was die Seite keiner Kennzahl sicher zuordnet („Nicht zugeordnet“); hinter der Tabelle stehen die festen Erläuterungen.

Kopf, Fuß, Seitenverteilung und Schrift kommen aus ``pdf_table.report_pdf``. Eine Kennzahl mit ihren Konten bildet einen Block, ebenso die Abstimmung und
„Nicht zugeordnet“.
"""
import datetime
from typing import NamedTuple

from db.bwa import format_amount
from db.euer import german_date
from db.ustva import (COLUMN_BASE, COLUMN_KZ, COLUMN_LABEL, COLUMN_TAX, COLUMN_WHOLE, LABEL_83, LABEL_ROUNDING_DIFFERENCE, LABEL_VAT_BOOKED, LABEL_VAT_TOTAL,
                      RECON_COLUMNS, RECON_HEADING, UNASSIGNED_HEADING, UNASSIGNED_NONE_TEXT, UNASSIGNED_SUM_LABEL, UNBALANCED_LABEL, UNBOOKED_LABEL,
                      USTVA_DATE_TEXT, USTVA_FOOTER, USTVA_INPUT_ELSEWHERE_TEXT, USTVA_INPUT_SHIFT_TEXT, USTVA_NOT_SHOWN_TEXT, USTVA_PERIOD_LINE, USTVA_RECON_TEXT,
                      USTVA_ROUNDING_TEXT, USTVA_SIGN_TEXT, USTVA_TITLE, AccountLine, Figure, UstvaReport, account_label, format_recon, format_whole, input_elsewhere, period_label)
from .pdf_table import PORTRAIT as SHEET, cell, fit, report_pdf, text_lines, wrap

NAME_X = 78                        # die Bezeichnung beginnt hier, die Kennzahl steht am linken Rand
BASE_RIGHT = 405                   # rechte Kante der Bemessungsgrundlage (unter „Nicht zugeordnet“: Netto)
WHOLE_RIGHT = 470                  # rechte Kante der vollen Euro
ACCOUNT_INDENT = 8                 # Konten sind eingerückt
NAME_WIDTH = BASE_RIGHT - 80 - NAME_X          # Bezeichnungen werden auf diese Breite gekürzt (Konten) bzw. umbrochen (Gründe)


class Row(NamedTuple):
    """Eine Zeile der Tabelle: ``kind`` ist ``heading``, ``figure`` (eine Kennzahl oder ein Grund), ``cont`` (weitere Zeile einer umbrochenen Bezeichnung),
    ``account``, ``sum`` oder ``text`` (Erläuterung, grau, über die ganze Breite); ``kz``, ``base``, ``whole`` und ``tax`` bleiben leer, wo es sie nicht gibt."""
    kind: str
    kz: str
    label: str
    base: str
    whole: str
    tax: str


def _account_rows(lines: tuple[AccountLine, ...], with_base: bool, with_count: bool = False) -> list[Row]:
    rows = []
    for line in lines:
        label = f'{account_label(line)} ({line.count})' if with_count else account_label(line)
        rows.append(Row('account', '', label, format_amount(line.base) if with_base else '', '', format_amount(line.tax)))
    return rows


def _figure_block(figure: Figure, with_base: bool) -> list[Row]:
    """Eine Kennzahl und ihre Konten; in der Zeile der Kennzahl steht die Steuer des Vordrucks (``form_tax``), in den Zeilen der Konten die gebuchte Steuer. Ohne
    ``with_base`` (Kz 66) steht nur die Steuer da."""
    head = Row('figure', figure.kz, figure.label, format_amount(figure.base) if with_base else '', format_whole(figure.base) if with_base else '',
               format_amount(figure.form_tax))
    return [head] + _account_rows(figure.accounts, with_base)


def _text_rows(text: str) -> list[Row]:
    """Ein Text, umbrochen auf die ganze Breite: eine Zeile je Umbruch."""
    return [Row('text', '', line, '', '', '') for line in text_lines(SHEET, text)]


def _group_rows(label: str, base: str, whole: str, tax: str) -> list[Row]:
    """Eine Zeile mit einer Bezeichnung, die auf mehrere Zeilen laufen darf (sie kürzen hieße, die Anzahl am Ende zu verlieren)."""
    parts = wrap(label, NAME_WIDTH, SHEET.row_size) or ['']
    return [Row('figure', '', parts[0], base, whole, tax)] + [Row('cont', '', part, '', '', '') for part in parts[1:]]


def _blocks(report: UstvaReport) -> list[list[Row]]:
    """Die Blöcke der Tabelle: 81 und 86 mit der Umsatzsteuer, darunter die gebuchte Umsatzsteuer und die Rundungsdifferenz (immer da), 66 mit der Vorauszahlung
    (Kz 83), die Abstimmung (die gebuchte Steuer, die beiden Verschiebungen der Vorsteuer, die EÜR, die Abweichung), „Nicht zugeordnet“ und die Erläuterungen – dazu, wenn es
    Vorsteuer gibt, deren Zahlung in einem anderen Zeitraum liegt, der Hinweis mit Zahl und Vorsteuer, und – wenn Sätze unter ``input_other_period`` stehen – der Hinweis auf die Vorsteuer, die in einem
    anderen Zeitraum zählt."""
    figure_81, figure_86 = report.figures
    first = (_figure_block(figure_81, True) + _figure_block(figure_86, True)
             + [Row('sum', '', LABEL_VAT_TOTAL, '', '', format_amount(report.form_vat_total)),
                Row('figure', '', LABEL_VAT_BOOKED, '', '', format_amount(report.vat_total)),
                Row('figure', '', LABEL_ROUNDING_DIFFERENCE, '', '', format_amount(report.rounding_difference))])
    second = _figure_block(report.input_tax, False) + [Row('sum', '83', LABEL_83, '', '', format_amount(report.prepayment))]
    recon = [Row('heading', '', RECON_HEADING, '', '', ''),
             Row('figure', '', RECON_COLUMNS[0], '', '', format_recon(report.recon_page)),
             Row('figure', '', RECON_COLUMNS[1], '', '', format_recon(report.input_shift_in)),
             Row('figure', '', RECON_COLUMNS[2], '', '', format_recon(report.input_shift_out)),
             Row('figure', '', RECON_COLUMNS[3], '', '', format_recon(report.recon_euer)),
             Row('sum', '', RECON_COLUMNS[4], '', '', format_recon(report.recon_difference))]
    unassigned = [Row('heading', '', UNASSIGNED_HEADING, '', '', '')]
    for group in report.unassigned:
        unassigned += _group_rows(f'{group.label} ({group.count})', format_amount(group.net), '', format_amount(group.tax))
        unassigned += _account_rows(group.accounts, True, True)
    if report.unbooked_count:
        unassigned += _group_rows(f'{UNBOOKED_LABEL} ({report.unbooked_count})', format_amount(report.unbooked_amount), '', '')
    if report.unbalanced_count:
        unassigned += _group_rows(f'{UNBALANCED_LABEL} ({report.unbalanced_count})', format_amount(report.unbalanced_amount), '', '')
    if not report.unassigned and not report.unbooked_count and not report.unbalanced_count:
        unassigned.append(Row('figure', '', UNASSIGNED_NONE_TEXT, '', '', ''))
    unassigned.append(Row('sum', '', UNASSIGNED_SUM_LABEL, format_amount(report.unassigned_net), '', format_amount(report.unassigned_tax)))
    notes = [Row('text', '', '', '', '', '')]
    texts = [USTVA_DATE_TEXT]
    if report.input_hint_count:
        texts.append(USTVA_INPUT_SHIFT_TEXT.format(count=report.input_hint_count, tax=format_amount(report.input_hint_tax)))
    elsewhere_count, elsewhere_tax = input_elsewhere(report)
    if elsewhere_count:
        texts.append(USTVA_INPUT_ELSEWHERE_TEXT.format(count=elsewhere_count, tax=format_amount(elsewhere_tax)))
    for text in texts + [USTVA_ROUNDING_TEXT, USTVA_NOT_SHOWN_TEXT, USTVA_SIGN_TEXT, USTVA_RECON_TEXT]:
        notes += _text_rows(text)
    return [first, second, recon, unassigned, notes]


def _heads() -> list[str]:
    ops = cell(SHEET.left, SHEET.columns_y, COLUMN_KZ, '/F2', SHEET.row_size) + cell(NAME_X, SHEET.columns_y, COLUMN_LABEL, '/F2', SHEET.row_size)
    for right, label in ((BASE_RIGHT, COLUMN_BASE), (WHOLE_RIGHT, COLUMN_WHOLE), (SHEET.right, COLUMN_TAX)):
        ops += cell(right, SHEET.columns_y, label, '/F2', SHEET.row_size, right=True)
    return ops


def _draw_row(row: Row, y: int) -> list[str]:
    if row.kind == 'heading':
        return cell(SHEET.left, y, row.label, '/F2', SHEET.row_size)
    account = row.kind == 'account'
    font, size, indent = '/F2' if row.kind == 'sum' else '/F1', SHEET.account_size if account else SHEET.row_size, ACCOUNT_INDENT if account else 0
    label = row.label if row.kind == 'cont' else fit(row.label, NAME_WIDTH - indent, size)
    ops = cell(SHEET.left, y, row.kz, font, size) if row.kz else []
    if label:                                                      # ein Konto ohne Namen druckt nur Nummer und Beträge
        ops += cell(NAME_X + indent, y, label, font, size, gray=account)
    for right, text in ((BASE_RIGHT, row.base), (WHOLE_RIGHT, row.whole), (SHEET.right, row.tax)):
        if text:
            ops += cell(right, y, text, font, size, right=True, gray=account)
    return ops


def generate_ustva_pdf(report: UstvaReport, company: str, created: datetime.date) -> bytes:
    """Das PDF einer Voranmeldung als Bytes (``pdf_table.report_pdf``)."""
    period = USTVA_PERIOD_LINE.format(von=german_date(report.date_from), bis=german_date(report.date_to),
                                      label=period_label(report.year, report.month, report.kind))
    return report_pdf(SHEET, _blocks(report), _heads(), _draw_row, title=USTVA_TITLE, period=period, footer=USTVA_FOOTER, company=company, created=created)
