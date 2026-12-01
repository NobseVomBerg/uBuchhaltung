# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Betrag am Zeilenende eines Volksbank-Auszugs (``importers.vbr._AMOUNT``) wird in linearer Laufzeit gelesen.

* Das Muster liest dieselben Zeilen wie das einfache Muster ohne Rückblick (Gruppen und ``start()`` gleich): Ein Treffer
  beginnt immer am Anfang eines Ziffernlaufs.
* Eine lange Ziffernfolge ohne ``S``/``H`` am Ende kostet keine quadratische Zeit.

Pythons ``re`` hat keinen Schrittzähler. Darum misst der zweite Test CPU-Zeit (``time.process_time``, nicht die Wanduhr) mit
einer weit über hundertfachen Reserve: Das Muster braucht für die Zeile unten wenige Millisekunden, das einfache Muster Minuten.

Alle Zeilen sind erfunden.
"""
import re
import time

import pytest

from importers import vbr

#: das einfache Muster ohne Rückblick; es dient hier nur dem Vergleich
SIMPLE = re.compile(r'([\d.,]+)\s+([SH])\s*$')

LINES = [
    'Lastschrift 1.234,56 S',
    'Gutschrift 12,00 H  ',
    'X 1,00 S 2,00 H',
    'a 1.2.3,4 S',
    'abc 99 S',
    'Text 0,01   H',
    'Überweisung PN:931 1.142,18 S',
    '.5 S',
    ',, H',
    '12,34 S',
    'Summe 1,00 S\t',
    'Zeile ohne Betrag',
    'Betrag 12,00 X',
    '',
]


def _read(pattern, line):
    found = pattern.search(line)
    return None if found is None else (found.groups(), found.start())


@pytest.mark.parametrize('line', LINES)
def test_the_amount_at_the_line_end_reads_like_the_simple_pattern(line):
    assert _read(vbr._AMOUNT, line) == _read(SIMPLE, line)


def test_the_pattern_finds_the_amount_where_the_lines_have_one():
    assert _read(vbr._AMOUNT, 'Lastschrift 1.234,56 S') == (('1.234,56', 'S'), 12)
    assert _read(vbr._AMOUNT, 'X 1,00 S 2,00 H') == (('2,00', 'H'), 9)
    assert vbr._AMOUNT.search('Zeile ohne Betrag') is None


@pytest.mark.parametrize('tail', ['x', ' x', ' S x'], ids=['Ende', 'Leerzeichen', 'Seite-mit-Rest'])
def test_a_long_digit_run_without_a_side_at_the_end_stays_linear(tail):
    line = '1' * 200_000 + tail
    start = time.process_time()
    assert vbr._AMOUNT.search(line) is None
    assert time.process_time() - start < 1.0


def test_a_long_run_of_separators_and_blanks_stays_linear():
    lines = ['1,' * 100_000 + ' S x', '1' + ' ' * 200_000 + 'x', '1 ' * 100_000 + 'x']
    start = time.process_time()
    for line in lines:
        assert vbr._AMOUNT.search(line) is None
    assert time.process_time() - start < 1.0
