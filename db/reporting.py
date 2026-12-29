# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: reporting."""
import datetime
import sqlite3
import os
import json
import math
from collections import Counter
from decimal import Decimal
from typing import NamedTuple
from money import to_minor, from_minor
from . import datev_keys
from .matching import (
    FORM_MIRROR_COA, FORM_MIRROR_COUNTER, FORM_PURPOSE_FIRST, FORM_TRANSFER, MIRROR_FORMS,
    is_asset_transfer, read_entry_form, ASSET_ACCOUNT_RANGE, PL_ACCOUNT_RANGE,
    REVENUE_ACCOUNT_RANGE, bank_effect, is_mirror_row, settled_transit_coa_ids, _ID_CHUNK,
)

# SKR04-Kontenklasse 4 = Betriebliche Erträge (Erlöse). Einzige Quelle für die
# Einnahmen-Klassifizierung in EÜR/Dashboard – die frühere Aufzählung
# (4400/4640/4845) übersah z. B. 4185 (§19), 4300 (7%) und 4736 (Skonti).
INCOME_ACCOUNT_RANGE = REVENUE_ACCOUNT_RANGE

# Bestandskonten des Offene-Posten-Verfahrens: die Forderung aus einer
# versendeten Rechnung (10000) und die Wartekonten, auf denen der Erlös bis zur
# Zahlung parkt. Die EÜR ist eine Ist-Rechnung – erst die Umbuchung vom
# Wartekonto auf das Erlöskonto (bei Zahlung) ist der Einnahmezeitpunkt.
# Stünden diese Konten mit in der Auswertung, höbe 4405 -netto den Erlös auf
# 4400 +netto wieder auf (beide liegen in der Erlösklasse 4000-4999) und die
# Forderung erschiene als Ausgabe.
NEUTRAL_ACCOUNT_NUMBERS = (10000, 4340, 4345, 4405)

# Die virtuelle Zeile der EÜR für Vorsteuer, die auf keinem Vorsteuerkonto steht: Die Zeilen 1401 und 1406 kennen nur die Sätze 5, 7, 16 und 19 Prozent; ein anderer
# Satz (etwa 5,5 Prozent) hat sein Konto in den Stammdaten (``TaxRates.InputTaxCoaId``) oder keines, ebenso ein Steuerbetrag ohne Satz. Die Vorsteuer ist gezahlt und
# gehört in die EÜR; auf diese Zeile kommt, was sonst fehlte. Jede Zeile braucht eine ganze Zahl (``euer_section``, ``bwa.group_of`` und die Liquiditätsrechnung lesen nur
# solche): 1409 liegt in der Gruppe „Gezahlte Vorsteuer“ (1400–1439) und in keinem Standard-Kontenrahmen – keine Nummer, die die App bucht, sondern der Platz der Zeile,
# nach dem Muster der virtuellen 3806. Führt ein Bestand ein echtes Konto 1409 mit Saldo, stehen zwei Zeilen (wie bei der echten und der virtuellen 3806).
EUER_INPUT_TAX_UNASSIGNED = 1409
EUER_INPUT_TAX_UNASSIGNED_NAME = 'Vorsteuer ohne Steuerkonto'

# Verrechnungskonto (Geldtransit): WISO bucht darüber aufgeteilte Zahlungen und
# Anlagen-Umbuchungen. Ein eigenständiger Satz „Aufwand an Verrechnung“ gilt in der EÜR
# mit seinem Datum als abgeflossen; die spätere Übertragung „Verrechnung an Bank“ ist
# ein reiner Geldkonten-Spiegel und zählt nicht noch einmal.
CLEARING_ACCOUNT_NUMBER = 1460


def is_income_account(account_number) -> bool:
    """True für Erlös-/Ertragskonten (SKR04-Klasse 4)."""
    try:
        nr = int(account_number)
    except (TypeError, ValueError):
        return False
    if nr in NEUTRAL_ACCOUNT_NUMBERS:
        return False
    return INCOME_ACCOUNT_RANGE[0] <= nr <= INCOME_ACCOUNT_RANGE[1]


# „Sonstige Ausgaben“ der EÜR-Seite: Die Konten werden angezeigt, zählen aber nicht im Ergebnis (die Tilgung eines Bankdarlehens).
OTHER_EXPENSE_ACCOUNTS = frozenset({3160})

# Der Lohnblock des SKR04: Verbindlichkeiten aus Lohn und Gehalt, aus Einbehaltungen, aus Lohn- und Kirchensteuer, im Rahmen der sozialen
# Sicherheit und aus Vermögensbildung, dazu die Lohn- und Gehaltsverrechnung (3726 Bauabzug, 3760–3769 und 3786–3789 gehören nicht dazu).
# Wer den Lohn über diese Konten zahlt, hat im Bestand oft nur die Zahlung. Die Zahlung ist der Abfluss: Sie zählt als Betriebsausgabe und steht in
# der betriebswirtschaftlichen Auswertung unter „Personal“, eine Erstattung mindert sie. Die Einbuchung des Aufwands („Personalkonto an 3720“)
# zählt nicht doppelt: Eigenständig und ohne Kasse liest die EÜR sie nicht (kein Geldfluss); wo sie sie liest (unter einer Bankbewegung, auf einer
# Kasse), bucht die Umbuchung beide Seiten gegeneinander, beide unter „Personal“ – netto 0. Ein Konto des Blocks, das zugleich eigenes Geldkonto
# ist, bleibt wie jedes Geldkonto außerhalb (``euer_section``). EINE Stelle für ``bwa.group_of`` und die Liquiditätsrechnung.
PAYROLL_ACCOUNT_RANGES = ((3720, 3725), (3727, 3759), (3770, 3785), (3790, 3796))


def is_payroll_account(account_number) -> bool:
    """True für ein Konto des Lohnblocks (``PAYROLL_ACCOUNT_RANGES``). Nur eine ganze Zahl (kein ``bool``) hat einen Bereich."""
    if isinstance(account_number, bool) or not isinstance(account_number, int):
        return False
    return any(low <= account_number <= high for low, high in PAYROLL_ACCOUNT_RANGES)


def bank_skr_numbers(accounts) -> set:
    """Die SKR-Nummern der eigenen Bank- und Kassenkonten (Zeilen von ``fetch_accounts``, Index 7). Als Zweckkonto
    zeigt die EÜR sie nie: Sie sind Geldkonten, kein Ertrag und kein Aufwand."""
    return {account[7] for account in accounts if account[7]}


def euer_section(account_number, bank_numbers) -> str | None:
    """Wo eine Zeile von ``get_euer_data`` in der EÜR steht – EINE Regel für die Seite des Dashboards und die
    betriebswirtschaftliche Auswertung (``db.bwa``):

    * ``'other'``   – „Sonstige Ausgaben“ (``OTHER_EXPENSE_ACCOUNTS``): angezeigt, aber nicht im Ergebnis
    * ``'income'``  – Betriebseinnahme: ein Erlöskonto (``is_income_account``) und die virtuelle Zeile 3806, auf der
      ``get_euer_data`` die Umsatzsteuer aus Einnahmen ausweist
    * ``'expense'`` – Betriebsausgabe: jedes andere Konto ab 1000 – auch die Konten des Lohnblocks (``PAYROLL_ACCOUNT_RANGES``): Die Zahlung von
      Lohn, Lohnsteuer und Beiträgen ist der Abfluss
    * ``None``      – steht nicht in der EÜR: die Bestandskonten des Offene-Posten-Verfahrens
      (``NEUTRAL_ACCOUNT_NUMBERS``, auch als zweite Sicherung – ``get_euer_data`` liefert sie ohnehin nie, ein neues
      Wartekonto soll aber nicht durchrutschen), die Geldkonten (``bank_numbers``), Privatkonten (2100–2199) und alles
      unter 1000 (Anlagekonten)

    Die Konten von ``OTHER_EXPENSE_ACCOUNTS`` stehen ohne weitere Prüfung unter „Sonstige Ausgaben“, wie bisher auf der Seite."""
    if account_number in OTHER_EXPENSE_ACCOUNTS:
        return 'other'
    excluded = account_number in NEUTRAL_ACCOUNT_NUMBERS or account_number in bank_numbers
    if is_income_account(account_number) or account_number == 3806:
        return None if excluded else 'income'
    if excluded or 2100 <= account_number < 2200 or account_number < 1000:
        return None
    return 'expense'


def _cash_amount_sql(cash_coa_ids, alias='b'):
    """SQL-Ausdruck (und Parameter) für den Betrag einer Zeile aus Sicht der Kasse.

    Ein Spiegel, den ein Import schreibt (``mirror_coa``: positiv = Konto im Soll), trägt den
    Betrag auf der Seite „Konto“. Steht die Kasse dort im Gegenkonto, hat sie das Gegenteil
    bewegt: Abhebung „1600 an 1800“ bringt der Kasse +100, die Bareinzahlung „1800 an 1600“
    −100. Für ``mirror_counter`` (Betrag auf dem Gegenkonto, wie die Buchungsmaske ihn
    schreibt) gilt dasselbe spiegelbildlich. Jede andere Zeile – auch ``mirror_legacy`` und
    Zeilen ohne Form – zählt mit ihrem Betrag, wie bisher; ebenso ein Spiegel, in dem die Kasse
    auf keiner Seite steht."""
    if not cash_coa_ids:
        return f'{alias}.Amount', []
    marks = ','.join('?' * len(cash_coa_ids))
    sql = (f"(CASE "
           f"WHEN {alias}.BookingType = 'entry' AND {alias}.EntryForm = ? "
           f"AND COALESCE({alias}.COA_ID, -1) NOT IN ({marks}) "
           f"AND COALESCE({alias}.CounterCOA_ID, -1) IN ({marks}) THEN -{alias}.Amount "
           f"WHEN {alias}.BookingType = 'entry' AND {alias}.EntryForm = ? "
           f"AND COALESCE({alias}.CounterCOA_ID, -1) NOT IN ({marks}) "
           f"AND COALESCE({alias}.COA_ID, -1) IN ({marks}) THEN -{alias}.Amount "
           f"ELSE {alias}.Amount END)")
    cash = list(cash_coa_ids)
    return sql, [FORM_MIRROR_COA, *cash, *cash, FORM_MIRROR_COUNTER, *cash, *cash]


#: Die größte Zahl Minor Units, die die Summen- und Saldenliste als Betrag eines Satzes liest (10^15 = 100 Milliarden Euro): ein größerer
#: Wert – und jeder, der keine ganze Zahl ist – steht nur im Hinweis (``Database.get_susa``)
_SUSA_MAX_MINOR = 10 ** 15
#: Ein Datum, das die Summen- und Saldenliste liest: ein Kalendertag als Text ``JJJJ-MM-TT``. SQLite rückt ein unmögliches Datum auf einen echten
#: Tag (``date('2026-02-30')`` ist ``'2026-03-02'``), kennt ``date('Dezember')`` nicht und liest eine Zahl nicht als Text – in jedem dieser Fälle
#: ist das Ergebnis ungleich dem gespeicherten Wert. Das Muster davor hält die Form fest, gleich welche SQLite-Version rechnet (ein Jahr mit
#: Vorzeichen gibt ``date()`` je nach Version als sich selbst zurück), und das Jahr 0000 kennt der Kalender nicht (geprüft an den ersten vier Zeichen: Die Spalte hat numerische Affinität, ein Vergleich mit ``'0001'`` vergliche mit der Zahl 1). ``{a}`` ist der Tabellenalias
#: mit Punkt (``'e.'``) oder leer, wie bei ``LEDGER_ROWS_WHERE``.
_SUSA_DATE_OK = ("(typeof({a}DateBooking) = 'text' AND {a}DateBooking GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' "
                 "AND substr({a}DateBooking, 1, 4) <> '0000' AND {a}DateBooking IS date({a}DateBooking))")


def _sum_groups_in_sql(cursor, keys, values, tail, params):
    """``SELECT <keys>, COUNT(*), SUM(<values>) <tail> GROUP BY <keys>``: je Gruppe ``(*Schlüssel, Zahl, *Summen)``, ohne Schlüssel genau eine Zeile.
    ``keys`` und ``values`` sind SQL-Ausdrücke, ``tail`` das ``FROM … WHERE …``; jeder Wert steht in ``params`` (Reihenfolge der ``?``: erst die in
    ``keys`` und ``values``, dann die in ``tail``)."""
    select = ''.join(f'{key}, ' for key in keys)
    sums = ', '.join(f'COALESCE(SUM({value}), 0)' for value in values)
    group = f" GROUP BY {', '.join(str(index) for index in range(1, len(keys) + 1))}" if keys else ''
    return cursor.execute(f'SELECT {select}COUNT(*), {sums} {tail}{group}', params).fetchall()


def _sum_groups_in_python(cursor, keys, values, tail, params):
    """Dieselben Gruppen und Summen wie ``_sum_groups_in_sql``, aber die Zeilen kommen einzeln und Python summiert mit ganzen Zahlen ohne Grenze."""
    select = ''.join(f'{key}, ' for key in keys)
    found: dict = {}
    for row in cursor.execute(f"SELECT {select}{', '.join(values)} {tail}", params):
        sums = found.setdefault(row[:len(keys)], [0] * (len(values) + 1))
        sums[0] += 1
        for index, value in enumerate(row[len(keys):], start=1):
            sums[index] += value or 0
    if not keys and not found:
        found[()] = [0] * (len(values) + 1)
    return [(*key, *sums) for key, sums in found.items()]


def _sum_groups(cursor, keys, values, tail, params):
    """Eine Abfrage mit Summen, die auch bei einem Bestand ohne Obergrenze gelingt: SQLite summiert in 64 Bit und wirft ab 2^63 ``integer
    overflow`` (Beträge bis 10^15 Minor Units, rund 9000 Sätze genügen); dann liest ``_sum_groups_in_python`` dieselben Zeilen und Python
    summiert. Beide Wege liefern dasselbe. Jeder andere ``sqlite3.OperationalError`` wird weitergereicht."""
    try:
        return _sum_groups_in_sql(cursor, keys, values, tail, params)
    except sqlite3.OperationalError as error:
        if 'integer overflow' not in str(error):
            raise
    return _sum_groups_in_python(cursor, keys, values, tail, params)


class YearlyMovements(NamedTuple):
    """Das Ergebnis von ``ReportingMixin._yearly_movements``: Soll minus Haben je Kalenderjahr auf einem Konto und die Zahl der Sätze, die
    dabei nicht sicher zu lesen sind."""
    by_year: dict
    unreadable: int
    tax_unclear: int


def _name_text(value) -> str:
    """Ein Name aus der Datenbank als Text: NULL ist leer, ein Blob wird als UTF-8 gelesen (was keines ist, als Ersatzzeichen), alles andere gilt als
    sein Text – die Spalte kann per SQL-Konsole jeden Wert tragen, und die Liste sortiert und verbindet Namen."""
    if value is None:
        return ''
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    return str(value)


_MONTH_ABBR = ['Jan', 'Feb', 'Mär', 'Apr', 'Mai', 'Jun',
               'Jul', 'Aug', 'Sep', 'Okt', 'Nov', 'Dez']


#: Ab hier zählt eine Kommazahl aus der Datenbank nicht mehr als Betrag (``_minor_or_zero``): Eine Ganzzahl-Spalte fasst
#: 64 Bit, alles darüber hat jemand an der App vorbei geschrieben – und ``from_minor`` könnte es nicht mehr darstellen.
_MAX_MINOR = 2 ** 63


