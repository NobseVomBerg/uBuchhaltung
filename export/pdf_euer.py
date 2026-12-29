# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
PDF der Einnahmenüberschussrechnung (A4 hoch, mehrseitig).

Die Seite (``server/pages_euer.py``), der Kasten des Dashboards und das PDF zeigen dieselbe Aufbereitung (``db.euer.EuerStatement``);
hier steht nur das Layout. Kein amtliches Formular: Die Zeilen sind die Konten der EÜR mit ihrem Saldo, in drei Abschnitten
(Einnahmen, Ausgaben, „Sonstige Ausgaben“ ohne Wirkung auf das Ergebnis); das Ergebnis steht zwischen den Ausgaben und den „Sonstigen“.

Kopf, Fuß, Seitenverteilung und Schrift kommen aus ``pdf_table.report_pdf``. Ein Abschnitt (Überschrift, Konten, Summe) bildet einen Block, das
Ergebnis einen eigenen.
"""
import datetime
from typing import NamedTuple

from db.bwa import format_amount
from db.euer import (COLUMN_ACCOUNT, COLUMN_AMOUNT, COLUMN_NAME, EUER_FOOTER, EUER_PERIOD_LINE, EUER_TITLE, EXPENSE_HEADING,
                     EXPENSE_SUM_LABEL, INCOME_HEADING, INCOME_SUM_LABEL, OTHER_HEADING, OTHER_SUM_LABEL, RESULT_LABEL,
                     EuerStatement, german_date)
from .pdf_table import PORTRAIT as SHEET, cell, fit, report_pdf

NAME_X = 100                       # die Bezeichnung beginnt hier, die Nummer steht am linken Rand
AMOUNT_RESERVE = 100               # Platz für den Betrag rechts
NAME_WIDTH = SHEET.right - AMOUNT_RESERVE - NAME_X          # Namen werden auf diese Breite gekürzt


class Row(NamedTuple):
    """Eine Zeile der Tabelle: ``kind`` ist ``heading``, ``account`` oder ``sum`` (auch das Ergebnis); ``number`` und ``amount`` bleiben
    leer, wo es sie nicht gibt."""
    kind: str
    number: str
    label: str
    amount: str


def _section(heading: str, lines, sum_label: str, total: int) -> list[Row]:
    rows = [Row('heading', '', heading, '')]
    rows += [Row('account', str(line.number), line.name, format_amount(line.minor)) for line in lines]
    rows.append(Row('sum', '', sum_label, format_amount(total)))
    return rows


def _blocks(statement: EuerStatement) -> list[list[Row]]:
    """Die Blöcke der Tabelle: Einnahmen, Ausgaben, das Ergebnis und die „Sonstigen Ausgaben“, die nicht im Ergebnis stehen."""
    return [_section(INCOME_HEADING, statement.income, INCOME_SUM_LABEL, statement.income_sum),
            _section(EXPENSE_HEADING, statement.expense, EXPENSE_SUM_LABEL, statement.expense_sum),
            [Row('sum', '', RESULT_LABEL, format_amount(statement.result))],
            _section(OTHER_HEADING, statement.other, OTHER_SUM_LABEL, statement.other_sum)]


def _heads() -> list[str]:
    return (cell(SHEET.left, SHEET.columns_y, COLUMN_ACCOUNT, '/F2', SHEET.row_size) + cell(NAME_X, SHEET.columns_y, COLUMN_NAME, '/F2', SHEET.row_size)
            + cell(SHEET.right, SHEET.columns_y, COLUMN_AMOUNT, '/F2', SHEET.row_size, right=True))


def _draw_row(row: Row, y: int) -> list[str]:
    account = row.kind == 'account'
    font, size = '/F1' if account else '/F2', SHEET.row_size
    ops = cell(SHEET.left, y, row.number if account else row.label, font, size)
    name = fit(row.label, NAME_WIDTH, size) if account else ''
    if name:                                                      # ein Konto ohne Namen druckt nur Nummer und Betrag
        ops += cell(NAME_X, y, name, font, size)
    if row.amount:
        ops += cell(SHEET.right, y, row.amount, font, size, right=True)
    return ops


def generate_euer_pdf(statement: EuerStatement, date_from: str, date_to: str, company: str, created: datetime.date) -> bytes:
    """Das PDF einer EÜR als Bytes (``pdf_table.report_pdf``). ``date_from`` und ``date_to`` sind geprüfte ISO-Daten."""
    period = EUER_PERIOD_LINE.format(von=german_date(date_from), bis=german_date(date_to))
    return report_pdf(SHEET, _blocks(statement), _heads(), _draw_row, title=EUER_TITLE, period=period, footer=EUER_FOOTER, company=company, created=created)
