# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: Sperre versendeter Rechnungen und Statusübergänge.

Es gibt genau EINE Stelle, die entscheidet, was an einer gespeicherten Rechnung noch änderbar
ist und welchen Status sie als Nächstes bekommen darf. Jeder Schreibweg auf eine Rechnung geht
darüber: ``update_invoice_fields`` (Speichern im Formular) und ``set_invoice_status``
(Statuswechsel). Das Berichtigen einer versendeten Rechnung (``correct_invoice``, db/invoice_versions.py)
ruft ``update_invoice_fields`` auf und legt dazu Fassung und Protokoll an. Storniert wird über ``cancel_invoice``
(db/invoice_storno.py): Es entsteht eine Stornorechnung. Nur eine Rechnung ohne positiven Betrag (Gutschrift,
0-€-Rechnung) bekommt keine; sie lässt sich über den Status auf „storniert“ setzen (Art ``cancel``).

Statusgruppen:

* **bearbeitbar** (``draft``, ``finalized``): alles änderbar – außer der Rechnungsnummer einer Rechnung, die
  schon einmal versendet war (``was_sent_before``).
* **gesperrt** (``sent``, ``overdue``, ``partial_payment``, ``partial``, ``paid``): Finanzangaben –
  Nummer, Rechnungsdatum, Kunde, eigene Firma, Positionen, Steuer, Summen, Fälligkeit, Skonto,
  Bank, Zahlungsart und Käufer-USt-IdNr. – sind gesperrt. Weiter änderbar bleiben Zahlungshinweis, Anschrift des
  Kunden, Bestellnummer, Leitweg-ID, Leistungsdatum und Leistungszeitraum – aber nur als Berichtigung, mit neuer Fassung
  und Protokoll.
* **abgeschlossen** (``cancelled``): nichts mehr änderbar.
* Eine **Stornorechnung** (``InvoiceKind = 'storno'``) ist ganz gesperrt, was auch ihr Status sagt: wie eine
  abgeschlossene, mit eigener Meldung; ihr Status lässt sich nie ändern.

Verglichen wird mit dem gespeicherten Stand, in der Transaktion des Schreibens (``BEGIN
IMMEDIATE``): Was das Formular unverändert zurückschickt, ist kein Verstoß – Beträge in Minor
Units, Positionen Feld für Feld. Status, ``AmountDue`` und Dokumentpfade kommen nie vom Client.
"""
import sqlite3
from collections import namedtuple
from decimal import Decimal, InvalidOperation

from money import to_minor
from tax_groups import booking_rate, group_label
from .contacts import address_block, address_line, attention, document_address, document_tax_id, plain, website_of
from .core import fk_explained, row_state, state_rows
from .invoice_payments import (ITEM_SNAPSHOT_COLUMNS, ITEM_SNAPSHOT_KEYS, MixedNotBookable, PAYMENT_MARK, STORNO_KIND,
                               PaymentMoveFailed, has_mixed_rates, rate_sentence, small_business_revenue_number,
                               uses_small_business_rule)

EDITABLE_STATUSES = frozenset({'draft', 'finalized'})
LOCKED_STATUSES = frozenset({'sent', 'overdue', 'partial_payment', 'partial', 'paid'})
CLOSED_STATUSES = frozenset({'cancelled'})
FROZEN_STATUSES = LOCKED_STATUSES | CLOSED_STATUSES

STATUS_LABELS = {
    'draft':           'Entwurf',
    'finalized':       'Abgeschlossen',
    'sent':            'Versendet',
    'partial_payment': 'Teilzahlung',
    'overdue':         'Überfällig',
    'paid':            'Bezahlt',
    'cancelled':       'Storniert',
}

EDITABLE, LOCKED, CLOSED = 'editable', 'locked', 'closed'

#: So heißt eine Stornorechnung in Liste und Seiten (sie hat den Status „versendet“, ist aber ein eigener Beleg)
STORNO_LABEL = 'Stornorechnung'


def canonical_status(status):
    """Status wie die Oberfläche ihn kennt: ohne Angabe ``draft``, der Alt-Wert ``partial`` ist
    ``partial_payment``."""
    if not status:
        return 'draft'
    return 'partial_payment' if status == 'partial' else status


def status_group(status):
    """``'editable'``, ``'locked'`` oder ``'closed'``. Ein unbekannter Status gilt als gesperrt:
    Lieber nichts ändern lassen, als eine Rechnung in einem unklaren Zustand zu überschreiben."""
    status = canonical_status(status)
    if status in EDITABLE_STATUSES:
        return EDITABLE
    if status in CLOSED_STATUSES:
        return CLOSED
    return LOCKED


# ── Felder ───────────────────────────────────────────────────────────────────
# Art eines Feldes:
LOCKED_INPUT = 'locked_input'      # Eingabe des Formulars, bei versendeter Rechnung gesperrt
LOCKED_DERIVED = 'locked_derived'  # aus einer gesperrten Eingabe abgeleitet: bei Sperre nie geschrieben
OPEN_INPUT = 'open_input'          # Eingabe des Formulars, bei versendeter Rechnung änderbar
OPEN_DERIVED = 'open_derived'      # aus den Stammdaten übernommen (Anschrift), bei versendeter änderbar

FIELDS = (
    # (Schlüssel in ``invoice_data`` wie bei insert_invoice, Spalte, Art, Bezeichnung)
    ('invoice_number', 'InvoiceNumber', LOCKED_INPUT, 'Rechnungsnummer'),
    ('invoice_date', 'InvoiceDate', LOCKED_INPUT, 'Rechnungsdatum'),
    ('own_company_id', 'OwnCompanyId', LOCKED_INPUT, 'eigene Firma'),
    ('customer_id', 'CustomerId', LOCKED_INPUT, 'Kunde'),
    ('bank_account_id', 'BankAccountId', LOCKED_INPUT, 'Bankverbindung'),
    ('payment_due_date', 'PaymentDueDate', LOCKED_INPUT, 'Fälligkeit'),
    ('skonto_days', 'SkontoDays', LOCKED_INPUT, 'Skonto'),
    ('skonto_percent', 'SkontoPercent', LOCKED_INPUT, 'Skonto'),
    ('tax_rate', 'TaxRate', LOCKED_INPUT, 'Steuersatz'),
    ('currency', 'Currency', LOCKED_INPUT, 'Währung'),
    ('payment_means', 'PaymentMeans', LOCKED_INPUT, 'Zahlungsart'),
    ('seller_name', 'SellerName', LOCKED_DERIVED, None),
    ('seller_company', 'SellerCompany', LOCKED_DERIVED, None),
    ('seller_street', 'SellerStreet', LOCKED_DERIVED, None),
    ('seller_postal_code', 'SellerPostalCode', LOCKED_DERIVED, None),
    ('seller_city', 'SellerCity', LOCKED_DERIVED, None),
    ('seller_country', 'SellerCountry', LOCKED_DERIVED, None),
    ('seller_vat_id', 'SellerVATID', LOCKED_DERIVED, None),
    ('seller_email', 'SellerEmail', LOCKED_DERIVED, None),
    ('seller_phone', 'SellerPhone', LOCKED_DERIVED, None),
    ('seller_website', 'SellerWebsite', LOCKED_DERIVED, None),
    ('seller_address_line', 'SellerAddressLine', LOCKED_DERIVED, None),
    ('buyer_vat_id', 'BuyerVATID', LOCKED_DERIVED, None),
    ('bank_name', 'BankName', LOCKED_DERIVED, None),
    ('bank_iban', 'BankIBAN', LOCKED_DERIVED, None),
    ('bank_bic', 'BankBIC', LOCKED_DERIVED, None),
    ('tax_category', 'TaxCategory', LOCKED_DERIVED, None),
    ('mixed_tax_rates', 'MixedTaxRates', LOCKED_DERIVED, None),      # folgt aus den Positionen (deren Sätze sind gesperrt)
    ('sum_net', 'SumNet', LOCKED_DERIVED, None),
    ('tax_amount', 'TaxAmount', LOCKED_DERIVED, None),
    ('sum_gross', 'SumGross', LOCKED_DERIVED, None),
    ('amount_due', 'AmountDue', LOCKED_DERIVED, None),
    ('payment_terms', 'PaymentTerms', OPEN_INPUT, 'Zahlungshinweis'),
    ('order_number', 'OrderNumber', OPEN_INPUT, 'Bestellnummer'),
    ('buyer_reference', 'BuyerReference', OPEN_INPUT, 'Leitweg-ID'),
    ('buyer_route_id', 'BuyerRouteID', OPEN_INPUT, 'Leitweg-ID'),
    ('delivery_date', 'DeliveryDate', OPEN_INPUT, 'Leistungsdatum'),
    ('service_date_end', 'ServiceDateEnd', OPEN_INPUT, 'Leistungszeitraum'),
    ('buyer_name', 'BuyerName', OPEN_DERIVED, None),
    ('buyer_company', 'BuyerCompany', OPEN_DERIVED, None),
    ('buyer_address_line', 'BuyerAddressLine', OPEN_DERIVED, None),
    ('buyer_street', 'BuyerStreet', OPEN_DERIVED, None),
    ('buyer_postal_code', 'BuyerPostalCode', OPEN_DERIVED, None),
    ('buyer_city', 'BuyerCity', OPEN_DERIVED, None),
    ('buyer_country', 'BuyerCountry', OPEN_DERIVED, None),
)
COLUMN_OF = {key: column for key, column, _kind, _label in FIELDS}
KIND_OF = {key: kind for key, _column, kind, _label in FIELDS}
LABEL_OF = {key: label for key, _column, _kind, label in FIELDS}
MONEY_COLUMNS = frozenset({'SumNet', 'TaxAmount', 'SumGross', 'AmountDue'})
ITEMS_LABEL = 'Positionen'

LOCKED_MESSAGE = ('Versendete Rechnung: Beträge, Positionen, Nummer, Datum und Kunde lassen sich '
                  'nicht mehr ändern.')
LOCKED_UNPAID_HINT = 'Ohne zugeordnete Zahlung lässt sie sich über den Status zurück auf Entwurf holen.'
LOCKED_PAID_HINT = 'Zu dieser Rechnung sind Zahlungen zugeordnet.'
CLOSED_MESSAGE = 'Stornierte Rechnung: Sie lässt sich nicht mehr ändern.'
STORNO_LOCKED_MESSAGE = 'Stornorechnung: Sie lässt sich nicht ändern.'
STORNO_STATUS_MESSAGE = 'Der Status einer Stornorechnung lässt sich nicht ändern.'
CANCEL_VIA_STORNO_MESSAGE = 'Storniert wird über „Stornieren“ – dabei entsteht eine Stornorechnung.'
HAS_STORNO_MESSAGE = 'Zu dieser Rechnung gibt es eine Stornorechnung – sie bleibt storniert.'
CHANGED_MESSAGE = 'Die Rechnung wurde inzwischen geändert – bitte die Seite neu laden.'
# Versenden einer Rechnung mit einem Steuersatz aus den Stammdaten (2.8.0, die Momentaufnahme an den Positionen): Jede Satzgruppe, die eine trägt, braucht ein
# gültiges Erlöskonto – sonst lehnt das Versenden ab, vor dem ersten Schreiben (nichts geändert, 409). Ein Eintrag der Stammdaten, der es später verliert, ließe
# die Zahlung scheitern, nachdem das Versenden sie zugesichert hat. ``{rate}``: der Satz der Gruppe, mit ``invoice_payments.rate_sentence`` eingesetzt („19 %“, „5,5 %“,
# „steuerfreie Leistungen“)
TAX_SEND_NO_REVENUE = ('Für {rate} hat die Rechnung kein gültiges Erlöskonto – bitte im Steuersatz der Stammdaten eines eintragen und die Rechnung danach '
                       'neu speichern.')
# Der Hinweis in der Antwort des Versendens, wenn eine Satzgruppe mit einem Steuersatz aus den Stammdaten kein Wartekonto hat (nur 19 → 4405, 7 → 4345 und 0 →
# 4340 haben eines, ``Database.OPEN_REVENUE_ACCOUNTS``): Der ganze Beleg bucht dann keine Forderung (``_mixed_receivable_accounts``), und jede Zahlung schreibt
# je Satz „Erlöskonto an Bank“ – die Rechnung steht erst mit der Zahlung in den Büchern. ``{rate}``: die Sätze ohne Wartekonto, mit „und“ verbunden
NO_WAITING_HINT = 'Für {rate} gibt es kein Wartekonto – diese Rechnung bucht erst mit der Zahlung (keine Forderung).'
NUMBER_KEPT_MESSAGE = 'Die Rechnung war bereits versendet – ihre Nummer bleibt.'
# Zurückholen (versendet/überfällig → Entwurf/abgeschlossen) nimmt die Forderungsbuchung mit: nur die, die die
# App selbst gebucht hat und die an nichts hängt. Alles andere bleibt stehen – dann bleibt auch die Rechnung
REOPEN_IMPORTED_MESSAGE = ('Die Buchungen dieser Rechnung stammen aus einem Import – sie lässt sich nicht '
                           'auf Entwurf zurückholen.')
REOPEN_ATTACHED_MESSAGE = ('Die Forderung dieser Rechnung ist einer Bankbewegung zugeordnet – sie lässt sich '
                           'nicht auf Entwurf zurückholen. Erst die Zuordnung lösen.')
REOPEN_FOREIGN_MESSAGE = ('Die Forderungsbuchung dieser Rechnung stammt nicht aus der App – sie lässt sich '
                          'nicht auf Entwurf zurückholen.')
REOPEN_PAYMENT_MESSAGE = ('Zu dieser Rechnung gibt es Zahlungsbuchungen – sie lässt sich nicht auf Entwurf '
                          'zurückholen. Erst die Zuordnung entfernen.')
# Keine Ablehnung, sondern eine Rückfrage (409 mit ``confirm == 'exported'``): Die Forderung, die das Zurückholen entfernt, stand schon in einem DATEV-Stapel (``BookingExports``) –
# dort bleibt sie stehen. Erst mit ``confirm_exported`` geschieht es
REOPEN_EXPORTED_QUESTION = ('Die Forderung dieser Rechnung stand schon in einem DATEV-Export. Beim Zurückholen wird sie entfernt – im exportierten Stapel '
                            'bleibt sie stehen. Trotzdem zurückholen?')
ARCHIVE_FAILED_MESSAGE = ('Die versendeten Dokumente (PDF/XML) ließen sich nicht in den Ordner „Fassungen“ '
                          'verschieben – der Status wurde nicht geändert.')


def as_document_version(value):
    """Eine gespeicherte Fassungsnummer als Zahl: Nur eine positive Ganzzahl zählt, alles andere (NULL, Text, 0, eine
    negative Zahl, ein Wahrheitswert) gilt als Fassung 1. Die Spalte lässt sich per SQL-Konsole oder zurückgespielter
    Sicherung beschreiben, und die Nummer landet in Seiten und Dokumenten."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 1


