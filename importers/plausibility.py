# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Plausibilitätsprüfung importierter Kontoauszüge.

PDF-Textextraktion ist keine exakte Wissenschaft: Kopf- und Fußzeilen rutschen
regelmäßig in Empfänger oder Verwendungszweck, Beträge verschwinden, Datumsteile
werden falsch zusammengesetzt. Solche Zeilen landen sonst unbemerkt als
Buchungen in den Büchern.

Die Prüfung läuft zentral für alle Importmodule (siehe
``importers.parse_statement``) und macht Auffälligkeiten sichtbar, ohne den
Import zu blockieren – die Entscheidung trifft der Nutzer in der Vorschau.

Befund-Schlüssel (stabil, die Oberfläche zeigt sie an):

============  ===============================================================
``amount``    Betrag fehlt
``date``      Datum fehlt oder ist unlesbar
``daterange`` Datum liegt weit neben dem Belegdatum (Jahresdreher): mehr als
              400 Tage davor oder mehr als 31 Tage danach
``empty``     weder Empfänger noch Verwendungszweck
``boiler``    Inhalt sieht nach Kopf-/Fußzeile des PDFs aus
``huge``      Betrag unrealistisch groß
============  ===============================================================

Befunde am ganzen Beleg (``BankStatement.warnings``), die diese Prüfung setzt:

===================  ==========================================================
``no_transactions``  keine Umsätze (nicht bei ``foreign_currency``: Dort fehlen
                     sie mit Absicht)
``no_iban``          keine IBAN erkannt
``balance``          Anfangssaldo + Umsätze ≠ Schlusssaldo (``check_balance``)
``no_balance``       Saldo oder ein Betrag fehlt, die Prüfung war nicht möglich
===================  ==========================================================

