# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Text im PDF: was gedruckt wird, wie breit es ist und wo es umbricht – die Bausteine aller PDF-Module, ohne Zustand und ohne Seitengeometrie.

Gedruckt wird in der eingebetteten Liberation Sans, kodiert als WinAnsi (cp1252). Ein Zeichen, das dort fehlt, die Schrift aber kennt (polnische, türkische,
griechische, kyrillische Namen, „≤“), steht als es selbst da: ``pdf_core`` setzt es mit einer zweiten Kodierung derselben Schrift. Nur was auch die Schrift nicht
kennt, wird „?“, und wer fragt, erfährt es (``missing``). Gemessen und umbrochen wird immer der gesetzte Text (``laid_text``), nie der eingegebene.
Ein Akzent, zu dem es keinen fertigen Buchstaben gibt („x̄“), bleibt ein eigenes Zeichen ohne Breite; wohin er rückt, sagt ``accent_shifts``.
"""
import functools
import math
import os
import re
import unicodedata

# Zeichen mit einem festen Ersatz: Aufzählungspunkte, Pfeile, Haken und Striche aus Office-Texten, Ligaturen aus kopierten PDF
_REPLACED = {
    **dict.fromkeys('\u25cf\u25aa\u25a0\u2023\u2043\u2219\u2756', '•'),
    '\u2192': '->', '\u2190': '<-', '\u2194': '<->', '\u21d2': '=>', **dict.fromkeys('\u2713\u2714', '+'), **dict.fromkeys('\u2717\u2718', 'x'),
    **dict.fromkeys('\u2010\u2011\u2012\u2015\u2212', '-'),
    '\ufb00': 'ff', '\ufb01': 'fi', '\ufb02': 'fl', '\ufb03': 'ffi', '\ufb04': 'ffl', '\ufb05': 'st', '\ufb06': 'st',
}
#: Was sich als WinAnsi schreiben lässt (ohne Steuerzeichen, weiches Trennzeichen und geschütztes Leerzeichen: sie druckt niemand als sie selbst)
WINANSI = frozenset(char for code in range(32, 256) for char in bytes([code]).decode('cp1252', 'ignore')) - set('\x7f\xad\xa0')


def _font_file(font):
    """Die eingebettete Schrift ``font`` (``pdfa.FONT_FILES``), offen zum Lesen."""
    from fontTools.ttLib import TTFont
    from . import pdfa
    return TTFont(os.path.join(os.path.dirname(os.path.abspath(pdfa.__file__)), 'fonts', pdfa.FONT_FILES[font][0]), lazy=True)


@functools.lru_cache(maxsize=3)
def glyph_widths(font='/F1'):
    """Breite jedes Zeichens der eingebetteten Schrift ``font`` in 1/1000 Geviert – aus der Schrift selbst. Das ist zugleich der Zeichenvorrat."""
    with _font_file(font) as file:
        units, metrics = file['head'].unitsPerEm, file['hmtx']
        return {chr(code): metrics[glyph][0] * 1000.0 / units for code, glyph in file.getBestCmap().items()}


@functools.lru_cache(maxsize=3)
def glyph_shapes(font='/F1'):
    """``(Bilder, Neigung)`` der Schrift: zu jedem Zeichen, das ein Bild hat (kein Leerzeichen), ``(Mitte, unten, oben)`` in 1/1000 Geviert ab der Stelle, an der es beginnt.
    ``Neigung``: so weit rückt die Kursive je Geviert Höhe nach rechts; die Mitte ist die auf der Grundlinie."""
    with _font_file(font) as file:
        scale, slant, shapes = 1000.0 / file['head'].unitsPerEm, math.tan(math.radians(-file['post'].italicAngle)), file['glyf']
        glyphs = {chr(code): shapes[glyph] for code, glyph in file.getBestCmap().items()}
        return {char: ((glyph.xMin + glyph.xMax - slant * (glyph.yMin + glyph.yMax)) / 2 * scale, glyph.yMin * scale, glyph.yMax * scale)
                for char, glyph in glyphs.items() if glyph.numberOfContours}, slant


def _printed(char):
    if char in WINANSI:
        return char
    if char in _REPLACED:
        return _REPLACED[char]
    if char.isspace():
        return ' '
    if unicodedata.category(char) == 'Cc':
        return ' '
    if unicodedata.category(char) == 'Cf' or '\ufe00' <= char <= '\ufe0f' or char == '\u034f':       # Formatzeichen (weiches Trennzeichen, Breite null, Variante eines Zeichens, Füllzeichen aus E-Mails): kein Browser zeigt sie
        return ''
    if unicodedata.bidirectional(char) in ('R', 'AL'):               # von rechts nach links: Zeichen für Zeichen gesetzt stünde das Wort verkehrt herum
        return '?'
    return char if char in glyph_widths() else '?'


class _Table(dict):
    """Übersetzung für ``str.translate``; jedes Zeichen wird einmal bestimmt."""

    def __init__(self, char_of):
        super().__init__()
        self.char_of = char_of

    def __missing__(self, code):
        self[code] = self.char_of(chr(code))
        return self[code]


_PRINTED = _Table(_printed)
_LAID = _Table(lambda char: char if _PRINTED[ord(char)] == '?' else _PRINTED[ord(char)])


def laid_text(text) -> str:
    """Der Text, wie er gesetzt wird: zerlegte Umlaute zusammengesetzt (NFC), jeder Leerraum und jedes Steuerzeichen ein Leerzeichen. Ein Zeichen, das die Schrift nicht
    kennt, steht noch als es selbst da – zum „?“ wird es erst auf der fertigen Seite (``printed_text``), und nur dort lässt es sich melden."""
    return unicodedata.normalize('NFC', str('' if text is None else text)).translate(_LAID)


def printed_text(text, missing=None) -> str:
    """Der Text, wie er im PDF steht: wie ``laid_text``, was die Schrift nicht kennt, als „?“. ``missing`` (Menge) sammelt diese Zeichen."""
    text = laid_text(text)
    if missing is not None:
        missing.update(char for char in set(text) if char != '?' and _PRINTED[ord(char)] == '?')
    return text.translate(_PRINTED)


#: So viel Luft lässt die Schrift bei ihren fertigen Buchstaben zwischen dem Buchstaben und dem Akzent („ā“, „ḇ“), in 1/1000 Geviert
_ACCENT_GAP = 60
#: So tief und so hoch reicht ein Akzent höchstens, in 1/1000 Geviert: Zwei übereinander haben Platz, noch mehr liefen in die Zeile darüber oder darunter
_ACCENT_ROOM = (-650, 1100)


def accent_shifts(base, accents, font='/F1'):
    """Wohin die Akzente ``accents`` (kombinierende Zeichen) zum Zeichen ``base`` gehören: je ``(nach rechts, nach oben)`` in 1/1000 Geviert ab der Stelle, an der es beginnt.
    Über oder unter seine Mitte, wie bei den fertigen Buchstaben der Schrift, mehrere übereinander, solange Platz ist (``_ACCENT_ROOM``). Was daneben gehört oder zwei Zeichen
    verbindet, kommt hinter das Zeichen, ebenso der Akzent eines Leerzeichens."""
    shapes, slant = glyph_shapes(font)
    behind = (_glyph_width(base, font), 0)
    if base not in shapes:
        return [behind] * len(accents)
    middle, bottom, top = shapes[base]
    shifts = []
    for accent in accents:
        place, (own_middle, own_bottom, own_top) = unicodedata.combining(accent), shapes[accent]
        up = 0                                                       # 0 und 1: um das Zeichen herum, mitten hindurch
        if place == 230:                                             # darüber
            up = min(top + _ACCENT_GAP - own_bottom, _ACCENT_ROOM[1] - own_top)
            top = own_top + up
        elif place in (202, 220):                                    # darunter: angesetzt (Cedille) oder mit Abstand
            up = max(bottom - (_ACCENT_GAP if place == 220 else 0) - own_top, _ACCENT_ROOM[0] - own_bottom)
            bottom = own_bottom + up
        elif place > 1:
            shifts.append(behind)
            continue
        shifts.append((middle - own_middle + slant * up, up))
    return shifts


# Helvetica-Zeichenbreiten (AFM, Einheiten/1000 em). Echte Metriken statt
# Schätzung – nur damit liegen rechtsbündige Spalten exakt auf einer Kante.
_W_REG = {
    ' ': 278, '!': 278, '"': 355, '#': 556, '$': 556, '%': 889, '&': 667, "'": 191,
    '(': 333, ')': 333, '*': 389, '+': 584, ',': 278, '-': 333, '.': 278, '/': 278,
    '0': 556, '1': 556, '2': 556, '3': 556, '4': 556, '5': 556, '6': 556, '7': 556,
    '8': 556, '9': 556, ':': 278, ';': 278, '<': 584, '=': 584, '>': 584, '?': 556,
    '@': 1015, 'A': 667, 'B': 667, 'C': 722, 'D': 722, 'E': 667, 'F': 611, 'G': 778,
    'H': 722, 'I': 278, 'J': 500, 'K': 667, 'L': 556, 'M': 833, 'N': 722, 'O': 778,
    'P': 667, 'Q': 778, 'R': 722, 'S': 667, 'T': 611, 'U': 722, 'V': 667, 'W': 944,
    'X': 667, 'Y': 667, 'Z': 611, '[': 278, '\\': 278, ']': 278, '^': 469, '_': 556,
    '`': 333, 'a': 556, 'b': 556, 'c': 500, 'd': 556, 'e': 556, 'f': 278, 'g': 556,
    'h': 556, 'i': 222, 'j': 222, 'k': 500, 'l': 222, 'm': 833, 'n': 556, 'o': 556,
    'p': 556, 'q': 556, 'r': 333, 's': 500, 't': 278, 'u': 556, 'v': 500, 'w': 722,
    'x': 500, 'y': 500, 'z': 500, '{': 334, '|': 260, '}': 334, '~': 584,
    'ä': 556, 'ö': 556, 'ü': 556, 'ß': 611, 'Ä': 667, 'Ö': 778, 'Ü': 722, '€': 556,
    '·': 333, '–': 556, '…': 1000,
}
_W_BOLD = {
    ' ': 278, '!': 333, '"': 474, '#': 556, '$': 556, '%': 889, '&': 722, "'": 238,
    '(': 333, ')': 333, '*': 389, '+': 584, ',': 278, '-': 333, '.': 278, '/': 278,
    '0': 556, '1': 556, '2': 556, '3': 556, '4': 556, '5': 556, '6': 556, '7': 556,
    '8': 556, '9': 556, ':': 333, ';': 333, '<': 584, '=': 584, '>': 584, '?': 611,
    '@': 975, 'A': 722, 'B': 722, 'C': 722, 'D': 722, 'E': 667, 'F': 611, 'G': 778,
    'H': 722, 'I': 278, 'J': 556, 'K': 722, 'L': 611, 'M': 833, 'N': 722, 'O': 778,
    'P': 667, 'Q': 778, 'R': 722, 'S': 667, 'T': 611, 'U': 722, 'V': 667, 'W': 944,
    'X': 667, 'Y': 667, 'Z': 611, '[': 333, '\\': 278, ']': 333, '^': 584, '_': 556,
    '`': 333, 'a': 556, 'b': 611, 'c': 556, 'd': 611, 'e': 556, 'f': 333, 'g': 611,
    'h': 611, 'i': 278, 'j': 278, 'k': 556, 'l': 278, 'm': 889, 'n': 611, 'o': 611,
    'p': 611, 'q': 611, 'r': 389, 's': 556, 't': 333, 'u': 611, 'v': 556, 'w': 778,
    'x': 556, 'y': 556, 'z': 500, '{': 389, '|': 280, '}': 389, '~': 584,
    'ä': 556, 'ö': 611, 'ü': 611, 'ß': 611, 'Ä': 722, 'Ö': 778, 'Ü': 722, '€': 556,
    '·': 333, '–': 556, '…': 1000,
}


def _glyph_width(char, font='/F1'):
    """Breite dessen, was für ein Zeichen gedruckt wird (es selbst, sein Ersatz oder das „?“), in 1/1000 Geviert nach der Schrift."""
    widths = glyph_widths(font)
    return sum(widths[printed] for printed in _PRINTED[ord(char)])


def char_width(char, font='/F1'):
    """Breite eines Zeichens in 1/1000 Geviert: nach der Helvetica-Tabelle, sonst nach der Schrift."""
    table = _W_BOLD if font == '/F2' else _W_REG
    return table[char] if char in table else _glyph_width(char, font)


def text_width(s, size, font='/F1'):
    """Breite eines Textes in pt, wie er gedruckt wird (``char_width``)."""
    return sum(char_width(char, font) for char in laid_text(s)) / 1000.0 * size


def split_wide_word(word, width, size, font='/F1'):
    """Ein Wort ohne Leerzeichen in Stücke zerlegen, von denen keines breiter ist als ``width`` pt (``text_width``). Jedes Zeichen wird genau einmal gemessen – die
    Bezeichnung eines Belegs ist ein Freitext ohne Längengrenze."""
    word = laid_text(word)
    pieces, start, units = [], 0, 0
    for index, char in enumerate(word):
        step = char_width(char, font)
        if index > start and (units + step) / 1000.0 * size > width:
            pieces.append(word[start:index])
            start, units = index, 0
        units += step
    pieces.append(word[start:])
    return pieces


def _wrapped(words, width, size, font):
    """``(Zeilen, ob ein Wort allein zu breit war)`` – ein zu breites Wort bricht hinter dem ``@``, wenn der Rest dann auf eine Zeile passt, sonst hinter dem letzten
    ``@ . - /``, das noch passt, und ohne ein solches Zeichen mitten darin."""
    lines, broken = [], False
    for word in words:
        if lines and text_width(f'{lines[-1]} {word}', size, font) <= width:
            lines[-1] += f' {word}'
            continue
        while text_width(word, size, font) > width and len(word) > 1:
            broken = True
            fitting = len(split_wide_word(word, width, size, font)[0])
            cut = word.rfind('@', 0, fitting) + 1
            if not cut or text_width(word[cut:], size, font) > width:
                cut = max(word.rfind(char, 0, fitting) for char in '@.-/') + 1 or fitting
            lines.append(word[:cut])
            word = word[cut:]
        lines.append(word)
    return lines, broken


def fitted_lines(text, width, size, smallest, max_lines, font='/F1'):
    """``(Zeilen, Schriftgröße)`` für ein Feld, das ``width`` pt breit ist: am Wortrand umbrochen, höchstens ``max_lines`` Zeilen – in der größten Schrift von ``size``
    abwärts (halbe Punkte, nie unter ``smallest``), in der jedes Wort ganz bleibt. Passt es auch in der kleinsten nicht, bricht ein Wort um, und was dann noch zu lang ist,
    endet mit „…“. Ein kurzer Text bleibt, wie er ist: eine Zeile in ``size``. Ein leerer hat eine leere Zeile."""
    words = laid_text(text).split()
    if sum(map(len, words)) > 1000:                                  # kein Feld ist so lang: Der Rest fiele ohnehin weg
        words = ''.join(f'{word} ' for word in words)[:1000].split()
    while True:
        lines, broken = _wrapped(words, width, size, font)
        if not broken and len(lines) <= max_lines or size <= smallest:
            break
        size -= 0.5
    if len(lines) > max_lines:
        last = lines[max_lines - 1]
        while last and text_width(f'{last}…', size, font) > width:
            last = last[:-1]
        lines = lines[:max_lines - 1] + [f'{last.rstrip()}…']
    return lines or [''], size


def fitted_size(text, width, size, smallest, font='/F1'):
    """Die größte Schrift von ``size`` abwärts (halbe Punkte, nie unter ``smallest``), in der ``text`` auf ``width`` pt passt – für Zahlen: Sie brechen nie um."""
    while size > smallest and text_width(text, size, font) > width:
        size -= 0.5
    return size


# ── Umbruch mit den genauen Breiten der eingebetteten Schrift (Info-Spalte des Stundenzettels, Tabellen-PDFs, Hinweis unter den Summen) ──

_WORD = re.compile(r'\S+')


def info_width(text, size):
    """Breite eines gedruckten Textes in pt nach der Schrift selbst."""
    return sum(map(_glyph_width, text)) * size / 1000.0


def info_lines(text, max_width, size, max_lines):
    """Einen Text in Zeilen brechen: am Wortrand, ein Wort breiter als die Spalte mitten im Wort.
    Leerraum und Zeilenumbrüche zählen als ein Leerzeichen. Nach ``max_lines`` Zeilen ist Schluss; die letzte endet
    dann mit „…“ – nichts fällt weg, ohne dass man es sieht. Ein leerer Text hat keine Zeile.

    Die Laufzeit hängt nur von den Zeilen ab, die gedruckt werden, nicht von der Länge des Textes: Jedes Zeichen wird
    höchstens zweimal gemessen, und nach ``max_lines`` + 1 Zeilen hört das Lesen auf (die Notiz ist ein unbegrenztes
    Textfeld – ein Megabyte ohne Leerzeichen darf den Server nicht beschäftigen)."""
    scale = size / 1000.0
    space = _glyph_width(' ') * scale
    lines, current, current_width = [], '', 0.0
    for match in _WORD.finditer(laid_text(text)):
        word, position = match.group(), 0
        while position < len(word) and len(lines) <= max_lines:
            # so viel vom Rest des Worts, wie hinter dem bisherigen Inhalt der Zeile noch Platz hat
            available = max_width - current_width - (space if current else 0.0)
            used, stop = 0.0, position
            while stop < len(word):
                step = _glyph_width(word[stop]) * scale
                if used + step > available:
                    break
                used += step
                stop += 1
            if stop == len(word):                    # der Rest passt in die Zeile
                piece = word[position:]
                current_width += used + (space if current else 0.0)
                current = f'{current} {piece}' if current else piece
                position = stop
            elif current:                            # passt nicht mehr: neue Zeile, derselbe Rest noch einmal
                lines.append(current)
                current, current_width = '', 0.0
            else:                                    # allein breiter als die Spalte: mitten im Wort brechen
                stop = max(stop, position + 1)
                lines.append(word[position:stop])
                position = stop
        if len(lines) > max_lines:
            break
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        last = lines[max_lines - 1]
        while last and info_width(last + ' …', size) > max_width:
            last = last[:-1]
        lines = lines[:max_lines - 1] + [last.rstrip() + ' …']
    return lines