def document_version(row):
    """Die Nummer der aktuellen Fassung einer Rechnung (``Invoices.DocumentVersion``; NULL gilt als 1,
    siehe :func:`as_document_version`)."""
    return as_document_version(row.get('DocumentVersion'))


class DocumentNotFound(LookupError):
    """Das Aktualisieren trifft keinen Beleg des erwarteten Typs (Rechnung bzw. Angebot)."""


class _Refusal(Exception):
    """Der Statuswechsel wird abgelehnt: ``str(exc)`` ist der Klartext, ``code`` der Statuscode. ``confirm`` (``None``: eine gewöhnliche Ablehnung) macht daraus eine Rückfrage:
    die Art der Bestätigung, die den Wechsel erlaubt (``'exported'``)."""

    def __init__(self, message, code, confirm=None):
        super().__init__(message)
        self.code = code
        self.confirm = confirm


class InvoiceLocked(Exception):
    """Das Speichern würde eine gesperrte Angabe ändern. ``str(exc)`` ist ein Klartext für die
    Oberfläche, ``fields`` nennt, was geändert würde."""

    def __init__(self, message, fields=()):
        super().__init__(message)
        self.fields = list(fields)


def is_storno(row):
    """Ist die gespeicherte Rechnung (Spalte → Wert, siehe :func:`invoice_row`) eine Stornorechnung?"""
    return row.get('InvoiceKind') == STORNO_KIND


def row_group(row):
    """Statusgruppe einer gespeicherten Rechnung (Spalte → Wert): wie :func:`status_group`, nur dass eine
    Stornorechnung ganz gesperrt ist (``CLOSED``), gleich welchen Status sie trägt."""
    return CLOSED if is_storno(row) else status_group(row.get('Status'))


def closed_message(row):
    """Klartext zu einer ganz gesperrten Rechnung: stornierte oder Stornorechnung."""
    return STORNO_LOCKED_MESSAGE if is_storno(row) else CLOSED_MESSAGE


def lock_message(status, payments, storno=False):
    """Klartext, warum sich diese Rechnung nicht (mehr) ändern lässt."""
    if storno:
        return STORNO_LOCKED_MESSAGE
    if status_group(status) == CLOSED:
        return CLOSED_MESSAGE
    return f'{LOCKED_MESSAGE} {LOCKED_PAID_HINT if payments else LOCKED_UNPAID_HINT}'


# ── Vergleich mit dem gespeicherten Stand ────────────────────────────────────

def _text(value):
    return '' if value is None else ' '.join(str(value).split())


def _date(value):
    return str(value)[:10] if value else ''


def _id(value):
    if value is None or value == '':
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return str(value)


def _number(value):
    """Skonto: leer und 0 sind „kein Skonto“ (so schickt es das Formular)."""
    if value in (None, '', 0):
        return None
    try:
        return Decimal(str(value)).normalize()
    except InvalidOperation:
        return str(value)


def _rate(value):
    """Steuersatz als Prozent; 0.19 und 19 sind derselbe Satz, der Sentinel -1 („keine USt
    ausgewiesen“) ein eigener."""
    if value is None or value == '':
        return None
    try:
        rate = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    if rate < 0:
        return 'ohne'
    if 0 < rate <= 1:
        rate *= 100
    return rate.quantize(Decimal('0.0001')).normalize()


def _currency(value):
    return _text(value) or 'EUR'


def _means(value):
    """Zahlungsart: NULL, leer und ``'58'`` sind dieselbe Überweisung (das Formular schickt die Überweisung leer, die Datenbank hält sie als NULL); ein
    Code bleibt er selbst, und jeder unlesbare Wert steht für sich – gleich nur sich selbst, nie einem lesbaren."""
    from .invoices import payment_means_code            # ``invoices`` liest dieses Modul schon beim Laden
    code = payment_means_code(None if value == '' else value)
    return code if code is not None else ('?', _text(value))


