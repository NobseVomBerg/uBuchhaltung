# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Umsatzsteuer-Voranmeldung (Stufe 1): die Kennzahlen 81, 86, 66 und 83 aus den Buchungen – ohne Datenbank, ohne Uhr.

Die Seite hat keine eigene Lesart der Buchungen. ``Database.get_ustva`` (über ``Database._ustva_read``) liest dieselben Sätze wie die Einnahmenüberschussrechnung
(``Database._euer_entries``: nach dem Datum der Bankbewegung bzw. der Kassenbuchung) und dazu fünf Ergänzungen, damit nichts still fehlt: Kinder einer Bankbewegung im
Zeitraum, deren eigenes Datum außerhalb liegt; eigenständige Sätze ohne Bankbewegung, die die EÜR nicht liest (nicht die Forderung einer Rechnung); Sätze mit Vorsteuer,
deren Vorsteuer-Datum im Zeitraum liegt, die die EÜR hier aber nicht liest; Bankbewegungen ohne Satz; Bankbewegungen, deren Sätze nicht ihren Betrag ergeben (die beiden
Letzten nur gezählt). Hier steht nur, wohin ein Satz gehört (``assign``), wie daraus der Bericht wird (``build_ustva``) und wie daraus die Zeilen der Seite für das Vorsteuer-Datum werden
(``build_input_tax_review``).

Erlöse zählen mit dem Datum der Zahlung, die Vorsteuer mit dem Vorsteuer-Datum eines Satzes (``input_tax_date``, EINE Stelle: das gesetzte Datum, sonst das Datum der
Belege, sonst das Datum des Satzes). Ein Satz mit Vorsteuer (``is_input_tax_entry``) zählt im Zeitraum seines Vorsteuer-Datums und steht in jedem anderen unter
``input_other_period`` – nie in Kennzahl 66.

Jeder Satz geht in genau eine Kennzahl (81: Umsätze zu 19 %, 86: zu 7 %, 66: Vorsteuer zu 19, 16, 7 und 5 %), in genau einen Grund unter „Nicht zugeordnet“ oder in
„neutral“ (kein Umsatz, keine Steuer: Zahlung auf Debitoren, Spiegel, Privat, Aufwand ohne Steuer, Abschreibung …). Was sich nicht sicher
zuordnen lässt, bleibt in keiner Kennzahl und steht mit Anzahl, Netto und Steuer da. Die Wartekonten (4340, 4345, 4405) zählen nie: Die Umsatzsteuer
entsteht mit der Umbuchung auf das Erlöskonto bei der Zahlung (``reporting.NEUTRAL_ACCOUNT_NUMBERS``).

