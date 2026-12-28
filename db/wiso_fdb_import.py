# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: Import aus der WISO-Mein-Büro-Datenbank.

Gegenstück zu :mod:`db.wiso_import` (CSV/Text), aber aus der Firebird-Datei
selbst. Der Unterschied ist nicht die Menge, sondern die Genauigkeit: die
Datenbank nennt mit ``ACCOUNTINGID`` ausdrücklich, welche Teilbuchungen
zusammengehören. Sie landet in ``Bookings.SourceGroup`` und ersetzt dort das
Raten über Beleg-Nr. und Datum.

Das Lesen der Datei erledigt :mod:`importers.wiso_fdb`; hier steht nur die
Abbildung auf ``Bookings``, ``Assets`` und ``AssetDepreciations``.

CSV-Import und Datenbank-Import lassen sich nacheinander benutzen. Grundsatz: Was
der CSV-Import schon angelegt hat (``entry`` ohne ``SourceGroup``), übernimmt dieser
Import nur, wenn es nach Schlüssel (Beleg-Nr., Datum, Konto, Betrag) **und Text**
derselbe Satz ist und das Gegenkonto nicht widerspricht – die Buchung bekommt die
``SourceGroup`` und wird nicht ein zweites Mal angelegt. Im Zweifel legt er neu an
und meldet ähnliche vorhandene Buchungen als möglicherweise doppelt (Regeln:
:meth:`WisoFdbImportMixin._insert_wiso_bookings`).

Dasselbe gilt für Buchungen, die WISO selbst neu angelegt hat (neue ``ACCOUNTINGID`` bei sonst
gleichem Inhalt): Der Import erkennt sie an Datum, Konten, Steuersatz, Betrag und Beleg-Nr. wieder,
hängt die vorhandene Zeile auf die neue Quellgruppe um und meldet, was von früheren Importen übrig
bleibt (verwaiste Zeilen). Er ist für einen leeren Bestand und für EINE WISO-Datenbank je Bestand
gedacht (:meth:`WisoFdbImportMixin.wiso_import_stock`).
"""
import itertools
import os
import traceback
from collections import Counter, defaultdict, deque, namedtuple

from db.accounts import iban_key as _iban_key, valid_iban as _valid_iban
from db.contacts import ContactRefused
from db.core import coa_id
from db.datev_keys import is_no_key, percent
from db.invoice_payments import PAYMENT_MARK, settled_sql
from db.matching import (
    FORM_MIRROR_COA, FORM_MIRROR_LEGACY, LEGACY_CASH_NUMBERS, LEGACY_CASH_RANGE, MIRROR_FORMS,
    depreciation_effect, is_bank_effective,
)
from db.wiso_assets import (
    APP_ASSETS_SQL, ASSET_WITHOUT_DATE, DEFAULT_LIFE, DEFAULT_NAME, AppAsset, asset_replaced, depreciation_after_sale, equal_assets,
    equal_assets_left, inventory_number, match_assets, merge_asset, number_taken, replaced_assets, sold_only_in_app)
from db.wiso_invoices import (INVOICE_FAILED, INVOICE_UNREADABLE, customer_other_in_app, customer_twice, customer_without_number, due_date,
                              gross_minor, invoice_fields, invoice_label, invoice_other_in_app, invoice_twice, item_fields, readable_amounts)
from db.wiso_payments import (INVOICE_TWICE, Link, SourcePayment, Split, come_back, other_invoices, overbooked, payment_beside, payment_of_other,
                              payment_overbooked, payment_shared, payment_stray, per_booking, plan_payments, same_amount, split_bookings, strays)
from money import FACTOR, PAID_RESIDUE, format_de, from_minor, to_minor

#: uBuchhaltung rechnet in SKR04.
SKR04 = 4

#: So viele übernommene und so viele möglicherweise doppelte Buchungen nennt das
#: Ergebnis einzeln; die Zähler zählen alle.
MAX_ADOPTED_ROWS = 500

#: So viele Fälle „AfA schon in der App gebucht“ nennt das Ergebnis einzeln
#: (``depreciation_conflict_rows``); ``depreciation_conflicts`` zählt alle.
MAX_CONFLICT_ROWS = 100

#: So viele Unterkonten von Zahlungskonten nennt das Ergebnis (``liquid_subaccounts``).
MAX_LIQUID_SUBACCOUNTS = 50

#: So viele verwaiste Zeilen (Sätze eines früheren Imports, die so nicht mehr in der WISO-Datenbank stehen)
#: nennt das Ergebnis einzeln (``orphaned_rows``); ``orphaned_rows_count`` zählt alle.
MAX_ORPHANED_ROWS = 50

#: So viele Sätze eines in der App schon gebuchten Kontoumsatzes nennt das Ergebnis einzeln (``bank_booked_in_app_rows``); ``bank_booked_in_app``
#: zählt alle.
MAX_BOOKED_IN_APP_ROWS = 50

#: Kontoumsätze der Quelle (``_insert_wiso_bank_movements``, ``_create_wiso_bank_accounts``): der SKR04-Bereich der Bankkonten – nur dort legt der
#: Import ein fehlendes Zahlungskonto an –, die größte Länge eines Namens (Zahlungskonto, Bank, Kategorie) und die eines Textes an der Bewegung
#: (Verwendungszweck, Empfänger).
BANK_ACCOUNT_RANGE = (1800, 1899)
#: Zahlungskonten ohne Bank, die der Import anlegt, wenn sie fehlen: das Verrechnungskonto – und sein Name ohne Bezeichnung der Quelle.
CLEARING_ACCOUNT_NUMBERS = frozenset({1460})
CLEARING_ACCOUNT_NAME = 'Verrechnungskonto'
MAX_ACCOUNT_NAME = 120
MAX_BANK_TEXT = 2000
#: Der Vermerk einer Bankbewegung, die der Import aus einem Kontoumsatz angelegt hat (Alias ``s`` auf ``BookingSources``): die Nummer des Umsatzes,
#: weder Zeitpunkt noch Stapeltext. Ein Buchungssatz, den die App später zu einer Bewegung gemacht hat, trägt den Vermerk eines Satzes und zählt nicht.
_OWN_MOVEMENT_MARK = 's.SourceRow IS NOT NULL AND s.Stamp IS NULL AND s.StackText IS NULL'
#: Die in der App gebuchten Kontoumsätze: die Nummer des Umsatzes in der Quelle und je ein Buchungssatz unter seiner Bewegung, der nicht aus der Quelle
#: stammt – von Hand, aus der Zuordnung einer Rechnung oder aus einem Textexport. Ein Satz der Quelle trägt ihre Gruppe oder ihren Vermerk
_LINES_BOOKED_IN_APP_SQL = (f"SELECT s.SourceRow, c.ID FROM BookingSources s JOIN Bookings b ON b.ID = s.Booking_ID "
                            f"JOIN Bookings c ON c.ParentBooking_ID = b.ID WHERE b.BookingType = 'bank' AND {_OWN_MOVEMENT_MARK} "
                            "AND c.BookingType = 'entry' AND COALESCE(c.SourceGroup, '') = '' "
                            "AND NOT EXISTS (SELECT 1 FROM BookingSources n WHERE n.Booking_ID = c.ID)")
_ENTRIES_ON_NUMBER_SQL = ("SELECT COUNT(*) FROM Bookings b WHERE b.BookingType = 'entry' "
                          "AND (b.COA_ID IN (SELECT ID FROM ChartOfAccounts WHERE AccountNumber = ?) "
                          "OR b.CounterCOA_ID IN (SELECT ID FROM ChartOfAccounts WHERE AccountNumber = ?))")


#: Sätze mit einer leeren Kontoseite (``entry`` ohne Quellgruppe, ohne Zahlungskonto, kein automatischer Spiegel – auch als Kind einer Bewegung): der
#: Bestand eines früheren Imports, der ein Konto nicht kannte, oder von Hand; dieselbe Menge wie die Kandidaten der Übernahme (``_insert_wiso_bookings``).
_OPEN_SIDE_SQL = ("SELECT COUNT(*) FROM Bookings WHERE BookingType = 'entry' AND COALESCE(SourceGroup, '') = '' AND Account_ID IS NULL "
                  "AND COALESCE(AutoMirror, 0) = 0 AND (COA_ID IS NULL OR CounterCOA_ID IS NULL)")
#: Der feste Satz, mit dem der Import abbricht, wenn sich der Bestand zwischen Planen und Schreiben geändert hat
STOCK_CHANGED = 'Der Bestand hat sich während des Imports geändert – bitte den Import wiederholen.'


class StockChanged(RuntimeError):
    """Der Bestand hat sich zwischen dem Planen und dem Schreiben eines Imports so geändert, dass der Plan nicht mehr gilt: Der Import bricht ab,
    bevor er Buchungen schreibt (fester Text, kein Wert aus dem Bestand)."""


def _skr_number(value):
    """Eine SKR-Nummer aus ``Accounts.SKRAccount`` als ganze Zahl – auch, wenn sie als Text aus Ziffern gespeichert ist; sonst ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit() and len(value.strip()) <= 9:
        return int(value.strip()) or None
    return None


#: Die festen Sätze der Fehlerliste ``errors`` und der ``payment_warnings`` des Ergebnisses: Eine Zeile nennt nie den Text einer
#: Ausnahme oder einen Pfad (der volle Fehler steht im Server-Log). Klartext kommt nur aus eigenen Klassen (``OdsError``,
#: ``ContactRefused``).
FILE_UNREADABLE = 'Die Datei ließ sich nicht lesen – Einzelheiten stehen im Server-Log.'
CUSTOMER_FAILED = 'Der Kunde ließ sich nicht übernehmen – Einzelheiten stehen im Server-Log.'
PAYMENT_FAILED = 'Die Zahlung ließ sich nicht zuordnen – Einzelheiten stehen im Server-Log.'


def _unreadable_line(path, exc):
    """Die Zeile der Fehlerliste zu einer Datei, die sich nicht lesen ließ: ``<Dateiname>: <Grund>`` – der Name genau einmal, nie
    der Pfad. Den Grund nennt nur ``OdsError`` mit seinem eigenen Text (``importers/wiso_fdb/ods.py`` beginnt ihn selbst mit dem
    Pfad der Datei, ``<Pfad>: keine Firebird-Datei``); jede andere Ausnahme – ``OSError`` mit Pfad, Lese- und Dekodierfehler –
    bekommt ``FILE_UNREADABLE``. Aufzurufen aus dem ``except``-Zweig: Der volle Fehler geht ins Server-Log."""
    from importers.wiso_fdb import OdsError

    name = os.path.basename(path)
    if isinstance(exc, OdsError):
        reason = str(exc).removeprefix(path + ': ')
        return f'{name}: {reason}'
    traceback.print_exc()
    return f'{name}: {FILE_UNREADABLE}'


#: Die Durchgänge, in denen ein Satz mit unbekannter Quellgruppe seine verwaiste Zeile sucht, in dieser Reihenfolge:
#: ``(Beleg-Nr., Text, umgekehrter Betrag)``. **Immer** nötig sind gleiches Datum, Konto und Gegenkonto (leer = leer) und
#: der gleiche Steuersatz (``_same_rate``) – ein anderer Satz ist nie ein Treffer. Beleg-Nr.: ``same`` gleich und nicht leer,
#: ``none`` beide ohne, ``added`` die Zeile ohne und der Satz mit (in WISO nachgetragen). Text: ``same`` gleich (bei ``none``
#: und ``added`` zusätzlich nicht leer), ``any`` egal – der gleiche Text geht in seinem eigenen Durchgang vor. Betrag: der
#: gleiche mit Vorzeichen; erst danach, nur für den Altbestand, der umgekehrte (Zeile der Form ``mirror_legacy`` mit −Betrag,
#: und nur, wo die Datei selbst keinen Satz mit dem Betrag der Zeile hat). Kein Rückfall auf den Absolutbetrag sonst.
_REGROUP_PASSES = (
    ('same', 'same', False), ('same', 'any', False), ('none', 'same', False), ('added', 'same', False),
    ('same', 'same', True), ('same', 'any', True), ('none', 'same', True), ('added', 'same', True),
)

#: Die AfA eines Planjahrs ist in der App gebucht: Es gibt die Buchung, an die
#: ``AssetDepreciations.Booking_ID`` zeigt (``Database.book_depreciation``). Der Import
#: schreibt kein ``Booking_ID``. Festes SQL-Stück, kein Wert.
_APP_BOOKED_SQL = ('EXISTS (SELECT 1 FROM Bookings b '
                   'WHERE b.ID = AssetDepreciations.Booking_ID)')

#: Ein Planjahr, dessen AfA-Satz in den Büchern steht, ist gebucht – ein Jahr, das die App selbst
#: gebucht hat, bleibt unberührt. Der gebuchte Betrag ist der des Satzes **in den Büchern** (Parameter 1),
#: nicht der Planwert aus WISO. Festes SQL-Stück, kein Wert.
_PLAN_BOOKED_SQL = ("UPDATE AssetDepreciations SET Status = 'booked', DepreciationAmount = ? "
                    f"WHERE Asset_ID = ? AND Year = ? AND Status = 'planned' AND NOT {_APP_BOOKED_SQL}")

#: Eine Planzeile ``booked``, deren Betrag vom Betrag der Bücher abweicht (Bestand aus einem Import bis 2.2.5 trägt
#: den Planwert aus WISO), bekommt den Betrag der Bücher – nur wenn er abweicht, und nie bei einem von der App
#: gebuchten Jahr. Festes SQL-Stück, kein Wert.
_PLAN_ADJUST_SQL = ("UPDATE AssetDepreciations SET DepreciationAmount = ? "
                    f"WHERE Asset_ID = ? AND Year = ? AND Status = 'booked' AND DepreciationAmount <> ? "
                    f"AND NOT {_APP_BOOKED_SQL}")

#: Eine WISO-Anlage und ihre Anlage in der App (:meth:`_link_assets`): ``asset_id`` (``None``: es gibt
#: keine), ``name`` (Bezeichnung, sonst Inventarnummer), ``years`` – ihre Planjahre als
#: ``{Jahr: (Status, von der App gebucht)}`` – und ``sold``: das Jahr ihres Verkaufs, wenn nur die App ihn kennt.
_AssetLink = namedtuple('_AssetLink', 'name asset_id years sold', defaults=(None,))
#: Zu einer WISO-Anlage gibt es keine Anlage in der App (oder der Satz nennt eine Anlage, die BAS_INVENTORY nicht führt).
_NO_ASSET = _AssetLink('', None, {})

#: Eine Buchung des CSV-Imports als Kandidat; Beleg-Nr. und Text sind für den
#: Vergleich schon aufbereitet (Leerraum zusammengefasst, Text ohne Groß-/Kleinschreibung),
#: ``shown`` ist der gespeicherte Text, ``form`` die gespeicherte Form (``Bookings.EntryForm``),
#: ``rate``/``tax_amount`` der gespeicherte Steuersatz und -betrag, ``key`` der gespeicherte BU-Schlüssel.
_CsvRow = namedtuple('_CsvRow', 'id doc counter text shown form rate tax_amount key')

#: Die Buchungen des CSV-Imports, die ein Satz der Datenbank übernehmen kann. Festes SQL-Stück, kein Wert.
_CSV_ROWS_SQL = ("BookingType = 'entry' AND COALESCE(SourceGroup, '') = '' AND COALESCE(AutoMirror, 0) = 0 "
                 "AND Account_ID IS NULL")

#: Buchungssätze mit der Nummer aus dem Vermerk der Quelle (Spalte 9) und der Beleg-Nr. (10), davor die Reihenfolge, die ``claim`` in
#: ``_insert_wiso_bookings`` erwartet
_NOTED_ROWS_SQL = ("SELECT b.ID, b.DateBooking, b.COA_ID, b.CounterCOA_ID, b.Amount, b.EntryForm, b.Text, b.TaxRate, b.DatevKey, s.SourceRow, b.DocumentNumber "
                   "FROM Bookings b LEFT JOIN BookingSources s ON s.Booking_ID = b.ID")

#: Ein Buchungssatz aus der Quelle, wie ihn die Zuordnung der Zahlungen braucht: ``source_row`` ist die Nummer aus dem Vermerk (``BookingSources``), ``by_app``:
#: Die App hat ihn für eine Zuordnung geschrieben, der Import hat ihn übernommen
_PaymentRow = namedtuple('_PaymentRow', 'booking_id parent minor coa counter group source_row by_app')

#: Die Sätze unter einer Bewegung in der Gegenrichtung, an denen keine Rechnung hängt und die nicht die App für eine Zuordnung geschrieben hat (Erstattung, Skonto)
_OPPOSITE_ROWS_SQL = ("SELECT k.ID, b.ID, k.Amount, k.COA_ID, k.CounterCOA_ID FROM Bookings k JOIN Bookings b ON b.ID = k.ParentBooking_ID "
                      f"WHERE k.BookingType = 'entry' AND k.Amount * b.Amount < 0 AND COALESCE(k.Status, '') <> '{PAYMENT_MARK}' "
                      "AND k.ID NOT IN (SELECT BookingID FROM InvoicePayments)")
#: Alle Zuordnungen des Bestands (``wiso_payments.Link``), je mit dem Tag und dem Betrag ihrer Buchung und dem Kontoumsatz, dessen Bewegung sie ist, dazu die
#: Bewegung, unter der ein Satz steht. Ob die App sie geschrieben hat, sagen ihre Sätze unter der Bewegung (dieselbe Regel wie
#: ``InvoicePaymentsMixin._payment_children``)
_PAYMENT_LINKS_SQL = (f"SELECT p.ID, p.InvoiceID, p.BookingID, COALESCE(p.Amount, 0), {settled_sql('p')}, b.DateBooking, "
                      f"CASE WHEN b.BookingType = 'bank' AND {_OWN_MOVEMENT_MARK} THEN s.SourceRow END, COALESCE(b.Amount, 0), "
                      "EXISTS (SELECT 1 FROM Bookings k JOIN Invoices i ON i.InvoiceNumber = k.DocumentNumber WHERE k.ParentBooking_ID = p.BookingID "
                      f"AND i.ID = p.InvoiceID AND k.Status = '{PAYMENT_MARK}' AND COALESCE(k.SourceGroup, '') = ''), b.ParentBooking_ID "
                      "FROM InvoicePayments p LEFT JOIN Bookings b ON b.ID = p.BookingID LEFT JOIN BookingSources s ON s.Booking_ID = b.ID ORDER BY p.ID")

#: SKR04-Konten 1000–1099 (Vorräte): Ältere Versionen haben sie als Kasse gelesen.
STOCK_RANGE = LEGACY_CASH_NUMBERS


def _asset_name(asset):
    """Bezeichnung einer WISO-Anlage für Meldungen: ihr Text, sonst die Inventarnummer."""
    if asset.label:
        return asset.label
    return str(asset.number) if asset.number is not None else f'WISO-Anlage {asset.source_id}'


def _squash(value):
    """Leerraum zusammenfassen: „RE  12“ und „RE 12“ gelten als dieselbe Beleg-Nr."""
    return ' '.join((value or '').split())


def _comparable(value):
    """Text für den Vergleich: Leerraum zusammengefasst, Groß-/Kleinschreibung egal.

    Das Auslassungszeichen „…“ zählt als Leerraum: In der WISO-Datenbank ist es das Byte
    0x85, das als latin-1 gelesen ein Zeilentrenner (U+0085) ist und schon beim Lesen der
    Datenbank wie Leerraum behandelt wird – der Text kommt von dort ohne „…“ an."""
    value = (value or '').replace('\u2026', ' ').replace('\x85', ' ')
    return _squash(value).casefold()


def _as_csv_text(value):
    """Text eines Datenbank-Satzes in der Lesart der CSV – nur für den Vergleich.

    Die CSV wird als cp1252 gelesen, die WISO-Datenbank als latin-1: „€“, „–“, „…“ und
    andere Zeichen aus 0x80–0x9F kämen von dort als Steuerzeichen an und glichen nie dem
    Text der CSV-Zeile. Vor dem Zusammenfassen des Leerraums anwenden (U+0085 gälte
    sonst als Leerraum). Am gespeicherten Text ändert sich nichts; was sich nicht nach
    latin-1 kodieren lässt, bleibt, wie es ist.
    """
    value = value or ''
    try:
        return value.encode('latin-1').decode('cp1252', 'replace')
    except UnicodeEncodeError:
        return value


def _same_rate(stored, fresh) -> bool:
    """Trägt die Zeile der App denselben Steuersatz wie der Satz der WISO-Datenbank? Verglichen wird die Prozentzahl auf
    zwei Stellen (``datev_keys.percent``: 0.19 und 19 sind gleich); kein Satz und 0 % gelten als gleich. Nur dann darf der
    BU-Schlüssel des WISO-Satzes an die vorhandene Zeile: Er gehört zu dem Satz, für den WISO ihn geschrieben hat."""
    return percent(stored) == percent(fresh)


def _source_key(booking):
    """Der Wert für ``Bookings.DatevKey`` eines Satzes: sein BU-Schlüssel; sonst 0, wenn die Quelle ausdrücklich keinen nennt (``WisoBooking.key_absent``: Spalte da, Wert NULL)
    UND der Satz eine Gruppe der Quelle trägt; sonst ``None`` (der Export leitet ihn dann ab). Die 0 geht unter denselben Bedingungen an eine Zeile wie ein Schlüssel.

    Ohne Gruppe keine 0: Nur einen Satz bekannter Gruppe erkennt der nächste Lauf sicher wieder (``fill_datev_key``) und kann die 0 durch einen später genannten Schlüssel
    ersetzen – ein Satz ohne Gruppe liefe über die Übernahme, die eine 0 stehen ließe.

    Trägt die ZAHLUNG des Satzes einen Steuerschlüssel (``WisoBooking.payment_tax_key``), schreibt die Quelle einen BU-Schlüssel in den Stapel, auch ohne ihn am Satz zu speichern:
    für die gemessenen Paare aus Steuerschlüssel der Zahlung und Buchungsschlüssel des Satzes der feste Schlüssel (``importers.wiso_fdb.PAYMENT_KEY_TO_DATEV``); jedes andere Paar bleibt bei der 0."""
    if booking.datev_key is not None:
        return booking.datev_key
    if not (booking.key_absent and booking.group):
        return None
    if booking.payment_tax_key is None:
        return 0
    from importers.wiso_fdb import PAYMENT_KEY_RATE, PAYMENT_KEY_TO_DATEV          # hier, nicht oben: das Paket importiert ``db``
    # Die Zahlung des Satzes trägt einen Steuerschlüssel: Für die gemessenen Paare schreibt die Quelle einen BU-Schlüssel in den Stapel, auch
    # ohne ihn am Satz zu speichern. Jedes andere Paar schreibt sie ohne Schlüssel (ebenfalls gemessen) – es bleibt bei der 0.
    named = PAYMENT_KEY_TO_DATEV.get((booking.payment_tax_key, booking.posting_key), 0)
    # Der Schlüssel gehört zu einem Steuersatz: Trägt der Satz einen anderen (401 ohne 19 %, 490 mit Steuer), bleibt es bei der 0
    return named if named and percent(booking.tax_rate or 0) == PAYMENT_KEY_RATE[named] else 0


def _matching_row(rows, counter_coa, text, locked=False, fallback=False):
    """Die Zeile des CSV-Imports, die zu einem WISO-Satz passt – oder ``None``.

    ``rows`` haben schon dieselbe Beleg-Nr. und sind nach ID sortiert; ``text`` ist
    die Vergleichsform des WISO-Satzes. Der Text muss immer gleich und nicht leer
    sein – zwei leere Texte beweisen nichts. Dazu das Gegenkonto: gleich (beide
    bekannt) oder die Zeile hat keines. Ein anderes Gegenkonto passt nie. Gleiches
    Gegenkonto geht vor, dann die kleinste ID.

    ``locked`` (mehrdeutiger Schlüssel) und ``fallback`` (Ersatzsuche ohne Konto)
    lassen nur das gleiche Gegenkonto zu.
    """
    if not text:
        return None
    open_row = None
    for row in rows:
        if row.text != text:
            continue
        if row.counter is not None:
            if row.counter == counter_coa:
                return row
        elif open_row is None and not (locked or fallback):
            open_row = row
    return open_row