Die Importmodule setzen daneben eigene Befunde (CAMT: ``split_mismatch``,
``skipped_status``, ``bad_entry``, ``foreign_currency``; Volksbank-PDF:
``parse_error``, ``unparsed``, ``no_year``; DKB-PDF: ``parse_error``,
``no_year``).
"""
import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from money import to_minor

#: Beträge oberhalb dieser Grenze sind fast immer ein Parse-Fehler
#: (verrutschtes Tausender-Trennzeichen, zusammengeklebte Spalten).
IMPLAUSIBLE_AMOUNT = 1_000_000.0

#: Wie weit ein Buchungsdatum vor dem Belegdatum liegen darf (Tage).
#: Kontoauszüge decken Wochen ab; ein Jahresdreher fällt so auf.
MAX_DATE_DISTANCE_DAYS = 400

#: Wie weit ein Buchungsdatum nach dem Belegdatum liegen darf (Tage): Ein Auszug nennt nichts, was erst
#: nach seiner Erstellung gebucht wird – ein Datum danach ist fast immer ein Jahresdreher (Dezember im Folgejahr).
MAX_DAYS_AFTER_DOCUMENT = 31

_CENT = Decimal('0.01')

# Kopf-/Fußzeilen-Muster. Absichtlich auf das GANZE Feld verankert: "IBAN"
# oder "Auszug" kommen auch in echten Verwendungszwecken vor – als komplettes
# Feld ist es dagegen Layout-Müll.
_BOILERPLATE = [
    re.compile(p, re.IGNORECASE) for p in (
        r'^seite\s+\d+\s*(von|/)\s*\d+$',
        r'^blatt\s*\d*$',
        r'^kontoauszug(\s+nr\.?.*)?$',
        r'^auszug\s*(nr\.?)?\s*\d*(/\d+)?$',
        r'^(alter|neuer|neuer\s+)?kontostand.*$',
        # Umlaute gehen bei der PDF-Extraktion gern verloren – beide Schreibungen
        r'^(übertrag|uebertrag)\b.*$',
        r'^bitte\s+beachten\s+sie\b.*$',
        r'^(blz|bankleitzahl|bic|iban)\s*:?\s*[A-Z0-9\s]*$',
        r'^(tel|telefon|fax|e-?mail|www)\b.*$',
        r'^\d{3,4}$',                       # nackte Formularnummern
        r'^K\d{5,}$',                       # VBR-Fußzeilenschlüssel
        r'^[-–—_=.\s]+$',                   # reine Trennlinien
    )
]


def _looks_like_boilerplate(value: str) -> bool:
    """Ist dieses Feld vollständig Layout-Text statt Buchungsinhalt?"""
    text = ' '.join((value or '').split())
    if not text:
        return False
    return any(p.match(text) for p in _BOILERPLATE)


def _parse_iso(value):
    try:
        return datetime.strptime(str(value)[:10], '%Y-%m-%d')
    except (TypeError, ValueError):
        return None


def check_transaction(transaction, document_date=None):
    """Befunde einer einzelnen Bewegung sammeln.

    :param transaction: :class:`~importers.base.StatementTransaction`
    :param document_date: Belegdatum als ``datetime`` (Bezug für ``daterange``)
    :returns: Liste der Befund-Schlüssel (leer = unauffällig)
    """
    found = []
    amount = transaction.amount
    # Nur ein fehlender Betrag ist ein Befund: Eine Bank bucht auch Zeilen über 0,00 € (etwa eine Quartalsabrechnung ohne
    # Zinsen) – so eine Zeile ist ein gewöhnlicher Umsatz.
    if amount is None:
        found.append('amount')
    elif abs(float(amount)) > IMPLAUSIBLE_AMOUNT:
        found.append('huge')

    booked = _parse_iso(transaction.date)
    if booked is None:
        found.append('date')
    elif document_date is not None:
        try:
            days_after = (booked - document_date).days      # negativ = vor dem Belegdatum
        except TypeError:
            days_after = 0
        if days_after > MAX_DAYS_AFTER_DOCUMENT or -days_after > MAX_DATE_DISTANCE_DAYS:
            found.append('daterange')

    recipient, reference = transaction.recipient, transaction.reference
    if not recipient and not reference:
        found.append('empty')
    elif (_looks_like_boilerplate(recipient)
            and (not reference or _looks_like_boilerplate(reference))):
        # Nur wenn NICHTS an der Zeile nach Inhalt aussieht – ein Beleg mit
        # sinnvollem Verwendungszweck und krudem Empfänger ist brauchbar.
        found.append('boiler')
    return found


def check_statement(statement):
    """Ganzen Beleg prüfen und die Befunde an den Bewegungen vermerken.

    Verändert ``statement`` (setzt ``warnings`` je Bewegung und am Beleg) und
    liefert ihn zurück, damit sich die Prüfung in eine Kette einhängen lässt.
    """
    doc_date = statement.document_date
    if doc_date is not None and not isinstance(doc_date, datetime):
        doc_date = _parse_iso(doc_date)

    for transaction in statement.transactions:
        transaction.warnings = check_transaction(transaction, doc_date)

    if not statement.transactions and 'foreign_currency' not in statement.warnings:
        statement.warnings.append('no_transactions')
    if not statement.iban:
        statement.warnings.append('no_iban')
    return statement


def _cents(value) -> int:
    """Betrag auf den Cent gerundet (kaufmännisch) in Minor Units; ein float geht über seine Textform."""
    return to_minor(Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP))


def check_balance(statement, opening, closing):
    """Anfangssaldo + Umsätze = Schlusssaldo? Der Befund steht am Beleg (höchstens einmal) – er blockiert nichts.

    :param opening: Anfangssaldo als ``Decimal`` (oder ``None``: nicht gefunden)
    :param closing: Schlusssaldo als ``Decimal`` (oder ``None``)
    :returns: ``statement``, um die Prüfung in eine Kette einzuhängen

    ``balance`` = die Summe stimmt nicht; ``no_balance`` = ein Saldo fehlt oder ein Betrag einer Bewegung fehlt
    bzw. ist keine Zahl – dann lässt sich nichts vergleichen. Gerechnet wird in ganzen Cent, nie mit float.
    """
    found = None
    if opening is None or closing is None or any(t.amount is None for t in statement.transactions):
        found = 'no_balance'
    else:
        try:
            moved = sum(_cents(t.amount) for t in statement.transactions)
            if _cents(opening) + moved != _cents(closing):
                found = 'balance'
        except (ArithmeticError, TypeError, ValueError):
            found = 'no_balance'
    if found and found not in statement.warnings:
        statement.warnings.append(found)
    return statement