_NORMALIZE = {
    'invoice_number': _text, 'invoice_date': _date, 'own_company_id': _id, 'customer_id': _id,
    'bank_account_id': _id, 'payment_due_date': _date, 'skonto_days': _number,
    'skonto_percent': _number, 'tax_rate': _rate, 'currency': _currency,
    'payment_terms': _text, 'order_number': _text, 'buyer_reference': _text,
    'buyer_route_id': _text, 'delivery_date': _date, 'service_date_end': _date, 'payment_means': _means,
}


def _unit(value):
    # Das Formular zeigt (und schickt zurück), was `unit_display` aus der gespeicherten Einheit macht:
    # „C62“ wird „Stk.“. Gleich ist, was gleich angezeigt wird.
    from export.einvoice_model import unit_display
    return unit_display(value)


def _quantity(value):
    if value is None or value == '':
        return None
    try:
        return Decimal(str(value)).normalize()
    except InvalidOperation:
        return str(value)


#: Die Spalten einer gespeicherten Position, die ``_items_differ`` vergleicht, in dieser Reihenfolge: Bezeichnung, Menge, Einheit, Einzelpreis, Satz und die
#: vier der Momentaufnahme eines Steuersatzes aus den Stammdaten (``ITEM_SNAPSHOT_COLUMNS``). Die EINE Abfrage dafür – ``update_invoice_fields`` und
#: ``correct_invoice`` lesen darüber (``stored_items``).
STORED_ITEMS_SQL = ('SELECT Description, Quantity, Unit, PricePerUnit, TaxRate, ' + ', '.join(ITEM_SNAPSHOT_COLUMNS)
                    + ' FROM InvoiceItems WHERE InvoiceId = ? ORDER BY Position, ID')


def stored_items(conn, invoice_id):
    """Die gespeicherten Positionen einer Rechnung für ``check_changes``/``_items_differ``: je Position ``(Description, Quantity, Unit, PricePerUnit, TaxRate,
    TaxCategory, TaxRateBp, TaxExemptReason, RevenueCoaId)`` in der Reihenfolge der Positionen, gelesen in der Verbindung oder Transaktion von ``conn``."""
    return conn.execute(STORED_ITEMS_SQL, (invoice_id,)).fetchall()


#: Spalten eines Belegs, die das Speichern der Maske nicht schreibt: Ändert sich eine davon, überschreibt eine offene Maske nichts. Ebenso die Zusatzzeilen: Sie kommen immer aus dem
#: Kontakt von jetzt, und schon das Ändern eines Kontakts trägt sie in ältere Belege ein (``_keep_address_lines``) – das ist kein anderes Fenster
_NOT_IN_STATE = frozenset({'Status', 'QuoteStatusBefore', 'SentAt', 'PDFPath', 'XMLPath', 'CreatedAt', 'UpdatedAt', 'SellerAddressLine', 'BuyerAddressLine'})


def _snapshot_key(values):
    """Die Momentaufnahme eines Steuersatzes aus den Stammdaten, wie ``_items_differ`` sie vergleicht – ``None`` ohne eine. ``values``: die vier Werte in der Reihenfolge von
    ``ITEM_SNAPSHOT_COLUMNS`` (gelesen wird nach dem Namen der Spalte, nie nach der Stelle). **Das Merkmal ist der Satz in Hundertstel Prozent** (``TaxRateBp`` nicht
    NULL), nicht die Art: ``TaxCategory`` ``'E'`` allein ist keine Momentaufnahme (das Beispiel eines Belegs nach § 19 trägt sie, ohne dass ein Eintrag dahintersteht).
    Verglichen werden Satz, Art, Grund der Befreiung und Erlöskonto."""
    snapshot = dict(zip(ITEM_SNAPSHOT_COLUMNS, values))
    if snapshot['TaxRateBp'] is None:
        return None
    return (_id(snapshot['TaxRateBp']), _text(snapshot['TaxCategory']) or 'S', _text(snapshot['TaxExemptReason']), _id(snapshot['RevenueCoaId']))


def _item_key(description, quantity, unit, price_minor, rate, snapshot=None):
    return (_text(description), _quantity(quantity), _unit(unit), price_minor, _rate(rate), snapshot)


def _items_differ(stored_rows, items):
    """Unterscheiden sich die Positionen (Bezeichnung, Menge, Einheit, Einzelpreis in Minor Units,
    Steuersatz, dazu die Momentaufnahme eines Steuersatzes aus den Stammdaten: Satz in Hundertstel Prozent, Art,
    Grund der Befreiung, Erlöskonto) – in dieser Reihenfolge? ``stored_rows``: ``(Description, Quantity, Unit,
    PricePerUnit, TaxRate, TaxCategory, TaxRateBp, TaxExemptReason, RevenueCoaId)`` aus der Datenbank (``stored_items``; eine Zeile
    mit nur den ersten fünf Werten gilt als eine ohne Momentaufnahme); ``items``: die Positionen wie bei
    ``insert_invoice_item``. Die Positionssumme ist abgeleitet und zählt nicht. Eine Position mit und eine ohne Momentaufnahme
    sind verschieden, zwei ohne sind es nie – so ändert sich für jeden Beleg ohne Momentaufnahme nichts."""
    try:
        new = [_item_key(item.get('description'), item.get('quantity'), item.get('unit', 'C62'),
                         to_minor(item.get('price_per_unit') or 0), item.get('tax_rate'),
                         _snapshot_key([item.get(ITEM_SNAPSHOT_KEYS[column]) for column in ITEM_SNAPSHOT_COLUMNS]))
               for item in items]
    except (TypeError, ValueError):
        return True
    width = len(ITEM_SNAPSHOT_COLUMNS)
    old = [_item_key(row[0], row[1], row[2], row[3], row[4], _snapshot_key((tuple(row[5:]) + (None,) * width)[:width]))
           for row in stored_rows]
    return old != new


def changed_open_fields(row, changes):
    """Von den Angaben in ``changes`` die änderbaren (Zahlungshinweis, Bestellnummer, Leitweg-ID,
    Leistungsdatum, Leistungszeitraum, Anschrift), deren Wert vom gespeicherten abweicht. Verglichen wird genau
    (leer und ``None`` sind dasselbe): Ein unverändertes Speichern schreibt keine Spalte – auch
    nicht den Leerwert an die Stelle von ``NULL`` –, eine Änderung nur am Zeilenumbruch aber schon.
    Nur beim Zahlungshinweis sind sie zweierlei (``db/payment_terms.py``): ``NULL`` druckt den Standardtext, leer keinen."""
    def text(key, value):
        if value is None:
            return None if key == 'payment_terms' else ''
        return str(value)
    return {key: value for key, value in changes.items()
            if KIND_OF[key] in (OPEN_INPUT, OPEN_DERIVED)
            and text(key, row.get(COLUMN_OF[key])) != text(key, value)}


def seller_snapshot(own_company):
    """Die Angaben der eigenen Firma (Zeile aus ``get_contact_by_id``) als Momentaufnahme für Rechnung und Angebot: die Felder ``seller_*`` wie bei
    ``insert_invoice``."""
    street, postal_code, city, country = document_address(own_company)
    name = own_company[4] or own_company[3] or ''
    return {
        'seller_name': name,
        'seller_company': own_company[4] or '',
        'seller_street': street,
        'seller_postal_code': postal_code,
        'seller_city': city,
        'seller_country': country,
        'seller_vat_id': document_tax_id(own_company),
        'seller_email': own_company[9] or '',
        'seller_phone': own_company[10] or '',
        'seller_website': website_of(own_company) or None,
        'seller_address_line': address_line(own_company, name, street, postal_code, city),
    }


def bank_snapshot(account):
    """Die Bankverbindung (Zeile aus ``get_account_by_id``; ``None`` = keine) als Momentaufnahme für die Rechnung: die Felder ``bank_*`` wie bei
    ``insert_invoice``, ohne die ID."""
    return {
        'bank_name': account[5] if account else '',
        'bank_iban': (account[3] or '') if account else '',
        'bank_bic': (account[4] or '') if account else '',
    }


def buyer_snapshot(customer):
    """Anschrift eines Kunden (Zeile aus ``get_contact_by_id``) als Momentaufnahme für die Rechnung: die Felder ``buyer_*`` wie bei ``insert_invoice``, in der
    Reihenfolge der Spalten. Gehört er zu einer Firma, geht der Beleg an sie; sein Name ist dann die Zeile darunter (``contacts.attention``)."""
    street, postal_code, city, country = document_address(customer)
    name = attention(customer) or customer[4] or customer[3] or ''
    return {
        'buyer_name': name,
        'buyer_company': customer[4] or '',
        'buyer_street': street,
        'buyer_postal_code': postal_code,
        'buyer_city': city,
        'buyer_country': country,
        'buyer_address_line': address_line(customer, name, street, postal_code, city),
    }


def _printed_line(stored, contact, party):
    """Die Zusatzzeile, die ein gespeicherter Beleg druckt: seine eigene. Trägt er keine (NULL: aus einem Import oder von vor 2.18.0), ist es die seines Kontakts
    (``contacts.address_line``). ``party``: Name, Firma, Straße, PLZ und Ort, wie sie auf ihm stehen."""
    name, _company, *place = party
    return address_line(contact, name, *place) if stored is None else stored


def seller_line(document, own_company):
    """Die Zusatzzeile des Absenders auf dem Beleg ``document`` (``SELECT *``); ``own_company``: der Kontakt dazu."""
    return _printed_line(document[60], own_company, document[4:9])