def _row_on_base_account(pool, booking, coa_map, coa, counter_coa, amount, text):
    """Die Zeile einer schon importierten Gruppe, die ein Import bis 2.2.4 für diesen Satz
    geschrieben hat – oder ``None``.

    Dem Unterkonto eines Satzes ordnet der Leser heute die SKR04-Nummer zu, die WISO zum Konto
    speichert (z. B. 6532); ein Import bis 2.2.4 hat die des Basiskontos genommen (6530).
    ``booking.legacy_account``/``legacy_counter_account`` nennen diese alte Nummer, wo sie abweicht.
    Gesucht wird die Zeile mit dem alten Konto bzw. Gegenkonto (die andere Seite gleich), gleichem
    Datum, gleichem |Betrag| und gleichem Text (``text`` in der Vergleichsform). Ein Basiskonto, das
    der Kontenrahmen nicht kennt, passt nie.
    """
    old_coa = coa if booking.legacy_account is None else coa_map.get(booking.legacy_account)
    old_counter = (counter_coa if booking.legacy_counter_account is None
                   else coa_map.get(booking.legacy_counter_account))
    if ((booking.legacy_account is not None and old_coa is None)
            or (booking.legacy_counter_account is not None and old_counter is None)):
        return None
    return next((row for row in pool
                 if row[1] == booking.date and row[2] == old_coa and row[3] == old_counter
                 and abs(row[4]) == abs(amount) and _comparable(_as_csv_text(row[6])) == text),
                None)