def _minor_or_zero(value) -> int:
    """Ein Betrag aus der Datenbank als ganze Minor Units: eine Ganzzahl (kein ``bool``) gilt, eine endliche
    Kommazahl unter 2^63 wird abgeschnitten, alles andere – Text, NULL, NaN, eine größere Kommazahl – zählt 0. Das Dashboard rechnet nie mit einem
    Betrag, den es nicht lesen kann, und wirft deshalb nie einen Fehler (per SQL-Konsole lässt sich jeder Wert
    schreiben)."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and abs(value) < _MAX_MINOR:
        return int(value)
    return 0


def _strict_minor(value):
    """Ein Betrag aus der Datenbank als ganze Minor Units, wo er sich sicher lesen lässt: eine Ganzzahl (kein ``bool``) gilt, eine ganzzahlige endliche
    Kommazahl unter 2^63 wird zur Ganzzahl; alles andere – Text, NULL, ein Bruchteil, NaN, eine größere Zahl – ist ``None`` (nicht lesbar). Anders als
    ``_minor_or_zero`` wird nie still 0 daraus: Die Umsatzsteuer-Voranmeldung nennt so einen Satz."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer() and abs(value) < _MAX_MINOR:
        return int(value)
    return None


def _by_sign(rest):
    """Ein Rest nach seinem Vorzeichen: ``(Einnahme, Ausgabe)`` – positiv ist eine Einnahme, alles andere eine Ausgabe."""
    return (rest, 0) if rest > 0 else (0, rest)


def split_bank_movement(amount, children, parent_coa_ids, bank_coa_ids, payment_coa_ids, private_coa_ids,
                        covered=False):
    """Eine Bankbewegung ohne Rest in ``(Einnahme, privat, Ausgabe, Übertrag)`` zerlegen (Minor Units, seit 2.4.1).

    Die vier Teile ergeben immer ``amount``. ``children``: ``[(Amount, COA_ID, CounterCOA_ID, EntryForm)]`` der Sätze
    unter der Bewegung; ``parent_coa_ids``: COA-IDs des Kontos der Bewegung (leer/``None`` ohne SKR-Nummer);
    ``bank_coa_ids``, ``payment_coa_ids``, ``private_coa_ids``: eigene Bank-/Kassenkonten, alle Zahlungskonten, Konten
    2100–2199.

    Ohne Kind ist die Bewegung ganz Übertrag, wenn die Übertragsrechnung des DATEV-Exports sie deckt (``covered``,
    ``settle_transfers``), sonst nach dem Vorzeichen Einnahme oder Ausgabe. Mit Kindern zählt die Wirkung jedes Satzes
    auf das Konto der Bewegung (``bank_effect`` – wie in der Split-Summe):

    * privat: bei einer Umbuchung (``transfer``) mit 2100–2199 auf EINER Seite −Betrag (im Konto) bzw. +Betrag (im
      Gegenkonto), auf beiden Seiten 0 – auch wenn sie nicht ganz kontiert ist; bei jeder anderen Form außer den
      Spiegeln ihr Betrag (bei einer Zahlung die Richtung der Geldbewegung – auch, wenn sie über das Verrechnungskonto
      1460 läuft und auf das Konto der Bewegung selbst nicht wirkt);
    * Übertrag: nur, wenn die Bewegung mindestens einen Spiegel zwischen eigenen Konten trägt (``is_mirror_row``): der
      Betrag minus die Wirkung aller übrigen Sätze. Der Betrag des Spiegels selbst wird nie gelesen, auch nicht bei
      ``mirror_legacy`` (Lesart unbekannt);
    * der Rest geht nach seinem Vorzeichen in Einnahme oder Ausgabe."""
    total = _minor_or_zero(amount)
    if not children:
        if covered:
            return 0, 0, 0, total
        income, expense = _by_sign(total)
        return income, 0, expense, 0
    private = other = 0
    mirror = False
    for child_amount, coa, counter, stored in children:
        child_amount = _minor_or_zero(child_amount)
        if is_mirror_row(stored, coa, counter, bank_coa_ids):
            mirror = True
            continue
        form = read_entry_form(stored, coa, counter, payment_coa_ids)
        effect = bank_effect(form, child_amount, coa, counter, parent_coa_ids or set(), bank_coa_ids)
        other += effect
        coa_private, counter_private = coa in private_coa_ids, counter in private_coa_ids
        if form == FORM_TRANSFER:
            if coa_private != counter_private:
                private += -child_amount if coa_private else child_amount
        elif form not in MIRROR_FORMS and (coa_private or counter_private):
            # Der Betrag des Satzes, nicht seine Wirkung: Bei einer Zahlung trägt er die Richtung der Geldbewegung, und er
            # weicht von der Wirkung nur ab, wenn keine Seite ein eigenes Konto ist – „2100 an 1460“ unter der Bankbewegung
            # (WISO-Paar mit „1460 an Bank“, Kasse nicht auf 1460) hat die Wirkung 0 und bliebe sonst Betriebsausgabe.
            private += child_amount
    transfers = total - other if mirror else 0
    income, expense = _by_sign(total - private - transfers)
    return income, private, expense, transfers


def split_cash_entry(cash_amount, coa, counter, stored, bank_coa_ids, private_coa_ids):
    """Ein eigenständiger Satz auf einer Kasse als ``(Einnahme, privat, Ausgabe, Übertrag)`` – ganz in EINEM Teil.

    ``cash_amount`` ist der Betrag aus Sicht der Kasse (``_cash_amount_sql``). Ein Spiegel zwischen eigenen Konten
    (``is_mirror_row``, jede Spiegel-Form) ist ein Übertrag, ein Satz mit 2100–2199 auf einer Seite privat, alles andere
    zählt nach dem Vorzeichen."""
    total = _minor_or_zero(cash_amount)
    if is_mirror_row(stored, coa, counter, bank_coa_ids):
        return 0, 0, 0, total
    if coa in private_coa_ids or counter in private_coa_ids:
        return 0, total, 0, 0
    income, expense = _by_sign(total)
    return income, 0, expense, 0


def _dashboard_month_list(date_from, date_to):
    """``[(Jahr-Monat, Beschriftung)]`` je Kalendermonat von ``date_from`` bis ``date_to``, zeitlich geordnet; ``[]``,
    wenn Anfang oder Ende kein Jahr und keinen Monat nennen oder der Monat des Anfangs nicht 1–12 ist."""
    try:
        year, month = int(date_from[:4]), int(date_from[5:7])
        end = (int(date_to[:4]), int(date_to[5:7]))
    except (TypeError, ValueError):
        return []
    if not 1 <= month <= 12:
        return []
    cross_year = date_from[:4] != date_to[:4]
    months = []
    while (year, month) <= end:
        label = _MONTH_ABBR[month - 1] + (f" '{year % 100:02d}" if cross_year else '')
        months.append((f'{year:04d}-{month:02d}', label))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months


class EuerEntry(NamedTuple):
    """Ein Satz, den ``get_euer_data`` liest (``ReportingMixin._euer_entries``), wie die Datenbank ihn trägt – die Beträge ungeprüft, der Steuerbetrag
    und der Steuersatz ohne NULL (0). ``parent_date``: das Datum der Bankbewegung (nur Sektion 1), sonst ``None``. In Sektion 3 rechnet die EÜR ohne Steuer
    (``tax_amount`` und ``tax_rate`` sind 0); was gebucht ist, steht in ``booked_tax`` und ``booked_rate`` – für die Umsatzsteuer-Voranmeldung, die jede Steuer nennt."""
    amount: object
    coa_id: object
    counter_coa_id: object
    tax_amount: object
    tax_rate: object
    stored_form: object
    parent_date: object
    entry_date: object
    section: int               # 1, 2 (auch 2b) oder 3
    booked_tax: object = 0     # nur Sektion 3
    booked_rate: object = 0


class EuerCashScope(NamedTuple):
    """Welche Sätze ohne Bankbewegung die EÜR liest (Sektionen 2 und 2b von ``_euer_entries``, ``ReportingMixin._euer_cash_scope``): ``coa_ids`` – Sätze, die eines dieser Konten
    (COA-IDs) auf einer Seite berühren: die Konten der Kassen, ohne Kontofilter das Verrechnungskonto 1460; ``account_ids`` – Sätze mit einem dieser Konten (Accounts.ID) als
    ``Account_ID``: die Kassen."""
    coa_ids: set
    account_ids: list


class EuerScan(NamedTuple):
    """Was ``_euer_entries`` liest: die Sätze (``{Buchungs-ID: EuerEntry}``, die erste Sektion gewinnt) und die Kontenmengen, mit denen Form und Art eines
    Satzes gelesen werden (Zahlungskonten von jetzt, Anlage- und Erfolgskonten), dazu der Kassenumfang (``EuerCashScope``)."""
    entries: dict
    liquid_coa_ids: set
    asset_coa_ids: set
    pl_coa_ids: set
    cash: EuerCashScope


class EuerTotals(NamedTuple):
    """Das Ergebnis von ``_euer_totals``: ``totals`` (Saldo je COA-ID) und ``ust_total`` als Akkumulatoren wie bisher, ``unassigned_input_tax`` (Vorsteuer
    ohne Vorsteuerkonto, Zeile 1409), dazu ``vat_minor`` (dieselben Summanden wie ``ust_total``) und ``input_tax_minor`` (die Summe aller Steuerbeträge im
    Vorsteuer-Zweig, mit dem Vorzeichen, wie gebucht) als ganze Zahlen."""
    totals: dict
    ust_total: float
    unassigned_input_tax: object
    vat_minor: int
    input_tax_minor: int


def _ustva_entry(booking_id, entry: EuerEntry, source: str, scan: EuerScan, coa_numbers: dict, set_date=None, document_dates=()):
    """Ein gelesener Satz als ``db.ustva.UstvaEntry``: Form und Art wie in ``get_euer_data`` (``read_entry_form``, ``is_asset_transfer``; ein Satz der Sektion 3
    ist immer eine Umbuchung ohne Geldfluss – hier mit der Steuer, wie gebucht), Kontonummern statt IDs und die Beträge streng gelesen (``_strict_minor``). Ein Datum, das kein Text ist
    (per SQL-Konsole schreibbar), liegt in keinem Zeitraum: leerer Text. ``set_date`` (das gesetzte Vorsteuer-Datum, streng gelesen) und ``document_dates`` (die Daten der
    betrachteten Belege, ``db.ustva.document_dates_of``) bestimmen sein Vorsteuer-Datum (``db.ustva.input_tax_date``)."""
    from .ustva import UstvaEntry, input_tax_date
    form = read_entry_form(entry.stored_form, entry.coa_id, entry.counter_coa_id, scan.liquid_coa_ids)
    asset_transfer = entry.section == 3 or is_asset_transfer(entry.coa_id, entry.counter_coa_id, scan.liquid_coa_ids, scan.asset_coa_ids,
                                                              scan.pl_coa_ids, form=form)
    tax_amount, tax_rate = (entry.booked_tax, entry.booked_rate) if entry.section == 3 else (entry.tax_amount, entry.tax_rate)
    entry_date, parent_date = [value if value is None or isinstance(value, str) else '' for value in (entry.entry_date, entry.parent_date)]
    moment = input_tax_date(set_date, document_dates, entry_date, parent_date if parent_date is not None else entry_date)
    return UstvaEntry(booking_id, source, form, coa_numbers.get(entry.coa_id), coa_numbers.get(entry.counter_coa_id), _strict_minor(entry.amount),
                      _strict_minor(tax_amount), tax_rate, entry_date, parent_date, asset_transfer,
                      set_date, tuple(document_dates), moment.date, moment.origin, moment.refused)


class UstvaRead(NamedTuple):
    """Was ``ReportingMixin._ustva_read`` liest: ``entries`` – die Sätze der Voranmeldung als ``db.ustva.UstvaEntry`` (erst die der EÜR, dann (a), (b) und (e), siehe
    ``get_ustva``), ``names`` – der Name je Kontonummer, ``euer`` – die Summen der EÜR für die Abstimmung (``EuerTotals``, ohne die Sätze, die sie nicht summieren kann) und
    ``set_dates`` – die gesetzten Vorsteuer-Daten ``{Booking_ID: Datum}``, die ganze Tabelle, streng gelesen (``db.input_tax_dates.read_input_tax_dates``)."""
    entries: list
    names: dict
    euer: EuerTotals
    set_dates: dict


def _document_day(raw):
    """Das Datum eines Belegs, gelesen als BLOB (``_USTVA_DOCUMENT_DATE``) – ``None``, wenn die Zelle kein Text oder kein UTF-8 ist."""
    try:
        return None if raw is None else raw.decode('utf-8')
    except UnicodeDecodeError:
        return None


def _read_for_input_date(cash: EuerCashScope, coa_id, counter_coa_id, account_id, depreciation_linked, bank_child, standalone) -> bool:
    """Kann die Voranmeldung einen Satz mit Vorsteuer nach seinem Vorsteuer-Datum zählen – liest sie ihn in dem Zeitraum, in dem es liegt? Ja bei einem Kind einer Bankbewegung auf einem eigenen Konto
    (``bank_child``) und bei einem eigenständigen Satz (``standalone``: ohne Bankbewegung) auf einer Kasse (``cash``: die Konten der Kassen, ohne Kontofilter das Verrechnungskonto 1460; mit
    ``Account_ID`` einer Kasse nur, wenn keine AfA-Planzeile auf ihn verweist) – wie die EÜR (Sektionen 1, 2 und 2b von ``_euer_entries``). Jeder andere Satz bleibt außen: ein eigenständiger ohne
    Kasse (``no_bank``) und ein Kind einer Bankbewegung ohne eigenes Konto. Die EINE Stelle dieser Regel für ``_ustva_read`` (Ergänzung (e)) und ``_set_date_rows``."""
    on_cash = coa_id in cash.coa_ids or counter_coa_id in cash.coa_ids or (account_id in cash.account_ids and not depreciation_linked)
    return bool(bank_child or (standalone and on_cash))


# Die Sätze, die ``_ustva_read`` auf ein Vorsteuer-Datum hin ansieht (``cand``): Buchungssätze mit Steuer ≠ 0, die nicht ``resolved`` sind und mit ihrem Datum, dem Datum ihrer Bankbewegung,
# ihrem gesetzten Vorsteuer-Datum oder dem Datum eines ihrer Belege oder der Belege ihrer Bankbewegung (``db.ustva.DOCUMENT_RELATIONS``) im Zeitraum (``:first`` bis ``:last``)
# liegen – verglichen als Text, ein Obermengen-Filter; was als Datum gilt, entscheidet ``db.ustva.input_tax_date``.
_USTVA_ENTRY = "+e.BookingType = 'entry' AND (e.Status IS NULL OR e.Status != 'resolved') AND COALESCE(e.TaxAmount, 0) <> 0"
_USTVA_CANDIDATES = f"""
WITH cand(id) AS (
    SELECT e.ID FROM Bookings e WHERE {_USTVA_ENTRY} AND e.DateBooking BETWEEN :first AND :last
    UNION
    SELECT e.ID FROM Bookings e JOIN Bookings p ON p.ID = e.ParentBooking_ID WHERE {_USTVA_ENTRY} AND p.DateBooking BETWEEN :first AND :last
    UNION
    SELECT e.ID FROM BookingTaxDates x JOIN Bookings e ON e.ID = x.Booking_ID WHERE {_USTVA_ENTRY} AND x.InputTaxDate BETWEEN :first AND :last
    UNION
    SELECT e.ID FROM Bookings e JOIN BookingDocuments bd ON bd.Booking_ID = e.ID JOIN Documents d ON d.ID = bd.Document_ID
     WHERE {_USTVA_ENTRY} AND bd.RelationType IN (:receipt, :invoice) AND d.Date BETWEEN :first AND :last
    UNION
    SELECT e.ID FROM Bookings e JOIN BookingDocuments bd ON bd.Booking_ID = e.ParentBooking_ID JOIN Documents d ON d.ID = bd.Document_ID
     WHERE {_USTVA_ENTRY} AND bd.RelationType IN (:receipt, :invoice) AND d.Date BETWEEN :first AND :last
)"""
# Gelesen als BLOB und nur, wenn die Zelle Text ist: Ein Text, der kein UTF-8 ist, ließe sonst schon das Lesen mit einem Fehler scheitern.
_USTVA_DOCUMENT_DATE = "CASE WHEN typeof(d.Date) = 'text' THEN CAST(d.Date AS BLOB) END"
# Die Belege (``receipt`` oder ``invoice``) je Kandidat in EINER Abfrage: ``0`` – die des Satzes selbst, ``1`` – die seiner Bankbewegung
_USTVA_DOCUMENTS = _USTVA_CANDIDATES + f"""
SELECT e.ID, 0, {_USTVA_DOCUMENT_DATE} FROM cand JOIN Bookings e ON e.ID = cand.id
  JOIN BookingDocuments bd ON bd.Booking_ID = e.ID JOIN Documents d ON d.ID = bd.Document_ID WHERE bd.RelationType IN (:receipt, :invoice)
UNION ALL
SELECT e.ID, 1, {_USTVA_DOCUMENT_DATE} FROM cand JOIN Bookings e ON e.ID = cand.id
  JOIN BookingDocuments bd ON bd.Booking_ID = e.ParentBooking_ID JOIN Documents d ON d.ID = bd.Document_ID WHERE bd.RelationType IN (:receipt, :invoice)"""
