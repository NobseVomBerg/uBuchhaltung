# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
PDF der betriebswirtschaftlichen Auswertung (A4 quer, mehrseitig).

Die Seite (``server/pages_bwa.py``) und das PDF lesen denselben Bericht (``db.bwa.BwaReport``) und dieselben Regeln für
Spalten, Anteile, Format und Sichtbarkeit (``db.bwa``); hier steht nur das Layout. Quer, weil neun Spalten – die Bezeichnung und
je Block vier Werte – nur so lesbar nebeneinander stehen.

Kopf, Fuß, Seitenverteilung und Schrift kommen aus ``pdf_table.report_pdf``; eine Zeile und ihre Konten bilden einen Block.
"""
import datetime
from typing import NamedTuple

from db.bwa import (HINT_TEXT, OUTSIDE_HEADING, TITLE, BwaReport, block_headers, cells, column_labels, period_line,
                    visible, visible_accounts)
from .pdf_table import LANDSCAPE as SHEET, cell, centered, fit, report_pdf

LABEL_RIGHT = 290                  # rechts davon beginnen die Wertspalten
COLUMN_COUNT = 8
COLUMN_WIDTH = (SHEET.right - LABEL_RIGHT) / COLUMN_COUNT
ACCOUNT_X = 48                     # Konten sind eingerückt
ACCOUNT_RESERVE = 52               # Konten werden auf LABEL_RIGHT − ACCOUNT_RESERVE pt gekürzt
BLOCK_HEADER_Y = 510


class Row(NamedTuple):
    """Eine Zeile der Tabelle: ``kind`` ist ``group``, ``sum`` (auch das Ergebnis), ``account`` oder ``heading``."""
    kind: str
    label: str
    values: list


def _column_edge(index: int) -> float:
    """Rechte Kante der Wertspalte ``index`` (0 bis 7)."""
    return LABEL_RIGHT + COLUMN_WIDTH * (index + 1)


def _blocks(report: BwaReport, with_accounts: bool) -> list[list[Row]]:
    """Die Blöcke der Tabelle: eine Zeile mit ihren Konten (auf Wunsch); der Block „nicht im Ergebnis“ beginnt mit seiner Überschrift."""
    blocks = []
    for line in report.lines + [report.outside]:
        if not visible(report, line):
            continue
        kind = 'group' if line.kind == 'group' else 'sum'
        block = [Row('heading', OUTSIDE_HEADING, [''] * COLUMN_COUNT)] if line is report.outside else []
        block.append(Row(kind, line.label, cells(report, line, line.values)))
        if with_accounts:
            for account in visible_accounts(line):
                label = f'{account.number} {account.name}' if account.name else str(account.number)
                block.append(Row('account', label, cells(report, line, account.values)))
        blocks.append(block)
    return blocks


def _heads(report: BwaReport) -> list[str]:
    """Die Blocküberschriften, mittig über ihren vier Wertspalten (rechtsbündig stünden sie nur über der letzten), und die Spaltenköpfe."""
    ops = []
    for block, heading in enumerate(block_headers(report)):
        ops += centered(_column_edge(4 * block - 1), _column_edge(4 * block + 3), BLOCK_HEADER_Y, heading, '/F2', 8)
    ops += cell(SHEET.left, SHEET.columns_y, 'Position', '/F2', 7)
    for index, label in enumerate(column_labels(report, short=True)):
        ops += cell(_column_edge(index), SHEET.columns_y, label, '/F2', 7, right=True)
    return ops


def _draw_row(row: Row, y: int) -> list[str]:
    gray = row.kind == 'account'
    font, size = '/F2' if row.kind in ('sum', 'heading') else '/F1', SHEET.account_size if gray else SHEET.row_size
    if gray:
        ops = cell(ACCOUNT_X, y, fit(row.label, LABEL_RIGHT - ACCOUNT_RESERVE, size), font, size, gray=True)
    else:
        ops = cell(SHEET.left, y, row.label, font, size)
    for index, text in enumerate(row.values):
        if text:
            ops += cell(_column_edge(index), y, text, font, size, right=True, gray=gray)
    return ops


def generate_bwa_pdf(report: BwaReport, with_accounts: bool, company: str, created: datetime.date) -> bytes:
    """Das PDF eines Berichts als Bytes (``pdf_table.report_pdf``). ``with_accounts`` druckt unter jeder Zeile ihre Konten."""
    return report_pdf(SHEET, _blocks(report, with_accounts), _heads(report), _draw_row, title=TITLE, period=period_line(report), footer=(HINT_TEXT,),
                      company=company, created=created)