class WisoFdbImportMixin:
    """Buchungssätze und Anlagen aus einer ``.FDB``-Datei übernehmen."""

    def wiso_import_stock(self) -> dict:
        """Was der Import aus der WISO-Datenbank im Bestand vorfindet – rein lesend.

        ``bookings`` zählt alle Zeilen in ``Bookings``, ``wiso_rows`` die ``entry``-Zeilen mit nicht leerer
        ``SourceGroup`` (was ein früherer Import aus der WISO-Datenbank geschrieben hat). Der Import ist für einen leeren
        Bestand gedacht: Das Formular auf der Seite *Daten* und ``server.handlers.handle_wiso_fdb_import`` fragen danach und
        verlangen bei ``bookings`` > 0 eine ausdrückliche Bestätigung. :meth:`import_wiso_fdb` selbst prüft das nicht
        (Tests, Demodaten und Skripte rufen es direkt auf).
        """
        conn = self._get_connection()
        try:
            bookings, wiso_rows = conn.execute(
                "SELECT COUNT(*), COUNT(CASE WHEN BookingType = 'entry' AND COALESCE(SourceGroup, '') <> '' THEN 1 END) "
                "FROM Bookings").fetchone()
        finally:
            conn.close()
        return {'bookings': bookings, 'wiso_rows': wiso_rows}

    def import_wiso_fdb(self, path, standard_chart_path=None,
                        with_assets=True, with_invoices=True, today=None, on_booked=None) -> dict:
        """WISO-Mandantendatenbank importieren.

        Args:
            path: ``DB1.FDB`` des Mandanten.
            standard_chart_path: ``DB0.FDB`` – liefert Konten, die im
                Mandantenrahmen fehlen. Optional.
            with_assets: Anlagenverzeichnis samt AfA-Plan mitnehmen.
            with_invoices: Kunden und Ausgangsrechnungen samt Positionen
                mitnehmen. Die Kundennummern bleiben die aus WISO.
            today: Stichtag für vorausgeplante AfA – ein ISO-Datum oder ein ``date``,
                ohne Angabe der Tag des Imports (Ortsdatum). Ein AfA-Satz mit einem Datum
                **nach** dem Stichtag wird nie neu angelegt (siehe unten).
            on_booked: Wird gerufen, sobald die Buchungen geschrieben sind – scheitert danach etwas, sind
                vorhandene vielleicht schon ergänzt.

        Reihenfolge, damit jede Prüfung den Bestand vor diesem Lauf sieht: erst die
        Datenbank prüfen und lesen (``check``, ``read``), dann fehlende SKR04-Konten
        anlegen (nicht für künftige AfA-Sätze), dann die **Buchungen** schreiben
        (``_insert_wiso_bookings``): in einer schreibenden Transaktion (``BEGIN IMMEDIATE``), die
        zuerst die Anlagen der App und ihre Planjahre liest (``_link_assets``: welche Jahre die App
        selbst gebucht hat, welche geplant sind) – so schiebt sich kein ``book_depreciation`` einer
        anderen Anfrage dazwischen – und den Status der vorhandenen Planjahre mitführt. Erst danach
        die **Anlagen** samt AfA-Plan (``_insert_wiso_assets``, mit den Jahren, deren AfA-Satz in
        den Büchern steht), zuletzt Kunden und Rechnungen. Der Abgleich „AfA schon in der App
        gebucht“ steht deshalb vor dem Schreiben der Planzeilen dieses Laufs.

        Returns:
            dict mit ``imported``, ``skipped``, ``adopted`` (Buchungen aus dem
            CSV-Import, die wiedererkannt statt neu angelegt wurden),
            ``adopted_rows`` (davon die ersten 500 mit ``id``, ``date``,
            ``amount`` in Euro und dem ``text`` des WISO-Satzes),
            ``possible_duplicates_count`` (vorhandene Buchungen, die einem neu
            angelegten Satz in Datum, Konto und Betrag gleichen, aber nicht
            übernommen wurden – oder in allem außer dem eigenen Konto: Das Bankkonto
            kann in der App gewechselt haben), ``possible_duplicates`` (davon die ersten 500
            mit ``id``, ``date``, ``amount`` in Euro und ``text`` der vorhandenen
            Buchung), ``assets``, ``depreciations``, ``tax_rows_skipped``,
            ``memo_rows_skipped``, ``missing_coa`` und ``errors``. Dazu
            ``negative_gross`` (Sätze mit negativem Bruttobetrag und genau einer liquiden Seite:
            WISO schreibt den Bruttobetrag nicht negativ – Umkehrungen stehen als vertauschte
            Konten; der Zähler ist ein Wächter für Sätze außerhalb dieses Musters. Die Regel ist
            festgeschrieben: Bei genau einer liquiden Seite bestimmt die Geldbewegung das
            Vorzeichen),
            ``stock_range_accounts`` (Konten 1000–1099 in den Sätzen: ältere Versionen haben sie
            als Kasse gelesen; je Konto ``nummer``, ``bezeichnung``, ``anzahl`` der Sätze),
            ``legacy_mirrors`` (Spiegel der Datenbank, die als schon vorhandene Spiegel des
            Bestands wiedererkannt wurden: Sie stehen noch in der alten Lesart, ihre Form und
            ihr Betrag bleiben unverändert), ``legacy_stock_rows`` (Sätze auf Konten 1000–1099,
            die eine ältere Version aus dem CSV-Import mit ihrer Lesart – diese Konten als Kasse –
            gespeichert hat und die der Import übernimmt statt sie neu anzulegen) und
            ``form_conflicts_count``/``form_conflicts``
            (schon importierte Sätze, deren gespeicherte Form von der des frischen Imports
            abweicht: nur gemeldet, die ersten 500 mit ``id``, ``date``, ``amount``, ``text``,
            ``stored`` und ``fresh``).

            Satzversionen (seit 2.3.10): Der Leser nimmt je Satz den letzten **abgeschlossenen** Stand
            (``importers.wiso_fdb.ods``). War WISO beim Kopieren der Datei geöffnet oder wurde es nicht sauber
            beendet, zählt ``uncommitted_records`` die Sätze, deren oberste Version zu einem nicht abgeschlossenen Vorgang
            gehört (übernommen wurde ihr letzter abgeschlossener Stand, ein nie abgeschlossen angelegter Satz fehlt),
            ``unreadable_versions`` die Sätze, die sich nicht auf einen abgeschlossenen Stand zurückführen ließen (sie
            fehlen im Import – kein Blocker, der Import läuft weiter) und ``unknown_tx_state`` die Sätze, deren Vorgang sich
            nicht nachschlagen ließ (gelesen, wie sie in der Datei stehen). Mandanten- und Standarddatei sind zusammengezählt;
            die Zahlen stehen erst nach dem Lesen aller Tabellen fest.

            Grenzen des Lesers: Hält die Datei Daten außerhalb der Grenzen einer WISO-Datenbank (``importers.wiso_fdb.ods.OdsLimit``: Satz,
            Blob, Seitengröße), ist nichts gelesen und nichts geschrieben; das Ergebnis trägt ``unreadable`` und ``too_large``. Ebenso, wenn einer der
            Dateien Seiten fehlen, auf die sie verweist (``incomplete``), und wenn die zweite kein Standard-Kontenrahmen ist
            (``standard_unreadable``). ``cut_texts`` zählt Texte, die kürzer sind als ihre Länge (übernommen, soweit lesbar).

            Rechnungen und Kunden: ``invoices_refused`` und ``customers_refused`` nennen, was der Import nicht übernimmt, ``invoices_differ`` und
            ``customers_differ``, was unter derselben Nummer in der App anders steht (fertige Sätze, ``db/wiso_invoices.py``). ``accounts_filled``
            zählt schon importierte Sätze, deren leere Kontoseite dieser Lauf gefüllt hat, ``accounts_unclear`` die, bei denen das nicht sicher ging
            (:meth:`_insert_wiso_bookings`).

            Fehlerliste: Lässt sich die Datei nicht lesen, steht in ``errors`` EINE Zeile ``<Dateiname>: <Grund>`` (der Name einmal, nie
            der Pfad) und das Ergebnis trägt ``unreadable``. Den Grund nennt nur ``OdsError`` mit seinem Text; jede andere Ausnahme gibt
            ``FILE_UNREADABLE`` (ebenso ``CUSTOMER_FAILED`` für einen Kunden, der sich nicht übernehmen lässt, und ``PAYMENT_FAILED``
            für eine Zahlung, die sich nicht zuordnen lässt – nur ``ContactRefused`` nennt seinen Klartext): nie der Text einer
            Ausnahme, der volle Fehler steht im Server-Log.

            Neu angelegte Sätze (seit 2.3.2): Legt WISO die Buchungen eines Zeitraums neu an (nach einem
            DATEV-Export oder einer Korrektur), stehen sie mit **neuer** ``ACCOUNTINGID`` und sonst gleichem Inhalt in
            der Datenbank; die alte Quellgruppe gibt es dort nicht mehr. Der Import liest immer die **ganze** Datenbank:
            Eine **verwaiste Zeile** ist eine ``entry`` mit Quellgruppe, die in keinem Satz dieser Datei vorkommt (auch
            nicht in einem künftigen AfA-Satz). Jeder Satz mit **unbekannter** Quellgruppe bekommt – vor der Übernahme aus
            dem CSV-Import und vor dem Neuanlegen – eine verwaiste Zeile, wenn eine passt. Die Zuordnung steht fest, bevor
            die Buchungen geschrieben werden, und hängt nicht von der Reihenfolge der Sätze in der Datei ab (Durchgänge über
            alle Sätze in fester Ordnung nach ihrem Inhalt, jede Zeile höchstens einmal). Immer nötig: gleiches Datum, Konto,
            Gegenkonto (leer = leer) **und gleicher Steuersatz** – ein anderer Satz ist nie ein Treffer. Dann nacheinander:
            (1) gleicher Betrag mit Vorzeichen und gleiche, nicht leere Beleg-Nr., der Text darf abweichen
            (``regrouped_text_differs``; die Zeile mit gleichem Text geht vor); (2) gleicher Betrag, beide ohne Beleg-Nr.,
            gleicher, nicht leerer Text; (3) gleicher Betrag, die Zeile ohne Beleg-Nr., der Satz mit einer in WISO
            nachgetragenen, gleicher, nicht leerer Text (die Beleg-Nr. der Zeile bleibt leer); (4) nur Altbestand: eine Zeile
            der Form ``mirror_legacy`` mit dem umgekehrten Betrag, sonst wie (1) bis (3) und nur, wo die Datei selbst keinen
            Satz mit dem Betrag der Zeile hat. Einen Rückfall auf den Absolutbetrag gibt es sonst nicht. Ein Treffer ist
            **kein neuer Satz**: die Zeile bekommt nur die neue ``SourceGroup`` (``regrouped_rows``) und gilt für alles
            Weitere wie eine in ihrer bekannten Gruppe wiedererkannte Zeile. ``orphaned_rows_count`` zählt die verwaisten
            Zeilen, die danach übrig sind – in WISO gelöscht oder mit anderem Inhalt neu angelegt –, dazu die Zeilen ohne Quellgruppe,
            deren vermerkter Satz (``BookingSources.SourceRow``) fehlt oder nicht mehr zu ihnen passt; ``orphaned_rows`` nennt
            die ersten 50 (``id``, ``date``, ``amount`` in Euro, ``account``, ``counter_account`` als Kontonummern, ``text``;
            nach Datum und ID). Die Zeilen zählen in den Auswertungen weiter mit; gelöscht wird nichts. Eine Änderung innerhalb
            einer weiter bestehenden Buchungsgruppe (anderer Betrag, entfallene Teilbuchung) bemerkt der Import nicht: Die
            vorhandene Zeile bleibt, wie sie ist.

            BU-Schlüssel (``Bookings.DatevKey``, aus ``DATEVVATKEY``): Ein neuer Satz bekommt ihn, die Übernahme einer
            CSV-Buchung füllt ihn nur, wo er fehlt, und der Re-Import trägt ihn an einer wiedererkannten Zeile einer
            bekannten Quellgruppe nach – nur diese Spalte, nur wo sie leer ist, nur bei genauem Treffer
            (``datev_keys_filled`` zählt es). **An eine vorhandene Zeile geht er nur, wenn sie denselben Steuersatz trägt wie
            der WISO-Satz** (Prozentzahl, kein Satz = 0 %; bei der Übernahme gilt der Satz, den die Zeile nach der Übernahme
            trägt): Sonst bleibt ``DatevKey``, wie es ist – leer (der Export leitet ihn aus dem Satz der App ab) oder das Kennzeichen 0 –, und der Fall
            zählt in ``datev_key_rate_mismatches``. Nennt die Quelle ausdrücklich keinen Schlüssel (Spalte ``DATEVVATKEY`` da, Wert NULL), steht
            in ``DatevKey`` die 0 (Export: kein Schlüssel, keine Ableitung) – unter denselben Bedingungen wie ein Schlüssel
            (``datev_no_key_marked``; ``datev_key_rate_mismatches`` zählt nur echte Schlüssel). Zeitpunkt, Satznummer und Stapeltext der
            Quelle kommen je Satz nach ``BookingSources`` (neue, übernommene und wiedererkannte Sätze; ``sources_noted``, ein zweiter Lauf
            schreibt nichts); ``Bookings`` bleibt dabei, wie es ist. Der Privatanteil der Konten (``PRIVATEPERCENT``) geht nur an ein
            Konto der App ohne Anteil (``private_shares_set``, ``private_share_accounts``); ein abweichender Anteil bleibt und zählt in
            ``private_share_conflicts`` (``private_share_conflict_accounts``). ``datev_numbers_set`` ist 1, wenn Berater- und Mandantennummer aus
            ``SYS_FINACCSYSTEMS`` in die Stammdaten der eigenen Firma kamen (nur, wenn beide Felder dort leer waren, und erst
            nachdem die Buchungen geschrieben sind). Hat die WISO-Datenbank gültige Nummern, es gibt aber keine eigene Firma
            (als Unternehmen angelegt), steht in ``hints``, dass sie nicht übernommen wurden (ohne die Nummern selbst).

            Kontoumsätze: Führt die Datenbank die Umsätze der Bankkonten selbst (``WisoDatabase.bank_lines``), entstehen daraus die
            Bankbewegungen, und die Sätze hängen an ihnen – siehe :meth:`_insert_wiso_bank_movements` (``bank_movements`` …) und
            :meth:`_plan_wiso_bank_accounts`/:meth:`_create_wiso_bank_accounts` (``bank_accounts_created``). Ohne diese Tabellen ändert sich am
            Import nichts. ``bank_booked_in_app`` zählt die Sätze, die der Import nicht angelegt hat, weil die App ihren Kontoumsatz schon selbst
            gebucht hat (:meth:`_insert_wiso_bookings`), ``bank_booked_in_app_rows`` nennt die ersten 50 (``date``, ``amount`` in Euro, ``account``,
            ``counter_account`` als Kontonummern, ``text``).

            Unterkonten: ``subaccount_rows`` zählt Sätze, die ein Import bis 2.2.4 schon auf das
            **Basiskonto** geschrieben hat (z. B. 6530), während der Leser dem Unterkonto heute seine
            eigene, von WISO gespeicherte SKR04-Nummer gibt (z. B. 6532). Der Re-Import erkennt sie
            an der Quellgruppe wieder, legt keinen zweiten Satz an und ändert Konto, Betrag und Form
            nicht. ``liquid_subaccounts`` nennt Unterkonten eines Bank-, Kassen- oder
            Verrechnungskontos, die in der App kein Zahlungskonto sind (höchstens 50 mit ``nummer``,
            ``basis`` – das Zahlungskonto, unter dem ein Import bis 2.2.4 sie gelesen hat – und
            ``anzahl`` der Sätze): Deren Sätze werden als Umbuchung gelesen. Nur gemeldet.

            AfA: WISO schreibt den ganzen AfA-Plan sofort als Buchungssätze, auch für künftige Jahre.
            Der Leser liefert die Sätze nach dem Stichtag gekennzeichnet; der Import legt sie **nie**
            neu an, übernimmt sie nie aus einer CSV-Zeile und legt keine Konten für sie an
            (``future_depreciations_skipped`` zählt sie). Steht ein solcher Satz schon in den Büchern
            (Bestand aus einem Import bis 2.2.4: seine Quellgruppe ist bekannt, und eine Zeile der Gruppe
            gleicht ihm genau oder liegt, vom Nutzer geändert, im Planjahr), bleibt er unverändert und sein
            Jahr gilt als gebucht (``future_depreciations_kept`` zählt diese Sätze).

            **Der Status eines Planjahrs folgt der Buchung, nicht dem Datum:** ``booked``, wenn der
            AfA-Satz der Anlage für dieses Jahr in den Büchern steht (in diesem Lauf angelegt, aus dem
            CSV-Import übernommen oder als vorhandene Zeile seiner Gruppe wiedererkannt – auch ein
            künftiger), sonst ``planned`` – dann bucht die App das Jahr selbst (``depreciations`` zählt
            alle Planjahre dieses Laufs, ``depreciations_planned`` die, die danach ``planned`` sind).
            Ein geplantes Jahr, dessen Satz jetzt in den Büchern steht, wird ``booked`` (auch bei
            ``with_assets=False``). **Geänderter Satz:** Gleicht einem AfA-Satz einer bekannten Gruppe keine
            Zeile genau, hat die Gruppe aber eine freie Zeile mit einem Datum im Planjahr (gleich welcher
            Betrag, Tag oder welche Konten), hat der Nutzer ihn geändert: Er steht in den Büchern, das Jahr gilt
            als gebucht, es wird nichts angelegt (jede Zeile dient höchstens einem Satz; vorher bekommt jeder
            Satz seine genaue Zeile). **Nachtrag:** Hat die Gruppe für das Jahr keine Zeile und liegt der Satz
            nicht mehr in der Zukunft, wird er nur dann nachträglich angelegt, wenn die Anlage in der App
            eindeutig zugeordnet ist und ihre Planzeile dieses Jahres existiert und ``planned`` ist; sonst
            nie – ein Satz einer bekannten Gruppe wird nicht neu angelegt (der Nutzer kann ihn gelöscht
            haben). Hat die App ein Jahr schon selbst gebucht
            (``AssetDepreciations.Booking_ID``), bleibt die Planzeile ganz unverändert, und der AfA-Satz
            der Datenbank für dieses Jahr wird nicht angelegt: ``depreciation_conflicts`` zählt solche
            Anlage-Jahr-Fälle, ``depreciation_conflict_rows`` nennt die ersten 100 mit ``anlage``
            (Bezeichnung oder Inventarnummer) und ``jahr``. Am Abgleich nimmt nur eine Anlage teil, deren
            Inventarnummer in der WISO-Datenbank eindeutig ist (sonst steht eine
            Warnung in ``asset_warnings``). ``asset_warnings`` nennt auch, was ein weiterer Lauf an einer
            vorhandenen Anlage ersetzt und was in der App anders bleibt (:func:`db.wiso_assets.merge_asset`).
            ``depreciation_plan_mismatches`` zählt Anlagen, deren
            geplante Jahre die App um mehr als 1,00 € anders plant als WISO (Warnung in
            ``asset_warnings``): Beim Buchen gilt der Plan der App (``Database.depreciation_plan``:
            gebuchte Jahre bleiben, der Rest verteilt sich auf die Restnutzungsdauer).
            ``depreciation_rest_warnings`` zählt nicht abgegangene Anlagen, für die WISO kein Jahr mehr
            plant (alle Sätze stehen in den Büchern), die App aber noch ein offenes Jahr über 1,00 €
            (Warnung mit dem Restbuchwert in ``asset_warnings``). Zählt ein eingetragener Wert
            (``PURCHASEAMOUNTNET``) zusätzlich zu den Zahlungen zum Anschaffungswert, steht eine Warnung
            zur Zusammensetzung in ``asset_warnings``. Ein gebuchtes Jahr trägt den Betrag, den die Bücher
            für den Satz führen (die Wirkung auf das Anlagekonto: eine Korrektur mit vertauschten Konten
            mindert ihn); eine Planzeile ``booked`` ändert der Re-Import nicht – außer, dass der Buchungsschritt
            ihren Betrag an die Bücher angleicht, wenn er abweicht. Bestand aus
            einem Import bis 2.2.4 (künftige AfA-Buchungen mit Quellgruppe, Jahre ``booked``) bleibt
            unberührt.
        """
        from importers.wiso_fdb import OdsLimit, StandardChartError, WisoDatabase

        result = {'imported': 0, 'skipped': 0, 'adopted': 0, 'adopted_rows': [],
                  'possible_duplicates_count': 0, 'possible_duplicates': [],
                  'negative_gross': 0, 'stock_range_accounts': [], 'legacy_mirrors': 0,
                  'legacy_stock_rows': 0, 'subaccount_rows': 0,
                  'form_conflicts_count': 0, 'form_conflicts': [],
                  'regrouped_rows': 0, 'regrouped_text_differs': 0,
                  'orphaned_rows_count': 0, 'orphaned_rows': [],
                  'liquid_subaccounts': [], 'datev_keys_filled': 0, 'datev_key_rate_mismatches': 0,
                  'datev_no_key_marked': 0, 'sources_noted': 0,
                  'private_shares_set': 0, 'private_share_accounts': [],
                  'private_share_conflicts': 0, 'private_share_conflict_accounts': [],
                  'datev_numbers_set': 0,
                  'bank_accounts_created': [], 'bank_accounts_declined': [],
                  'bank_movements': 0, 'bank_movements_open': 0, 'bank_movements_known': 0,
                  'bank_movements_differ': 0, 'bank_entries_linked': 0, 'bank_entries_missing': 0, 'bank_unbalanced': 0,
                  'bank_lines_unusable': 0, 'bank_lines_booked': 0,
                  'bank_lines_unassigned': 0, 'bank_accounts_unassigned': [],
                  'bank_lines_blocked': 0, 'bank_accounts_blocked': [],
                  'bank_booked_in_app': 0, 'bank_booked_in_app_rows': [],
                  'assets': 0, 'depreciations': 0, 'depreciations_planned': 0,
                  'future_depreciations_skipped': 0, 'future_depreciations_kept': 0,
                  'depreciation_conflicts': 0, 'depreciation_conflict_rows': [],
                  'depreciation_plan_mismatches': 0, 'depreciation_rest_warnings': 0,
                  'tax_rows_skipped': 0,
                  'memo_rows_skipped': 0, 'missing_coa': {}, 'created_coa': {},
                  'unresolved_accounts': 0, 'blocker': [], 'hints': [],
                  'asset_warnings': [], 'customers': 0, 'invoices': 0,
                  'invoice_items': 0, 'invoices_skipped': 0, 'invoices_refused': [], 'invoices_differ': [],
                  'customers_refused': [], 'customers_differ': [], 'accounts_filled': 0, 'accounts_unclear': 0, 'cut_texts': 0,
                  'invoice_warnings': [], 'payments_linked': 0, 'payments_added': [],
                  'payment_warnings': [], 'errors': [], 'unreadable': False,
                  'uncommitted_records': 0, 'unreadable_versions': 0, 'unknown_tx_state': 0}
        try:
            wiso = WisoDatabase(path, standard_chart_path)
        except OdsLimit:
            return self._wiso_beyond_limits(result)
        except StandardChartError as exc:              # der angegebene Standard-Kontenrahmen ist keiner
            result['errors'].append(_unreadable_line(standard_chart_path, exc))
            result['unreadable'] = result['standard_unreadable'] = True
            return result
        except Exception as exc:                       # defekte/fremde Datei
            result['errors'].append(_unreadable_line(path, exc))
            result['unreadable'] = True                # nichts gelesen, nichts geschrieben
            return result

        with wiso:
            try:
                if wiso.missing_pages():               # schon die Systemtabellen: ``check`` nennte sonst Tabellen, die nur die Kopie nicht hat
                    return self._wiso_incomplete(result)
                blocker, hints = wiso.check()
                result['hints'] = hints
                if blocker:
                    result['blocker'] = blocker
                    result['errors'] += blocker
                    return result
                # Die Bankkonten der Quelle VOR dem Lesen der Buchungen planen: Die Zahlungskonten bestimmen Vorzeichen und Form der Sätze.
                # Angelegt werden sie erst, wenn alles gelesen ist – scheitert das Lesen, ist nichts geschrieben.
                planned_accounts, result['bank_accounts_declined'] = self._plan_wiso_bank_accounts(wiso.bank_accounts(), wiso.bank_lines())
                data = wiso.read(self._liquid_skr_accounts() | set(planned_accounts), today=today)
            except OdsLimit:
                return self._wiso_beyond_limits(result)
            except Exception:
                if not wiso.missing_pages():
                    raise
                traceback.print_exc()                  # was da steht, ließ sich nicht deuten – kein Wunder, wenn Seiten fehlen
            # Fehlt etwas, ist noch nichts geschrieben: Ein halber Bestand ließe sich später nicht überall ergänzen (Preis einer Anlage, Texte)
            if wiso.missing_pages():
                return self._wiso_incomplete(result)
            result['cut_texts'] = wiso.cut_texts()
            # Die Zahlen entstehen beim Lesen: erst jetzt, nachdem alle Tabellen gelesen sind
            versions = wiso.version_stats()
            result['uncommitted_records'] = versions['uncommitted']
            result['unreadable_versions'] = versions['unreadable']
            result['unknown_tx_state'] = versions['unknown']
            if data.datev_numbers_unreadable:
                result['hints'].append('Berater- und Mandantennummer ließen sich nicht aus der WISO-Datenbank lesen '
                                       '(Tabelle SYS_FINACCSYSTEMS) – bitte in den Stammdaten der eigenen Firma eintragen.')
            result['tax_rows_skipped'] = data.tax_rows_skipped
            result['memo_rows_skipped'] = data.memo_rows_skipped
            result['missing_coa'] = {
                number: {'anzahl': count,
                         'bezeichnung': data.unmapped_labels.get(number, '')}
                for number, count in sorted(data.unmapped_accounts.items(),
                                            key=lambda kv: -kv[1])}
            result['created_coa'] = self._create_missing_coa(data, planned_accounts)
            result['bank_accounts_created'] = self._create_wiso_bank_accounts(planned_accounts)
            self._fill_private_shares(data.chart, result)
            result['negative_gross'] = data.negative_gross
            result['liquid_subaccounts'] = data.liquid_subaccounts[:MAX_LIQUID_SUBACCOUNTS]
            result['stock_range_accounts'] = self._stock_range_accounts(data.bookings)
            placed = {}
            booked_amounts = self._insert_wiso_bookings(
                data.bookings, result, self._recipients_by_invoice(data), data.assets, placed)
            if on_booked:
                on_booked()
            self._insert_wiso_bank_movements(data, result, placed)
            if data.bank_unreadable:
                result['hints'].append('Die Kontoumsätze ließen sich nicht aus der Datenbank lesen – es wurden keine Bankbewegungen '
                                       'übernommen.')
            # Die Stammdaten erst, wenn die Buchungen geschrieben sind: Scheitert der Import, bleiben sie, wie sie waren
            result['datev_numbers_set'] = self._fill_datev_numbers(data.datev_numbers)
            if data.datev_numbers and not result['datev_numbers_set'] and not self._own_company_exists():
                result['hints'].append(
                    'Berater- und Mandantennummer stehen in der WISO-Datenbank, wurden aber nicht übernommen: '
                    'Es gibt noch keine eigene Firma (als Unternehmen angelegt). Bitte anlegen und den Import '
                    'wiederholen oder die Nummern dort eintragen.')
            if with_assets:
                self._insert_wiso_assets(data.assets, result, booked_amounts)
            if with_invoices:
                contacts = self._insert_wiso_customers(data.customers, result)
                self._insert_wiso_invoices(data, contacts, result)
        return result

    def wiso_import_counts(self) -> dict:
        """Wie viele Buchungen, Anlagen, Kontakte, Rechnungen und Konten der Bestand führt. Vor und nach einem Import verglichen sagt es, was ein
        abgebrochener schon geschrieben hat – seine eigenen Zähler gelten dann nicht (der letzte Schritt ist zurückgerollt)."""
        conn = self._get_connection()
        try:
            return {table: conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                    for table in ('Bookings', 'Assets', 'Contacts', 'Invoices', 'Accounts', 'ChartOfAccounts')}
        finally:
            conn.close()

    @staticmethod
    def _wiso_beyond_limits(result):
        """Die Datei hält Daten außerhalb der Grenzen einer WISO-Datenbank (``importers.wiso_fdb.ods.OdsLimit``): nichts ist gelesen, nichts
        geschrieben – ``unreadable`` und ``too_large``, ohne Pfad oder Wert aus der Datei."""
        result['unreadable'] = True
        result['too_large'] = True
        return result

    @staticmethod
    def _wiso_incomplete(result):
        """Einer der Dateien fehlen Seiten, auf die sie selbst verweist (``WisoDatabase.missing_pages``: eine abgebrochene Kopie, eine Kopie während
        WISO schrieb, eine beschädigte Datei): nichts geschrieben – ``unreadable`` und ``incomplete``."""
        result['unreadable'] = True
        result['incomplete'] = True
        return result

    def link_wiso_invoice_payments(self, path, standard_chart_path=None) -> dict:
        """Zahlungen den Rechnungen zuordnen – **nach** dem Auto-Abgleich.

        Eigener Schritt und nicht Teil von :meth:`import_wiso_fdb`, weil die
        Reihenfolge zählt: verknüpft werden soll die Bankbewegung, und die
        hängt erst nach ``link_bank_to_entries`` an den Buchungssätzen. Vorher
        aufgerufen, landet die Zahlung am Buchungssatz – nicht falsch, aber
        weniger nützlich, und ein zweiter Lauf korrigiert es nicht mehr.
        """
        from importers.wiso_fdb import WisoDatabase

        result = {'payments_linked': 0, 'payments_added': [], 'payment_warnings': [], 'errors': []}
        try:
            wiso = WisoDatabase(path, standard_chart_path)
        except Exception as exc:
            result['errors'].append(_unreadable_line(path, exc))
            return result
        with wiso:
            self._link_wiso_invoice_payments(wiso.read(self._liquid_skr_accounts()),
                                             result)
        return result

    # ------------------------------------------------------------------
    def _liquid_skr_accounts(self):
        """SKR-Nummern der eigenen Zahlungskonten – sie bestimmen das Vorzeichen."""
        conn = self._get_connection()
        try:
            rows = conn.execute(
                'SELECT SKRAccount FROM Accounts WHERE SKRAccount IS NOT NULL'
            ).fetchall()
        finally:
            conn.close()
        return {row[0] for row in rows}

    def _coa_map(self, cursor):
        cursor.execute('SELECT AccountNumber, ID FROM ChartOfAccounts')
        return {row[0]: row[1] for row in cursor.fetchall()}

    def _fill_datev_numbers(self, numbers):
        """Berater- und Mandantennummer aus der WISO-Datenbank (``(Beraternummer, Mandantennummer)``, beide gültig)
        in die Stammdaten der eigenen Firma – nur, wenn beide Felder dort leer sind: Eine eingetragene Nummer bleibt,
        und ohne eigene Firma (Unternehmen) passiert nichts. Returns 1, wenn sie übernommen wurden, sonst 0."""
        if not numbers:
            return 0
        sql = ("UPDATE CompanyDetails SET DatevConsultantNo = ?, DatevClientNo = ? WHERE ContactID = "
               "(SELECT c.ID FROM Contacts c JOIN CompanyDetails d ON d.ContactID = c.ID "
               "WHERE c.ContactType = 'own' ORDER BY c.ID LIMIT 1) "
               "AND COALESCE(DatevConsultantNo, '') = '' AND COALESCE(DatevClientNo, '') = ''")
        conn = self._get_connection()
        try:
            changed = conn.execute(sql, tuple(numbers)).rowcount > 0
            conn.commit()
        finally:
            conn.close()
        if changed:
            self._log_sql(sql, tuple(numbers), 'WISO-Datenbank-Import: DATEV-Berater- und Mandantennummer übernommen')
        return 1 if changed else 0

    def _fill_private_shares(self, chart, result):
        """Den Privatanteil der Konten der Quelle (``WisoAccount.private_percent``) an die SKR04-Konten der App – nur, wo das Konto keinen hat (NULL oder 0); ein vorhandener
        Anteil wird nie überschrieben. Nennen mehrere Konten der Quelle für dieselbe SKR04-Nummer verschiedene Anteile, oder trägt das Konto der App einen anderen, wird nichts
        geschrieben und die Nummer gezählt (``private_share_conflicts``, ``private_share_conflict_accounts``). ``private_shares_set`` zählt die gesetzten, ``private_share_accounts``
        nennt ihre Nummern (sortiert). Eigene Transaktion (``BEGIN IMMEDIATE``), das Replay-Log nach dem Commit."""
        wanted = {}
        for account in chart.values():
            if account.skr04 and account.private_percent:
                wanted.setdefault(account.skr04, set()).add(account.private_percent)
        if not wanted:
            return
        sql = ('UPDATE ChartOfAccounts SET PrivateSharePercent = ? WHERE Framework = ? AND AccountNumber = ? '
               'AND COALESCE(PrivateSharePercent, 0) = 0')
        conflicts = set()
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            cursor = tx.conn.cursor()
            for number in sorted(wanted):
                percents = wanted[number]
                if len(percents) > 1:
                    conflicts.add(number)
                    continue
                (percent_value,) = percents
                row = cursor.execute('SELECT PrivateSharePercent FROM ChartOfAccounts WHERE Framework = ? AND AccountNumber = ?',
                                     (SKR04, number)).fetchone()
                if row is None:
                    continue
                if row[0] in (None, 0):
                    params = (percent_value, SKR04, number)
                    cursor.execute(sql, params)
                    if cursor.rowcount > 0:
                        result['private_shares_set'] += 1
                        result['private_share_accounts'].append(number)
                        tx.log.append((sql, params, 'WISO-Datenbank-Import: Privatanteil am Konto übernommen'))
                elif row[0] != percent_value:
                    conflicts.add(number)
        result['private_share_conflicts'] = len(conflicts)
        result['private_share_conflict_accounts'] = sorted(conflicts)

    def _own_company_exists(self):
        """Gibt es eine eigene Firma mit ``CompanyDetails`` (Kontakt ``own``, als Unternehmen angelegt)? Nur dort stehen
        Berater- und Mandantennummer (``_fill_datev_numbers``): Ohne sie bleiben die Nummern der WISO-Datenbank
        ungenutzt, und der Import sagt es."""
        conn = self._get_connection()
        try:
            return conn.execute("SELECT 1 FROM Contacts c JOIN CompanyDetails d ON d.ContactID = c.ID "
                                "WHERE c.ContactType = 'own' LIMIT 1").fetchone() is not None
        finally:
            conn.close()

    def _stock_range_accounts(self, bookings):
        """Konten 1000–1099 (SKR04: Vorräte) in den Sätzen: ``[{'nummer', 'bezeichnung',
        'anzahl'}]`` nach Nummer. Ältere Versionen haben sie als Kasse gelesen – ein Satz
        darauf kann eine Kasse meinen. Die Bezeichnung steht im Kontenrahmen (nach
        ``_create_missing_coa``)."""
        counts = {}
        for booking in bookings:
            if booking.future_depreciation:
                continue                     # kommt nicht in die Bücher
            for number in {booking.account, booking.counter_account}:
                if number in STOCK_RANGE:
                    counts[number] = counts.get(number, 0) + 1
        if not counts:
            return []
        conn = self._get_connection()
        try:
            names = dict(conn.execute(
                'SELECT AccountNumber, Name FROM ChartOfAccounts WHERE AccountNumber BETWEEN ? AND ?',
                (LEGACY_CASH_RANGE[0], LEGACY_CASH_RANGE[1])).fetchall())
        finally:
            conn.close()
        return [{'nummer': number, 'bezeichnung': names.get(number, ''), 'anzahl': count}
                for number, count in sorted(counts.items())]

    def _create_missing_coa(self, data, bank_accounts=()):
        """SKR04-Konten anlegen, die der eigene Kontenrahmen noch nicht kennt – auch die Sachkonten der Bankkonten, die dieser Lauf als
        Zahlungskonto anlegt (``bank_accounts``: ihre SKR04-Nummern), damit keines außerhalb des Kontenrahmens steht.

        Hier wird nichts geraten: Nummer **und** Bezeichnung stammen aus WISOs
        eigener Umschlüsselungstabelle. Ohne diesen Schritt verlören Buchungen
        auf Konten, die uBuchhaltung nicht mitbringt, ihre Kontierung und
        stünden in der Übersicht als offen. Künftige AfA-Sätze kommen nicht in die Bücher (der
        Import legt sie nie an): Konten, die nur sie brauchen, entstehen nicht.
        """
        wanted = {}
        for account in data.chart.values():
            if account.skr04:
                wanted.setdefault(account.skr04, account.text)
        used = {number for booking in data.bookings if not booking.future_depreciation
                for number in (booking.account, booking.counter_account)
                if number is not None}
        used |= {number for asset in data.assets
                 for number in (asset.account, asset.depreciation_account)
                 if number is not None}
        used |= set(bank_accounts)

        created = {}
        with self.transaction() as tx:
            known = set(self._coa_map(tx.conn.cursor()))
            for number in sorted(used - known):
                name = wanted.get(number) or f'SKR04 {number}'
                tx.conn.execute('''
                    INSERT OR IGNORE INTO ChartOfAccounts
                        (ID, Framework, AccountNumber, Name, Description,
                         IsStandard, PrivateSharePercent, ShowInMenu)
                    VALUES (?,?,?,?,?,0,0,1)
                ''', (coa_id(SKR04, number), SKR04, number, name[:120],
                      'aus der WISO-Datenbank übernommen'))
                created[number] = name
        return created

    def _plan_wiso_bank_accounts(self, accounts, lines):
        """Welche eigenen Konten der Quelle der App als Zahlungskonto fehlen: ``(geplant, abgelehnt)`` – ``geplant`` ist
        ``{SKR04-Nummer: [WisoBankAccount, …]}`` (die Konten der Quelle mit dieser Nummer, das erste liefert die Stammdaten), ``abgelehnt`` die
        Nummern, zu denen die App kein Zahlungskonto hat und der Import keines anlegt (sortiert). Rein lesend, VOR dem Lesen der Buchungen:
        Vorzeichen und Form eines Satzes hängen davon ab, welche Konten Zahlungskonten sind, also liest der Import mit den Zahlungskonten der
        App UND den geplanten Nummern. Angelegt werden sie erst nach dem Lesen (:meth:`_create_wiso_bank_accounts`).

        Kandidat ist ein eigenes Konto der Quelle, auf dem sie mindestens einen Kontoumsatz führt, mit einem Sachkonto im Bereich der
        Banken (``BANK_ACCOUNT_RANGE``: ein Bankkonto) oder mit dem des Verrechnungskontos (``CLEARING_ACCOUNT_NUMBERS``: ein Zahlungskonto
        ohne Bank). Eine Kasse legt der Import nicht an – ihre Umsätze werden nur Bewegungen, wenn die App ein Zahlungskonto mit ihrer
        Nummer führt. Ob es sich anlegen lässt, entscheidet :meth:`_creatable_bank_accounts`."""
        used = {line.account for line in lines if line.account is not None}
        wanted = {}
        for account in accounts:
            number = account.account
            if number is None or number not in used:
                continue
            if BANK_ACCOUNT_RANGE[0] <= number <= BANK_ACCOUNT_RANGE[1] or number in CLEARING_ACCOUNT_NUMBERS:
                wanted.setdefault(number, []).append(account)
        if not wanted:
            return {}, []
        conn = self._get_connection()
        try:
            planned, missing = self._creatable_bank_accounts(conn, wanted)
        finally:
            conn.close()
        return planned, sorted(missing - set(planned))

    @staticmethod
    def _creatable_bank_accounts(conn, wanted):
        """``(anlegbar, fehlend)`` im Stand von ``conn``: ``fehlend`` sind die Nummern aus ``wanted`` (``{SKR04-Nummer: [WisoBankAccount, …]}``),
        zu denen die App kein Zahlungskonto hat, ``anlegbar`` der Teil davon, den der Import anlegen darf – nur, was sicher ist:

          * Kein Buchungssatz führt die Nummer als Konto oder Gegenkonto (wie beim Ändern der SKR-Nummer eines Zahlungskontos in den
            Stammdaten), und es gibt keinen Satz mit einer leeren Kontoseite (``_OPEN_SIDE_SQL``: ein früherer Import kannte das Konto nicht): Solche
            Sätze stehen in der Lesart ohne dieses Zahlungskonto, ein neu gelesener derselben Buchung stünde in der Lesart mit ihm – der
            Import erkennte ihn nicht wieder und legte ihn doppelt an.
          * Ein Bankkonto (``BANK_ACCOUNT_RANGE``) ist sicher ein anderes als jedes, das die App schon führt (Zahlungskonto, keine Kasse):
            Jedes Konto der Quelle mit dieser Nummer trägt eine IBAN in gültiger Form, jedes Bankkonto der App ebenso, und keine ist gleich
            (verglichen ohne Leer- und Trennzeichen, Groß- und Kleinschreibung egal). Hat die App noch kein Bankkonto, braucht es die IBAN
            nicht. Dasselbe Bankkonto stünde sonst zweimal da, seine Umsätze kämen ein zweites Mal in die Bücher.
          * Das Verrechnungskonto (``CLEARING_ACCOUNT_NUMBERS``) hat keine Bank: Trägt eines der Konten der Quelle mit dieser Nummer
            eine IBAN (in welcher Form auch immer), ist es dort ein Bankkonto – der Import legt es nicht an, es stünde sonst als Konto
            ohne Bank neben demselben Bankkonto der App.
        Was fehlt und nicht anlegbar ist, bleibt ohne Zahlungskonto (``bank_accounts_declined``); seine Umsätze zählt
        :meth:`_insert_wiso_bank_movements` (``bank_lines_unassigned``)."""
        numbers, bank_ibans = set(), []
        for number, iban, is_cash in conn.execute('SELECT SKRAccount, Number, IsCash FROM Accounts').fetchall():
            if _skr_number(number) is not None:
                numbers.add(_skr_number(number))
            if not is_cash:
                bank_ibans.append(_iban_key(iban))
        missing = {number for number in wanted if number not in numbers}
        if conn.execute(_OPEN_SIDE_SQL).fetchone()[0]:
            return {}, missing
        creatable, taken = {}, set(bank_ibans)
        for number in sorted(missing):
            source_ibans = {_iban_key(account.iban) for account in wanted[number]}
            if number in CLEARING_ACCOUNT_NUMBERS:
                if any(source_ibans):                                    # in der Quelle ein Bankkonto: nicht als Konto ohne Bank anlegen
                    continue
            elif bank_ibans and not all(_valid_iban(iban) for iban in source_ibans | set(bank_ibans)):
                continue
            if {iban for iban in source_ibans if iban} & taken:          # dieselbe IBAN wie ein Bankkonto der App oder ein schon geplantes
                continue
            if conn.execute(_ENTRIES_ON_NUMBER_SQL, (number, number)).fetchone()[0]:
                continue
            creatable[number] = wanted[number]
            taken |= source_ibans
        return creatable, missing

    def _create_wiso_bank_accounts(self, planned):
        """Die geplanten Konten (:meth:`_plan_wiso_bank_accounts`) als Zahlungskonten anlegen; liefert ihre SKR04-Nummern (sortiert).

        EINE Transaktion (``BEGIN IMMEDIATE``), die dieselbe Prüfung im selben Stand wiederholt: Lässt sich eines der Konten jetzt nicht
        mehr anlegen (der Bestand hat sich seit dem Planen geändert), bricht der Import mit ``StockChanged`` ab, bevor er Buchungen
        schreibt – die Sätze sind schon mit diesen Zahlungskonten gelesen. Name, Bank, IBAN und BIC kommen aus der Quelle (IBAN und BIC nur in
        gültiger Form); ein vergebener Name trägt die Kontonummer in Klammern, notfalls mit laufender Zahl. Das Verrechnungskonto
        (``CLEARING_ACCOUNT_NUMBERS``) entsteht als Zahlungskonto ohne Bank (``IsCash = 1``) mit dem Namen der Quelle, sonst
        ``CLEARING_ACCOUNT_NAME``, ohne Bank, IBAN und BIC. Nichts im Replay-Log (wie die Konten des Kontenrahmens,
        ``_create_missing_coa``)."""
        if not planned:
            return []
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            if set(self._creatable_bank_accounts(tx.conn, planned)[0]) != set(planned):
                raise StockChanged(STOCK_CHANGED)
            names = {row[0] for row in tx.conn.execute('SELECT Name FROM Accounts').fetchall()}
            for number in sorted(planned):
                account = planned[number][0]
                clearing = number in CLEARING_ACCOUNT_NUMBERS
                base = ((account.label or CLEARING_ACCOUNT_NAME) if clearing
                        else (account.label or account.bank_name or f'Bankkonto {number}'))[:MAX_ACCOUNT_NAME - 16]
                name, counter = base, 1
                while name in names:
                    name = f'{base} ({number})' if counter == 1 else f'{base} ({number}/{counter})'
                    counter += 1
                if clearing:
                    iban = bic = bank_name = None
                else:
                    iban = _iban_key(account.iban) if _valid_iban(_iban_key(account.iban)) else None
                    bic = account.bic if account.bic.isascii() and account.bic.isalnum() and len(account.bic) in (8, 11) else None
                    bank_name = account.bank_name[:MAX_ACCOUNT_NAME] or None
                tx.conn.execute('INSERT INTO Accounts (Name, Number, BIC, BankName, IsCash, SKRAccount, BusinessOnly) VALUES (?,?,?,?,?,?,1)',
                                (name, iban, bic, bank_name, 1 if clearing else 0, number))
                names.add(name)
        return sorted(planned)

    def _insert_wiso_bank_movements(self, data, result, placed):
        """Die Kontoumsätze der Quelle als Bankbewegungen anlegen und die Buchungssätze daran hängen – EINE Transaktion (``BEGIN IMMEDIATE``).

        Je Umsatz (``WisoBankLine``) entsteht eine Bewegung (``BookingType = 'bank'``) auf dem Zahlungskonto der App, das seine SKR04-Nummer
        trägt – ein Bankkonto ebenso wie ein Zahlungskonto ohne Bank (``IsCash = 1``: Kasse, Verrechnungskonto; Bewegungen mit Sätzen darunter
        schreibt dort auch die Buchungsmaske): Buchungstag, Betrag mit Vorzeichen, Text, Empfänger und dessen Konto, dazu die Kategorie des Umsatzes (``Categories``, nach
        Namen; fehlt sie, wird sie angelegt). Ihre Nummer in der Quelle steht in ``BookingSources.SourceRow`` – bei einer Bewegung ist das
        die Nummer des UMSATZES, bei einem Satz die des Satzes; der Vermerk einer Bewegung trägt weder ``Stamp`` noch ``StackText``. Ein
        zweiter Lauf erkennt die Bewegung daran wieder und legt nichts doppelt an (``bank_movements_known``) – nur, wenn sie noch auf
        demselben Konto steht und denselben Betrag trägt; sonst wird sie nicht angefasst und der Umsatz nicht angelegt
        (``bank_movements_differ``). Die Sätze des Umsatzes (``WisoBooking.bank_line``, ihre Zeilen aus ``placed``) werden Kinder der
        Bewegung, soweit sie frei sind (``ParentBooking_ID IS NULL``): an einer in diesem Lauf angelegten Bewegung alle, an einer
        wiedererkannten nur die in diesem Lauf angelegten – eine von Hand gelöste Zuordnung kommt nicht zurück (``bank_entries_linked``).
        Ein Umsatz ohne Satz wird eine offene Bewegung (``bank_movements_open``).

        Nicht übernommen wird – gezählt, nie still:
          * ein Umsatz ohne Buchungstag, ohne Betrag oder in einer anderen Währung als Euro (``bank_lines_unusable``);
          * ein Umsatz, dessen Konto in der App kein Zahlungskonto ist (mit einer als Zahl gespeicherten Nummer), dessen Nummer zwei
            Zahlungskonten tragen oder dessen Konto in der Quelle eine andere IBAN trägt als das Zahlungskonto dieser Nummer – beide in
            gültiger Form: Es ist ein anderes Bankkonto –, und ein Umsatz auf der Nummer des Verrechnungskontos
            (``CLEARING_ACCOUNT_NUMBERS``), dessen Konto in der Quelle eine IBAN trägt: Dort ist es ein Bankkonto, seine Umsätze kommen
            nie auf das Konto ohne Bank (``bank_lines_unassigned``, die Nummern in ``bank_accounts_unassigned``);
          * ein Umsatz auf einem Konto, das Bewegungen anderer Herkunft trägt (Kontoauszüge, von Hand, die Buchungsmaske) und noch keine aus der
            Datenbank – und, auf jedem Konto, ein Umsatz, zu dem eine Bewegung anderer Herkunft mit demselben Tag und Betrag steht
            (``bank_lines_blocked``, ``bank_accounts_blocked``): Dieselben Umsätze stünden sonst doppelt in den Büchern;
          * ein Umsatz, von dessen Sätzen einer schon an einer Bewegung hängt (``bank_lines_booked``): Er ist in den Büchern.
        Die Sätze solcher Umsätze bleiben, wie sie sind. ``bank_entries_missing`` zählt Sätze eines neu angelegten Umsatzes, die der Import
        nicht an ihn hängen konnte (in den Büchern nicht unter ihrer Nummer zu finden – etwa ein vom Nutzer geänderter Satz), und die
        in diesem Lauf angelegten Sätze eines Umsatzes, dessen Bewegung abweicht (``bank_movements_differ``).
        ``bank_unbalanced`` zählt die Bewegungen, an die dieser Lauf Sätze gehängt hat und deren Sätze nicht ihren Betrag ergeben
        (``find_unbalanced_splits``, nach dem Commit gelesen) – der Wächter für eine Quelle, die Betrag oder Zuordnung anders führt, und für
        einen neuen Satz an einer Bewegung, die schon ganz gebucht war.
        Nichts davon steht im Replay-Log: Bewegungen entstehen wie neue Sätze nur durch den Import, und angehängt werden nur Sätze an
        Bewegungen, die er selbst angelegt hat, oder Sätze dieses Laufs."""
        if not data.bank_lines:
            return
        entries_of, wanted_of = {}, {}
        for booking in data.bookings:
            if booking.bank_line is None or booking.future_depreciation:
                continue
            wanted_of[booking.bank_line] = wanted_of.get(booking.bank_line, 0) + 1
            row = placed.get(booking.source_id) if booking.source_id is not None else None
            if row is not None:
                entries_of.setdefault(booking.bank_line, []).append(row)
        movement_sql = ("INSERT INTO Bookings (DateBooking, Account_ID, ForeignBankAccount, RecipientClient, Category_ID, Amount, Currency, "
                        "Text, BookingType, AutoMirror) VALUES (?,?,?,?,?,?,'EUR',?,'bank',0)")
        child_sql = "UPDATE Bookings SET ParentBooking_ID = ? WHERE ID = ? AND ParentBooking_ID IS NULL AND BookingType = 'entry'"
        unassigned, blocked_numbers, checked = set(), set(), set()       # checked: Bewegungen, an die dieser Lauf Sätze gehängt hat
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            cursor = tx.conn.cursor()
            accounts = {}
            for account_id, number, is_cash, iban in cursor.execute('SELECT ID, SKRAccount, IsCash, Number FROM Accounts').fetchall():
                # Nur eine als Zahl gespeicherte Nummer: So liest sie auch ``_liquid_skr_accounts`` – die Sätze sind in derselben Lesart gelesen
                if isinstance(number, int) and not isinstance(number, bool):
                    accounts.setdefault(number, []).append((account_id, bool(is_cash), _iban_key(iban)))
            known, own = {}, set()
            for line_id, booking_id, account_id, amount in cursor.execute(
                    f"SELECT s.SourceRow, b.ID, b.Account_ID, b.Amount FROM BookingSources s JOIN Bookings b ON b.ID = s.Booking_ID "
                    f"WHERE b.BookingType = 'bank' AND {_OWN_MOVEMENT_MARK}").fetchall():
                known[line_id] = (booking_id, account_id, amount)
                own.add(account_id)
            other_accounts, other_rows = set(), set()
            for account_id, day, amount in cursor.execute(
                    f"SELECT b.Account_ID, b.DateBooking, b.Amount FROM Bookings b WHERE b.BookingType = 'bank' AND b.Account_ID IS NOT NULL "
                    f"AND NOT EXISTS (SELECT 1 FROM BookingSources s WHERE s.Booking_ID = b.ID AND {_OWN_MOVEMENT_MARK})").fetchall():
                other_accounts.add(account_id)
                other_rows.add((account_id, day, amount))
            blocked = other_accounts - own
            parented = {row[0] for row in cursor.execute(
                "SELECT ID FROM Bookings WHERE BookingType = 'entry' AND ParentBooking_ID IS NOT NULL").fetchall()}
            categories = {name: category_id for category_id, name in cursor.execute('SELECT ID, Name FROM Categories').fetchall() if name}
            for line in data.bank_lines:
                targets = accounts.get(line.account, ()) if line.account is not None else ()
                if len(targets) != 1:
                    result['bank_lines_unassigned'] += 1
                    if line.account is not None:
                        unassigned.add(line.account)
                    continue
                account_id, _is_cash, target_iban = targets[0]
                source_iban = _iban_key(line.account_iban)
                if _valid_iban(target_iban) and _valid_iban(source_iban) and target_iban != source_iban:
                    result['bank_lines_unassigned'] += 1         # dieselbe Nummer, aber ein anderes Bankkonto
                    unassigned.add(line.account)
                    continue
                if line.account in CLEARING_ACCOUNT_NUMBERS and source_iban:
                    result['bank_lines_unassigned'] += 1         # in der Quelle ein Bankkonto: nie auf das Verrechnungskonto ohne Bank
                    unassigned.add(line.account)
                    continue
                if account_id in blocked:
                    result['bank_lines_blocked'] += 1
                    blocked_numbers.add(line.account)
                    continue
                rows = entries_of.get(line.source_id, ())
                movement, fresh = None, False
                if line.source_id in known:
                    movement, known_account, known_amount = known[line.source_id]
                    if known_account != account_id or (line.amount is not None and known_amount != line.amount):
                        result['bank_movements_differ'] += 1
                        result['bank_entries_missing'] += sum(1 for _row_id, created in rows if created)     # neue Sätze bleiben frei
                        continue
                    result['bank_movements_known'] += 1
                elif line.date is None or line.amount is None or not line.euro:
                    result['bank_lines_unusable'] += 1
                    continue
                elif (account_id, line.date, line.amount) in other_rows:
                    result['bank_lines_blocked'] += 1
                    blocked_numbers.add(line.account)
                    continue
                elif any(row_id in parented for row_id, _created in rows):
                    result['bank_lines_booked'] += 1
                    continue
                else:
                    category_id = None
                    if line.category:
                        name = line.category[:MAX_ACCOUNT_NAME]
                        category_id = categories.get(name)
                        if category_id is None:
                            cursor.execute('INSERT INTO Categories (Name) VALUES (?)', (name,))
                            category_id = categories[name] = cursor.lastrowid
                    recipient_account = line.recipient_account
                    if not (recipient_account.isascii() and recipient_account.isalnum() and len(recipient_account) <= 34):
                        recipient_account = None
                    cursor.execute(movement_sql, (line.date, account_id, recipient_account, line.recipient[:MAX_BANK_TEXT] or None, category_id,
                                                  line.amount, line.text[:MAX_BANK_TEXT]))
                    movement, fresh = cursor.lastrowid, True
                    cursor.execute('INSERT INTO BookingSources (Booking_ID, SourceRow) VALUES (?, ?)', (movement, line.source_id))
                    result['bank_movements'] += 1
                linked = 0
                for row_id, created in rows:
                    if fresh or created:
                        cursor.execute(child_sql, (movement, row_id))
                        linked += cursor.rowcount
                result['bank_entries_linked'] += linked
                if linked:
                    checked.add(movement)
                if fresh:
                    result['bank_entries_missing'] += wanted_of.get(line.source_id, 0) - linked
                    if not linked:
                        result['bank_movements_open'] += 1
        result['bank_accounts_unassigned'] = sorted(unassigned)
        result['bank_accounts_blocked'] = sorted(blocked_numbers)
        if checked:
            result['bank_unbalanced'] = sum(1 for row in self.find_unbalanced_splits('0001-01-01', '9999-12-31') if row[0] in checked)

    @staticmethod
    def _recipients_by_invoice(data):
        """Rechnungs-Id → Kundenname.

        ``MOV_FINACC_ACCRECORDS`` führt keinen Empfänger – den kennt sonst nur
        der Kontoauszug. Für rechnungsbezogene Buchungen lässt er sich aber
        ableiten: die Buchung nennt ihre Rechnung, die Rechnung den Kunden.
        """
        return {invoice.source_id: invoice.buyer_name
                for invoice in data.invoices + data.unusable_invoices if invoice.buyer_name}

    def _link_assets(self, assets, result, cursor):
        """Die WISO-Anlagen den Anlagen der App zuordnen – samt der Planjahre der App.

        Returns ``(links, excluded)``: ``links`` bildet ``INVENTORYID`` (``WisoAsset.source_id``)
        auf einen :data:`_AssetLink` ab – die Anlage der App mit ihren Planjahren (Status, von der
        App gebucht) oder ohne Anlage (``asset_id`` ``None``) –, ``excluded`` sind die
        ``INVENTORYID`` der Anlagen, die sich nicht zuordnen lassen: ohne Inventarnummer oder mit
        einer, die in der WISO-Datenbank mehrfach vorkommt. Sie nehmen am Abgleich der AfA mit dem
        Plan nicht teil (für ihre AfA-Sätze gilt der Stichtag und sonst die Gruppenlogik ohne
        Anlagenbezug); der Import meldet jede in ``asset_warnings``.

        Zugeordnet wird, wie :meth:`_insert_wiso_assets` die Anlage danach findet (:func:`match_assets`;
        ``Assets.InventoryNumber`` ist die ``INVNO`` aus WISO, ``WisoAsset.number``; ``INVENTORYID`` der
        Buchungen ist ``WisoAsset.source_id``). ``sold`` ist das Jahr eines Verkaufs, den nur die App kennt.
        Ein Planjahr ist von der App gebucht, wenn die Buchung existiert, an die es zeigt
        (``_APP_BOOKED_SQL``) – so, wie ``book_depreciation`` es schreibt. Gelesen wird der Bestand
        **vor** den Schreibvorgängen dieses Laufs und mit ``cursor`` der Transaktion, die
        :meth:`_insert_wiso_bookings` als schreibende (``BEGIN IMMEDIATE``) eröffnet hat: Zwischen
        Lesen und Schreiben kann keine andere Anfrage ein Jahr buchen.
        """
        counts = {}
        for asset in assets:
            if asset.number is not None:
                counts[str(asset.number)] = counts.get(str(asset.number), 0) + 1
        excluded = set()
        for asset in assets:
            if asset.number is None:
                reason = 'hat keine Inventarnummer'
            elif counts[str(asset.number)] > 1:
                reason = f'Inventarnummer {asset.number} mehrfach vergeben'
            else:
                continue
            excluded.add(asset.source_id)
            result['asset_warnings'].append(
                f'{_asset_name(asset)}: {reason} – die AfA lässt sich nicht mit dem Plan abgleichen')

        existing = [AppAsset(*row) for row in cursor.execute(APP_ASSETS_SQL).fetchall()]
        plans = {}
        for asset_id, year, status, booked in cursor.execute(
                f'SELECT Asset_ID, Year, Status, {_APP_BOOKED_SQL} FROM AssetDepreciations').fetchall():
            plans.setdefault(asset_id, {})[year] = (status, bool(booked))
        links = {}
        for asset, row in zip(assets, match_assets(assets, existing)):
            if asset.source_id is None or asset.source_id in excluded:
                continue
            app_id = row.id if row is not None else None
            links[asset.source_id] = _AssetLink(_asset_name(asset), app_id, plans.get(app_id, {}), sold_only_in_app(asset, row))
        return links, excluded

    def _insert_wiso_bookings(self, bookings, result, recipients=None, assets=(), placed=None):
        """Buchungssätze schreiben; ``SourceGroup`` trägt die Split-Klammer.

        ``placed`` (ein Dict, wird gefüllt): je Satz der Quelle (``WisoBooking.source_id``) die Zeile, in der er nach diesem Lauf in den
        Büchern steht, als ``(ID, in diesem Lauf angelegt)`` – für :meth:`_insert_wiso_bank_movements`. Ein Satz, der nicht in die Bücher
        kam (künftige AfA, in der App schon gebuchtes Jahr), fehlt darin.

        Returns die Planjahre, deren AfA-Satz danach in den Büchern steht, mit dem Betrag, den die Bücher
        dafür führen: ``{(INVENTORYID, Jahr): Betrag in Minor Units}`` – die Wirkung der angelegten,
        übernommenen oder wiedererkannten Zeile auf das Anlagekonto (``db.matching.depreciation_effect``:
        Abschreibung +|Betrag|, eine Korrektur mit dem Anlagekonto im Soll −|Betrag|; bei einer vom Nutzer
        geänderten Zeile die der gespeicherten Zeile), bei mehreren AfA-Sätzen eines Jahres die Summe, nie
        unter 0 – für Status und Betrag der Planzeilen in :meth:`_insert_wiso_assets`.

        Alles läuft in EINER schreibenden Transaktion (``BEGIN IMMEDIATE``). Sie liest als Erstes die
        Anlagen der App und ihre Planjahre (:meth:`_link_assets`, ``assets`` sind die WISO-Anlagen):
        Zwischen diesem Lesen und dem Schreiben kann keine andere Anfrage ein Jahr buchen
        (``book_depreciation`` braucht dieselbe Sperre) – die Prüfung „die App hat das Jahr schon selbst
        gebucht“ gilt bis zum Commit. Die Planzeilen dieses Laufs schreibt erst :meth:`_insert_wiso_assets`.

        Duplikate erkennt die Quell-Id (``SourceGroup`` + Betrag + Konto reicht
        nicht, weil ein Vorgang gleichbetragige Zeilen enthalten darf): schon
        vorhandene ``SourceGroup``-Werte werden übersprungen, damit ein zweiter
        Lauf nichts verdoppelt.

        Der CSV-Import schreibt keine ``SourceGroup``. Seine Buchungen übernimmt
        dieser Import statt sie neu anzulegen (``result['adopted']``, die ersten
        500 mit Datum, Betrag und Text in ``result['adopted_rows']``) – aber nur,
        was nach Schlüssel **und Text** derselbe Satz ist. Im Zweifel wird neu
        angelegt und gemeldet: lieber eine sichtbare zweite Buchung als eine still
        falsch übernommene.

        * Kandidat ist eine ``entry`` ohne ``SourceGroup``, ohne ``AutoMirror`` und
          ohne ``Account_ID`` mit gleichem Datum, Betrag und Konto sowie gleicher
          Beleg-Nr. (Leerraum zusammengefasst). Eigene Einfügungen dieses Laufs
          sind nie Kandidaten.
        * Der Text muss immer gleich sein (Leerraum zusammengefasst, Groß-/Klein-
          schreibung egal; der Text des WISO-Satzes wird dafür von latin-1 nach
          cp1252 umgesetzt, gespeichert wird er unverändert) und darf nicht leer
          sein: Zwei leere Texte beweisen nichts, solche Sätze werden neu angelegt.
        * Das Gegenkonto muss gleich sein (beide bekannt) oder dem Kandidaten
          fehlen; ein anderes Gegenkonto passt nie. Gewählt wird zuerst der
          Kandidat mit gleichem Gegenkonto, dann der ohne, bei Gleichstand die
          kleinste ID. Jeder Kandidat wird höchstens einmal verbraucht – zwei
          gleich hohe Teilbuchungen übernehmen zwei CSV-Zeilen.
        * Mehrdeutigkeitssperre: Tragen Sätze dieses Imports mit gleichem Datum,
          Betrag, Konto, Beleg-Nr. und Text verschiedene Gegenkonten, übernehmen
          sie keinen Kandidaten ohne Gegenkonto – welcher Satz zu welcher Zeile
          gehört, ließe sich nur raten. Kandidaten mit gleichem Gegenkonto bleiben
          erlaubt.
        * Fehlte der CSV-Zeile das Konto (im Kontenrahmen unbekannt), wird
          ersatzweise ohne Konto gesucht: nur wenn es zum Schlüssel mit Konto beim
          Laden keinen Kandidaten gab (nicht, wenn sie bloß aufgebraucht sind), und
          nur bei gleichem bekanntem Gegenkonto und gleichem, nicht leerem Text.
        * Übernommen wird mit einem UPDATE (im Replay-Log): ``SourceGroup`` setzen,
          leere Konten und einen leeren Empfänger füllen, Steuersatz und
          Steuerbetrag ergänzen, wenn beide fehlen. Alles andere – Text,
          Verknüpfungen, Änderungen des Nutzers – bleibt.
        * Die Form (``Bookings.EntryForm``) schreibt der Import mit, wie er das Vorzeichen
          gesetzt hat (``WisoBooking.form``) – für Sätze, die er neu anlegt. Die Form einer
          vorhandenen Zeile ändert kein Import: Ein übernommener Spiegel des Bestands
          (``mirror_legacy``) bleibt einer, nur seine Quellgruppe wird gesetzt, und der Import
          zählt ihn (``legacy_mirrors``). Füllt die Übernahme ein fehlendes Konto, ändern sich
          die Konten des Satzes – dann gilt für ihn die Form des Imports.
        * Ein Spiegel des Bestands mit umgekehrtem Vorzeichen (``mirror_legacy``, Betrag
          −gross: Richtung auf dem Gegenkonto) wird übernommen, wenn Konto, Gegenkonto, Beleg-Nr.
          und (nicht leerer) Text gleich sind und nur das Vorzeichen abweicht, und die Datei
          nicht selbst eine Zeile mit dem Betrag dieses Spiegels enthält (dann wäre es deren
          Duplikat). Form und Betrag bleiben. Mehrdeutigkeit und „im Zweifel neu anlegen“ gelten
          wie oben.
        * Ein Satz, der ein Konto 1000–1099 berührt, wird zusätzlich mit dem Betrag gesucht, den die
          Regel von 2.0.x (diese Konten als Kasse) ergeben hätte: Eine ältere Version hat die Zeile des
          CSV-Imports so gespeichert. Es gelten dieselben Schutzregeln (Text gleich und nicht leer,
          Beleg-Nr., Konto, Gegenkonto – hier immer beide bekannt und gleich) und die Datei darf keine
          Zeile mit diesem Betrag selbst beanspruchen. Übernommen wird mit der Quellgruppe, Form und
          Betrag bleiben (``legacy_stock_rows``); Steuer und Konten füllt die Übernahme nicht.
        * Bekannte ``SourceGroup`` (Re-Import): Statt zu überspringen, wird der Satz mit der
          Zeile der Gruppe verglichen (Datum, Konto, Gegenkonto, |Betrag|). Ein
          ``mirror_legacy``-Spiegel wird gezählt (``legacy_mirrors``); weicht eine andere
          gespeicherte Form von der des frischen Imports ab, wird das nur gemeldet
          (``form_conflicts``) – nichts wird umgedeutet. **Wiedererkannt wird ein Satz an seiner
          Quellgruppe, nicht am Konto**: Ein Satz einer bekannten Gruppe wird nie neu angelegt, auch
          wenn sein Konto nicht mehr zur Zeile passt – außer dem fehlenden AfA-Satz (siehe unten).
          Erst bekommt jeder Satz aller bekannten Gruppen seine genaue Zeile (jede Zeile gehört höchstens
          einem Satz) – zuerst die mit seinem Vermerk (``BookingSources.SourceRow``), dann die mit seinem Text,
          dann jede andere, nie eine mit dem Vermerk eines anderen Satzes der Datei –, erst danach dienen die
          übrigen Zeilen einem AfA-Satz als Nachweis (siehe unten).
        * Zeilen ohne Quellgruppe, aber mit Vermerk (die Quelle nennt keinen Vorgang, oder ein Satz des Vorgangs
          blieb draußen, siehe unten): Die Zeile ist die ihres Satzes, wenn höchstens eines von Datum, Konten,
          |Betrag| und Text abweicht. Sie bleibt, wie sie ist, und bekommt die Quellgruppe nach, sobald kein Satz
          des Vorgangs mehr draußen bleibt. Weicht mehr ab, wird der Satz neu angelegt.
        * Leere Kontoseite: Kannte ein früherer Lauf das Konto eines Satzes nicht (kein Standard-Kontenrahmen) und nennt die Datei es jetzt, bekommt die
          Zeile es (``accounts_filled``) – nur, wenn sonst alles gleich ist (Datum, |Betrag|, Text, die andere Seite) und der Satz sich mit ihm nicht
          anders liest. Wäre es ein Zahlungskonto, bleibt die Zeile, wie sie ist, und steht in ``form_conflicts``. Trägt sie keinen Vermerk ihres Satzes,
          müssen auch Beleg-Nr., Vorzeichen und Steuersatz gleichen, und kein Satz mit einem anderen Konto darf in Frage kommen. ``accounts_unclear``
          zählt die Zeilen, die danach noch eine leere Seite haben und keinem Satz sicher gehören.
        * Unterkonten: Ein Import bis 2.2.4 hat einen Satz auf einem Unterkonto auf das Basiskonto
          geschrieben (6530); der Leser nennt heute die gespeicherte SKR04-Nummer des Unterkontos
          (6532) und liefert die alte Nummer als ``legacy_account``/``legacy_counter_account``. Passt
          zu einem Satz einer bekannten Gruppe keine Zeile mit den heutigen Konten, wohl aber eine
          mit den alten (Datum, |Betrag| und Text gleich, die andere Seite gleich), zählt der Import
          sie (``subaccount_rows``). Die Zeile bleibt, wie sie ist: Konto, Betrag und Form ändern
          sich nicht, und es entsteht kein zweiter Satz.
        * Neu angelegte Sätze (unbekannte Quellgruppe, seit 2.3.2): Legt WISO Buchungen neu an, tragen sie eine neue
          ``ACCOUNTINGID`` bei sonst gleichem Inhalt. **Verwaist** ist eine ``entry`` mit Quellgruppe, die in keinem Satz
          dieser Datei vorkommt (die Gruppen künftiger AfA-Sätze zählen mit – sie kommen nicht in die Bücher, ihre Gruppe
          ist aber noch da); die Datei ist immer die ganze WISO-Datenbank. Jeder Satz mit nicht leerer, unbekannter Gruppe
          bekommt – vor der Übernahme aus dem CSV-Import und vor dem Neuanlegen – eine verwaiste Zeile, wenn eine passt.
          **Die Zuordnung steht fest, bevor die Hauptschleife läuft** (Abbildung Satz → Zeile, die Schleife schlägt nur noch
          nach), und sie hängt nicht von der Reihenfolge der Sätze in der Datei ab: Die Durchgänge (``_REGROUP_PASSES``) gehen
          über ALLE diese Sätze in einer festen Ordnung nach ihrem Inhalt (Datum, Konten, Betrag, Beleg-Nr., Text, Steuersatz,
          BU-Schlüssel, Gruppe, Quell-Id), die Zeilen eines Schlüssels (Datum, Konto, Gegenkonto, Betrag) nach ID; eine Zeile dient
          höchstens einem Satz, ein Satz bekommt höchstens eine Zeile. **Immer nötig:** gleiches Datum, Konto und Gegenkonto
          (leer = leer) und gleicher Steuersatz (``_same_rate``) – ein anderer Satz ist nie ein Treffer (der Satz wird neu
          angelegt, die alte Zeile bleibt verwaist). Durchgänge: (1) gleicher Betrag mit Vorzeichen und gleiche, nicht leere
          Beleg-Nr. (Leerraum zusammengefasst) – der Text darf abweichen (``regrouped_text_differs``), zuerst die Zeilen mit
          gleichem Text (``_comparable``); (2) gleicher Betrag, beide ohne Beleg-Nr., gleicher, nicht leerer Text; (3) gleicher
          Betrag, die Zeile ohne Beleg-Nr., der Satz mit einer in WISO nachgetragenen, gleicher, nicht leerer Text (die
          Beleg-Nr. der Zeile bleibt leer); (4) nur Altbestand: Die Zeile trägt die Form ``mirror_legacy`` und den umgekehrten
          Betrag, sonst wie (1) bis (3) – und nur, wenn KEIN Satz der Datei auf demselben Schlüssel (Datum, Konten, Beleg-Nr.)
          selbst den Betrag der Zeile trägt (dieselbe Sperre wie bei der Übernahme aus dem CSV-Import). Für jede andere Form
          gibt es keinen Rückfall auf den Absolutbetrag. Ein Treffer ist kein neuer Satz: ein UPDATE setzt nur ``SourceGroup``
          (im Replay-Log), jede andere Spalte – Betrag, Form, Text, Beleg-Nr., Steuer, ``ParentBooking_ID``, Empfänger –
          bleibt. Die Zeile gilt für den Rest des Laufs wie eine in ihrer bekannten Gruppe wiedererkannte (derselbe
          Rückgabeweg: ``skipped``, AfA-Plan, Spiegel, Form, BU-Schlüssel). Gezählt wird ``regrouped_rows``, bei abweichendem
          Text zusätzlich ``regrouped_text_differs``. Was übrig bleibt – in WISO gelöscht oder mit anderem Inhalt neu
          angelegt –, meldet der Lauf als ``orphaned_rows_count``/``orphaned_rows``, ebenso Zeilen ohne Quellgruppe, deren
          vermerkter Satz fehlt oder nicht mehr passt; gelöscht wird nichts. Eine Änderung
          innerhalb einer weiter bestehenden Gruppe (anderer Betrag, entfallene Teilbuchung) bemerkt der Import nicht. Die
          Suche braucht dieselben Konten wie der Satz: Ein Bestand aus einem Import bis 2.2.4 auf dem Basiskonto eines
          Unterkontos findet keinen Treffer (der Satz wird neu angelegt, die Altzeile gemeldet). Die verwaisten Zeilen werden
          einmal gelesen und nach (Datum, Konto, Gegenkonto, Betrag) abgelegt – der Lauf bleibt linear.
        * **Neu angelegt wird erst nach der Schleife**, wenn feststeht, welche Zeilen dieser Lauf wiedererkannt oder übernommen hat.
          Ein neuer Satz, dessen Kontoumsatz (``WisoBooking.bank_line``) die App schon gebucht hat (``_LINES_BOOKED_IN_APP_SQL``: unter
          seiner Bewegung hängt ein Satz, der nicht aus der Quelle stammt), wird nicht angelegt, ebenso wenig die übrigen neuen Sätze
          derselben Quellgruppe – der Vorgang stünde sonst zweimal in den Büchern (``bank_booked_in_app``, die ersten 50 in
          ``bank_booked_in_app_rows``). Zeilen dieses Vorgangs, die der Lauf übernimmt oder wiedererkennt, bekommen den Vermerk, aber
          noch nicht die Quellgruppe: Sie wäre damit bekannt, und der zurückgehaltene Satz käme nie mehr. Löscht der Nutzer die Buchung
          der App, holt der nächste Lauf ihn nach.
        * Bankkonto gewechselt: Steht nach dem Lauf eine nicht übernommene Zeile des CSV-Imports auf einem **anderen** eigenen
          Konto als ein neu angelegter Satz und sind Datum, Betrag, Gegenkonto und Beleg-Nr. oder (nicht leerer) Text gleich, steht sie in
          ``possible_duplicates``. Übernommen wird sie nie – ob es dieselbe Zahlung ist, weiß nur der Nutzer.
        * AfA-Sätze (``WisoBooking.is_depreciation``, Planjahr ``depreciation_year``) und die Planjahre der
          App (aus :meth:`_link_assets`; Anlagen ohne eindeutige Inventarnummer nehmen an alldem nicht teil
          – für ihre Sätze gilt die Gruppenlogik ohne Anlagenbezug):

          - Hat die App das Jahr selbst gebucht, wird der Satz nicht angelegt – und auch keine
            CSV-Zeile übernommen –, damit das Jahr nicht doppelt zählt. Gezählt wird je Anlage und
            Jahr einmal (``depreciation_conflicts``), die ersten 100 stehen mit Bezeichnung und Jahr
            in ``depreciation_conflict_rows``.
          - Steht der Satz danach in den Büchern (neu angelegt, aus dem CSV-Import übernommen oder
            als Zeile seiner bekannten Gruppe wiedererkannt), merkt sich der Lauf ``(INVENTORYID,
            Jahr)`` mit seinem Betrag aus den Büchern als gebucht, und ein geplantes Jahr der App wird
            ``booked`` – in derselben Transaktion (am Ende des Laufs, mit der Summe der Sätze des
            Jahres als ``DepreciationAmount``), auch ohne dass Anlagen importiert werden. Eine Planzeile, die
            schon ``booked`` ist (nicht von der App gebucht) und einen anderen Betrag trägt – Bestand aus einem
            Import bis 2.2.5 –, bekommt den Betrag der Bücher (nur wenn er abweicht; im Replay-Log wie die
            Anhebung). Steht der Satz in diesem Lauf nicht in den Büchern, bleibt die Zeile, wie sie ist.
          - **Geänderter Satz:** Gleicht einem AfA-Satz einer bekannten Gruppe keine Zeile genau, hat die Gruppe
            aber noch eine freie Zeile mit einem Datum im Planjahr (``depreciation_year``; gleich welcher
            Betrag, welcher Tag, welche Konten), hat der Nutzer den Satz geändert: Er steht in den Büchern, es
            wird nichts angelegt, und das Jahr gilt als gebucht (``in_books``: ein geplantes Jahr der App
            wird ``booked``, eine neue Planzeile ebenso; ein von der App gebuchtes Jahr ist vorher als
            Konflikt abgehandelt). Jede Zeile dient höchstens einem AfA-Satz als Nachweis, und die genauen
            Treffer aller Sätze sind vorher vergeben – ein Satz, dessen Zeile der Nutzer gelöscht hat, nimmt
            so nie die Zeile eines anderen Satzes. Grenzen: Der Nachweis gehört keinem bestimmten Satz (bei
            zwei Sätzen eines Jahres und nur einer verbliebenen, geänderten Zeile nimmt sie der erste der
            Datei), die Zeile eines nicht erkannten Satzes derselben Gruppe im selben Jahr zählt ebenso,
            und ein in ein anderes Jahr verschobener Satz ist nicht zu erkennen.
          - **Nachtrag:** Hat die Gruppe für das Planjahr keine Zeile (ein früherer Lauf hat den Satz als
            künftig übersprungen, die Gruppe trägt mehrere Jahre), wird er nur dann angelegt wie ein neuer,
            wenn die Anlage in der App eindeutig zugeordnet ist **und** ihre Planzeile dieses Jahres
            existiert, ``planned`` ist und nicht von der App gebucht. In jedem anderen Fall – keine Anlage in
            der App, keine Planzeile, Jahr ``booked``, Anlage ohne eindeutige Inventarnummer – gilt: Ein Satz
            einer bekannten Gruppe wird nie neu angelegt (der Nutzer kann ihn gelöscht haben).
          - **Nur in der App verkauft:** Ein neuer AfA-Satz für ein Jahr nach dem Verkauf wird nicht angelegt
            (``asset_warnings``, eine Zeile je Anlage) – der AfA-Plan der App endet mit dem Abgangsjahr.
          - **Künftige Sätze** (``WisoBooking.future_depreciation``, Datum nach dem Stichtag) werden nie
            angelegt, nie aus einer CSV-Zeile übernommen und lösen weder Nachtrag noch Konflikt aus; die
            Konten, die nur sie brauchen, hat :meth:`_create_missing_coa` nicht angelegt. Steht ein solcher
            Satz schon in den Büchern – seine Quellgruppe ist bekannt, und eine Zeile der Gruppe gleicht ihm
            genau oder liegt, vom Nutzer geändert, im Planjahr (Bestand aus einem Import bis 2.2.4) –, bleibt
            er unverändert und sein Jahr gilt als gebucht (``future_depreciations_kept``, auch in
            ``skipped``); ein geplantes Jahr der App wird ``booked``, ein von der App gebuchtes bleibt, wie es
            ist. Sonst zählt er in ``future_depreciations_skipped``.
        * BU-Schlüssel (``WisoBooking.datev_key``, eine ganze Zahl von 1 bis 9999 oder keiner): Ein neuer Satz schreibt ihn
          mit; die Übernahme einer CSV-Zeile setzt ihn nur, wo er noch fehlt (``COALESCE``); eine wiedererkannte Zeile einer
          bekannten Quellgruppe (genauer Treffer) bekommt ihn per eigenem UPDATE nur, wenn ``DatevKey`` leer ist
          (``datev_keys_filled``). Eine Zeile ohne genauen Treffer (vom Nutzer geändert, Unterkonto-Bestand) bekommt nichts, und ein
          vorhandener Schlüssel bleibt immer. **Der Schlüssel geht nur an eine Zeile, die denselben Steuersatz trägt wie der
          WISO-Satz** (``_same_rate``: Prozentzahl, kein Satz und 0 % sind gleich; bei der Übernahme zählt der Satz, den die
          Zeile nach dem UPDATE trägt – das UPDATE füllt ihren Satz, wenn Satz und Steuerbetrag leer sind): Sonst bleibt
          ``DatevKey`` leer, der Export leitet ihn aus dem Satz der App ab, und der Fall zählt in
          ``datev_key_rate_mismatches``. Gleichen sich in einer Gruppe mehrere Zeilen in Datum, Konten und Betrag, bekommt der
          Satz zuerst die Zeile mit seinem Steuersatz – ein Schlüssel geht nie an die Zeile eines anderen Satzes.
        * Möglicherweise doppelt: Hat dieser Lauf zu Datum, Betrag und Konto (bzw.
          der Ersatzsuche) einen Satz neu angelegt, werden die dazu geladenen,
          nicht übernommenen Kandidaten gemeldet (``possible_duplicates_count``,
          die ersten 500 in ``possible_duplicates``) – ohne Rücksicht auf Text und
          Beleg-Nr.
        """
        recipients = recipients or {}
        booked_amounts = {}              # (INVENTORYID, Jahr) -> Betrag der AfA-Sätze in den Büchern (Minor Units)
        raise_rows = {}                  # (INVENTORYID, Jahr) -> Anlage der App, deren Planzeile gebucht wird
        depreciation_cases = {}          # (INVENTORYID, Jahr) -> Eintrag für die Ergebnisliste
        adopt_sql = '''
            UPDATE Bookings SET
                SourceGroup     = COALESCE(?, SourceGroup),
                COA_ID          = COALESCE(COA_ID, ?),
                CounterCOA_ID   = COALESCE(CounterCOA_ID, ?),
                TaxRate         = CASE WHEN TaxRate IS NULL AND TaxAmount IS NULL
                                       THEN ? ELSE TaxRate END,
                TaxAmount       = CASE WHEN TaxRate IS NULL AND TaxAmount IS NULL
                                       THEN ? ELSE TaxAmount END,
                RecipientClient = COALESCE(NULLIF(RecipientClient, ''), ?, RecipientClient),
                EntryForm       = COALESCE(?, EntryForm),
                DatevKey        = COALESCE(DatevKey, ?)
            WHERE ID = ?
        '''
        # Eine wiedererkannte Zeile einer bekannten Quellgruppe bekommt – nur, wenn sie noch keinen hat – den BU-Schlüssel
        # der Datenbank; sonst bleibt sie, wie sie ist
        datev_key_sql = 'UPDATE Bookings SET DatevKey = ? WHERE ID = ? AND (DatevKey IS NULL OR DatevKey = 0)'
        # Die Angaben der Quelle zum Satz (Zeitpunkt, Satznummer, Stapeltext) in die Nebentabelle; ein zweiter Lauf mit derselben Datei schreibt nichts
        # (``WHERE EXISTS``: Beim Nachspielen des Replay-Logs kann der Satz fehlen – sein INSERT steht nicht im Log –, dann geschieht nichts)
        source_sql = ('INSERT INTO BookingSources (Booking_ID, Stamp, SourceRow, StackText) '
                      'SELECT ?,?,?,? WHERE EXISTS (SELECT 1 FROM Bookings WHERE ID = ?) '
                      'ON CONFLICT(Booking_ID) DO UPDATE SET Stamp = excluded.Stamp, SourceRow = excluded.SourceRow, StackText = excluded.StackText '
                      'WHERE Stamp IS NOT excluded.Stamp OR SourceRow IS NOT excluded.SourceRow OR StackText IS NOT excluded.StackText')
        # Ein Satz, dessen Konto ein früherer Lauf nicht kannte, bekommt es – nur die leere Seite
        account_sql = 'UPDATE Bookings SET COA_ID = COALESCE(COA_ID, ?), CounterCOA_ID = COALESCE(CounterCOA_ID, ?) WHERE ID = ?'
        # Eine verwaiste Zeile, die WISO unter neuer Quellgruppe neu angelegt hat, bekommt die neue Gruppe – nur diese Spalte
        regroup_sql = 'UPDATE Bookings SET SourceGroup = ? WHERE ID = ?'
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            cursor = tx.conn.cursor()
            links, excluded = self._link_assets(assets, result, cursor)
            coa_map = self._coa_map(cursor)
            number_of = dict(cursor.execute('SELECT ID, AccountNumber FROM ChartOfAccounts').fetchall())
            cursor.execute("SELECT DISTINCT SourceGroup FROM Bookings "
                           "WHERE SourceGroup IS NOT NULL AND SourceGroup <> ''")
            known_groups = {row[0] for row in cursor.fetchall()}
            pools = {}
            created_for = set()
            bank_ids = self._get_bank_coa_ids(cursor)
            on_bank = {}       # neu angelegte Sätze auf einem eigenen Konto: (Datum, Betrag, Gegenkonto, Beleg-Nr. oder Text) -> ihre Konten
            handled = set()    # die Zeilen ohne Quellgruppe, die dieser Lauf einem Satz gegeben oder angelegt hat

            def csv_rows(key):
                """Zeilen des CSV-Imports zu (Datum, Betrag, Konto) als Paar
                (Beleg-Nrn. beim Laden, noch freie Zeilen); je Schlüssel einmal
                geladen – vor den eigenen Einfügungen dieses Laufs, die so nie
                Kandidaten sind – und von den Aufrufern nacheinander verbraucht.
                Die Beleg-Nr. wird in Python verglichen, damit Leerraum nicht zählt."""
                if key not in pools:
                    cursor.execute(
                        "SELECT ID, DocumentNumber, CounterCOA_ID, Text, EntryForm, TaxRate, TaxAmount, DatevKey "
                        f"FROM Bookings WHERE {_CSV_ROWS_SQL} "
                        "AND DateBooking = ? AND Amount = ? AND COA_ID IS ? "
                        "ORDER BY ID", key)
                    rows = [_CsvRow(row[0], _squash(row[1]), row[2],
                                    _comparable(row[3]), row[3] or '', row[4], row[5], row[6], row[7])
                            for row in cursor.fetchall() if row[0] not in handled]
                    pools[key] = ({row.doc for row in rows}, rows)
                return pools[key]

            # Einmal über alle Sätze: Schlüssel mit verschiedenen Gegenkonten sind
            # mehrdeutig (auch Sätze, die schon eine SourceGroup haben, zählen mit; künftige
            # AfA-Sätze nicht – sie kommen nie in die Bücher und nehmen keinem Satz eine Übernahme).
            prepared = []
            counters = {}
            legacy_counters = {}
            accounts = {}      # dasselbe für die Ersatzsuche: gleicher Satz, verschiedene Konten
            for booking in bookings:
                coa = coa_map.get(booking.account)
                counter_coa = coa_map.get(booking.counter_account)
                amount = to_minor(booking.amount or 0)
                number = _squash(booking.document_number)
                text = _comparable(_as_csv_text(booking.text))
                key = (booking.date, amount, coa, number, text)
                if not booking.future_depreciation:
                    counters.setdefault(key, set()).add(counter_coa)
                    if booking.legacy_amount is not None:
                        legacy_counters.setdefault(
                            (booking.date, to_minor(booking.legacy_amount), coa, number, text),
                            set()).add(counter_coa)
                    accounts.setdefault((booking.date, amount, number, text, counter_coa),
                                        set()).add(coa)
                prepared.append((booking, coa, counter_coa, amount, number, text, key))
            ambiguous = {key for key, seen in counters.items() if len(seen) > 1}
            # dasselbe für die Beträge der Regel von 2.0.x (Konten 1000–1099): Sätze, die sich nur im
            # Gegenkonto unterscheiden, lassen sich keiner Zeile sicher zuordnen
            legacy_ambiguous = {key for key, seen in legacy_counters.items() if len(seen) > 1}
            # Die Ersatzsuche kennt das Konto der CSV-Zeile nicht: Unterscheiden sich
            # zwei Sätze nur im Konto (z. B. zwei gleich hohe Löhne auf zwei
            # Personenkonten), ließe sich nicht sagen, welche Zeile zu welchem gehört.
            ambiguous_accounts = {key for key, seen in accounts.items() if len(seen) > 1}

            # Verwaiste Zeilen: Sätze eines früheren Imports, deren Quellgruppe in keinem Satz dieser Datei mehr vorkommt –
            # auch nicht als künftiger AfA-Satz (er kommt nicht in die Bücher, seine Gruppe steht aber in der Datei). Einmal
            # gelesen, in Python gegen die Gruppen der Datei gefiltert und nach (Datum, Konto, Gegenkonto, Betrag) abgelegt
            # (jeweils nach ID): Der Lauf bleibt linear, es gibt keine IN-Liste mit tausenden Werten.
            file_groups = {entry[0].group for entry in prepared if entry[0].group}
            orphans = {}
            cursor.execute("SELECT ID, DateBooking, COA_ID, CounterCOA_ID, Amount, EntryForm, Text, TaxRate, DatevKey, "
                           "DocumentNumber, SourceGroup FROM Bookings "
                           "WHERE BookingType = 'entry' AND SourceGroup IS NOT NULL AND SourceGroup <> '' ORDER BY ID")
            for row in cursor.fetchall():
                if row[10] not in file_groups:
                    orphans.setdefault((row[1], row[2], row[3], row[4]), []).append(row)

            group_pools = {}

            def group_rows(group):
                """Zeilen einer schon importierten Gruppe (Re-Import), je Gruppe einmal geladen und
                von den Aufrufern nacheinander verbraucht."""
                if group not in group_pools:
                    cursor.execute(f"{_NOTED_ROWS_SQL} WHERE b.BookingType = 'entry' AND b.SourceGroup = ? ORDER BY b.ID", (group,))
                    group_pools[group] = cursor.fetchall()
                return group_pools[group]

            def note_conflict(row_id, date, minor, text, stored, fresh):
                result['form_conflicts_count'] += 1
                if len(result['form_conflicts']) < MAX_ADOPTED_ROWS:
                    result['form_conflicts'].append(
                        {'id': row_id, 'date': date, 'amount': float(from_minor(minor)),
                         'text': text or '', 'stored': stored, 'fresh': fresh})

            def deviates(stored, fresh):
                """Weicht die gespeicherte Form von der des frischen Imports ab? Zwei Spiegel
                sind sich einig – ob ihr Betrag auf dem Konto oder dem Gegenkonto steht, sagt die
                Form selbst."""
                return stored != fresh and not (stored in MIRROR_FORMS and fresh in MIRROR_FORMS)

            def in_books(booking, year, link, row=None, row_id=None):
                """Der AfA-Satz zum Planjahr ``year`` steht in den Büchern: Der Lauf merkt sich das Jahr mit
                dem Betrag, den die Bücher führen, und ein geplantes Jahr der App wird am Ende des Laufs
                ``booked`` (siehe dort) – eines, das die App selbst gebucht hat, bleibt. Kein AfA-Satz
                (``year`` leer): nichts.

                ``row`` ist die Zeile in den Büchern als ``(Betrag, COA_ID, CounterCOA_ID, EntryForm)``; ohne
                sie liest ``row_id`` sie. Der Betrag des Satzes ist seine **Wirkung auf das Anlagekonto**
                (``depreciation_effect``): Abschreibung +|Betrag|, Korrektur (Anlagekonto im Soll) −|Betrag|;
                mehrere Sätze eines Jahres summieren sich."""
                if year is None:
                    return
                if row is None:
                    row = cursor.execute('SELECT Amount, COA_ID, CounterCOA_ID, EntryForm FROM Bookings '
                                         'WHERE ID = ?', (row_id,)).fetchone()
                minor, row_coa, row_counter, row_form = row
                key = (booking.inventory_id, year)
                booked_amounts[key] = booked_amounts.get(key, 0) + depreciation_effect(
                    row_form, minor, number_of.get(row_coa), number_of.get(row_counter))
                if link is not None and link.asset_id is not None:
                    raise_rows[key] = link.asset_id

            def fill_datev_key(booking, row_id, row_rate, row_key):
                """Der BU-Schlüssel der Datenbank (oder das Kennzeichen 0 „die Quelle nennt keinen“, ``_source_key``) an die wiedererkannte
                Zeile – nur ihre Spalte ``DatevKey``, nur wenn sie noch leer ist und denselben Steuersatz trägt wie der WISO-Satz
                (``datev_keys_filled`` zählt einen Schlüssel, ``datev_no_key_marked`` die 0; ein zweiter Lauf findet nichts mehr). Das
                Kennzeichen 0 gilt dabei als leer: Nennt die Quelle später doch einen Schlüssel, ersetzt er die 0 – sonst bliebe der Satz
                still ohne Schlüssel. Trägt sie
                einen anderen Satz – der Nutzer hat ihn geändert –, bleibt sie ohne Schlüssel (``datev_key_rate_mismatches``, nur für einen
                echten Schlüssel): Der Schlüssel gehört zum Satz, für den WISO ihn geschrieben hat."""
                value = _source_key(booking)
                if value is None or (row_key is not None and not (is_no_key(row_key) and value != 0)):
                    return
                if not _same_rate(row_rate, booking.tax_rate):
                    if value != 0:
                        result['datev_key_rate_mismatches'] += 1
                    return
                params = (value, row_id)
                cursor.execute(datev_key_sql, params)
                if cursor.rowcount > 0:
                    if value == 0:
                        result['datev_no_key_marked'] += 1
                        tx.log.append((datev_key_sql, params, 'WISO-Datenbank-Import: Satz ohne BU-Schlüssel der Quelle gekennzeichnet'))
                    else:
                        result['datev_keys_filled'] += 1
                        tx.log.append((datev_key_sql, params, 'WISO-Datenbank-Import: BU-Schlüssel nachgetragen'))

            def note_source(booking, row_id, logged, sure=True):
                """Die Angaben der Quelle (Zeitpunkt, Satznummer, Stapeltext) zum Satz ``row_id`` in ``BookingSources`` – nur dort, ``Bookings`` bleibt, wie es ist.
                Ohne eine der drei Angaben geschieht nichts, ebenso, wenn nicht sicher ist, dass die Zeile die des Satzes ist (``sure``); ein zweiter Lauf mit
                derselben Datei schreibt nichts (Bedingung des Upsert)."""
                if placed is not None and booking.source_id is not None:
                    placed[booking.source_id] = (row_id, not logged)       # ``logged`` ist genau dann falsch, wenn der Lauf die Zeile angelegt hat
                if not sure or (booking.stamp is None and booking.source_id is None and booking.stack_text is None):
                    return
                params = (row_id, booking.stamp, booking.source_id, booking.stack_text, row_id)
                cursor.execute(source_sql, params)
                if cursor.rowcount > 0:
                    result['sources_noted'] += 1
                    if logged:
                        tx.log.append((source_sql, params, 'WISO-Datenbank-Import: Angaben der Quelle zum Satz'))

            def claim(booking, row, sure=True):
                """Die Zeile in den Büchern ist die des Satzes: Ein Spiegel des Bestands wird gezählt, eine abweichende
                Form nur gemeldet, der BU-Schlüssel nachgetragen (``fill_datev_key``). Die Zeile selbst bleibt, wie sie ist.
                Liefert sie als ``(Betrag, COA_ID, CounterCOA_ID, EntryForm)`` – so steht jede wiedererkannte Zeile in
                ``exact``. ``row`` beginnt mit ``ID, DateBooking, COA_ID, CounterCOA_ID,
                Amount, EntryForm, Text, TaxRate, DatevKey``; weitere Spalten werden nicht gelesen. ``sure`` wie in ``note_source``."""
                row_id, _date, row_coa, row_counter, row_amount, stored, row_text, row_rate, row_key = row[:9]
                if stored == FORM_MIRROR_LEGACY and booking.form == FORM_MIRROR_COA:
                    result['legacy_mirrors'] += 1
                elif stored and deviates(stored, booking.form):
                    note_conflict(row_id, booking.date, row_amount, row_text, stored, booking.form)
                fill_datev_key(booking, row_id, row_rate, row_key)
                note_source(booking, row_id, True, sure)
                return row_amount or 0, row_coa, row_counter, stored

            def content(date, amount, number, rate):
                """Was an Satz und Zeile außer dem Text gleichen muss, wenn sie einander ohne ihre Konten erkennen sollen."""
                return date, abs(amount or 0), number, percent(rate)

            contents = {}

            def row_content(row):
                """:func:`content` einer Zeile, je Zeile einmal gerechnet."""
                if row[0] not in contents:
                    contents[row[0]] = content(row[1], row[4], _squash(row[10]), row[7])
                return contents[row[0]]

            def own_row(booking, coa, counter_coa, amount, number, text, step):
                """Die Zeile der bekannten Gruppe, die dem Satz genau gleicht (Datum, Konto, Gegenkonto, |Betrag|), oder ``None``. Vier Schritte, jeder über
                alle Sätze, bevor der nächste beginnt: die Zeile mit seinem Vermerk (``noted``), die ihm ganz gleicht (``whole``: auch Text, Beleg-Nr.,
                Vorzeichen und Steuersatz), die mit seinem Text (``text``), jede andere (``any``) – nie die eines anderen Satzes der Datei: Fehlt der eigene,
                weil der Nutzer ihn gelöscht hat, trüge sonst ein gleicher Satz dessen Zahlung."""
                if step == 'whole':
                    wanted = content(booking.date, amount, number, booking.tax_rate)
                    return next((row for row in group_rows(booking.group) if (row[2], row[3], row[4]) == (coa, counter_coa, amount)
                                 and row[9] not in file_rows and row_content(row) == wanted and row_has_text(row, text)), None)
                same = [row for row in group_rows(booking.group)
                        if row[1] == booking.date and row[2] == coa and row[3] == counter_coa and abs(row[4]) == abs(amount)
                        and ((row[9] is not None and row[9] == booking.source_id) if step == 'noted'
                             else row[9] not in file_rows and (step == 'any' or row_has_text(row, text)))]
                # Gleichen sich mehrere Zeilen: erst die mit dem Betrag des Satzes, darunter die mit seinem Steuersatz –
                # der Schlüssel eines Satzes soll nicht an der Zeile eines anderen hängen
                signed = [r for r in same if r[4] == amount] or same
                return next((r for r in signed if _same_rate(r[7], booking.tax_rate)), signed[0] if signed else None)

            def opened(row, text, coa, counter_coa, amount, form):
                """Hat die Zeile den Text des Satzes und seine Konten bis auf eine leere Seite, zu der die Datei inzwischen ein Konto nennt? So steht sie da,
                wenn ein früherer Lauf es nicht kannte (etwa ohne den Standard-Kontenrahmen). In derselben Form gleicht auch das Vorzeichen; in einer anderen
                (das Konto ist ein Zahlungskonto) sagt es nichts, und die Zeile bleibt ohnehin, wie sie ist (``fill_accounts``)."""
                return (None in row[2:4] and row[2] in (None, coa) and row[3] in (None, counter_coa) and (row[2], row[3]) != (coa, counter_coa)
                        and (row[5] != form or row[4] == amount) and row_has_text(row, text))

            def fill_accounts(booking, row, coa, counter_coa):
                """Der Zeile die leere Kontoseite nachtragen (``accounts_filled``) und sie so zurückgeben. Liest der Import den Satz mit dem Konto anders
                (es ist ein Zahlungskonto), bleibt sie, wie sie ist: Kein Import ändert die Form einer Zeile – ``claim`` meldet sie dann. Eine ohne Form
                bleibt ebenso, sie zählt in ``accounts_unclear``."""
                if row[5] != booking.form:
                    result['accounts_unclear'] += row[5] is None
                    return row
                params = (coa, counter_coa, row[0])
                cursor.execute(account_sql, params)
                tx.log.append((account_sql, params, 'WISO-Datenbank-Import: fehlendes Konto nachgetragen'))
                result['accounts_filled'] += 1
                return (*row[:2], coa, counter_coa, *row[4:])

            def year_row(booking, year):
                """Nachweis für einen AfA-Satz, dem keine Zeile seiner bekannten Gruppe genau gleicht: Hat die
                Gruppe noch eine freie Zeile mit einem Datum im Planjahr ``year`` (gleich welcher Betrag, welcher
                Tag, welche Konten), hat der Nutzer den Satz geändert, und das Jahr steht in den Büchern. Die Zeile
                wird verbraucht – sie dient höchstens einem AfA-Satz als Nachweis. Liefert sie als ``(Betrag,
                COA_ID, CounterCOA_ID, EntryForm)``; ohne Planjahr (kein AfA-Satz) oder ohne Zeile ``None``."""
                if year is None:
                    return None
                pool = group_rows(booking.group)
                row = next((r for r in pool if str(r[1] or '')[:4] == str(year)), None)
                if row is None:
                    return None
                pool.remove(row)
                return row[4] or 0, row[2], row[3], row[5]

            def row_has_text(row, text):
                """Gleicht der Text der Zeile dem des Satzes (``text`` in der Vergleichsform)? Eine Zeile aus einem früheren
                Import der Datenbank trägt den Text wie der Satz (latin-1: beide umsetzen), eine übernommene CSV-Zeile den
                ihrer CSV (cp1252: nur der Satz wird umgesetzt)."""
                return text in (_comparable(row[6]), _comparable(_as_csv_text(row[6])))

            # Beträge der Datei je (Datum, Konto, Gegenkonto, Beleg-Nr.): Hat die Datei selbst einen Satz mit dem Betrag einer
            # Zeile, gehört sie diesem – sie wird nicht mit umgekehrtem Vorzeichen einem anderen Satz zugeordnet
            file_amounts = {(booking.date, coa, counter_coa, number, amount)
                            for booking, coa, counter_coa, amount, number, _text, _key in prepared}

            def fits(row, spec, booking, coa, counter_coa, amount, number, text):
                """Passt die verwaiste Zeile in diesem Durchgang (``_REGROUP_PASSES``) zum Satz? Datum, Konto, Gegenkonto und
                Betrag (im umgekehrten Durchgang der umgekehrte) stimmen schon – die Zeilen liegen unter diesem Schlüssel."""
                doc_rule, text_rule, flipped = spec
                if not _same_rate(row[7], booking.tax_rate):
                    return False
                row_number = _squash(row[9])
                if flipped and (row[5] != FORM_MIRROR_LEGACY
                                or any((booking.date, coa, counter_coa, key_number, row[4]) in file_amounts
                                       for key_number in (number, row_number))):
                    return False
                if doc_rule == 'same':
                    return bool(number) and row_number == number and (text_rule == 'any' or row_has_text(row, text))
                if doc_rule == 'none':
                    numbers_fit = not number and not row_number
                else:                                         # 'added': in WISO nachgetragen
                    numbers_fit = bool(number) and not row_number
                return numbers_fit and bool(text) and row_has_text(row, text)

            # Re-Import: Erst werden die genauen Treffer ALLER Sätze aller bekannten Gruppen vergeben, erst danach
            # dienen die übrigen Zeilen als Nachweis für einen geänderten AfA-Satz (``year_row``). Sonst nähme der
            # Satz, dessen Zeile der Nutzer gelöscht hat, die Zeile eines anderen Satzes derselben Gruppe und
            # desselben Jahres – und dieser stünde dann ohne Zeile da.
            # ``exact``: Index des Satzes -> seine Zeile in den Büchern als ``(Betrag, COA_ID, CounterCOA_ID, EntryForm)``, ohne Zeile ``None``
            file_rows = {booking.source_id for booking in bookings if booking.source_id is not None}
            in_known = [(index, entry) for index, entry in enumerate(prepared) if entry[0].group and entry[0].group in known_groups]
            found = {}                                         # Index des Satzes -> seine Zeile; jede gehört höchstens einem
            places = {index: ((booking.group, *content(booking.date, amount, number, booking.tax_rate)), (text, coa, counter_coa, amount, booking.form))
                      for index, (booking, coa, counter_coa, amount, number, text, _key) in in_known}
            alike_in_file = Counter((place, kind[0]) for place, kind in places.values())
            guessed = set()                                    # Sätze, deren Zeile keinen Vermerk bekommt

            def take_own_rows(step):
                """Ein Schritt von ``own_row`` über alle Sätze. Fehlt der Zeile ein Konto, sind verschiedene unbekannte Konten nicht zu unterscheiden: Den
                Vermerk bekommt sie nur, wenn sie dem Satz sonst ganz gleicht und die Datei keinen zweiten solchen hat – ein späterer Lauf vertraut ihm."""
                for index, (booking, coa, counter_coa, amount, number, text, _key) in in_known:
                    row = own_row(booking, coa, counter_coa, amount, number, text, step) if index not in found else None
                    if row is not None:
                        group_rows(booking.group).remove(row)
                        found[index] = row
                        if None in row[2:4] and step != 'noted' and (step != 'whole' or alike_in_file[places[index][0], text] > 1):
                            guessed.add(index)

            def take_open_rows():
                """Zeilen mit einer leeren Kontoseite (``opened``): Erst bekommt jeder Satz die mit seinem Vermerk, dann jede ohne einen, der ihr bis auf das
                Konto ganz gleicht – kommen dafür Sätze mit verschiedenen Konten in Frage, bleibt sie leer."""
                waiting, by_source = defaultdict(lambda: defaultdict(deque)), {}       # Inhalt -> (Text, Konten …) -> Sätze ohne Zeile; Satznummer -> Satz
                for index, (place, kind) in places.items():
                    if index not in found:
                        waiting[place][kind].append(index)
                        by_source[prepared[index][0].source_id] = index

                def meant(row, place):
                    """Der Satz, dem die Zeile gehört, oder ``None``."""
                    kinds = [kind for kind in waiting.get(place, ()) if opened(row, *kind)]
                    if row[9] is not None:
                        index = by_source.pop(row[9], None)
                        return index if index is not None and places[index][0] == place and places[index][1] in kinds else None
                    if len({kind[1:3] for kind in kinds}) != 1:
                        return None
                    return next((index for kind in kinds for index in iter_free(waiting[place][kind])), None)

                def iter_free(queue):
                    while queue:
                        index = queue.popleft()
                        if index not in found:
                            yield index

                for noted, (group, rows) in itertools.product((True, False), group_pools.items()):
                    given = set()
                    for row in rows:
                        index = meant(row, (group, *row_content(row))) if None in row[2:4] and (row[9] is not None) is noted else None
                        if index is not None:
                            given.add(row[0])
                            found[index] = fill_accounts(prepared[index][0], row, *prepared[index][1:3])
                    rows[:] = [row for row in rows if row[0] not in given]

            take_own_rows('noted')
            take_own_rows('whole')
            take_open_rows()
            take_own_rows('text')
            take_own_rows('any')
            result['accounts_unclear'] += sum(None in row[2:4] for rows in group_pools.values() for row in rows)
            exact = {}
            for index, (booking, coa, counter_coa, amount, _number, text, _key) in in_known:
                exact[index] = claim(booking, found[index], index not in guessed) if index in found else None
                if index in found or (booking.legacy_account is None and booking.legacy_counter_account is None):
                    continue
                # Ein Import bis 2.2.4 hat den Satz auf das Basiskonto geschrieben statt auf das Unterkonto: Die Zeile
                # bleibt, wie sie ist, und wird nur gezählt.
                old = _row_on_base_account(group_rows(booking.group), booking, coa_map, coa, counter_coa, amount, text)
                if old is not None:
                    group_rows(booking.group).remove(old)
                    result['subaccount_rows'] += 1
                    if placed is not None and booking.source_id is not None:
                        placed[booking.source_id] = (old[0], False)          # die Zeile des Satzes, schon vor diesem Lauf in den Büchern
                    exact[index] = old[4] or 0, old[2], old[3], old[5]

            # Zeilen ohne Quellgruppe, die ein früherer Lauf mit der Nummer eines Satzes vermerkt hat: Die Quelle nennt zu ihm keinen Vorgang, oder ein
            # Satz seines Vorgangs blieb draußen (``held``, unten). Höchstens eines von Datum, Konten, Betrag und Text darf abweichen – der Nutzer hat es
            # geändert, die Zeile bleibt, wie sie ist. Sonst ist es womöglich ein anderer Satz: neu anlegen
            noted_rows = {}
            for row in cursor.execute(f"{_NOTED_ROWS_SQL} WHERE b.BookingType = 'entry' AND COALESCE(b.SourceGroup, '') = '' "
                                      "AND s.SourceRow IS NOT NULL ORDER BY b.ID").fetchall():
                noted_rows.setdefault(row[9], []).append(row)
            new_groups = []                                    # (Quellgruppe, Zeile): was die Zeile trägt, wenn kein Satz des Vorgangs draußen bleibt
            for index, (booking, coa, counter_coa, amount, number, text, _key) in enumerate(prepared):
                if exact.get(index) is not None or booking.source_id not in noted_rows:
                    continue
                # Eine leere Kontoseite weicht nicht ab: Ein früherer Lauf kannte das Konto nicht
                alike = [((row[1] == booking.date) + (row[2] in (None, coa) and row[3] in (None, counter_coa)) + (abs(row[4] or 0) == abs(amount))
                          + row_has_text(row, text), row) for row in noted_rows[booking.source_id]]
                points, row = max(alike, key=lambda pair: pair[0])
                if points < 3:
                    continue
                handled.add(row[0])
                if booking.group:
                    new_groups.append((booking.group, row[0]))
                if (row_content(row) == content(booking.date, amount, number, booking.tax_rate)
                        and opened(row, text, coa, counter_coa, amount, booking.form)):
                    exact[index] = claim(booking, fill_accounts(booking, row, coa, counter_coa))
                    continue
                result['accounts_unclear'] += any(stored is None and fresh is not None for stored, fresh in ((row[2], coa), (row[3], counter_coa)))
                if row[1] == booking.date and (row[2], row[3]) == (coa, counter_coa) and abs(row[4] or 0) == abs(amount):
                    exact[index] = claim(booking, row)
                else:
                    note_source(booking, row[0], True)
                    exact[index] = row[4] or 0, row[2], row[3], row[5]

            # Neu angelegte Sätze: Jeder Satz mit unbekannter Quellgruppe (WISO hat die Buchung neu angelegt) bekommt – vor der
            # Übernahme aus dem CSV-Import und vor dem Neuanlegen – seine verwaiste Zeile, wenn es eine gibt. Die Zuordnung steht
            # fest, bevor die Hauptschleife läuft, und hängt nicht von der Reihenfolge der Sätze in der Datei ab: Die Durchgänge
            # (``_REGROUP_PASSES``) gehen über ALLE diese Sätze in einer festen Ordnung nach ihrem Inhalt, die Zeilen eines
            # Schlüssels nach ID; eine Zeile dient höchstens einem Satz, ein Satz bekommt höchstens eine Zeile. Ein Treffer zählt
            # wie eine Zeile der bekannten Gruppe (``exact``); ein Satz ohne Treffer fehlt dort und geht den bisherigen Weg. Ein
            # Satz ohne Quellgruppe hat keine neue Gruppe zu setzen und nimmt nicht teil.
            def content_order(item):
                booking, coa, counter_coa, amount, number, _text, _key = item[1]
                return (booking.date or '', coa or 0, counter_coa or 0, amount, number, booking.text or '',
                        booking.tax_rate or 0.0, booking.datev_key or 0, booking.group, booking.source_id or 0)

            unknown = sorted(((index, entry) for index, entry in enumerate(prepared)
                              if entry[0].group and entry[0].group not in known_groups and index not in exact), key=content_order)
            taken = {}                                        # Index des Satzes -> seine verwaiste Zeile
            for spec in (_REGROUP_PASSES if orphans else ()):
                for index, (booking, coa, counter_coa, amount, number, text, _key) in unknown:
                    pool = orphans.get((booking.date, coa, counter_coa, -amount if spec[2] else amount))
                    if index in taken or not pool:
                        continue
                    row = next((r for r in pool if fits(r, spec, booking, coa, counter_coa, amount, number, text)), None)
                    if row is not None:
                        pool.remove(row)
                        taken[index] = row
            for index, (booking, coa, counter_coa, amount, number, text, _key) in unknown:
                row = taken.get(index)
                if row is None:
                    continue
                new_groups.append((booking.group, row[0]))
                result['regrouped_rows'] += 1
                if not row_has_text(row, text):
                    result['regrouped_text_differs'] += 1
                exact[index] = claim(booking, row)

            adopted = []                                      # die Sätze, die eine Zeile des CSV-Imports übernehmen
            fresh = []                                        # die Sätze, die dieser Lauf neu anlegt
            for index, (booking, coa, counter_coa, amount, number, text, key) in enumerate(prepared):
                # AfA-Satz: sein Planjahr und – wenn die Anlage am Abgleich teilnimmt – die Anlage der App
                # und ihre Planzeile des Jahres (Status, von der App gebucht)
                year = booking.depreciation_year if booking.is_depreciation else None
                participates = year is not None and booking.inventory_id not in excluded
                link = (links.get(booking.inventory_id) or _NO_ASSET) if participates else None
                plan = link.years.get(year) if participates else None
                known = index in exact
                if known and exact[index] is not None:
                    # Re-Import: Die Zeile des Satzes steht schon, wie sie ist – neu angelegt wird nichts.
                    in_books(booking, year, link, exact[index])
                    result['skipped'] += 1
                    if booking.future_depreciation:
                        result['future_depreciations_kept'] += 1
                    continue
                if booking.future_depreciation:
                    # Ein künftiger AfA-Satz kommt nie in die Bücher (gebucht wird im Jahr selbst in der App):
                    # weder neu noch aus einer CSV-Zeile, kein Nachtrag, kein Konflikt mit der App. Was ein
                    # früherer Import schon geschrieben hat, bleibt – auch geändert (eine Zeile der Gruppe im
                    # Planjahr genügt).
                    kept = year_row(booking, year) if known else None
                    if kept is not None:
                        in_books(booking, year, link, kept)
                        result['skipped'] += 1
                        result['future_depreciations_kept'] += 1
                    else:
                        result['future_depreciations_skipped'] += 1
                    continue
                if participates and plan is not None and plan[1]:
                    # Die App hat die AfA dieses Jahres selbst gebucht: Der Satz der Datenbank käme
                    # als zweiter dazu.
                    depreciation_cases.setdefault((booking.inventory_id, year),
                                                  {'anlage': link.name, 'jahr': year})
                    continue
                if known:
                    # Keine Zeile der Gruppe passt genau. Ein AfA-Satz mit einer Zeile der Gruppe im Planjahr ist
                    # vom Nutzer geändert: Das Jahr steht in den Büchern, nichts wird angelegt.
                    changed = year_row(booking, year)
                    if changed is not None:
                        in_books(booking, year, link, changed)
                        result['skipped'] += 1
                        continue
                    # Sonst bleibt der Satz weg (der Nutzer kann die Buchung gelöscht haben). Nachgetragen wird
                    # nur der AfA-Satz eines geplanten Jahres, dessen Planzeile es in der App gibt – ein früherer
                    # Lauf hat ihn als künftig übersprungen, die Gruppe trägt mehrere Jahre – und der Satz einer
                    # abgegangenen Anlage nach ihrem Abgangsjahr: Ein Lauf vor seinem Datum hat ihn weggelassen
                    # (``WisoBooking.after_disposal_year``), eine Planzeile gibt es für das Jahr nicht. Ein von der
                    # App gebuchtes Jahr ist oben schon abgehandelt.
                    if not ((participates and plan is not None and plan[0] == 'planned') or booking.after_disposal_year):
                        result['skipped'] += 1
                        continue
                if booking.account is not None and coa is None:
                    result['unresolved_accounts'] += 1
                if booking.counter_account is not None and counter_coa is None:
                    result['unresolved_accounts'] += 1

                searched = [(booking.date, amount, coa)]
                loaded, free = csv_rows(searched[0])
                match = _matching_row([row for row in free if row.doc == number],
                                      counter_coa, text, locked=key in ambiguous)
                found_without_account = False
                if (match is None and coa is not None and number not in loaded
                        and (booking.date, amount, number, text, counter_coa)
                        not in ambiguous_accounts):
                    searched.append((booking.date, amount, None))
                    free = csv_rows(searched[1])[1]
                    match = _matching_row([row for row in free if row.doc == number],
                                          counter_coa, text, fallback=True)
                    found_without_account = match is not None
                flipped = False
                if (match is None and booking.form == FORM_MIRROR_COA and coa is not None
                        and counter_coa is not None
                        and (booking.date, -amount, coa, number, text) not in counters):
                    # Ein Spiegel des Bestands mit umgekehrtem Vorzeichen: gleiche Buchung, der
                    # Betrag steht auf dem Gegenkonto. Das Gegenkonto muss gleich sein (locked).
                    free = csv_rows((booking.date, -amount, coa))[1]
                    match = _matching_row(
                        [row for row in free
                         if row.doc == number and row.form == FORM_MIRROR_LEGACY],
                        counter_coa, text, locked=True)
                    flipped = match is not None
                legacy_stock = False
                if (match is None and booking.legacy_amount is not None
                        and coa is not None and counter_coa is not None):
                    # Berührt der Satz ein Konto 1000–1099, hat eine ältere Version die CSV-Zeile mit
                    # dem Betrag ihrer Regel gespeichert. Sonst dieselben Schutzregeln wie oben; eine
                    # Zeile, die ein anderer Satz der Datenbank mit diesem Betrag beansprucht, ist keine.
                    legacy_minor = to_minor(booking.legacy_amount)
                    legacy_key = (booking.date, legacy_minor, coa, number, text)
                    if legacy_minor != amount and legacy_key not in counters:
                        free = csv_rows(legacy_key[:3])[1]
                        match = _matching_row([row for row in free if row.doc == number],
                                              counter_coa, text, locked=legacy_key in legacy_ambiguous)
                        legacy_stock = match is not None
                if match is not None:
                    free.remove(match)
                    stored = match.form
                    form_value = None
                    params_fill = (coa, counter_coa, booking.tax_rate,
                                   self._minor_opt(booking.tax_amount))
                    if legacy_stock:
                        # Betrag und Form der älteren Version bleiben, und die Übernahme füllt nichts
                        # (Konten, Steuer): der Steuerbetrag der Datenbank trüge das Vorzeichen des
                        # neuen Betrags, und neue Konten verlangten eine Form, die zu ihm passt.
                        result['legacy_stock_rows'] += 1
                        params_fill = (None, None, None, None)
                    elif not stored or found_without_account or (
                            match.counter is None and counter_coa is not None):
                        # Zeile ohne Form, oder die Übernahme füllt ein fehlendes Konto: Die Konten
                        # des Satzes ändern sich, also gilt die Form des Imports für sie
                        form_value = booking.form
                    elif stored == FORM_MIRROR_LEGACY and booking.form == FORM_MIRROR_COA:
                        result['legacy_mirrors'] += 1        # bleibt, wie sie ist
                    elif deviates(stored, booking.form):
                        note_conflict(match.id, booking.date, -amount if flipped else amount,
                                      match.shown, stored, booking.form)
                    # Der BU-Schlüssel geht nur an die Zeile, die nach dem UPDATE denselben Steuersatz trägt wie der
                    # WISO-Satz: Das UPDATE füllt den Satz nur, wenn Satz und Steuerbetrag der Zeile leer sind
                    key_value = None
                    source_key = _source_key(booking)
                    if source_key is not None and match.key is None:
                        row_rate = params_fill[2] if match.rate is None and match.tax_amount is None else match.rate
                        if _same_rate(row_rate, booking.tax_rate):
                            key_value = source_key
                        elif source_key != 0:
                            result['datev_key_rate_mismatches'] += 1
                    adopted.append((booking, match.id, (*params_fill, recipients.get(booking.invoice_id) or None, form_value, key_value, match.id),
                                    year, link))
                    handled.add(match.id)
                    continue

                fresh.append((booking, coa, counter_coa, amount, number, text, searched, year, link))

            # Welche Sätze bleiben draußen, weil die App ihren Kontoumsatz schon gebucht hat (``held``: ihre Vorgänge)? Erst jetzt steht fest, welche Buchungen
            # unter seiner Bewegung Sätze der Datei sind – auch die, die dieser Lauf übernimmt – und welche nicht. Die übrigen Zeilen eines solchen Vorgangs
            # bekommen seine Quellgruppe noch nicht: Ein Satz einer bekannten Gruppe wird nie neu angelegt, und der zurückgehaltene käme auch dann nicht, wenn
            # der Nutzer seine Buchung löscht. Bis dahin erkennt der nächste Lauf sie am Vermerk
            booked_lines = ({line for line, row_id in cursor.execute(_LINES_BOOKED_IN_APP_SQL).fetchall() if row_id not in handled}
                            if fresh else set())
            held = {booking.group for booking, *_rest in fresh if booking.group and booking.bank_line in booked_lines}
            for group, row_id in new_groups:
                if group not in held:
                    cursor.execute(regroup_sql, (group, row_id))
                    tx.log.append((regroup_sql, (group, row_id), 'WISO-Datenbank-Import: neu angelegten Satz wiedererkannt'))
            for booking, row_id, values, year, link in adopted:
                params = (booking.group if booking.group and booking.group not in held else None, *values)
                cursor.execute(adopt_sql, params)
                tx.log.append((adopt_sql, params, 'WISO-Datenbank-Import: '
                                                  'Buchung aus CSV-Import übernommen'))
                note_source(booking, row_id, True)
                result['adopted'] += 1
                if len(result['adopted_rows']) < MAX_ADOPTED_ROWS:
                    result['adopted_rows'].append(
                        {'id': row_id, 'date': booking.date,
                         'amount': booking.amount or 0.0, 'text': booking.text})
                in_books(booking, year, link, row_id=row_id)

            after_sale = {}                                   # Anlage -> die Jahre, deren AfA-Satz nach ihrem Verkauf in der App liegt
            for booking, coa, counter_coa, amount, number, text, searched, year, link in fresh:
                if link is not None and link.sold is not None and year > link.sold:
                    after_sale.setdefault(booking.inventory_id, set()).add(year)
                    continue
                if booking.bank_line in booked_lines or booking.group in held:
                    result['bank_booked_in_app'] += 1
                    if len(result['bank_booked_in_app_rows']) < MAX_BOOKED_IN_APP_ROWS:
                        result['bank_booked_in_app_rows'].append(
                            {'date': booking.date, 'amount': float(from_minor(amount)), 'account': booking.account,
                             'counter_account': booking.counter_account, 'text': booking.text or ''})
                    continue
                cursor.execute('''
                    INSERT INTO Bookings
                        (DateBooking, COA_ID, CounterCOA_ID, Amount, TaxRate,
                         TaxAmount, Text, DocumentNumber, BookingType, SourceGroup,
                         RecipientClient, EntryForm, DatevKey)
                    VALUES (?,?,?,?,?,?,?,?,'entry',?,?,?,?)
                ''', (booking.date, coa, counter_coa, amount, booking.tax_rate,
                      self._minor_opt(booking.tax_amount), booking.text,
                      booking.document_number or None, booking.group or None,
                      recipients.get(booking.invoice_id) or None, booking.form or None, _source_key(booking)))
                handled.add(cursor.lastrowid)
                note_source(booking, cursor.lastrowid, False)        # das INSERT steht nicht im Replay-Log, also auch dieser Befehl nicht
                result['imported'] += 1
                created_for.update(searched)
                if coa in bank_ids:
                    for content in (('Beleg', number), ('Text', text)):
                        if content[1]:
                            on_bank.setdefault((booking.date, amount, counter_coa, content), set()).add(coa)
                in_books(booking, year, link, (amount, coa, counter_coa, booking.form or None))

            for inventory_id, years in after_sale.items():
                link = links[inventory_id]
                result['asset_warnings'].append(f'{link.name}: {depreciation_after_sale(link.sold, years)}')

            # Nicht übernommene Kandidaten zu Schlüsseln, für die dieser Lauf einen
            # Satz neu angelegt hat: dieselbe Buchung zweimal? Das entscheidet der Nutzer.
            leftovers = {row.id: (key[0], key[1], row.shown) for key in created_for for row in pools[key][1]}
            # Dazu die Zeilen, die nur auf einem anderen eigenen Konto stehen als der neu angelegte Satz: Der Nutzer kann das Bankkonto der Bewegung
            # gewechselt haben. Beleg-Nr. oder Text müssen gleich sein
            if on_bank:
                cursor.execute('SELECT ID, DateBooking, Amount, COA_ID, CounterCOA_ID, DocumentNumber, Text FROM Bookings '
                               f"WHERE {_CSV_ROWS_SQL} AND COA_ID IN ({','.join('?' * len(bank_ids))})", sorted(bank_ids))
                for row_id, date, amount, coa, counter_coa, number, text in cursor.fetchall():
                    contents = (('Beleg', _squash(number)), ('Text', _comparable(text)))
                    if row_id not in handled and any(on_bank.get((date, amount, counter_coa, content), set()) - {coa} for content in contents):
                        leftovers[row_id] = (date, amount, text or '')
            result['possible_duplicates_count'] = len(leftovers)
            for row_id in sorted(leftovers)[:MAX_ADOPTED_ROWS]:
                date, amount, shown = leftovers[row_id]
                result['possible_duplicates'].append(
                    {'id': row_id, 'date': date,
                     'amount': float(from_minor(amount)), 'text': shown})

            # Verwaiste Zeilen, die kein Satz dieses Laufs übernommen hat – auch solche ohne Quellgruppe, deren vermerkter Satz fehlt oder nicht mehr zu
            # ihnen passt: Sie stehen weiter in den Büchern und zählen in den Auswertungen mit – der Import meldet sie, gelöscht wird nichts
            unclaimed = (row for rows in noted_rows.values() for row in rows if row[0] not in handled and row[0] not in leftovers)
            remaining = sorted((*(row for rows in orphans.values() for row in rows), *unclaimed), key=lambda row: (row[1], row[0]))
            result['orphaned_rows_count'] = len(remaining)
            result['orphaned_rows'] = [
                {'id': row[0], 'date': row[1], 'amount': float(from_minor(row[4])),
                 'account': number_of.get(row[2]), 'counter_account': number_of.get(row[3]), 'text': row[6] or ''}
                for row in remaining[:MAX_ORPHANED_ROWS]]

            result['depreciation_conflicts'] = len(depreciation_cases)
            result['depreciation_conflict_rows'] = sorted(
                depreciation_cases.values(),
                key=lambda case: (case['anlage'], case['jahr']))[:MAX_CONFLICT_ROWS]

            # Das Jahr bleibt gebucht, auch wenn Korrekturen den Betrag unter 0 drücken: dann steht 0
            booked_amounts = {key: max(0, total) for key, total in booked_amounts.items()}
            # Ein geplantes Jahr der App, dessen AfA-Satz jetzt in den Büchern steht, wird gebucht – mit dem
            # Betrag der Bücher (bei mehreren Sätzen des Jahres ihre Summe), nicht dem Planwert aus WISO. Eine
            # Planzeile, die schon ``booked`` ist, aber einen anderen Betrag trägt (Bestand aus einem Import bis
            # 2.2.5), bekommt den Betrag der Bücher – nur wenn er abweicht, sonst wird nichts geschrieben.
            for key, asset_id in raise_rows.items():
                params = (booked_amounts[key], asset_id, key[1])
                cursor.execute(_PLAN_BOOKED_SQL, params)
                if cursor.rowcount > 0:
                    tx.log.append((_PLAN_BOOKED_SQL, params,
                                   'WISO-Datenbank-Import: AfA-Planjahr als gebucht gesetzt'))
                    continue
                params = params + (booked_amounts[key],)
                cursor.execute(_PLAN_ADJUST_SQL, params)
                if cursor.rowcount > 0:
                    tx.log.append((_PLAN_ADJUST_SQL, params,
                                   'WISO-Datenbank-Import: Betrag eines gebuchten AfA-Planjahrs an die Bücher '
                                   'angeglichen'))
        return booked_amounts

    def _insert_wiso_customers(self, customers, result):
        """Kunden übernehmen; die Kundennummer bleibt die aus WISO.

        Returns die Zuordnung Kunde der Quelle (``WisoCustomer.source_id``) → Contacts.ID, die die Rechnungen
        brauchen. Vorhandene Kundennummern werden nicht angetastet – wer den
        Kontakt in uBuchhaltung schon gepflegt hat, soll ihn behalten; heißt er in der App anders, nennt ihn ``customers_differ``.
        Ein Kunde ohne Nummer oder mit der eines anderen Kunden der Datei wird nicht angelegt (``customers_refused``): Kein weiterer Lauf
        erkennte ihn wieder. Seine Rechnungen kommen trotzdem, ohne Kontakt – die Anschrift steht in ihnen selbst.
        """
        known = {contact['CustomerNumber']: contact for contact in self.fetch_contacts() if contact['CustomerNumber'] is not None}
        contacts, first = {}, {}                       # Kunde der Quelle -> Kontakt; Nummer -> der erste Kunde der Datei mit ihr
        for customer in customers:
            if customer.number is None:
                result['customers_refused'].append(customer_without_number(customer))
                continue
            number = str(customer.number)
            if first.setdefault(number, customer) is not customer:
                result['customers_refused'].append(customer_twice(customer, number, first[number]))
                continue
            if number in known:
                contacts[customer.source_id] = known[number]['ID']
                if note := customer_other_in_app(customer, number, known[number]['display_name']):
                    result['customers_differ'].append(note)
                continue
            try:
                contact_id = self.insert_contact(
                    contact_type='customer', entity_type=customer.entity_type,
                    display_name=customer.display_name or None,
                    customer_number=number, email=customer.email,
                    phone=customer.phone, notes=customer.notes,
                    address_line1=customer.address_line1, street=customer.street,
                    postal_code=customer.postal_code, city=customer.city,
                    country=customer.country,
                    company_name=customer.company_name, tax_id=customer.vat_id,
                    first_name=customer.first_name, last_name=customer.last_name)
            except ContactRefused as refusal:       # doppelte Nummer oder Kürzel: der Klartext der eigenen Klasse
                there = next((contact['ID'] for contact in self.fetch_contacts() if contact['CustomerNumber'] == number), None)
                if there is not None:               # zugleich angelegt (ein zweiter Import): Es ist dieser Kunde
                    contacts[customer.source_id] = there
                    continue
                result['errors'].append(
                    f'Kunde {number} ({customer.display_name}): {refusal}')
                continue
            except Exception:
                traceback.print_exc()
                result['errors'].append(
                    f'Kunde {number} ({customer.display_name}): {CUSTOMER_FAILED}')
                continue
            if contact_id:
                contacts[customer.source_id] = contact_id
                result['customers'] += 1
        return contacts

    def _insert_wiso_invoices(self, data, contacts, result):
        """Rechnungen samt Positionen übernehmen, in EINER Transaktion (``BEGIN IMMEDIATE``): Bricht der Lauf ab, steht keine Rechnung ohne ihre
        Positionen da – der nächste erkennte sie an der Nummer wieder und ließe sie so.

        Die Rechnungsnummer ist der Wiedererkennungsschlüssel: Was es schon gibt, bleibt unverändert (``invoices_skipped``; steht es in der App mit
        anderem Datum oder Betrag oder ohne Positionen, nennt es ``invoices_differ``). Nicht übernommen und immer genannt (``invoices_refused``): eine Rechnung ohne Nummer
        oder Datum, die zweite der Datei mit derselben Nummer und jede, die sich nicht speichern lässt – sie hält die übrigen nicht auf
        (Sicherungspunkt je Rechnung). Regeln und Texte: ``db/wiso_invoices.py``."""
        result['invoices_refused'] += [invoice_label(invoice) for invoice in data.unusable_invoices]
        with self.transaction() as tx:
            conn = tx.conn
            conn.execute('BEGIN IMMEDIATE')
            known = {row[0]: row[1:] for row in conn.execute(
                'SELECT InvoiceNumber, InvoiceDate, SumGross, EXISTS (SELECT 1 FROM InvoiceItems WHERE InvoiceId = Invoices.ID) FROM Invoices')}
            # Die eigene Firma steht als Kontakt vom Typ 'own' im Stamm; die
            # Rechnung verweist darauf und führt den Absender zusätzlich als
            # Momentaufnahme, damit spätere Änderungen alte Belege nicht ändern.
            own = conn.execute(
                "SELECT ID FROM Contacts WHERE ContactType = 'own' "
                'ORDER BY ID LIMIT 1').fetchone()
            # Bankverbindung für den Zahlungshinweis: WISO führt sie nicht an
            # der Rechnung, sondern im Briefbogen. Genommen wird das eigene
            # Geschäftskonto – ein Zahlungskonto mit IBAN, das keine Kasse ist.
            bank = conn.execute(
                'SELECT ID, BankName, Number, BIC FROM Accounts '
                "WHERE COALESCE(IsCash, 0) = 0 AND COALESCE(Number, '') != '' "
                'ORDER BY ID LIMIT 1').fetchone()
            first = {}                                 # Nummer -> die erste Rechnung der Datei mit ihr
            for invoice in data.invoices:
                if first.setdefault(invoice.number, invoice) is not invoice:
                    result['invoices_refused'].append(invoice_twice(invoice, first[invoice.number]))
                    continue
                if invoice.number in known:
                    result['invoices_skipped'] += 1
                    if note := invoice_other_in_app(invoice, *known[invoice.number]):
                        result['invoices_differ'].append(note)
                    continue
                if not readable_amounts(invoice):
                    result['invoices_refused'].append(f'{invoice_label(invoice)}: {INVOICE_UNREADABLE}')
                    continue
                due, warning = due_date(invoice)
                logged = len(tx.log)
                conn.execute('SAVEPOINT wiso_invoice')
                try:
                    invoice_id = self.insert_invoice(invoice_fields(
                        invoice, data.company, own[0] if own else None, bank, contacts.get(invoice.customer_source_id), due), tx=tx)
                    for item in invoice.items:
                        self.insert_invoice_item(item_fields(invoice, item, invoice_id), tx=tx)
                except Exception:
                    traceback.print_exc()
                    conn.execute('ROLLBACK TO wiso_invoice')
                    del tx.log[logged:]
                    result['invoices_refused'].append(f'{invoice_label(invoice)}: {INVOICE_FAILED}')
                else:
                    result['invoices'] += 1
                    result['invoice_items'] += len(invoice.items)
                    result['invoice_warnings'] += [f'Rechnung {invoice.number}: {text}' for text in (*invoice.warnings, warning) if text]
                conn.execute('RELEASE wiso_invoice')
        if bank is None and result['invoices']:
            result['invoice_warnings'].insert(0, 'Kein Geschäftskonto mit IBAN in der Kontenverwaltung – die '
                                                 'Rechnungen bleiben ohne Bankverbindung')

    def _link_wiso_invoice_payments(self, data, result):
        """Zahlungen ihren Rechnungen zuordnen – über WISOs ``INVID``, in EINER Transaktion (``BEGIN IMMEDIATE``).

        WISO hängt an jede Buchung eines Rechnungsvorgangs die Rechnungs-Id.
        Zahlung ist davon aber nur die Zeile, die ein **Zahlungskonto**
        berührt; die Forderungsbuchung (Debitor an Erlöse) trägt dieselbe Id
        und darf nicht mitgezählt werden, ebenso wenig der Weg des Geldes vom Verrechnungskonto auf die Bank,
        wenn schon ein anderer Satz der Rechnung das Geld zeigt (:func:`db.wiso_payments.split_bookings`).

        Verknüpft wird bevorzugt die **Bankbewegung** des Vorgangs – sie ist
        das, was der Kontoauszug zeigt. Fehlt sie (für alte Jahre gibt es
        keine Auszüge) oder hat die App dieser Rechnung schon ihren Rest
        zugeordnet, tritt der Buchungssatz selbst an ihre Stelle.

        Der Betrag ist der des Buchungssatzes, wie der Import ihn gespeichert hat: Bei genau
        einer liquiden Seite trägt er die Richtung der Geldbewegung (``WisoDatabase._signed``).
        WISO schreibt eine Rückzahlung an den Kunden mit vertauschten Konten (Debitor an Geld);
        nach dem Import trägt sie das umgekehrte Vorzeichen der Zahlung. Mehrere Sätze einer Rechnung
        unter derselben Bewegung ergeben EINE Zuordnung mit ihrer Summe.

        Was schon zugeordnet ist, was fehlt und was nicht zusammenpasst, entscheidet :func:`db.wiso_payments.plan_payments` je Rechnung – für alle im
        Stand vor der ersten Zuordnung dieses Laufs. Vorhandene Zuordnungen bleiben, wie sie sind. **Keine Buchung bezahlt zwei Rechnungen:** Trägt sie
        schon die Zuordnung einer anderen Rechnung, die die Datei dort nicht (mehr) führt, und hat keinen Platz für beide, wird nicht zugeordnet
        (:func:`db.wiso_payments.other_invoices`). **Hat die Quelle eine Zahlung umgehängt oder gelöst**, bleibt die alte Zuordnung stehen und wird
        genannt, auch an einer Rechnung, der die Datei keine Zahlung mehr gibt (:func:`db.wiso_payments.strays`). Alles, was der Nutzer nachsehen soll,
        steht in ``payment_warnings``; zum Entfernen einer Zuordnung rät es nur, wenn danach keine Zahlung fehlt oder der nächste Import sie wieder zuordnet.
        Zum Schluss prüft :meth:`_overbooked_payments` den fertigen Stand: Hängt an einer Buchung mehr, als sie hat, steht auch das dort.

        **Eine in der App entfernte Zuordnung kommt zurück**: Die Datenbank ist maßgeblich, und von Hand ließe sie sich nicht wieder anlegen (die Bewegung
        hat ihre Sätze schon). Damit das nicht still geschieht, nennt ``payments_added`` jede neue Zuordnung an einer Rechnung, die in der App schon
        geändert war (``Invoices.UpdatedAt``: leer, solange nur der Import sie angelegt hat).

        Eine in der App stornierte Rechnung wird zusammen mit den Belegen gelesen, die an ihre Stelle getreten sind: An der Stornorechnung hängt eine
        Erstattung (``assign_storno_refund``), an der Ersatzrechnung die umgezogene Zahlung (``_move_replaced_payments``)."""
        from importers.wiso_fdb import DEFAULT_LIQUID_ACCOUNTS

        liquid = set(DEFAULT_LIQUID_ACCOUNTS) | self._liquid_skr_accounts()
        invoices = {invoice.source_id: invoice for invoice in data.invoices if invoice.source_id is not None and gross_minor(invoice) is not None}
        in_app = {}                                   # Nummer -> die Rechnung der Datei, die :meth:`_insert_wiso_invoices` anlegt: die erste
        for source_id, invoice in invoices.items():
            in_app.setdefault(invoice.number, source_id)
        wanted = {}                                   # INVID -> ihre Sätze mit einem Zahlungskonto, in der Reihenfolge der Datei
        for booking in data.bookings:
            if booking.invoice_id in invoices and {booking.account, booking.counter_account} & liquid:
                wanted.setdefault(booking.invoice_id, []).append(booking)
        if not invoices:
            return

        with self.transaction() as tx:
            conn = tx.conn
            conn.execute('BEGIN IMMEDIATE')
            places, named = self._payment_places(conn.cursor(), data.bookings, liquid)
            stock = {row[0]: row[1:] for row in conn.execute('SELECT InvoiceNumber, ID, COALESCE(SumGross, 0), Status, UpdatedAt FROM Invoices')}
            numbers = {row[0]: number for number, row in stock.items()}
            stornos, successors = {}, {}              # stornierte Rechnung -> Stornorechnungen; dazu die Rechnungen, die sie ersetzen
            for invoice_id, cancelled, replaced in conn.execute(
                    'SELECT ID, CancelsInvoiceId, ReplacesInvoiceId FROM Invoices WHERE CancelsInvoiceId IS NOT NULL OR ReplacesInvoiceId IS NOT NULL'):
                if cancelled is not None:
                    stornos.setdefault(cancelled, []).append(invoice_id)
                successors.setdefault(cancelled if cancelled is not None else replaced, []).append(invoice_id)

            in_file = {}                              # Rechnung -> (Rechnung der Datei, ihre Zahlungen und Umbuchungen)
            app_ids = {source_id: stock[number][0] for number, source_id in in_app.items() if number in stock}                    # INVID -> Rechnung
            source_gross = {invoice_id: gross_minor(invoices[source_id]) for source_id, invoice_id in app_ids.items()}
            given = {booking_id: {app_ids[source_id] for source_id in ids if source_id in app_ids} for booking_id, ids in named.items()}
            for source_id, bookings in wanted.items():
                invoice = invoices[source_id]
                if invoice.number not in stock:
                    continue
                if in_app[invoice.number] != source_id:
                    result['payment_warnings'].append(f'Rechnung {invoice.number}: {INVOICE_TWICE}')
                    continue
                invoice_id = stock[invoice.number][0]
                split = split_bookings(bookings, liquid, DEFAULT_LIQUID_ACCOUNTS, source_gross[invoice_id])
                in_file[invoice_id] = invoice, Split(*(list(map(places, rows)) for rows in split))
            payments = [payment for _invoice, rows in in_file.values() for part in rows for payment in part]
            due = defaultdict(Counter)                # Buchung -> {Rechnung: was ihr die Datei dort gibt}
            astray = set()                            # (Bewegung, Rechnung), wie es nur die App führt: Ihr Satz steht darunter, oder sie hat zugeordnet
            for invoice_id, (_invoice, rows) in in_file.items():
                for payment in rows.payments + rows.assumed:
                    for booking_id in payment.own:
                        due[booking_id][invoice_id] += payment.minor
                    astray.add((payment.astray, invoice_id))
            kept = self._kept_back(conn, liquid, {payment.entry for payment in payments})
            line_of = {payment.entry: movement for payment in payments for movement in payment.own - {payment.entry}}             # Satz -> Bewegung nach der Datei
            links, held = {}, defaultdict(Counter)    # Rechnung -> ihre Zuordnungen; Buchung -> {Rechnung: zugeordnet}, an einer Bewegung mit ihren Sätzen
            for *row, parent in conn.execute(_PAYMENT_LINKS_SQL):
                link = Link(*row)
                links.setdefault(link.invoice_id, []).append(link._replace(room=link.room - kept[link.booking_id]))
                for booking_id in {link.booking_id, parent or line_of.get(link.booking_id, link.booking_id)}:
                    held[booking_id][link.invoice_id] += link.minor
            fixed = {invoice_id for invoice_id, gross, status, _changed_at in stock.values()                  # an diese ordnet kein Import eine Zahlung zu
                     if status == 'cancelled' or invoice_id not in source_gross or abs(gross - source_gross[invoice_id]) >= PAID_RESIDUE}
            every_link = [link for rows in links.values() for link in rows]
            staying = {link.id: link for link in every_link if link.by_app or link.invoice_id in fixed}   # zu entfernen rät sie niemand

            sources = {}                              # Rechnung -> (sie und ihre Nachfolger, die Angaben für ``plan_payments``)
            for invoice_id, (invoice, rows) in in_file.items():
                _id, gross, status, _changed_at = stock[invoice.number]
                ours = [invoice_id]
                for current in ours:                  # wächst mit: eine Ersatzrechnung kann selbst storniert und ersetzt sein
                    ours += [other for other in successors.get(current, ()) if other not in ours]
                credit = None
                if status == 'cancelled':
                    credit = sum(link.minor for other in (invoice_id, *stornos.get(invoice_id, ())) for link in links.get(other, ()))
                standing = [link for other in ours for link in links.get(other, ())]
                foreign = frozenset(link.booking_id for link in strays(standing, ours, given))
                sources[invoice_id] = set(ours), (rows, standing, gross, source_gross[invoice_id], credit, foreign)
            planned = self._plan_invoices(sources, staying)
            explained, in_place = set(), set()        # die Zuordnungen, die aus der Datei folgen; davon die an ihrer eigenen Buchung
            for invoice_id, plan in planned.items():
                standing = {link.id for link in sources[invoice_id][1][1]}
                explained |= standing - {link.id for link in plan.unknown}
                in_place |= standing - {link.id for link in plan.unknown + plan.moved}
            unknown, loose = {}, {}                   # Buchung -> {Rechnung: zugeordnet}: was die Datei so nicht kennt; dazu, was an einer anderen hängen müsste
            for link in every_link:
                for table, known in ((unknown, explained), (loose, in_place)):
                    if link.id not in known:
                        table.setdefault(link.booking_id, {})[link.invoice_id] = link.minor
            room = {link.booking_id: link.room for link in every_link}
            told = set()                              # die Zuordnungen, die schon der Hinweis einer anderen Rechnung nennt
            noted = {link.id for plan in planned.values() for link in plan.named}       # die, die der eigene Hinweis nennt

            def links_there(payment, others):         # die Zuordnungen dieser Rechnungen an den Buchungen der Zahlung
                return {link.id for other in others for link in links.get(other, ()) if link.booking_id in payment.own}

            for invoice_id, plan in planned.items():
                invoice, (ours, (*_, foreign)) = in_file[invoice_id][0], sources[invoice_id]
                changed_at = stock[invoice.number][3]
                notes, new, shared = list(plan.notes), [], {}
                for payment in plan.new:
                    others = other_invoices(payment, ours, held, loose, room, new=True)
                    there = links_there(payment, others)
                    told |= there
                    if others:
                        notes.append(payment_of_other(payment.minor, sorted(numbers[other] for other in others), again=not there & staying.keys()))
                    else:
                        new.append(payment)
                        for booking_id in payment.own:
                            held[booking_id][invoice_id] += payment.minor
                for payment in per_booking(plan.done):                             # deren Buchung noch an einer anderen Rechnung hängt
                    others = other_invoices(payment, ours, held, unknown, room)
                    there = links_there(payment, others)
                    told |= there
                    if others:
                        theirs = set().union(*(given.get(booking_id, ()) for booking_id in payment.own))
                        place = tuple(sorted(numbers[other] for other in others)), not others & theirs and not there & staying.keys()
                        shared[place] = shared.get(place, 0) + payment.minor
                notes += [payment_shared(minor, *place) for place, minor in shared.items()]
                if note := payment_beside(new, [link for link in plan.strange if link.booking_id not in foreign]):
                    notes.append(note)
                for payment in new:
                    conn.execute('SAVEPOINT wiso_payment')
                    try:
                        self._link_payment(conn, invoice_id, payment.target, payment.minor)
                    except Exception:
                        traceback.print_exc()
                        conn.execute('ROLLBACK TO wiso_payment')
                        notes.append(PAYMENT_FAILED)
                    else:
                        result['payments_linked'] += 1
                        if changed_at is not None:
                            result['payments_added'].append(f'{invoice.number}: {format_de(payment.minor)} €')
                    conn.execute('RELEASE wiso_payment')
                result['payment_warnings'] += [f'Rechnung {invoice.number}: {note}' for note in notes]
            known = explained | told
            for invoice_id in app_ids.values():       # auch die, denen die Datei keine Zahlung mehr gibt
                for link in strays([link for link in links.get(invoice_id, ()) if link.id not in known], {invoice_id}, given):
                    result['payment_warnings'].append(f'Rechnung {numbers[invoice_id]}: {payment_stray(link.minor)}')
                    noted.add(link.id)
            strange = {link.id for link in every_link} - explained
            astray |= {(link.booking_id, link.invoice_id) for link in every_link if link.by_app}
            result['payment_warnings'] += self._overbooked_payments(conn, line_of, strange, astray, in_file.keys(), noted | told, due, numbers, kept)

    @staticmethod
    def _plan_invoices(sources, staying):
        """Der Plan jeder Rechnung der Datei (:func:`db.wiso_payments.plan_payments`): ``{Rechnung: Plan}``.

        ``sources``: ``{Rechnung: (sie und die Belege an ihrer Stelle, die Angaben für den Plan)}``, ``staying``: ``{Nummer: Zuordnung}``, zu deren Entfernen niemand
        rät. Hier kommen die dazu, ohne die ihrer Rechnung nach dem nächsten Import eine Zahlung fehlte (:func:`db.wiso_payments.come_back`): Auch der Hinweis einer
        anderen Rechnung sagt dann „bitte prüfen“, und ihre Buchung bleibt für deren Zahlung besetzt – vielleicht fehlte die dann ebenso, darum die Wiederholung."""
        places = {invoice_id: {booking_id for part in data[0] for payment in part for booking_id in payment.own}
                  for invoice_id, (_ours, data) in sources.items()}
        planned, before = {}, {}
        while True:
            taken, stuck = {}, {}                     # Buchung -> die Rechnungen, die daran bleiben; die Zuordnungen, die dazukommen
            for link in staying.values():
                taken.setdefault(link.booking_id, set()).add(link.invoice_id)
            for invoice_id, (ours, data) in sources.items():
                occupied = frozenset(booking_id for booking_id in places[invoice_id] if taken.get(booking_id, ours) - ours)
                if before.get(invoice_id) == occupied:
                    continue
                before[invoice_id] = occupied
                plan = planned[invoice_id] = plan_payments(*data, occupied)
                stuck.update({link.id: link for link in plan.unknown + plan.moved if link.id not in staying
                              and not come_back(data[0].payments + data[0].assumed, [link], *data, occupied)})
            if not stuck:
                return planned
            staying.update(stuck)

    def _kept_back(self, conn, liquid, paid):
        """Was Sätze unter einer Bewegung von ihr einbehalten haben (eine Gebühr): ``{Bewegung: Betrag in Minor Units}``, mit dem Vorzeichen der Sätze. Soviel mehr kann
        sie an Rechnungen verteilen, als auf dem Konto ankam.

        Es sind Sätze in der Gegenrichtung mit genau einer Seite auf einem Zahlungskonto (``liquid``) – kein zurückgebuchter Erlös, keine Umbuchung. Und keine, die
        selbst einer Rechnung zugeordnet sind oder nach der Datei zu einer gehören (``paid``): Eine Erstattung zählt an der Bewegung schon mit."""
        coa_map = self._coa_map(conn.cursor())
        liquid_ids = {coa_map[number] for number in liquid if number in coa_map}
        kept = Counter()
        for booking_id, movement, minor, *sides in conn.execute(_OPPOSITE_ROWS_SQL):
            if booking_id not in paid and sum(side in liquid_ids for side in sides) == 1:
                kept[movement] += minor
        return kept

    @staticmethod
    def _overbooked_payments(conn, line_of, strange, astray, in_file, noted, due, numbers, kept):
        """Die Hinweise zu den Buchungen, an denen nach dem Lauf mehr hängt, als sie verteilen können (:func:`db.wiso_payments.overbooked`) – am
        fertigen Stand, wie immer er entstand: Hat der Nutzer einen Satz von seiner Bewegung gelöst, ist deren Geld in der App wieder frei.

        Zu einer Bewegung zählen auch die Zuordnungen an den Sätzen darunter und an denen, die die Datei ihr gibt (``line_of``). Genannt wird sie nur, wenn eine
        Rechnung der Datei daran hängt (``in_file``) und eine Zuordnung, die nicht aus der Datei folgt (``strange``) oder die nur die App so führt (``astray``: Sie
        hat sie geschrieben, oder deren Satz steht nur in der App unter dieser Bewegung) – und nicht, wenn die anderen Hinweise sie erklären: Trügen die
        Rechnungen der Zuordnungen, die sie nennen (``noted``), was ihnen die Datei dort gibt (``due``), wäre für alles Platz. ``kept``: was je Bewegung
        einbehalten ist (:meth:`_kept_back`)."""
        places = {}                                   # Bewegung (oder Satz ohne Bewegung) -> ihre Zuordnungen
        for link_id, invoice_id, booking_id, parent, minor in conn.execute(
                'SELECT p.ID, p.InvoiceID, p.BookingID, b.ParentBooking_ID, COALESCE(p.Amount, 0) FROM InvoicePayments p '
                'LEFT JOIN Bookings b ON b.ID = p.BookingID ORDER BY p.ID'):
            places.setdefault(parent or line_of.get(booking_id, booking_id), []).append((link_id, invoice_id, minor))
        notes, unnamed = [], strange - noted
        for place, there in places.items():
            foreign = [link for link in there if link[0] in strange] + [link for link in there if (place, link[1]) in astray]
            invoices = list(dict.fromkeys(invoice_id for _link_id, invoice_id, _minor in foreign + there))     # zuerst die, der die Datei das Geld nicht gibt
            if not foreign or in_file.isdisjoint(invoices):
                continue
            amounts = [minor for _link_id, _invoice_id, minor in there]
            named = {invoice_id for link_id, invoice_id, _minor in there if link_id in noted}
            after = [due[place][invoice_id] for invoice_id in named] + [
                minor for link_id, invoice_id, minor in there if invoice_id not in named or link_id in unnamed]
            for amount, day in conn.execute('SELECT COALESCE(Amount, 0), DateBooking FROM Bookings WHERE ID = ?', (place,)).fetchall():
                if overbooked(amounts, amount - kept[place]) and overbooked(after, amount - kept[place]):
                    first, *others = (numbers[invoice_id] for invoice_id in invoices)
                    notes.append(f'Rechnung {first}: {payment_overbooked(sum(amounts), amount, day, others)}')
        return notes

    def _payment_places(self, cursor, bookings, liquid):
        """Wo eine Zahlung der Datei in den Büchern steht: eine Funktion, die aus ihrem Satz (``WisoBooking``) eine
        :data:`db.wiso_payments.SourcePayment` macht, dazu ``{Buchung: die INVIDs der Sätze, die dort hingehören}`` – für die Zeilen, deren Vermerk einen Satz der
        Datei nennt, ihre Bewegungen und die ihrer Kontoumsätze: Dort kann der Nutzer den Satz gelöst haben. Gelesen wird einmal, mit ``cursor`` der schreibenden
        Transaktion.

        Die Zeile eines Satzes nennt der Vermerk der Quelle (``BookingSources.SourceRow``) – zuerst die in seiner Gruppe, dann eine ohne Gruppe (die Quelle
        nennt keine, oder ein Satz des Vorgangs blieb draußen), unter mehreren die mit seinem Betrag. Ohne Vermerk – ein Satz, der auf dem Basiskonto eines
        Unterkontos steht – ist es eine Zeile seiner Gruppe mit demselben Betrag (mit Vorzeichen, sonst ließe sich eine Zahlung nicht von ihrer Stornierung
        unterscheiden), die Geld bewegt oder nicht ganz kontiert ist: zuerst die mit den Konten des Satzes, jede höchstens einmal und keine, die der Vermerk
        einem anderen Satz der Datei gibt. Trägt die Zeile nicht den Betrag der Datei (in der App geändert), ist sie kein Ziel."""
        coa_map = self._coa_map(cursor)
        liquid_ids = {coa_map[number] for number in liquid if number in coa_map}
        file_rows = {booking.source_id: booking.invoice_id for booking in bookings if booking.source_id is not None}
        by_source, by_group, named = {}, {}, {}
        for row in cursor.execute(
                f"SELECT b.ID, b.ParentBooking_ID, b.Amount, b.COA_ID, b.CounterCOA_ID, COALESCE(b.SourceGroup, ''), s.SourceRow, b.Status = '{PAYMENT_MARK}' "
                "FROM Bookings b LEFT JOIN BookingSources s ON s.Booking_ID = b.ID "
                "WHERE b.BookingType = 'entry' AND (s.SourceRow IS NOT NULL OR COALESCE(b.SourceGroup, '') <> '') ORDER BY b.ID").fetchall():
            entry = _PaymentRow(*row)
            if entry.source_row is not None:
                by_source.setdefault(entry.source_row, []).append(entry)
            if entry.group:
                by_group.setdefault(entry.group, []).append(entry)
            if entry.source_row in file_rows:
                for booking_id in (entry.booking_id, entry.parent):
                    named.setdefault(booking_id, set()).add(file_rows[entry.source_row])
        movement_of = dict(cursor.execute(
            f"SELECT s.SourceRow, b.ID FROM BookingSources s JOIN Bookings b ON b.ID = s.Booking_ID "
            f"WHERE b.BookingType = 'bank' AND {_OWN_MOVEMENT_MARK}").fetchall())
        owners = {}                                   # Bewegung eines Kontoumsatzes -> die Vorgänge, deren Sätze ihn nennen (ohne Vorgangsnummer der Satz selbst)
        for booking in bookings:
            if booking.bank_line in movement_of:
                named.setdefault(movement_of[booking.bank_line], set()).add(booking.invoice_id)
                owners.setdefault(movement_of[booking.bank_line], set()).add(booking.group or booking.source_id)
        used = set()

        def places(booking):
            minor = to_minor(booking.amount or 0)
            alike = [entry for entry in by_group.get(booking.group or '', ()) if same_amount(entry.minor or 0, minor)]
            entry = min(by_source.get(booking.source_id, ()), default=None, key=lambda other: (
                other.group != (booking.group or ''), other.group != '', not same_amount(other.minor or 0, minor), other.booking_id))
            if entry is None:
                sides = (coa_map.get(booking.account), coa_map.get(booking.counter_account))
                free = [other for other in alike if other.booking_id not in used and other.source_row not in file_rows
                        and is_bank_effective(other.coa, other.counter, liquid_ids)]
                entry = min(free, key=lambda other: ((other.coa, other.counter) != sides, other.booking_id), default=None)
            if entry is not None:
                used.add(entry.booking_id)
            stands = entry is not None and same_amount(entry.minor or 0, minor)
            entry_id, movement = (entry.booking_id, entry.parent) if entry is not None else (None, None)
            own = {entry_id, movement, movement_of.get(booking.bank_line)}
            near = {other.booking_id for other in alike} | {other.parent for other in alike}
            theirs = movement in owners and (booking.group or booking.source_id) not in owners[movement]
            return SourcePayment(minor, (movement or entry_id) if stands else None, entry_id, None if entry is not None and entry.by_app else movement,
                                 frozenset(own - {None}), frozenset(near - {None}), booking.date, booking.bank_line, movement if theirs else None)
        return places, named

    def _insert_wiso_assets(self, assets, result, booked_amounts=None):
        """Anlagegüter samt AfA-Plan übernehmen.

        Ein zweiter Lauf aktualisiert das vorhandene Anlagegut, statt es zu verdoppeln: Welches das ist, sagt
        :func:`db.wiso_assets.match_assets`, was sich daran ändert, :func:`db.wiso_assets.merge_asset` – **ein Verkauf, den nur die App
        kennt, bleibt**, und jeder ersetzte Wert steht in ``asset_warnings``. Name, Anlagekonto (``COA_ID``) und Inventarnummer einer
        vorhandenen Anlage ändert ein Re-Import nicht (er füllt sie nur, wo sie fehlen; ein fehlender Name ist der Platzhalter
        ``DEFAULT_NAME``), auch wenn der Leser inzwischen eine andere SKR04-Nummer nennt. Eine Anlage
        ohne Kaufdatum wird nicht angelegt; trägt schon eine andere Anlage ihre Inventarnummer, kommt sie ohne Nummer in den Bestand, und die andere
        wird genannt, solange sie so nicht in der Datei steht (:func:`db.wiso_assets.replaced_assets`).
        Alles in EINER Transaktion (``BEGIN IMMEDIATE``).

        Der AfA-Plan: WISO plant alle Jahre sofort und schreibt die AfA-Sätze gleich mit; Sätze nach dem
        Stichtag legt der Import nie an (:meth:`import_wiso_fdb`). **Der Status eines Planjahrs folgt der
        Buchung, nicht dem Datum:** ``booked``, wenn der AfA-Satz der Anlage für dieses Jahr in den
        Büchern steht (``booked_amounts``, aus :meth:`_insert_wiso_bookings`: ``{(INVENTORYID, Jahr):
        Betrag}`` – auch ein künftiger Satz aus einem früheren Import zählt), sonst ``planned`` – dann
        bucht die App das Jahr selbst (``book_depreciation``). **Ein gebuchtes Jahr trägt den Betrag der
        Bücher** (die Wirkung der Zeile des AfA-Satzes auf das Anlagekonto, bei einer vom Nutzer geänderten
        Zeile die der gespeicherten Zeile), nicht den Planwert aus WISO: Der AfA-Plan der App
        (``depreciation_plan``) nimmt die gebuchten Beträge als Geschichte, und die Summe in den Büchern soll
        der Anschaffungswert bleiben.
        Gibt es das Jahr schon, werden Betrag und Buchwert nur aktualisiert, solange die Zeile
        ``planned`` ist (und nicht von der App gebucht); dabei geht sie auf ``booked``, wenn der Satz
        jetzt in den Büchern steht. Eine Zeile ``booked`` (auch aus einem Import bis 2.2.4) und ein von
        der App gebuchtes Jahr (``AssetDepreciations.Booking_ID`` zeigt auf eine vorhandene Buchung)
        bleiben unverändert – WISO ändert die Geschichte nicht, die in den Büchern steht (nur der
        Buchungsschritt gleicht den Betrag einer ``booked``-Zeile an die Bücher an).
        Nach dem Jahr eines Verkaufs, den nur die App kennt, entsteht keine Planzeile (außer das Jahr steht in den Büchern).
        ``result['depreciations']`` zählt alle Planjahre dieses Laufs, ``depreciations_planned`` die, die
        danach ``planned`` sind (und nicht von der App gebucht).

        Danach prüfen :meth:`_check_depreciation_plans`, ob die App die geplanten Jahre so plant wie WISO,
        und :meth:`_check_rest_book_values`, ob sie Jahre plant, für die WISO nichts mehr plant.
        """
        booked_amounts = booked_amounts or {}
        checks = []
        rest_checks = []
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            cursor = tx.conn.cursor()
            coa_map = self._coa_map(cursor)
            existing = [AppAsset(*row) for row in cursor.execute(APP_ASSETS_SQL).fetchall()]
            found = match_assets(assets, existing)
            equal_left = equal_assets_left(assets, found, existing)
            numbers = {row.number for row in existing if row.number}
            for index, (asset, row) in enumerate(zip(assets, found)):
                notes = list(asset.warnings)
                number = inventory_number(asset)
                if number in numbers:                         # ``InventoryNumber`` ist eindeutig: Sie steht schon da, an dieser Anlage oder an einer anderen
                    number = None
                asset_id = None
                if row is not None:
                    asset_id = row.id
                    values, changes = merge_asset(asset, row)
                    notes += changes
                    number = None if row.number else number
                    cursor.execute('''
                        UPDATE Assets SET InventoryNumber=COALESCE(InventoryNumber, ?), COA_ID=COALESCE(COA_ID, ?),
                            Name=?, PurchaseDate=?, PurchasePrice=?, UsefulLifeYears=?, SaleDate=?, SalePrice=?, Status=?
                        WHERE ID=?
                    ''', (number, coa_map.get(asset.account), *values, asset_id))
                elif not asset.purchase_date:
                    notes.append(ASSET_WITHOUT_DATE)
                else:
                    if asset.number is not None and number is None:
                        notes.append(number_taken(asset.number))
                    # Anschaffung und Verkauf stehen beide **netto** in den Büchern –
                    # nur so ist der Vergleich mit dem Restbuchwert aussagekräftig.
                    cursor.execute('''
                        INSERT INTO Assets
                            (Name, COA_ID, PurchaseDate, PurchasePrice,
                             UsefulLifeYears, SaleDate, SalePrice, Status,
                             InventoryNumber, DepreciationMethod)
                        VALUES (?,?,?,?,?,?,?,?,?,'linear')
                    ''', (asset.label or DEFAULT_NAME, coa_map.get(asset.account), asset.purchase_date, to_minor(asset.purchase_price or 0),
                          asset.useful_life_years or DEFAULT_LIFE, asset.sale_date, self._minor_opt(asset.sale_price),
                          'sold' if asset.sale_date else 'active', number))
                    asset_id = cursor.lastrowid
                if index in equal_left:
                    notes.append(equal_assets(equal_left[index]))
                result['asset_warnings'].extend(f'{_asset_name(asset)}: {note}' for note in notes)
                if asset_id is None:
                    continue
                if number is not None:
                    numbers.add(number)
                result['assets'] += 1

                sold = sold_only_in_app(asset, row)
                planned = []
                for entry in asset.depreciations:
                    if entry.year is None:
                        continue
                    wiso_minor = to_minor(entry.amount or 0)
                    in_books = booked_amounts.get((asset.source_id, entry.year))
                    if in_books is None and sold is not None and entry.year > sold:
                        continue                              # der Plan der App endet mit dem Jahr ihres Verkaufs
                    amounts = (wiso_minor if in_books is None else in_books, to_minor(entry.book_value or 0))
                    status = 'planned' if in_books is None else 'booked'
                    cursor.execute(f'''
                        INSERT INTO AssetDepreciations
                            (Asset_ID, Year, DepreciationAmount, BookValue, Status)
                        VALUES (?,?,?,?,?)
                        ON CONFLICT(Asset_ID, Year) DO UPDATE SET
                            DepreciationAmount=excluded.DepreciationAmount,
                            BookValue=excluded.BookValue,
                            Status=excluded.Status
                        WHERE Status = 'planned' AND NOT {_APP_BOOKED_SQL}
                    ''', (asset_id, entry.year) + amounts + (status,))
                    result['depreciations'] += 1
                    state = cursor.execute(
                        f'SELECT Status, {_APP_BOOKED_SQL} FROM AssetDepreciations '
                        'WHERE Asset_ID = ? AND Year = ?', (asset_id, entry.year)).fetchone()
                    if state[0] == 'planned' and not state[1]:
                        result['depreciations_planned'] += 1
                        planned.append((entry.year, wiso_minor))
                if planned:
                    checks.append((asset_id, asset, planned))
                elif not asset.sale_date and sold is None:
                    rest_checks.append((asset_id, asset))

            result['asset_warnings'].extend(f'{row.name}: {asset_replaced(row.number)}' for row in replaced_assets(assets, found, existing))

        self._check_depreciation_plans(checks, result)
        self._check_rest_book_values(rest_checks, result)

    def _check_depreciation_plans(self, checks, result):
        """Warnt, wenn die App die geplanten Jahre einer Anlage anders plant als WISO.

        ``book_depreciation`` bucht den Betrag aus dem Plan der App (``depreciation_plan``: die
        gebuchten Jahre bleiben, der Restbuchwert verteilt sich linear auf die Restnutzungsdauer) und
        überschreibt den Betrag der Planzeile – ein WISO-Plan, der anders rechnet (anderer Satz,
        andere Aufteilung), liefe beim Buchen auseinander. Je Anlage mit einem geplanten Jahr
        (``checks``: Anlage der App, WISO-Anlage und ihre geplanten Jahre mit dem WISO-Betrag) wird
        der Plan der App so berechnet wie beim Buchen und verglichen. Weicht ein Jahr um **mehr als
        1,00 €** ab – ein Jahr, das die App gar nicht plant, zählt dabei mit 0 –, kommt **eine** Warnung in
        ``asset_warnings`` (das erste abweichende Jahr) und zählt in
        ``depreciation_plan_mismatches``. Die Schwelle: WISO rechnet seinen Plan mit dem Behelfsbetrag
        bis 1 €, den der Nutzer bei der Erstanlage in ``PURCHASEAMOUNTNET`` einträgt und den der
        Anschaffungswert der App nicht enthält – er erklärt kleine Abweichungen, die keine Warnung
        wert sind. Gebucht wird nichts.
        """
        for asset_id, asset, planned in checks:
            plan = self.depreciation_plan(asset_id)
            for year, wiso_minor in planned:
                entry = next((e for e in plan if e['year'] == year), None)
                app_minor = to_minor(entry['depreciation']) if entry else None
                # dieselbe Schwelle, wenn die App für das Jahr keine Zeile hat (ein Jahr, das auf 0 Cent
                # rundet, entfällt im Plan der App): WISOs Betrag bis 1,00 € ist keine Warnung wert
                if abs((app_minor or 0) - wiso_minor) <= FACTOR:
                    continue
                app = 'keine AfA' if app_minor is None else f'{format_de(app_minor)} €'
                result['asset_warnings'].append(
                    f'{_asset_name(asset)}: Die App plant die künftige AfA anders als WISO '
                    f'({year}: App {app}, WISO {format_de(wiso_minor)} €). '
                    'Beim Buchen in der App gilt der Plan der App – bitte prüfen.')
                result['depreciation_plan_mismatches'] += 1
                break

    def _check_rest_book_values(self, checks, result):
        """Warnt bei einer Anlage, für die WISO keine AfA mehr plant, die App aber noch Jahre.

        ``checks``: nicht abgegangene Anlagen (Anlage der App, WISO-Anlage), die nach diesem Lauf kein
        geplantes Jahr mehr haben – alle Jahre aus WISO stehen in den Büchern. Hat der Plan der App
        (``depreciation_plan``) trotzdem ein offenes Jahr über 1,00 €, bleibt nach den gebuchten Jahren ein
        Restbuchwert, den nur die App abschreiben würde – etwa weil der Anschaffungswert (ein eingetragener
        Wert zusätzlich zu den Zahlungen) größer ist als die Basis von WISOs Plan. Kommt **eine** Warnung
        in ``asset_warnings`` und zählt in ``depreciation_rest_warnings``; sie nennt den Restbuchwert (die
        Summe der offenen Jahre). Eine abgegangene Anlage ist ausgenommen: Ihren Restbuchwert bucht der
        Abgang aus. Der Rest bis 1,00 € ist der Behelfsbetrag und keine Warnung wert. Gebucht wird nichts.
        """
        for asset_id, asset in checks:
            open_rows = [e for e in self.depreciation_plan(asset_id) if not e['booked']]
            if not any(to_minor(e['depreciation']) > FACTOR for e in open_rows):
                continue
            rest = sum(to_minor(e['depreciation']) for e in open_rows)
            result['asset_warnings'].append(
                f'{_asset_name(asset)}: Nach den gebuchten Jahren bleibt ein Restbuchwert von '
                f'{format_de(rest)} €, für den WISO keine AfA mehr plant – bitte den Anschaffungswert '
                'prüfen, bevor die AfA in der App gebucht wird.')
            result['depreciation_rest_warnings'] += 1
