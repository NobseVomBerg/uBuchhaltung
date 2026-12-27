# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Textregeln für gewöhnliche PDFs: Rechnungsfelder aus dem Text einer Seite lesen. Grundsatz: **lieber leer als geraten.**

Der Text stammt aus einer hochgeladenen Datei. Deshalb arbeiten die Regeln auf Zeilen (``MAX_LINES`` Zeilen zu je höchstens
``MAX_LINE_CHARS`` Zeichen, Leerraum zusammengefasst), alle regulären Ausdrücke laufen in linearer Zeit, und es zählen nur
ASCII-Ziffern (``[0-9]``, nie ``\\d``). Beträge liest allein ``money.parse_amount``.

Jedes gelesene Feld nennt die Zeile, aus der es stammt: ``raw['fields'][<Feld>] = {value, source: 'rule', quote, page}``
(``page`` ist die Seite der Datei, 1-basiert). Die Art (``kind``) ist ``credit_note``, wenn eine der ersten Zeilen so beginnt,
sonst ``invoice`` – ohne Zeile steht dort ``{value, source: 'default'}``.

Bezeichnungen werden ohne Rücksicht auf Groß-/Kleinschreibung gefunden (``re.IGNORECASE`` statt ``casefold``: die Stellen im
Text bleiben dieselben, das Zitat und die Nummer behalten ihre Schreibweise) und stehen als ganze Wörter da (kein Buchstabe
davor oder dahinter).