Gerechnet wird nur mit ganzen Zahlen (Minor Units, ``money``), nie mit ``float``. Die Bemessungsgrundlage steht genau und in vollen Euro ohne Cent; die Richtung
dieser Rundung ist fachlich nicht belegt (``docs/fachfragen.md``) und steht an EINER Stelle (``BASE_ROUNDING``). Der Vordruck rechnet die Steuer zu 81 und 86 selbst
aus den vollen Euro × Satz: Die Kennzahl zeigt diese Steuer (``Figure.form_tax``, die Sätze an EINER Stelle: ``FORM_RATES``), Kennzahl 83 ergibt sich daraus. Die
gebuchte Steuer (``Figure.tax``) steht daneben – je Konto, als gebuchte Umsatzsteuer und als Rundungsdifferenz zur Steuer des Vordrucks –, und die Abstimmung mit der
EÜR rechnet mit ihr. Die Vorsteuer (66) steht wie gebucht, auf den Cent. Nicht abgebildet: Umsätze nach § 13b, innergemeinschaftliche Vorgänge,
Einfuhrumsatzsteuer, Kennzahlen 39, 65 und 69 und alle steuerfreien Umsätze. Umsätze davon stehen, soweit buchbar, unter „Nicht zugeordnet“; eine Zahlung auf das
Konto der Einfuhrumsatzsteuer (1433) trägt keine Steuer und ist neutral.
"""
import calendar
import datetime
import re
from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, Decimal
from typing import NamedTuple

from money import FACTOR, format_de
from . import datev_keys
from .bwa import format_amount, month_label
from .invoice_versions import is_iso_date
from .matching import FORM_PURPOSE_FIRST, FORM_TRANSFER, MIRROR_FORMS
from .reporting import INCOME_ACCOUNT_RANGE, NEUTRAL_ACCOUNT_NUMBERS
from .susa import TAX_ACCOUNTS, TAX_INPUT

# ── Konstanten ────────────────────────────────────────────────────────────────

WAITING_NUMBERS = frozenset(number for number in NEUTRAL_ACCOUNT_NUMBERS if 4000 <= number <= 4999)     # 4340, 4345, 4405 – zählen nie
#: Die Steuerkonten der Summen- und Saldenliste (``susa.TAX_ACCOUNTS``: 1401, 1406, 3801, 3806) – nicht die Zahllast- und Finanzamtskonten (3820 ff.)
TAX_ACCOUNT_NUMBERS = frozenset(number for by_rate in TAX_ACCOUNTS.values() for number in by_rate.values())
PRIVATE_RANGE = (2100, 2199)
PL_RANGE = (4000, 7999)                       # wie matching.PL_ACCOUNT_RANGE
ACCOUNT_4185 = 4185
SMALL_BUSINESS_ACCOUNT = 4184
KZ_81, KZ_86, KZ_66 = 'kz81', 'kz86', 'kz66'  # Schlüssel der Kennzahlen (auch im HTML)
#: Die Sätze der Kennzahlen 81 und 86 als ganze Prozentzahlen – die EINE Stelle: Der Vordruck rechnet die Steuer daraus (``Figure.form_tax``), und von hier
#: kommen die Sätze der Zuordnung der Erlöse (``RATE_81``, ``RATE_86``).
FORM_RATES = {KZ_81: 19, KZ_86: 7}
RATE_81, RATE_86 = float(FORM_RATES[KZ_81]), float(FORM_RATES[KZ_86])     # dieselben Sätze als Prozentzahl von datev_keys.percent
#: Die Sätze, die die Vorsteuer (Kz 66) zählt: die mit festem Vorsteuerkonto der Summen- und Saldenliste (``susa.TAX_ACCOUNTS``: 19, 16, 7 und 5 %); jeder andere
#: Satz ist ``input_other_rate``. Bei den Erlösen gelten nur 19 und 7 % (``FORM_RATES``).
INPUT_TAX_RATES = frozenset(TAX_ACCOUNTS[TAX_INPUT])
#: So weit darf die gebuchte Steuer von Netto × Satz abweichen (bei den Sätzen von 81, 86 und 66; zwei Cent: die Steuer ist auf den Cent gerundet, auch bei
#: Teilzahlungen); mehr ist ``rate_tax_mismatch``. Minor Units, ganzzahlig.
TAX_TOLERANCE_MINOR = 2 * FACTOR // 100
NEUTRAL = 'neutral'
UNREADABLE = 'unreadable'
KIND_MONTH, KIND_QUARTER = 'monat', 'quartal'
USTVA_KINDS = (KIND_MONTH, KIND_QUARTER)
KIND_LABELS = {KIND_MONTH: 'Monat', KIND_QUARTER: 'Quartal'}
#: EINE Stelle für die Rundung der Bemessungsgrundlage auf volle Euro. Die Richtung ist nicht belegt (docs/fachfragen.md);
#: ROUND_DOWN lässt die Cent weg (zur Null hin, auch bei negativen Beträgen). Ändern nur hier, mit Test und Text USTVA_ROUNDING_TEXT.
BASE_ROUNDING = ROUND_DOWN

#: Die Quellen eines Satzes: ``euer`` (liest die EÜR), ``other_date`` (Kind außerhalb des Zeitraums, Bankbewegung im Zeitraum), ``standalone``
#: (eigenständig, ohne Bankbewegung, von der EÜR nicht gelesen), ``input_date`` (zusätzlich gelesen: ein Satz mit Vorsteuer, dessen Vorsteuer-Datum im Zeitraum liegt, während
#: weder sein Datum noch das seiner Bankbewegung dort liegt – die EÜR liest ihn hier nicht)
SOURCE_EUER, SOURCE_OTHER_DATE, SOURCE_STANDALONE, SOURCE_INPUT_DATE = 'euer', 'other_date', 'standalone', 'input_date'
#: Woher das Vorsteuer-Datum eines Satzes kommt (``input_tax_date``): ``set`` (jemand hat es gesetzt), ``document`` (das Datum seiner Belege), ``own`` (das Datum des Satzes)
ORIGIN_SET, ORIGIN_DOCUMENT, ORIGIN_OWN = 'set', 'document', 'own'
#: Die Verknüpfungen eines Belegs (``BookingDocuments.RelationType``), deren Datum als Vorsteuer-Datum gelten kann
DOCUMENT_RELATIONS = ('receipt', 'invoice')
#: Warum ein vorhandenes Belegdatum nicht galt (``InputTaxDate.refused``): Mindestens einer der betrachteten Belege hat kein lesbares Datum (``document_unreadable``), die Belege tragen verschiedene
#: Daten (``documents_differ``), das Datum liegt nach der Zahlung (``document_after_payment``) oder mehr als ``DOCUMENT_MAX_AGE_DAYS`` Tage davor (``document_too_old``), oder das Zahlungsdatum ist
#: nicht lesbar (``payment_unreadable``: Es lässt sich nichts vergleichen)
DOCUMENT_UNREADABLE, DOCUMENTS_DIFFER, DOCUMENT_AFTER_PAYMENT, DOCUMENT_TOO_OLD, PAYMENT_UNREADABLE = (
    'document_unreadable', 'documents_differ', 'document_after_payment', 'document_too_old', 'payment_unreadable')
#: So viele Tage darf ein Belegdatum höchstens vor der Zahlung liegen (ein Jahr mit Schalttag): Ein älteres Datum ist meist ein Tippfehler oder ein alter Beleg, den jemand erst später zugeordnet hat –
#: es gilt nicht, der Satz zählt nach seinem eigenen Datum und steht auf der Seite für das Vorsteuer-Datum. Ein gesetztes Datum hat diese Grenze nicht.
DOCUMENT_MAX_AGE_DAYS = 366
INPUT_OTHER_PERIOD = 'input_other_period'

#: Die Gründe für „Nicht zugeordnet“ in der Reihenfolge der Anzeige: Schlüssel → Bezeichnung
UNASSIGNED_REASONS = {
    'zero_rate': 'Erlöse ohne Steuer (0 %, steuerfrei, § 19 oder ohne Satz)',
    'other_rate': 'Erlöse zu einem anderen Steuersatz',
    'input_other_rate': 'Vorsteuer zu einem anderen Steuersatz',
    'account_4185': 'Erlöse auf Konto 4185',
    'tax_without_rate': 'Steuerbetrag ohne Steuersatz',
    'rate_tax_mismatch': 'Steuersatz und Steuerbetrag passen nicht zusammen',
    'private_tax': 'Vorsteuer auf Privatkonten',
    'other_date': 'Satz mit anderem Datum als seine Bankbewegung (anderer Zeitraum)',
    INPUT_OTHER_PERIOD: 'Vorsteuer mit Vorsteuer-Datum in einem anderen Zeitraum (steht dort)',
    'private_transfer': 'Umbuchung Privat ↔ Erfolgskonto ohne Geldfluss',
    'no_bank': 'Satz ohne Bankbewegung, den die EÜR nicht zählt',
    'booked_before': 'Zahlung, deren Erlös schon gebucht ist (Umsatzsteuer evtl. schon gemeldet)',
    'transfer_other': 'Umbuchung, die die Seite nicht zuordnet',
    'tax_other': 'Steuer auf einem Konto ohne Umsatz- oder Vorsteuer',
    'tax_account': 'Satz direkt auf einem Steuerkonto',
    'waiting': 'Satz auf einem Wartekonto (4340, 4345, 4405)',
    'no_account': 'Satz ohne Konto',
    UNREADABLE: 'Betrag nicht lesbar',
}
#: Bankbewegungen ohne Satz und Bankbewegungen, deren Sätze nicht ihren Betrag ergeben, sind kein Satz und stehen deshalb außerhalb der Invariante
UNBOOKED_LABEL = 'Bankbewegungen ohne Buchungssatz'
UNBALANCED_LABEL = 'Bankbewegungen, deren Buchungssätze nicht den Betrag ergeben'

# ── Texte (Seite und PDF) ─────────────────────────────────────────────────────

USTVA_TITLE = 'Umsatzsteuer-Voranmeldung'
USTVA_MENU_LABEL = 'USt-Voranmeldung'
USTVA_HINT_TEXT = ('Aus den Buchungen dieser App gerechnet, zum Übertragen in den Vordruck – die App übermittelt nichts. '
                   'Kein amtliches Formular; keine Steuerberatung, ersetzt nicht die Prüfung durch ein Steuerbüro.')
USTVA_DATE_TEXT = ('Erlöse zählen nach dem Datum der Zahlung (Bankbewegung bzw. Kassenbuchung). Die Vorsteuer zählt nach dem Vorsteuer-Datum: dem gesetzten Datum, '
                   'sonst dem Datum des Belegs, sonst dem Datum des Satzes. Das Datum des Belegs gilt nur, wenn alle verknüpften Belege dasselbe lesbare Datum tragen '
                   'und es höchstens ein Jahr vor und nicht nach der Zahlung liegt. Ein gesetztes Datum, ein nachträglich verknüpfter oder umdatierter Beleg ändert auch die Zahlen früherer Zeiträume.')
USTVA_ROUNDING_TEXT = ('Bemessungsgrundlage genau und in vollen Euro ohne Cent. Die Steuer zu 81 und 86 steht so, wie der Vordruck sie aus den vollen Euro '
                       'rechnet; daraus ergibt sich Kennzahl 83. In den Vordruck gehören die vollen Euro zu 81 und 86 und die Vorsteuer (66). Die gebuchte Umsatzsteuer und '
                       'die Rundungsdifferenz stehen nur zur Abstimmung darunter, die Konten zeigen die gebuchte Steuer.')
USTVA_OPEN_PERIOD_TEXT = 'Der Zeitraum ist noch nicht abgelaufen.'
USTVA_UNASSIGNED_TEXT = 'Was die Seite keiner Kennzahl sicher zuordnet, steht unter „Nicht zugeordnet“ und zählt in keiner Kennzahl – bitte selbst prüfen.'
USTVA_NOT_SHOWN_TEXT = ('Nicht abgebildet: Umsätze nach § 13b, innergemeinschaftliche Lieferungen und Erwerbe, Einfuhrumsatzsteuer, die '
                        'Sondervorauszahlung (Kz 39) und die Kennzahlen 65 und 69. Steuerfreie Umsätze ordnet die Seite keiner Kennzahl zu.')
USTVA_SIGN_TEXT = 'Vorzeichen unter „Nicht zugeordnet“ wie gebucht; eine zurückgenommene Zahlung steht dort mit Minuszeichen.'
USTVA_RECON_TEXT = ('Die gebuchte Steuer der Kennzahlen (nicht die des Vordrucks) steht gegen Umsatzsteuer abzüglich Vorsteuer laut EÜR im selben Zeitraum. '
                    'Die EÜR zählt die Vorsteuer mit der Zahlung: Vorsteuer, die hier in Kennzahl 66 zählt, in der EÜR aber in einem anderen Zeitraum steht, wird addiert, '
                    'Vorsteuer, die die EÜR hier hat und die in einem anderen Zeitraum in Kennzahl 66 zählt, abgezogen. Eine Abweichung entsteht durch die Posten unter '
                    '„Nicht zugeordnet“ (auch durch Vorsteuer, die in einem anderen Zeitraum dort steht) und durch Sätze mit anderem Datum als ihre Bankbewegung.')
USTVA_INPUT_SHIFT_TEXT = ('Vorsteuer, die hier nach dem Datum des Belegs oder des Satzes zählt, obwohl die Zahlung in einem anderen Zeitraum liegt '
                          '(Anzahl der Sätze: {count}, zusammen {tax} € Vorsteuer).')
USTVA_INPUT_ELSEWHERE_TEXT = ('Vorsteuer, die in diesem Zeitraum gebucht oder bezahlt ist, aber nach ihrem Vorsteuer-Datum in einem anderen Zeitraum zählt '
                              '(Anzahl der Sätze: {count}, zusammen {tax} € Vorsteuer). Ist dieser Zeitraum schon abgegeben, bitte prüfen, ob die Vorsteuer dort enthalten ist.')
USTVA_INPUT_LINK_LABEL = 'Vorsteuer-Datum prüfen'
USTVA_SMALL_BUSINESS_TEXT = 'Bei Kleinunternehmerregelung ist in der Regel keine Voranmeldung abzugeben.'
USTVA_SOLL_TEXT = ('Die eigene Firma ist auf Soll-Versteuerung gestellt. Diese Seite rechnet nur nach vereinnahmten Entgelten und zeigt '
                   'deshalb keine Zahlen.')
USTVA_UNSET_TEXT = ('Die Besteuerungsart ist nicht festgelegt. Zahlen zeigt die Seite nur bei Ist-Versteuerung – einzustellen in den '
                    'Stammdaten der eigenen Firma.')
USTVA_PDF_NOT_IST_TEXT = 'Die Umsatzsteuer-Voranmeldung gibt es nur bei Ist-Versteuerung.'
USTVA_KIND_LABEL = 'Anmeldezeitraum'
COLUMN_KZ, COLUMN_LABEL, COLUMN_BASE, COLUMN_WHOLE, COLUMN_TAX = 'Kz', 'Bezeichnung', 'Bemessungsgrundlage €', 'in vollen €', 'Steuer €'
LABEL_81 = 'Steuerpflichtige Umsätze 19 %'
LABEL_86 = 'Steuerpflichtige Umsätze 7 %'
LABEL_VAT_TOTAL = 'Umsatzsteuer (81 und 86)'
LABEL_VAT_BOOKED = 'Gebuchte Umsatzsteuer (81 und 86)'
LABEL_ROUNDING_DIFFERENCE = 'Rundungsdifferenz (gebucht abzüglich Vordruck)'
LABEL_66 = 'Vorsteuer aus Rechnungen anderer Unternehmer'
LABEL_83 = 'Verbleibende Vorauszahlung (Überschuss mit Minus)'
RECON_HEADING = 'Abstimmung'
LABEL_INPUT_SHIFT_IN = 'Vorsteuer hier gezählt, in der EÜR in einem anderen Zeitraum'
LABEL_INPUT_SHIFT_OUT = 'Vorsteuer in der EÜR hier, gezählt in einem anderen Zeitraum'
RECON_COLUMNS = ('Gebuchte Steuer der Kennzahlen (81 + 86 − 66)', LABEL_INPUT_SHIFT_IN, LABEL_INPUT_SHIFT_OUT, 'Umsatzsteuer abzüglich Vorsteuer laut EÜR', 'Abweichung')
RECON_UNKNOWN = '–'          # steht für einen Wert der Abstimmung, den die EÜR nicht als ganze Zahl liefert
UNASSIGNED_HEADING = 'Nicht zugeordnet'
UNASSIGNED_COLUMNS = ('Grund', 'Anzahl', 'Netto €', 'Steuer €')
UNASSIGNED_SUM_LABEL = 'Summe Nicht zugeordnet'
UNASSIGNED_NONE_TEXT = 'Keine Posten.'
USTVA_PERIOD_LINE = 'Zeitraum: {von} bis {bis} ({label})'
USTVA_FOOTER = ('Aus den Buchungen dieser App gerechnet: Erlöse nach dem Datum der Zahlung, Vorsteuer nach dem Vorsteuer-Datum.',
                'Kein amtliches Formular; die App übermittelt nichts. Keine Steuerberatung; ersetzt nicht die Prüfung durch ein Steuerbüro.')

# ── Zeitraum, Bezeichnung, Dateiname ──────────────────────────────────────────

_ISO_DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
_QUARTER_END_MONTHS = (3, 6, 9, 12)


def quarter_end_month(month: int) -> int:
    """Der letzte Monat des Kalenderquartals, in dem ``month`` (1 bis 12) liegt: 3, 6, 9 oder 12."""
    return (month - 1) // 3 * 3 + 3


def _iso_day(text):
    """Das Datum zu einem ISO-Text ``JJJJ-MM-TT`` (genau diese Form) – sonst ``None``."""
    if not isinstance(text, str) or not _ISO_DATE.fullmatch(text):
        return None
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def _strict_day(text):
    """Das Datum zu einem Text in der strengen Form des gesetzten Vorsteuer-Datums (``invoice_versions.is_iso_date``: ein Kalendertag ``JJJJ-MM-TT`` im Jahr 1900 bis 2200, ohne Leerraum;
    ``0026-03-05`` ist keiner) – sonst ``None``. Nach dieser Form richten sich das Belegdatum und das Zahlungsdatum der Regel in ``input_tax_date``."""
    return datetime.date.fromisoformat(text) if is_iso_date(text) else None


def is_calendar_quarter(date_from: str, date_to: str) -> bool:
    """Genau ein Kalenderquartal: vom 1. Januar, 1. April, 1. Juli oder 1. Oktober bis zum letzten Tag des dritten Monats, im selben Jahr. Ein Wert,
    der kein ISO-Datum ``JJJJ-MM-TT`` ist, gilt als keines."""
    first, last = _iso_day(date_from), _iso_day(date_to)
    if first is None or last is None:
        return False
    return (first.year == last.year and first.day == 1 and first.month in (1, 4, 7, 10) and last.month == first.month + 2
            and last.day == calendar.monthrange(last.year, last.month)[1])


def ustva_period(year: int, month: int, kind: str) -> tuple[str, str]:
    """Der Zeitraum einer Voranmeldung als ISO-Datumspaar (von, bis): der Kalendermonat, bei ``quartal`` das Quartal, das mit ``month`` endet.
    ``ValueError`` bei einem Jahr außerhalb von 1 bis 9999, einem Monat außerhalb von 1 bis 12, einer unbekannten Art oder einem Quartal, dessen
    Monat nicht 3, 6, 9 oder 12 ist."""
    if not (isinstance(year, int) and isinstance(month, int) and 1 <= month <= 12 and 1 <= year <= 9999):
        raise ValueError(f'Ungültiger Zeitraum: Jahr {year!r}, Monat {month!r}')
    if kind == KIND_MONTH:
        first_month = month
    elif kind == KIND_QUARTER and month in _QUARTER_END_MONTHS:
        first_month = month - 2
    else:
        raise ValueError(f'Ungültiger Anmeldezeitraum: {kind!r} mit Monat {month!r}')
    return f'{year:04d}-{first_month:02d}-01', f'{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}'


def period_label(year: int, month: int, kind: str) -> str:
    """``März 2026`` bzw. ``1. Quartal 2026``. Gültigkeit wie bei ``ustva_period``."""
    ustva_period(year, month, kind)
    if kind == KIND_QUARTER:
        return f'{month // 3}. Quartal {year}'
    return month_label(year, month)


def ustva_filename(year: int, month: int, kind: str) -> str:
    """``USt-Voranmeldung_2026-03.pdf`` bzw. ``USt-Voranmeldung_2026-Q1.pdf``. Gültigkeit wie bei ``ustva_period``."""
    ustva_period(year, month, kind)
    suffix = f'Q{month // 3}' if kind == KIND_QUARTER else f'{month:02d}'
    return f'USt-Voranmeldung_{year:04d}-{suffix}.pdf'


# ── Rundung der Bemessungsgrundlage, Steuer des Vordrucks ─────────────────────

def whole_euros(minor: int) -> int:
    """Der Betrag in vollen Euro (Minor Units mit 0 Cent), gerundet nach ``BASE_ROUNDING`` – exakt in ``Decimal``, nie über ``float``."""
    return int((Decimal(minor) / FACTOR).quantize(Decimal(1), rounding=BASE_ROUNDING) * FACTOR)


def format_whole(minor: int) -> str:
    """Der Betrag in vollen Euro, deutsch (``12.345``)."""
    return format_de(whole_euros(minor), 0)


def tax_on_whole_euros(whole: int, rate: int) -> int:
    """Die Steuer, die der Vordruck aus einer Bemessungsgrundlage in vollen Euro (``whole``, Minor Units, ein Vielfaches von ``FACTOR``) und einem ganzen
    Prozentsatz (``rate``, eine ``int``) rechnet: ``whole`` × ``rate`` / 100, nur mit ganzen Zahlen und ohne Rundung – bei vollen Euro geht die Division immer
    auf, und das Ergebnis ist ein ganzer Cent-Betrag. ``ValueError``, wenn nicht (``whole`` ist dann kein Vielfaches von ``FACTOR``): Es wird nie gerundet."""
    quotient, rest = divmod(whole * rate, 100)
    if rest or quotient % (FACTOR // 100):
        raise ValueError(f'Die Steuer aus {whole!r} zu {rate!r} % ist kein ganzer Cent-Betrag')
    return quotient


# ── Das Vorsteuer-Datum ───────────────────────────────────────────────────────

class InputTaxDate(NamedTuple):
    """Das maßgebliche Vorsteuer-Datum eines Satzes (``input_tax_date``): ``date`` als ISO-Text (bei der Herkunft ``own`` das Datum des Satzes, wie es steht), ``origin``
    (``ORIGIN_SET``, ``ORIGIN_DOCUMENT`` oder ``ORIGIN_OWN``) und ``refused``: warum ein vorhandenes Belegdatum nicht galt (``DOCUMENT_UNREADABLE``, ``DOCUMENTS_DIFFER``,
    ``DOCUMENT_AFTER_PAYMENT``, ``DOCUMENT_TOO_OLD``, ``PAYMENT_UNREADABLE``) – nur bei der Herkunft ``own``, sonst ``None``."""
    date: str | None
    origin: str
    refused: str | None = None


def document_dates_of(own, parent) -> tuple[str | None, ...]:
    """Die Daten der Belege, die für das Vorsteuer-Datum eines Satzes betrachtet werden – EINE Ebene: die Belege des Satzes selbst (``own``); hat er keinen Beleg, die Belege seiner Bankbewegung
    (``parent``). Hat der Satz Belege, aber keinen mit lesbarem Datum, bleibt es bei seiner Ebene – die Belege der Bankbewegung treten nie an ihre Stelle. Jedes lesbare Datum einmal, nach Datum
    geordnet; lesbar ist, was ``_strict_day`` liest – ein Kalendertag in der Form des gesetzten Datums, Jahr 1900 bis 2200. Hat ein betrachteter Beleg kein lesbares Datum (jeder andere Wert,
    auch ``None``), steht am Ende ein ``None`` (``input_tax_date``: ``DOCUMENT_UNREADABLE``). Ohne Belege: ``()``."""
    level = tuple(own) or tuple(parent)
    readable = tuple(sorted({text for text in level if _strict_day(text) is not None}))
    return readable + (None,) if any(_strict_day(text) is None for text in level) else readable


def input_tax_date(set_date, document_dates, entry_date, payment_date) -> InputTaxDate:
    """Das Vorsteuer-Datum eines Satzes – der Tag, nach dem die Voranmeldung seine Vorsteuer zählt – und seine Herkunft. EINE Stelle der Regel:

    1. Ist ein Datum gesetzt (``set_date``, ein lesbarer Kalendertag im Sinn von ``_strict_day``), gilt es (``ORIGIN_SET``) – auch nach der Zahlung und ohne Grenze davor.
    2. Sonst das Datum der Belege (``ORIGIN_DOCUMENT``; ``document_dates``: ``document_dates_of``): Es gilt nur, wenn JEDER betrachtete Beleg ein lesbares Datum hat (``_strict_day``; ein einziger
       Beleg ohne lesbares Datum genügt für ``DOCUMENT_UNREADABLE`` – er kann der maßgebliche sein), alle diese Daten gleich sind und dieses Datum weder nach dem Zahlungsdatum (``payment_date``)
       noch mehr als ``DOCUMENT_MAX_AGE_DAYS`` Tage davor liegt – ein Belegdatum kann der Tag des Uploads sein und verschiebt die Vorsteuer nie von selbst nach hinten, ein viel älteres ist meist
       ein Tippfehler. Ein Zahlungsdatum, das kein lesbarer Kalendertag ist, lässt die Prüfung nicht zu: Das Belegdatum gilt dann nicht. Warum es nicht galt, steht in ``refused`` – in dieser
       Reihenfolge: ``DOCUMENT_UNREADABLE``, ``DOCUMENTS_DIFFER``, ``PAYMENT_UNREADABLE``, ``DOCUMENT_AFTER_PAYMENT``, ``DOCUMENT_TOO_OLD``.
    3. Sonst das Datum des Satzes (``entry_date``, ``ORIGIN_OWN``)."""
    if _strict_day(set_date) is not None:
        return InputTaxDate(set_date, ORIGIN_SET)
    dates = list(document_dates)
    refused = None
    if any(_strict_day(text) is None for text in dates):
        refused = DOCUMENT_UNREADABLE
    elif len(set(dates)) > 1:
        refused = DOCUMENTS_DIFFER
    elif dates:
        day = dates[0]
        paid = _strict_day(payment_date)
        if paid is None:
            refused = PAYMENT_UNREADABLE
        else:
            age = (paid - _strict_day(day)).days
            if age < 0:
                refused = DOCUMENT_AFTER_PAYMENT
            elif age > DOCUMENT_MAX_AGE_DAYS:
                refused = DOCUMENT_TOO_OLD
            else:
                return InputTaxDate(day, ORIGIN_DOCUMENT)
    return InputTaxDate(entry_date, ORIGIN_OWN, refused)


# ── Die Zuordnung eines Satzes ────────────────────────────────────────────────

@dataclass(frozen=True)
class UstvaEntry:
    """Ein Satz, wie ``Database.get_ustva`` ihn aus der Datenbank liest. ``amount`` und ``tax`` sind Minor Units, ``None`` heißt nicht lesbar (der
    Steuerbetrag NULL ist 0). ``parent_date``: das Datum der Bankbewegung, nur bei einem Kind. ``asset_transfer``: Umbuchung Anlage ↔ Erfolgskonto
    (``matching.is_asset_transfer``) oder jeder andere Satz der Sektion 3 der EÜR: ein Satz des AfA-Plans ohne Zahlung (AfA alter Form ohne Gegenkonto).

    Das Vorsteuer-Datum: ``set_date`` (das gesetzte Datum, ``None`` = keines), ``document_dates`` (die Daten der betrachteten Belege, ``document_dates_of``; ein ``None`` steht für Belege ohne lesbares
    Datum), daraus ``input_date`` und ``input_origin`` (``input_tax_date``) und ``document_refused`` (warum ein vorhandenes Belegdatum nicht galt). Ein Satz ohne diese Angaben (die Standardwerte,
    ``input_date`` ist ``None``) zählt nach seinem eigenen Datum. ``payment_date``: das Datum der Zahlung – das der Bankbewegung, bei einem Satz ohne Bankbewegung sein eigenes."""
    booking_id: int
    source: str
    form: str
    coa_number: int | None
    counter_number: int | None
    amount: int | None
    tax: int | None
    rate: object
    entry_date: str | None
    parent_date: str | None
    asset_transfer: bool
    set_date: str | None = None
    document_dates: tuple[str | None, ...] = ()
    input_date: str | None = None
    input_origin: str | None = None
    document_refused: str | None = None

    @property
    def payment_date(self) -> str | None:
        return self.parent_date if self.parent_date is not None else self.entry_date


@dataclass(frozen=True)
class Assignment:
    """Wohin ein Satz gehört: ``target`` ist ``KZ_81``, ``KZ_86``, ``KZ_66``, ein Schlüssel von ``UNASSIGNED_REASONS`` (auch ``UNREADABLE``) oder
    ``NEUTRAL``; ``account`` das Konto im Kontendetail (``None`` = keines). ``base`` und ``tax`` in Minor Units: bei 81 und 86 netto und Steuer wie
    gebucht, bei 66 das Negative davon (eine Ausgabe und ihre Vorsteuer sind positiv), sonst wie gebucht; ``UNREADABLE``: 0. „Wie gebucht“ heißt bei der
    zurückgenommenen Zahlungsumbuchung: von der Seite des Erlöskontos (``revenue_side``) – sie mindert."""
    target: str
    account: int | None
    base: int
    tax: int


def _within(number, bounds) -> bool:
    return number is not None and bounds[0] <= number <= bounds[1]


def in_period(day, date_from, date_to) -> bool:
    """Liegt ``day`` (ISO-Text) im Zeitraum – als Text verglichen wie in den Abfragen; kein Text liegt in keinem Zeitraum."""
    return isinstance(day, str) and date_from <= day <= date_to


def _is_sales(number) -> bool:
    """Ein Erlöskonto (4000–4999 und 6884–6892), das kein Wartekonto ist."""
    return number is not None and datev_keys.is_revenue_number(number) and number not in WAITING_NUMBERS


def _is_income(number) -> bool:
    """Ein Erlöskonto, dessen Steuer die EÜR als Umsatzsteuer führt: 4000–4999 ohne die Wartekonten (``reporting.INCOME_ACCOUNT_RANGE``) – 6884–6892 gehören nicht dazu."""
    return _is_sales(number) and _within(number, INCOME_ACCOUNT_RANGE)


def revenue_side(entry: UstvaEntry) -> UstvaEntry:
    """Die zurückgenommene Zahlungsumbuchung „Erlöskonto an Wartekonto“ (so schreibt eine Quelle die Rücknahme) in der Schreibweise der App: „Wartekonto an
    Erlöskonto“ mit umgekehrtem Vorzeichen von Betrag und Steuer. Es ist dieselbe Buchung, von der Seite des Erlöskontos gelesen – so rechnet sie die EÜR
    (``Database._euer_totals``), und so mindert sie die Kennzahl ihrer Zahlung (T3). Jeder andere Satz bleibt, wie er ist: einer mit nicht lesbarem Betrag,
    „Erlöskonto an Debitor“ und 6884–6892 gegen ein Wartekonto (beide liest die EÜR anders). Zweimal angewandt ändert sich nichts mehr."""
    if (entry.form == FORM_TRANSFER and entry.amount is not None and entry.tax is not None
            and _is_income(entry.coa_number) and entry.counter_number in WAITING_NUMBERS):
        return replace(entry, coa_number=entry.counter_number, counter_number=entry.coa_number, amount=-entry.amount, tax=-entry.tax)
    return entry


def _is_chain_side(number) -> bool:
    """Eine Seite der Rechnungskette: ein Wartekonto oder ein Debitor."""
    return number in WAITING_NUMBERS or datev_keys.is_debtor_number(number)


def _is_private_transfer(entry: UstvaEntry) -> bool:
    """Eine Umbuchung zwischen einem Privatkonto und einem Erfolgskonto (4000–7999)."""
    if entry.form != FORM_TRANSFER:
        return False
    coa, counter = entry.coa_number, entry.counter_number
    return ((_within(coa, PRIVATE_RANGE) and _within(counter, PL_RANGE)) or (_within(counter, PRIVATE_RANGE) and _within(coa, PL_RANGE)))


def _tax_fits(amount: int, tax: int, pct: float) -> bool:
    """Passt die gebuchte Steuer zu Betrag und Satz? Betrag und Steuer sind ≠ 0 und haben dasselbe Vorzeichen, und die Steuer weicht von Netto × Satz
    (Netto = Betrag − Steuer) höchstens um ``TAX_TOLERANCE_MINOR`` ab – gerechnet in ``Decimal``, nie mit ``float``."""
    if amount == 0 or tax == 0 or (amount > 0) != (tax > 0):
        return False
    expected = Decimal(amount - tax) * Decimal(str(pct)) / 100
    return abs(Decimal(tax) - expected) <= TAX_TOLERANCE_MINOR


def _revenue_target(number: int, pct: float, amount: int, tax: int) -> str:
    """Erlösregel R: wohin ein Satz auf dem Erlöskonto ``number`` gehört."""
    if number == ACCOUNT_4185:
        return 'account_4185'
    if pct == 0:
        return 'tax_without_rate' if tax != 0 else 'zero_rate'
    if pct not in (RATE_81, RATE_86):
        return 'other_rate'
    if not _tax_fits(amount, tax, pct):
        return 'rate_tax_mismatch'
    return KZ_81 if pct == RATE_81 else KZ_86


def _purpose(entry: UstvaEntry):
    """Das Zweckkonto einer Zahlung wie in ``get_euer_data``: bei ``purpose_first`` das Konto, sonst das Gegenkonto (Kontonummer oder ``None``)."""
    return entry.coa_number if entry.form == FORM_PURPOSE_FIRST else entry.counter_number


def _is_booked_before(entry: UstvaEntry) -> bool:
    """Eine Zahlung, deren Erlös schon seit der Forderung in den Büchern steht: dasselbe Erfolgskonto auf beiden Seiten, gelesen wie „Erlöskonto an Bank“
    (``db.invoice_payments.REVENUE_FORM``). Nur für Zahlungen gefragt: Als Umbuchung ist es der Satz einer Quelle, der sich aufhebt."""
    return entry.coa_number == entry.counter_number and _within(entry.coa_number, PL_RANGE)


def is_input_tax_entry(entry: UstvaEntry) -> bool:
    """Trägt der Satz Vorsteuer, die nach ihrem Vorsteuer-Datum zählt? Betrag und Steuer sind lesbar, die Steuer ist ≠ 0, die Form ist weder Spiegel noch Umbuchung (auch keine
    Abschreibung alter Form, ``asset_transfer``), und das Zweckkonto ist ein Aufwands- oder Anlagekonto (``datev_keys.is_expense_or_asset_number``) – genau die Wege Z9 bis Z12 von ``_classify``:
    Kennzahl 66 oder einer der Gründe ``tax_without_rate``, ``input_other_rate`` und ``rate_tax_mismatch``."""
    if (entry.amount is None or entry.tax is None or entry.tax == 0 or entry.form in MIRROR_FORMS or entry.form == FORM_TRANSFER
            or entry.asset_transfer or _is_booked_before(entry)):
        return False
    purpose = _purpose(entry)
    return purpose is not None and datev_keys.is_expense_or_asset_number(purpose)


def _classify(entry: UstvaEntry) -> tuple[str, int | None]:
    """Schritt 2 der Zuordnung (``(Ziel, Konto)``) für einen lesbaren Satz mit Betrag oder Steuer ≠ 0: das Zweckkonto wie in ``get_euer_data`` (bei
    ``purpose_first`` das Konto, sonst das Gegenkonto; bei einer Umbuchung das Gegenkonto), danach die Regeln T1–T11 (Umbuchung, Spiegel), Z1–Z16
    (Zahlung) und R1–R7 (Erlöse) aus ``docs/regeln/auswertungen.md``."""
    coa, counter = entry.coa_number, entry.counter_number
    amount, tax = entry.amount, entry.tax
    pct = datev_keys.percent(entry.rate)

    if entry.asset_transfer and tax != 0:
        return 'transfer_other', _purpose(entry)                                                        # T8 („0520 an 4845“, eine AfA mit Steuer): keine Zahlung
    if entry.form in MIRROR_FORMS:
        return (NEUTRAL, None) if tax == 0 else ('tax_other', counter)                                  # T1, T2
    if entry.form == FORM_TRANSFER:
        if _is_chain_side(coa) or _is_chain_side(counter):
            if _is_sales(counter):
                return _revenue_target(counter, pct, amount, tax), counter                              # T3 („4405 an 4400“)
            if _is_sales(coa):
                return 'transfer_other', coa                                                            # T4
            return (NEUTRAL, None) if tax == 0 else ('transfer_other', counter)                         # T5, T6
        if entry.asset_transfer:
            return NEUTRAL, None                                                                        # T7
        if _is_private_transfer(entry):
            if tax != 0 and _within(coa, PRIVATE_RANGE) and _is_income(counter):
                return _revenue_target(counter, pct, amount, tax), counter                              # T9 mit Steuer („2100 an 4640“)
            return 'private_transfer', counter if _within(coa, PRIVATE_RANGE) else coa                  # T9 (die Erfolgsseite)
        if tax != 0 or _is_sales(coa) or _is_sales(counter):
            return 'transfer_other', counter if counter is not None else coa                            # T10
        return NEUTRAL, None                                                                            # T11

    purpose = _purpose(entry)
    if purpose is None:
        return 'no_account', None                                                                       # Z1
    if purpose in WAITING_NUMBERS:
        return 'waiting', purpose                                                                       # Z2
    if _is_booked_before(entry):
        return 'booked_before', purpose                                                                 # Z16 („4400 an 4400“)
    if datev_keys.is_debtor_number(purpose):
        return (NEUTRAL, None) if tax == 0 else ('tax_other', purpose)                                  # Z3, Z4
    if _is_sales(purpose):
        return _revenue_target(purpose, pct, amount, tax), purpose                                      # Z5
    if _within(purpose, PRIVATE_RANGE):
        return (NEUTRAL, None) if tax == 0 else ('private_tax', purpose)                                # Z6, Z7
    if datev_keys.is_expense_or_asset_number(purpose):
        if tax == 0:
            return NEUTRAL, None                                                                        # Z8
        if pct == 0:
            return 'tax_without_rate', purpose                                                          # Z9
        if pct not in INPUT_TAX_RATES:
            return 'input_other_rate', purpose                                                          # Z10
        if not _tax_fits(amount, tax, pct):
            return 'rate_tax_mismatch', purpose                                                         # Z11
        return KZ_66, purpose                                                                           # Z12
    if purpose in TAX_ACCOUNT_NUMBERS and amount != 0:
        return 'tax_account', purpose                                                                   # Z13
    return (NEUTRAL, None) if tax == 0 else ('tax_other', purpose)                                      # Z14, Z15


def assign(entry: UstvaEntry, date_from: str, date_to: str) -> Assignment:
    """Wohin ein Satz im Zeitraum ``date_from`` bis ``date_to`` gehört: in genau eine Kennzahl, einen Grund unter „Nicht zugeordnet“ oder nach
    ``NEUTRAL`` (nie mit Steuer). Vorab: die zurückgenommene Zahlungsumbuchung wird von der Seite des Erlöskontos gelesen (``revenue_side``).
    Schritt 1: ein Betrag oder Steuerbetrag, der nicht lesbar ist, gibt ``UNREADABLE`` (Basis und Steuer 0); Betrag und
    Steuer 0 sind ``NEUTRAL``. Schritt 2: ``_classify``. Schritt 3 (nur bei einer Kennzahl oder einem Grund, ``NEUTRAL`` bleibt): ein eigenständiger Satz
    ist ``private_transfer`` (Umbuchung Privat ↔ Erfolgskonto) oder ``no_bank``; ein Satz mit Vorsteuer (``is_input_tax_entry``) zählt im Zeitraum seines
    Vorsteuer-Datums (``input_date``, ohne Angabe das Datum des Satzes) – liegt es außerhalb, ist er ``input_other_period``, sonst bleibt sein Ziel aus Schritt 2
    (Kennzahl 66 oder ein Grund der Vorsteuer); jeder andere Satz, dessen eigenes Datum oder dessen Bankbewegung außerhalb des Zeitraums liegt, ist ``other_date`` –
    liegen beide Daten im Zeitraum, zählt der Satz normal."""
    if entry.amount is None or entry.tax is None:
        return Assignment(UNREADABLE, None, 0, 0)
    entry = revenue_side(entry)
    net = entry.amount - entry.tax
    if entry.amount == 0 and entry.tax == 0:
        return Assignment(NEUTRAL, None, net, entry.tax)
    target, account = _classify(entry)
    if target != NEUTRAL:
        if entry.source == SOURCE_STANDALONE:
            if _is_private_transfer(entry):
                target = 'private_transfer'
                account = entry.counter_number if _within(entry.coa_number, PRIVATE_RANGE) else entry.coa_number
            else:
                target = 'no_bank'
        elif is_input_tax_entry(entry):
            if not in_period(entry.input_date or entry.entry_date, date_from, date_to):
                target = INPUT_OTHER_PERIOD
        elif entry.source == SOURCE_OTHER_DATE or (entry.parent_date is not None
                                                    and not date_from <= entry.parent_date <= date_to):
            target = 'other_date'
    if target == KZ_66:
        return Assignment(target, account, -net, -entry.tax)
    return Assignment(target, account, net, entry.tax)


# ── Der Bericht ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class AccountLine:
    """Ein Konto im Kontendetail einer Kennzahl oder eines Grundes; ``number`` ``None`` = kein Konto."""
    number: int | None
    name: str
    count: int
    base: int
    tax: int


@dataclass(frozen=True)
class Figure:
    """Eine Kennzahl: ``base`` genau, ``base_whole`` in vollen Euro (aus der Summe gerechnet, nie je Konto; bei 66 unbenutzt: 0), ``tax`` die gebuchte Steuer,
    ``form_tax`` die Steuer des Vordrucks: bei 81 und 86 ``base_whole`` × Satz (``FORM_RATES``) / 100, ganzzahlig, bei 66 gleich ``tax`` (wie gebucht, auf den
    Cent). Die Invarianten rechnen mit ``tax``."""
    key: str
    kz: str
    label: str
    base: int
    base_whole: int
    tax: int
    form_tax: int
    accounts: tuple[AccountLine, ...]


@dataclass(frozen=True)
class UnassignedGroup:
    """Ein Grund unter „Nicht zugeordnet“ mit Anzahl, Netto und Steuer (Vorzeichen wie gebucht: Einnahmen positiv, Ausgaben negativ; die
    zurückgenommene Zahlungsumbuchung von der Seite des Erlöskontos, ``revenue_side``: negativ)."""
    key: str
    label: str
    count: int
    net: int
    tax: int
    accounts: tuple[AccountLine, ...]


@dataclass(frozen=True)
class UstvaReport:
    """Die Voranmeldung eines Zeitraums. ``figures``: 81 und 86 (immer da, auch bei 0); ``input_tax``: 66 (positiv: Vorsteuer). ``vat_total``: die gebuchte
    Umsatzsteuer (81 + 86), ``form_vat_total``: die Umsatzsteuer des Vordrucks (die ``form_tax`` von 81 und 86), ``rounding_difference``: ``vat_total`` −
    ``form_vat_total``; ``prepayment``: Kz 83 = ``form_vat_total`` − die Vorsteuer (66).
    ``unassigned``: nur die Gründe mit Sätzen, in der Reihenfolge von ``UNASSIGNED_REASONS`` – auch ``unreadable``. ``unbooked_*``: Bankbewegungen ohne
    Satz, ``unbalanced_*``: Bankbewegungen, deren Sätze nicht ihren Betrag ergeben (Zahl und Summe der Reste ohne Vorzeichen) – beide kein Satz und nicht in
    der Invariante. ``recon_*``: die GEBUCHTE Steuer der Kennzahlen (``vat_total`` − 66) gegen Umsatzsteuer plus Vorsteuer laut EÜR; ``None`` bei ``recon_euer`` und
    ``recon_difference``, wenn die EÜR die Summe nicht als ganze Zahl liefert (eine Kommazahl im Bestand – nichts wird abgeschnitten). Die EÜR zählt die Vorsteuer mit der
    Zahlung, die Seite nach dem Vorsteuer-Datum; ``input_shift_in`` (A) ist die Vorsteuer in Kennzahl 66 (positiv) von Sätzen, die die EÜR hier nicht liest (Quelle nicht
    ``euer``), ``input_shift_out`` (B) die Vorsteuer der Sätze unter ``input_other_period``, die die EÜR hier liest und die ohne die Regel des Vorsteuer-Datums in Kennzahl 66 stünden
    (``_classify``) – in einem anderen Zeitraum zählen sie dort in Kennzahl 66; −Steuer, wie gebucht: eine Ausgabe ist positiv –, und ``recon_difference`` = ``recon_page`` + A − B −
    ``recon_euer``. Ein Satz, den die EÜR hier liest und der in seinem Zeitraum unter einem Grund der Vorsteuer (``input_other_rate`` …) steht, ist weder in A noch in B: Er zeigt sich
    hier als Abweichung (er steht in Kennzahl 66 nirgends). ``input_hint_*``: Zahl und Vorsteuer
    (positiv: eine Ausgabe) der Sätze mit Vorsteuer, die hier zählen (Kennzahl 66 oder ein Grund der Vorsteuer), deren Vorsteuer-Datum nicht gesetzt ist und deren Zahlung
    nicht im Zeitraum liegt – der Hinweis der Seite.
    ``read_*`` sind alle gelesenen Sätze (``read_net`` und ``read_tax`` nur die lesbaren, wie gebucht – die zurückgenommene Zahlungsumbuchung von der Seite
    des Erlöskontos, ``revenue_side``); jeder Satz steht in genau einer Kennzahl, einem
    Grund (mit ``unreadable``) oder bei ``neutral_*`` – daraus die Invarianten in ``tests/test_ustva.py``."""
    year: int
    month: int
    kind: str
    date_from: str
    date_to: str
    figures: tuple[Figure, ...]
    vat_total: int
    form_vat_total: int
    rounding_difference: int
    input_tax: Figure
    prepayment: int
    unassigned: tuple[UnassignedGroup, ...]
    unassigned_net: int
    unassigned_tax: int
    unbooked_count: int
    unbooked_amount: int
    unbalanced_count: int
    unbalanced_amount: int
    recon_page: int
    recon_euer: int | None
    recon_difference: int | None
    input_shift_in: int
    input_shift_out: int
    input_hint_count: int
    input_hint_tax: int
    read_count: int
    read_net: int
    read_tax: int
    neutral_count: int
    neutral_net: int
    neutral_tax: int
    unreadable_count: int
    has_small_business: bool


class _Sum:
    """Anzahl, Basis und Steuer eines Ziels, dazu je Konto."""
    __slots__ = ('count', 'base', 'tax', 'accounts')

    def __init__(self):
        self.count = self.base = self.tax = 0
        self.accounts: dict = {}

    def add(self, account, base, tax):
        self.count += 1
        self.base += base
        self.tax += tax
        line = self.accounts.setdefault(account, [0, 0, 0])
        line[0] += 1
        line[1] += base
        line[2] += tax

    def lines(self, names: dict) -> tuple[AccountLine, ...]:
        """Die Konten nach Nummer, ein Eintrag ohne Konto zuletzt."""
        return tuple(AccountLine(number, names.get(number, ''), *line)
                     for number, line in sorted(self.accounts.items(), key=lambda item: (item[0] is None, item[0] or 0)))


def account_text(number: int | None, name: str) -> str:
    """``4400 Erlöse`` – ohne Namen nur die Nummer, ohne Nummer ein Gedankenstrich."""
    if number is None:
        return '–'
    return f'{number} {name}' if name else str(number)


def account_label(line: AccountLine) -> str:
    """``4400 Erlöse`` – ohne Namen nur die Nummer, ohne Nummer ein Gedankenstrich (``account_text``)."""
    return account_text(line.number, line.name)


def format_recon(minor) -> str:
    """Ein Betrag der Abstimmung auf den Cent, deutsch; ``None`` (die EÜR liefert dort keine ganze Zahl) steht als ``RECON_UNKNOWN`` da."""
    return RECON_UNKNOWN if minor is None else format_amount(minor)


def build_ustva(year: int, month: int, kind: str, entries, names: dict, euer_vat_minor, euer_input_minor, unbooked: tuple[int, int],
                unbalanced: tuple[int, int] = (0, 0)) -> UstvaReport:
    """Der Bericht zu den Sätzen ``entries`` (``UstvaEntry``) des Zeitraums von ``ustva_period`` (``ValueError`` wie dort). ``names``: Name je
    Kontonummer. ``euer_vat_minor`` und ``euer_input_minor``: Umsatzsteuer und Vorsteuer laut EÜR im selben Zeitraum (``EuerTotals``, Minor Units,
    Vorzeichen wie dort) für die Abstimmung; ist einer keine ganze Zahl (eine Kommazahl im Bestand), bleiben ``recon_euer`` und ``recon_difference``
    ``None`` – sie werden nie abgeschnitten. ``unbooked``: ``(Summe, Zahl)`` der Bankbewegungen ohne Satz (``Database._liquidity_unbooked``),
    ``unbalanced``: ``(Summe der Reste, Zahl)`` der Bankbewegungen, deren Sätze nicht ihren Betrag ergeben (``Database._susa_unbalanced``). Die Steuer zu 81
    und 86 rechnet der Bericht wie der Vordruck aus den vollen Euro (``Figure.form_tax``) und bildet daraus Kz 83; die gebuchte Steuer und die Abstimmung mit der
    EÜR rechnen mit ``Figure.tax``. Die Vorsteuer zählt nach dem Vorsteuer-Datum der Sätze (``assign``); die Abstimmung gleicht den Unterschied zur EÜR aus, die sie mit der
    Zahlung zählt (``UstvaReport.input_shift_in``, ``input_shift_out``), und der Bericht zählt die Sätze, deren Zahlung in einem anderen Zeitraum liegt (``input_hint_*``).
    Gerechnet wird nur mit ganzen Zahlen."""
    date_from, date_to = ustva_period(year, month, kind)
    sums: dict[str, _Sum] = {}
    read_count = read_net = read_tax = 0
    input_shift_in = input_shift_out = input_hint_count = input_hint_tax = 0
    for entry in entries:
        entry = revenue_side(entry)
        assignment = assign(entry, date_from, date_to)
        read_count += 1
        if entry.amount is not None and entry.tax is not None:
            read_net += entry.amount - entry.tax
            read_tax += entry.tax
        sums.setdefault(assignment.target, _Sum()).add(assignment.account, assignment.base, assignment.tax)
        if assignment.target == KZ_66 and entry.source != SOURCE_EUER:
            input_shift_in += assignment.tax
        elif assignment.target == INPUT_OTHER_PERIOD and entry.source == SOURCE_EUER and _classify(entry)[0] == KZ_66:
            input_shift_out -= assignment.tax
        if (entry.source != SOURCE_STANDALONE and assignment.target != INPUT_OTHER_PERIOD and is_input_tax_entry(entry)
                and entry.input_origin != ORIGIN_SET and not in_period(entry.payment_date, date_from, date_to)):
            input_hint_count += 1
            input_hint_tax -= entry.tax

    def figure(key: str, kz: str, label: str, whole: bool) -> Figure:
        found = sums.get(key, _Sum())
        base_whole = whole_euros(found.base) if whole else 0
        form_tax = tax_on_whole_euros(base_whole, FORM_RATES[key]) if whole else found.tax
        return Figure(key, kz, label, found.base, base_whole, found.tax, form_tax, found.lines(names))

    figure_81 = figure(KZ_81, '81', LABEL_81, True)
    figure_86 = figure(KZ_86, '86', LABEL_86, True)
    input_tax = figure(KZ_66, '66', LABEL_66, False)
    groups = tuple(UnassignedGroup(key, label, sums[key].count, sums[key].base, sums[key].tax, sums[key].lines(names))
                   for key, label in UNASSIGNED_REASONS.items() if key in sums)
    neutral = sums.get(NEUTRAL, _Sum())
    vat_total = figure_81.tax + figure_86.tax
    form_vat_total = figure_81.form_tax + figure_86.form_tax
    recon_page = vat_total - input_tax.tax
    whole = all(isinstance(value, int) and not isinstance(value, bool) for value in (euer_vat_minor, euer_input_minor))
    recon_euer = euer_vat_minor + euer_input_minor if whole else None
    unbooked_amount, unbooked_count = unbooked
    unbalanced_amount, unbalanced_count = unbalanced
    return UstvaReport(
        year=year, month=month, kind=kind, date_from=date_from, date_to=date_to,
        figures=(figure_81, figure_86), vat_total=vat_total, form_vat_total=form_vat_total, rounding_difference=vat_total - form_vat_total,
        input_tax=input_tax, prepayment=form_vat_total - input_tax.tax,
        unassigned=groups, unassigned_net=sum(group.net for group in groups), unassigned_tax=sum(group.tax for group in groups),
        unbooked_count=unbooked_count, unbooked_amount=unbooked_amount, unbalanced_count=unbalanced_count, unbalanced_amount=unbalanced_amount,
        recon_page=recon_page, recon_euer=recon_euer,
        recon_difference=recon_page + input_shift_in - input_shift_out - recon_euer if whole else None,
        input_shift_in=input_shift_in, input_shift_out=input_shift_out, input_hint_count=input_hint_count, input_hint_tax=input_hint_tax,
        read_count=read_count, read_net=read_net, read_tax=read_tax,
        neutral_count=neutral.count, neutral_net=neutral.base, neutral_tax=neutral.tax,
        unreadable_count=sums[UNREADABLE].count if UNREADABLE in sums else 0,
        has_small_business=any(line.number == SMALL_BUSINESS_ACCOUNT for group in groups if group.key == 'zero_rate' for line in group.accounts))


def input_elsewhere(report: UstvaReport) -> tuple[int, int]:
    """Zahl und Vorsteuer (positiv: eine Ausgabe, wie ``UstvaReport.input_hint_tax``) der Sätze, die im Zeitraum des Berichts unter ``input_other_period`` stehen – ``(0, 0)``, wenn es keine gibt.
    Ihre Vorsteuer zählt nach dem Vorsteuer-Datum in einem anderen Zeitraum: der Hinweis ``USTVA_INPUT_ELSEWHERE_TEXT`` auf der Seite und im PDF."""
    group = next((item for item in report.unassigned if item.key == INPUT_OTHER_PERIOD), None)
    return (group.count, -group.tax) if group else (0, 0)


# ── Die Seite für das Vorsteuer-Datum ─────────────────────────────────────────

#: So viele Sätze nennt der Abschnitt „Gesetztes Datum, das derzeit nicht wirkt“ höchstens; der Rest steht als Zahl da (``InputTaxReview.set_more``)
SET_ROWS_MAX = 200
#: Warum ein gesetztes Vorsteuer-Datum derzeit nichts bewirkt (``SetDateRow.reason``) – die Voranmeldung liest den Satz in keinem Zeitraum als Vorsteuer: Die Zeile gehört zu keinem Buchungssatz
#: (``IDLE_NOT_AN_ENTRY``: eine Bankbewegung – die App legt so ein Datum nicht an, es lässt sich nur über die SQL-Konsole entfernen), der Satz trägt keine Vorsteuer (``IDLE_NOT_INPUT_TAX``: ohne Steuer,
#: kein Aufwands- oder Anlagekonto, Umbuchung, Spiegel, Betrag nicht lesbar), ist ``resolved`` (``IDLE_RESOLVED``), hängt an einer Bankbewegung ohne eigenes Zahlungskonto
#: (``IDLE_PARENT_WITHOUT_ACCOUNT``) oder steht eigenständig ohne Bankbewegung und ohne Kasse da (``IDLE_STANDALONE``)
IDLE_NOT_AN_ENTRY, IDLE_NOT_INPUT_TAX, IDLE_RESOLVED, IDLE_PARENT_WITHOUT_ACCOUNT, IDLE_STANDALONE = ('not_an_entry', 'not_input_tax', 'resolved', 'parent_without_account', 'standalone')


def input_tax_slot(day, kind: str) -> tuple[int, int] | None:
    """Der Anmeldezeitraum der Art ``kind``, in den der Tag ``day`` fällt, als ``(Jahr, Monat)`` – bei einem Quartal mit dem letzten Monat des Quartals, wie ``ustva_period`` ihn nimmt –
    oder ``None``, wenn ``day`` kein Kalendertag ist (``_iso_day``)."""
    parsed = _iso_day(day)
    if parsed is None:
        return None
    return parsed.year, (quarter_end_month(parsed.month) if kind == KIND_QUARTER else parsed.month)


def input_tax_entries(entries) -> list[UstvaEntry]:
    """Die Sätze, die die Seite für das Vorsteuer-Datum kennt: jeder Satz mit Vorsteuer (``is_input_tax_entry``), den die Voranmeldung in diesem Zeitraum zählt oder unter ``input_other_period``
    nennt. Nicht der eigenständige Satz ohne Kasse (``SOURCE_STANDALONE``): Er ist immer ``no_bank``, sein Vorsteuer-Datum bliebe ohne Wirkung."""
    return [entry for entry in entries if entry.source != SOURCE_STANDALONE and is_input_tax_entry(entry)]


def needs_review(entry: UstvaEntry, kind: str) -> bool:
    """Gehört der Satz in die Standardansicht der Seite? Ja, wenn sein Vorsteuer-Datum gesetzt ist, ein vorhandenes Belegdatum nicht galt (``UstvaEntry.document_refused``) oder die Zahlung in einem
    anderen Anmeldezeitraum der Art ``kind`` liegt als das Vorsteuer-Datum – auch dann, wenn eines von beiden kein Kalendertag ist: Was sich nicht vergleichen lässt, steht da."""
    paid, counted = input_tax_slot(entry.payment_date, kind), input_tax_slot(entry.input_date, kind)
    return entry.input_origin == ORIGIN_SET or entry.document_refused is not None or paid is None or counted is None or paid != counted


@dataclass(frozen=True)
class InputTaxRow:
    """Ein Satz mit Vorsteuer auf der Seite für das Vorsteuer-Datum. ``payment_date``: die Zahlung (Datum der Bankbewegung, sonst des Satzes), ``entry_date``: das Datum des Satzes, ``account`` und
    ``account_name``: das Zweckkonto, ``amount`` und ``tax``: Minor Units wie gebucht (eine Ausgabe ist negativ), ``document_dates``: die Daten der betrachteten Belege (``None``: ein Beleg ohne lesbares Datum), ``set_date``: das gesetzte Datum
    (``None`` = keines), ``input_date`` und ``origin``: das maßgebliche Vorsteuer-Datum und seine Herkunft (``input_tax_date``), ``refused``: warum ein vorhandenes Belegdatum nicht galt, ``counts_in``: der
    Anmeldezeitraum der Art des Berichts, in dem der Satz nach seinem Vorsteuer-Datum zählt (``period_label``; ``None``, wenn das Datum kein Kalendertag ist und der Satz in diesem Zeitraum nicht zählt),
    ``target``: wohin ``assign`` den Satz in diesem Zeitraum stellt (Kennzahl 66, ein Grund der Vorsteuer oder ``INPUT_OTHER_PERIOD``), ``text`` und ``document_number``: Buchungstext und Beleg-Nr. des Satzes."""
    booking_id: int
    payment_date: str | None
    entry_date: str | None
    account: int | None
    account_name: str
    amount: int
    tax: int
    document_dates: tuple[str | None, ...]
    set_date: str | None
    input_date: str | None
    origin: str | None
    refused: str | None
    counts_in: str | None
    target: str
    text: str
    document_number: str


@dataclass(frozen=True)
class SetDateRow:
    """Ein Satz, dem ein Vorsteuer-Datum gesetzt ist, das derzeit nichts bewirkt: Die Voranmeldung liest den Satz in keinem Zeitraum nach diesem Datum als Vorsteuer (``idle_reason``). ``reason``: warum
    (``IDLE_NOT_INPUT_TAX``, ``IDLE_RESOLVED``, ``IDLE_PARENT_WITHOUT_ACCOUNT``, ``IDLE_STANDALONE``); ``entry_date``, ``account`` (das Konto des Satzes wie in ``_purpose``), ``account_name``,
    ``amount`` (Minor Units wie gebucht; ``None`` = nicht lesbar), ``text`` und ``document_number`` nennen den Satz."""
    booking_id: int
    set_date: str
    entry_date: str | None
    account: int | None
    account_name: str
    amount: int | None
    text: str
    document_number: str
    reason: str


@dataclass(frozen=True)
class InputTaxReview:
    """Die Seite für das Vorsteuer-Datum zu einem Monat oder Quartal. ``rows``: die Sätze mit Vorsteuer, die der Zeitraum liest und die die Ansicht zeigt (``all_rows`` falsch: die Standardansicht, ``needs_review``;
    wahr: alle), nach dem Tag der Zahlung; ``total``: die Zahl aller Sätze mit Vorsteuer, die der Zeitraum liest. ``set_rows``: Sätze mit gesetztem Datum, das derzeit nichts bewirkt – über alle Zeiträume,
    höchstens ``SET_ROWS_MAX`` –, ``set_more``: wie viele darüber hinaus fehlen."""
    year: int
    month: int
    kind: str
    date_from: str
    date_to: str
    all_rows: bool
    rows: tuple[InputTaxRow, ...]
    total: int
    set_rows: tuple[SetDateRow, ...]
    set_more: int


def idle_reason(entry: UstvaEntry, resolved: bool = False, parent_without_account: bool = False, not_an_entry: bool = False) -> str | None:
    """Warum ein gesetztes Vorsteuer-Datum an diesem Satz derzeit nichts bewirkt – ``None``, wenn es wirkt: Die Voranmeldung zählt einen Satz nach seinem Vorsteuer-Datum, wenn er Vorsteuer trägt
    (``is_input_tax_entry``), nicht ``resolved`` ist und eine Bankbewegung auf einem eigenen Konto über sich hat oder eigenständig auf einer Kasse steht (``Database._ustva_read``). Die Gründe, in dieser
    Reihenfolge: ``IDLE_NOT_AN_ENTRY`` (``not_an_entry``: die Zeile gehört zu einer Bankbewegung), ``IDLE_NOT_INPUT_TAX``, ``IDLE_RESOLVED`` (``resolved``), ``IDLE_PARENT_WITHOUT_ACCOUNT``
    (``parent_without_account``: der Satz hängt an einer Bankbewegung, die zu keinem eigenen Konto gehört), ``IDLE_STANDALONE`` (``entry.source`` ist ``SOURCE_STANDALONE``: eigenständig, ohne Kasse –
    ein Satz, den die Voranmeldung immer als ``no_bank`` nennt)."""
    if not_an_entry:
        return IDLE_NOT_AN_ENTRY
    if not is_input_tax_entry(entry):
        return IDLE_NOT_INPUT_TAX
    if resolved:
        return IDLE_RESOLVED
    if parent_without_account:
        return IDLE_PARENT_WITHOUT_ACCOUNT
    if entry.source == SOURCE_STANDALONE:
        return IDLE_STANDALONE
    return None


def set_date_row(entry: UstvaEntry, names: dict, text: str = '', document_number: str = '', resolved: bool = False, parent_without_account: bool = False,
                 not_an_entry: bool = False) -> SetDateRow | None:
    """Die Zeile für einen Satz, dem ein Vorsteuer-Datum gesetzt ist (``entry.set_date``) – ``None``, wenn es wirkt (``idle_reason``): Dann steht der Satz in der Zeile seines Zeitraums.
    ``names``: Name je Kontonummer; ``resolved``, ``parent_without_account`` und ``not_an_entry`` wie bei ``idle_reason``."""
    reason = idle_reason(entry, resolved, parent_without_account, not_an_entry)
    if reason is None:
        return None
    account = _purpose(entry)
    return SetDateRow(entry.booking_id, entry.set_date, entry.entry_date, account, names.get(account, '') if account is not None else '', entry.amount, text, document_number, reason)


def select_review_entries(entries, kind: str, all_rows: bool) -> tuple[list[UstvaEntry], int]:
    """Aus den Sätzen einer Voranmeldung (``Database._ustva_read``) die, die die Seite zeigt, und die Zahl aller Sätze mit Vorsteuer: ``(gezeigt, Zahl)`` – ohne ``all_rows`` die Sätze nach ``needs_review``."""
    candidates = input_tax_entries(entries)
    return [entry for entry in candidates if all_rows or needs_review(entry, kind)], len(candidates)


def input_tax_row(entry: UstvaEntry, year: int, month: int, kind: str, names: dict, text: str = '', document_number: str = '') -> InputTaxRow:
    """Der Satz ``entry`` als Zeile der Seite für den Zeitraum von ``ustva_period(year, month, kind)``; ``names``: Name je Kontonummer. Der Zeitraum, in dem der Satz zählt, ist der seines Vorsteuer-Datums; ein
    Datum, das kein Kalendertag ist, liegt in keinem – es sei denn, ``assign`` zählt den Satz hier (der Vergleich mit dem Zeitraum läuft als Text): Dann ist es dieser Zeitraum."""
    date_from, date_to = ustva_period(year, month, kind)
    target = assign(entry, date_from, date_to).target
    slot = input_tax_slot(entry.input_date, kind)
    if slot is not None:
        counts_in = period_label(slot[0], slot[1], kind)
    else:
        counts_in = None if target == INPUT_OTHER_PERIOD else period_label(year, month, kind)
    purpose = _purpose(entry)
    return InputTaxRow(entry.booking_id, entry.payment_date, entry.entry_date, purpose, names.get(purpose, '') if purpose is not None else '', entry.amount, entry.tax, entry.document_dates,
                       entry.set_date, entry.input_date, entry.input_origin, entry.document_refused, counts_in, target, text, document_number)


def build_input_tax_review(year: int, month: int, kind: str, all_rows: bool, shown, total: int, names: dict, texts: dict, set_rows) -> InputTaxReview:
    """Die Seite zu einem Monat oder Quartal (``ValueError`` wie ``ustva_period``). ``shown`` und ``total``: ``select_review_entries``; ``texts``: ``{Buchungs-ID: (Buchungstext, Beleg-Nr.)}`` der gezeigten
    Sätze; ``set_rows``: alle ``SetDateRow`` – davon bleiben die ersten ``SET_ROWS_MAX`` (nach dem Datum des Satzes, dann der ID), der Rest zählt in ``set_more``."""
    date_from, date_to = ustva_period(year, month, kind)
    rows = sorted((input_tax_row(entry, year, month, kind, names, *texts.get(entry.booking_id, ('', ''))) for entry in shown), key=lambda row: (row.payment_date or '', row.booking_id))
    ordered = sorted(set_rows, key=lambda row: (row.entry_date or '', row.booking_id))
    return InputTaxReview(year, month, kind, date_from, date_to, all_rows, tuple(rows), total, tuple(ordered[:SET_ROWS_MAX]), max(0, len(ordered) - SET_ROWS_MAX))
