# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
PDF der Liquiditätsrechnung (A4 quer, mehrseitig).

Die Seite (``server/pages_liquidity.py``) und das PDF lesen denselben Bericht (``db.liquidity.LiquidityReport``) und dieselben Regeln für Spalten,
Format und Sichtbarkeit (``db.liquidity``); hier steht nur das Layout. Quer, weil im Vorjahresvergleich neun Spalten – die Bezeichnung und je Block vier
Werte – nur so lesbar nebeneinander stehen; in der Darstellung „Monat und Jahr“ sind es zwei breite Wertspalten am rechten Rand.

Kopf, Fuß, Seitenverteilung und Schrift kommen aus ``pdf_table.report_pdf``. Eine Zeile und ihre Konten bilden einen Block; hinter der Tabelle steht ein
Textblock mit dem Satz zur Abstimmung und den festen Erläuterungen.
"""
import datetime
from typing import NamedTuple

from db.bwa import block_headers, period_line, visible_accounts
from db.liquidity import (BALANCED_TEXT, HINT_TEXT, MEMO, METHOD_TEXT, RESULT, ROUNDING_TEXT, SIGN_TEXT, SUM, TITLE, TRANSFER_TEXT,
                          UNASSIGNED_TEXT, UNBALANCED_TEXT, LiquidityReport, account_label, balanced, block_size, cells, column_labels,
                          columns, line_label, rounding_remainder, visible)
from .pdf_table import LANDSCAPE as SHEET, cell, centered, fit, report_pdf, text_lines

LABEL_RIGHT = 290                  # Vorjahresvergleich: rechts davon beginnen die acht Wertspalten
COLUMN_COUNT = 8
YEAR_COLUMN_WIDTH = 120            # „Monat und Jahr“: zwei Wertspalten dieser Breite am rechten Rand
LABEL_GAP = 8                      # zwischen dem Ende einer Bezeichnung und der ersten Wertspalte bleibt mindestens so viel frei
ACCOUNT_X = 48                     # Konten sind eingerückt
ACCOUNT_RESERVE = 52               # Konten werden auf label_right − ACCOUNT_RESERVE pt gekürzt
BLOCK_HEADER_Y = 510


class Row(NamedTuple):
    """Eine Zeile: ``kind`` ist ``group`` (eine Zeile mit Wert), ``sum`` (Zwischensumme und Ergebnis), ``memo`` (nachrichtlich, grau), ``account``,
    ``bold`` und ``text`` (Zeilen des Textblocks: der Satz zur Abstimmung bzw. die grauen Erläuterungen)."""
    kind: str
    label: str
    values: list


def label_right(count: int) -> float:
    """Rechts von dieser Kante beginnen die ``count`` Wertspalten: bei acht ``LABEL_RIGHT``, sonst am rechten Rand ``YEAR_COLUMN_WIDTH`` breit."""
    return LABEL_RIGHT if count == COLUMN_COUNT else SHEET.right - count * YEAR_COLUMN_WIDTH


def column_edge(count: int, index: int) -> float:
    """Rechte Kante der Wertspalte ``index`` (bei ``index`` −1 die linke Kante der ersten Spalte)."""
    left = label_right(count)
    return left + (SHEET.right - left) / count * (index + 1)


def _text_rows(text: str, kind: str = 'text') -> list[Row]:
    """Ein Text, umbrochen auf die ganze Breite: eine Zeile je Umbruch."""
    return [Row(kind, line, []) for line in text_lines(SHEET, text)]


def _text_block(report: LiquidityReport) -> list[Row]:
    """Der Textblock hinter der Tabelle: der Satz zur Abstimmung (die Überleitung geht auf – oder nicht, mit der Erläuterung von „Nicht zugeordnet“ und
    bei Bedarf dem Rundungsrest), dann die festen Erläuterungen zum Rechenweg und zu den Überträgen."""
    block = [Row('text', '', [])]
    if balanced(report):
        block += _text_rows(BALANCED_TEXT, 'bold')
    else:
        block += _text_rows(UNBALANCED_TEXT, 'bold') + _text_rows(UNASSIGNED_TEXT)
        if rounding_remainder(report):
            block += _text_rows(ROUNDING_TEXT)
    block += _text_rows(SIGN_TEXT) + _text_rows(METHOD_TEXT)
    if visible(report, report.line('memo_transfers')):
        block += _text_rows(TRANSFER_TEXT)
    return block


def _blocks(report: LiquidityReport, with_accounts: bool) -> list[list[Row]]:
    """Die Blöcke der Tabelle: eine Zeile mit ihren Konten (auf Wunsch), danach der Textblock."""
    blocks = []
    for line in report.lines:
        if not visible(report, line):
            continue
        kind = 'sum' if line.kind in (SUM, RESULT) else 'memo' if line.kind == MEMO else 'group'
        block = [Row(kind, line_label(report, line), cells(report, line.values))]
        if with_accounts:
            for account in visible_accounts(line):
                block.append(Row('account', account_label(account), cells(report, account.values)))
        blocks.append(block)
    blocks.append(_text_block(report))
    return blocks


def _heads(report: LiquidityReport) -> list[str]:
    """Die Blocküberschriften, mittig über den Wertspalten ihres Blocks (rechtsbündig stünden sie nur über der letzten), und die Spaltenköpfe."""
    count, per_block, ops = len(columns(report)), block_size(report), []
    for block, heading in enumerate(block_headers(report)):
        ops += centered(column_edge(count, per_block * block - 1), column_edge(count, per_block * block + per_block - 1), BLOCK_HEADER_Y, heading, '/F2', 8)
    ops += cell(SHEET.left, SHEET.columns_y, 'Position', '/F2', 7)
    for index, label in enumerate(column_labels(report)):
        ops += cell(column_edge(count, index), SHEET.columns_y, label, '/F2', 7, right=True)
    return ops


def _draw_row(row: Row, y: int) -> list[str]:
    count, account = len(row.values), row.kind == 'account'
    font, size, gray = '/F2' if row.kind == 'sum' else '/F1', SHEET.account_size if account else SHEET.row_size, row.kind in ('account', 'memo')
    left, room = (ACCOUNT_X, ACCOUNT_RESERVE) if account else (SHEET.left, LABEL_GAP + SHEET.left)
    ops = cell(left, y, fit(row.label, label_right(count) - room, size), font, size, gray=gray)
    for index, text in enumerate(row.values):
        if text:
            ops += cell(column_edge(count, index), y, text, font, size, right=True, gray=gray)
    return ops


def generate_liquidity_pdf(report: LiquidityReport, with_accounts: bool, company: str, created: datetime.date) -> bytes:
    """Das PDF eines Berichts als Bytes (``pdf_table.report_pdf``). ``with_accounts`` druckt unter jeder Zeile ihre Konten."""
    return report_pdf(SHEET, _blocks(report, with_accounts), _heads(report), _draw_row, title=TITLE, period=period_line(report), footer=(HINT_TEXT,),
                      company=company, created=created)
