# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""
Der gemeinsame Rahmen der Berichts-PDFs (``pdf_bwa``, ``pdf_susa``, ``pdf_liquidity``, ``pdf_ustva``, ``pdf_euer``) und seine Bausteine.

``report_pdf`` baut den Bericht: Kopf (Titel, Firma, Zeitraum, Spaltenköpfe) und Fuß (Hinweis, „Seite n von m“) stehen auf jeder Seite, dazwischen
die Zeilen. Ein Block (eine Zeile mit ihren Konten, eine Gruppe, der Textblock) wird nicht geteilt, solange er auf eine Seite passt
(``page_layout``). Maße und Papier nennt ein ``Sheet``; ein Bericht bringt nur seine Blöcke, seine Spaltenköpfe und das Zeichnen einer Zeile mit.
Nichts wird auf die Platte geschrieben.

Dazu Text bereinigen und messen, auf eine Breite kürzen oder umbrechen, eine Textzelle an absoluter Position, eine Linie: reine Funktionen ohne
Zustand. Text steht immer als ``1 0 0 1 x y Tm (…) Tj``, gemessen mit den Breiten der eingebetteten Schrift (``info_width``, fetter Text mit
denen der Helvetica-Bold-Tabelle) – nur so liegen Beträge rechtsbündig auf einer Kante.
"""
import datetime
from typing import NamedTuple

from .pdf_core import build_multi_page_pdf, escape_pdf_string
from .pdf_text import info_lines, info_width, printed_text, text_width

MAX_LABEL_CHARS = 200              # so viele Zeichen eines Namens werden höchstens betrachtet
MAX_TEXT_LINES = 40                # so viele Zeilen druckt ein einzelner Hinweis oder Erläuterungstext höchstens (danach „…“)


class Sheet(NamedTuple):
    """Die Maße eines Berichts in pt, y von unten."""
    size: tuple[int, int]
    left: int
    right: int
    title_y: int
    company_y: int
    period_y: int
    columns_y: int                 # Spaltenköpfe
    header_line_y: int
    top: int                       # Y der ersten Zeile
    bottom: int                    # keine Zeile darunter
    row_height: int
    row_size: float                # Schriftgrad der Zeilen
    account_size: float            # … der Konten unter einer Zeile
    text_size: float               # … der Erläuterungen
    sum_rise: int                  # die Linie über einer Summenzeile liegt so weit über deren Grundlinie
    footer_y: int                  # letzte Hinweiszeile und „Seite n von m“

    @property
    def lines(self) -> int:
        """Zeilen je Seite."""
        return (self.top - self.bottom) // self.row_height + 1

    @property
    def width(self) -> int:
        return self.right - self.left


LANDSCAPE = Sheet(size=(842, 595), left=36, right=806, title_y=560, company_y=544, period_y=531, columns_y=499, header_line_y=495, top=484, bottom=48,
                  row_height=11, row_size=7.5, account_size=7, text_size=7.5, sum_rise=8, footer_y=28)
PORTRAIT = Sheet(size=(595, 842), left=50, right=545, title_y=800, company_y=784, period_y=771, columns_y=750, header_line_y=746, top=732, bottom=64,
                 row_height=12, row_size=8, account_size=7, text_size=7, sum_rise=9, footer_y=35)
FOOTER_LINE = 9                    # Abstand zweier Hinweiszeilen im Fuß


def clean(text) -> str:
    """Ein Text, wie er im PDF steht (``printed_text``), auf einer Zeile: Leerraum am Rand fällt weg, in der Mitte zählt er einmal."""
    return ' '.join(printed_text(text).split())


def width(text: str, size: float, font: str) -> float:
    """Breite eines gedruckten Textes in pt: fett (``/F2``) mit der Helvetica-Bold-Tabelle, sonst mit der eingebetteten Schrift."""
    return text_width(text, size, '/F2') if font == '/F2' else info_width(text, size)


def fit(text, max_width: float, size: float, max_chars: int = MAX_LABEL_CHARS) -> str:
    """Der Text auf ``max_width`` pt gekürzt (mit „…“), ohne Steuerzeichen. Die Laufzeit hängt nicht von der Länge des Namens ab:
    betrachtet werden höchstens ``max_chars`` Zeichen."""
    raw = str(text if text is not None else '')
    cleaned = clean(raw[:max_chars])
    if len(raw) <= max_chars and info_width(cleaned, size) <= max_width:
        return cleaned
    reserve = info_width('…', size)
    kept, used = 0, 0.0
    for index, char in enumerate(cleaned):
        used += info_width(char, size)
        if used + reserve > max_width:
            break
        kept = index + 1
    return cleaned[:kept].rstrip() + '…'


def wrap(text, max_width: float, size: float, max_lines: int = 200) -> list[str]:
    """Der Text in Zeilen von höchstens ``max_width`` pt: gierig am Wortrand, ein Wort, das allein nicht passt, mitten im Wort
    geteilt; Leerraum und Steuerzeichen zählen als ein Leerzeichen. Nach ``max_lines`` Zeilen ist Schluss, die letzte endet dann mit „…“ –
    nichts fällt weg, ohne dass man es sieht. Ein leerer Text hat keine Zeile. Gemessen wird der Text, wie er gedruckt wird."""
    return info_lines(clean(text), max_width, size, max_lines)


def text_lines(sheet: Sheet, text: str) -> list[str]:
    """Ein Hinweis oder eine Erläuterung, umbrochen auf die ganze Breite des Berichts, höchstens ``MAX_TEXT_LINES`` Zeilen."""
    return wrap(text, sheet.width, sheet.text_size, MAX_TEXT_LINES)


def cell(x: float, y: float, text, font: str, size: float, right: bool = False, gray: bool = False) -> list[str]:
    """Eine Textzelle an absoluter Position; ``right``: ``x`` ist die rechte Kante des Textes, ``gray``: grauer Text."""
    printed = clean(text)
    if right:
        x -= width(printed, size, font)
    ops = ['0.5 g'] if gray else []
    ops.append(f'{font} {size:g} Tf')
    ops.append(f'1 0 0 1 {x:.1f} {y:.1f} Tm ({escape_pdf_string(printed)}) Tj')
    if gray:
        ops.append('0 g')
    return ops


def centered(left: float, right: float, y: float, text, font: str, size: float) -> list[str]:
    """Eine Textzelle mittig zwischen zwei Kanten: die Überschrift über den Wertspalten eines Blocks."""
    printed = clean(text)
    return cell((left + right) / 2 - width(printed, size, font) / 2, y, printed, font, size)


def hline(y: float, left: float, right: float) -> str:
    """Eine dünne Linie von ``left`` bis ``right`` – wird nach dem Textobjekt gezeichnet."""
    return f'q 0.5 w {left:.1f} {y:.1f} m {right:.1f} {y:.1f} l S Q'


def page_layout(block_heights, lines_per_page: int) -> list[list[int]]:
    """Die Höhen (in Zeilen) der Blöcke auf die Seiten verteilen: je Seite die Zeilenzahlen der Blockstücke, die auf ihr stehen
    (mindestens eine Seite). Ein Block wird nicht geteilt, solange er auf eine Seite passt; passt er auf die Restseite nicht
    mehr, beginnt er auf der nächsten. Ein Block, der länger ist als eine Seite, beginnt auf einer neuen Seite und läuft dann
    über so viele, wie er braucht. Keine Seite hat mehr als ``lines_per_page`` Zeilen."""
    pages: list[list[int]] = [[]]
    used = 0
    for height in block_heights:
        height = max(1, int(height))
        if height <= lines_per_page:
            if used + height > lines_per_page:
                pages.append([])
                used = 0
            pages[-1].append(height)
            used += height
            continue
        if used:
            pages.append([])
        while height > lines_per_page:
            pages[-1].append(lines_per_page)
            pages.append([])
            height -= lines_per_page
        pages[-1].append(height)
        used = height
    return pages


def report_pdf(sheet: Sheet, blocks, heads: list[str], draw_row, *, title: str, period: str, footer: tuple[str, ...], company: str,
               created: datetime.date) -> bytes:
    """Ein Bericht als PDF (PDF/A-3b). ``blocks``: Listen von Zeilen mit ``kind`` und ``label``; ``heads``: die Spaltenköpfe (``cell``); ``draw_row(Zeile, y)``
    liefert die Zellen einer Zeile. Drei Arten zeichnet der Rahmen selbst: ``text`` (eine Zeile Erläuterung, grau) und ``bold`` (deren Überschrift) über
    die ganze Breite, und über jede ``sum`` eine Linie. ``footer``: die Hinweiszeilen, die letzte neben „Seite n von m“ (nur bei mehreren Seiten).
    ``company`` (der erste eigene Kontakt, sonst leer) steht im Kopf und als Autor, ``created`` als „Erstellt am“."""
    layout = page_layout([len(block) for block in blocks], sheet.lines)
    rows = iter([row for block in blocks for row in block])
    head = cell(sheet.left, sheet.title_y, title, '/F2', 14)
    if company:
        head += cell(sheet.left, sheet.company_y, fit(company, sheet.width, 10), '/F1', 10)
    head += cell(sheet.left, sheet.period_y, period, '/F1', 9)
    head += cell(sheet.right, sheet.period_y, f'Erstellt am {created.strftime("%d.%m.%Y")}', '/F1', 9, right=True)
    foot = []
    for above, text in zip(reversed(range(len(footer))), footer):
        foot += cell(sheet.left, sheet.footer_y + above * FOOTER_LINE, text, '/F1', 7, gray=True)
    pages = []
    for number, heights in enumerate(layout, start=1):
        ops, lines = ['BT', *head, *heads], [hline(sheet.header_line_y, sheet.left, sheet.right)]
        for y, row in zip(range(sheet.top, sheet.top - sum(heights) * sheet.row_height, -sheet.row_height), rows):
            if row.kind not in ('text', 'bold'):
                ops += draw_row(row, y)
            elif row.label:
                ops += cell(sheet.left, y, row.label, '/F2' if row.kind == 'bold' else '/F1', sheet.text_size, gray=row.kind == 'text')
            if row.kind == 'sum':
                lines.append(hline(y + sheet.sum_rise, sheet.left, sheet.right))
        ops += foot
        if len(layout) > 1:
            ops += cell(sheet.right, sheet.footer_y, f'Seite {number} von {len(layout)}', '/F1', 7, right=True)
        pages.append([*ops, 'ET', *lines])
    return build_multi_page_pdf(pages, page_size=sheet.size, title=title, author=company or '')