def buyer_line(document, customer):
    """Die Zusatzzeile des Käufers auf dem Beleg ``document`` (``SELECT *``); ``customer``: der Kontakt dazu."""
    return _printed_line(document[61], customer, document[14:19])


def stored_buyer(document, customer):
    """Die Felder von ``buyer_snapshot``, wie der gespeicherte Beleg ``document`` (``SELECT *``) sie druckt; ``customer``: der Kontakt dazu."""
    return dict(zip(('buyer_name', 'buyer_company', 'buyer_street', 'buyer_postal_code', 'buyer_city', 'buyer_country', 'buyer_address_line'),
                    (*document[14:20], buyer_line(document, customer))))


def buyer_lines(buyer):
    """Die Zeilen der Anschrift, wie der Beleg sie druckt – für das PDF und die Vorschau der Maske. ``buyer``: ``buyer_snapshot`` oder ``stored_buyer``."""
    name, company, *place, country, line = buyer.values()
    return address_block(company, name, line, *place, country)


#: Beim Berichtigen: Die Anschrift aus den Stammdaten brächte einen Namen mit, zu dem die gesperrte Nummer nicht gehört
OTHER_BUYER_MESSAGE = 'Die Stammdaten nennen heute einen anderen Namen mit anderer USt-IdNr. Bitte die Rechnung stornieren und neu ausstellen.'


def other_buyer(name, number, customer):
    """Nennen die heutigen Stammdaten (``customer``: Zeile aus ``get_contact_by_id``) einen anderen Kunden als die versendete Rechnung – anderer Name, und die Nummer der
    Rechnung (``number``, gesperrt) gehört nicht zu ihm? Dann lässt sich die Anschrift nicht übernehmen: Der neue Name stünde bei der alten Nummer."""
    fresh = buyer_snapshot(customer)
    return bool(number) and plain(number) != plain(document_tax_id(customer)) and plain(name) != plain(fresh['buyer_company'] or fresh['buyer_name'])


def _snapshot_differs(stored, snapshot):
    """``snapshot`` ``None``: Die Maske zeigt keinen Kontakt – leere Felder; das Land steht in beiden Momentaufnahmen an sechster Stelle und ist dann ``DE``."""
    shown = snapshot.values() if snapshot else [''] * 5 + ['DE'] + [''] * (len(stored) - 6)
    return [str(value or '') for value in stored] != [str(value or '') for value in shown]


def outdated_seller(row, own_company):
    """Trägt der gespeicherte Beleg ``row`` (``SELECT *``) andere Angaben der eigenen Firma, als die Maske zeigt und ein Speichern heute schriebe? ``own_company``:
    ihr Kontakt (``None``: keiner). Verglichen wird mit ``seller_snapshot``, in der Reihenfolge der Spalten; NULL und leer sind gleich."""
    return _snapshot_differs([*row[4:9], row[9] or 'DE', *row[10:13], row[59], seller_line(row, own_company)], seller_snapshot(own_company) if own_company else None)


def outdated_buyer(row, customer):
    """Dasselbe für die Anschrift und die USt-IdNr. des Kunden (``buyer_snapshot``)."""
    return _snapshot_differs([*row[14:19], row[19] or 'DE', buyer_line(row, customer), row[20]],
                             {**buyer_snapshot(customer), 'buyer_vat_id': document_tax_id(customer)} if customer else None)


def outdated_bank(row, account):
    """Dasselbe für die Bankverbindung (``bank_snapshot``); ``account`` ``None``: keine gewählt."""
    return _snapshot_differs(row[31:34], bank_snapshot(account))


def check_changes(row, changes, stored_items=None, items=None):
    """Welche gesperrten Angaben würde dieser Schreibversuch ändern?

    ``row``: die gespeicherte Rechnung (Spalte → Wert), ``changes``: die beabsichtigten Werte
    (Schlüssel wie bei ``insert_invoice``). Es zählen nur die Schlüssel, die ``changes`` nennt –
    wer nur den Zahlungshinweis schickt, ändert sonst nichts. Eine bearbeitbare Rechnung hat nichts
    Gesperrtes; bei einer gesperrten zählen die Finanzangaben, bei einer abgeschlossenen auch die
    übrigen Eingaben. Abgeleitete Werte (Absender, Bank, Summen, Anschrift) werden nicht
    verglichen: Sie ändern sich nur mit der Eingabe, aus der sie stammen.

    ``stored_items``/``items`` (beide angegeben): die Positionen, gespeichert und neu.

    Returns die Bezeichnungen der Angaben, die sich änderten (leer: nichts Gesperrtes)."""
    group = row_group(row)
    if group == EDITABLE:
        return []
    kinds = (LOCKED_INPUT,) if group == LOCKED else (LOCKED_INPUT, OPEN_INPUT)
    problems = []
    for key, value in changes.items():
        if KIND_OF.get(key) not in kinds:
            continue
        normalize = _NORMALIZE[key]
        if normalize(row.get(COLUMN_OF[key])) != normalize(value) and LABEL_OF[key] not in problems:
            problems.append(LABEL_OF[key])
    if stored_items is not None and items is not None and _items_differ(stored_items, items):
        problems.append(ITEMS_LABEL)
    return problems


# ── Statusübergänge ──────────────────────────────────────────────────────────
# Art eines Übergangs; sie sagt der Oberfläche, was nach dem Wechsel zu tun ist:
#   free       Entwurf ↔ abgeschlossen: nichts
#   send       Versenden: Forderung buchen, Dokument erzeugen – der einzige Weg in die Sperre
#   switch     versendet ↔ überfällig: nichts buchen, nichts erzeugen
#   reopen     zurückholen (versendet/überfällig → Entwurf/abgeschlossen): die Forderung wird wieder entfernt,
#              die versendeten Dokumente wandern nach „Fassungen“ (nichts davon halb: scheitert eines, bleibt alles)
#   mark_paid  „bezahlt“ von Hand (Skonto): nichts
#   cancel     storniert von Hand – nur für eine Rechnung ohne positiven Betrag (``NO_POSITIVE``: Gutschrift, 0-€-Rechnung),
#              die keine Stornorechnung bekommt: Die Forderung geht, solange nichts an ihr hängt (keine Zahlung; nur die
#              der App, sonst bleibt sie stehen)
#   revive     storniert → versendet/überfällig: Forderung wieder buchen, ein fehlendes Dokument nachziehen –
#              nur für eine stornierte Rechnung OHNE Stornorechnung (Altbestand, Import, von Hand storniert)
#   heal       bezahlt/Teilzahlung → versendet/überfällig, nur ohne Zahlung: heilt einen verwaisten Zustand
#   same       derselbe Status
# Eine Rechnung mit positivem Betrag wird nicht über den Status storniert, sondern über „Stornieren“
# (``cancel_invoice``, db/invoice_storno.py): Für sie lehnt ``check_transition`` den Übergang nach ``cancelled`` ab.
UNPAID, PAID = 'unpaid', 'paid'      # Bedingung: keine bzw. mindestens eine zugeordnete Zahlung
NO_POSITIVE = 'no_positive'          # Bedingung: der Betrag (Brutto) der Rechnung ist nicht positiv

TRANSITIONS = {
    'draft': {'finalized': ('free', None), 'sent': ('send', None)},
    'finalized': {'draft': ('free', None), 'sent': ('send', None)},
    'sent': {'overdue': ('switch', None), 'draft': ('reopen', UNPAID),
             'finalized': ('reopen', UNPAID), 'paid': ('mark_paid', PAID),
             'cancelled': ('cancel', NO_POSITIVE)},
    'overdue': {'sent': ('switch', None), 'draft': ('reopen', UNPAID),
                'finalized': ('reopen', UNPAID), 'paid': ('mark_paid', PAID),
                'cancelled': ('cancel', NO_POSITIVE)},
    'partial_payment': {'paid': ('mark_paid', PAID), 'sent': ('heal', UNPAID),
                        'overdue': ('heal', UNPAID), 'cancelled': ('cancel', NO_POSITIVE)},
    'paid': {'sent': ('heal', UNPAID), 'overdue': ('heal', UNPAID), 'cancelled': ('cancel', NO_POSITIVE)},
    'cancelled': {'sent': ('revive', None), 'overdue': ('revive', None)},
}

Verdict = namedtuple('Verdict', 'kind message code')
# ``archived``: wie viele versendete Dokumente (PDF/XML) das Zurückholen in „Fassungen“ abgelegt hat;
# ``moved``: wie viel von den Zahlungen der stornierten Rechnung das Versenden einer Ersatzrechnung auf sie übertragen hat
# (Minor Units), ``payment_hint``: der Hinweis dazu für den Nutzer (``None``, wenn es nichts zu sagen gab);
# ``confirm``: bei einer Rückfrage statt einer Ablehnung die Art der Bestätigung (``'exported'``), sonst ``None``
class StatusChange(namedtuple('StatusChange', 'ok message code old new kind archived moved payment_hint confirm',
                              defaults=(0, 0, None, None))):
    __slots__ = ()

    def _asdict(self):
        """Wie das benannte Tupel, aber ``confirm`` steht nur da, wo es gesetzt ist: Die Form jedes Ergebnisses, das keine Rückfrage ist, bleibt, wie sie war – die Schnappschüsse
        (``tests/single_rate_golden_2_6_6.json``) zeichnen sie so auf."""
        fields = super()._asdict()
        if fields['confirm'] is None:
            del fields['confirm']
        return fields


