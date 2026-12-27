# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Importmodul: Volksbank Rottweil (VBR), Kontoauszug als PDF.

VBR liefert seine Auszüge textbasiert, nicht als Tabelle: eine Kopfzeile je
Bewegung ("01.12. 01.12. Lastschrift PN:931 1.142,18 S") und darunter
Detailzeilen mit Empfänger, Verwendungszweck und SEPA-Technikfeldern.

Enthält eine PDF mehrere Auszüge (zusammengefügte Monate, zwei Konten), wird
jeder für sich gelesen: Der Kopf jeder Seite sagt, zu welchem sie gehört
(``page_head``).

Das Modul kennt nur diese Eigenheiten; Datenmodell und Plausibilitätsprüfung
kommen aus der Abstraktionsschicht (siehe ``importers.base``).
"""
import re
from datetime import date, datetime
from typing import List, Optional, Tuple

import pdfplumber

from money import parse_amount
from . import pdftext
from .base import BankStatement, StatementImporter, StatementTransaction
from .plausibility import check_balance

# Fußzeile, die VBR unter jede Seite setzt:
#   0128 / 000 / K00009283 / (optional 5M) / "Bitte beachten Sie die Hinweise …"
_PAGE_FOOTER = re.compile(
    r'\n\d{4}\n\d{3}\n'
    r'K\d{5,}\n'
    r'(?:[A-Z0-9]{1,4}\n)?'
    r'Bitte beachten Sie die Hinweise[^\n]*')

_TRANSACTION_HEAD = re.compile(r'^(\d{2}\.\d{2}\.) \d{2}\.\d{2}\. (.+)')
_NEXT_TRANSACTION = re.compile(r'^\d{2}\.\d{2}\. \d{2}\.\d{2}\.')
# Der Rückblick lässt einen Treffer nur am Anfang eines Ziffernlaufs zu: Ohne ihn probiert ``search`` jede Stelle eines langen Laufs
# einzeln und braucht quadratische Zeit. Gruppen und ``start()`` bleiben die des einfachen Musters (``tests/test_vbr_amount.py``).
_AMOUNT = re.compile(r'(?<![\d.,])([\d.,]+)\s+([SH])\s*$')

# Vorgänge, die eine Zahlung sind (Teil des Worts, klein; „berweisung“ auch ohne den Umlaut davor), nicht der Abschluss der Bank
_PAYMENTS = ('lastschrift', 'berweisung', 'dauerauftrag', 'gutschr', 'zahlung', 'lohn', 'gehalt')

# SEPA-Technikfelder (EREF/MREF/CRED/DEBT/REF/IBAN/BIC) FELDWEISE entfernen:
# Schlüsselwort + Doppelpunkt + genau EIN Wert-Token. Zeilenumbruch-Artefakte
# ("…28R\n4 CRED") hängen als kurze Fragmente (≤4 Zeichen) an, die nur
# mitgelöscht werden, wenn direkt das nächste Feld oder das Textende folgt.
# Die IBAN steht hier schon am Stück (``parse_text`` setzt eine gelesene
# zusammen). Inhalt VOR, ZWISCHEN und NACH den Feldern bleibt erhalten.
# Wortgrenzen beidseitig + Pflicht-Doppelpunkt verhindern False-Positives
# wie "Arabic", "DB IC 2024" oder den Vornamen "Iban".
_SEPA_KEYWORD = (r'(?<![A-Za-z])(?:'
                 r'[EM]\s*R\s*E\s*F'
                 r'|C\s*R\s*E\s*D'
                 r'|D\s*E\s*B\s*T'
                 r'|R\s*E\s*F'
                 r'|I\s*B\s*A\s*N'
                 r'|B\s*I\s*C'
                 r')(?![A-Za-z])\s*:')
_SEPA_FIELD = re.compile(
    _SEPA_KEYWORD + r'\s*\S+'
    r'(?:(?:\s+\S{1,4})+(?=\s*(?:' + _SEPA_KEYWORD + r'|$)))?',
    re.IGNORECASE)


def _as_day(value) -> Optional[date]:
    """``datetime`` oder ``date`` als Tag (alles andere: kein Tag)."""
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date) else None


def _booking_date(day_month: str, year: int, latest: Optional[date], opened: Optional[date] = None) -> Optional[date]:
    """Datum einer Buchung aus „TT.MM.“ und dem Auszugsjahr; ``None``, wenn es das Datum nicht gibt.

    Nennt der Auszug den Tag des alten Kontostands (*opened*) und den seiner Erstellung (*latest*), liegt die Buchung dazwischen: im
    Auszugsjahr, wenn es passt, sonst im Jahr davor oder danach („Nr. 12/2024“, erstellt am 02.01.2025, kann eine Buchung vom 02.01.
    tragen; ``pdftext.day_in_period``).

    Sonst entscheidet allein der Kopf: Ein Auszug über den Jahreswechsel („Nr. 1/2025“,
    erstellt am 03.01.2025) hat Dezember-Zeilen, die ins Vorjahr gehören. Liegt das Datum mit dem Auszugsjahr nach
    dem Erstellungsdatum *latest* (Tagesvergleich, ohne Toleranz), gilt das Vorjahr – sofern es dort gültig ist und
    nicht ebenfalls danach liegt. Ohne *latest* gibt es keine Obergrenze und damit keine Korrektur."""
    candidate = pdftext.day_of(day_month, year)
    if latest is not None and opened is not None and opened <= latest:
        if candidate is not None and opened <= candidate <= latest:
            return candidate
        return pdftext.day_in_period(day_month, (year - 1, year, year + 1), opened, latest)
    if latest is not None and (candidate is None or candidate > latest):
        earlier = pdftext.day_of(day_month, year - 1)
        if earlier is not None and earlier <= latest:
            return earlier
    return candidate


def parse_text(text: str, year: Optional[int] = None, latest=None,
               problems: Optional[list] = None, form_numbers=(), opened=None) -> List[dict]:
    """Bewegungen aus dem Seitentext eines VBR-Auszugs lesen.

    *year* ist das Auszugsjahr aus der Kopfzeile (z. B. 2024 aus
    ``Kontoauszug Nr. 1/2024``) – die Zeilen selbst tragen nur Tag und Monat.
    *latest* ist das Erstellungsdatum des Auszugs (``datetime`` oder ``date``): Eine Buchung, die damit
    nach ihm läge, gehört ins Vorjahr. *opened* ist der Tag des alten Kontostands: Mit beiden steht der Zeitraum des Auszugs fest
    (siehe ``_booking_date``). Ein Datum, das es nicht gibt (29.02. im falschen Jahr, 31.02.), ergibt ``'date': None`` – nie das
    heutige Datum.
    *problems* (optional): Wird eine Zeile gelesen, die wie ein Buchungskopf aussieht, aber keinen Betrag am
    Zeilenende trägt, steht danach ``'unparsed'`` darin (einmal) – sie fiele sonst still weg.
    *form_numbers* sind die Formularnummern, die auf den Seiten dieses Auszugs im Fuß stehen (``page_parts``): Eine Zeile, die
    genau so lautet, ist auch zwischen den Buchungen Vordruck; jede andere Zahl gehört zum Zweck.
    """
    if year is None:
        year = datetime.now().year
    latest_day = _as_day(latest)
    transactions: List[dict] = []

    text = _PAGE_FOOTER.sub('', text)
    lines = text.split('\n')

    i = 0
    while i < len(lines):
        match = _TRANSACTION_HEAD.match(lines[i].strip())
        if not match:
            i += 1
            continue

        bu_tag = match.group(1)             # z. B. "01.12."
        rest_of_line = match.group(2)       # alles nach dem zweiten Datum
        amount_match = _AMOUNT.search(rest_of_line)
        try:
            # Ein Auszug schreibt Beträge immer mit Komma; „1.142“ ohne Komma wird nicht geraten
            amount = (float(parse_amount(amount_match.group(1)))
                      if amount_match and ',' in amount_match.group(1) else None)
        except ValueError:
            amount = None                   # kein lesbarer Betrag (z. B. „1.2.3,4“): wie ein Kopf ohne Betrag
        if amount is None:
            if problems is not None and 'unparsed' not in problems:
                problems.append('unparsed')
            i += 1
            continue

        if amount_match.group(2) == 'S':    # S = Soll = Belastung
            amount = -amount
        trans_type = rest_of_line[:amount_match.start()].strip()

        # Detailzeilen bis zur nächsten Bewegung einsammeln
        detail_lines = []
        j = i + 1
        while j < len(lines):
            next_line = lines[j].strip()
            if _NEXT_TRANSACTION.match(next_line):
                break
            # Kopf und Fuß jeder Seite sind schon ab (``page_parts``): Was hier steht, gehört zur Buchung – auch eine Zeile
            # „4711“ oder „Blattner GmbH“. Ausgenommen ist nur, was die Bank selbst zwischen die Buchungen druckt.
            squashed = _squash(next_line)
            if (not squashed
                    or next_line in form_numbers
                    or squashed.startswith(_BALANCE_LINE_KEYS)
                    or _CARRY_LINE.match(squashed)
                    or _RULE_LINE.match(next_line)):
                j += 1
                continue
            detail_lines.append(next_line)
            j += 1

        full_text = '\n'.join(detail_lines)

        # IBAN zuerst: Sie kann über Zeilen gebrochen oder in Gruppen gedruckt sein. Mit Leerzeichen statt Zeilenwechsel ist der Text
        # gleich lang, die Stellen gelten also für beide; danach steht sie am Stück da und fällt mit ihrem Feld weg.
        foreign_iban = ''
        found = pdftext.find_foreign_iban(' '.join(detail_lines))
        if found:
            foreign_iban, start, end = found
            full_text = full_text[:start] + foreign_iban + full_text[end:]

        cleaned_text = _SEPA_FIELD.sub('', full_text)
        cleaned_lines = [re.sub(r'\s{2,}', ' ', ln).strip()
                         for ln in cleaned_text.split('\n')]
        cleaned_lines = [ln for ln in cleaned_lines if ln]

        # Abschlussbuchungen des Auszugs haben keinen Empfänger. Eine Zahlung ist nur eine, wenn die Zeile einen Tag nennt („Abschluss per
        # 30.06.2025“): „Abschluss Vertrag 12“ gehört zu ihrem Zweck
        is_payment = any(word in trans_type.lower() for word in _PAYMENTS)
        abschluss_line = next(
            (ln for ln in cleaned_lines
             if re.match(r'^Abschluss\s.*\d{2}\.\d{2}\.' if is_payment else r'^Abschluss\s', ln, re.IGNORECASE)), None)
        if abschluss_line:
            recipient, reference_lines = 'VBR', [abschluss_line]
        else:
            recipient = cleaned_lines[0] if cleaned_lines else ''
            reference_lines = cleaned_lines[1:] if cleaned_lines else []

        booked = _booking_date(bu_tag, year, latest_day, _as_day(opened))

        transactions.append({
            'date': booked.isoformat() if booked else None,
            'recipient': recipient if recipient else trans_type,
            'reference': '\n'.join(reference_lines) if reference_lines else trans_type,
            'amount': amount,
            'foreign_iban': foreign_iban,
        })
        i = j
    return transactions


# Vergleich ohne Leerzeichen: neuere Auszüge liefern Kopf- und Fußzeilen
# zusammengezogen ("BittebeachtenSiedieHinweise…"), ältere mit Leerzeichen.
_TABLE_HEAD_KEY = 'bu-tagwertvorgang'
# Der Fuß jeder Seite: zwei Nummern („0128“, „000“), ein Schlüssel („K00009283“) und die Fußnote; ein kurzes Kennzeichen („5M“) steht je nach
# Auszug vor der Fußnote oder allein auf der Zeile darüber
_FORM_NUMBER, _FORM_KEY, _FORM_MARK = re.compile(r'^\d{3,4}$'), re.compile(r'^K\d{5,}$'), re.compile(r'^[A-Z0-9]{1,4}$')
_FORM_NUMBERS_AT_END = re.compile(r'(?:^|\n)\d{4}\n\d{3}$')
_FOOTNOTE = re.compile(r'bittebeachtensie.{0,12}hinweise')
# Verweise am Seitenwechsel („Übertrag auf Blatt 2 …“, „Fortsetzung von Blatt 1“), wie manche Volksbanken sie drucken; Umlaute gehen im
# PDF leicht verloren. „Grundbuch Musterstadt Blatt 1234“ und „Tageblatt“ sind keine.
_CARRY_LINE = re.compile(r'(?:.{0,2}bertrag|fortsetzung|weiter|siehe|zwischensaldo)(?:auf|von)?blatt[\d.,]+(?:vom[\d.,]+)?(?:eur[\d.,]*)?[sh+-]?$'
                         r'|blatt\d{1,2}(?:von\d{1,2}|folgt)?$')
# Saldozeilen („alter/neuer Kontostand vom …“) gehören zu keiner Buchung – nach der letzten stünden sie sonst in ihrem
# Verwendungszweck. Verglichen wird wie oben ohne Leerzeichen und klein.
_BALANCE_LINE_KEYS = ('alterkontostand', 'neuerkontostand')
# Neuere Auszüge rahmen „neuer Kontostand“ mit zwei Strichzeilen ein (nur Rahmenzeichen, U+2500–U+257F): Auch sie
# gehören zu keiner Buchung.
_RULE_LINE = re.compile(r'^[\u2500-\u257F]+$')
# Der Tag des alten Kontostands: die erste Zeile unter der Tabellenüberschrift
_OPENING_DAY = r'(?im)^alter\s*kontostand\s*vom\s*(\d{2}\.\d{2}\.\d{4})'
# Eine ganze Buchungszeile, auch die einer anderen Bank (ohne S/H)
_BOOKING_LINE = re.compile(r'^(\d{2})\.(\d{2})\. (\d{2})\.(\d{2})\. .*\d,\d{2}(?:[^\S\n]*[SH+-])?[^\S\n]*$', re.MULTILINE)


def _squash(text: str) -> str:
    """Zum Vergleich: Leerzeichen raus, klein."""
    return re.sub(r'\s+', '', text or '').lower()


def _table_top(lines: List[str]) -> Optional[int]:
    """Die Zeile der Tabellenüberschrift einer Seite, ``None`` ohne Tabelle (Hinweisseite)."""
    return next((i for i, line in enumerate(lines) if _squash(line).startswith(_TABLE_HEAD_KEY)), None)


def _has_foreign_bookings(page_text: str) -> bool:
    """Stehen auf dieser Seite Buchungen, aber nicht die Tabelle dieser Bank (der Auszug einer anderen in derselben Datei)? Sie liest niemand.
    Bei einer Buchung liegen beide Tage nah beieinander; „01.01. 31.03. Kontoführung 5,00“ auf der Hinweisseite nennt eine Zeitspanne."""
    if _table_top(page_text.split('\n')) is not None:
        return False
    return any(abs((int(found[2]) - int(found[4])) * 31 + int(found[1]) - int(found[3])) <= 10 for found in _BOOKING_LINE.finditer(page_text))


def _head_text(page_text: str) -> str:
    """Der Kopf einer Seite: alles über der Tabellenüberschrift; ``''`` für eine Seite ohne Tabelle (Hinweisseite, eine fremde Seite)."""
    lines = page_text.split('\n')
    return '\n'.join(lines[:_table_top(lines) or 0])


# Was der Kopf einer Seite über ihren Auszug nennt. Konto und IBAN (sie liest ``pdftext.extract_iban``) zählen nur auf seinem ersten Blatt:
# Ein Folgeblatt beginnt einen neuen Auszug nur mit einer anderen Nummer oder einem anderen Erstellungsdatum.
_HEAD_FIELDS = {
    'number': re.compile(r'Kontoauszug\s*Nr\.?\s*(\d+\s*/\s*\d{4})'),
    'created': re.compile(r'erstellt\s*am\s*(\d{2}\.\d{2}\.\d{4})'),
}
_HEAD_ACCOUNT = re.compile(r'Kontonummer[\s:]*(\d+)')
_LATER_SHEET = re.compile(r'Blatt\s*(?!1(?!\d))\d')


def page_head(page_text: str) -> dict:
    """Was der Kopf einer Seite über ihren Auszug sagt (Nummer, Erstellungsdatum, auf dem ersten Blatt auch Kontonummer und IBAN – nur, was
    dasteht), für ``pdftext.statement_sections``.

    Gelesen wird allein über der Tabellenüberschrift: Darunter stehen Buchungen, deren Zweck einen anderen Auszug nennen kann. Eine
    Seite ohne Tabelle (die Hinweisseite) sagt nichts und bleibt beim Auszug vor ihr."""
    head = _head_text(page_text)
    found = {name: pattern.search(head) for name, pattern in _HEAD_FIELDS.items()}
    said = {name: re.sub(r'\s', '', match.group(1)) for name, match in found.items() if match}
    if not _LATER_SHEET.search(head):
        account, iban = _HEAD_ACCOUNT.search(head), pdftext.extract_iban(head)
        said.update({'account': account.group(1)} if account else {}, **({'iban': iban} if iban else {}))
    return said


def page_parts(page_text: str) -> Tuple[str, List[str]]:
    """Den Rumpf einer Auszugsseite von Kopf und Fuß trennen: ``(Rumpf, Formularnummern im Fuß)``.

    Jede VBR-Seite trägt oben den Briefkopf bis zur Tabellenüberschrift
    "Bu-Tag Wert Vorgang" und unten Formularnummern plus die Fußnote
    "Bitte beachten Sie die Hinweise …". Beides steht zwischen den Zeilen
    einer Buchung, wenn sie über den Seitenumbruch läuft.

    Ohne diesen Schnitt wurde die Fußnote zum Empfänger und die echten
    Detailzeilen der Folgeseite gingen verloren – sie standen dort ohne
    ihre Kopfzeile.

    Seiten ohne Tabellenüberschrift (Hinweisseite am Ende) haben keinen Rumpf ('').

    Der Fuß steht hinter der letzten Buchung der Seite, zuunterst: Derselbe
    Satz im Zweck einer Buchung schneidet nichts ab. Er beginnt mit genau zwei
    Nummern vor dem Schlüssel; eine Zahl darüber gehört noch zur Buchung.
    Ohne die Fußnote sind nur diese Zeilen sicher Vordruck: der Schlüssel unter
    seinen beiden Nummern oder die Nummern allein am Ende der Seite. Fehlt auch
    das, bleibt jede Zeile stehen.
    """
    lines = page_text.split('\n')
    top = _table_top(lines)
    if top is None:
        return '', []
    body = [line.strip() for line in lines[top + 1:]]

    last = max((i for i, line in enumerate(body) if _NEXT_TRANSACTION.match(line)), default=-1)
    for at in range(len(body) - 1, last, -1):         # von unten
        if _FOOTNOTE.search(_squash(body[at])):
            marked = at >= 2 and _FORM_MARK.match(body[at - 1]) and _FORM_KEY.match(body[at - 2])
            end, below = at - 1 if marked else at, []
            break
        if at >= 2 and _FORM_KEY.match(body[at]) and _FORM_NUMBER.match(body[at - 1]) and _FORM_NUMBER.match(body[at - 2]):
            end, below = at + 1, body[at + 1:]
            break
    else:
        if not _FORM_NUMBERS_AT_END.search('\n'.join(body[last + 1:])):
            return '\n'.join(body), []
        end, below = len(body), []
    cut = end
    for form in (_FORM_KEY, _FORM_NUMBER, _FORM_NUMBER):
        if cut > 0 and form.match(body[cut - 1]):
            cut -= 1
    return '\n'.join(body[:cut] + below), body[cut:end]


def header_year(text: str) -> Optional[int]:
    """Auszugsjahr aus der Kopfzeile („Kontoauszug Nr. 1/2025“, sonst „erstellt am TT.MM.JJJJ“) oder ``None``."""
    m = re.search(r'Kontoauszug\s+Nr\.\s*\d+/(\d{4})', text)
    if not m:
        m = re.search(r'erstellt\s+am\s+\d{2}\.\d{2}\.(\d{4})', text)
    return int(m.group(1)) if m else None


def statement_year(text: str) -> int:
    """Auszugsjahr aus der Kopfzeile; Rückfall auf das laufende Jahr."""
    year = header_year(text)
    return year if year is not None else datetime.now().year


class VbrImporter(StatementImporter):
    """Volksbank Rottweil, Kontoauszug als PDF."""

    bank_code = 'VBR'
    name = 'Volksbank Rottweil (PDF)'

    @classmethod
    def detect(cls, filename: str, text: str) -> bool:
        return 'volksbank' in (text or '').lower() or 'vbr' in (filename or '').lower()

    def parse(self, filepath: str, text: Optional[str] = None) -> BankStatement:
        if text is None:
            text = pdftext.extract_text(filepath)
        pages: List[str] = []
        broken = False
        try:
            with pdfplumber.open(filepath) as pdf:
                for page in pdf.pages:
                    pages.append(page.extract_text() or '')
                    page.close()                    # die Seite ist gelesen: Der Speicher wächst nicht mit der Seitenzahl
        except Exception as e:
            if pdftext.out_of_memory(e):
                raise MemoryError from e          # kein halb gelesener Auszug (siehe ``pdftext.out_of_memory``)
            print(f"Error parsing transactions from {filepath}: {e}")
            pages, broken = [], True
        sections = pdftext.statement_sections(pages, page_head)
        if len(sections) < 2:
            return self._read(text, pages, broken)
        parts = [[pages[number] for number in section] for section in sections]
        statements = [self._read('\n'.join(part), part) for part in parts]
        statements[0].following = statements[1:]
        return statements[0]

    def _read(self, text: str, pages: List[str], broken: bool = False) -> BankStatement:
        """EINEN Auszug lesen: die Salden aus seinem *text*, alles andere aus seinen Seiten (*pages*). *broken*: Die Datei ließ sich
        nicht zu Ende lesen – ohne Buchungen, mit dem Befund ``parse_error``.

        Datum und Jahr stehen im Kopf seiner Seiten, das Konto im Kopf der ersten. Aus dem ganzen Text gelesen kämen sie auch aus einem
        Brief vor dem Auszug oder aus dem Zweck der ersten Buchung – dann stünden die Umsätze auf dem falschen Konto. Auch der Kopf einer
        späteren Seite zählt nicht: Fehlt das erste Blatt, kann er schon zum nächsten Auszug gehören."""
        heads = [head for head in map(_head_text, pages) if head]
        said = '\n'.join(heads) or text
        statement = BankStatement(
            bank_code=self.bank_code,
            iban=pdftext.extract_iban((heads or [text])[0]),
            document_date=pdftext.extract_date(said),
        )
        year = header_year(said)
        if year is None:
            # Ohne Jahr im Kopf bleibt nur das laufende – der Nutzer soll die Daten prüfen
            year = datetime.now().year
            statement.warnings.append('no_year')
        if broken:
            statement.warnings.append('parse_error')
        problems: List[str] = ['unparsed'] if any(map(_has_foreign_bookings, pages)) else []
        # Die bereinigten Seitenrümpfe werden zu EINEM Text verkettet und
        # dann gelesen: nur so findet eine Buchung, die über den
        # Seitenumbruch läuft, ihre Detailzeilen wieder.
        parts = [page_parts(page) for page in pages]
        rows = '\n'.join(body for body, _numbers in parts if body)
        for raw in parse_text(rows, year, latest=statement.document_date, problems=problems,
                              form_numbers={number for _body, numbers in parts for number in numbers}, opened=pdftext.extract_date(rows, _OPENING_DAY)):
            statement.transactions.append(StatementTransaction.from_dict(raw))
        for key in problems:
            if key not in statement.warnings:
                statement.warnings.append(key)
        # Fehlt eine Buchung (nicht lesbare Zeile, Seite), stimmt die Saldenrechnung nicht
        check_balance(statement, *pdftext.find_balances(text))
        return statement
