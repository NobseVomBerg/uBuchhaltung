# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Gemeinsame Extraktions-Helfer für PDF-Belege.

Text, IBAN und Belegdatum braucht jedes Importmodul – deshalb liegen sie hier
und nicht in einem der bankspezifischen Module, ebenso die IBAN der Gegenseite,
das Jahr eines Buchungstags und die Frage, welche Seiten einer PDF zum selben
Auszug gehören. Reine Funktionen ohne Zustand.
"""
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Callable, List, Optional, Tuple

from .plausibility import MAX_DAYS_AFTER_DOCUMENT

try:
    import pdfplumber
    from pdfminer.pdfdocument import PDFEncryptionError
    PDFPLUMBER_AVAILABLE = True
except ImportError:
    PDFPLUMBER_AVAILABLE = False

#: Standardmuster für das Belegdatum ("erstellt am 31.01.2024")
DOCUMENT_DATE_PATTERN = r'erstellt am (\d{2}\.\d{2}\.\d{4})'

#: Salden ab dieser Größe gelten als nicht lesbar (verrutschtes Trennzeichen, zusammengeklebte Spalten)
MAX_BALANCE = Decimal('1e12')

# "alter Kontostand [vom TT.MM.JJJJ] 1.234,56 [S|H|-|+|EUR]": ohne Rücksicht auf Groß-/Kleinschreibung und
# tolerant gegen fehlende Leerzeichen (die PDF-Extraktion zieht Wörter zusammen); der Betrag steht in
# derselben Zeile und hat genau zwei Nachkommastellen. ``rest`` ist der Zeilenrest hinter dem Betrag.
# Jede Leerraum-Folge hängt am Wort davor und steht nie neben einer zweiten: Sonst ließe sich eine lange Folge
# (der Text kommt aus hochgeladenen PDFs) beim Zurücklaufen auf viele Weisen aufteilen – die Laufzeit würde quadratisch.
_BALANCE = re.compile(r'''
    (?P<kind>alter|neuer)  [^\S\n]*  kontostand  [^\S\n]*
    (?: : [^\S\n]* )?
    (?: vom [^\S\n]* \d{2}\.\d{2}\.\d{4} [^\S\n]* )?
    (?P<amount> \d{1,3}(?:\.\d{3})*,\d{2} | \d+,\d{2} )  (?!\d)
    (?P<rest> [^\n]* )
''', re.IGNORECASE | re.VERBOSE)

# Hinter dem Betrag: ``EUR`` und/oder das Vorzeichen (S/-: Soll = negativ, H/+: Haben = positiv) als ganzes Wort
_BALANCE_TAIL = re.compile(r'[^\S\n]*(?:EUR(?![A-Za-z]))?[^\S\n]*(?:(?P<mark>[SH+-])(?![A-Za-z0-9]))?',
                           re.IGNORECASE)


MAX_ERROR_CHAIN = 64          # so viele Glieder einer Ausnahmekette prüft ``out_of_memory`` höchstens


def out_of_memory(error) -> bool:
    """Steckt in ``error`` ein ``MemoryError``? Ein erschöpfter Speicher ist kein Lesefehler der Datei: Wer ihn wie einen behandelte, lieferte ein leeres
    Dokument oder einen halb gelesenen Auszug. pdfplumber verpackt jede Ausnahme des Lesens in eine eigene (``PdfminerException(e)``, der Fehler steht in
    ``args``); ``raise … from`` und eine Ausnahme im ``except`` hängen den ursprünglichen Fehler an ``__cause__``/``__context__``. Geprüft wird die ganze Kette
    (``error`` selbst, ``args``, ``__cause__``, ``__context__``), gegen Schleifen und überlange Ketten gesichert.

    JEDES ``except Exception`` (und ``except:``) auf dem Leseweg ruft dies zuerst und reicht einen Speicherfehler als ``MemoryError`` weiter –
    ``tests/test_statement_read_isolated.py`` hält das statisch fest."""
    pending, seen = [error], set()
    while pending and len(seen) < MAX_ERROR_CHAIN:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, MemoryError):
            return True
        if isinstance(item, BaseException):
            pending.extend((item.__cause__, item.__context__, *item.args))
    return False


def _needs_password(error: BaseException) -> bool:
    """Braucht die PDF ein Kennwort? pdfplumber verpackt die Ausnahme von pdfminer in eine eigene (sie steht in ``args``)."""
    return any(isinstance(found, PDFEncryptionError) for found in (error, *error.args))


def extract_text(filepath: str, problems: Optional[list] = None) -> str:
    """Gesamten Text eines PDFs lesen; bei Fehlern leerer String (ein erschöpfter Speicher ist keiner: ``MemoryError``). Jede Seite wird freigegeben,
    sobald sie gelesen ist (``Page.close``): Der Speicher wächst nicht mit der Seitenzahl.

    *problems* (optional) bekommt den Grund, wenn die Datei keinen Text hergab: ``encrypted`` (sie braucht ein Kennwort), ``unreadable``
    (beschädigt, leer oder keine PDF) oder ``no_text`` (gelesen, aber ohne Text: ein Scan)."""
    if not PDFPLUMBER_AVAILABLE:
        print("pdfplumber not installed. Run: pip install pdfplumber")
        return ""
    text = ""
    reason = 'no_text'
    try:
        with pdfplumber.open(filepath) as pdf:
            for page in pdf.pages:
                text += page.extract_text() or ""
                page.close()
    except Exception as e:
        if out_of_memory(e):
            raise MemoryError from e
        print(f"Error extracting text from {filepath}: {e}")
        reason = 'encrypted' if _needs_password(e) else 'unreadable'
    if problems is not None and not text.strip():
        problems.append(reason)
    return text


def extract_iban(text: str) -> Optional[str]:
    """IBAN des Kontoinhabers aus dem Belegkopf lesen.

    Zuerst die eindeutige Form "IBAN: … BIC: …" in den ersten Zeilen, danach
    als Rückfall irgendein IBAN-artiges Muster im Kopfbereich. Weiter unten
    stehen die IBANs der Gegenseiten – die sind hier nicht gemeint.
    """
    lines = (text or '').split('\n')
    for line in lines[:20]:
        if 'IBAN:' in line and 'BIC:' in line:
            iban_match = re.search(r'IBAN:\s*([A-Z]{2}[\s\d]+)(?:\s*BIC:)', line)
            if iban_match:
                iban = iban_match.group(1).replace(' ', '')
                if len(iban) >= 15:
                    return iban

    first_part = '\n'.join(lines[:30])
    matches = re.findall(r'\b([A-Z]{2}\d{20,22})\b', first_part.replace(" ", ""))
    return matches[0] if matches else None


_CLOCK = re.compile(r'\b\d{2}:\d{2}\b')


def statement_sections(pages: List[str], head_of: Callable[[str], dict]) -> List[List[int]]:
    """Welche Seiten einer PDF gehören zum selben Auszug? *pages* sind die Texte der Seiten, *head_of* nennt, was der Kopf einer Seite über
    ihren Auszug sagt (Merkmal → Wert: Nummer, Datum, Konto …; ``{}`` für eine Seite ohne Kopf). Geliefert werden die Seitenzahlen
    (0-basiert) je Auszug.

    Ein neuer Auszug beginnt, wo eine Seite ein Merkmal ANDERS nennt als die Seiten davor – oder wo eine Seite mit Kopf zum zweiten Mal
    kommt, Zeichen für Zeichen bis auf die Uhrzeit: Dann steht derselbe Auszug doppelt in der Datei. Was eine Seite nicht nennt, trennt nie
    (die IBAN steht oft nur auf der ersten), und eine Seite ohne Kopf bleibt beim Auszug vor ihr."""
    sections: List[List[int]] = []
    known: dict = {}
    seen: set = set()
    for number, page in enumerate(pages):
        head, content = head_of(page), _CLOCK.sub('', page)
        if not sections or content in seen or any(known.get(name, value) != value for name, value in head.items()):
            sections.append([])
            known, seen = {}, set()
        sections[-1].append(number)
        known.update(head)
        if head:
            seen.add(content)
    return sections


def day_of(day_month: str, year: int) -> Optional[date]:
    """Der Tag „TT.MM.“ im Jahr *year*; ``None``, wenn es ihn nicht gibt (31.02., 29.02. im falschen Jahr) – nie der heutige."""
    try:
        return date(year, int(day_month[3:5]), int(day_month[:2]))
    except ValueError:
        return None


def day_in_period(day_month: str, years, first: date, last: date) -> Optional[date]:
    """Der Buchungstag „TT.MM.“ eines Auszugs über die Zeit von *first* bis *last*, in einem Jahr aus *years*: Er liegt darin oder – früher oder
    später gebucht – so nah wie möglich daneben, höchstens ``MAX_DAYS_AFTER_DOCUMENT`` Tage. Sonst gehört er nicht zu diesem Auszug
    (``None``), ebenso wenn zwei Jahre gleich gut passen: Dann bleibt das Datum leer und wird gemeldet, statt geraten zu werden."""
    away = {found: max((first - found).days, (found - last).days, 0) for found in (day_of(day_month, year) for year in years) if found}
    nearest = [found for found, days in away.items() if days == min(away.values())]
    return nearest[0] if len(nearest) == 1 and away[nearest[0]] <= MAX_DAYS_AFTER_DOCUMENT else None


# ── IBAN der Gegenseite ──────────────────────────────────────────────────────
# Beide Banken drucken sie hinter dem Feldnamen ``IBAN``: am Stück, in Vierergruppen oder über einen Zeilenumbruch gebrochen.
#: Vor einem Feldnamen steht kein Buchstabe und keine Ziffer: „Taxi Bandit“ nennt keine IBAN
WORD_START = r'(?<![A-Za-zÄÖÜäöüß0-9])'


def spaced_name(letters: str) -> str:
    """Der Feldname *letters* ohne Rücksicht auf Groß-/Kleinschreibung, auch gesperrt gesetzt oder am Zeilenende gebrochen („I B A N“)."""
    return '(?i:' + r'\s*'.join(letters) + ')'


# Der Feldname vor der IBAN: am Wortanfang (auch gesperrt gesetzt) oder – am Stück und mit Doppelpunkt – an den Text davor geklebt
_IBAN_FIELD = re.compile('(?:' + WORD_START + spaced_name('IBAN') + r'\s*:?|(?i:IBAN):)\s*')
_BIC_BEHIND = re.compile(r'(?i:BIC)\s*:')
MAX_IBAN = 34                 # länger ist keine IBAN
# Ein längerer Lauf ist keine Gruppe; ganz gelesen, kostete er je Feld die Länge des Texts
_IBAN_GROUP = re.compile(r'\S{1,%d}' % (MAX_IBAN + 1))
#: Länge der IBAN je Land (ISO 13616) für die Länder dieser Tabelle; die Prüfziffern müssen bei genau dieser Länge passen.
#: ``tests/test_dkb_pdf_bookings.py`` hält die Tabelle ein zweites Mal: Sie ändert sich nicht unbemerkt.
IBAN_LENGTHS = {
    'AT': 20, 'BE': 16, 'BG': 22, 'CH': 21, 'CY': 28, 'CZ': 24, 'DE': 22, 'DK': 18, 'EE': 20, 'ES': 24, 'FI': 18, 'FR': 27, 'GB': 22,
    'GR': 27, 'HR': 21, 'HU': 28, 'IE': 22, 'IS': 26, 'IT': 27, 'LI': 21, 'LT': 20, 'LU': 20, 'LV': 21, 'MC': 27, 'MT': 31, 'NL': 18,
    'NO': 15, 'PL': 28, 'PT': 25, 'RO': 24, 'SE': 24, 'SI': 19, 'SK': 24, 'SM': 27,
}


def iban_checks(iban: str) -> bool:
    """Passen die Prüfziffern von *iban* (Großbuchstaben, ohne Leerzeichen; ISO 13616, Modulo 97)?"""
    if not (15 <= len(iban) <= MAX_IBAN and iban[:2].isalpha() and iban[2:4].isdigit() and iban.isascii() and iban.isalnum()):
        return False
    return int(''.join(str(int(char, 36)) for char in iban[4:] + iban[:4])) % 97 == 1


def find_foreign_iban(text: str) -> Optional[Tuple[str, int, int]]:
    """Die IBAN hinter einem Feld ``IBAN`` in *text* (die Detailzeilen einer Buchung, mit Leerzeichen verbunden) als ``(IBAN, Anfang, Ende)``
    ihres Werts im Text: das erste Feld, das eine nennt – ganz, auch in Gruppen gedruckt, und nur mit passenden Prüfziffern; sonst ``None``.

    Eine IBAN endet, wo eine Gruppe (ein Lauf aus Buchstaben und Ziffern) endet, nie mitten darin – nichts wird auf eine Länge geschnitten.
    Für ein Land aus ``IBAN_LENGTHS`` hat sie genau dessen Länge. Für jedes andere zählt sie nur, wenn sie mindestens zur Hälfte aus Ziffern
    besteht (sonst wäre „Re 12 Bitte beachten“ eine) und genau EIN Gruppenende passende Prüfziffern ergibt: Ein kürzerer Anfang passt etwa
    einmal von 97-mal zufällig, und dann sagt nichts, welches Ende stimmt. Gelesen wird Gruppe für Gruppe und nur so weit, wie eine IBAN
    reichen kann (Laufzeit linear in der Länge von *text*)."""
    for field in _IBAN_FIELD.finditer(text):
        behind = _BIC_BEHIND.search(text, field.end(), field.end() + 4 * MAX_IBAN)
        stop = behind.start() if behind else len(text)
        compact, ends = '', {}                    # Länge bis zu einem Gruppenende → Stelle im Text
        for group in _IBAN_GROUP.finditer(text, field.end(), stop):
            token = group.group().upper()
            if not (token.isascii() and token.isalnum()) or token == 'BIC' or len(compact) + len(token) > MAX_IBAN:
                break
            compact += token
            ends[len(compact)] = group.end()
        length = IBAN_LENGTHS.get(compact[:2])
        fitting = [end for end in ends if (end == length if length else 2 * sum(map(str.isdigit, compact[:end])) >= end) and iban_checks(compact[:end])]
        if len(fitting) == 1:
            return compact[:fitting[0]], field.end(), ends[fitting[0]]
    return None


def foreign_iban(text: str) -> str:
    """Die IBAN der Gegenseite aus den Detailzeilen einer Buchung (siehe ``find_foreign_iban``), ``''`` ohne eine."""
    found = find_foreign_iban(text)
    return found[0] if found else ''


def extract_date(text: str, pattern: str = DOCUMENT_DATE_PATTERN) -> Optional[datetime]:
    """Datum per Muster aus dem Text lesen (Format TT.MM.JJJJ)."""
    match = re.search(pattern, text or '')
    if match:
        try:
            return datetime.strptime(match.group(1), '%d.%m.%Y')
        except ValueError:
            pass
    return None


def _balance_hits(text: str):
    """Alle Salden des Textes als (``'alter'``/``'neuer'``, Betrag mit Vorzeichen oder None bei ≥ 10¹²).

    Steht hinter dem Betrag statt S/H/+/-/EUR ein anderes Wort („Soll“, „Haben“ …), bleibt das Vorzeichen offen:
    Die Stelle zählt nicht – nichts wird geraten."""
    for match in _BALANCE.finditer(text or ''):
        rest = match.group('rest')
        tail = _BALANCE_TAIL.match(rest)
        mark = (tail.group('mark') or '').upper()
        if not mark and re.match(r'\s*[^\W\d_]', rest[tail.end():]):
            continue
        value = Decimal(match.group('amount').replace('.', '').replace(',', '.'))
        if mark in ('S', '-'):
            value = -value
        yield match.group('kind').lower(), (None if abs(value) >= MAX_BALANCE else value)


def find_balances(text: str) -> Tuple[Optional[Decimal], Optional[Decimal]]:
    """Anfangs- und Schlusssaldo eines Auszugs aus seinem Text: (alter Kontostand, neuer Kontostand).

    Anfangssaldo = der erste Treffer „alter Kontostand“, Schlusssaldo = der letzte Treffer „neuer Kontostand“
    (ein mehrseitiger Auszug nennt sie nicht nur einmal); ein Treffer braucht den Betrag in derselben Zeile.
    Gibt es keinen Treffer oder ist der Betrag ab 10¹², ist dieser Saldo ``None``. Gerechnet wird nur in
    ``Decimal``."""
    hits = list(_balance_hits(text))
    opening = next((value for kind, value in hits if kind == 'alter'), None)
    closing = next((value for kind, value in reversed(hits) if kind == 'neuer'), None)
    return opening, closing