def _quoted(status):
    return f'„{STATUS_LABELS.get(status, status)}“'


def check_transition(old, new, payments, has_storno=False, gross=None):
    """Darf eine Rechnung vom Status ``old`` auf ``new``, wenn ``payments`` Zahlungen zugeordnet
    sind? Returns ``Verdict(kind, message, code)``: bei Erlaubnis die Art des Übergangs, sonst ein
    Klartext und der Statuscode für die Antwort. ``has_storno``: Zu der Rechnung gibt es eine
    Stornorechnung – sie bleibt storniert (kein Übergang ``revive``). ``gross``: der gespeicherte Betrag
    (Brutto, in Minor Units oder Euro – nur ob er positiv ist, zählt); ohne Angabe gilt er als positiv. Nach
    ``cancelled`` darf nur eine Rechnung ohne positiven Betrag (``NO_POSITIVE``), jede andere wird über
    „Stornieren“ storniert."""
    old, new = canonical_status(old), canonical_status(new)
    if new == old:
        return Verdict('same', None, 200)
    rule = TRANSITIONS.get(old, {}).get(new)
    if rule is None:
        return Verdict(None, _not_allowed(old, new), 409)
    kind, condition = rule
    if kind == 'revive' and has_storno:
        return Verdict(None, HAS_STORNO_MESSAGE, 409)
    if condition == NO_POSITIVE and (gross is None or gross > 0):
        return Verdict(None, CANCEL_VIA_STORNO_MESSAGE, 409)
    if condition == UNPAID and payments:
        if kind == 'reopen':
            return Verdict(None, 'Zu dieser Rechnung sind Zahlungen zugeordnet – sie lässt sich '
                                 'nicht zurück auf Entwurf oder Abgeschlossen setzen. Erst die '
                                 'Zuordnungen entfernen.', 409)
        return Verdict(None, f'Der Status {_quoted(old)} ergibt sich aus den zugeordneten '
                             'Zahlungen und ändert sich mit ihnen.', 409)
    if condition == PAID and not payments:
        return Verdict(None, 'Bezahlt nur möglich, wenn mindestens eine Zahlung verknüpft ist.', 400)
    return Verdict(kind, None, 200)


def _not_allowed(old, new):
    if old not in STATUS_LABELS:
        return f'Der Status „{old}“ ist unbekannt und lässt sich hier nicht ändern.'
    if old == 'cancelled':
        return ('Eine stornierte Rechnung lässt sich nur wieder auf „Versendet“ oder '
                '„Überfällig“ setzen.')
    if old in EDITABLE_STATUSES:
        if new == 'cancelled':
            return 'Ein Entwurf wird nicht storniert – er lässt sich löschen, solange er ein Entwurf ist.'
        return (f'Der Status {_quoted(new)} gilt erst für eine versendete Rechnung – '
                'zuerst auf „Versendet“ setzen.')
    if new in EDITABLE_STATUSES:
        return ('Eine Rechnung mit Zahlungen lässt sich nicht zurück auf Entwurf oder '
                'Abgeschlossen setzen.')
    if new == 'partial_payment':
        return 'Teilzahlung wird automatisch gesetzt, sobald eine Zahlung zugeordnet ist.'
    return f'Der Status {_quoted(old)} lässt sich nicht auf {_quoted(new)} setzen.'


def allowed_targets(status, payments, has_storno=False, gross=None):
    """Die Status, auf die diese Rechnung gesetzt werden darf (ohne den aktuellen) – in der
    Reihenfolge von ``STATUS_LABELS``. Die Statusauswahl der Oberfläche bietet nur diese an;
    „storniert“ gehört nur dazu, wenn die Rechnung keinen positiven Betrag hat (``gross``, siehe
    ``check_transition``; ohne Angabe gilt er als positiv – dann geht es über ``cancel_invoice``), und
    eine Rechnung mit Stornorechnung (``has_storno``) bleibt storniert."""
    return [new for new in STATUS_LABELS
            if new != canonical_status(status)
            and check_transition(status, new, payments, has_storno, gross).message is None]


# ── Zugriff auf die gespeicherte Rechnung ────────────────────────────────────

def invoice_row(conn, invoice_id):
    """Die gespeicherte Rechnung als Spalte → Wert (rohe Werte, Geld in Minor Units); ``None``,
    wenn es sie nicht gibt oder der Beleg ein Angebot ist."""
    cursor = conn.execute('SELECT * FROM Invoices WHERE ID = ?', (invoice_id,))
    values = cursor.fetchone()
    if values is None:
        return None
    row = dict(zip((column[0] for column in cursor.description), values))
    return row if (row.get('DocumentType') or 'invoice') == 'invoice' else None


def has_storno(conn, invoice_id):
    """Gibt es zu dieser Rechnung eine Stornorechnung (``Invoices.CancelsInvoiceId``)? In der Transaktion
    von ``conn``."""
    return conn.execute('SELECT 1 FROM Invoices WHERE CancelsInvoiceId = ?', (invoice_id,)).fetchone() is not None


def _begin_immediate(conn):
    """Schreibsperre holen, falls der Aufrufer noch keine Transaktion begonnen hat: Prüfen und
    Schreiben sehen dann denselben Stand, zwei gleichzeitige Anfragen laufen nacheinander."""
    if not conn.in_transaction:
        conn.execute('BEGIN IMMEDIATE')