# Die Kandidaten, die weder mit ihrem Datum noch mit dem ihrer Bankbewegung im Zeitraum liegen – die EÜR und die Ergänzungen (a) und (b) lesen sie hier nicht (jeder gelesene Satz liegt
# mit einem der beiden Daten im Zeitraum). Dazu, was ``_ustva_read`` zur Herkunft des Satzes braucht: Kind einer Bankbewegung auf einem eigenen Konto, ohne Bankbewegung, sein Konto,
# eine AfA-Planzeile an ihm.
_USTVA_MOVED = _USTVA_CANDIDATES + """
SELECT e.ID, e.Amount, e.COA_ID, e.CounterCOA_ID, COALESCE(e.TaxAmount, 0), COALESCE(e.TaxRate, 0), e.EntryForm, p.DateBooking, e.DateBooking,
       COALESCE(p.Account_ID IN (SELECT ID FROM Accounts), 0), e.ParentBooking_ID IS NULL, e.Account_ID,
       EXISTS (SELECT 1 FROM AssetDepreciations d WHERE d.Booking_ID = e.ID)
FROM cand JOIN Bookings e ON e.ID = cand.id LEFT JOIN Bookings p ON p.ID = e.ParentBooking_ID
WHERE NOT (e.DateBooking BETWEEN :first AND :last) AND NOT COALESCE(p.DateBooking BETWEEN :first AND :last, 0)"""


