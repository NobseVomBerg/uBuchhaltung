# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Ein ISO-Datum lesen: die eine Regel für Datenbank, Masken und Ausgabe. Ohne Importe aus dem Projekt, damit jedes Modul sie benutzen kann."""
import datetime
import re

_ISO_DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')      # nur ASCII-Ziffern: ``\d`` träfe auch andere Schriften


def iso_day(value) -> datetime.date | None:
    """Der Kalendertag, wenn ``value`` ein ISO-Datum ``JJJJ-MM-TT`` ist (ein Tag, den es gibt, Jahr 1900–2200, ohne Leerraum, Uhrzeit oder andere
    Schreibweise) – sonst ``None``."""
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
        return None
    try:
        day = datetime.date.fromisoformat(value)
    except ValueError:
        return None
    return day if 1900 <= day.year <= 2200 else None
