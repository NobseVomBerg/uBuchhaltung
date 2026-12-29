# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
PDF der Summen- und Saldenliste (A4 quer, mehrseitig).

Die Seite (``server/pages_susa.py``) und das PDF lesen denselben Bericht (``db.susa.SusaReport``) und dieselben Regeln für Spalten, Format und
Sichtbarkeit (``db.susa``); hier steht nur das Layout. Quer, weil acht Spalten – Konto, Bezeichnung und sechs Werte – nur so lesbar nebeneinander
stehen. Der Abgleich mit den Bankbewegungen steht nur auf der Seite.

Kopf, Fuß, Seitenverteilung und Schrift kommen aus ``pdf_table.report_pdf``. Eine Gruppe (Überschrift, Konten, Summe) bildet einen Block, die
Gesamtsumme einen eigenen, danach folgt ein Textblock mit den Hinweisen zu den Buchungen und den festen Erläuterungen.
"""
import datetime
from typing import NamedTuple

from db.euer import german_date
from db.susa import (COLUMN_ACCOUNT, COLUMN_LABELS, COLUMN_NAME, EUER_DIFF_TEXT, NOT_POSTED_TEXT, NOTICES_HEADING, OPENING_TEXT, SALDO_TEXT,
                     SUM_LABEL, SUSA_FOOTER, SUSA_HINT_TEXT, TAX_TEXT, TITLE, TOTAL_GROUP, TRANSFER_TEXT, SusaReport, block_headers, cells,
                     notice_text, visible_accounts, visible_groups)
from .pdf_table import LANDSCAPE as SHEET, cell, centered, fit, report_pdf, text_lines

NAME_X = 80                        # die Bezeichnung beginnt hier, die Nummer steht am linken Rand
LABEL_RIGHT = 300                  # rechts davon beginnen die Wertspalten
COLUMN_COUNT = 6
COLUMN_WIDTH = (SHEET.right - LABEL_RIGHT) / COLUMN_COUNT
NAME_RESERVE = 6                   # Bezeichnungen werden auf LABEL_RIGHT − NAME_RESERVE − NAME_X pt gekürzt
BLOCK_HEADER_Y = 510


class Row(NamedTuple):
    """Eine Zeile der Tabelle: ``kind`` ist ``heading`` (Gruppenüberschrift), ``account``, ``virtual`` (ein Konto ohne Nummer), ``sum`` (auch die
    Gesamtsumme) oder ``text`` (eine Zeile des Textblocks, ``bold``: die Überschrift)."""
    kind: str
    number: str
    label: str
    values: list


def _column_edge(index: int) -> float:
    """Rechte Kante der Wertspalte ``index`` (0 bis 5)."""
    return LABEL_RIGHT + COLUMN_WIDTH * (index + 1)


def _text_rows(text: str, prefix: str = '') -> list[Row]:
    """Ein Text, umbrochen auf die ganze Breite: eine Zeile je Umbruch, die erste mit ``prefix``."""
    return [Row('text', '', line, []) for line in text_lines(SHEET, prefix + text)]


def _blocks(report: SusaReport) -> list[list[Row]]:
    """Die Blöcke der Tabelle: eine Gruppe mit ihren Konten und ihrer Summe, die Gesamtsumme und der Textblock."""
    empty = [''] * COLUMN_COUNT
    blocks = []
    for group in visible_groups(report):
        block = [Row('heading', '', group.group.label, empty)]
        for account in visible_accounts(group):
            block.append(Row('virtual' if account.virtual else 'account', '' if account.virtual else str(account.number), account.name,
                             cells(account, False)))
        block.append(Row('sum', '', SUM_LABEL.format(gruppe=group.group.label), cells(group, True)))
        blocks.append(block)
    blocks.append([Row('sum', '', TOTAL_GROUP.label, cells(report.total, True))])

    until = german_date(report.periods['month'][1])
    text: list[Row] = []
    if report.notices:
        text.append(Row('bold', '', NOTICES_HEADING.format(datum=until), []))
        for notice in report.notices:
            text += _text_rows(notice_text(notice), prefix='– ')
        text.append(Row('text', '', '', []))
    for paragraph in (SUSA_HINT_TEXT + ' ' + SALDO_TEXT, OPENING_TEXT, NOT_POSTED_TEXT, TRANSFER_TEXT, TAX_TEXT, EUER_DIFF_TEXT):
        text += _text_rows(paragraph)
    blocks.append(text)
    return blocks


def period_line(report: SusaReport) -> str:
    """Die Zeile unter dem Titel: der Monat und aufgelaufen, mit den Daten."""
    month_from, month_to = report.periods['month']
    year_from = report.periods['ytd'][0]
    return f'Zeitraum: {german_date(month_from)} bis {german_date(month_to)} · aufgelaufen seit {german_date(year_from)}'


def _heads(report: SusaReport) -> list[str]:
    """Die Blocküberschriften, mittig über ihren zwei Wertspalten (Soll und Haben), und die Spaltenköpfe."""
    ops = []
    for block, heading in enumerate(block_headers(report.year, report.month)):
        ops += centered(_column_edge(2 * block), _column_edge(2 * block + 2), BLOCK_HEADER_Y, heading, '/F2', 8)
    ops += cell(SHEET.left, SHEET.columns_y, COLUMN_ACCOUNT, '/F2', 7) + cell(NAME_X, SHEET.columns_y, COLUMN_NAME, '/F2', 7)
    for index, label in enumerate(COLUMN_LABELS):
        ops += cell(_column_edge(index), SHEET.columns_y, label, '/F2', 7, right=True)
    return ops


def _draw_row(row: Row, y: int) -> list[str]:
    account = row.kind in ('account', 'virtual')
    font, size, left = ('/F1', SHEET.account_size, NAME_X) if account else ('/F2', SHEET.row_size, SHEET.left)
    ops = cell(SHEET.left, y, row.number, font, size) if row.number else []
    label = fit(row.label, LABEL_RIGHT - NAME_RESERVE - left, size)
    if label or not account:                                       # ein Konto ohne Namen druckt nur Nummer und Werte
        ops += cell(left, y, label, font, size, gray=row.kind == 'virtual')
    for index, text in enumerate(row.values):
        if text:
            ops += cell(_column_edge(index), y, text, font, size, right=True)
    return ops


def generate_susa_pdf(report: SusaReport, company: str, created: datetime.date) -> bytes:
    """Das PDF einer Summen- und Saldenliste als Bytes (``pdf_table.report_pdf``)."""
    return report_pdf(SHEET, _blocks(report), _heads(report), _draw_row, title=TITLE, period=period_line(report), footer=(SUSA_FOOTER,), company=company,
                      created=created)