class InvoiceLockMixin:
    def _keep_address_lines(self, conn, contact_id):
        """Bevor sich ein Kontakt ändert: Jeder Beleg, der seine Zusatzzeile nicht trägt (NULL), hält die fest, die er bis jetzt druckt – so ändert sich mit dem Kontakt die Anschrift
        keines Belegs. Betroffen sind die Belege des Kontakts und die der Personen, die zu ihm gehören. In der Transaktion von ``conn``, vor dem ersten Schreiben."""
        cursor = conn.cursor()
        cursor.row_factory = sqlite3.Row                    # die Angaben eines Kontakts werden über ihre Namen gelesen
        contacts = {row[0]: row for row in cursor.execute(f'{self._CONTACTS_QUERY} WHERE c.ID = ? OR pd.CompanyContactID = ?', (contact_id, contact_id))}
        marks = ', '.join('?' * len(contacts))
        for party, index, column, line in (('OwnCompanyId', 3, 'SellerAddressLine', seller_line), ('CustomerId', 13, 'BuyerAddressLine', buyer_line)):
            documents = conn.execute(f'SELECT * FROM Invoices WHERE {column} IS NULL AND {party} IN ({marks})', tuple(contacts)).fetchall()
            conn.executemany(f'UPDATE Invoices SET {column} = ? WHERE ID = ?', [(line(document, contacts[document[index]]), document[0]) for document in documents])

    def invoice_state(self, document_id, conn=None):
        """Der Änderungsstand einer Rechnung oder eines Angebots (``row_state``): der Kopf ohne ``_NOT_IN_STATE`` und die Positionen (ohne ihre IDs – das Speichern legt
        sie neu an). ``None``, wenn es den Beleg nicht gibt. ``conn``: die Verbindung der laufenden Transaktion."""
        with self._reading(conn) as reader:
            head = state_rows(reader.execute('SELECT * FROM Invoices WHERE ID = ?', (document_id,)), _NOT_IN_STATE)
            items = state_rows(reader.execute('SELECT * FROM InvoiceItems WHERE InvoiceId = ? ORDER BY Position, ID', (document_id,)), ('ID', 'InvoiceId'))
        return row_state(head + items) if head else None

    def update_invoice_fields(self, tx, invoice_id, invoice_data, items=None, correcting=False):
        """Eine gespeicherte Rechnung in der Transaktion ``tx`` aktualisieren – die einzige Stelle,
        die den Kopf einer Rechnung beim Speichern im Formular überschreibt.

        ``invoice_data``: die Felder (Schlüssel wie bei ``insert_invoice``; Status, Pfade und
        unbekannte Schlüssel gibt es hier nicht), ``items``: die Positionen wie bei
        ``insert_invoice_item`` (ohne ``invoice_id``) oder ``None`` für „Positionen unverändert“.

        * bearbeitbar: alle Felder werden geschrieben, die Positionen ersetzt – die Rechnungsnummer
          nicht mehr, sobald die Rechnung schon einmal versendet war (:class:`InvoiceLocked`; ist die neue
          Nummer bis auf Leerraum die gespeicherte, wird sie nicht geschrieben);
        * gesperrt: ändert ``check_changes`` etwas Gesperrtes, bleibt alles, wie es ist
          (:class:`InvoiceLocked`); sonst werden die änderbaren Felder geschrieben – aber nur mit
          ``correcting=True``, dem Aufruf aus ``correct_invoice``, das Fassung und Protokoll anlegt; ohne
          ihn ist eine Änderung daran eine Berichtigung, die hier nicht stattfinden darf;
        * abgeschlossen: nichts wird geschrieben, jede Änderung wird abgelehnt – ebenso bei einer
          Stornorechnung, die immer so behandelt wird (:data:`STORNO_LOCKED_MESSAGE`).

        Geprüft wird gegen den Stand in der Transaktion, geschrieben mit der Statusgruppe in der
        ``WHERE``-Bedingung – eine zweite Anfrage, die die Rechnung inzwischen versendet hat, ändert
        sie nicht mehr. Returns ``'edited'``, ``'open'`` (nur änderbare Felder) oder
        ``'unchanged'``; :class:`DocumentNotFound`, wenn es die Rechnung nicht gibt."""
        unknown = sorted(key for key in invoice_data if key not in COLUMN_OF)
        if unknown:
            raise ValueError(f'unbekannte Rechnungsfelder: {", ".join(unknown)}')
        conn = tx.conn
        _begin_immediate(conn)
        row = invoice_row(conn, invoice_id)
        if row is None:
            raise DocumentNotFound('Rechnung nicht gefunden.')
        group = row_group(row)
        if group == EDITABLE:
            if ('invoice_number' in invoice_data and invoice_data['invoice_number'] != row['InvoiceNumber']
                    and self.was_sent_before(invoice_id, conn)):
                if _text(row['InvoiceNumber']) != _text(invoice_data['invoice_number']):
                    raise InvoiceLocked(NUMBER_KEPT_MESSAGE, [LABEL_OF['invoice_number']])
                # Gleich bis auf Leerraum: Die Sperre hat nichts zu beanstanden, geschrieben wird die Nummer aber nicht –
                # sonst stünde ``'26R001 '`` in der Datenbank (das Dict des Aufrufers bleibt, wie es ist)
                invoice_data = {key: value for key, value in invoice_data.items() if key != 'invoice_number'}
            if invoice_data:
                self._write_fields(conn, invoice_id, invoice_data, EDITABLE)
            if items is not None:
                conn.execute('DELETE FROM InvoiceItems WHERE InvoiceId = ?', (invoice_id,))
                for item in items:
                    self.insert_invoice_item({**item, 'invoice_id': invoice_id}, tx=tx)
            return 'edited'
        stored_rows = stored_items(conn, invoice_id) if items is not None else None
        problems = check_changes(row, invoice_data, stored_rows, items)
        if problems:
            payments = conn.execute('SELECT COUNT(*) FROM InvoicePayments WHERE InvoiceID = ?',
                                    (invoice_id,)).fetchone()[0]
            raise InvoiceLocked(lock_message(row['Status'], payments, is_storno(row)), problems)
        open_data = changed_open_fields(row, invoice_data)
        if group == CLOSED:
            if open_data:
                raise InvoiceLocked(closed_message(row), [LABEL_OF[key] or key for key in open_data])
            return 'unchanged'
        if not open_data:
            return 'unchanged'
        if not correcting:
            raise InvoiceLocked(CHANGED_MESSAGE)
        self._write_fields(conn, invoice_id, open_data, LOCKED)
        return 'open'

    @staticmethod
    def _write_fields(conn, invoice_id, invoice_data, group):
        """``UPDATE`` der genannten Felder, nur solange die Rechnung noch in dieser Statusgruppe
        steht (``EDITABLE`` oder ``LOCKED``)."""
        columns = [COLUMN_OF[key] for key in invoice_data]
        values = [to_minor(value or 0) if COLUMN_OF[key] in MONEY_COLUMNS else value
                  for key, value in invoice_data.items()]
        if group == EDITABLE:
            guard, params = "COALESCE(Status, 'draft') IN (?, ?)", sorted(EDITABLE_STATUSES)
        else:
            guard = "COALESCE(Status, 'draft') NOT IN (?, ?, ?)"
            params = sorted(EDITABLE_STATUSES | CLOSED_STATUSES)
        sql = (f"UPDATE Invoices SET {', '.join(f'{column} = ?' for column in columns)} "
               f"WHERE ID = ? AND COALESCE(DocumentType, 'invoice') = 'invoice' AND {guard}")
        refs = {column: value for column, value in zip(columns, values)
                if column in ('OwnCompanyId', 'CustomerId', 'BankAccountId')}
        with fk_explained(conn, 'Invoices', refs):
            cursor = conn.execute(sql, [*values, invoice_id, *params])
        if cursor.rowcount != 1:
            raise InvoiceLocked(CHANGED_MESSAGE)

    def set_invoice_status(self, invoice_id, new_status, user_name=None, confirm_exported=False):
        """Den Status einer Rechnung setzen – nach der Übergangstabelle (``TRANSITIONS``), in EINER
        Transaktion: Prüfen, Status, Forderungsbuchung und (beim Zurückholen) das Ablegen der
        versendeten Dokumente gelingen gemeinsam oder gar nicht.

        Geschrieben werden der Status und, außer beim Wechsel zwischen versendet und überfällig,
        ``AmountDue`` aus den Zahlungen (der gewählte Status bleibt). Dazu je nach Art des Übergangs
        (``StatusChange.kind``):

        * ``send`` / ``revive``: die Forderung wird gebucht („Debitoren an Wartekonto“, nur zu einem
          Steuersatz mit Wartekonto); ein Beleg mit Steuersatz je Position (``MixedTaxRates``) bucht je
          Satzgruppe eine Forderungszeile (``_book_mixed_receivable``) – lässt er sich nicht buchen (Positionen
          passen nicht zu den Summen, ein Satz mit Brutto unter 0 …), lehnt der feste Klartext ab (409, vor dem ersten
          Schreiben, kein Konto angelegt), haben sich die Gruppen seit der Vorbereitung geändert, ``CHANGED_MESSAGE``. Ebenso lehnt jeder Beleg ab, dessen
          Momentaufnahmen eines Steuersatzes aus den Stammdaten sich widersprechen (``TAX_ENTRY_CONTRADICTION``, auch mit EINEM Satz), und einer, dem ein Erlöskonto der
          Stammdaten fehlt (``TAX_SEND_NO_REVENUE``): nichts geschrieben und kein Konto angelegt – auch nicht das Erlöskonto des Umzugs der Zahlungen;
          ``send`` setzt außerdem ``SentAt``, den Zeitpunkt des ersten
          Versands (ein späteres Versenden ändert ihn nicht). Ersetzt die versendete Rechnung eine stornierte
          (``Invoices.ReplacesInvoiceId``), ziehen die Zahlungen der stornierten Rechnung auf sie um
          (``_move_replaced_payments``, ``StatusChange.moved``/``payment_hint``); eine Zuordnung, die sich nicht neu
          buchen lässt, bleibt an der stornierten Rechnung (der Hinweis nennt den Grund), nur ein Datenbankfehler mitten im
          Umzug lehnt den Versand ab (409, nichts geändert); trägt eine der beiden Rechnungen einen Steuersatz je Position,
          zieht nichts um, und der Hinweis ist ``MOVE_MIXED_HINT`` (nach einer Erstattung dazu, was erstattet ist; ist alles erstattet, sagt es der Hinweis
          wie bei einem Beleg mit einem Satz);
        * ``reopen``: die Forderung wird entfernt – aber nur eine, die die App selbst gebucht hat und
          die an nichts hängt, sonst wird das Zurückholen mit Klartext abgelehnt (nichts geändert). Stand
          die Forderung schon in einem DATEV-Export (``BookingExports``), fragt es zuerst nach: 409 mit
          ``REOPEN_EXPORTED_QUESTION`` und ``StatusChange.confirm == 'exported'``, nichts geändert – erst
          mit ``confirm_exported=True`` geschieht es (die Rückfrage kommt nach den Ablehnungen, nie
          davor; wo es keinen Export gab, entfällt sie).
          PDF und XML wandern nach ``invoices/<Jahr>/Fassungen/<ID>/`` (``archive_sent_documents``) und
          werden in ``InvoiceDocumentVersions`` festgehalten, ihre Pfade werden geleert, die Fassung
          zählt um eins hoch (nur, wenn eine Datei abgelegt wurde); scheitert das Verschieben, bleibt
          alles, wie es war;
        * ``cancel``: die Forderung geht, solange nichts an ihr hängt (keine Zahlung; nicht von der App
          gebucht: bleibt stehen).

        Auf „storniert“ setzt dieser Weg nur eine Rechnung ohne positiven Betrag (Gutschrift, 0-€-Rechnung – sie
        bekommt keine Stornorechnung); entschieden wird in der Transaktion am gespeicherten Betrag. Für jede andere ist
        es ``cancel_invoice`` (Stornorechnung), hier 409. Eine stornierte Rechnung mit Stornorechnung bleibt storniert
        (409), die Stornorechnung selbst ändert ihren Status nie (409).

        Jeder gelungene Wechsel (außer demselben Status) steht im Protokoll ``InvoiceCorrections``
        (``Action='status'``) – wer ihn ausgelöst hat, sagt ``user_name``. Was die Zahlungslogik am Status
        ändert (``_recalc_invoice``), protokolliert sie nicht.

        Das Erzeugen des Dokuments beim Versenden bleibt dem Aufrufer, danach. Returns
        :class:`StatusChange`, bei einer Ablehnung mit Klartext in ``message`` und dem Statuscode
        für die Antwort in ``code``."""
        new = canonical_status(new_status)
        # Konten, die der Wechsel braucht, werden bei Bedarf angelegt – in eigenen Verbindungen, nie
        # innerhalb der Transaktion (ein zweiter Schreiber sperrte sich selbst). Fehlt einer Satzgruppe mit einem Steuersatz aus den Stammdaten das Erlöskonto,
        # lehnt das Versenden ab (``_entry_revenue_blocker``) – dann entsteht auch kein Konto: weder das Wartekonto der Forderung noch das Erlöskonto des Umzugs der
        # Zahlungen (``_payment_move_context`` löst es auf und legt dabei 4184/4185 an, wo sie fehlen), der Umzugskontext folgt dem Blocker und läuft nur ohne Ablehnung
        entry_blocker = self._entry_revenue_blocker(invoice_id, new)
        accounts, accounts_key = (None, None) if entry_blocker else self._receivable_accounts_for(invoice_id, new)
        move = None if entry_blocker else self._payment_move_context(invoice_id, new)
        old = kind = payment_hint = waiting_hint = None
        moved = 0
        archived = []
        try:
            with self.transaction() as tx:
                conn = tx.conn
                conn.execute('BEGIN IMMEDIATE')
                row = invoice_row(conn, invoice_id)
                if row is None:
                    raise _Refusal('Rechnung nicht gefunden', 404)
                old = canonical_status(row['Status'])
                if is_storno(row):
                    raise _Refusal(STORNO_STATUS_MESSAGE, 409)
                payments = conn.execute('SELECT COUNT(*) FROM InvoicePayments WHERE InvoiceID = ?',
                                        (invoice_id,)).fetchone()[0]
                verdict = check_transition(old, new, payments,
                                           old == 'cancelled' and has_storno(conn, invoice_id),
                                           row['SumGross'] or 0)
                if verdict.message:
                    raise _Refusal(verdict.message, verdict.code)
                kind = verdict.kind
                if kind == 'same':
                    return StatusChange(True, None, 200, old, new, kind)
                if kind == 'reopen':
                    blocker = self._reopen_blocker(conn, row)
                    if blocker:
                        raise _Refusal(blocker, 409)
                    removable, _ = self._receivable_removal(conn, row['InvoiceNumber'])
                    if removable and not confirm_exported and self.exported_booking_ids(conn, removable):
                        raise _Refusal(REOPEN_EXPORTED_QUESTION, 409, confirm='exported')
                if kind in ('send', 'revive'):
                    if entry_blocker:
                        raise _Refusal(entry_blocker, 409)       # ein Erlöskonto der Stammdaten fehlt: nichts geschrieben, kein Konto angelegt
                    # Der Stand, für den die Konten gelten: bei einem Beleg mit Steuersatz je Position seine Satzgruppen samt den Momentaufnahmen der Stammdaten (lassen
                    # sie sich nicht buchen, lehnt der Klartext ab – nichts geschrieben, kein Konto angelegt), sonst der Steuersatz, bei einer Momentaufnahme mit ihr.
                    # Hat er sich seit der Vorbereitung geändert (auch ein gleichzeitig neu gespeicherter Entwurf), ebenso
                    try:
                        current_key, detail = self._send_key(conn, invoice_id, row['TaxRate'], has_mixed_rates(row.get('MixedTaxRates')))
                    except MixedNotBookable as exc:
                        raise _Refusal(str(exc), 409) from None
                    if accounts_key != current_key:
                        raise _Refusal(CHANGED_MESSAGE, 409)      # der Steuersatz (bzw. die Satzgruppen, die Momentaufnahme) hat sich inzwischen geändert
                cursor = conn.execute(
                    "UPDATE Invoices SET Status = ?, UpdatedAt = CURRENT_TIMESTAMP "
                    "WHERE ID = ? AND COALESCE(Status, 'draft') = ?",
                    (new, invoice_id, row['Status'] or 'draft'))
                if cursor.rowcount != 1:
                    raise _Refusal(CHANGED_MESSAGE, 409)
                version = document_version(row)
                if kind != 'switch':
                    self._recalc_invoice(conn, invoice_id, adjust_status=False)
                if kind == 'send':
                    conn.execute('UPDATE Invoices SET SentAt = COALESCE(SentAt, CURRENT_TIMESTAMP) '
                                 'WHERE ID = ?', (invoice_id,))
                if kind in ('send', 'revive'):
                    self._book_receivable(tx, row, accounts)
                    waiting_hint = self._waiting_hint(accounts, current_key, detail)
                    if kind == 'send' and move:
                        # Die Zahlungen der stornierten Rechnung ziehen auf die Ersatzrechnung um – in dieser
                        # Transaktion: scheitert etwas, ist auch der Versand nicht passiert
                        if (row['ReplacesInvoiceId'] != move['replaced_id']
                                or self._revenue_rate_key(row['TaxRate']) != self._revenue_rate_key(move['tax_rate'])
                                or uses_small_business_rule(row['TaxRate']) != uses_small_business_rule(move['tax_rate'])):
                            # inzwischen geändert: das Erlöskonto gälte nicht mehr (der Platzhalter −1 und ein Satz von 0 % teilen den Schlüssel des Satzes,
                            # nur der Platzhalter bucht nach dem Datum der Bankbewegung)
                            raise _Refusal(CHANGED_MESSAGE, 409)
                        try:
                            moved, payment_hint = self._move_replaced_payments(tx, row, move)
                        except PaymentMoveFailed as exc:
                            raise _Refusal(str(exc), 409) from None
                elif kind == 'cancel':
                    self._drop_receivable(conn, invoice_id, row['InvoiceNumber'])
                elif kind == 'reopen':
                    self._drop_receivable(conn, invoice_id, row['InvoiceNumber'])
                    now = conn.execute('SELECT CURRENT_TIMESTAMP').fetchone()[0]
                    archived = self._archive_documents(conn, invoice_id, version, 'reopened', now,
                                                       ARCHIVE_FAILED_MESSAGE)
                    conn.execute('UPDATE Invoices SET PDFPath = NULL, XMLPath = NULL WHERE ID = ?',
                                 (invoice_id,))
                    if archived:
                        version += 1
                        conn.execute('UPDATE Invoices SET DocumentVersion = ? WHERE ID = ?',
                                     (version, invoice_id))
                self._log_invoice_change(conn, invoice_id, row['InvoiceNumber'], user_name, 'status',
                                         'Status', old, new, version)
        except _Refusal as refusal:
            return StatusChange(False, str(refusal), refusal.code, old, new, None, confirm=refusal.confirm)
        except BaseException:
            # Auch ein scheiternder Commit: die Dokumente liegen wieder dort, wo die Rechnung sie sucht
            self._restore_archived(archived)
            raise
        return StatusChange(True, None, 200, old, new, kind, len(archived), moved,
                            ' '.join(part for part in (waiting_hint, payment_hint) if part) or None)

    def _payment_move_context(self, invoice_id, new):
        """Was der Umzug der Zahlungen beim Versenden einer Ersatzrechnung vor der Transaktion braucht, sonst ``None``:
        der Wechsel ist ein Versand (``send``), und die Rechnung ersetzt eine stornierte (``Invoices.ReplacesInvoiceId``).
        Wie bei der Forderung werden Konten, die das Auflösen anlegen könnte, in eigenen Verbindungen aufgelöst – nie in
        der Transaktion. Der Schlüssel ``revenue_coa`` ist das Erlöskonto der neuen Rechnung (``resolve_revenue_coa``;
        ``None``: für ihren Steuersatz ist keines hinterlegt, dann zieht nichts um – und bei einem Steuersatz je Position
        (``MixedTaxRates``) und bei einem Erlöskonto aus den Stammdaten (``InvoiceItems.RevenueCoaId``, an einer der beiden Rechnungen) immer: Dort wird der
        Kopfsatz nie aufgelöst, und ``_move_replaced_payments`` zieht nichts um), ``bank_coas`` das SKR-Konto
        {Account_ID: COA-ID} jedes Bankkontos, über das die stornierte Rechnung bezahlt wurde (nur mit SKR-Nummer).

        **Eine neue Rechnung ohne Steuerausweis (§ 19)** bucht nach dem Datum der Bankbewegung jeder Zahlung (4185 bis 2025, 4184 ab 2026): ``revenue_coa`` ist dann ``None``,
        und ``revenue_by_number`` {Kontonummer: COA-ID} nennt das Konto je Nummer, die eine Zahlung der stornierten Rechnung braucht (``_revenue_by_number``; fehlt es, wird es
        hier angelegt – nur das, was eine Zahlung braucht: ein Bestand, der nur 2026 kennt, bekommt kein 4185). Sonst ist ``revenue_by_number`` ``None``."""
        if new != 'sent':
            return None
        conn = self._get_connection()
        try:
            row = invoice_row(conn, invoice_id)
            if row is None or not row.get('ReplacesInvoiceId') or check_transition(row['Status'], new, 0).kind != 'send':
                return None
            replaced_id = row['ReplacesInvoiceId']
            account_ids = [r[0] for r in conn.execute(
                'SELECT DISTINCT b.Account_ID FROM InvoicePayments ip JOIN Bookings b ON b.ID = ip.BookingID '
                'WHERE ip.InvoiceID = ? AND b.Account_ID IS NOT NULL', (replaced_id,))]
            bank_dates = [r[0] for r in conn.execute(
                "SELECT DISTINCT b.DateBooking FROM InvoicePayments ip JOIN Bookings b ON b.ID = ip.BookingID "
                "WHERE ip.InvoiceID = ? AND ip.Amount > 0 AND b.BookingType = 'bank' AND b.Amount > 0", (replaced_id,))]
            entry = self._entry_accounts(conn, replaced_id) or self._entry_accounts(conn, invoice_id)
            try:
                self._send_key(conn, invoice_id, row['TaxRate'], has_mixed_rates(row.get('MixedTaxRates')))
            except MixedNotBookable:
                return None     # der Beleg lässt sich nicht buchen, das Versenden lehnt in der Transaktion ab: kein Konto auflösen oder anlegen
        finally:
            conn.close()
        bank_coas = {}
        for account_id in account_ids:
            account = self.get_account_by_id(account_id)
            coa = self.get_coa_id_by_account_number(account[7]) if account and account[7] else None
            if coa is not None:
                bank_coas[account_id] = coa
        # Eine neue Rechnung mit Steuersatz je Position hat kein EINES Erlöskonto, und ihr Kopfsatz ist nur ein Platzhalter: Er wird nie aufgelöst
        # (das legte ein Konto für einen Satz an, den die Rechnung so nicht bucht) – ``_move_replaced_payments`` zieht für sie nichts um. Ebenso, wenn eine der
        # beiden Rechnungen ein Erlöskonto aus den Stammdaten trägt: Ihr Konto gilt, und der Umzug bucht nie damit neu
        mixed = has_mixed_rates(row.get('MixedTaxRates'))
        by_date = not (mixed or entry) and uses_small_business_rule(row['TaxRate'])
        revenue_by_number = None
        if by_date:
            numbers = {small_business_revenue_number(day) for day in bank_dates} - {None}
            revenue_by_number = self._revenue_by_number(row['TaxRate'], numbers, create=True)
        return {'replaced_id': replaced_id, 'tax_rate': row['TaxRate'],
                'revenue_coa': None if mixed or entry or by_date else self.resolve_revenue_coa(row['TaxRate']),
                'revenue_by_number': revenue_by_number, 'bank_coas': bank_coas, 'bank_coa_ids': self.get_bank_coa_ids()}

    def _send_key(self, conn, invoice_id, head_rate, mixed):
        """Der Stand, für den die Konten einer Forderung gelten – ``(Schlüssel, Einzelheit)`` –, gelesen in der Verbindung oder Transaktion ``conn``. Die
        Vorbereitung (``_receivable_accounts_for``) und die Transaktion von ``set_invoice_status`` lesen ihn mit EINER Funktion; weicht der Schlüssel der
        Transaktion von dem der Vorbereitung ab, hat sich der Beleg dazwischen geändert (``CHANGED_MESSAGE``).

        * Beleg mit Steuersatz je Position (``mixed``): Schlüssel ``('mixed', Satzgruppen, Momentaufnahmen)`` – die Gruppen (``_checked_mixed_groups``, Einzelheit)
          und die Momentaufnahmen der Stammdaten je Satz (``group_snapshots``, als Tupel ``((Satz, Snapshot), …)``, leer ohne);
        * Beleg mit EINEM Satz ohne Momentaufnahme (der ganze Bestand): ``_tax_rate_key`` des Satzes im Kopf, Einzelheit ``None``;
        * Beleg mit EINEM Satz mit Momentaufnahme: ``('entry', _tax_rate_key, (Satz, Snapshot))``, Einzelheit ``(Satz, Snapshot)`` (``document_entry``).

        ``MixedNotBookable``, wenn sich der Beleg nicht buchen lässt (Gruppen und Summen passen nicht zusammen, ein Satz mit Brutto unter 0, widersprüchliche
        Momentaufnahmen)."""
        if mixed:
            groups = self._checked_mixed_groups(conn, invoice_id)
            return ('mixed', tuple(groups), tuple(self.group_snapshots(conn, invoice_id).items())), groups
        entry = self._single_snapshot(conn, invoice_id, head_rate)
        if entry is None:
            return self._tax_rate_key(head_rate), None
        return ('entry', self._tax_rate_key(head_rate), entry), entry

    def _receivable_accounts_for(self, invoice_id, new):
        """``(Konten, Schlüssel des Steuersatzes)`` für einen Wechsel, der die Forderung bucht (Entwurf,
        abgeschlossen oder storniert → versendet/überfällig), sonst ``(None, None)``. Der Schlüssel
        hält fest, für welchen Steuersatz die Konten gelten (``_send_key``).

        Ein Beleg mit EINEM Satz, der die Momentaufnahme eines Steuersatzes aus den Stammdaten trägt (2.8.0), bekommt das Wartekonto genau dieses Satzes
        (``_entry_receivable_accounts``, nie über ``_tax_rate_key``); ohne Momentaufnahme gilt, was immer galt."""
        if new not in ('sent', 'overdue'):
            return None, None
        invoice = self.get_document(invoice_id, 'invoice')
        if invoice is None or check_transition(invoice[40], new, 0).kind not in ('send', 'revive'):
            return None, None
        mixed = has_mixed_rates(invoice[55] if len(invoice) > 55 else None)      # Spalte 55 = MixedTaxRates
        # Ein Beleg mit Steuersatz je Position hat kein EINES Wartekonto: Die Konten gelten für seine Satzgruppen, der Schlüssel hält sie
        # fest (``set_invoice_status`` liest sie in der Transaktion noch einmal). Lässt er sich nicht buchen, werden keine Konten
        # angelegt – die Transaktion lehnt dann mit dem Klartext ab.
        conn = self._get_connection()
        try:
            key, detail = self._send_key(conn, invoice_id, invoice[35], mixed)
        except MixedNotBookable:
            return None, None
        finally:
            conn.close()
        if mixed:
            return self._mixed_receivable_accounts(detail), key
        if detail is None:
            return self._receivable_accounts(invoice[35]), key
        return self._entry_receivable_accounts(detail[0]), key

    def _entry_revenue_blocker(self, invoice_id, new):
        """Der Klartext, warum das Versenden (``send``, ``revive``) an einem Erlöskonto der Stammdaten scheitert – sonst ``None``: Jede Satzgruppe, die die Momentaufnahme
        eines Steuersatzes aus den Stammdaten trägt (``group_snapshots``), braucht ein gültiges Erlöskonto. Hat die Momentaufnahme eines eingetragen
        (``InvoiceItems.RevenueCoaId``), muss es heute eines sein (``_income_coas``: 4000–4999 ohne Wartekonten); hat sie keines – die 19 und 7 % der
        Vorbelegung, nur per Schnittstelle mit einer ID gespeichert –, muss ``resolve_revenue_coa(…, create=False)`` eines finden; ein Satz von 0 % ohne eigenes
        Erlöskonto hat nie eines (nie 4184/4185). Sonst ``TAX_SEND_NO_REVENUE`` mit dem ersten Satz (absteigend), dem es fehlt – eine steuerfreie Gruppe heißt dort „steuerfreie
        Leistungen“ (``rate_sentence``) –: Eine Zahlung ließe sich später nicht kontieren, und das Versenden hat sie zugesichert. Ein Beleg ohne Momentaufnahme (der ganze
        Bestand) wird nicht geprüft: Er bucht ohne Erlöskonto und fragt bei der Zahlung. Läuft vor der Transaktion in eigenen Verbindungen und legt nie ein Konto an; lässt
        sich der Beleg nicht buchen (``MixedNotBookable``), ist es ``None`` – die Transaktion lehnt dann mit dem Klartext ab."""
        if new not in ('sent', 'overdue'):
            return None
        invoice = self.get_document(invoice_id, 'invoice')
        if invoice is None or check_transition(invoice[40], new, 0).kind not in ('send', 'revive'):
            return None
        conn = self._get_connection()
        try:
            try:
                snapshots = self.group_snapshots(conn, invoice_id)
            except MixedNotBookable:
                return None
            income = {row[0] for row in self._income_coas(conn.cursor())} if snapshots else set()
        finally:
            conn.close()
        for pct, snapshot in snapshots.items():
            if snapshot.revenue_coa_id is not None:
                valid = snapshot.revenue_coa_id in income
            else:
                rate = booking_rate(pct)
                valid = rate is not None and self.resolve_revenue_coa(rate, create=False) is not None
            if not valid:
                return rate_sentence(TAX_SEND_NO_REVENUE, pct, snapshot.exempt)
        return None

    def _waiting_hint(self, accounts, key, detail):
        """``NO_WAITING_HINT`` mit den Sätzen, die kein Wartekonto haben – wenn das Versenden wegen ihnen keine Forderung gebucht hat (``accounts`` ist ``None``) und der
        Beleg die Momentaufnahme eines Steuersatzes aus den Stammdaten trägt –, sonst ``None``. ``key`` und ``detail``: ``_send_key``. Ein Beleg ohne
        Momentaufnahme (der ganze Bestand) bekommt keinen Hinweis: Dort gilt die Rückfallregel wie immer, still."""
        if accounts is not None or not isinstance(key, tuple):
            return None
        if key[0] == 'mixed':
            pcts = [group.pct for group in detail if self._group_waiting_entry(group.pct) is None] if key[2] else []
        else:
            pcts = [detail[0]] if self._group_waiting_entry(detail[0]) is None else []
        labels = [group_label(pct, False) for pct in pcts]
        if not labels:
            return None
        return NO_WAITING_HINT.format(rate=labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} und {labels[-1]}")

    def _reopen_blocker(self, conn, row):
        """Klartext, warum eine versendete Rechnung nicht zurück auf Entwurf kann, weil ihre Buchungen
        nicht mit ihr verschwinden dürfen, sonst ``None``."""
        removable, blocker = self._receivable_removal(conn, row['InvoiceNumber'])
        if blocker:
            return blocker
        if conn.execute('SELECT 1 FROM Bookings WHERE DocumentNumber = ? AND Status = ?',
                        (row['InvoiceNumber'], PAYMENT_MARK)).fetchone():
            return REOPEN_PAYMENT_MESSAGE
        return None

    @staticmethod
    def _restore_archived(moved):
        if moved:
            from export.invoice_files import restore_archived
            restore_archived(moved)