# Die Abfragen mit einem Zeitraum schreiben ``+BookingType`` und ``+ParentBooking_ID IS NULL``: Das Plus nimmt SQLite den Index dieser Spalte – darüber läse es für einen Monat die Hälfte
# des ganzen Bestands – und lässt ihm ``idx_bookings_date``. ``ORDER BY … ID`` steht, wo die Zeilen eine Liste bilden: ``_euer_totals`` addiert auch ``float``, da hängt das letzte Bit an
# der Reihenfolge.
class ReportingMixin:
    def _get_neutral_coa_ids(self, cursor):
        """COA-IDs der auswertungsneutralen Bestandskonten.

        Forderungen und Wartekonten des Offene-Posten-Verfahrens – siehe
        NEUTRAL_ACCOUNT_NUMBERS.
        """
        ph = ','.join('?' * len(NEUTRAL_ACCOUNT_NUMBERS))
        cursor.execute(
            f'SELECT ID FROM ChartOfAccounts WHERE AccountNumber IN ({ph})',
            NEUTRAL_ACCOUNT_NUMBERS)
        return {r[0] for r in cursor.fetchall()}

    def _get_asset_coa_ids(self, cursor):
        """COA-IDs der Anlagekonten (SKR04-Klasse 0, siehe ASSET_ACCOUNT_RANGE)."""
        cursor.execute(
            'SELECT ID FROM ChartOfAccounts WHERE AccountNumber BETWEEN ? AND ?',
            ASSET_ACCOUNT_RANGE)
        return {r[0] for r in cursor.fetchall()}

    def _get_pl_coa_ids(self, cursor):
        """COA-IDs der Erfolgskonten (Erträge und Aufwendungen, siehe PL_ACCOUNT_RANGE)."""
        cursor.execute(
            'SELECT ID FROM ChartOfAccounts WHERE AccountNumber BETWEEN ? AND ?',
            PL_ACCOUNT_RANGE)
        return {r[0] for r in cursor.fetchall()}

    def _dashboard_scope(self, cursor, account_ids):
        """Welche Konten das Dashboard zählt: ``(Konten-IDs, COA-IDs der Kassen, Konten-IDs der Kassen)`` der gewählten
        Konten (leere Auswahl oder ``None`` = alle) – oder ``None``, wenn es kein Konto gibt und damit nichts zu zählen
        ist."""
        if account_ids:
            ph = ','.join('?' * len(account_ids))
            cursor.execute(
                f"SELECT ID, SKRAccount, IsCash FROM Accounts WHERE ID IN ({ph})",
                account_ids)
        else:
            cursor.execute("SELECT ID, SKRAccount, IsCash FROM Accounts")
        accounts = cursor.fetchall()
        acct_ids = [a[0] for a in accounts]
        cash_acct_ids = [a[0] for a in accounts if a[2]]
        cash_skr = [a[1] for a in accounts if a[2]]
        cash_coa_ids = []
        if cash_skr:
            cursor.execute(
                f"SELECT ID FROM ChartOfAccounts WHERE AccountNumber IN "
                f"({','.join('?' * len(cash_skr))})", cash_skr)
            cash_coa_ids = [r[0] for r in cursor.fetchall()]
        if not (acct_ids or cash_coa_ids or cash_acct_ids):
            return None
        return acct_ids, cash_coa_ids, cash_acct_ids

    def _dashboard_movements(self, cursor, date_from, date_to, scope, cover=None):
        """Die Bewegungen, die das Dashboard zählt – je Bewegung eine Zeile ``(Jahr-Monat, Einnahme, privat, Ausgabe,
        Übertrag)`` in Minor Units (Jahr-Monat ``None``, wenn SQLite das Datum nicht liest). ``scope``:
        ``_dashboard_scope``. ``cover``: liefert die gedeckten Bewegungen der Übertragsrechnung (``get_dashboard_many``
        gibt allen Zeiträumen dieselbe mit, damit der Bestand nur einmal gelesen wird); ohne Angabe ``_settle_stock``.

        Gezählt werden (A) die Bankbewegungen der gewählten Konten – auch die der Kasse (Buchungsmaske, Konto = Kasse) –
        und (C) eigenständige Sätze auf Kassenkonten; die Sätze unter einer Bankbewegung (B) zerlegt
        ``split_bank_movement``. Die Übertragsrechnung des DATEV-Exports liest den ganzen Bestand und läuft nur, wenn
        eine Bewegung ohne Satz dabei ist (``settle_transfers``)."""
        acct_ids, cash_coa_ids, cash_acct_ids = scope
        bank_coa_ids = self._get_bank_coa_ids(cursor)
        payment_coa_ids = self._get_payment_coa_ids(cursor)
        account_coas = self._account_coa_sets(cursor)
        cursor.execute('SELECT ID FROM ChartOfAccounts WHERE AccountNumber >= 2100 AND AccountNumber < 2200')
        private_coa_ids = {row[0] for row in cursor.fetchall()}

        # A: Bankbewegungen
        acct_marks = ','.join('?' * len(acct_ids))
        cursor.execute(
            f"SELECT b.ID, strftime('%Y-%m', b.DateBooking), b.Amount, b.Account_ID FROM Bookings b "
            f"WHERE +b.BookingType = 'bank' AND b.DateBooking BETWEEN ? AND ? AND b.Account_ID IN ({acct_marks}) ORDER BY b.ID",
            [date_from, date_to, *acct_ids])
        banks = cursor.fetchall()

        # B: ihre Buchungssätze, gesammelt je Bewegung
        cursor.execute(
            f"SELECT c.ParentBooking_ID, c.Amount, c.COA_ID, c.CounterCOA_ID, c.EntryForm FROM Bookings c "
            f"JOIN Bookings b ON b.ID = c.ParentBooking_ID "
            f"WHERE +b.BookingType = 'bank' AND b.DateBooking BETWEEN ? AND ? AND b.Account_ID IN ({acct_marks})",
            [date_from, date_to, *acct_ids])
        children = {}
        for parent_id, *child in cursor.fetchall():
            children.setdefault(parent_id, []).append(tuple(child))

        needs_cover = any(bank_id not in children and isinstance(amount, int) and not isinstance(amount, bool)
                          and amount != 0 for bank_id, _month, amount, _account in banks)
        if not needs_cover:
            covered = frozenset()
        else:
            covered = cover() if cover is not None else self._settle_stock(cursor).covered
        rows = []
        for bank_id, month, amount, account_id in banks:
            rows.append((month, *split_bank_movement(
                amount, children.get(bank_id, ()), account_coas.get(account_id), bank_coa_ids, payment_coa_ids,
                private_coa_ids, bank_id in covered)))

        # C: eigenständige Sätze auf Kassenkonten – mit dem Konto der Kasse auf einer Seite (Section 2) oder mit der
        # Kasse als Account_ID (Section 2b: manuelle Einzelbuchungen, Kasse ohne SKRAccount)
        branches, branch_params = [], []
        if cash_coa_ids:
            coa_marks = ','.join('?' * len(cash_coa_ids))
            branches.append(f"(b.COA_ID IN ({coa_marks}) OR b.CounterCOA_ID IN ({coa_marks}))")
            branch_params += cash_coa_ids * 2
        if cash_acct_ids:
            cash_marks = ','.join('?' * len(cash_acct_ids))
            not_cash_coa = ''
            if cash_coa_ids:
                not_cash_coa = (f" AND NOT (COALESCE(b.COA_ID, -1) IN ({coa_marks})"
                                f" OR COALESCE(b.CounterCOA_ID, -1) IN ({coa_marks}))")
            # Eine AfA-Buchung alter Form (mit Account_ID) ist kein Geldfluss und zählt hier nicht.
            branches.append(f"(b.Account_ID IN ({cash_marks}){not_cash_coa} AND NOT EXISTS ("
                            f"SELECT 1 FROM AssetDepreciations d WHERE d.Booking_ID = b.ID))")
            branch_params += cash_acct_ids
            if cash_coa_ids:
                branch_params += cash_coa_ids * 2
        if branches:
            cash_sql, cash_params = _cash_amount_sql(cash_coa_ids)
            cursor.execute(
                f"SELECT strftime('%Y-%m', b.DateBooking), {cash_sql}, b.COA_ID, b.CounterCOA_ID, b.EntryForm "
                f"FROM Bookings b WHERE +b.BookingType = 'entry' AND +b.ParentBooking_ID IS NULL "
                f"AND b.DateBooking BETWEEN ? AND ? AND ({' OR '.join(branches)}) ORDER BY b.ID",
                [*cash_params, date_from, date_to, *branch_params])
            for month, cash_amount, coa, counter, stored in cursor.fetchall():
                rows.append((month, *split_cash_entry(
                    cash_amount, coa, counter, stored, bank_coa_ids, private_coa_ids)))
        return rows

    def get_dashboard(self, date_from: str, date_to: str, account_ids: list | None = None):
        """Das Dashboard in EINEM Lauf über eine Verbindung: ``(totals, monthly)`` (seit 2.4.1).

        Das Dashboard folgt den Kontobewegungen: den Bankbewegungen aller gewählten Konten – auch der Kasse, wenn sie
        über die Buchungsmaske gebucht wird – und den eigenständigen Buchungssätzen auf Kassenkonten. Das
        Verrechnungskonto 1460 und die AfA (kein Geldfluss) zählen hier nicht. Jede Bewegung wird ohne Rest in vier
        Töpfe zerlegt (``split_bank_movement``, ``split_cash_entry``), ihre Summe ist der Saldo:

          - Einnahmen: positiver Rest der Bewegung
          - Betriebsausgaben: negativer Rest
          - Privatentnahmen: der Anteil der Konten 2100-2199 (netto: Einlagen gegen Entnahmen)
          - Überträge: Bewegungen zwischen eigenen Konten (Bank ↔ Bank, Bank ↔ Kasse) – weder Einnahme noch
            Ausgabe. Ein Übertrag auf ein nicht gewähltes Konto bleibt ein Übertrag; er steht dann netto hier.

        Args:
            date_from:   Start date  (YYYY-MM-DD)
            date_to:     End date    (YYYY-MM-DD)
            account_ids: Optional list of Account IDs to include.
                         None (or empty) = all accounts.

        Returns:
            ``totals``: income, private, expense, transfers, balance (= Summe der vier), bank_count (gezählte
            Bewegungen), unlinked_count (Bankbewegungen ohne Buchungssatz, ohne die über 0,00 €) – Beträge als float in Euro.
            ``monthly``: eine Liste, geordnet nach Monat, je Kalendermonat des Zeitraums ``{'year_month': 'YYYY-MM',
            'label': str, 'income': float, 'private': float, 'expense': float, 'transfers': float}``; eine Bewegung
            mit unlesbarem Datum steht nur in ``totals``. Ohne Konto ``([…alle 0…], [])``."""
        return self.get_dashboard_many([(date_from, date_to)], account_ids)[0]

    def get_dashboard_many(self, periods, account_ids: list | None = None):
        """``get_dashboard`` für mehrere Zeiträume ``[(date_from, date_to), …]`` in EINEM Lauf über eine Verbindung: eine
        Liste ``(totals, monthly)`` in derselben Reihenfolge, jedes Paar genau das, was ``get_dashboard`` für den Zeitraum
        liefert. Die Übertragsrechnung liest den ganzen Bestand – sie läuft für alle Zeiträume zusammen höchstens einmal
        (und wie bisher nur, wenn eine Bewegung ohne Satz zu zählen ist). Das Dashboard liest so den gewählten Zeitraum,
        das Vorjahr und den Verlauf über alle Jahre."""
        periods = [(date_from, date_to) for date_from, date_to in periods]
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            scope = self._dashboard_scope(cursor, account_ids)
            if scope is None:
                return [({'income': 0, 'private': 0, 'expense': 0, 'transfers': 0, 'balance': 0,
                          'bank_count': 0, 'unlinked_count': 0}, []) for _ in periods]
            stock = []

            def cover():
                if not stock:
                    stock.append(self._settle_stock(cursor).covered)
                return stock[0]

            acct_ids = scope[0]
            runs = []
            for date_from, date_to in periods:
                rows = self._dashboard_movements(cursor, date_from, date_to, scope, cover)
                # Offen = Bankbewegungen ohne Buchungssatz; eine Bewegung über 0,00 € zählt nicht (nichts zu verbuchen)
                unlinked = cursor.execute(f'''
                    SELECT COUNT(*) FROM Bookings b
                    WHERE +b.BookingType = 'bank' AND b.Amount IS NOT 0
                      AND b.DateBooking BETWEEN ? AND ? AND b.Account_ID IN ({','.join('?' * len(acct_ids))})
                      AND NOT EXISTS (
                          SELECT 1 FROM Bookings e
                          WHERE e.ParentBooking_ID = b.ID)
                ''', [date_from, date_to, *acct_ids]).fetchone()[0]
                runs.append((rows, unlinked))
        finally:
            conn.close()
        return [self._dashboard_result(rows, unlinked, date_from, date_to)
                for (rows, unlinked), (date_from, date_to) in zip(runs, periods)]

    @staticmethod
    def _dashboard_result(rows, unlinked, date_from, date_to):
        """Summen und Monate eines Zeitraums aus den Zeilen von ``_dashboard_movements`` (Rückgabe von ``get_dashboard``)."""
        income, private, expense, transfers = (sum(row[column] for row in rows) for column in range(1, 5))
        by_month = {}
        for month, *parts in rows:
            if month is not None:
                cell = by_month.setdefault(month, [0, 0, 0, 0])
                for column, part in enumerate(parts):
                    cell[column] += part
        monthly = []
        for month, label in _dashboard_month_list(date_from, date_to):
            month_income, month_private, month_expense, month_transfers = by_month.get(month, (0, 0, 0, 0))
            monthly.append({
                'year_month': month,
                'label': label,
                'income':    float(from_minor(month_income)),
                'private':   float(from_minor(month_private)),
                'expense':   float(from_minor(month_expense)),
                'transfers': float(from_minor(month_transfers)),
            })
        return {
            'income':         float(from_minor(income)),
            'private':        float(from_minor(private)),
            'expense':        float(from_minor(expense)),
            'transfers':      float(from_minor(transfers)),
            'balance':        float(from_minor(income + private + expense + transfers)),
            'bank_count':     len(rows),
            'unlinked_count': unlinked,
        }, monthly

    def get_dashboard_monthly(self, date_from: str, date_to: str,
                              account_ids: list | None = None):
        """Monthly 4-way split of bookings for the dashboard – der Monatsteil von ``get_dashboard``, dort
        die Regel (Kontobewegungen, vier Töpfe).

        Returns:
            list  ordered chronologically, one entry per calendar month in the
            range.  Each entry: {'year_month': 'YYYY-MM', 'label': str,
            'income': float, 'private': float, 'expense': float, 'transfers': float}.
        """
        return self.get_dashboard(date_from, date_to, account_ids)[1]

    def get_dashboard_totals(self, date_from: str, date_to: str,
                             account_ids: list | None = None):
        """Aggregate totals for the dashboard metric cards – der Summenteil von ``get_dashboard``, dort
        die Regel (Kontobewegungen, vier Töpfe).

        Returns dict with:
          income, private, expense, transfers, balance (= Summe der vier),
          bank_count, unlinked_count
        """
        return self.get_dashboard(date_from, date_to, account_ids)[0]

    def _euer_cash_scope(self, cursor, accts, unfiltered: bool) -> EuerCashScope:
        """Der Kassenumfang von ``_euer_entries`` (Sektionen 2 und 2b): ``accts`` sind die Zeilen ``(ID, SKRAccount, IsCash)`` der gewählten Konten, ``unfiltered`` sagt, ob alle Konten
        gewählt sind (nur dann gehört das Verrechnungskonto 1460 dazu: es hängt an keinem Konto). ``coa_ids``: die COA-IDs der Konten der Kassen (``SKRAccount`` einer Kasse), ohne
        Kontofilter dazu 1460; ``account_ids``: die Konten-IDs der Kassen (``IsCash``). Rein lesend."""
        cash_skr = [a[1] for a in accts if a[2]]
        coa_ids: set[int] = set()
        if cash_skr:
            ph = ','.join('?' * len(cash_skr))
            cursor.execute(
                f"SELECT ID FROM ChartOfAccounts "
                f"WHERE AccountNumber IN ({ph})", cash_skr)
            coa_ids = {r[0] for r in cursor.fetchall()}
        if unfiltered:
            cursor.execute("SELECT ID FROM ChartOfAccounts WHERE AccountNumber = ?",
                           (CLEARING_ACCOUNT_NUMBER,))
            coa_ids.update(r[0] for r in cursor.fetchall())
        return EuerCashScope(coa_ids, [a[0] for a in accts if a[2]])

    def _euer_entries(self, cursor, date_from: str, date_to: str, account_ids: list | None = None,
                      only_asset_transfers: bool = False) -> EuerScan:
        """Die Sätze, die ``get_euer_data`` liest – die Sektionen 1, 2, 2b und 3 mit den Regeln aus dessen Docstring, je Satz (Schlüssel
        ist seine ID, die erste Sektion gewinnt) als ``EuerEntry`` samt Sektion und beiden Daten. Dazu die Kontenmengen, mit denen
        ``_euer_totals`` (und ``get_ustva``) die Form und die Art eines Satzes lesen. Rein lesend."""
        from .invoice_payments import REVENUE_FORM         # hier, nicht oben: ``invoice_payments`` importiert dieses Modul
        # Zahlungskonten von jetzt: nur für Zeilen ohne gespeicherte Form (Roh-SQL)
        liquid_coa_ids = self._get_payment_coa_ids(cursor)

        cursor.execute("SELECT ID FROM Accounts")
        all_acct_ids = {r[0] for r in cursor.fetchall()}
        if account_ids:
            ph = ','.join('?' * len(account_ids))
            cursor.execute(
                f"SELECT ID, SKRAccount, IsCash FROM Accounts "
                f"WHERE ID IN ({ph})", account_ids)
        else:
            cursor.execute("SELECT ID, SKRAccount, IsCash FROM Accounts")
        accts = cursor.fetchall()

        # Sätze, die an keinem Konto hängen (Sektion 3, Verrechnungskonto), zählen nur,
        # wenn alle Konten gewählt sind
        unfiltered = not account_ids or all_acct_ids <= set(account_ids)

        acct_ids = [a[0] for a in accts]               # auch die Kasse (Buchungsmaske)
        cash = self._euer_cash_scope(cursor, accts, unfiltered)

        # Jede Buchung zählt höchstens einmal: Schlüssel ist ihre ID, die erste Sektion gewinnt.
        # Die Sektionen sind so geschnitten, dass sie sich möglichst nicht überschneiden; die ID
        # sorgt dafür, dass auch eine Überschneidung nie doppelt zählt (z. B. ein Satz Anlage ↔
        # Erfolgskonto mit Account_ID = Kasse, den 2b und 3 beide träfen).
        entries: dict[int, EuerEntry] = {}

        def _collect(rows, section):
            for booking_id, *values in rows:
                entries.setdefault(booking_id, EuerEntry(*values, section))

        # Anlage- und Erfolgskonten: Umbuchungen zwischen beiden (AfA) gehören in Sektion 3
        asset_coa_ids = self._get_asset_coa_ids(cursor)
        pl_coa_ids = self._get_pl_coa_ids(cursor)
        asset_transfer_ids: set[int] = set()            # nur für ``only_asset_transfers``

        # ── 1. Entry-Kinder von Bank-Buchungen ───────────────────────
        # Steht der Erlös einer Zahlung schon seit der Forderung in den Büchern, liest die EÜR den Satz „4400 an 4400“ ihrer Zuordnung
        # wie „4400 an Bank“ (``REVENUE_FORM``): Die Forderung zählt hier nicht, die Einnahme ist die Zahlung.
        if acct_ids:
            ph = ','.join('?' * len(acct_ids))
            cursor.execute(f"""
              SELECT e.ID, e.Amount, e.COA_ID, e.CounterCOA_ID,
                  COALESCE(e.TaxAmount, 0), COALESCE(e.TaxRate, 0), {REVENUE_FORM.format('e.')}, p.DateBooking, e.DateBooking
                FROM Bookings e
                JOIN Bookings p ON p.ID = e.ParentBooking_ID
                WHERE +e.BookingType = 'entry'
                  AND p.Account_ID IN ({ph})
                  AND e.DateBooking BETWEEN ? AND ?
                  AND (e.Status IS NULL OR e.Status != 'resolved')
                ORDER BY e.ID
            """, acct_ids + [date_from, date_to])
            children = cursor.fetchall()
            _collect(children, 1)
            if only_asset_transfers:
                # Eine Umbuchung zwischen Anlage- und Erfolgskonto UNTER einer Bankbewegung (der Restbuchwert
                # im Split des Verkaufs, eine dort zugeordnete AfA) bewegt so wenig Geld wie eine eigenständige:
                # Ihre Wirkung auf das Konto der Bewegung ist 0. Sie zählt mit, was sie hier beisteuert.
                asset_transfer_ids.update(
                    row[0] for row in children
                    if is_asset_transfer(row[2], row[3], liquid_coa_ids, asset_coa_ids, pl_coa_ids,
                                         form=read_entry_form(row[6], row[2], row[3], liquid_coa_ids)))

        # ── 2. Standalone-Sätze auf Kassenkonten (und dem Verrechnungskonto) ──
        # Das Verrechnungskonto hängt an keinem Konto: Es zählt nur ohne Kontofilter.
        # Eine einzige Abfrage über beide Mengen, damit ein Satz nicht doppelt kommt,
        # wenn 1460 zugleich die SKR-Nummer einer Kasse ist.
        s2_coa = cash.coa_ids
        if s2_coa:
            coa_list = list(s2_coa)
            ph = ','.join('?' * len(coa_list))
            cursor.execute(f"""
              SELECT e.ID, e.Amount, e.COA_ID, e.CounterCOA_ID,
                  COALESCE(e.TaxAmount, 0), COALESCE(e.TaxRate, 0), e.EntryForm, NULL, e.DateBooking
                FROM Bookings e
                WHERE +e.BookingType = 'entry'
                  AND +e.ParentBooking_ID IS NULL
                  AND (e.COA_ID IN ({ph}) OR e.CounterCOA_ID IN ({ph}))
                  AND e.DateBooking BETWEEN ? AND ?
                  AND (e.Status IS NULL OR e.Status != 'resolved')
                ORDER BY e.ID
            """, coa_list + coa_list + [date_from, date_to])
            _collect(cursor.fetchall(), 2)

        # ── 2b. Kassen-Buchungen direkt via Account_ID ────────────────
        # Erfasst manuelle Einzel-Buchungen, bei denen Account_ID auf ein
        # Kassenkonto zeigt, aber kein COA-Spiegel gesetzt ist (z.B. ältere
        # Einträge ohne CounterCOA_ID oder Kasse ohne SKRAccount). Eine AfA-Buchung
        # alter Form (mit Account_ID) und eine Umbuchung zwischen Anlage- und
        # Erfolgskonto sind kein Geldfluss und gehören in Sektion 3 – auch wenn die
        # Maske ihnen eine Kasse als Konto eingetragen hat (sonst zählten sie doppelt).
        # Mit Kontofilter „nur Kasse“ zählen sie deshalb nicht: AfA hängt an keinem Konto.
        cash_acct_ids = cash.account_ids  # IsCash=1
        if cash_acct_ids:
            ph2 = ','.join('?' * len(cash_acct_ids))
            if s2_coa:
                # Ausschließen was schon in Sektion 2 erfasst wird
                coa_list = list(s2_coa)
                excl_ph = ','.join('?' * len(coa_list))
                not_in_s2 = (
                    f" AND NOT (COALESCE(e.COA_ID,-1) IN ({excl_ph})"
                    f" OR COALESCE(e.CounterCOA_ID,-1) IN ({excl_ph}))")
                excl_params: list = coa_list + coa_list
            else:
                not_in_s2 = ""
                excl_params = []
            cursor.execute(f"""
              SELECT e.ID, e.Amount, e.COA_ID, e.CounterCOA_ID,
                  COALESCE(e.TaxAmount, 0), COALESCE(e.TaxRate, 0), e.EntryForm, NULL, e.DateBooking
                FROM Bookings e
                WHERE +e.BookingType = 'entry'
                  AND +e.ParentBooking_ID IS NULL
                  AND e.Account_ID IN ({ph2})
                  {not_in_s2}
                  AND NOT EXISTS (SELECT 1 FROM AssetDepreciations d
                                  WHERE d.Booking_ID = e.ID)
                  AND e.DateBooking BETWEEN ? AND ?
                  AND (e.Status IS NULL OR e.Status != 'resolved')
                ORDER BY e.ID
            """, cash_acct_ids + excl_params + [date_from, date_to])
            _collect((row for row in cursor.fetchall()
                      if not is_asset_transfer(
                          row[2], row[3], liquid_coa_ids, asset_coa_ids, pl_coa_ids,
                          form=read_entry_form(row[6], row[2], row[3], liquid_coa_ids))), 2)

        # ── 3. Umbuchungen zwischen Anlage- und Erfolgskonto (AfA) ────
        # Nicht zahlungswirksam, an kein Konto gebunden: nur ohne Kontofilter. Sätze, die
        # eine AfA-Planzeile referenziert (auch alter Form: Aufwandskonto, kein
        # Gegenkonto), gehören immer dazu; alle übrigen nur als Anlagen-Umbuchung.
        # Eine solche Umbuchung trägt keine Zahlung, also auch keine Vorsteuer: Steuerbetrag
        # und -satz bleiben außen vor, der Betrag gilt, wie gebucht, als Aufwand (sonst käme
        # z. B. aus „6220 an 0520“ +119 mit 19 % eine Vorsteuer auf 1406 dazu). Der
        # Anlagenkauf mit Vorsteuer läuft als Kind einer Bankbewegung (Sektion 1). Die gebuchte
        # Steuer steht daneben (``booked_tax``): Die Voranmeldung nennt sie.
        if unfiltered:
            asset_cond, asset_params = '', []
            if asset_coa_ids:
                asset_list = list(asset_coa_ids)
                ph = ','.join('?' * len(asset_list))
                asset_cond = f" OR e.COA_ID IN ({ph}) OR e.CounterCOA_ID IN ({ph})"
                asset_params = asset_list + asset_list
            cursor.execute(f"""
              SELECT e.ID, e.Amount, e.COA_ID, e.CounterCOA_ID,
                  EXISTS (SELECT 1 FROM AssetDepreciations d WHERE d.Booking_ID = e.ID),
                  e.EntryForm, e.DateBooking, COALESCE(e.TaxAmount, 0), COALESCE(e.TaxRate, 0)
                FROM Bookings e
                WHERE +e.BookingType = 'entry'
                  AND +e.ParentBooking_ID IS NULL
                  AND e.DateBooking BETWEEN ? AND ?
                  AND (e.Status IS NULL OR e.Status != 'resolved')
                  AND (EXISTS (SELECT 1 FROM AssetDepreciations d
                               WHERE d.Booking_ID = e.ID){asset_cond})
                ORDER BY e.ID
            """, [date_from, date_to] + asset_params)
            for (booking_id, amount, coa_id, counter_coa_id, depreciation_linked,
                 stored_form, entry_date, booked_tax, booked_rate) in cursor.fetchall():
                if depreciation_linked or is_asset_transfer(
                        coa_id, counter_coa_id, liquid_coa_ids, asset_coa_ids, pl_coa_ids,
                        form=read_entry_form(stored_form, coa_id, counter_coa_id,
                                             liquid_coa_ids)):
                    if booking_id not in entries:          # nur ein Satz, den Sektion 3 als erste findet
                        asset_transfer_ids.add(booking_id)
                    entries.setdefault(booking_id,
                                       EuerEntry(amount, coa_id, counter_coa_id, 0, 0, stored_form, None, entry_date, 3, booked_tax, booked_rate))
        if only_asset_transfers:
            entries = {booking_id: entries[booking_id] for booking_id in asset_transfer_ids}

        return EuerScan(entries, liquid_coa_ids, asset_coa_ids, pl_coa_ids, cash)

    def _euer_totals(self, cursor, scan: EuerScan) -> EuerTotals:
        """Das Aufsummieren von ``get_euer_data``: je Satz das Zweckkonto bestimmen (Form, ``purpose_first`` das Konto, sonst das Gegenkonto; bei
        einer Umbuchung beide Seiten), den Saldo je Konto, die Umsatzsteuer aus Einnahmen (virtuelle Zeile 3806; „Erlöskonto an Wartekonto“ zieht
        seine Steuer dort ab) und die Vorsteuer aus Ausgaben
        (1401/1406, Konten der Stammdaten, sonst die virtuelle Zeile 1409) bilden – die Beträge wie bisher in den Akkumulatoren ``totals`` und
        ``ust_total``. ``vat_minor`` und ``input_tax_minor`` sind dieselben Summanden als ganze Zahl, ohne Rundung und ohne ``float``. Rein
        lesend."""
        from collections import defaultdict
        from .susa import TAX_ACCOUNTS, TAX_INPUT          # hier, nicht oben: ``susa`` importiert dieses Modul

        entries, liquid_coa_ids, asset_coa_ids = scan.entries, scan.liquid_coa_ids, scan.asset_coa_ids

        # ── Einnahmen-COA-IDs ermitteln (für USt-Zuordnung auf 3806) ──
        # Die Wartekonten liegen zwar in der Erlösklasse, sind aber noch keine
        # Einnahme – ihre USt entsteht erst mit der Umbuchung bei Zahlung.
        _neutral_ph = ','.join('?' * len(NEUTRAL_ACCOUNT_NUMBERS))
        cursor.execute(f"""
            SELECT ID FROM ChartOfAccounts
            WHERE AccountNumber BETWEEN ? AND ?
              AND AccountNumber NOT IN ({_neutral_ph})
        """, list(INCOME_ACCOUNT_RANGE) + list(NEUTRAL_ACCOUNT_NUMBERS))
        income_coa_ids = {r[0] for r in cursor.fetchall()}

        cursor.execute("""
            SELECT ID, AccountNumber FROM ChartOfAccounts
            WHERE AccountNumber IN (1401, 1406)
        """)
        input_tax_coa_ids = {acct_nr: coa_id for coa_id, acct_nr in cursor.fetchall()}
        report_accounts = self._report_tax_accounts(cursor)      # Vorsteuerkonten der Steuersätze (Stammdaten), je Satz

        neutral_coa_ids = self._get_neutral_coa_ids(cursor)
        waiting_coa_ids = self._waiting_coa_ids(cursor)          # die Wartekonten, an denen auch Export und Summen- und Saldenliste die Rechnungskette erkennen

        # ── Zweck-Konto bestimmen und aggregieren ─────────────────────
        # Netto-Beträge pro Konto + virtuelle USt-Zeile (3806) + virtuelle Vorsteuerzeile (1409)
        totals: dict[int, float] = defaultdict(float)
        ust_total: float = 0.0   # nur USt aus Einnahmen → 3806
        unassigned_input_tax = 0  # Vorsteuer ohne Vorsteuerkonto → 1409
        vat_minor = 0            # dieselben Summanden wie ust_total, als ganze Zahl (Umsatzsteuer-Voranmeldung)
        input_tax_minor = 0      # jeder Steuerbetrag, der in den Vorsteuer-Zweig geht (Rohvorzeichen)

        def _book(coa, value):
            """Betrag verbuchen – Bestandskonten bleiben aus der EÜR heraus."""
            if coa and coa not in neutral_coa_ids:
                totals[coa] += value

        def _purpose(coa):
            """Zweckkonto; ein Bestandskonto ist keines (kein Vorsteuerabzug)."""
            return coa if coa and coa not in neutral_coa_ids else None

        def _book_transfer(coa, value):
            """Umbuchung verbuchen – ein Anlagekonto ist kein Einnahme- oder Ausgabekonto
            (AfA „Aufwand an Anlage“ soll 0520 nicht als Einnahme zeigen)."""
            if coa not in asset_coa_ids:
                _book(coa, value)

        for entry in entries.values():
            amount, coa_id, counter_coa_id, tax_amount, tax_rate, stored_form = entry[:6]
            netto = amount - tax_amount  # Brutto → Netto

            purpose_coa_id = None

            form = read_entry_form(stored_form, coa_id, counter_coa_id, liquid_coa_ids)
            if form in MIRROR_FORMS:
                continue                      # Übertrag zwischen Geldkonten

            if form == FORM_TRANSFER:
                # Umbuchung (beide Seiten kontiert, keine liquide, z. B. 4405→4400):
                # Betrag auf beide Konten verteilen, damit z. B. Erlöse unter 4400
                # erscheinen und 4405 reduziert wird. Anlagekonten bleiben draußen.
                purpose_coa_id = _purpose(counter_coa_id)
                _book_transfer(counter_coa_id, netto)
                if counter_coa_id in income_coa_ids:
                    ust_total += tax_amount
                    vat_minor += tax_amount
                elif coa_id in income_coa_ids and counter_coa_id in waiting_coa_ids:
                    # Erlöskonto als Konto, Wartekonto als Gegenkonto – mit positivem Betrag die zurückgenommene Zahlungsumbuchung
                    # („Erlöskonto an Wartekonto“). Die Steuer läuft mit dem Nettobetrag des Erlöskontos, gleich welches Vorzeichen:
                    # wie die Summen- und Saldenliste sie auf der Seite des Erlöskontos bucht (``susa.tax_side``).
                    ust_total -= tax_amount
                    vat_minor -= tax_amount
                _book_transfer(coa_id, -netto)
            else:
                # Zahlung: Das Zweckkonto ist die nicht-liquide Seite. Fehlt die
                # liquide Seite (Bankkonto ohne SKR-Nummer, nachträglich verknüpfter
                # Beleg), bleibt es eine Zahlung – früher lief so ein Satz in den
                # Umbuchungs-Zweig und kam mit umgedrehtem Vorzeichen und ohne
                # Steuer in die EÜR.
                # (Ohne Zweckkonto – nichts kontiert – ist ``purpose`` leer: nichts wird gebucht.)
                purpose = coa_id if form == FORM_PURPOSE_FIRST else counter_coa_id
                if purpose:
                    purpose_coa_id = _purpose(purpose)
                    _book(purpose, netto)
                    if purpose in income_coa_ids:
                        ust_total += tax_amount
                        vat_minor += tax_amount

            # Vorsteuer aus Ausgaben separat ausweisen: auf 1401/1406 (5, 7, 16, 19 %); jede andere – sie ist gezahlt und gehört
            # in die EÜR – auf dem Vorsteuerkonto der Stammdaten, sonst auf der virtuellen Zeile 1409.
            if (purpose_coa_id is not None
                    and purpose_coa_id not in income_coa_ids
                    and tax_amount != 0):
                input_tax_minor += tax_amount
                input_tax_account = None
                if abs(tax_rate - 0.05) < 0.0001 or abs(tax_rate - 0.07) < 0.0001:
                    input_tax_account = 1401
                elif abs(tax_rate - 0.16) < 0.0001 or abs(tax_rate - 0.19) < 0.0001:
                    input_tax_account = 1406
                if input_tax_account in input_tax_coa_ids:
                    totals[input_tax_coa_ids[input_tax_account]] += tax_amount
                else:
                    # Kein Satz von 5, 7, 16, 19 % (oder dessen Konto fehlt im Kontenrahmen, oder kein Satz): erst die feste Tabelle der Summen- und
                    # Saldenliste (sie fängt einen als Prozentzahl gespeicherten Satz, 19 statt 0,19), dann die Stammdaten, dann die virtuelle Zeile.
                    pct = datev_keys.percent(tax_rate)
                    fixed_account = TAX_ACCOUNTS[TAX_INPUT].get(pct)
                    if fixed_account in input_tax_coa_ids:
                        totals[input_tax_coa_ids[fixed_account]] += tax_amount
                    elif pct in report_accounts.input:
                        totals[report_accounts.input[pct]] += tax_amount
                    else:
                        unassigned_input_tax += tax_amount

        return EuerTotals(totals, ust_total, unassigned_input_tax, vat_minor, input_tax_minor)

    def get_euer_data(self, date_from: str, date_to: str,
                      account_ids: list | None = None, *,
                      only_asset_transfers: bool = False) -> list:
        """EÜR-Auswertung: Saldo pro SKR-Konto im Zeitraum.

        Für jede Entry-Buchung wird das „Zweck-Konto" ermittelt – nach der Form, die der Satz
        beim Schreiben bekommen hat (``Bookings.EntryForm``, ``db.matching``):
        - Geldkonto vorne (``liquid_first``) → CounterCOA_ID
        - Zweckkonto vorne (``purpose_first``) → COA_ID
        - Umbuchung (``transfer``) → beide Seiten; die Umsatzsteuer folgt dem Erlöskonto im Gegenkonto, bei „Erlöskonto an
          Wartekonto“ (die zurückgenommene Zahlungsumbuchung) geht sie mit dem Nettobetrag zurück. Der Satz einer Zahlung, deren Erlös schon mit der
          Forderung gebucht ist („4400 an 4400“), gilt als „Zweckkonto vorne“ (``REVENUE_FORM``)
        - Spiegel (``mirror_*``, beide Seiten Geldkonten – Doppik) → ignoriert

        Die Form ist festgeschrieben: Ob ein Konto später Geldkonto wird oder aufhört, eines zu
        sein, ändert die EÜR eines gebuchten Satzes nicht. Nur eine Zeile ohne Form (per
        Roh-SQL angelegt) wird mit den Zahlungskonten von jetzt eingeordnet
        (``get_payment_coa_ids``, ``db.matching.classify_entry``). Fehlt die liquide Seite
        (Bankkonto ohne SKR-Nummer), bleibt der Satz eine Zahlung mit Vorzeichen und
        Steuer – als Umbuchung zählt er nur, wenn beide Seiten kontiert sind und keine
        liquide ist.

        Ob ein Satz in die EÜR kommt, entscheidet die Sektion, nicht die Kontenmenge:
        1. Buchungssätze unter einer Bankbewegung der gewählten Konten – auch der Kasse
           (Buchungsmaske mit Konto = Kasse);
        2. eigenständige Sätze (ohne Bankbewegung), die ein Kassenkonto berühren, und –
           ohne Kontofilter – das Verrechnungskonto 1460 (WISO: „Aufwand an Verrechnung“
           gilt mit seinem Datum als abgeflossen);
        2b. eigenständige Sätze mit Account_ID auf einer Kasse, die in 2 nicht vorkommen
           (ältere Einträge ohne Kassen-SKR); Umbuchungen zwischen Anlage- und
           Erfolgskonto und AfA-Buchungen alter Form gehören nicht dazu;
        3. ohne Kontofilter: Umbuchungen zwischen Anlage- und Erfolgskonto (AfA,
           Restbuchwert beim Abgang). Sie bewegen kein Geld und hängen an keinem Konto –
           auch nicht an dem in Account_ID eingetragenen; ihre Steuerangaben bleiben
           unberücksichtigt.
        Sektion 1 verlangt eine Bankbewegung als Elternzeile, 2, 2b und 3 verlangen keine –
        ein Satz zählt deshalb nur einmal, auch wenn der Abgleich ihn später verknüpft.
        Darüber hinaus bleibt jede Buchung über ihre ID eindeutig: Die erste Sektion, die
        sie findet, gewinnt.

        ``only_asset_transfers=True`` liefert nur die Zeilen aus den Sätzen, die kein Geld
        bewegen: die Umbuchungen zwischen Anlage- und Erfolgskonto (AfA, Restbuchwert beim
        Abgang) – die Sätze, die Sektion 3 beisteuert, und die Umbuchungen dieser Art unter
        einer Bankbewegung (Sektion 1, ``is_asset_transfer``: ihre Wirkung auf das Konto der
        Bewegung ist 0). Es sind dieselben Abfragen und dasselbe Aufsummieren – jeder Satz
        mit dem, was er im vollen Lauf beisteuert (ein Kind einer Bankbewegung also mit
        seiner Steuer) –, nur ohne die übrigen Sätze; für die Liquiditätsrechnung
        (``db.liquidity``). Ein Satz, den Sektion 2 oder 2b findet, gehört nicht dazu.
        Mit Kontofilter läuft Sektion 3 nicht; es bleiben dann nur die Umbuchungen unter den
        Bankbewegungen der gewählten Konten.

        Die Vorsteuer einer Ausgabe steht immer in der EÜR – sie ist gezahlt: auf 1401 (5 und 7 %)
        bzw. 1406 (16 und 19 %), wie bisher; zu jedem anderen Satz auf dem Vorsteuerkonto, das ein
        Eintrag der Steuersätze dafür nennt (``Database._report_tax_accounts``, erster Eintrag
        nach Reihenfolge und ID), sonst – auch bei einem Steuerbetrag ohne Satz und bei fehlendem
        1401/1406 im Kontenrahmen – auf der virtuellen Zeile 1409 „Vorsteuer ohne Steuerkonto“
        (``EUER_INPUT_TAX_UNASSIGNED``). Die Umsatzsteuer aus Einnahmen bleibt auf der virtuellen
        3806, gleich zu welchem Satz.

        Returns:
            list of (AccountNumber, Name, total_amount)
            sortiert nach AccountNumber, nur Konten mit Saldo ≠ 0.
        """
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            scan = self._euer_entries(cursor, date_from, date_to, account_ids, only_asset_transfers)
            return self._euer_rows(cursor, self._euer_totals(cursor, scan))
        finally:
            conn.close()

    def get_euer_data_spans(self, date_from: str, date_to: str, spans, account_ids: list | None = None) -> list:
        """Für jede Spanne ``(von, bis)`` aus ``spans`` genau die Zeilen, die ``get_euer_data(von, bis, account_ids)`` liefert – aus EINEM Lesen
        des Bestands über ``date_from`` bis ``date_to`` (die Monate und Jahre des Dashboards, ``server.pages_dashboard``). Keine eigene Lesart:
        dieselben Sätze (``_euer_entries``), dasselbe Aufsummieren (``_euer_totals``) und dieselben Zeilen (``_euer_rows``), nur je Spanne über
        die Sätze, deren Datum in ihr liegt – verglichen als Text, wie die Abfragen es tun (ein Datum mit angehängter Uhrzeit liegt deshalb
        wie dort in keinem Monat, dessen letzter Tag es trägt). Jede Spanne muss ganz in ``date_from`` bis ``date_to`` liegen (``ValueError``):
        Sonst fehlten ihr still Sätze. Rein lesend; ``tests/test_euer_spans.py`` hält die Gleichheit fest."""
        import bisect
        spans = [(str(first), str(last)) for first, last in spans]
        if any(first < date_from or last > date_to for first, last in spans):
            raise ValueError('Spanne außerhalb des gelesenen Zeitraums.')
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            scan = self._euer_entries(cursor, date_from, date_to, account_ids)
            # nach Datum geordnet, damit jede Spanne ein zusammenhängendes Stück ist; die Abfragen liefern nur Text als Datum
            ordered = sorted(((entry.entry_date, booking_id, entry) for booking_id, entry in scan.entries.items()
                              if isinstance(entry.entry_date, str)), key=lambda item: item[:2])
            dates = [item[0] for item in ordered]
            result = []
            for first, last in spans:
                piece = ordered[bisect.bisect_left(dates, first):bisect.bisect_right(dates, last)]
                if not piece:
                    result.append([])
                    continue
                part = scan._replace(entries={booking_id: entry for _, booking_id, entry in piece})
                result.append(self._euer_rows(cursor, self._euer_totals(cursor, part)))
            return result
        finally:
            conn.close()

    @staticmethod
    def _euer_rows(cursor, t: EuerTotals) -> list:
        """Die Zeilen von ``get_euer_data`` aus den Summen von ``_euer_totals``: je Konto mit Saldo ab einem Cent ``(Kontonummer, Name, Saldo in
        Euro)``, dazu die virtuellen Zeilen 3806 und 1409, nach Kontonummer sortiert."""
        totals, ust_total, unassigned_input_tax = t.totals, t.ust_total, t.unassigned_input_tax

        # ── COA-Details laden ─────────────────────────────────────────
        result: list[tuple] = []
        if totals:
            ph = ','.join('?' * len(totals))
            cursor.execute(f"""
                SELECT ID, AccountNumber, Name FROM ChartOfAccounts
                WHERE ID IN ({ph})
            """, list(totals.keys()))
            for coa_id, acct_nr, name in cursor.fetchall():
                total = from_minor(totals[coa_id])  # Minor Units -> Euro-Decimal
                if abs(total) >= Decimal('0.01'):
                    result.append((acct_nr, name, float(total)))

        # ── Virtuelles Konto 3806 (Umsatzsteuer) ─────────────────────
        ust_total = from_minor(ust_total)  # Minor Units -> Euro-Decimal
        if abs(ust_total) >= Decimal('0.01'):
            # Name aus DB holen, falls vorhanden
            cursor.execute(
                "SELECT Name FROM ChartOfAccounts WHERE AccountNumber = 3806"
            )
            row_3806 = cursor.fetchone()
            name_3806 = row_3806[0] if row_3806 else 'Umsatzsteuer 19%'
            result.append((3806, name_3806, float(ust_total)))

        # ── Virtuelle Zeile 1409 (Vorsteuer ohne Vorsteuerkonto) ──────
        unassigned_input_tax = from_minor(unassigned_input_tax)  # Minor Units -> Euro-Decimal
        if abs(unassigned_input_tax) >= Decimal('0.01'):
            result.append((EUER_INPUT_TAX_UNASSIGNED, EUER_INPUT_TAX_UNASSIGNED_NAME, float(unassigned_input_tax)))

        result.sort(key=lambda x: x[0])
        return result

    def get_bwa(self, year: int, month: int, variant: str):
        """Betriebswirtschaftliche Auswertung für einen Monat (``db.bwa.BwaReport``): eine reine Umgruppierung von
        ``get_euer_data`` ohne Kontofilter – keine eigene Lesart der Buchungen. Gelesen wird je Zeitraum der Darstellung
        (``db.bwa.periods_for``); dieselbe Spanne nur einmal (im Januar sind Monat und aufgelaufen gleich). Rein lesend."""
        from .bwa import bwa_periods, build_report, periods_for
        spans = bwa_periods(year, month)
        periods = {key: spans[key] for key in periods_for(variant)}
        rows: dict[str, list] = {}
        by_span: dict[tuple, list] = {}
        for key, span in periods.items():
            if span not in by_span:
                by_span[span] = self.get_euer_data(*span)
            rows[key] = by_span[span]
        return build_report(year, month, variant, periods, rows, bank_skr_numbers(self.fetch_accounts()))

    def _liquidity_unbooked(self, cursor, date_from: str, date_to: str, acct_ids, covered=None):
        """Die Bankbewegungen ohne Buchungssatz im Zeitraum, die kein Übertrag deckt: ``(Summe in Minor Units, Zahl)``. Dieselbe Auswahl wie der Zweig
        „ohne Kind“ des Dashboards (``_dashboard_movements``, ``split_bank_movement``): Bankbewegungen der Konten ``acct_ids`` mit Datum im Zeitraum und
        ohne einen einzigen Satz (wie die Zählung ``unlinked`` in ``get_dashboard``); die Übertragsrechnung des DATEV-Exports (``_settle_stock``) läuft nur,
        wenn eine davon einen ganzzahligen Betrag ≠ 0 hat, und eine gedeckte Bewegung ist ein Übertrag und zählt hier nicht. Beträge über ``_minor_or_zero``
        (ein Wert, den das Dashboard nicht lesen kann, zählt 0 – die Bewegung zählt trotzdem mit). Eine Bewegung über genau 0,00 € zählt nicht (seit 2.8.4:
        nichts zu verbuchen, ``Amount IS NOT 0``). ``covered``: eine Funktion ohne Argument, die die
        gedeckten IDs liefert – so rechnet ein Aufruf über mehrere Zeiträume die Übertragsrechnung (sie liest den ganzen Bestand) nur einmal."""
        marks = ','.join('?' * len(acct_ids))
        cursor.execute(
            f"SELECT b.ID, b.Amount FROM Bookings b WHERE +b.BookingType = 'bank' AND b.Amount IS NOT 0 AND b.DateBooking BETWEEN ? AND ? "
            f"AND b.Account_ID IN ({marks}) AND NOT EXISTS (SELECT 1 FROM Bookings e WHERE e.ParentBooking_ID = b.ID)",
            [date_from, date_to, *acct_ids])
        movements = cursor.fetchall()
        needs_cover = any(isinstance(amount, int) and not isinstance(amount, bool) and amount != 0 for _bank_id, amount in movements)
        covered_ids = (covered() if covered else self._settle_stock(cursor).covered) if needs_cover else frozenset()
        open_amounts = [_minor_or_zero(amount) for bank_id, amount in movements if bank_id not in covered_ids]
        return sum(open_amounts), len(open_amounts)

    def get_liquidity(self, year: int, month: int, variant: str):
        """Liquiditätsrechnung für einen Monat (``db.liquidity.LiquidityReport``): vom Ergebnis der betriebswirtschaftlichen Auswertung zur Veränderung der
        flüssigen Mittel – ohne eigene Lesart der Buchungen. Gelesen wird je Zeitraum der Darstellung (``db.bwa.periods_for``; dieselbe Spanne nur einmal, im
        Januar sind Monat und aufgelaufen gleich): die Zeilen von ``get_euer_data`` (ohne Kontofilter; daraus auch der Bericht der betriebswirtschaftlichen
        Auswertung) und die Töpfe des Dashboards (``_dashboard_movements``, alle Konten) – je Spanne ein Aufruf, damit Einnahme + privat + Ausgabe + Übertrag
        auf den Minor-Wert der Karte ``get_dashboard(…)['balance']`` derselben Spanne gleich sind. Dazu die Bankbewegungen ohne Buchungssatz
        (``_liquidity_unbooked``) und je Spanne die Zeilen der Umbuchungen zwischen Anlage- und Erfolgskonto (``get_euer_data(…, only_asset_transfers=True)``:
        dieselbe Abfrage, nur die Sätze, die Sektion 3 beisteuert) – nur sie rechnet die Überleitung als Abschreibung ohne Geldfluss zurück. Rein lesend.

        ``ValueError`` bei einem Monat außerhalb von 1 bis 12, einem Jahr außerhalb von 1 bis 9999 oder einer unbekannten Darstellung."""
        from .bwa import bwa_periods, build_report, periods_for
        from .liquidity import CashFigures, build_liquidity
        if not (isinstance(year, int) and isinstance(month, int) and 1 <= month <= 12 and 1 <= year <= 9999):
            raise ValueError(f'Ungültiger Zeitraum: Jahr {year!r}, Monat {month!r}')
        spans = bwa_periods(year, month)
        periods = {key: spans[key] for key in periods_for(variant)}
        rows: dict[str, list] = {}
        by_span: dict[tuple, list] = {}
        transfer_rows: dict[str, list] = {}
        transfers_by_span: dict[tuple, list] = {}
        for key, span in periods.items():
            if span not in by_span:
                by_span[span] = self.get_euer_data(*span)
                transfers_by_span[span] = self.get_euer_data(*span, only_asset_transfers=True)
            rows[key] = by_span[span]
            transfer_rows[key] = transfers_by_span[span]

        cash: dict[str, CashFigures] = {}
        figures: dict[tuple, CashFigures] = {}
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            scope = self._dashboard_scope(cursor, None)
            covered_ids: list = []

            def covered():
                if not covered_ids:
                    covered_ids.append(self._settle_stock(cursor).covered)
                return covered_ids[0]

            for key, span in periods.items():
                if span not in figures:
                    if scope is None:
                        figures[span] = CashFigures(0, 0, 0, 0)
                    else:
                        movements = self._dashboard_movements(cursor, span[0], span[1], scope, covered)
                        income, private, expense, transfers = (sum(row[column] for row in movements) for column in range(1, 5))
                        unbooked, count = self._liquidity_unbooked(cursor, span[0], span[1], scope[0], covered)
                        figures[span] = CashFigures(income + private + expense, transfers, unbooked, count)
                cash[key] = figures[span]
        finally:
            conn.close()

        banks = bank_skr_numbers(self.fetch_accounts())
        bwa_report = build_report(year, month, variant, periods, rows, banks)
        return build_liquidity(year, month, variant, periods, rows, transfer_rows, bwa_report, banks, cash)

    def _coa_numbers(self, cursor) -> tuple[dict, dict]:
        """``(Kontonummer je COA-ID, Name je Kontonummer)`` aus ``ChartOfAccounts`` – eine Abfrage, rein lesend. Die Nummer ist ``None``, wenn sie keine ganze Zahl ist (``datev_keys.account_number``);
        tragen mehrere Konten dieselbe Nummer, gilt der Name des ersten (nach ID)."""
        coa_numbers: dict = {}
        names: dict = {}
        for coa_id, number, name in cursor.execute('SELECT ID, AccountNumber, Name FROM ChartOfAccounts ORDER BY ID').fetchall():
            number = datev_keys.account_number(number)
            coa_numbers[coa_id] = number
            if number is not None:
                names.setdefault(number, _name_text(name))
        return coa_numbers, names

    def _ustva_read(self, cursor, date_from: str, date_to: str) -> UstvaRead:
        """Die Sätze und Summen einer Voranmeldung für den Zeitraum ``date_from`` bis ``date_to`` – das Lesen von ``get_ustva`` und der Prüfseite für das Vorsteuer-Datum, in einer
        festen Zahl von Abfragen (nie eine je Satz). Rein lesend. Die Sätze (``UstvaRead.entries``, ``db.ustva.UstvaEntry`` mit Vorsteuer-Datum und Herkunft, ``db.ustva.input_tax_date``):
        die der EÜR (``_euer_entries`` ohne Kontofilter – es zählt das Datum der Bankbewegung bzw. der Kassenbuchung) und fünf Ergänzungen, damit nichts still fehlt: (a) Kinder einer
        Bankbewegung im Zeitraum, deren eigenes Datum außerhalb liegt, (b) eigenständige Sätze ohne Bankbewegung, die die EÜR nicht liest – außer der Forderung einer Rechnung (Debitor
        und Wartekonto auf den zwei Seiten, ``datev_keys.is_receivable_row``) und der Gegenbuchung ihrer Stornorechnung: Sie bewegen kein Geld, die Steuer entsteht erst mit der
        Zahlung –, und (e) Sätze mit Vorsteuer (``db.ustva.is_input_tax_entry``), die die EÜR in diesem Zeitraum nicht liest – weder ihr Datum noch das ihrer Bankbewegung liegt im
        Zeitraum –, deren Vorsteuer-Datum aber im Zeitraum liegt: ein Kind einer Bankbewegung auf einem eigenen Konto oder ein eigenständiger Satz, den die EÜR (Sektionen 2 und 2b,
        ``_euer_cash_scope``) in seinem Zeitraum liest (Quelle ``SOURCE_INPUT_DATE``). Das Vorsteuer-Datum eines Satzes kommt aus dem gesetzten Datum (``BookingTaxDates``, ganz gelesen)
        und den Daten seiner Belege und der Belege seiner Bankbewegung (``BookingDocuments`` mit einer der Arten ``db.ustva.DOCUMENT_RELATIONS``, in EINER Abfrage über die Kandidaten
        ``_USTVA_CANDIDATES``); ein eigenständiger Satz ohne Kasse (b) zählt nie nach seinem Vorsteuer-Datum. Dazu die Namen der Konten und die Summen der EÜR für die Abstimmung (ohne
        die Sätze, die sie nicht summieren kann)."""
        from .input_tax_dates import read_input_tax_dates
        from .ustva import (DOCUMENT_RELATIONS, SOURCE_EUER, SOURCE_INPUT_DATE, SOURCE_OTHER_DATE, SOURCE_STANDALONE, WAITING_NUMBERS, document_dates_of, in_period,
                            is_input_tax_entry)
        scan = self._euer_entries(cursor, date_from, date_to)                                  # ohne Kontofilter, wie /euer
        # ``_euer_totals`` rechnet nur mit Zahlen: Ein Satz, dessen Betrag, Steuerbetrag oder Steuersatz Text ist (per SQL-Konsole schreibbar), brächte es zum
        # Absturz, wie ``get_euer_data``. Er fehlt nur in der Gegenrechnung mit der EÜR und steht in der Voranmeldung: bei Text als Betrag oder Steuerbetrag
        # unter „Betrag nicht lesbar“, bei Text als Steuersatz wie ein Satz ohne Steuersatz (``tax_without_rate`` bzw. ``zero_rate``).
        summable = {booking_id: entry for booking_id, entry in scan.entries.items()
                    if all(isinstance(value, (int, float)) and math.isfinite(value) for value in (entry.amount, entry.tax_amount, entry.tax_rate))}
        euer = self._euer_totals(cursor, scan._replace(entries=summable))

        coa_numbers, names = self._coa_numbers(cursor)

        # Das Vorsteuer-Datum: das gesetzte (die ganze, kleine Tabelle) und die Daten der Belege je Kandidat – ``own``: die Belege des Satzes, ``parent``: die seiner Bankbewegung
        set_dates = read_input_tax_dates(cursor)
        window = {'first': date_from, 'last': date_to, 'receipt': DOCUMENT_RELATIONS[0], 'invoice': DOCUMENT_RELATIONS[1]}
        own: dict = {}
        parent: dict = {}
        for booking_id, of_parent, raw in cursor.execute(_USTVA_DOCUMENTS, window).fetchall():
            (parent if of_parent else own).setdefault(booking_id, []).append(_document_day(raw))

        def entry_of(booking_id, entry: EuerEntry, source: str):
            return _ustva_entry(booking_id, entry, source, scan, coa_numbers, set_dates.get(booking_id), document_dates_of(own.get(booking_id, ()), parent.get(booking_id, ())))

        entries = [entry_of(booking_id, entry, SOURCE_EUER) for booking_id, entry in scan.entries.items()]
        columns = "e.ID, e.Amount, e.COA_ID, e.CounterCOA_ID, COALESCE(e.TaxAmount, 0), COALESCE(e.TaxRate, 0), e.EntryForm, {parent}, e.DateBooking"
        # (a) Kinder einer Bankbewegung im Zeitraum mit eigenem Datum außerhalb: dieselbe Auswahl wie Sektion 1 der EÜR, nur mit getauschten Daten
        for booking_id, *values in cursor.execute(
                f"SELECT {columns.format(parent='p.DateBooking')} FROM Bookings e JOIN Bookings p ON p.ID = e.ParentBooking_ID "
                "WHERE +e.BookingType = 'entry' AND p.Account_ID IN (SELECT ID FROM Accounts) AND p.DateBooking BETWEEN ? AND ? "
                "AND NOT (e.DateBooking BETWEEN ? AND ?) AND (e.Status IS NULL OR e.Status != 'resolved') ORDER BY e.ID",
                [date_from, date_to, date_from, date_to]).fetchall():
            entries.append(entry_of(booking_id, EuerEntry(*values, 0), SOURCE_OTHER_DATE))
        # (b) eigenständige Sätze im Zeitraum, die die EÜR nicht liest
        for booking_id, *values in cursor.execute(
                f"SELECT {columns.format(parent='NULL')} FROM Bookings e "
                "WHERE +e.BookingType = 'entry' AND +e.ParentBooking_ID IS NULL AND e.DateBooking BETWEEN ? AND ? "
                "AND (e.Status IS NULL OR e.Status != 'resolved') ORDER BY e.ID", [date_from, date_to]).fetchall():
            if booking_id in scan.entries:
                continue
            entry = _ustva_entry(booking_id, EuerEntry(*values, 0), SOURCE_STANDALONE, scan, coa_numbers)
            if not datev_keys.is_receivable_row(entry.form, entry.coa_number, entry.counter_number, WAITING_NUMBERS):
                entries.append(entry)
        # (e) Sätze mit Vorsteuer, deren Vorsteuer-Datum im Zeitraum liegt, die die EÜR hier aber nicht liest
        cash = scan.cash
        read_ids = {entry.booking_id for entry in entries}
        for booking_id, *values, bank_child, standalone, account_id, depreciation_linked in cursor.execute(_USTVA_MOVED, window).fetchall():
            if booking_id in read_ids:
                continue
            if not _read_for_input_date(cash, values[1], values[2], account_id, depreciation_linked, bank_child, standalone):
                continue
            entry = entry_of(booking_id, EuerEntry(*values, 0), SOURCE_INPUT_DATE)
            if is_input_tax_entry(entry) and in_period(entry.input_date, date_from, date_to):
                entries.append(entry)
        return UstvaRead(entries, names, euer, set_dates)

    def get_ustva(self, year: int, month: int, kind: str):
        """Umsatzsteuer-Voranmeldung für einen Monat oder ein Quartal (``db.ustva.UstvaReport``): die Kennzahlen 81, 86, 66 und 83 aus den Sätzen von ``_ustva_read`` – denselben wie die
        EÜR (``_euer_entries`` ohne Kontofilter: Erlöse zählen mit dem Datum der Bankbewegung bzw. der Kassenbuchung) und Ergänzungen, damit nichts still fehlt: (a) Kinder einer
        Bankbewegung im Zeitraum, deren eigenes Datum außerhalb liegt, (b) eigenständige Sätze ohne Bankbewegung, die die EÜR nicht liest, und (e) Sätze mit Vorsteuer, deren
        Vorsteuer-Datum im Zeitraum liegt, die die EÜR hier aber nicht liest – die Vorsteuer zählt nach dem Vorsteuer-Datum (``db.ustva.input_tax_date``), nicht nach der Zahlung –, dazu
        (c) Bankbewegungen ohne Satz (``_liquidity_unbooked``, nur gezählt) und (d) Bankbewegungen, deren Sätze nicht ihren Betrag ergeben (``_susa_unbalanced`` über den Zeitraum, nur
        gezählt). Wohin ein Satz gehört, steht in ``db.ustva.assign``; die Abstimmung nimmt Umsatzsteuer und Vorsteuer aus ``_euer_totals``. Rein lesend.

        ``ValueError`` wie ``db.ustva.ustva_period``: Jahr außerhalb von 1 bis 9999, Monat außerhalb von 1 bis 12, unbekannte Art oder ein Quartal, dessen
        Monat nicht 3, 6, 9 oder 12 ist."""
        from .ustva import build_ustva, ustva_period
        date_from, date_to = ustva_period(year, month, kind)
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            read = self._ustva_read(cursor, date_from, date_to)
            # (c) Bankbewegungen ohne Satz, die kein Übertrag deckt
            scope = self._dashboard_scope(cursor, None)
            unbooked = self._liquidity_unbooked(cursor, date_from, date_to, scope[0]) if scope else (0, 0)
            # (d) Bankbewegungen, deren Sätze nicht ihren Betrag ergeben: dieselbe Auswahl und Regel wie ``find_unbalanced_splits`` über den Zeitraum
            unbalanced_count, unbalanced_amount = self._susa_unbalanced(cursor, date_to, _SUSA_MAX_MINOR, date_from)
        finally:
            conn.close()
        return build_ustva(year, month, kind, read.entries, read.names, read.euer.vat_minor, read.euer.input_tax_minor, unbooked, (unbalanced_amount, unbalanced_count))

    def _booking_texts(self, cursor, booking_ids) -> dict:
        """``{Buchungs-ID: (Buchungstext, Beleg-Nr.)}`` der Buchungen ``booking_ids`` – in Blöcken zu ``_ID_CHUNK``, rein lesend. Gelesen als BLOB und als Text gelesen (``_name_text``): Die Spalten
        können per SQL-Konsole jeden Wert tragen, und ein Text, der kein UTF-8 ist, ließe sonst schon das Lesen mit einem Fehler scheitern."""
        ids = list(booking_ids)
        found: dict = {}
        for start in range(0, len(ids), _ID_CHUNK):
            block = ids[start:start + _ID_CHUNK]
            for booking_id, text, number in cursor.execute(
                    f"SELECT ID, CAST(Text AS BLOB), CAST(DocumentNumber AS BLOB) FROM Bookings WHERE ID IN ({','.join('?' * len(block))})", block).fetchall():
                found[booking_id] = (_name_text(text), _name_text(number))
        return found

    def _set_date_rows(self, cursor, set_dates: dict, names: dict, coa_numbers: dict) -> list:
        """Die Sätze mit gesetztem Vorsteuer-Datum (``set_dates``: ``{Buchungs-ID: Datum}``, ``UstvaRead.set_dates``), die die Voranmeldung in keinem Zeitraum nach diesem Datum zählt, als
        ``db.ustva.SetDateRow`` mit dem Grund (``db.ustva.idle_reason``) – über alle Zeiträume, in einer Anweisung je ``_ID_CHUNK`` Sätze. Das sind alle, die ``_ustva_read`` nie als Satz mit Vorsteuer
        in Kennzahl 66 oder einem Grund der Vorsteuer liefert: keine Vorsteuer, ``resolved``, an einer Bankbewegung ohne eigenes Konto, eigenständig ohne Kasse (die Regel, welche Sätze die Voranmeldung
        nach dem Datum liest, steht in ``_read_for_input_date`` – dieselbe wie in ``_ustva_read``) und – nur über die SQL-Konsole möglich – eine Zeile an einer Bankbewegung. Ein Datum ohne Satz in
        ``Bookings`` kommt nicht vor (``ON DELETE CASCADE``). Rein lesend."""
        from .ustva import SOURCE_INPUT_DATE, SOURCE_STANDALONE, set_date_row
        ids = sorted(set_dates)
        if not ids:
            return []
        scan = EuerScan({}, self._get_payment_coa_ids(cursor), self._get_asset_coa_ids(cursor), self._get_pl_coa_ids(cursor), EuerCashScope(set(), []))
        cash = self._euer_cash_scope(cursor, cursor.execute('SELECT ID, SKRAccount, IsCash FROM Accounts').fetchall(), True)
        rows = []
        for start in range(0, len(ids), _ID_CHUNK):
            block = ids[start:start + _ID_CHUNK]
            for booking_id, *values, book_type, status, standalone, bank_child, account_id, depreciation_linked, text, number in cursor.execute(
                    "SELECT e.ID, e.Amount, e.COA_ID, e.CounterCOA_ID, COALESCE(e.TaxAmount, 0), COALESCE(e.TaxRate, 0), e.EntryForm, p.DateBooking, e.DateBooking, e.BookingType, e.Status, "
                    "e.ParentBooking_ID IS NULL, COALESCE(p.Account_ID IN (SELECT ID FROM Accounts), 0), e.Account_ID, EXISTS (SELECT 1 FROM AssetDepreciations d WHERE d.Booking_ID = e.ID), "
                    "CAST(e.Text AS BLOB), CAST(e.DocumentNumber AS BLOB) FROM Bookings e LEFT JOIN Bookings p ON p.ID = e.ParentBooking_ID "
                    f"WHERE e.ID IN ({','.join('?' * len(block))})", block).fetchall():
                read = _read_for_input_date(cash, values[1], values[2], account_id, depreciation_linked, bank_child, standalone)
                section = 3 if standalone and depreciation_linked and not read else 0                  # wie ``_euer_entries``: ein Satz des AfA-Plans ohne Bank und Kasse ist keine Zahlung
                entry = _ustva_entry(booking_id, EuerEntry(*values, section, *values[3:5]), SOURCE_INPUT_DATE if read else SOURCE_STANDALONE, scan, coa_numbers, set_dates[booking_id])
                row = set_date_row(entry, names, _name_text(text), _name_text(number), resolved=status == 'resolved', parent_without_account=not standalone and not bank_child,
                                   not_an_entry=book_type != 'entry')
                if row is not None:
                    rows.append(row)
        return rows

    def get_input_tax_review(self, year: int, month: int, kind: str, all_rows: bool = False):
        """Die Seite für das Vorsteuer-Datum zu einem Monat oder Quartal (``db.ustva.InputTaxReview``): die Sätze mit Vorsteuer, die die Voranmeldung dieses Zeitraums liest (``_ustva_read`` – dieselben
        Sätze mit demselben Vorsteuer-Datum und derselben Herkunft wie ``get_ustva``), samt ihrem Buchungstext und ihrer Beleg-Nr. (EINE Abfrage für die gezeigten Sätze). Ohne ``all_rows`` nur die, die
        zu prüfen sind (``db.ustva.needs_review``): die Zahlung liegt in einem anderen Zeitraum als das Vorsteuer-Datum, das Datum ist gesetzt, oder ein vorhandenes Belegdatum galt nicht; mit ``all_rows`` alle. Ein Satz,
        dessen Vorsteuer-Datum außerhalb des Zeitraums liegt und den der Zeitraum auch sonst nicht liest, steht hier nicht – er steht im Zeitraum seiner Zahlung unter ``input_other_period`` und in dem seines
        Datums in Kennzahl 66. Dazu, über alle Zeiträume, die Sätze mit gesetztem Datum, das derzeit nichts bewirkt (``_set_date_rows``; höchstens ``db.ustva.SET_ROWS_MAX``). Rein lesend.

        ``ValueError`` wie ``db.ustva.ustva_period``: Jahr außerhalb von 1 bis 9999, Monat außerhalb von 1 bis 12, unbekannte Art oder ein Quartal, dessen Monat nicht 3, 6, 9 oder 12 ist."""
        from .ustva import build_input_tax_review, select_review_entries, ustva_period
        date_from, date_to = ustva_period(year, month, kind)
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            read = self._ustva_read(cursor, date_from, date_to)
            shown, total = select_review_entries(read.entries, kind, all_rows)
            texts = self._booking_texts(cursor, [entry.booking_id for entry in shown])
            coa_numbers, names = self._coa_numbers(cursor)
            set_rows = self._set_date_rows(cursor, read.set_dates, names, coa_numbers)
        finally:
            conn.close()
        return build_input_tax_review(year, month, kind, all_rows, shown, total, read.names, texts, set_rows)

    def _susa_unbalanced(self, cursor, end: str, bound: int, start: str = '0000-01-01'):
        """Die Bankbewegungen von ``start`` bis ``end`` (ohne ``start`` von Anfang an), deren Buchungssätze nicht ihren Betrag ergeben – dieselbe Regel und
        dieselbe Auswahl wie ``find_unbalanced_splits(start, end)`` (Wirkung ``matching.bank_effect``), nur mit lesbaren Beträgen: ``find_unbalanced_splits``
        bricht mit einem Fehler ab, sobald ein Betrag unter einer Bankbewegung Text ist (per SQL-Konsole schreibbar); die Liste und die Voranmeldung sollen an
        so einem Bestand nicht scheitern, der Betrag steht unter „nicht lesbar“. Returns ``(Zahl, Summe der Reste ohne Vorzeichen in Minor Units)``."""
        bank_coa_ids = self._get_bank_coa_ids(cursor)
        account_coas = self._account_coa_sets(cursor)
        cursor.execute('''
            SELECT p.ID, p.Amount, p.Account_ID, e.Amount, e.COA_ID, e.CounterCOA_ID, e.EntryForm
            FROM Bookings p
            JOIN Bookings e ON e.ParentBooking_ID = p.ID
            WHERE p.BookingType = 'bank'
              AND p.ID IN (
                  SELECT b.ID FROM Bookings b WHERE +b.BookingType = 'bank' AND b.DateBooking BETWEEN ? AND ?
                  UNION
                  SELECT c.ParentBooking_ID FROM Bookings c WHERE c.ParentBooking_ID IS NOT NULL AND c.DateBooking BETWEEN ? AND ?
              )
              AND typeof(p.Amount) = 'integer' AND p.Amount BETWEEN ? AND ?
              AND typeof(e.Amount) = 'integer' AND e.Amount BETWEEN ? AND ?
        ''', [start, end, start, end, -bound, bound, -bound, bound])
        amounts, children = {}, {}
        for bank_id, amount, account_id, child_amount, coa, counter, form in cursor.fetchall():
            amounts[bank_id] = amount
            children.setdefault(bank_id, (account_coas.get(account_id), []))[1].append((form, child_amount, coa, counter))
        sums = {}
        for bank_id, (parent_coas, entries) in children.items():                 # wie ``find_unbalanced_splits``, samt Geldtransit
            transit = settled_transit_coa_ids(entries, parent_coas, bank_coa_ids)
            sums[bank_id] = sum(bank_effect(form, child_amount, coa, counter, parent_coas, bank_coa_ids, transit)
                                for form, child_amount, coa, counter in entries)
        rests = [abs(amount - sums[bank_id]) for bank_id, amount in amounts.items() if amount != sums[bank_id]]
        return len(rests), sum(rests)

    def _susa_context(self, cursor, waiting):
        """Was die Buchungsregel der Summen- und Saldenliste nachschlägt (``db.susa.SusaContext``), gelesen über ``cursor`` – im Stand seiner
        Verbindung, also auch in einer laufenden Transaktion. ``waiting`` sind die Nummern der Wartekonten (``get_waiting_account_numbers``; der
        Aufrufer liest sie vorher, die Methode öffnet eine eigene Verbindung).

        Returns ``(context, names, accounts)``: ``names`` ist ``{Kontonummer: (Name, ist ein Bankkonto ohne Zeile im Kontenrahmen)}``,
        ``accounts`` die eigenen Konten als ``(ID, Name, IsCash, SKR-Nummer oder None)``."""
        from .susa import TAX_INPUT, TAX_VAT, SusaContext
        liquid = frozenset(self._get_payment_coa_ids(cursor))
        coa_numbers, names = {}, {}
        for coa_id, number, name in cursor.execute('SELECT ID, AccountNumber, Name FROM ChartOfAccounts ORDER BY ID').fetchall():
            number = datev_keys.account_number(number)
            coa_numbers[coa_id] = number
            if number is not None:
                names.setdefault(number, (_name_text(name), False))
        accounts = [(account_id, _name_text(name), is_cash, datev_keys.account_number(skr))
                    for account_id, name, is_cash, skr in cursor.execute('SELECT ID, Name, IsCash, SKRAccount FROM Accounts').fetchall()]
        account_numbers = {account_id: number for account_id, _name, _cash, number in accounts}
        for _id, name, _cash, number in accounts:
            if number is not None:
                names.setdefault(number, (name, True))                  # ein Bankkonto ohne Zeile im Kontenrahmen
        # Die Steuerkonten der Stammdaten für Sätze außerhalb von 19, 16, 7 und 5 % – als Kontonummern, denn die Liste bucht nach Nummern
        directory = self._report_tax_accounts(cursor)
        tax_accounts = {tax_type: {pct: coa_numbers[coa_id] for pct, coa_id in by_rate.items() if coa_numbers.get(coa_id) is not None}
                        for tax_type, by_rate in ((TAX_VAT, directory.vat), (TAX_INPUT, directory.input))}
        return SusaContext(liquid, coa_numbers, account_numbers, waiting, tax_accounts), names, accounts

    def _yearly_movements(self, cursor, context, coa_ids, number, until, skip_sql='', skip_params=()) -> YearlyMovements:
        """Soll minus Haben je Kalenderjahr auf dem Konto ``number`` – aus den Sätzen bis ``until`` (ISO-Datum, gehört dazu), die eine der
        Kontenrahmen-Zeilen ``coa_ids`` als Konto oder Gegenkonto tragen. Gelesen und gebucht wie in ``get_susa`` (dieselben Zeilen des Exports,
        ``db.susa.book_group``), nur ist der Zeitraum das Jahr des Satzes; die wenigen Sätze kommen einzeln. ``skip_sql`` (ein ``AND …`` über
        den Alias ``e``, mit ``skip_params``) nimmt Sätze aus.

        Für ein Konto, auf das nur über Konto oder Gegenkonto gebucht wird: kein eigenes Zahlungskonto, kein Steuerkonto, kein Wartekonto –
        das prüft der Aufrufer.

        Returns ``YearlyMovements``: ``by_year`` ist ``{Jahr: Minor Units}`` (Jahre ohne Bewegung fehlen). ``unreadable`` zählt die Sätze auf
        diesen Zeilen (jedes Datums), die die Liste nicht bucht: Datum kein Kalendertag, Betrag oder Steuerbetrag keine ganze Zahl bis 10^15
        Minor Units, keine Buchungsart, Betrag 0 mit Steuerbetrag, Umbuchung unbekannter Richtung (``legacy_mirror``, nur bis ``until``).
        ``tax_unclear`` zählt die Sätze (jedes Datums), deren Steuer die Liste anders bucht, als der Export des Buchungsstapels sie ausweist
        (``db.susa.tax_as_exported``): Auf dem Konto stünde dort ein anderer Betrag als hier."""
        from .susa import LEGACY_MIRROR, GroupRow, Tally, book_group, tax_as_exported
        coa_ids = list(coa_ids)
        marks = ','.join('?' * len(coa_ids))
        touching = f'(e.COA_ID IN ({marks}) OR e.CounterCOA_ID IN ({marks}))'
        entry_date = _SUSA_DATE_OK.format(a='e.')
        amount_ok = ("typeof(e.Amount) = 'integer' AND e.Amount BETWEEN ? AND ? "
                     "AND (e.TaxAmount IS NULL OR (typeof(e.TaxAmount) = 'integer' AND e.TaxAmount BETWEEN ? AND ?))")
        bounds = [-_SUSA_MAX_MINOR, _SUSA_MAX_MINOR, -_SUSA_MAX_MINOR, _SUSA_MAX_MINOR]
        not_read = f'(e.BookingType IS NULL OR NOT ({entry_date} AND {amount_ok}) OR (e.Amount = 0 AND COALESCE(e.TaxAmount, 0) <> 0))'
        unreadable = cursor.execute(
            f"SELECT COALESCE(SUM({not_read}), 0) FROM Bookings e WHERE {touching} AND (e.BookingType IS NULL OR e.BookingType != 'bank') {skip_sql}",
            [*bounds, *coa_ids, *coa_ids, *skip_params]).fetchone()[0]
        # Erst die wenigen Sätze auf diesen Zeilen (eine Unterabfrage, einmal gerechnet), dann die Prüfung von Datum und Betrag: Sonst prüft
        # SQLite das Datum jedes Satzes im Bestand
        chosen = f'e.ID IN (SELECT t.ID FROM Bookings t WHERE t.COA_ID IN ({marks}) OR t.CounterCOA_ID IN ({marks}))'
        rows = cursor.execute(
            "SELECT e.EntryForm, e.COA_ID, e.CounterCOA_ID, e.Amount, e.TaxRate, COALESCE(e.TaxAmount, 0), e.DateBooking, p.Account_ID, e.DatevKey "
            "FROM Bookings e LEFT JOIN Bookings p ON p.ID = e.ParentBooking_ID AND p.BookingType = 'bank' "
            f"WHERE {chosen} AND e.BookingType != 'bank' AND {entry_date} AND e.Amount <> 0 AND {amount_ok} {skip_sql} ORDER BY e.ID",
            [*coa_ids, *coa_ids, *bounds, *skip_params]).fetchall()
        tally, tax_unclear = Tally(), 0
        for form, coa_id, counter_id, amount, rate, tax, day, parent, stored_key in rows:
            row = GroupRow(form, coa_id, counter_id, amount > 0, rate, day[:4], parent, 1, amount, tax)
            if not tax_as_exported(context, row, day, stored_key):
                tax_unclear += 1
            if day <= until:
                book_group(tally, context, row)
        unreadable += sum(notice.count for notice in tally.notices() if notice.key == LEGACY_MIRROR)
        movements = {int(bucket): posting.soll - posting.haben for bucket, posting in tally.postings() if posting.key == number}
        return YearlyMovements({year: amount for year, amount in movements.items() if amount}, unreadable, tax_unclear)

    def get_susa(self, year: int, month: int):
        """Summen- und Saldenliste bis zum Ende eines Monats (``db.susa.SusaReport``). Rein lesend: Sie stempelt nichts (kein ``DateTax``) und
        schreibt nichts.

        Gelesen werden dieselben Zeilen wie im Export des Buchungsstapels (``accounts.LEDGER_ROWS_WHERE``: alle Sätze außer den Bankbewegungen
        bis zum Monatsende, auch die der Vorjahre – sie bilden den Anfangssaldo), ohne die Eingangs-Sätze gepaarter Überträge, die der Export
        weglässt (``matching.settle_transfers``): Der Ausgangs-Satz bucht beide Bankseiten. Form, Soll und Haben und die Art liest
        ``db.susa.book_group`` mit denselben Funktionen wie der Export. Dazu kommen die Bankbewegungen ohne Buchungssatz, die kein Übertrag deckt:
        Das Bankkonto steht gegen „Nicht kontiert“, sonst stimmte es nicht mit dem Kontoauszug.

        Die Sätze werden in SQL nach dem gruppiert, was ihre Lesart bestimmt (Form, Konten, Richtung des Betrags und der Steuer, Steuersatz,
        Zeitraum, Konto der Bankbewegung), und je Gruppe einmal gebucht – die Regel ist linear, die Summen sind die der einzelnen Sätze. Eine
        Zeile je Satz in Python wäre bei 200 000 Buchungen deutlich langsamer; reicht eine Summe über die 64 Bit von SQLite hinaus, rechnet
        ``_sum_groups`` sie in Python. Nichts fällt still weg: Was sich nicht buchen lässt – ein Betrag, der keine ganze Zahl bis 10^15 Minor
        Units ist, ein Datum, das kein Kalendertag als Text ``JJJJ-MM-TT`` ist (``_SUSA_DATE_OK``; es fehlt in jedem Monat), eine Zeile ohne
        Buchungsart, ein Satz mit Betrag 0 und einem Steuerbetrag – wird gezählt (Hinweise); dazu die Sätze, die gebucht sind, aber den Abgleich
        der Bankkonten verschieben (ein anderes Datum als die Bankbewegung über das Monatsende, ein anderes eigenes Konto als das der Bewegung).
        Eine Zeile mit einer anderen Buchungsart als ``entry`` und ``bank`` liest der Export wie einen Satz, und so bucht sie die Liste.

        Der Steuerbetrag zu einem Satz außerhalb von 19, 16, 7 und 5 % steht auf dem Umsatzsteuer- bzw. Vorsteuerkonto, das ein Eintrag der Steuersätze dafür nennt
        (``_report_tax_accounts``: der Stand der Stammdaten von jetzt, auch für frühere Monate), sonst auf „Steuer ohne Steuerkonto“. Der Export für das Steuerbüro kennt
        diese Konten nicht.

        ``ValueError`` bei einem Monat außerhalb von 1 bis 12 oder einem Jahr außerhalb von 1 bis 9999."""
        from . import datev_keys
        from .accounts import LEDGER_ROWS_WHERE
        from .bwa import bwa_periods
        from .susa import (BAD_DATE, CHILD_OTHER_PERIOD, DOUBTFUL, NOT_POSTED, NOT_READABLE, TAX_INPUT, TAX_VAT, UNBALANCED, UNBOOKED,
                           UNBOOKED_NO_NUMBER, UNKNOWN_TYPE, ZERO_AMOUNT_TAX, BankCheck, GroupRow, Posting, SusaContext, Tally, book_group,
                           build_susa)
        if not (isinstance(year, int) and isinstance(month, int) and 1 <= month <= 12 and 1 <= year <= 9999):
            raise ValueError(f'Ungültiger Zeitraum: Jahr {year!r}, Monat {month!r}')
        month_start, end = bwa_periods(year, month)['month']
        year_start = f'{year:04d}-01-01'
        bound = _SUSA_MAX_MINOR
        window = LEDGER_ROWS_WHERE.format(a='e.')
        entry_date, parent_date, bank_date = (_SUSA_DATE_OK.format(a=alias) for alias in ('e.', 'p.', 'b.'))
        amount_ok = ("typeof(e.Amount) = 'integer' AND e.Amount BETWEEN ? AND ? "
                     "AND (e.TaxAmount IS NULL OR (typeof(e.TaxAmount) = 'integer' AND e.TaxAmount BETWEEN ? AND ?))")
        bounds = [-bound, bound, -bound, bound]
        readable_amount = "CASE WHEN typeof(Amount) = 'integer' AND Amount BETWEEN ? AND ? THEN ABS(Amount) ELSE 0 END"
        waiting = tuple(self.get_waiting_account_numbers())
        tally = Tally()

        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            context, names, accounts = self._susa_context(cursor, waiting)
            account_numbers = context.account_numbers
            settlement = self._settle_stock(cursor)

            def read_groups(extra='', extra_params=()):
                """Die Sätze bis zum Monatsende, gruppiert nach dem, was ihre Lesart bestimmt (Eingabe von ``book_group``)."""
                keys = ('e.EntryForm', 'e.COA_ID', 'e.CounterCOA_ID', 'e.Amount > 0', 'e.TaxRate',
                        "CASE WHEN e.DateBooking < ? THEN 'prior' WHEN e.DateBooking < ? THEN 'year' ELSE 'month' END",
                        'p.Account_ID',
                        'CASE WHEN COALESCE(e.TaxAmount, 0) > 0 THEN 1 WHEN COALESCE(e.TaxAmount, 0) < 0 THEN -1 ELSE 0 END')
                tail = (f"FROM Bookings e LEFT JOIN Bookings p ON p.ID = e.ParentBooking_ID AND p.BookingType = 'bank' "
                        f"WHERE {window} AND {entry_date} AND e.Amount <> 0 AND {amount_ok} {extra}")
                found = _sum_groups(cursor, keys, ('e.Amount', 'COALESCE(e.TaxAmount, 0)'), tail,
                                    [year_start, month_start, '', end, *bounds, *extra_params])
                return [GroupRow(form, coa_id, counter_id, bool(inflow), rate, bucket, parent, count, amount, tax)
                        for form, coa_id, counter_id, inflow, rate, bucket, parent, _tax_side, count, amount, tax in found]

            for row in read_groups():
                book_group(tally, context, row)
            # Die Eingangs-Sätze gepaarter Überträge: mitgelesen, also wieder abziehen (dieselbe Gruppierung, nur diese Sätze)
            omitted = sorted(settlement.omitted)
            for start in range(0, len(omitted), _ID_CHUNK):
                chunk = omitted[start:start + _ID_CHUNK]
                for row in read_groups(f"AND e.ID IN ({','.join('?' * len(chunk))})", chunk):
                    book_group(tally, context, row, sign=-1)

            # ── Was sich nicht buchen lässt, wird gezählt ────────────────────────
            # Nicht lesbar: ein Betrag oder Steuerbetrag, der keine ganze Zahl bis 10^15 ist (Zeilen mit gültigem Datum bis zum Monatsende)
            unreadable = cursor.execute(
                f'SELECT COUNT(*) FROM Bookings e WHERE {window} AND {entry_date} AND NOT ({amount_ok})', ['', end, *bounds]).fetchone()[0]
            unreadable += cursor.execute(
                f"SELECT COUNT(*) FROM Bookings b WHERE b.BookingType = 'bank' AND b.DateBooking >= '' AND b.DateBooking <= ? AND {bank_date} "
                "AND NOT (typeof(b.Amount) = 'integer' AND b.Amount BETWEEN ? AND ?)", [end, -bound, bound]).fetchone()[0]
            tally.notice(NOT_READABLE, unreadable)
            # Kein Kalendertag als Datum: in keinem Monat zu finden, also ohne Fenster – jede Buchungsart, auch die Bankbewegungen (eine Zeile
            # ohne Buchungsart steht nur unter ``unknown_type``, jede Zeile in genau einem Hinweis)
            ((count, amount),) = _sum_groups(cursor, (), (readable_amount,),
                                             f"FROM Bookings WHERE BookingType IS NOT NULL AND NOT {_SUSA_DATE_OK.format(a='')}", [-bound, bound])
            tally.notice(BAD_DATE, count, amount)
            # Ohne Buchungsart: kein Satz und keine Bankbewegung – ``BookingType != 'bank'`` trifft NULL nicht, der Export liest die Zeile nie
            ((count, amount),) = _sum_groups(cursor, (), (readable_amount,), 'FROM Bookings WHERE BookingType IS NULL', [-bound, bound])
            tally.notice(UNKNOWN_TYPE, count, amount)
            # Betrag 0 mit Steuerbetrag: ohne Betrag gibt es keine Seite zu buchen, die Einnahmenüberschussrechnung zählt die Steuer
            ((count, amount),) = _sum_groups(
                cursor, (), ('ABS(e.TaxAmount)',),
                f'FROM Bookings e WHERE {window} AND {entry_date} AND e.Amount = 0 AND {amount_ok} AND COALESCE(e.TaxAmount, 0) <> 0',
                ['', end, *bounds])
            tally.notice(ZERO_AMOUNT_TAX, count, amount)

            # ── Bankbewegungen ohne Buchungssatz: das Bankkonto gegen „Nicht kontiert“ ──
            unbooked = incoming = outgoing = 0
            for bank_id, date, amount, account_id in cursor.execute(
                    "SELECT b.ID, b.DateBooking, b.Amount, b.Account_ID FROM Bookings b "
                    f"WHERE b.BookingType = 'bank' AND b.DateBooking >= '' AND b.DateBooking <= ? AND {bank_date} AND b.Amount <> 0 "
                    "AND NOT EXISTS (SELECT 1 FROM Bookings c WHERE c.ParentBooking_ID = b.ID)", (end,)).fetchall():
                if bank_id in settlement.covered:
                    continue                                                  # die Gegenseite eines Übertrags bucht sie schon
                if isinstance(amount, bool) or not isinstance(amount, int) or not -bound <= amount <= bound:
                    continue                                                  # als nicht lesbar schon gezählt
                number = account_numbers.get(account_id)
                if number is None:
                    tally.notice(UNBOOKED_NO_NUMBER, 1, abs(amount))
                    continue
                period = 'prior' if date < year_start else 'year' if date < month_start else 'month'
                tally.post(period, Posting(number, max(amount, 0), max(-amount, 0)))
                tally.post(period, Posting(NOT_POSTED, max(-amount, 0), max(amount, 0)))
                unbooked += 1
                incoming += max(amount, 0)
                outgoing += max(-amount, 0)
            tally.notice(UNBOOKED, unbooked, 0, incoming, outgoing)

            first_day, last_day = datetime.date(year, 1, 1), datetime.date.fromisoformat(end)
            tally.notice(DOUBTFUL, sum(1 for entry in settlement.doubtful.values() if first_day <= entry.day <= last_day))
            # Die Summe aller Bankbewegungen bis zum Monatsende, wie sie der Kontoauszug zeigt: Auch eine Bewegung, deren Datum als Text vor dem
            # Monatsende sortiert, ohne ein Kalendertag zu sein, zählt mit – fehlt sie in der Liste (``bad_date``), steht die Abweichung hier
            movements = {account: total for account, _count, total in _sum_groups(
                cursor, ('Account_ID',), ('Amount',),
                "FROM Bookings WHERE BookingType = 'bank' AND DateBooking >= '' AND DateBooking <= ? "
                "AND typeof(Amount) = 'integer' AND Amount BETWEEN ? AND ?", [end, -bound, bound])}
            tally.notice(UNBALANCED, *self._susa_unbalanced(cursor, end, bound))
            # Sätze, die gebucht sind und den Abgleich der Bankkonten trotzdem verschieben: Satz und Bankbewegung auf verschiedenen Seiten des
            # Monatsendes (nur einer von beiden zählt bis dahin) – das andere eigene Konto meldet ``db.susa.book_group``
            ((count, amount),) = _sum_groups(
                cursor, (), ('ABS(e.Amount)',),
                "FROM Bookings e JOIN Bookings p ON p.ID = e.ParentBooking_ID AND p.BookingType = 'bank' "
                "WHERE e.BookingType != 'bank' AND ((e.DateBooking <= ?) <> (p.DateBooking <= ?)) "
                f"AND e.Amount <> 0 AND {amount_ok} AND {entry_date} AND {parent_date}", [end, end, *bounds])
            tally.notice(CHILD_OTHER_PERIOD, count, amount)
        finally:
            conn.close()

        report = build_susa(year, month, tally.postings(), names, tally.notices(), [], [])

        # Der Abgleich mit den Bankbewegungen: je eigenem Bankkonto (keine Kasse) mit eigener SKR-Nummer der Endsaldo der Liste gegen die Summe
        # aller Bankbewegungen bis zum Monatsende
        closing = {account.number: account.closing for group in report.groups for account in group.accounts if account.number is not None}
        holders = Counter(number for _id, _name, _cash, number in accounts if number is not None)
        for account_id, name, is_cash, number in sorted(accounts, key=lambda item: (item[3] is None, item[3] or 0, item[1])):
            if is_cash == 1:
                continue
            if number is None or holders[number] > 1:
                report.bank_skipped.append(name)
            else:
                report.bank_checks.append(BankCheck(name, number, closing.get(number, 0), movements.get(account_id, 0)))
        return report