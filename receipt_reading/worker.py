# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Kindprozess der Belegerkennung: ``python -m receipt_reading.worker``.

Er liest von stdin (binär) EINE JSON-Kopfzeile ``{"name": …, "own": [[Namen], [USt-IdNrn.]], "timeout": Sekunden}`` samt
Zeilenumbruch und danach die Bytes der Datei bis zum Ende, ruft :func:`receipt_reading.read_document` mit einem weichen Zeitpunkt
(0,8 × Zeitlimit) und schreibt genau ein JSON-Objekt (:meth:`receipt_reading.Reading.to_dict`) in UTF-8 auf stdout. Der
Rückgabecode ist 0, auch wenn die Lesung ``failed`` ist; 2 steht für eine Kopfzeile, die keine Anfrage ist.

Der Prozess ist die Grenze für alles, was ein Lesen kosten kann (pdfminer entpackt Querverweis- und Objektströme selbst):
Unter POSIX setzt er als Erstes ``RLIMIT_AS`` (``childproc.MEMORY_LIMIT``) und, sobald das Zeitlimit bekannt ist, ``RLIMIT_CPU`` (Zeitlimit
plus ``childproc.CPU_MARGIN`` Sekunden); unter Windows gibt es das Modul ``resource`` nicht, dort schützt allein das Zeitlimit des Aufrufers. Die
Grenzen und die Kopfzeile teilt er sich mit dem Worker der Kontoauszüge (``childproc``).
Auf stdout steht nichts außer dem Ergebnis – Ausgaben der Bibliotheken gehen nach stderr oder entfallen.
"""
import json
import logging
import sys
import time
import warnings

import childproc
from childproc import MAX_HEADER_BYTES, limit_cpu, limit_memory
from receipt_reading import read_document

DEADLINE_SHARE = 0.8                     # so viel des Zeitlimits darf das Lesen für sich beanspruchen


def _own_lists(value):
    ok = isinstance(value, list) and len(value) == 2 and all(
        isinstance(group, list) and all(isinstance(item, str) for item in group) for group in value)
    return (list(value[0]), list(value[1])) if ok else None


def parse_header(line: bytes):
    """``(name, own, timeout)`` aus der Kopfzeile oder ``None``, wenn sie keine Anfrage ist."""
    request = childproc.read_header(line)
    if request is None:
        return None
    name, own, timeout = request.get('name'), _own_lists(request.get('own')), request.get('timeout')
    if not isinstance(name, str) or own is None or not childproc.is_timeout(timeout):
        return None
    return name, own, float(timeout)


def main() -> int:
    limit_memory()
    stdin, out = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr              # ein ``print`` einer Bibliothek darf das Ergebnis nicht stören
    logging.disable(logging.CRITICAL)
    warnings.simplefilter('ignore')
    request = parse_header(stdin.readline(MAX_HEADER_BYTES + 1))
    if request is None:
        return 2
    name, own, timeout = request
    limit_cpu(timeout)
    data = stdin.read()
    deadline = time.monotonic() + DEADLINE_SHARE * timeout
    reading = read_document(name, data, own, deadline=deadline)
    out.write(json.dumps(reading.to_dict(), ensure_ascii=False).encode('utf-8'))
    out.flush()
    return 0


if __name__ == '__main__':
    sys.exit(main())