* **Beträge**: ``1.234,56`` oder ``119,00`` – Komma und genau zwei Nachkommastellen, Tausenderpunkte nur in Dreiergruppen. Nicht
  gelesen wird, was nach einem Prozentsatz (``19,00 %``), einem Maß (``12,50 kg``) oder einem Einzelpreis (``à 85,00``)
  aussieht, ein Betrag, dessen Vorzeichen nicht eindeutig ist – davor ein Minus, Gedankenstrich oder eine öffnende Klammer
  (``− 119,00``, ``-€ 119,00``, ``(119,00)``), dahinter ein Minus oder ein Soll-/Haben-Zeichen (``119,00-``, ``119,00 €-``,
  ``119,00 CR``), dazwischen nur Leerraum und ein Währungszeichen; ``-119,00`` unmittelbar davor ist ein negativer Betrag –
  und eine Zahl, die der Rest einer Gruppierung sein kann (``1 234,56``, ``1'234,56``): Ein falscher Betrag wiegt schwerer
  als ein leeres Feld.
* **Bezeichnung → Betrag**: der erste Betrag HINTER der Bezeichnung in derselben Zeile; steht dazwischen die Gegenbezeichnung
  (Brutto: netto/zzgl, Netto: brutto/inkl) oder eine Zahl, die sich nicht lesen lässt, zählt das Paar nicht. Brutto und Netto
  haben Ränge; nur der beste Rang, der überhaupt einen Treffer hat, zählt.
* **Brutto ist der ganze Betrag, kein Teil davon** (``_whole_amount``): Es zählt weder etwas, das im Gesamtbetrag steckt („Im
  Gesamtbetrag enthaltene MwSt 19 %: 19,00“, „inkl. 4,90 EUR Versand“), noch das, was nach einem Abzug bleibt („abzgl. Skonto“),
  noch ein Betrag, zu dem die Steuer noch kommt („100,00 EUR zzgl. 19 % MwSt“, auch in der Zeile darunter). Ist der größte Betrag die
  Summe der übrigen (Netto, Steuer, Brutto), ist er das Brutto; stehen sonst mehrere unmittelbar nebeneinander, ist es offen.
* **Eine schwächere Bezeichnung ersetzt das Brutto nicht durch weniger** (``_gross_hits``): Nennt die stärkere Zeile es nicht
  sicher, zählt der nächste Rang nur mit einem Betrag, der nicht kleiner ist als der größte dieser Zeile – „Zu zahlen: 69,00“
  nach einer Anzahlung ist kein Gesamtbetrag – oder den die Steuer des Belegs beweist (Netto + Steuer, die Satzprobe). Zählt
  keiner, bleibt das Feld leer (``bad_gross_minor``). Mehr als „zu zahlen“ unter „total“ oder „brutto“ gilt nur mit einem Beweis:
  der Steuer, oder der Unterschied steht bei einer Zahlung oder beim Skonto.
* **Steuer**: Zeilen mit mwst/ust/umsatzsteuer/mehrwertsteuer (nicht die der USt-IdNr. und Steuernummer, und nicht die, in
  denen schon eine Brutto- oder Nettobezeichnung den Betrag beansprucht: „Gesamtbetrag inkl. 19 % MwSt. 119,00“). Der Betrag steht
  HINTER dem Steuerwort: Steht dort genau einer, ist er die Steuer – außer ein „auf“, „von“ oder „aus“ steht zwischen dem
  Steuerwort und ihm (``19 % MwSt auf 100,00``: er ist die Basis). Stehen dort mehrere (``USt 19% 100,00 19,00 119,00``) und nennt
  die Zeile genau einen Satz, ist die Steuer der Betrag, der als einziger die Satzprobe gegen einen ANDEREN Betrag der Zeile
  besteht (Basis × Satz = Steuer auf den Cent, oder die im Brutto enthaltene Steuer); ohne Satz, ohne einen oder mit mehreren
  solchen Beträgen liefert die Zeile keine Steuer. Mehrere Sätze ergeben ``raw['tax_breakdown']``.
* **Währung**: Maßgeblich ist, was unmittelbar am gelesenen Betrag steht (davor oder dahinter, nur Leerraum dazwischen): ``€`` oder
  ``EUR`` ist Euro, ``$``, ``£``, ``USD``, ``CHF`` und ``GBP`` machen den Betrag fremd. Das gilt für das Brutto, ohne Brutto für
  Netto und Steuer. Steht am Betrag nichts, gilt der ganze Text: Euro, wenn er Euro nennt – aber nennt er ein fremdes Kürzel an
  einer Zahl und Euro nur außerhalb von Zahlen (``EUR-Konto``), sind die Beträge fremd.
* **Mehrere Werte für ein Feld**: Sind alle gleich, gilt der Wert. Sind sie verschieden, bleibt das Feld leer (``conflict_<Feld>``)
  – bei Brutto, Netto und Steuer nur dann nicht, wenn GENAU EINE Kombination die Summenprobe besteht (``by_checksum``).
* **Summenprobe** (``raw['checks']``): ``sum`` = Netto + Steuer = Brutto, ``rate`` = Netto × Satz = Steuer auf den Cent (nur bei
  genau einem Satz), je ``ok``, ``mismatch`` oder ``incomplete``.
"""
import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import product, takewhile
from typing import Optional

import receipt_reading as package
from money import SCALE, parse_amount, tax_from_gross, tax_from_net, to_minor

from . import NAME_LIMIT, NUMBER_LIMIT, RAW_LIST_LIMIT, RAW_STRING_LIMIT, VAT_ID_LIMIT, Reading, clean_text

MAX_LINES = 5000                 # so viele Zeilen werden höchstens gelesen
MAX_LINE_CHARS = 300             # so viele Zeichen je Zeile
SENDER_LINES = 15                # Absender: die ersten Zeilen der ersten, die letzten der letzten gelesenen Seite
KIND_LINES = 20                  # Art: so viele Zeilen vom Anfang
MAX_SENDER_CHARS = 80            # ein Name ist nicht länger
MAX_CANDIDATES = 8               # so viele verschiedene Werte je Feld werden noch gegeneinander geprüft
MAX_RATES = 8                    # so viele Steuersätze eines Belegs werden noch gelesen
MAX_LINE_AMOUNTS = 8             # so viele Beträge darf eine Steuerzeile nennen, damit die Satzprobe zwischen ihnen entscheidet
YEARS = (1990, 2100)             # ein Belegdatum liegt in diesen Jahren
CENT = 10 ** (SCALE - 2)         # ein Cent in Minor Units
_LINE_HEAD = MAX_LINE_CHARS * 4  # so viel einer Zeile wird angesehen, bevor der Leerraum zusammengefasst wird

_SPACES = str.maketrans({'\N{NO-BREAK SPACE}': ' ', '\N{NARROW NO-BREAK SPACE}': ' '})


# ── Zeilen ───────────────────────────────────────────────────────────────────

def _words(*alternatives: str) -> re.Pattern:
    """Eine der Bezeichnungen als ganzes Wort, ohne Rücksicht auf Groß-/Kleinschreibung. Die Wortgrenze ist selbst gebaut: ``\\b``
    zählt Ziffern und ``_`` zu den Wörtern, hier zählen nur Buchstaben (``19%MwSt`` und ``MwSt19`` sind Treffer)."""
    return re.compile(r'(?<![^\W\d_])(?:' + '|'.join(alternatives) + r')(?![^\W\d_])', re.IGNORECASE)


# Der Apostroph vor der Zahl (``1'234,56``) ist wie ein Punkt, Komma oder eine Ziffer: Dann ist es der Rest einer Zahl
_AMOUNT = re.compile(r"(?<![0-9.,'\N{RIGHT SINGLE QUOTATION MARK}])-?(?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+),[0-9]{2}(?![0-9])")
_PERCENT = re.compile(r' ?%')
_DASH = '-\N{MINUS SIGN}\N{EN DASH}\N{EM DASH}'
# Das Vorzeichen eines Betrags ist nur eindeutig, wenn es unmittelbar vor der Zahl steht (``-119,00``). Davor ein Minus, Gedankenstrich
# oder eine öffnende Klammer, dahinter ein Minus oder ein Soll-/Haben-Zeichen (``CR``, ``DR``, ``S``, ``H``) – dazwischen nur Leerraum
# und ein Währungszeichen (``- € 119,00``, ``(€ 119,00)``, ``119,00 €-``) – lässt es offen: Der Betrag wird nicht gelesen. Ein Minus,
# dem ein Buchstabe folgt (``119,00 EUR-Konto``), ist ein Bindestrich, und eins mit Leerraum davor und einer Ziffer dahinter
# (``119,00 -5,00``) gehört zur nächsten Zahl. Alle Muster haben nur beschränkte Teile: lineare Laufzeit.
_MARK = r'(?:€|EUR|\$|USD|CHF|GBP|£)'
_SIGN_BEFORE = re.compile(r'[' + _DASH + r'(] ?(?:' + _MARK + r' ?)?\Z')
_SIGN_AFTER = re.compile(r' ?(?:' + _MARK + r' ?)?(?:(?<! )[' + _DASH + r'](?![A-Za-z])|(?<= )[' + _DASH + r'](?![A-Za-z0-9])'
                         r'|(?:CR|DR|S|H)(?![A-Za-z]))')
_SIGN_REACH = 6                  # so weit vor dem Betrag wird nach einem Vorzeichen gesucht: Minus, Leerraum, ``EUR``, Leerraum
_WORD_REACH = 8                  # … und so weit nach „à“, „je“, „bis“, „zum“
_UNIT = (r' ?(?:(?i:kg|km|kwh|std|stunden?|stk|stck|stück|tage?|nächte?|wochen?|monate?|liter|ltr|lfm|paar)|g|t|ml|l|L|cm|mm|qm|cbm|h'
         r'|m[23²³]?(?!\.)|St\.(?= ?(?:[0-9]|\Z)))(?![^\W_])')
_UNIT_AFTER = re.compile(_UNIT)                                                # „Paketgewicht brutto: 12,50 kg“ ist kein Geld
# „12 Std. à 85,00“, „12 x 85,00“: ein Einzelpreis
_EACH_BEFORE = re.compile(r'(?:(?<![^\W\d_])(?:x|à|je)|×) ?(?:' + _MARK + r' ?)?\Z', re.IGNORECASE)
_GROUP_BEFORE = re.compile(r'(?<![0-9.,m])[0-9]{1,3} \Z')                      # „1 234,56“ – nicht „5,00 m2 119,00“
# Was unmittelbar an einem Betrag steht (davor oder dahinter, nur ein Leerzeichen dazwischen): ein Euro- oder ein fremdes Zeichen
_MARK_AFTER = re.compile(r' ?(?:(?P<euro>€|EUR(?![A-Za-z]))|(?P<foreign>[$£]|(?:USD|CHF|GBP)(?![A-Za-z])))')
_MARK_BEFORE = re.compile(r'(?:(?P<euro>€|(?<![A-Za-z])EUR)|(?P<foreign>[$£]|(?<![A-Za-z])(?:USD|CHF|GBP))) ?\Z')
_MARK_REACH = 4                  # so weit vor dem Betrag wird nach einem Währungszeichen gesucht: ``EUR`` und ein Leerzeichen


def _scan_amounts(text: str) -> list:
    """``[(Stelle, Ende, Minor Units)]`` der Beträge einer Zeile (siehe Kopf des Moduls), in der Reihenfolge der Zeile."""
    found = []
    for match in _AMOUNT.finditer(text):
        start, end = match.span()
        digits = match.group()
        # ``19,00 %`` ist ein Satz, ``119,00-`` hat kein klares Vorzeichen, ``12,50 kg`` ist ein Maß, ``à 85,00`` ein Einzelpreis
        if (_PERCENT.match(text, end) or _SIGN_AFTER.match(text, end) or _UNIT_AFTER.match(text, end)
                or _EACH_BEFORE.search(text, max(0, start - _WORD_REACH), start)):
            continue
        if not digits.startswith('-') and _SIGN_BEFORE.search(text, max(0, start - _SIGN_REACH), start):
            continue
        integer = digits.lstrip('-').split(',')[0]
        if len(integer) == 3 and _GROUP_BEFORE.search(text, max(0, start - 5), start):
            continue
        try:
            found.append((start, end, to_minor(parse_amount(digits))))
        except ValueError:                                  # zu groß
            continue
    return found


def _currency_at(text: str, start: int, end: int) -> Optional[str]:
    """Was unmittelbar am Betrag ``text[start:end]`` steht: ``'EUR'`` (Euro-Zeichen oder -Kürzel), ``'foreign'`` (``$``, ``£``,
    ``USD``, ``CHF``, ``GBP``) oder ``None``. Steht beides da, gilt ``'foreign'``."""
    found = [mark for mark in (_MARK_BEFORE.search(text, max(0, start - _MARK_REACH), start), _MARK_AFTER.match(text, end)) if mark]
    if any(mark.group('foreign') for mark in found):
        return 'foreign'
    return 'EUR' if found else None


class _Line:
    """Eine Zeile (Leerraum zusammengefasst) und die Seite der Datei, auf der sie steht."""
    __slots__ = ('text', 'page', '_found', '_starts')

    def __init__(self, text: str, page: int):
        self.text = text
        self.page = page
        self._found = None
        self._starts = None

    def amounts(self) -> list:
        """``[(Stelle, Ende, Minor Units)]`` der Beträge der Zeile, einmal gelesen."""
        if self._found is None:
            self._found = _scan_amounts(self.text)
            self._starts = [start for start, _end, _minor in self._found]
        return self._found

    def amount_after(self, position: int):
        """``(Stelle, Ende, Betrag)`` des ersten Betrags ab ``position``, sonst ``None``."""
        found = self.amounts()
        index = bisect_left(self._starts, position)
        return found[index] if index < len(found) else None

    def amounts_after(self, position: int) -> list:
        """Alle Beträge ab ``position``, in der Reihenfolge der Zeile."""
        found = self.amounts()
        return found[bisect_left(self._starts, position):]


def _lines(pages) -> list:
    """Die Zeilen aller Seiten in der Reihenfolge der Datei, ohne leere. ``pages.numbers`` (``pdf_text.PageTexts``) nennt die
    Seiten der Datei; ohne sie zählen die Seiten von 1 an."""
    numbers = getattr(pages, 'numbers', None) or []
    lines = []
    for position, page in enumerate(pages):
        number = numbers[position] if position < len(numbers) else position + 1
        for raw in str(page).splitlines():
            text = ' '.join(raw[:_LINE_HEAD].translate(_SPACES).split())[:MAX_LINE_CHARS]
            if text:
                lines.append(_Line(text, number))
                if len(lines) >= MAX_LINES:
                    return lines
    return lines


def _quote(text: str) -> str:
    return clean_text(text, RAW_STRING_LIMIT) or ''


@dataclass
class _Hit:
    value: object
    text: str
    page: int
    currency: Optional[str] = None  # bei einem Betrag: was unmittelbar an ihm steht (``_currency_at``)
    at_least: int = 0               # beim Brutto ohne Wert: so groß ist es mindestens (``_gross_after``)
    rest: bool = False              # „noch zu zahlen“, „zu zahlen 0,00“


def _distinct(hits: list) -> list:
    """Die Treffer mit je einem Wert, der erste jedes Werts, in der Reihenfolge des Dokuments."""
    first = {}
    for hit in hits:
        first.setdefault(hit.value, hit)
    return list(first.values())


def _best_rank(lines: list, ranks: list, pick) -> list:
    """Die Treffer des besten Rangs, der überhaupt einen hat. ``ranks``: je Rang ein Muster für die Bezeichnung;
    ``pick(Zeile, Treffer der Bezeichnung)`` liefert den Wert dahinter, einen fertigen ``_Hit`` oder ``None``."""
    for pattern in ranks:
        hits = []
        for line in lines:
            for label in pattern.finditer(line.text):
                value = pick(line, label)
                if value is not None:
                    hits.append(value if isinstance(value, _Hit) else _Hit(value, line.text, line.page))
        if hits:
            return hits
    return []


# ── Beträge: Brutto, Netto ───────────────────────────────────────────────────

_GROSS = [
    _words('rechnungsbetrag', 'gesamtbetrag', 'bruttobetrag', 'endbetrag', 'gesamtsumme', 'summe brutto', 'gesamt brutto'),
    _words('zahlbetrag', 'zu zahlender betrag', 'zu zahlen'),
    _words('brutto', 'total'),
]
_TO_PAY = 1                      # der Rang von „zu zahlen“: Nach einer Anzahlung ist das weniger als das Brutto
_NET = [
    _words('summe netto', 'nettobetrag', 'gesamt netto', 'nettosumme'),
    _words('zwischensumme'),
    _words('netto'),
]
_NOT_NET = re.compile(r'brutto|inkl', re.IGNORECASE)
_LIKE_AMOUNT = re.compile(r"(?<![0-9.,'\N{RIGHT SINGLE QUOTATION MARK}])"
                          r"(?:[0-9]{1,3}(?: [0-9]{3})+|[0-9]+(?:[.,'\N{RIGHT SINGLE QUOTATION MARK}][0-9]{3})*)[.,][0-9]{2}"
                          r'(?![0-9.,])(?! ?%)(?!' + _UNIT + r')')
_DATE_BEFORE = re.compile(r'(?<![^\W\d_])(?:bis|zum|vom|am|nr\.?) \Z', re.IGNORECASE)      # „bis zum 15.03“, „Nr. 2026.12“
# Eine Zeile, in der schon eine Brutto- oder Nettobezeichnung den Betrag beansprucht, gibt keinen Steuerbetrag her
_OWNS_AMOUNT = [_GROSS[0], _GROSS[1], _words('brutto'), *_NET]


def _unread_number(text: str, start: int, end: int) -> Optional[int]:
    """Die erste Zahl zwischen ``start`` und ``end``, die ein Betrag sein will, aber nicht als einer gelesen ist (``(119,00)``, ``1 234,56``,
    ``1,234.56``) – kein Satz, kein Maß, kein Datum und kein Einzelpreis –, in Minor Units: Steht sie zwischen Bezeichnung und Betrag,
    gehört die Bezeichnung zu ihr, und der Betrag dahinter ist ein anderer."""
    for number in _LIKE_AMOUNT.finditer(text, start, end):
        before = (text, max(0, number.start() - _WORD_REACH), number.start())
        if not _DATE_BEFORE.search(*before) and not _EACH_BEFORE.search(*before):
            return int(re.sub('[^0-9]', '', number.group())) * CENT
    return None


def _amount_after(counter: re.Pattern):
    def pick(line: _Line, label):
        found = line.amount_after(label.end())
        if (found is None or counter.search(line.text, label.end(), found[0])
                or _unread_number(line.text, label.end(), found[0]) is not None):
            return None
        return _Hit(found[2], line.text, line.page, _currency_at(line.text, found[0], found[1]))
    return pick


# ── Brutto: der ganze Betrag, kein Teil davon ────────────────────────────────

# Ein Steuerwort – nicht „USt-IdNr.“, „Steuer-Nr.“
_TAX = r'(?:mwst|ust|vat|(?:umsatz|mehrwert)?steuer(?:n|betrag|anteil)?)(?![^\W\d_])(?!\.?[ -]{0,2}(?:id|nr|nummer))'
_PERCENTAGE = r'[0-9]{1,2}(?:,[0-9]{1,2})? ?%'
_TAX_NAMED = re.compile(r'(?<![^\W\d_])' + _TAX, re.IGNORECASE)
_TAX_HINT = re.compile(r'%|(?<![^\W\d_])' + _TAX, re.IGNORECASE)
_INCLUDING = re.compile(r'(?<![^\W\d_])(?:inkl|incl|einschl|(?:mit|inc)(?![^\W\d_]))', re.IGNORECASE)
_TAX_INCLUDED = re.compile(_TAX + r'\.? ?(?:inkl|incl|einschl|enthalten)', re.IGNORECASE)             # „MwSt. inkl.“, „MwSt. enthalten“
# Eine Klammer, die nur etwas zum Brutto anmerkt: „(inkl. 19 % MwSt.)“, „(MwSt. enthalten)“, „(19 % MwSt.)“
_REMARK = re.compile(r'\((?=[^()]*' + _TAX + r')(?=[^()]*(?:inkl|incl|inc\.|einschl|mit |enth|[0-9] ?%))[^()]*\)', re.IGNORECASE)
# Der Beleg ist ohne Umsatzsteuer gestellt (``_has_no_tax``) …
_NO_TAX_AT_ALL = re.compile(r'§ ?(?:13b|19|25[ab]?)(?![0-9a-z])[^§]{0,30}(?:ustg|umsatzsteuerg)|kleinuntern|differenzbest|steuerschuldner', re.IGNORECASE)
# … oder diese Zeile sagt, dass es keine Steuer gibt, die fehlen oder darin stecken könnte
_TAX_FREE = re.compile(r'§ ?(?:4|13b|19|25[ab]?)(?![0-9a-z])|kleinuntern|differenzbest|(?:mwst|ust|steuer)\.?-?frei|steuerbefr|steuerschuldner'
                       r'|reverse.charge|(?<![^\W\d_])kein[^ ]* (?:[^ ]+ ){0,2}?' + _TAX
                       + r'|' + _TAX + r'\.? nicht (?!enth|inkl|incl)|(?<![0-9.,])0(?:,0+)? ?% ?' + _TAX, re.IGNORECASE)
_LABEL_REACH = 5                 # so weit vor der Bezeichnung wird nach „im “, „am “, „vom “, „noch “ gesucht
_IN_THE_GROSS = re.compile(r'(?<![^\W\d_])(?:im|am|vom) \Z', re.IGNORECASE)         # „im Gesamtbetrag“: Was folgt, steckt darin …
_AMOUNTS_TO = re.compile(r' (?:von|über|i\. ?H\. ?v\.|in Höhe von) ' + _MARK + r'? ?', re.IGNORECASE)     # … außer „im Gesamtbetrag von …“
_REMAINDER = re.compile(r'(?<![^\W\d_])noch \Z', re.IGNORECASE)                     # „noch zu zahlen“: der Rest
_CONTAINED = re.compile(r'(?<![^\W\d_])(?:enth|beinhalt|dar[ia]n|davon|lohn(?:kosten|anteil)|arbeits(?:kosten|lohn))', re.IGNORECASE)
# Was davon abgeht: „abzgl. 2 % Skonto“, „nach Abzug der Anzahlung“ – nicht „ohne Abzug“, „vor Skonto“, „(skontofähig)“
_REDUCED = re.compile(r'(?<!ohne )(?<!ohne jeden )(?<!ohne weiteren )(?<![^\W\d_])'
                      r'(?:(?:abz[^ ]*|nach|bei|mit|minus) (?:[^ ]+ ){0,5}?(?<!ohne )(?<!kein )(?<!vor )[^ ]*skonto'
                      r'|abz[^ ,;]* (?:[^ ,;]+ ){0,3}?(?:anzahl|abschl|vorausz|zahlung))', re.IGNORECASE)
# Eine Zeile über Geld, das schon geflossen ist oder abgezogen werden darf: Ihr Betrag ist der Unterschied zwischen Brutto und „zu zahlen“
_PAID = re.compile(r'anzahl|abschl|vorausz|akonto|skonto|(?<![^\W\d_])(?:(?:be|ge)?zahlt|zahlung(?:en)?|erhalten)(?![^\W\d_])', re.IGNORECASE)
_PAID_ALREADY = re.compile(r'(?<![^\W\d_])(?:abz(?:gl|[uü]e?gl)|(?:(?:be|ge)zahlt|erhalten)(?![^\W\d_]))', re.IGNORECASE)
_NET_NAMED = re.compile(r'netto', re.IGNORECASE)
_ON_TOP = re.compile(r'zzgl|zuz[uü]e?gl|exkl|excl', re.IGNORECASE)
_TO_THE_TAX = r'[^\W\d_]*\.? ?(?:(?!inkl|incl|einschl)[^ ,;]+ ){0,3}?'
_TAX_OR_RATE = r'(?:(?:' + _PERCENTAGE + r' ?)?' + _TAX + r'|' + _PERCENTAGE + r'(?= ?(?:\Z|[,;.)])))'
# Die Steuer kommt noch dazu: „zzgl. 19 % MwSt“, „zuzüglich der gesetzlichen MwSt“, „+ 19 %“ – nicht „zzgl. Versand“ …
_TAX_ADDED = re.compile(r'(?:(?<![^\W\d_])(?:zzgl|zuz[uü]e?gl)' + _TO_THE_TAX + r'|(?:(?<![^\W\d_])plus |\+ ?)(?:ges[^ ]* )?)' + _TAX_OR_RATE, re.IGNORECASE)
# … oder sie fehlt: „exkl. MwSt“, „ohne MwSt“, „MwSt nicht enthalten“ – nicht „ohne Abzug“
_TAX_LEFT_OUT = re.compile(r'(?<![^\W\d_])(?:(?:(?:exkl|excl)' + _TO_THE_TAX + r'|ohne (?:ges[^ ]* )?)' + _TAX_OR_RATE
                           + r'|' + _TAX + r'\.? (?:noch )?nicht (?:enth|inkl|incl))', re.IGNORECASE)
# „100,00 EUR netto“, „100,00 EUR (netto)“ – nicht „netto Kasse“
_NET_BEHIND = re.compile(r' ?' + _MARK + r'?,? ?\(?netto(?= ?(?:\Z|[,;.)+/]|zzgl|zuz|plus|und ))', re.IGNORECASE)
_INCLUDING_AT_END = re.compile(r'(?<![^\W\d_])(?:inkl|incl|einschl)[^\W\d_]*\.? ?' + _MARK + r'? ?\Z', re.IGNORECASE)
_NEXT_AMOUNT = re.compile(r'\.?:? ?' + _MARK + r'? ?\Z', re.IGNORECASE)                                   # „(ohne MwSt. 100,00 EUR)“
_WORD_BEHIND = re.compile(r' ?' + _MARK + r'? ?(?!' + _MARK + r')[^\W\d_]', re.IGNORECASE)              # „inkl. 4,90 EUR Versand“
# Was zwischen zwei Spalten einer Zeile steht: Währungszeichen, Leerraum, ein Trenner und ein Steuersatz
_SAME_ROW = re.compile(r' ?' + _MARK + r'?[ |+=/;]*(?:' + _PERCENTAGE + r' ?)?' + _MARK + r'? ?', re.IGNORECASE)
_TAX_SHARE = 4                   # in einem Brutto steckt höchstens ein Viertel Steuer: „inkl. MwSt 19,00 … 119,00“


def _amount_row(text: str, amounts: list) -> list:
    """Der erste Betrag und die, die unmittelbar neben ihm stehen (eine Tabellenzeile), mit demselben Vorzeichen und in derselben Währung."""
    row = 1
    while (row < len(amounts) and (amounts[row][2] < 0) == (amounts[0][2] < 0)
           and _SAME_ROW.fullmatch(text, amounts[row - 1][1], amounts[row][0])
           and len({_currency_at(text, start, end) for start, end, _minor in amounts[row - 1:row + 1]} - {None}) < 2):
        row += 1
    return amounts[:row]


def _is_the_sum(amounts: list, largest: tuple) -> bool:
    """Ist der größte Betrag die Summe der übrigen – aller oder der ersten der Zeile (Netto, Steuer, Brutto, dahinter das Skonto)?"""
    total = 0
    for count, amount in enumerate(amounts, 1):
        total += amount[2]
        if count > 2 and total == 2 * largest[2] and largest in amounts[:count]:
            return True
    return False


def _whole_amount(text: str, label, amounts: list, unread: Optional[int], untaxed: bool, tax_below: bool) -> Optional[tuple]:
    """Der Betrag aus ``amounts`` (alle hinter der Bezeichnung), der das ganze Brutto ist – oder ``None``: Die Zeile nennt etwas anderes, oder es
    ist offen, welcher der Beträge es ist. ``unread``: die Zahl vor dem ersten Betrag, die keiner ist (``_unread_number``); ``untaxed``: Der
    Beleg ist ohne Umsatzsteuer gestellt; ``tax_below``: Die nächste Zeile beginnt mit „zzgl. 19 % MwSt“."""
    (start, end, minor), row = amounts[0], _amount_row(text, amounts)
    largest = max(amounts, key=lambda amount: abs(amount[2]))
    bigger_follows = largest is not amounts[0]
    before, between = text[max(0, label.start() - _LABEL_REACH):label.start()], text[label.end():start]
    behind = text[end:amounts[1][0] if len(amounts) > 1 else len(text)]
    tax_free = bool(_TAX_FREE.search(between) or _TAX_FREE.search(behind))
    no_tax = tax_free or untaxed

    # 1. etwas, das im Brutto steckt („Im Gesamtbetrag enthaltene MwSt …“), oder das, was nach einem Abzug bleibt („abzgl. Skonto“)
    bare = _REMARK.sub(' ', between)
    remarked = _TAX_INCLUDED.sub(' ', bare)
    tax, including = _TAX_NAMED.search(remarked), _INCLUDING.search(remarked)
    contained = ((_IN_THE_GROSS.search(before) and not _AMOUNTS_TO.fullmatch(between)) or (_CONTAINED.search(remarked) and not tax_free)
                 or (tax and not (including and including.start() < tax.start()) and not no_tax))
    if contained or _REDUCED.search(between):
        return None

    # 2. Vor dem Betrag steht eine Zahl, die sich nicht lesen lässt – außer der Steuer: „inkl. MwSt (19,00 EUR) 119,00 EUR“
    if unread is not None:
        tax_word = _TAX_NAMED.search(text, label.end(), start)
        if not tax_word or _unread_number(text, label.end(), tax_word.start()) is not None or unread >= abs(minor):
            return None

    # 3. Der größte Betrag ist die Summe der übrigen: Netto, Steuer, Brutto – nicht „39,95 inkl. MwSt, offen 20,00, gesamt 59,95“
    net = _NET_NAMED.search(between) and not untaxed
    hint = _TAX_HINT.search(text, end, largest[0])
    added = hint and not _INCLUDING.search(text, end, hint.start()) and not _CONTAINED.search(text, end, hint.start())
    if _is_the_sum(amounts, largest) and (added or (largest in row and not net)):
        return largest

    # 4. ein Betrag, zu dem noch etwas kommt; „inkl. 4,90 EUR Versand“; „inkl. MwSt 19,00 … 119,00“
    net = net or (not untaxed and _NET_BEHIND.match(behind) and (bigger_follows or len(amounts) == 1))
    left_out = _TAX_LEFT_OUT.search(behind)
    if left_out and len(amounts) > 1 and abs(amounts[1][2]) < abs(minor) and _NEXT_AMOUNT.match(behind, left_out.end()):
        left_out = None                                                      # „119,00 EUR (ohne MwSt. 100,00 EUR)“: Das nennt den nächsten Betrag
    lacks_tax = not no_tax and (_TAX_ADDED.search(between) or _TAX_ADDED.search(behind) or _TAX_LEFT_OUT.search(between) or left_out
                                or (tax_below and not including and not _GROSS[-1].search(between)))
    only_named_with = _INCLUDING_AT_END.search(between) and _WORD_BEHIND.match(behind)
    tax_first = bigger_follows and _TAX_NAMED.search(bare) and abs(largest[2]) >= _TAX_SHARE * abs(minor)
    if net or lacks_tax or _ON_TOP.search(between) or only_named_with or tax_first:
        return None

    # 5. der erste Betrag – wenn kein zweiter unmittelbar daneben steht
    filled = [amount for amount in row if amount[2]] or row[:1]              # „119,00 0,00“: eine leere Spalte
    return filled[0] if len({amount[2] for amount in filled}) == 1 else None


# ── Steuer ───────────────────────────────────────────────────────────────────

_TAX_WORD = _words('mwst', 'ust', 'umsatzsteuer', 'mehrwertsteuer')
_TAX_IDENTIFIER = re.compile(r'ust-id|ustid|ust\.-id|umsatzsteuer-id|steuernummer|steuer-nr', re.IGNORECASE)
_RATE = re.compile(r'(?<![0-9.,])([0-9]{1,2}(?:,[0-9]{1,2})?) ?%')
_BASIS_WORD = _words('auf', 'von', 'aus')    # ``19 % MwSt auf 100,00``: Der Betrag dahinter ist die Basis, nicht die Steuer


@dataclass
class _TaxLine:
    rate: Optional[Decimal]        # in Prozent (19), ``None``: die Zeile nennt keinen Satz
    value: int
    text: str
    page: int
    currency: Optional[str] = None  # was unmittelbar am Betrag steht (``_currency_at``)


@dataclass
class _TaxChoice:
    """Eine Möglichkeit, die Steuer des Belegs zu lesen: die Zeilen, aus denen sie sich zusammensetzt, und ihre Summe."""
    value: int
    lines: list


def _matches_net(net: int, tax: int, rate) -> bool:
    """Netto × Satz = Steuer, auf den Cent – die Satzprobe. ``rate`` in Prozent."""
    return abs(tax_from_net(net, rate) - tax) <= CENT


def _tax_fits(tax: int, basis: int, rate) -> bool:
    """Passt ``tax`` zu ``basis`` und dem Satz, auf den Cent: als Steuer auf ein Netto (die Satzprobe) oder als die im Brutto
    enthaltene Steuer (Brutto × Satz / (1 + Satz))?"""
    return _matches_net(basis, tax, rate) or abs(tax_from_gross(basis, rate) - tax) <= CENT


def _tax_amount(line: _Line, word, rate: Optional[Decimal]):
    """Der Steuerbetrag einer Zeile mit Steuerwort (``word``: der Treffer) als ``(Stelle, Ende, Minor Units)`` – oder ``None``: Die Zeile
    liefert keine Steuer. Steht HINTER dem Steuerwort genau ein Betrag, ist er es – außer ein „auf“, „von“ oder „aus“ steht dazwischen,
    dann ist er die Basis. Stehen dort mehrere, entscheidet die Satzprobe: Gilt in der Zeile genau ein Satz, ist es der Betrag, der als
    einziger (gleiche Werte zählen einmal) zu einem ANDEREN Betrag der Zeile passt; sonst – ohne Satz, mit mehreren Sätzen oder
    mehr als ``MAX_LINE_AMOUNTS`` Beträgen (eine Tabellenzeile; die Probe wäre quadratisch) – liefert die Zeile keine Steuer."""
    amounts = line.amounts()
    after = [amount for amount in amounts if amount[0] >= word.start()]
    if not after:
        return None
    if len(after) == 1:
        return None if _BASIS_WORD.search(line.text, word.end(), after[0][0]) else after[0]
    if rate is None or len(amounts) > MAX_LINE_AMOUNTS:
        return None
    fitting = [amount for amount in after
               if any(_tax_fits(amount[2], other[2], rate) for other in amounts if other[0] != amount[0])]
    return fitting[0] if len({amount[2] for amount in fitting}) == 1 else None


def _tax_lines(lines: list) -> list:
    found = []
    for line in lines:
        word = _TAX_WORD.search(line.text)
        if word is None or _TAX_IDENTIFIER.search(line.text) or any(p.search(line.text) for p in _OWNS_AMOUNT):
            continue
        rates = {Decimal(match.group(1).replace(',', '.')) for match in _RATE.finditer(line.text)}
        rate = rates.pop() if len(rates) == 1 else None
        amount = _tax_amount(line, word, rate)
        if amount is not None:
            found.append(_TaxLine(rate, amount[2], line.text, line.page, _currency_at(line.text, amount[0], amount[1])))
    return found


def _tax_choices(tax_lines: list) -> Optional[list]:
    """Die Möglichkeiten, die Steuer zu lesen: die Zeilen mit Satz zusammen (je Satz ein Betrag), jeder Betrag einer Zeile ohne
    Satz für sich; gleiche Summen nur einmal. Gibt es je Satz mehrere Beträge, gibt es mehrere Kombinationen. ``None``: zu viele."""
    rated, unrated = {}, {}
    for line in tax_lines:
        if line.rate is None:
            unrated.setdefault(line.value, line)
        else:
            rated.setdefault(line.rate, {}).setdefault(line.value, line)
    choices = []
    if rated:
        groups = [list(by_value.values()) for by_value in rated.values()]
        combinations = 1
        for group in groups:
            combinations *= len(group)
        if len(groups) > MAX_RATES or combinations > MAX_CANDIDATES:
            return None
        choices += [_TaxChoice(sum(line.value for line in combo), list(combo)) for combo in product(*groups)]
    choices += [_TaxChoice(value, [line]) for value, line in unrated.items()]
    first = {}
    for choice in choices:
        first.setdefault(choice.value, choice)
    return list(first.values())


def _resolve_money(gross: list, net: list, tax: list):
    """Brutto, Netto und Steuer aus den Möglichkeiten (je Feld Treffer mit verschiedenen Werten). Gibt ``(gewählt, offen,
    by_checksum)`` zurück: ``gewählt[Feld]`` ist die Möglichkeit, ``offen`` die Felder, die leer bleiben. Mehrere
    Möglichkeiten für ein Feld entscheidet die Summenprobe – wenn GENAU EINE Kombination sie besteht."""
    pools = {'gross_minor': gross, 'net_minor': net, 'tax_minor': tax}
    chosen = {name: items[0] for name, items in pools.items() if len(items) == 1}
    undecided = [name for name, items in pools.items() if len(items) > 1]
    if not undecided:
        return chosen, [], False
    if all(items and len(items) <= MAX_CANDIDATES for items in pools.values()):
        passing = [combo for combo in product(gross, net, tax) if combo[1].value + combo[2].value == combo[0].value]
        if len(passing) == 1:
            return dict(zip(pools, passing[0])), [], True
    return chosen, undecided, False


# ── Brutto: aus welcher Zeile ────────────────────────────────────────────────

def _gross_after(untaxed: bool, above_tax: set):
    """Sucht das Brutto hinter seiner Bezeichnung (``_whole_amount``; ``above_tax``: die Zeilen, unter denen „zzgl. … MwSt“ steht). Steht es
    dort nicht oder nicht sicher, hat der Treffer keinen Wert, aber ``at_least``: den größten Betrag der Zeile. Kleiner ist das Brutto nicht."""
    def pick(line: _Line, label) -> Optional[_Hit]:
        text, amounts = line.text, line.amounts_after(label.end())
        if not amounts or label.re.search(text, label.end(), amounts[0][0]):     # steht dieselbe Art Bezeichnung näher am Betrag, antwortet sie
            return None
        unread = _unread_number(text, label.end(), amounts[0][0])
        whole = _whole_amount(text, label, amounts, unread, untaxed, line in above_tax)
        if whole is None:
            return _Hit(None, text, line.page, at_least=max([unread or 0] + [abs(amount[2]) for amount in amounts]))
        rest = label.re is _GROSS[_TO_PAY] and (not whole[2] or _REMAINDER.search(text, max(0, label.start() - _LABEL_REACH), label.start()))
        return _Hit(whole[2], text, line.page, _currency_at(text, whole[0], whole[1]), rest=bool(rest))
    return pick


def _has_no_tax(lines: list) -> bool:
    """Ist der Beleg ohne Umsatzsteuer gestellt? Er nennt den Grund (Kleinunternehmer, Differenzbesteuerung, Steuerschuld des Empfängers), und
    keine Zeile nennt eine Steuer."""
    if not any(_NO_TAX_AT_ALL.search(line.text) for line in lines):
        return False
    return not any(_TAX_WORD.search(line.text) and any(amount[2] for amount in line.amounts())
                   and not any(pattern.search(line.text) for pattern in _OWNS_AMOUNT) for line in lines)


def _is_proven(value: int, net: list, tax: list) -> bool:
    """Ist der Betrag ein Netto und eine Steuer des Belegs zusammen, oder steckt eine Steuer mit ihrem Satz genau darin (die Satzprobe)?"""
    return any(any(hit.value + choice.value == value for hit in net)
               or (choice.value and len(choice.lines) == 1 and choice.lines[0].rate is not None
                   and _matches_net(value - choice.value, choice.value, choice.lines[0].rate)) for choice in tax)


def _gross_hits(lines: list, net: list, tax: list) -> tuple:
    """``(Treffer, Befund)``: das Brutto aus dem besten Rang, der es sicher nennt. ``net``, ``tax``: was als Netto und als Steuer in Frage kommt.

    Eine schwächere Bezeichnung zählt nur mit einem Betrag, der nicht kleiner ist als der größte neben einer stärkeren – „Zu zahlen: 69,00“
    nach einer Anzahlung oder der Betrag nach Skonto ersetzt keinen Gesamtbetrag, der sich nicht lesen lässt –, oder wenn die Steuer des Belegs
    ihn beweist (``_is_proven``). „Noch zu zahlen“ und „Zu zahlen: 0,00“ zählen nur, wenn kein Betrag des Belegs größer ist. Nennt „total“ oder
    „brutto“ mehr als „zu zahlen“, gilt das nur mit einem Beweis: der Steuer, oder der Unterschied steht bei einer Zahlung oder beim Skonto. Ist
    der Unterschied so groß wie „zu zahlen“ selbst, muss die Zeile sagen, dass er schon bezahlt ist („Auftrag brutto 11.900,00, 1. Abschlag
    5.950,00“ ist kein Beweis). Befund: Eine Bezeichnung mit Betrag war da, aber keiner zählt."""
    above_tax = {line for line, below in zip(lines, lines[1:]) if _TAX_ADDED.match(below.text) and not _TAX_FREE.search(below.text)}
    pick = _gross_after(_has_no_tax(lines), above_tax)
    ranks = [_best_rank(lines, [pattern], pick) for pattern in _GROSS]
    few = max(len(net), len(tax)) <= MAX_CANDIDATES
    proven = {hit.value for found in ranks for hit in found if few and hit.value is not None and _is_proven(hit.value, net, tax)}
    has_rest = any(hit.rest for hit in ranks[_TO_PAY])
    biggest = max(abs(amount[2]) for line in lines for amount in line.amounts()) if has_rest else 0
    at_least = 0
    for position, found in enumerate(ranks):
        clear = [hit for hit in found if hit.value is not None
                 and (hit.value in proven or abs(hit.value) >= max(at_least, biggest if hit.rest else 0))]
        if clear and position == _TO_PAY and not any(hit.value in proven for hit in clear):
            to_pay = max(abs(hit.value) for hit in clear)
            paid = {abs(amount[2]) for line in lines if _PAID.search(line.text) for amount in line.amounts()
                    if abs(amount[2]) != to_pay or _PAID_ALREADY.search(line.text)}
            clear = [hit for hit in ranks[-1] if hit.value is not None and abs(hit.value) > to_pay
                     and (hit.value in proven or abs(hit.value) - to_pay in paid)] or clear
        if clear:
            return _distinct(clear), False
        at_least = max([at_least] + [hit.at_least for hit in found])
    return [], any(ranks)


# ── Datum ────────────────────────────────────────────────────────────────────

_DATE_LABELS = [_words('rechnungsdatum'), _words('belegdatum', 'ausstellungsdatum', 'datum der rechnung'), _words('datum')]
_DATE_EXCLUDED = re.compile(r'leistungs|liefer|fällig|faellig|bestell|auftrag|zahlbar|valuta', re.IGNORECASE)
_DATE_DE = re.compile(r'(?<![0-9.])([0-9]{1,2})\.([0-9]{1,2})\.([0-9]{4})(?![0-9])')
_DATE_ISO = re.compile(r'(?<![0-9-])([0-9]{4})-([0-9]{2})-([0-9]{2})(?![0-9])')
_DATE_SHAPE = re.compile(r'[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{2,4}|[0-9]{4}-[0-9]{2}-[0-9]{2}')


def _date_after(line: _Line, label) -> Optional[str]:
    """Das erste Datum hinter der Bezeichnung als ISO-Text; ist es keins (31.02.2026, ein Jahr außerhalb), ``None``."""
    end = label.end()
    german, iso = _DATE_DE.search(line.text, end), _DATE_ISO.search(line.text, end)
    if german is None and iso is None:
        return None
    if iso is None or (german is not None and german.start() < iso.start()):
        day, month, year = (int(part) for part in german.groups())
    else:
        year, month, day = (int(part) for part in iso.groups())
    try:
        found = date(year, month, day)
    except ValueError:
        return None
    return found.isoformat() if YEARS[0] <= found.year <= YEARS[1] else None


# ── Rechnungsnummer ──────────────────────────────────────────────────────────

_NUMBER_LABEL = _words('rechnungsnummer', 'rechnungs-nr', 'rechnung nr', 'rechnungsnr', 'rechnung-nr', 'invoice no')
_NUMBER_SKIP = re.compile(r'[.: ]{0,4}')
_NUMBER_CHARS = 40               # so lang ist eine Rechnungsnummer höchstens, mit den Leerzeichen zwischen ihren Gruppen
_NUMBER_GROUPS = 6               # aus so vielen Gruppen besteht sie höchstens („78 1234 5678 9012“)
_NUMBER_WORD = re.compile(r'(?:[^\W\d_]|[0-9])(?:[^\W\d_]|[0-9/_.*+#\N{EN DASH}-])*')
_NUMBER_CLOSERS = '.,;:)*+#'     # Satzzeichen und Fußnotenzeichen hinter einer ganzen Nummer
# Was unmittelbar hinter ihr stehen darf
_NUMBER_WHOLE = re.compile(r'\Z|[ ,;:)\]}|"\N{LEFT DOUBLE QUOTATION MARK}\N{RIGHT DOUBLE QUOTATION MARK}]')
_NUMBER_JOINTS = ('/', '-', '\N{EN DASH}')                                     # allein zwischen zwei Gruppen: „4711 / 2026“
_NUMBER_GROUP = re.compile(r'[0-9][0-9/_.\N{EN DASH}-]*')                      # eine weitere Gruppe hat nur Ziffern und Trennzeichen
_YEAR = r'(?:19|20)[0-9]{2}'
_YEAR_ALONE = re.compile(_YEAR)
# Hinter der Nummer beginnt sicher etwas anderes: „vom“, „v.04.03.2026“, die nächste Bezeichnung („Datum:“, „Kd.-Nr.“,
# „Kundennr.10023“), „2.Mahnung“, „04.Mrz.2026“, „März/2026“
_NUMBER_ENDS_BEFORE = re.compile(r'vom[^ ]*|v\.|[^\W\d_][^ ]*:[^ ]*|[^ ]*nr\.?|[^\W\d_]+\.[^ ]*[0-9][^ ]*|[0-9]{1,2}\.[^\W\d_][^ ]*'
                                 r'|[^\W\d_]{3,}[/-]' + _YEAR, re.IGNORECASE)
_ORDINAL = re.compile(r'[0-9]{1,2}\.')                                         # „4711 2. Mahnung“
_DAY = r'(?:0?[1-9]|[12][0-9]|3[01])\.(?:(?:0?[1-9]|1[0-2])\.?(?:[0-9]{4}|[0-9]{2})?|[\N{EN DASH}-])'
# So beginnt ein Tag, ein Zeitraum („01.-28.02.2026“) oder ein Monat – am Anfang wäre „17/03/2026“ eine Nummer, hinter ihr ist es
# keine Gruppe
_DATE_BEHIND = re.compile(r'(?:' + _DAY + r'|[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}/[0-9]{1,2}/[0-9]{2,4}|[0-9]{4}/[0-9]{2}/[0-9]{2}'
                          r'|[0-9]{1,2}-[0-9]{1,2}-' + _YEAR + r'|' + _YEAR + r'(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])'
                          r'|(?:0?[1-9]|1[0-2])[/.-]' + _YEAR + r')(?![0-9])|' + _DAY)
# „RE-2026-4711“, „2026-17“: Hinter dem Jahr und einem Trenner steht die laufende Nummer. Was nach einem Leerzeichen folgt, gehört nicht
# mehr dazu – anders als bei „RE-2026 4711“, „2026-03 0017“ (ein Monat) und vielleicht „VR-1234 5678“
_COMPLETE = re.compile(r'(?:.*[^0-9])?' + _YEAR + r'[/_.\N{EN DASH}-](?:.*[/_.\N{EN DASH}-])?(?:[0-9]{3,}|(?!0[0-9]|1[0-2])[0-9]{2})')
_PAGE_NUMBER = re.compile(r'[0-9]')                                            # „… 1“, „… 1/2“ kann die Seite sein – oder die letzte Gruppe
_PAGE_OF = re.compile(r'[0-9]{1,2}/[0-9]{1,2}')


def _has_digit(text: str) -> bool:
    return any(char in '0123456789' for char in text)


def _behind_number(word: str, last: bool) -> str:
    """Was ist das Wort hinter der Nummer? ``group``: eine weitere Gruppe. ``end``: etwas, das sicher nicht dazugehört – ein Datum, ein Zeitraum, eine
    USt-IdNr., eine Ordnungszahl („2. Mahnung“), die nächste Bezeichnung. ``open``: ein Wort mit Ziffern, das dazugehören kann („2026 A17“).
    ``word``: jedes andere."""
    core = word.rstrip(_NUMBER_CLOSERS)
    if (_NUMBER_ENDS_BEFORE.fullmatch(word) or _DATE_BEHIND.match(core) or vat_id_value(core) is not None
            or (_ORDINAL.fullmatch(word) and not last)):
        return 'end'
    if not _has_digit(core) or not _NUMBER_WORD.fullmatch(core):
        return 'word'
    return 'group' if _NUMBER_GROUP.fullmatch(core) else 'open'


def _number_after(line: _Line, label) -> Optional[str]:
    """Die Rechnungsnummer hinter der Bezeichnung – ganz oder gar nicht: das Wort dahinter, wenn es eine Ziffer hat und kein Datum ist. Folgen
    weitere Gruppen mit Ziffern („RE2026 4812“, „78 1234 5678 9012“, „4711 / 2026“), gehören sie dazu, aber nur, wenn hinter ihnen feststeht,
    dass die Nummer aufhört (``_behind_number``): am Ende der Zeile, vor einem Datum, vor „vom“ oder vor der nächsten Bezeichnung mit
    Doppelpunkt. Sonst bleibt das Feld leer, ebenso vor etwas, das auch die Seitenzahl oder eine Gruppe mit Buchstaben sein kann, bei zwei ganzen
    Zahlen („4711 10023“: die zweite kann die Kundennummer sein) und bei einem Zeichen mitten im Wort, das in keiner Nummer vorkommt („2026=17“):
    Eine abgeschnittene Nummer passt zu einer fremden Buchung. Ist das erste Wort schon vollständig (``_COMPLETE``), ist ein einzelnes Wort mit
    Ziffern dahinter etwas anderes („RE-2026-4711 12345 Musterstadt“)."""
    word = _NUMBER_WORD.match(line.text, _NUMBER_SKIP.match(line.text, label.end()).end())
    value = word.group().rstrip(_NUMBER_CLOSERS) if word else ''
    if not _has_digit(value) or len(value) > _NUMBER_CHARS or _DATE_SHAPE.fullmatch(value) or not _NUMBER_WHOLE.match(line.text, word.end()):
        return None
    if word.group() != value or line.text[word.end():word.end() + 1] != ' ':        # ein Satzzeichen oder das Ende der Zeile schließt sie ab
        return value
    groups, words, behind = [value], line.text[word.end() + 1:].split(' '), 'end'
    while words and groups[-1][-1] not in _NUMBER_CLOSERS and len(groups) <= _NUMBER_GROUPS:
        joint = int(words[0] in _NUMBER_JOINTS and len(words) > 1)
        behind = _behind_number(words[joint], len(words) == joint + 1)
        if _PAGE_NUMBER.fullmatch(words[0]) or _PAGE_OF.fullmatch(words[joint]):
            behind = 'open'
        elif joint and behind == 'word':
            behind = 'end'                                                   # „RE2026 4812 - Kunde“: Der Strich trennt
        if behind != 'group':
            break
        groups += words[:joint + 1]
        words, behind = words[joint + 1:], 'end'
    if len(groups) <= 2 and _COMPLETE.fullmatch(value):
        return value
    if len(groups) == 1:
        return None if behind == 'open' else value
    if len(groups) == 2 and value.isdigit() and not _YEAR_ALONE.fullmatch(value):
        return None
    whole = ' '.join(groups).rstrip(_NUMBER_CLOSERS)
    return whole if behind == 'end' and len(groups) <= _NUMBER_GROUPS and len(whole) <= _NUMBER_CHARS else None


# ── USt-IdNr. ────────────────────────────────────────────────────────────────

# Die Tabelle von ``export.einvoice_model`` (``tax_id_kind``): Wer dieses Modul importiert, zieht das ganze ``db``-Paket nach
# (sqlite3, Datenbank-Mixins) – für ein reines Lesepaket und einen Kindprozess zu schwer. ``tests/test_receipt_reading_text.py``
# hält beide gleich.
_VAT_ID_RULES = {
    'AT': r'U\d{8}', 'BE': r'\d{9,10}', 'BG': r'\d{9,10}', 'CY': r'\d{8}[A-Z]', 'CZ': r'\d{8,10}', 'DE': r'\d{9}',
    'DK': r'\d{8}', 'EE': r'\d{9}', 'EL': r'\d{9}', 'ES': r'[A-Z0-9]\d{7}[A-Z0-9]', 'FI': r'\d{8}',
    'FR': r'[A-HJ-NP-Z0-9]{2}\d{9}', 'HR': r'\d{11}', 'HU': r'\d{8}', 'IE': r'\d{7}[A-Z]{1,2}|\d[A-Z0-9+*]\d{5}[A-Z]',
    'IT': r'\d{11}', 'LT': r'\d{9}|\d{12}', 'LU': r'\d{8}', 'LV': r'\d{11}', 'MT': r'\d{8}', 'NL': r'\d{9}B\d{2}',
    'PL': r'\d{10}', 'PT': r'\d{9}', 'RO': r'\d{2,10}', 'SE': r'\d{12}', 'SI': r'\d{8}', 'SK': r'\d{10}',
    'XI': r'\d{9}|\d{12}|GD\d{3}|HA\d{3}', 'GB': r'\d{9}|\d{12}|GD\d{3}|HA\d{3}',
    'CHE': r'\d{9}(?:MWST|TVA|IVA)?', 'NO': r'\d{9}(?:MVA)?',
}
_VAT_ID_PATTERNS = {prefix: re.compile(rest, re.ASCII) for prefix, rest in _VAT_ID_RULES.items()}
_VAT_SEPARATORS = re.compile(r'[\s.\-]')
_VAT_LABEL = _words(r'ust[ .\-]*id(?:[ .\-]*nr)?', r'uid(?:[ .\-]*nr)?', r'vat(?:[ .\-]*(?:id|no|number|nr))?',
                    r'umsatzsteuer[ .\-]*(?:identifikationsnummer|idnr|id)')
_VAT_DE = re.compile(r'(?<![A-Za-z0-9])DE ?[0-9]{3} ?[0-9]{3} ?[0-9]{3}(?![A-Za-z0-9])')
_VAT_PIECE = re.compile(r'[A-Za-z0-9.\-]+')
_VAT_PIECES = 5                  # so viele Stücke hinter der Bezeichnung werden zu einer Nummer zusammengesetzt
_VAT_REST = 80                   # so viel der Zeile hinter der Bezeichnung wird angesehen


def vat_id_value(text) -> Optional[str]:
    """Die USt-IdNr., die ``text`` ist – ohne Leerzeichen, Punkte und Bindestriche, in Großschreibung –, sonst ``None``: das
    Länderkürzel eines Landes und der Rest nach dem Muster dieses Landes (wie ``export.einvoice_model.tax_id_kind``)."""
    compact = _VAT_SEPARATORS.sub('', str(text)).upper()
    prefix = 'CHE' if compact.startswith('CHE') else compact[:2]
    rule = _VAT_ID_PATTERNS.get(prefix)
    return compact if rule is not None and rule.fullmatch(compact[len(prefix):]) else None


def _vat_after(line: _Line, label) -> Optional[str]:
    """Die USt-IdNr. hinter der Bezeichnung: die ersten Stücke bis zur ersten gültigen Nummer („DE 123 456 789“ sind vier
    Stücke), aber nie über ein Stück mit einem anderen Zeichen hinweg („IBAN:“)."""
    rest = line.text[label.end():label.end() + _VAT_REST].lstrip(' .:-')
    pieces = []
    for piece in rest.split()[:_VAT_PIECES]:
        piece = piece.strip(',;()[]')
        if not _VAT_PIECE.fullmatch(piece):
            break
        pieces.append(piece)
        value = vat_id_value(''.join(pieces))
        if value is not None:
            return value
    return None


def _vat_hits(lines: list, own_ids: set) -> list:
    hits = []
    for line in lines:
        values = [_vat_after(line, label) for label in _VAT_LABEL.finditer(line.text)]
        values += [match.group().replace(' ', '') for match in _VAT_DE.finditer(line.text)]
        hits += [_Hit(value, line.text, line.page) for value in values if value is not None and value not in own_ids]
    return hits


# ── Absender ─────────────────────────────────────────────────────────────────

_FORMS = _words('gmbh', 'ohg', 'gbr', r'e\.k\.', 'mbh', r'e\.v\.')
# Kurze Rechtsformen zählen nur in ihrer üblichen Schreibweise: ``kg`` ist ein Gewicht, ``EG`` das Erdgeschoss, ``inc VAT`` „mit Steuer“
_SHORT_FORMS = re.compile(r'(?<![^\W\d_])(?:AG|UG(?= ?\(haftung)|(?P<unit>KG|UG)|SE|eG|Ltd|LTD|Inc|INC)(?![^\W\d_])')
_QUANTITY = re.compile(r'(?:(?<![^ ])[0-9][0-9.,]*|/) ?\Z')                    # „25 KG“, „1,99 EUR/KG“, „1. UG“: ein Gewicht, ein Stockwerk
_FORM_WORDS = frozenset({'gmbh', 'ohg', 'gbr', 'mbh', 'ag', 'kg', 'ug', 'se', 'eg', 'ltd', 'inc', 'e', 'k', 'v', 'co', 'und',
                         'haftungsbeschränkt'})
_SECTION_SPLIT = re.compile(r' · | \| | – |, ')
_FIVE_DIGITS = re.compile(r'[0-9]{5}')
_NAME_WORD = re.compile(r'[^\W_]+')


def _name_key(text: str) -> str:
    """Ein Name zum Vergleichen: nur seine Wörter, ohne Rücksicht auf Groß-/Kleinschreibung, Satzzeichen und Leerraum („GmbH & Co. KG“ und
    „GmbH & Co KG“ sind dasselbe) und darauf, ob ein Umlaut als ein oder als zwei Zeichen im Text steht."""
    return ' '.join(_NAME_WORD.findall(unicodedata.normalize('NFC', text).casefold()))


def _has_legal_form(section: str) -> bool:
    """Steht im Abschnitt eine Rechtsform mit einem Namen davor? „GmbH & Co. KG“ allein (die zweite Zeile eines Namens) und „AG Musterstadt“
    (das Gericht) sind keine Firma, eine Menge oder ein Stockwerk auch nicht (``_QUANTITY``)."""
    for form in (*_FORMS.finditer(section), *_SHORT_FORMS.finditer(section)):
        before = section[:form.start()]
        if form.groupdict().get('unit') and _QUANTITY.search(before):
            continue
        if any(word not in _FORM_WORDS for word in _name_key(before).split()):
            return True
    return False


def _is_own(key: str, own_names: list) -> bool:
    """Ist das die eigene Firma? Auf dem Beleg steht ihr Name, mehr als er oder nur ein Teil davon („Nordlicht Technik GmbH“ statt
    „… GmbH & Co. KG“)."""
    return any(f' {own}' in f' {key}' or f' {key} ' in f' {own} ' for own in own_names)


def _sender_candidates(lines: list, own_names: list) -> list:
    """Die Abschnitte der ersten Zeilen der ersten Seite, die wie ein Firmenname aussehen (Rechtsform mit einem Namen davor, kurz,
    ohne Postleitzahl, ohne ``:`` und ``@`` – ein Name ist keine Kontaktzeile –, nicht die eigene Firma)."""
    first_page = lines[0].page
    found = {}
    for line in list(takewhile(lambda item: item.page == first_page, lines))[:SENDER_LINES]:
        for section in _SECTION_SPLIT.split(line.text):
            section = clean_text(section, NAME_LIMIT) or ''
            key = _name_key(section)
            if (section and len(section) <= MAX_SENDER_CHARS and not _FIVE_DIGITS.search(section)
                    and ':' not in section and '@' not in section and _has_legal_form(section) and not _is_own(key, own_names)):
                found.setdefault(key, _Hit(section, line.text, line.page))
    return list(found.items())


def _sender(lines: list, own_names: list, notes: list) -> Optional[_Hit]:
    candidates = _sender_candidates(lines, own_names)
    if len(candidates) == 1:
        return candidates[0][1]
    if not candidates:
        return None
    last_page = lines[-1].page
    foot = [_name_key(line.text) for line in lines if line.page == last_page][-SENDER_LINES:]
    in_foot = [hit for key, hit in candidates if any(key in line for line in foot)]
    if len(in_foot) == 1:
        return in_foot[0]
    notes.append('conflict_sender_name')
    return None


# ── Währung, Art ─────────────────────────────────────────────────────────────

_EURO = re.compile(r'€|(?<![A-Za-z])EUR(?![A-Za-z])')
# Ein Euro- oder ein fremdes Währungszeichen unmittelbar an einer Zahl (davor oder dahinter, höchstens ein Leerzeichen dazwischen)
_EURO_AT_NUMBER = re.compile(r'(?:€|(?<![A-Za-z])EUR) ?[0-9]|[0-9] ?(?:€|EUR(?![A-Za-z]))')
_FOREIGN = re.compile(r'(?:(?<![A-Za-z])(?:USD|CHF|GBP)|[$£]) ?[0-9]|[0-9] ?(?:[$£]|(?:USD|CHF|GBP)(?![A-Za-z]))')
_CREDIT_NOTE = re.compile(r'gutschrift|stornorechnung|rechnungskorrektur', re.IGNORECASE)


def _foreign_text(lines: list) -> bool:
    """Nennt der Text ein fremdes Währungskürzel an einer Zahl und Euro nirgends an einer Zahl? Ein ``EUR`` außerhalb von Zahlen
    (``EUR-Konto``, ``Preise in EUR``) macht Beträge in ``USD`` nicht zu Euro."""
    return any(_FOREIGN.search(line.text) for line in lines) and not any(_EURO_AT_NUMBER.search(line.text) for line in lines)


# ── Einstieg ─────────────────────────────────────────────────────────────────

def _own(own) -> tuple:
    """``(normalisierte Namen, USt-IdNrn.)`` der eigenen Firmen; leere Namen zählen nicht (der leere Name steckt in jedem)."""
    try:
        names, vat_ids = own
        names = [_name_key(name) for name in names if isinstance(name, str)]
        ids = {_VAT_SEPARATORS.sub('', value).upper() for value in vat_ids if isinstance(value, str)}
    except (TypeError, ValueError):
        names, ids = [], set()
    return [name for name in names if name], ids


def _single(hits: list, name: str, notes: list) -> Optional[_Hit]:
    """Der Treffer, wenn alle Treffer denselben Wert haben; mehrere verschiedene sind leer und ein Befund."""
    distinct = _distinct(hits)
    if len(distinct) == 1:
        return distinct[0]
    if distinct:
        notes.append(f'conflict_{name}')
    return None


def _field(value, origin) -> dict:
    """Ein gelesenes Feld in ``raw['fields']``; ``origin``: alles mit ``text`` und ``page`` (Zeile, Treffer, Steuerzeile)."""
    return {'value': value, 'source': 'rule', 'quote': _quote(origin.text), 'page': origin.page}


def _check_sum(gross, net, tax) -> str:
    if None in (gross, net, tax):
        return 'incomplete'
    return 'ok' if net + tax == gross else 'mismatch'


def _check_rate(net, tax, choice: Optional[_TaxChoice]) -> str:
    """Netto × Satz gegen die Steuer, auf den Cent – nur, wenn der Beleg genau einen Satz nennt (sonst fehlt die Basis)."""
    if net is None or tax is None or choice is None or len(choice.lines) != 1 or choice.lines[0].rate is None:
        return 'incomplete'
    return 'ok' if _matches_net(net, tax, choice.lines[0].rate) else 'mismatch'


def read_text(pages, own) -> Reading:
    """Die Rechnungsfelder aus den Seitentexten (``pdf_text.extract_pdf_text``) lesen. ``own``: ``(Namen der eigenen Firmen,
    deren USt-IdNrn. ohne Leerzeichen)`` – was dem Beleg gehört, wird nicht als Absender gelesen. Das Ergebnis hat die Quelle
    ``text``, den Status ``ok`` (mindestens ein Feld gelesen) oder ``empty``, die Zitate und Proben in ``raw`` und die Befunde in
    ``notes``; ``text`` sind die Seiten hintereinander, gekürzt."""
    lines = _lines(pages)
    own_names, own_ids = _own(own)
    notes: list = []
    fields: dict = {}
    text = clean_text('\n'.join(str(page) for page in pages), package.MAX_TEXT_CHARS)
    if not lines:
        return Reading(status='empty', source='text', text=text)

    date_hit = _single(_best_rank([line for line in lines if not _DATE_EXCLUDED.search(line.text)], _DATE_LABELS, _date_after),
                       'doc_date', notes)
    number_hit = _single(_best_rank(lines, [_NUMBER_LABEL], _number_after), 'invoice_number', notes)
    vat_hit = _single(_vat_hits(lines, own_ids), 'sender_vat_id', notes)
    sender_hit = _sender(lines, own_names, notes)

    net_hits = _distinct(_best_rank(lines, _NET, _amount_after(_NOT_NET)))
    tax_choices = _tax_choices(_tax_lines(lines))
    if tax_choices is None:
        notes.append('conflict_tax_minor')
        tax_choices = []
    gross_hits, unclear = _gross_hits(lines, net_hits, tax_choices)
    if unclear:
        notes.append('bad_gross_minor')
    chosen, undecided, by_checksum = _resolve_money(gross_hits, net_hits, tax_choices)
    notes += [f'conflict_{name}' for name in undecided]
    if by_checksum:
        notes.append('by_checksum')
    gross_hit, net_hit, tax_choice = (chosen.get(name) for name in ('gross_minor', 'net_minor', 'tax_minor'))

    # Die Währung entscheidet sich an den Beträgen, die übernommen werden: am Brutto, ohne Brutto an Netto und Steuer. Steht dort ein
    # fremdes Zeichen, sind die Beträge fremd; steht ein Euro-Zeichen da, sind sie Euro. Steht nichts dran, gilt der ganze Text.
    tax_lines = tax_choice.lines if tax_choice is not None else []
    decisive = [gross_hit] if gross_hit is not None else [hit for hit in (net_hit, *tax_lines) if hit is not None]
    marks = {hit.currency for hit in decisive}
    euro = next((line for line in lines if _EURO.search(line.text)), None)
    if 'foreign' in marks or ('EUR' not in marks and _foreign_text(lines)):
        notes.append('foreign_currency')
        gross_hit = net_hit = tax_choice = None
        marks = set()
    gross, net = (hit.value if hit else None for hit in (gross_hit, net_hit))
    tax = tax_choice.value if tax_choice else None

    values = {
        'doc_date': date_hit, 'invoice_number': number_hit, 'sender_vat_id': vat_hit, 'sender_name': sender_hit,
        'gross_minor': gross_hit, 'net_minor': net_hit,
    }
    for name, hit in values.items():
        if hit is not None:
            fields[name] = _field(hit.value, hit)
    breakdown = None
    if tax_choice is not None:
        first = tax_choice.lines[0]
        fields['tax_minor'] = _field(tax, first)
        if len(tax_choice.lines) > 1:
            breakdown = [{'rate': None if line.rate is None else float(line.rate / 100), 'category': None, 'basis_minor': None,
                          'tax_minor': line.value, 'quote': _quote(line.text), 'page': line.page}
                         for line in tax_choice.lines[:RAW_LIST_LIMIT]]
        elif first.rate is not None:
            fields['tax_rate'] = _field(float(first.rate / 100), first)
    if any(value is not None for value in (gross, net, tax)):
        if 'EUR' in marks:                                  # das Zeichen steht am Betrag: Zitat ist dessen Zeile
            fields['currency'] = _field('EUR', next(hit for hit in decisive if hit.currency == 'EUR'))
        elif euro is not None:
            # Zitat: die Zeile eines gelesenen Betrags, wenn sie das Euro-Zeichen trägt, sonst die erste Zeile mit einem
            amount_origins = [hit for hit in (gross_hit, net_hit, tax_choice.lines[0] if tax_choice else None) if hit is not None]
            fields['currency'] = _field('EUR', next((hit for hit in amount_origins if _EURO.search(hit.text)), euro))

    if not fields:
        return Reading(status='empty', source='text', text=text, notes=list(dict.fromkeys(notes)))
    credit = next((line for line in lines[:KIND_LINES] if _CREDIT_NOTE.match(line.text)), None)
    kind = 'credit_note' if credit else 'invoice'
    fields['kind'] = _field(kind, credit) if credit else {'value': kind, 'source': 'default'}
    raw = {'fields': fields, 'checks': {'sum': _check_sum(gross, net, tax), 'rate': _check_rate(net, tax, tax_choice)}}
    if breakdown:
        raw['tax_breakdown'] = breakdown
    return Reading(
        status='ok', source='text', doc_date=date_hit.value if date_hit else None, gross_minor=gross, net_minor=net,
        tax_minor=tax, tax_rate=fields['tax_rate']['value'] if 'tax_rate' in fields else None,
        currency='EUR' if 'currency' in fields else None,
        sender_name=clean_text(sender_hit.value, NAME_LIMIT) if sender_hit else None,
        sender_vat_id=clean_text(vat_hit.value, VAT_ID_LIMIT) if vat_hit else None,
        invoice_number=clean_text(number_hit.value, NUMBER_LIMIT) if number_hit else None, kind=kind, raw=raw, text=text,
        notes=list(dict.fromkeys(notes)))
