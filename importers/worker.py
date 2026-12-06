# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Kindprozess für PDF-Kontoauszüge und Belege: ``python -m importers.worker``.

Er liest von stdin (binär) EINE JSON-Kopfzeile ``{"name": <Dateiname>, "timeout": Sekunden, "memory": Bytes}`` samt Zeilenumbruch und danach die Bytes der
Datei bis zum Ende. Er kennt keinen Pfad des Servers: Die Bytes schreibt er selbst in eine neue Datei in einem eigenen Temp-Ordner (``name``: nur ein
einfacher Dateiname, mit dem die Importer die Bank erkennen), ruft ``DocumentParser.parse_document`` und schreibt GENAU das Ergebnis (``importers.wire``,
mit Typen: Datums- und Zeitwerte, ``Decimal``, ``float``, ``None``, verschachtelte Listen) als ein JSON-Objekt auf stdout. Den Temp-Ordner entfernt er am Ende.

Rückgabecode 0 mit dem Ergebnis; 2 für eine Kopfzeile, die keine Anfrage ist; 3, wenn der Adressraum die Grenze bis auf ``MEMORY_RESERVE`` erreicht hat (siehe
unten); jeder andere Fehler – auch ein Ergebnis, dessen Typ die Übergabe nicht kennt – endet mit Fehlercode und ohne Ausgabe (nie ein still verändertes
Ergebnis). Was der Prozess auf stderr schreibt, steht höchstens gekürzt im Log des Servers.

Der Prozess ist die Grenze für alles, was das Lesen kosten kann: Sobald die Kopfzeile da ist und bevor die Datei gelesen wird, setzt er unter POSIX
``RLIMIT_AS`` (``memory``) und ``RLIMIT_CPU`` (Zeitlimit plus ``childproc.CPU_MARGIN``); unter Windows gibt es das Modul ``resource`` nicht, dort schützt
allein das Zeitlimit des Aufrufers (``childproc``). Auf stdout steht nichts außer dem Ergebnis: Ausgaben der Importer (``print``) gehen nach stderr.

Ein erschöpfter Speicher kommt nie als Ergebnis zurück. Die Importer reichen einen ``MemoryError`` weiter (``importers.pdftext.out_of_memory``) – aber eine
Bibliothek könnte ihn verschlucken, und das Ergebnis sähe dann gelesen aus. Darum prüft das Kind nach dem Lesen, unabhängig davon, seinen Spitzenverbrauch
(``childproc.peak_memory``, Linux ``VmPeak``) gegen die gesetzte Grenze: Scheitert eine Anforderung von höchstens ``MEMORY_RESERVE`` Bytes, liegt der Spitzenwert
über „Grenze minus ``MEMORY_RESERVE``“ (sonst hätte sie gepasst) – wo auch immer der Fehler danach verschluckt wird. Hat der Adressraum die Grenze bis auf
``MEMORY_RESERVE`` erreicht, gilt das Ergebnis als nicht vertrauenswürdig: kein Ergebnis auf stdout, Rückgabecode ``EXIT_MEMORY``; der Server meldet das wie jeden
Absturz. Wo es keine Grenze oder keine Messung gibt (Windows, kein ``/proc``), entfällt die Prüfung.
"""
import logging
import os
import shutil
import sys
import tempfile
import warnings

import childproc
from childproc import MAX_HEADER_BYTES
from importers.document_parser import DocumentParser
from importers import wire

COPY_CHUNK = 1024 * 1024                 # in diesen Stücken geht die Datei von stdin auf die Platte: nie die ganze Datei im Speicher
#: Abstand zur Speichergrenze, ab dem ein Lauf als gescheitert gilt. Gemessen: Eine gescheiterte Anforderung lässt den Spitzenwert 0,02 bis 0,44 MiB unter der
#: Grenze (pymalloc fordert 1-MiB-Stücke an); ein Auszug aus 640 Seiten erreicht 89 MiB, ein Scan von 190 MB 246 MiB – bei 512 MiB Grenze liegt
#: die Schwelle bei 448 MiB. 64 MiB fangen jede gescheiterte Anforderung bis zu dieser Größe, ohne dass ein gewöhnlicher großer Lauf je in ihre Nähe kommt.
MEMORY_RESERVE = 64 * 1024 * 1024
EXIT_MEMORY = 3                          # Rückgabecode: der Adressraum hat die Grenze bis auf ``MEMORY_RESERVE`` erreicht
MAX_MEMORY = 1 << 40                     # ein größerer Wert in der Kopfzeile ist keine Anfrage
_PLAIN_NAME_MAX = 255                    # so lang ist ein Dateiname höchstens


def _plain_name(name):
    """``name``, wenn es ein einfacher Dateiname ist (nicht leer, höchstens 255 Zeichen, kein Pfad, nie ``.`` oder ``..``, kein NUL), sonst ``None``."""
    if (not name or len(name) > _PLAIN_NAME_MAX or name in ('.', '..') or '\0' in name or '/' in name or '\\' in name
            or name != os.path.basename(name)):
        return None
    return name


def parse_header(line: bytes):
    """``(name, timeout, memory)`` aus der Kopfzeile oder ``None``, wenn sie keine Anfrage ist."""
    request = childproc.read_header(line)
    if request is None:
        return None
    name, timeout, memory = request.get('name'), request.get('timeout'), request.get('memory')
    if (not isinstance(name, str) or _plain_name(name) is None or not childproc.is_timeout(timeout)
            or isinstance(memory, bool) or not isinstance(memory, int) or not 0 < memory <= MAX_MEMORY):
        return None
    return name, float(timeout), memory


def memory_exhausted(limit, peak) -> bool:
    """Hat der Adressraum die Grenze ``limit`` bis auf ``MEMORY_RESERVE`` erreicht? Ohne Grenze oder ohne Messung (``None``) nicht."""
    return limit is not None and peak is not None and peak >= limit - MEMORY_RESERVE


def main() -> int:
    stdin, out = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr              # ein ``print`` eines Importers darf das Ergebnis nicht stören
    logging.disable(logging.CRITICAL)
    warnings.simplefilter('ignore')
    request = parse_header(stdin.readline(MAX_HEADER_BYTES + 1))
    if request is None:
        return 2
    name, timeout, memory = request
    limit = childproc.limit_memory(memory)
    childproc.limit_cpu(timeout)
    folder = tempfile.mkdtemp(prefix='ub-lesen-')
    try:
        path = os.path.join(folder, name)
        with open(path, 'xb') as handle:
            shutil.copyfileobj(stdin, handle, COPY_CHUNK)
        result = DocumentParser(data_dir=folder, log_dir=folder).parse_document(path)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    payload = wire.dumps(result)         # ein Typ, den die Übergabe nicht kennt, ist ein Fehler – vor der ersten Ausgabe
    peak = childproc.peak_memory()
    if memory_exhausted(limit, peak):
        print(f'Speichergrenze erreicht: Adressraum {peak // 2 ** 20} MiB von {limit // 2 ** 20} MiB, das Ergebnis wird nicht übergeben.')
        return EXIT_MEMORY
    out.write(payload)
    out.flush()
    return 0


if __name__ == '__main__':
    sys.exit(main())
