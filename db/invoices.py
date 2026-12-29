# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Database-Mixin: invoices."""
import datetime
import sqlite3
import os
import json
from collections import namedtuple
from contextlib import closing
from decimal import Decimal
from money import fmt_eur, to_minor, from_minor
from tax_groups import RateGroupsMismatch, booking_rate
from .core import fk_explained
from .euer import german_date
from .invoice_lock import (CHANGED_MESSAGE, DocumentNotFound, has_storno, invoice_row, REOPEN_ATTACHED_MESSAGE,
                           REOPEN_FOREIGN_MESSAGE, REOPEN_IMPORTED_MESSAGE)
from .invoice_versions import is_iso_date
from .payment_terms import new_invoice_payment
# Was ``db.invoice_payments`` für die Buchungen eines Belegs mit Steuersatz je Position festlegt, reicht dieses Modul weiter – ebenso die Regel der
# Kleinunternehmer-Erlöse (4185 bis 2025, 4184 ab 2026, nach dem Datum der Bankbewegung)
from . import invoice_payments as _payments
from .invoice_payments import (MIXED_ALLOCATION_UNREADABLE, MIXED_GROUP_NOT_POSITIVE, MIXED_GROUPS_MISMATCH,  # noqa: F401
                               MIXED_LINK_NOT_BOOKABLE, MIXED_NO_REVENUE_COA, MIXED_RECEIVABLE_MISMATCH, PAYABLE_STATUSES,
                               PAYMENT_MARK, STORNO_KIND, STORNO_PAYMENT_MESSAGE, ITEM_SNAPSHOT_COLUMNS, ITEM_SNAPSHOT_KEYS, MixedNotBookable,
                               SMALL_BUSINESS_REVENUE_BEFORE, SMALL_BUSINESS_REVENUE_FROM, SMALL_BUSINESS_REVENUE_NAMES,
                               SMALL_BUSINESS_REVENUE_NUMBERS, SMALL_BUSINESS_SWITCH, SKONTO_ACCOUNT_NUMBERS, has_mixed_rates, small_business_day,
                               small_business_revenue_number, uses_small_business_rule)
from .matching import FORM_TRANSFER
from .reporting import is_income_account


class InvoiceCol:
    """Positionen der Spalten in einer ``SELECT * FROM Invoices``-Zeile (Reihenfolge laut
    db/schema.py, neue Spalten stehen immer am Ende). Nur, was benannt gelesen wird; wer eine
    Zeile neu liest, nimmt diese Namen statt nackter Indizes."""
    ID = 0
    NUMBER = 1           # InvoiceNumber
    DATE = 2             # InvoiceDate
    OWN_COMPANY_ID = 3
    CUSTOMER_ID = 13
    BUYER_NAME = 14
    BUYER_COMPANY = 15
    BUYER_ROUTE_ID = 22  # Leitweg-ID
    CURRENCY = 24
    DELIVERY_DATE = 25   # Leistungsdatum, Beginn des Leistungszeitraums
    PAYMENT_TERMS = 26   # Zahlungshinweis; NULL = keiner festgelegt (db/payment_terms.py)
    DUE_DATE = 27        # PaymentDueDate
    BANK_ACCOUNT_ID = 30
    SUM_GROSS = 38
    AMOUNT_DUE = 39
    STATUS = 40
    PDF_PATH = 41        # das abgelegte PDF; gelesen wird die Datei nur über ``export.invoice_files.stored_invoice_path``
    DOCUMENT_TYPE = 45   # 'invoice' | 'quote'
    INVOICE_KIND = 50    # NULL = Rechnung, 'storno' = Stornorechnung (seit 2.2.1)
    CANCELS_INVOICE_ID = 51  # Stornorechnung: die stornierte Rechnung
    REPLACES_INVOICE_ID = 52  # Ersatzrechnung: die stornierte Rechnung, die sie ersetzt (seit 2.2.2)
    SENT_AT = 53         # erstmals versendet (UTC, CURRENT_TIMESTAMP); Import: NULL
    DOCUMENT_VERSION = 54    # Nummer der aktuellen Fassung; NULL = Fassung 1
    MIXED_TAX_RATES = 55     # NULL = ein Satz für den ganzen Beleg (Bestand), 1 = Satz je Position (seit 2.7.0); gelesen über ``has_mixed_rates``
    SERVICE_DATE_END = 56    # Ende des Leistungszeitraums; NULL = nur das Leistungsdatum (Bestand); gelesen über ``service_period``
    PAYMENT_MEANS = 57       # Zahlungsart (UNTDID 4461); NULL = Überweisung (Bestand); gelesen über ``payment_means_code``
    QUOTE_STATUS_BEFORE = 58     # Rechnung aus einem Angebot: dessen Status vor der Umwandlung; NULL = ``accepted`` (Bestand); gelesen über ``restored_quote_status``
    SELLER_WEBSITE = 59      # Webseite der eigenen Firma, Momentaufnahme wie SellerEmail; NULL = keine (Bestand, seit 2.15.0)


#: Die Standard-Erlöskonten der Sätze, für die es eines gibt – Prozentzahl → Kontonummer (SKR04): 19 % → 4400, 7 % → 4300. ``resolve_revenue_coa`` nimmt sie, wenn
#: nichts gelernt ist; jeder andere Satz (5,5 % …) und jede steuerfreie Leistung hat keines, dort muss der Eintrag der Stammdaten ein Erlöskonto nennen
#: (``tax_groups.check_tax_entry``, ``has_default_revenue``) – der Satz 0 bekommt nie ein Standardkonto (4184/4185 sind die der Kleinunternehmer und gelten nur für
#: einen Beleg ohne Steuerausweis, nach dem Datum der Bankbewegung: 4185 bis 2025, 4184 ab 2026).
DEFAULT_REVENUE_ACCOUNT_NUMBERS = {19: 4400, 7: 4300}

# Aus diesen Status wird ein Angebot in eine Rechnung umgewandelt – einmal: danach ist es „converted“.
# Ein abgelehntes Angebot wird erst wieder angenommen.
QUOTE_CONVERTIBLE_STATUSES = ('draft', 'sent', 'accepted')
# Dorthin geht ein Angebot zurück, wenn der Entwurf seiner Rechnung gelöscht wird und die Rechnung ihren früheren Status nicht kennt (Bestand, unlesbar)
QUOTE_RESTORED_STATUS = 'accepted'

#: Die Zahlungsarten einer Rechnung: Code nach UNTDID 4461 → Bezeichnung in der Maske, Reihenfolge = Auswahl. 58 SEPA-Überweisung (der Standard und der ganze Bestand: ``Invoices.PaymentMeans``
#: NULL), 10 Barzahlung, 48 Kartenzahlung, 1 nicht festgelegt. Lastschrift (59) gibt es nicht: Die XRechnung verlangt dafür Mandat, Gläubiger-ID und IBAN des Kunden.
PAYMENT_MEANS = {'58': 'Überweisung', '10': 'Bar', '48': 'Karte', '1': 'nicht festgelegt'}
PAYMENT_MEANS_DEFAULT = '58'
PAYMENT_MEANS_INVALID = 'Unbekannte Zahlungsart.'
SERVICE_PERIOD_MESSAGE = 'Das Ende des Leistungszeitraums muss ein gültiges Datum nach dem Leistungsdatum sein.'
SERVICE_PERIOD_START_MESSAGE = 'Ein Leistungszeitraum braucht das Leistungsdatum als Beginn.'

# Die Forderung, die die App zu einer Rechnung gebucht hat, folgt der Rechnung (``receivable_of``): die Sätze der Buchungsmaske und der Liste. ``{what}``: „die Forderung der Rechnung …“
# oder „die Gegenbuchung der Stornorechnung …“, ``{source}``: „die Rechnung“ oder „die Stornorechnung“
RECEIVABLE_LOCKED = 'Das ist {what}. Datum, Betrag, Steuer, Konten, Währung und Beleg-Nr. gibt {source} vor; sie lassen sich hier nicht ändern.'
RECEIVABLE_WRONG = 'Das ist {what}, sie passt aber nicht zu ihr. Richtig wären: {values}.'
RECEIVABLE_KEPT = 'Das ist {what}. Sie lässt sich nicht löschen.'
RECEIVABLE_KEPT_STORNO = 'Das ist {what}, und zu ihr gibt es eine Stornorechnung. Sie lässt sich nicht löschen.'
RECEIVABLE_KEPT_PAID = 'Das ist {what}, und zu ihr gibt es Zahlungen. Sie lässt sich erst löschen, wenn die Zahlungen an der Rechnung entfernt sind.'

# Die Forderung einer Rechnung (``receivable_of``): die Rechnung, ob sie eine Stornorechnung ist, was sie in den Sätzen heißt (``what``, ``source``), was sie bucht (``booked``: Felder wie bei
# ``insert_booking``) und was am Satz davon abweicht (``wrong``: Texte für den Nutzer, leer = er passt)
AppReceivable = namedtuple('AppReceivable', 'invoice_id storno what source booked wrong')


def _receivable_title(row):
    """So beginnt der Text der Forderung, die die App zu dieser Rechnung (Spalte → Wert) bucht."""
    return f"{'Stornorechnung' if row.get('InvoiceKind') == STORNO_KIND else 'Rechnung'} {row['InvoiceNumber']}"


class ReceivableLocked(ValueError):
    """Die Forderung einer Rechnung wird weder so geändert noch so gelöscht (``check_receivable_change``, ``delete_transaction``); ``str(exc)`` ist der Klartext für die
    Oberfläche. Geprüft in der Transaktion, vor dem ersten Schreiben: Nichts ist geändert."""


def _same_receivable_value(name, one, other):
    """Derselbe Wert eines Feldes der Forderung? Geld auf die Minor Unit genau, ein Satz als Bruch oder Prozentzahl, leer und NULL gleich. Text in einer Zahlenspalte (so etwas schreibt
    nur die SQL-Konsole) gleicht keinem Wert."""
    try:
        if name in ('amount', 'tax_amount'):
            return to_minor(one or 0) == to_minor(other or 0)
        if name == 'tax_rate':
            one, other = ((rate or 0) if (rate or 0) <= 1 else rate / 100 for rate in (one, other))
            return abs(one - other) < 1e-9
    except (TypeError, ValueError, ArithmeticError):
        return False
    if name == 'currency':
        return (one or 'EUR') == (other or 'EUR')
    return (one or None) == (other or None)


def _euro_or_raw(value):
    """Ein Geldwert der Datenbank (Minor Units) in Euro; was keine ganze Zahl ist, bleibt, wie es ist."""
    return from_minor(value) if type(value) is int else value


def payment_means_code(raw):
    """Die Zahlungsart einer Rechnung (``Invoices.PaymentMeans``) als Code von ``PAYMENT_MEANS`` – die EINE Lesestelle.

    NULL ist die Überweisung (``'58'``, der ganze Bestand). Gelesen wird streng: genau einer der Schlüssel von ``PAYMENT_MEANS`` als Text. Alles andere (leer, ``'59'``, mit Leerraum, eine Zahl,
    ein Wahrheitswert …) ist nicht lesbar: ``None`` – nichts wird still zur Überweisung."""
    if raw is None:
        return PAYMENT_MEANS_DEFAULT
    return raw if type(raw) is str and raw in PAYMENT_MEANS else None


def stored_payment_means(value):
    """Die Zahlungsart zum Schreiben in ``Invoices.PaymentMeans``: NULL, leer und ``'58'`` werden NULL (die Überweisung steht nie als Wert da), ``'10'``, ``'48'`` und ``'1'`` bleiben, alles andere
    ist ein ``ValueError`` mit ``PAYMENT_MEANS_INVALID`` (vor jedem Schreiben)."""
    if value is None or (type(value) is str and value in ('', PAYMENT_MEANS_DEFAULT)):
        return None
    if type(value) is str and value in PAYMENT_MEANS:
        return value
    raise ValueError(PAYMENT_MEANS_INVALID)


def service_period(delivery_date, service_date_end):
    """Der Leistungszeitraum einer Rechnung als ``(Beginn, Ende)`` (``datetime.date``) – die EINE Lesestelle für PDF, E-Rechnung und DATEV. Beginn ist das Leistungsdatum
    (``Invoices.DeliveryDate``), Ende ``Invoices.ServiceDateEnd``. Es gibt einen Zeitraum nur, wenn beide ISO-Daten sind und das Ende NACH dem Beginn liegt: ohne Ende, bei gleichem Tag, bei
    einem Ende vor dem Beginn und bei allem, was sich nicht als Datum lesen lässt, ist es ``None`` – die Rechnung gilt dann mit ihrem Leistungsdatum allein."""
    if not (is_iso_date(delivery_date) and is_iso_date(service_date_end)):
        return None
    start, end = datetime.date.fromisoformat(delivery_date), datetime.date.fromisoformat(service_date_end)
    return (start, end) if end > start else None


def normalize_service_end(start, end):
    """Das Ende des Leistungszeitraums zum Speichern und Berichtigen (``start``: das Leistungsdatum): ohne Ende (``None``, leer) ``None``; ein Ende, das kein ISO-Datum ist, ein Beginn, der keines ist,
    oder ein Ende vor dem Beginn ist ein ``ValueError`` mit Klartext (``SERVICE_PERIOD_MESSAGE``, ``SERVICE_PERIOD_START_MESSAGE``); ein Ende am Beginn ist kein Zeitraum (``None``), sonst das Ende."""
    if end is None or end == '':
        return None
    if not is_iso_date(end):
        raise ValueError(SERVICE_PERIOD_MESSAGE)
    if not is_iso_date(start):
        raise ValueError(SERVICE_PERIOD_START_MESSAGE)
    if end < start:
        raise ValueError(SERVICE_PERIOD_MESSAGE)
    return None if end == start else end


def restored_quote_status(raw):
    """Der Status, auf den ein Angebot zurückgeht, wenn der Entwurf seiner Rechnung gelöscht wird (``Invoices.QuoteStatusBefore`` der Rechnung): ``raw``, wenn es genau einer von
    ``QUOTE_CONVERTIBLE_STATUSES`` ist, sonst ``QUOTE_RESTORED_STATUS`` (Bestand aus 2.9.x: NULL; auch alles Unlesbare)."""
    return raw if isinstance(raw, str) and raw in QUOTE_CONVERTIBLE_STATUSES else QUOTE_RESTORED_STATUS


class QuoteNotConvertible(ValueError):
    """Das Angebot lässt sich nicht (noch einmal) in eine Rechnung umwandeln; ``str(exc)`` ist ein
    Klartext für die Oberfläche."""


class QuoteStatusLocked(ValueError):
    """Das Angebot bleibt „umgewandelt“, solange es eine Rechnung daraus gibt (sonst ließe es sich ein
    zweites Mal umwandeln); ``str(exc)`` ist ein Klartext für die Oberfläche."""


QUOTE_STAYS_CONVERTED_MESSAGE = ('Aus diesem Angebot wurde schon eine Rechnung erstellt – es bleibt '
                                 '„Umgewandelt“, solange es diese Rechnung gibt.')
# Bedingung eines UPDATE auf ein Angebot, das den Status „umgewandelt“ verlassen oder behalten soll; ein
# Parameter: der neue Status. Mit der Anweisung zusammen geprüft, nicht davor – zwei Anfragen laufen nacheinander
QUOTE_STAYS_CONVERTED_SQL = ("(Invoices.Status IS NOT 'converted' OR ? = 'converted' "
                             "OR NOT EXISTS (SELECT 1 FROM Invoices o WHERE o.SourceQuoteId = Invoices.ID))")
QUOTE_NOT_CONVERTED_MESSAGE = '„Umgewandelt“ wird ein Angebot nur durch „In Rechnung umwandeln“.'
# Die Gegenrichtung, ebenso mit dem neuen Status als Parameter: „umgewandelt“ wird ein Angebot nicht von Hand, sondern nur, wenn es eine Rechnung daraus gibt
QUOTE_BECOMES_CONVERTED_SQL = ("(? <> 'converted' OR Invoices.Status = 'converted' "
                               "OR EXISTS (SELECT 1 FROM Invoices o WHERE o.SourceQuoteId = Invoices.ID))")


class InvoiceNotDeletable(ValueError):
    """Die Rechnung lässt sich nicht löschen (nur ein Entwurf ohne Zahlung und Forderung);
    ``str(exc)`` ist ein Klartext für die Oberfläche."""


def document_type(row):
    """Belegtyp einer Invoices-Zeile: ``'invoice'`` oder ``'quote'``.

    Fehlt die Spalte oder ist sie NULL (Altbestand), gilt die Zeile als Rechnung – wie in
    ``fetch_invoices``. Rechnungen und Angebote teilen sich die Tabelle; jede Route, die einen
    Beleg anhand einer ID liest oder verändert, prüft den Typ über diese Funktion bzw.
    ``Database.get_document``."""
    if row is not None and len(row) > InvoiceCol.DOCUMENT_TYPE:
        return row[InvoiceCol.DOCUMENT_TYPE] or 'invoice'
    return 'invoice'


def is_storno_row(row):
    """Ist die Invoices-Zeile (Tupel aus ``SELECT *``) eine Stornorechnung (``InvoiceKind = 'storno'``)?"""
    return row is not None and len(row) > InvoiceCol.INVOICE_KIND and row[InvoiceCol.INVOICE_KIND] == STORNO_KIND


def is_credit_note_row(row):
    """Ist die Invoices-Zeile eine Gutschrift: eine Rechnung mit negativem Brutto, die keine Stornorechnung ist? Ihr lässt sich eine Auszahlung zuordnen
    (``Database.assign_payout``), nie eine Zahlung."""
    return row is not None and not is_storno_row(row) and (row[InvoiceCol.SUM_GROSS] or 0) < 0


class InvoicesMixin:
    def fetch_invoices(self, status=None, doc_type='invoice'):
        """Fetch documents, optionally filtered by status.

        doc_type filtert auf DocumentType ('invoice' Default). Angebote ('quote')
        werden so aus Rechnungsliste UND -Statistik herausgehalten. Altbestand ohne
        DocumentType (NULL) zählt als 'invoice'.
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        if doc_type == 'invoice':
            type_clause = "(DocumentType = 'invoice' OR DocumentType IS NULL)"
        else:
            type_clause = "DocumentType = ?"
        params = [] if doc_type == 'invoice' else [doc_type]
        if status:
            params.append(status)
            cursor.execute(
                f'SELECT * FROM Invoices WHERE {type_clause} AND Status = ? '
                'ORDER BY InvoiceDate DESC, InvoiceNumber DESC', params)
        else:
            cursor.execute(
                f'SELECT * FROM Invoices WHERE {type_clause} '
                'ORDER BY InvoiceDate DESC, InvoiceNumber DESC', params)
        rows = cursor.fetchall()
        conn.close()
        # SumNet(36), TaxAmount(37), SumGross(38), AmountDue(39) -> Euro-Decimal
        return [self._euro_row(r, 36, 37, 38, 39) for r in rows]
    def fetch_quotes(self, status=None):
        """Angebote (DocumentType='quote') laden – spiegelbildlich zu fetch_invoices."""
        return self.fetch_invoices(status=status, doc_type='quote')
    def get_invoice_by_id(self, invoice_id):
        """Get a single invoice by ID"""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM Invoices WHERE ID = ?', (invoice_id,))
        row = cursor.fetchone()
        conn.close()
        return self._euro_row(row, 36, 37, 38, 39)  # SumNet/TaxAmount/SumGross/AmountDue
    def get_document(self, doc_id, doc_type):
        """Rechnung oder Angebot (``doc_type``: ``'invoice'`` | ``'quote'``) nach ID.

        ``None``, wenn es die ID nicht gibt oder der Beleg von anderem Typ ist: Die
        Rechnungs- und die Angebotsrouten holen ihren Beleg hierüber, damit keine Route
        den Beleg der anderen Art liest oder verändert."""
        row = self.get_invoice_by_id(doc_id)
        return row if row is not None and document_type(row) == doc_type else None
    def last_document_shows_tax(self):
        """Weist die jüngste gewöhnliche Rechnung die Umsatzsteuer aus?

        Der Stand des Häkchens „Umsatzsteuer ausweisen“ für einen NEUEN Beleg ohne Quelle (Rechnung wie Angebot): Wer
        zuletzt ohne Steuer abgerechnet hat (``TaxRate`` = Platzhalter −1, § 19 UStG), tut es auch beim nächsten.
        Gewöhnlich heißt: eine Rechnung (kein Angebot), keine Stornorechnung und keine Ersatzrechnung – Belege, die
        ihren Satz von einer anderen Rechnung erben, sagen nichts über die nächste. Ohne eine solche Rechnung, ohne Satz
        und bei allem, was kein negativer Satz ist, gilt: ja. Rein lesend."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT TaxRate FROM Invoices WHERE (DocumentType = 'invoice' OR DocumentType IS NULL) "
            "AND InvoiceKind IS NOT ? AND ReplacesInvoiceId IS NULL ORDER BY ID DESC LIMIT 1", (STORNO_KIND,))
        row = cursor.fetchone()
        conn.close()
        rate = row[0] if row else None
        return not (isinstance(rate, (int, float)) and rate < 0)
    def get_invoice_items(self, invoice_id):
        """Get all items for an invoice"""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM InvoiceItems WHERE InvoiceId = ? ORDER BY Position', (invoice_id,))
        rows = cursor.fetchall()
        conn.close()
        # PricePerUnit(7), TotalNet(8) -> Euro-Decimal
        return [self._euro_row(r, 7, 8) for r in rows]
    def insert_invoice(self, invoice_data, tx=None):
        """Insert a new invoice with all fields

        Args:
            invoice_data: Dictionary with all invoice fields. ``mixed_tax_rates`` (Standard ``None``) ist das Kennzeichen
                „Steuersatz je Position“: geschrieben wird nur ``None`` (ein Satz für den ganzen Beleg) oder ``1``, alles
                andere ist ein ``ValueError`` (vor jedem Schreiben). ``payment_means`` (Standard ``None`` = Überweisung) geht durch
                ``stored_payment_means`` (``ValueError`` bei einem unbekannten Code, vor jedem Schreiben); ``quote_status_before`` (der Status des
                Angebots vor der Umwandlung) ist ``None`` oder einer von ``QUOTE_CONVERTIBLE_STATUSES``, sonst ``ValueError``;
                ``service_date_end`` schreibt die Methode, wie sie kommt (geprüft hat es ``normalize_service_end``).
            tx: optionale :class:`db.core.Transaction` – dann wird darin
                geschrieben und erst mit ihr committet

        Returns:
            invoice_id: The ID of the newly created invoice
        """
        mixed = invoice_data.get('mixed_tax_rates')
        if mixed is not None and not has_mixed_rates(mixed):
            raise ValueError('mixed_tax_rates darf nur None oder 1 sein')
        payment_means = stored_payment_means(invoice_data.get('payment_means'))
        quote_status_before = invoice_data.get('quote_status_before')
        if quote_status_before is not None and not (isinstance(quote_status_before, str) and quote_status_before in QUOTE_CONVERTIBLE_STATUSES):
            raise ValueError('quote_status_before darf nur None oder der Status eines umwandelbaren Angebots sein')
        conn = tx.conn if tx else self._get_connection()
        cursor = conn.cursor()
        
        sql_template = '''
            INSERT INTO Invoices (
                InvoiceNumber, InvoiceDate,
                OwnCompanyId, SellerName, SellerCompany, SellerStreet, SellerPostalCode, SellerCity, SellerCountry, SellerVATID, SellerEmail, SellerPhone,
                CustomerId, BuyerName, BuyerCompany, BuyerStreet, BuyerPostalCode, BuyerCity, BuyerCountry, BuyerVATID, BuyerReference, BuyerRouteID,
                OrderNumber, Currency, DeliveryDate,
                PaymentTerms, PaymentDueDate, SkontoDays, SkontoPercent,
                BankAccountId, BankName, BankIBAN, BankBIC,
                TaxCategory, TaxRate, SumNet, TaxAmount, SumGross, AmountDue,
                Status, PDFPath, XMLPath,
                DocumentType, ValidUntil, IntroText, ClosingText, SourceQuoteId, MixedTaxRates,
                ServiceDateEnd, PaymentMeans, QuoteStatusBefore, SellerWebsite
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
        '''

        params = (
            invoice_data.get('invoice_number'),
            invoice_data.get('invoice_date'),
            invoice_data.get('own_company_id'),
            invoice_data.get('seller_name'),
            invoice_data.get('seller_company'),
            invoice_data.get('seller_street'),
            invoice_data.get('seller_postal_code'),
            invoice_data.get('seller_city'),
            invoice_data.get('seller_country', 'DE'),
            invoice_data.get('seller_vat_id'),
            invoice_data.get('seller_email'),
            invoice_data.get('seller_phone'),
            invoice_data.get('customer_id'),
            invoice_data.get('buyer_name'),
            invoice_data.get('buyer_company'),
            invoice_data.get('buyer_street'),
            invoice_data.get('buyer_postal_code'),
            invoice_data.get('buyer_city'),
            invoice_data.get('buyer_country', 'DE'),
            invoice_data.get('buyer_vat_id'),
            invoice_data.get('buyer_reference'),
            invoice_data.get('buyer_route_id'),
            invoice_data.get('order_number'),
            invoice_data.get('currency', 'EUR'),
            invoice_data.get('delivery_date'),
            invoice_data.get('payment_terms'),
            invoice_data.get('payment_due_date'),
            invoice_data.get('skonto_days'),
            invoice_data.get('skonto_percent'),
            invoice_data.get('bank_account_id'),
            invoice_data.get('bank_name'),
            invoice_data.get('bank_iban'),
            invoice_data.get('bank_bic'),
            invoice_data.get('tax_category', 'S'),
            invoice_data.get('tax_rate'),
            to_minor(invoice_data.get('sum_net') or 0),
            to_minor(invoice_data.get('tax_amount') or 0),
            to_minor(invoice_data.get('sum_gross') or 0),
            to_minor(invoice_data.get('amount_due') or 0),
            invoice_data.get('status', 'finalized'),
            invoice_data.get('pdf_path'),
            invoice_data.get('xml_path'),
            invoice_data.get('document_type', 'invoice'),
            invoice_data.get('valid_until'),
            invoice_data.get('intro_text'),
            invoice_data.get('closing_text'),
            invoice_data.get('source_quote_id'),
            mixed,
            invoice_data.get('service_date_end'),
            payment_means,
            quote_status_before,
            invoice_data.get('seller_website') or None,      # leer = keine Webseite (NULL)
        )
        
        refs = {'OwnCompanyId': invoice_data.get('own_company_id'),
                'CustomerId': invoice_data.get('customer_id'),
                'BankAccountId': invoice_data.get('bank_account_id'),
                'SourceQuoteId': invoice_data.get('source_quote_id')}
        try:
            with fk_explained(conn, 'Invoices', refs):
                cursor.execute(sql_template, params)
            invoice_id = cursor.lastrowid
            if tx:
                tx.log.append((sql_template, params, "Insert invoice"))
            else:
                conn.commit()
                self._log_sql(sql_template, params, "Insert invoice")
            return invoice_id
        except Exception as e:
            print(f"Error inserting invoice: {e}")
            print(f"Params: {params}")
            if not tx:
                conn.rollback()
            raise
        finally:
            if not tx:
                conn.close()
    def insert_invoice_item(self, item_data, tx=None):
        """Insert an invoice item

        Args:
            item_data: Dictionary with item fields. Die Momentaufnahme eines Steuersatzes aus den Stammdaten
                (``ITEM_SNAPSHOT_KEYS``: ``tax_category``, ``tax_rate_bp``, ``tax_exempt_reason``, ``revenue_coa_id``) schreibt
                diese Methode, wie sie kommt; fehlt ein Schlüssel, bleibt der Wert NULL (``tax_category``: ``'S'``) – keine
                Momentaufnahme, der Satz steht allein in ``tax_rate``. Geprüft wird hier nichts (das tut, wer sie setzt).
            tx: optionale :class:`db.core.Transaction` (siehe insert_invoice)
        """
        conn = tx.conn if tx else self._get_connection()
        cursor = conn.cursor()
        
        sql_template = '''
            INSERT INTO InvoiceItems (
                InvoiceId, Position, ArticleId, Description, Quantity, Unit, PricePerUnit, TotalNet, TaxCategory, TaxRate,
                TaxRateBp, TaxExemptReason, RevenueCoaId
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        '''
        
        params = (
            item_data.get('invoice_id'),
            item_data.get('position'),
            item_data.get('article_id'),
            item_data.get('description'),
            item_data.get('quantity'),
            item_data.get('unit', 'C62'),
            to_minor(item_data.get('price_per_unit') or 0),
            to_minor(item_data.get('total_net') or 0),
            item_data.get('tax_category', 'S'),
            item_data.get('tax_rate'),
            item_data.get('tax_rate_bp'),
            item_data.get('tax_exempt_reason'),
            item_data.get('revenue_coa_id')
        )
        
        refs = {'InvoiceId': item_data.get('invoice_id'),
                'ArticleId': item_data.get('article_id')}
        try:
            with fk_explained(conn, 'InvoiceItems', refs):
                cursor.execute(sql_template, params)
            if tx:
                tx.log.append((sql_template, params, "Insert invoice item"))
            else:
                conn.commit()
                self._log_sql(sql_template, params, "Insert invoice item")
        except Exception as e:
            print(f"Error inserting invoice item: {e}")
            if not tx:
                conn.rollback()
            raise
        finally:
            if not tx:
                conn.close()
    def update_invoice_status(self, invoice_id, status):
        """Update invoice status. Der ungeprüfte Baustein für Seed und Tests (der Weg der Oberfläche ist
        ``set_invoice_status``): Wer auf „versendet“ setzt, bekommt wie dort den Versandzeitpunkt, falls
        die Rechnung noch keinen hat; ein Protokoll schreibt dieser Weg nicht."""
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute('UPDATE Invoices SET Status = ?, UpdatedAt = CURRENT_TIMESTAMP, '
                           "SentAt = CASE WHEN ? = 'sent' THEN COALESCE(SentAt, CURRENT_TIMESTAMP) ELSE SentAt END "
                           'WHERE ID = ?', (status, status, invoice_id))
            conn.commit()
        except Exception as e:
            print(f"Error updating invoice status: {e}")
            conn.rollback()
            raise
        finally:
            conn.close()
    def set_quote_status(self, quote_id, status):
        """Den Status eines Angebots setzen – der Weg der Angebotsroute. Ein Angebot, aus dem eine Rechnung
        entstanden ist, bleibt „umgewandelt“, und ohne eine Rechnung wird es das nicht (:class:`QuoteStatusLocked`);
        ``DocumentNotFound``, wenn es das Angebot nicht gibt (oder die ID eine Rechnung ist). ``update_invoice_status``
        bleibt der ungeprüfte Baustein für Seed und Tests."""
        conn = self._get_connection()
        try:
            cursor = conn.execute(
                "UPDATE Invoices SET Status = ?, UpdatedAt = CURRENT_TIMESTAMP "
                f"WHERE ID = ? AND DocumentType = 'quote' AND {QUOTE_STAYS_CONVERTED_SQL} AND {QUOTE_BECOMES_CONVERTED_SQL}",
                (status, quote_id, status, status))
            if cursor.rowcount == 0:
                exists = conn.execute("SELECT 1 FROM Invoices WHERE ID = ? AND DocumentType = 'quote'",
                                      (quote_id,)).fetchone()
                conn.rollback()
                if exists:
                    raise QuoteStatusLocked(QUOTE_NOT_CONVERTED_MESSAGE if status == 'converted' else QUOTE_STAYS_CONVERTED_MESSAGE)
                raise DocumentNotFound('Angebot nicht gefunden.')
            conn.commit()
        finally:
            conn.close()
    def delete_draft_invoice(self, invoice_id):
        """Einen Entwurf löschen – samt Positionen (CASCADE), in EINER Transaktion.

        Nur eine Rechnung im Status ``draft``, ohne zugeordnete Zahlung und ohne Forderungsbuchung
        (:class:`InvoiceNotDeletable` sonst, :class:`DocumentNotFound` ohne Rechnung). Ein
        abgeschlossener Entwurf wird erst auf „Entwurf“ zurückgesetzt: Eine schon heruntergeladene
        PDF soll nicht spurlos verschwinden können. Die Rechnungsnummer geht an den Nummernkreis
        zurück (``release_invoice_number``) – außer die Rechnung war schon einmal versendet
        (``was_sent_before``): Dann bleibt die Lücke. Stammt der Entwurf aus einem
        Angebot und gibt es keine weitere Rechnung dazu, geht das Angebot auf den Status vor der Umwandlung zurück
        (``Invoices.QuoteStatusBefore`` des Entwurfs, gelesen über ``restored_quote_status``; Bestand und Unlesbares:
        ``accepted``) und ist wieder umwandelbar.

        Die abgelegten Dokumente des Entwurfs räumt der Aufrufer nach dem Commit weg; was in
        „Fassungen“ liegt, nie."""
        with self.transaction() as tx:
            conn = tx.conn
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT InvoiceNumber, Status, DocumentType, SourceQuoteId, QuoteStatusBefore '
                               'FROM Invoices WHERE ID = ?', (invoice_id,)).fetchone()
            if row is None or (row[2] or 'invoice') != 'invoice':
                raise DocumentNotFound('Rechnung nicht gefunden.')
            number, status, _, quote_id, quote_status_before = row
            status = status or 'draft'
            if status != 'draft':
                raise InvoiceNotDeletable(
                    'Eine abgeschlossene Rechnung lässt sich nicht löschen – erst auf „Entwurf“ '
                    'zurücksetzen.' if status == 'finalized' else
                    'Nur ein Entwurf lässt sich löschen.')
            if conn.execute('SELECT 1 FROM InvoicePayments WHERE InvoiceID = ?',
                            (invoice_id,)).fetchone():
                raise InvoiceNotDeletable('Zu dieser Rechnung sind Zahlungen zugeordnet.')
            if self._receivable_rows(conn, number):
                raise InvoiceNotDeletable('Zu dieser Rechnung gibt es eine Forderungsbuchung.')
            # War die Rechnung schon einmal versendet, kann der Kunde ein Dokument mit dieser Nummer haben:
            # Sie wird nie wieder vergeben, die Lücke bleibt. Das weiß nach dem Löschen nur noch das Protokoll
            if self.was_sent_before(invoice_id, conn):
                self._keep_sent_number(conn, invoice_id, number)
            else:
                self.release_invoice_number(conn, number)
            conn.execute("DELETE FROM Invoices WHERE ID = ? AND COALESCE(Status, 'draft') = 'draft'",
                         (invoice_id,))
            if quote_id is not None:
                conn.execute(
                    "UPDATE Invoices SET Status = ?, UpdatedAt = CURRENT_TIMESTAMP "
                    "WHERE ID = ? AND DocumentType = 'quote' AND Status = 'converted' "
                    "AND NOT EXISTS (SELECT 1 FROM Invoices o WHERE o.SourceQuoteId = ?)",
                    (restored_quote_status(quote_status_before), quote_id, quote_id))
    def delete_quote(self, quote_id):
        """Ein Angebot löschen (inkl. Positionen via CASCADE).

        Löst vorher die Rück-Verknüpfung: falls aus dem Angebot bereits eine
        Rechnung erzeugt wurde, wird deren SourceQuoteId auf NULL gesetzt (sonst
        blockiert der Fremdschlüssel). Die erzeugte Rechnung selbst bleibt erhalten.
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute('UPDATE Invoices SET SourceQuoteId = NULL WHERE SourceQuoteId = ?',
                           (quote_id,))
            cursor.execute("DELETE FROM Invoices WHERE ID = ? AND DocumentType = 'quote'",
                           (quote_id,))
            conn.commit()
        except Exception as e:
            print(f"Error deleting quote {quote_id}: {e}")
            conn.rollback()
            raise
        finally:
            conn.close()
    def convert_quote_to_invoice(self, quote_id, *, today=None):
        """Ein Angebot in eine neue Rechnung kopieren – einmal je Angebot, in EINER Transaktion.

        Kopiert Kopf, Texte und Positionen in eine neue Rechnung (DocumentType 'invoice', Status
        'draft', SourceQuoteId=quote_id). Was ein Angebot nicht hat, bekommt sie wie eine neue Rechnung der Maske:
        Fälligkeit und Zahlungshinweis zum üblichen Zahlungsziel, das einzige Bankkonto mit IBAN (bei keinem oder
        mehreren keines, ``db.payment_terms``) und die Leitweg-ID des Kunden – die Maske zeigt so nichts, was nicht
        gespeichert ist. Trägt das Angebot einen geplanten Leistungsbeginn (``DeliveryDate``), gehen er und das
        Ende des Zeitraums (``ServiceDateEnd``) mit; sonst ist das Leistungsdatum das Rechnungsdatum, ohne Ende.
        Die Nummer kommt aus dem Nummernkreis (``allocate_invoice_number``), das Angebot
        bekommt den Status 'converted'. Umgewandelt wird nur aus ``QUOTE_CONVERTIBLE_STATUSES``: Der
        Statuswechsel des Angebots ist ein ``UPDATE … WHERE Status IN (…)`` – zwei gleichzeitige
        Anfragen legen nie zwei Rechnungen an.

        ``today`` (``datetime.date``): der Tag, der als Rechnungsdatum, für den Nummernkreis und – ohne geplanten
        Beginn im Angebot – als Leistungsdatum gilt; ohne Angabe der heutige Tag des Servers. Nur die Demodaten
        geben ihn an.

        Returns:
            new_invoice_id oder None (falls Angebot fehlt / kein Angebot ist).
        Raises:
            QuoteNotConvertible: das Angebot ist schon umgewandelt oder abgelehnt.
        """
        import datetime
        today = (today or datetime.date.today()).isoformat()
        with self.transaction() as tx:
            conn = tx.conn
            conn.execute('BEGIN IMMEDIATE')
            quote = self._euro_row(
                conn.execute('SELECT * FROM Invoices WHERE ID = ?', (quote_id,)).fetchone(),
                36, 37, 38, 39)
            # Nur echte Angebote umwandeln
            if quote is None or document_type(quote) != 'quote':
                return None
            marks = ','.join('?' * len(QUOTE_CONVERTIBLE_STATUSES))
            if conn.execute(
                    "UPDATE Invoices SET Status = 'converted', UpdatedAt = CURRENT_TIMESTAMP "
                    f"WHERE ID = ? AND DocumentType = 'quote' AND COALESCE(Status, 'draft') IN ({marks})",
                    (quote_id, *QUOTE_CONVERTIBLE_STATUSES)).rowcount != 1:
                raise QuoteNotConvertible(
                    'Dieses Angebot wurde bereits in eine Rechnung umgewandelt.'
                    if quote[InvoiceCol.STATUS] == 'converted' else
                    'Ein abgelehntes Angebot lässt sich nicht in eine Rechnung umwandeln – erst auf '
                    '„Angenommen“ setzen.')
            sum_gross = quote[38] or 0
            # Trägt das Angebot einen geplanten Beginn (ein ISO-Datum), übernimmt die Rechnung ihn als Leistungsdatum, dazu das Ende des Zeitraums (``service_period``: nur ein Ende nach
            # dem Beginn; ein Ende ohne gültigen Beginn bleibt liegen); sonst gilt das Rechnungsdatum und es gibt kein Ende
            planned_start = quote[25] if is_iso_date(quote[25]) else None
            planned = service_period(planned_start, quote[InvoiceCol.SERVICE_DATE_END])
            customer = conn.execute(f'{self._CONTACTS_QUERY} WHERE c.ID = ?', (quote[13],)).fetchone()
            route_id = quote[22] or (customer[14] if customer else None) or None
            invoice_data = {
                'invoice_number': self.allocate_invoice_number(conn, today),
                'invoice_date': today,
                'own_company_id': quote[3],
                'seller_name': quote[4], 'seller_company': quote[5],
                'seller_street': quote[6], 'seller_postal_code': quote[7],
                'seller_city': quote[8], 'seller_country': quote[9] or 'DE',
                'seller_vat_id': quote[10], 'seller_email': quote[11], 'seller_phone': quote[12],
                'seller_website': quote[InvoiceCol.SELLER_WEBSITE],
                'customer_id': quote[13],
                'buyer_name': quote[14], 'buyer_company': quote[15],
                'buyer_street': quote[16], 'buyer_postal_code': quote[17],
                'buyer_city': quote[18], 'buyer_country': quote[19] or 'DE',
                'buyer_vat_id': quote[20], 'buyer_reference': route_id, 'buyer_route_id': route_id,
                'order_number': quote[23], 'currency': quote[24] or 'EUR',
                'delivery_date': planned_start or today,  # Pflicht: der geplante Beginn des Angebots, sonst das Rechnungsdatum
                'service_date_end': planned[1].isoformat() if planned else None,
                **new_invoice_payment(conn.execute('SELECT * FROM Accounts').fetchall(), today),
                'skonto_days': None, 'skonto_percent': None,
                'tax_category': quote[34] or 'S', 'tax_rate': quote[35],
                'sum_net': quote[36] or 0, 'tax_amount': quote[37] or 0,
                'sum_gross': sum_gross, 'amount_due': sum_gross,
                'status': 'draft', 'pdf_path': None, 'xml_path': None,
                'document_type': 'invoice',
                'valid_until': None,
                'intro_text': quote[47] if len(quote) > 47 else None,
                'closing_text': quote[48] if len(quote) > 48 else None,
                'source_quote_id': quote_id,
                # die Positionen kommen mit ihren Sätzen (unten): Das Kennzeichen „Steuersatz je Position“ geht mit
                'mixed_tax_rates': 1 if has_mixed_rates(quote[InvoiceCol.MIXED_TAX_RATES]) else None,
                # der Status des Angebots vor dieser Umwandlung (oben gelesen, vor dem UPDATE; das UPDATE hat bestätigt, dass er einer von
                # ``QUOTE_CONVERTIBLE_STATUSES`` ist): Löscht jemand den Entwurf, geht das Angebot dorthin zurück
                'quote_status_before': quote[InvoiceCol.STATUS] or 'draft',
            }
            new_invoice_id = self.insert_invoice(invoice_data, tx=tx)

            # Positionen kopieren (Euro-Decimals werden in insert_invoice_item zu Minor); die Momentaufnahme eines Steuersatzes
            # (ITEM_SNAPSHOT_COLUMNS: Index 9 und 11 bis 13) geht unverändert mit
            for row in conn.execute('SELECT * FROM InvoiceItems WHERE InvoiceId = ? ORDER BY Position',
                                    (quote_id,)).fetchall():
                it = self._euro_row(row, 7, 8)
                self.insert_invoice_item({
                    'invoice_id': new_invoice_id,
                    'position': it[2], 'article_id': it[3],
                    'description': it[4], 'quantity': it[5], 'unit': 'C62' if it[6] is None else it[6],
                    'price_per_unit': it[7] or 0, 'total_net': it[8] or 0,
                    'tax_category': it[9] or 'S', 'tax_rate': it[10],
                    'tax_rate_bp': it[11], 'tax_exempt_reason': it[12], 'revenue_coa_id': it[13],
                }, tx=tx)
        return new_invoice_id
    def link_invoice_to_transaction(self, invoice_id, transaction_id, amount_paid):
        """Link an invoice to a payment booking via InvoicePayments and recalculate AmountDue.

        Der WISO-Import ordnet über denselben Baustein (``_link_payment``) mit Vorzeichen zu (Storno,
        Gutschrift) und legt keine Buchungssätze an – WISO liefert sie mit. Deshalb keine Prüfung von
        Status, Vorzeichen oder Buchungsart; die Oberfläche ordnet über ``assign_invoice_payment`` zu. Die
        Dublettenprüfung läuft in derselben Transaktion wie das Einfügen. Einer Stornorechnung
        (``cancel_invoice``) lässt sich nie eine Zahlung zuordnen (``ValueError``), ebenso wenig einem Beleg mit
        Steuersatz je Position (``MIXED_LINK_NOT_BOOKABLE``): Dieser Weg schreibt eine Zuordnung ohne Buchungssätze, und eine spätere Zahlung,
        Erstattung oder Prüfung könnte deren Anteil je Satz nicht kennen (``_mixed_booked`` lehnt eine solche Zuordnung ab) – jede weitere
        Buchung an der Rechnung wäre gesperrt. Seine Aufrufer legen nur Belege ohne das Kennzeichen an (der WISO-Import). Das ist der einzige
        Weg, der so einen Beleg ablehnt; die anderen buchen je Satz (``assign_invoice_payment``, ``assign_storno_refund``, ``cancel_invoice``)
        oder lassen ihn aus (Umzug der Zahlungen, Neuaufbau der Zuordnung)."""
        conn = self._get_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            self._link_payment(conn, invoice_id, transaction_id, to_minor(amount_paid))
            conn.commit()
            print(f"Invoice {invoice_id} linked to booking {transaction_id}")

        except Exception as e:
            print(f"Error linking invoice to transaction: {e}")
            conn.rollback()
            raise
        finally:
            conn.close()

    def _link_payment(self, conn, invoice_id, booking_id, minor):
        """Der Baustein von ``link_invoice_to_transaction`` in der Transaktion von ``conn``, ohne zu committen: prüfen, die Zuordnung über ``minor``
        (Minor Units, mit Vorzeichen) schreiben, den offenen Betrag und den Status der Rechnung neu rechnen. Eine Ablehnung ist ein ``ValueError``."""
        invoice = conn.execute('SELECT InvoiceKind, MixedTaxRates FROM Invoices WHERE ID = ?', (invoice_id,)).fetchone()
        if not invoice:
            raise ValueError(f"Invoice {invoice_id} not found")
        if invoice[0] == STORNO_KIND:
            raise ValueError(STORNO_PAYMENT_MESSAGE)
        if has_mixed_rates(invoice[1]):
            raise ValueError(MIXED_LINK_NOT_BOOKABLE)

        # Get payment date from booking
        booking = conn.execute('SELECT DateBooking FROM Bookings WHERE ID = ?', (booking_id,)).fetchone()
        payment_date = booking[0] if booking else None

        # Prevent duplicate links for the same booking
        if conn.execute('SELECT ID FROM InvoicePayments WHERE InvoiceID = ? AND BookingID = ?',
                        (invoice_id, booking_id)).fetchone():
            raise ValueError(f"Booking {booking_id} is already linked to invoice {invoice_id}")

        try:
            conn.execute('''
                INSERT INTO InvoicePayments (InvoiceID, BookingID, Amount, PaymentDate)
                VALUES (?, ?, ?, ?)
            ''', (invoice_id, booking_id, minor, payment_date))
        except sqlite3.IntegrityError:
            # der eindeutige Index auf (Rechnung, Bewegung): ein gleichzeitiger zweiter Aufruf
            raise ValueError(f"Booking {booking_id} is already linked to invoice {invoice_id}")

        self._recalc_invoice(conn, invoice_id)

    def get_invoice_payments(self, invoice_id):
        """Return all payment entries for a given invoice.

        Returns list of tuples:
          (ID, InvoiceID, BookingID, Amount, PaymentDate, Notes, BookingReference)
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT ip.ID, ip.InvoiceID, ip.BookingID, ip.Amount, ip.PaymentDate, ip.Notes,
                   COALESCE(b.DocumentNumber, b.Text, '') AS BookingRef
            FROM InvoicePayments ip
            LEFT JOIN Bookings b ON b.ID = ip.BookingID
            WHERE ip.InvoiceID = ?
            ORDER BY ip.PaymentDate, ip.ID
        ''', (invoice_id,))
        rows = cursor.fetchall()
        conn.close()
        return [self._euro_row(r, 3) for r in rows]  # Amount (Index 3) -> Euro-Decimal
    def get_invoice_skonto(self, invoice_id):
        """Das Skonto, das die Zuordnungen einer Rechnung ausbuchen: ``{ID der Zuordnung: Betrag (Euro, Decimal)}`` – nur Zuordnungen mit einem Skonto über 0 (NULL und 0 heißen
        „keines“; ein Wert, der keine ganze Zahl ist, per SQL-Konsole geschrieben, zählt nicht). Eine eigene Lesestelle neben ``get_invoice_payments``, dessen Tupel (eine Zeile je
        Zuordnung) sich nicht verbreitert: Es wird an vielen Stellen entpackt. Rein lesend."""
        conn = self._get_connection()
        try:
            rows = conn.execute("SELECT ID, SkontoAmount FROM InvoicePayments WHERE InvoiceID = ? "
                                "AND typeof(SkontoAmount) = 'integer' AND SkontoAmount > 0 ORDER BY ID", (invoice_id,)).fetchall()
        finally:
            conn.close()
        return {payment_id: from_minor(minor) for payment_id, minor in rows}

    def get_skonto_by_invoice(self):
        """Das ausgebuchte Skonto je Rechnung für die ganze Liste: ``{ID der Rechnung: Betrag (Euro, Decimal)}`` – EINE Abfrage, gezählt wie in ``get_invoice_skonto``."""
        conn = self._get_connection()
        try:
            rows = conn.execute(f'SELECT InvoiceID, SkontoAmount FROM InvoicePayments WHERE {_payments.valid_skonto_sql()}').fetchall()
        finally:
            conn.close()
        total = {}
        for invoice_id, minor in rows:              # nicht mit SUM: Riesige Werte aus der SQL-Konsole ließen sie überlaufen, und die ganze Liste fiele aus
            total[invoice_id] = total.get(invoice_id, 0) + minor
        return {invoice_id: from_minor(minor) for invoice_id, minor in total.items()}

    def delete_invoice_payment(self, payment_id):
        """Eine Zuordnung samt ihren Buchungssätzen entfernen und die Rechnung neu rechnen –
        siehe ``unassign_invoice_payment``."""
        self.unassign_invoice_payment(payment_id)
    def update_invoice_pdf_path(self, invoice_id, pdf_path):
        """Update PDFPath field for an invoice
        
        Args:
            invoice_id: ID of the invoice
            pdf_path: Path to the PDF file
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute('''
                UPDATE Invoices 
                SET PDFPath = ?,
                    UpdatedAt = CURRENT_TIMESTAMP
                WHERE ID = ?
            ''', (pdf_path, invoice_id))
            
            conn.commit()
        except Exception as e:
            print(f"Error updating invoice PDF path: {e}")
            conn.rollback()
            raise
        finally:
            conn.close()
    def document_path_in_use(self, path, exclude_id):
        """Verweist ein ANDERER Beleg auf diese Datei (PDFPath/XMLPath, nach Auflösen des Pfads)?

        Schutz vor dem Löschen fremder Dokumente: Der gespeicherte Pfad eines Belegs lässt sich
        per SQL-Konsole oder zurückgespielter Sicherung auf die Datei eines anderen umbiegen."""
        try:
            real = os.path.realpath(path)
        except (OSError, ValueError, TypeError):
            return False
        conn = self._get_connection()
        try:
            rows = conn.execute(
                'SELECT PDFPath, XMLPath FROM Invoices '
                'WHERE ID <> ? AND (PDFPath IS NOT NULL OR XMLPath IS NOT NULL)',
                (exclude_id if exclude_id is not None else -1,)).fetchall()
        finally:
            conn.close()
        for row in rows:
            for stored in row:
                if not isinstance(stored, str) or not stored:
                    continue
                try:
                    if os.path.realpath(stored) == real:
                        return True
                except (OSError, ValueError):
                    continue
        return False

    def update_invoice_xml_path(self, invoice_id, xml_path):
        """Update XMLPath field for an invoice (XRechnung-Datei)

        Args:
            invoice_id: ID of the invoice
            xml_path: Path to the XRechnung XML file
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute('''
                UPDATE Invoices
                SET XMLPath = ?,
                    UpdatedAt = CURRENT_TIMESTAMP
                WHERE ID = ?
            ''', (xml_path, invoice_id))

            conn.commit()
        except Exception as e:
            print(f"Error updating invoice XML path: {e}")
            conn.rollback()
            raise
        finally:
            conn.close()
    def get_overdue_invoices(self):
        """Get all overdue invoices (sent status, past due date, amount due > 0). Eine Stornorechnung ist nie
        überfällig (sie hat keine Fälligkeit, ihr Rest ist negativ) und kommt hier ausdrücklich nicht vor.

        Returns:
            List of invoice tuples with overdue invoices
        """
        from datetime import date
        today = date.today().isoformat()
        
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM Invoices
            WHERE Status IN ('finalized', 'sent')
            AND (DocumentType = 'invoice' OR DocumentType IS NULL)
            AND InvoiceKind IS NOT 'storno'
            AND PaymentDueDate < ?
            AND (AmountDue IS NULL OR AmountDue > 0)
            ORDER BY PaymentDueDate ASC
        ''', (today,))
        invoices = cursor.fetchall()
        conn.close()
        return [self._euro_row(r, 36, 37, 38, 39) for r in invoices]
    def get_invoices_due_soon(self, days=7):
        """Get invoices due within the next N days (ohne Stornorechnungen, wie ``get_overdue_invoices``)

        Args:
            days: Number of days to look ahead
            
        Returns:
            List of invoice tuples
        """
        from datetime import date, timedelta
        today = date.today()
        future_date = (today + timedelta(days=days)).isoformat()
        today_str = today.isoformat()
        
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM Invoices
            WHERE Status IN ('finalized', 'sent')
            AND (DocumentType = 'invoice' OR DocumentType IS NULL)
            AND InvoiceKind IS NOT 'storno'
            AND PaymentDueDate BETWEEN ? AND ?
            AND (AmountDue IS NULL OR AmountDue > 0)
            ORDER BY PaymentDueDate ASC
        ''', (today_str, future_date))
        invoices = cursor.fetchall()
        conn.close()
        return [self._euro_row(r, 36, 37, 38, 39) for r in invoices]

    # ── Zahlungs-Zuordnung (Rechnung ↔ Buchung, todo #2) ─────────────────────

    def recalc_invoice_payment_state(self, invoice_id, adjust_status=True):
        """AmountDue (und optional Status) aus den tatsächlichen Zahlungen
        neu berechnen.

        Selbstheilung für verwaiste Zustände: Wird z. B. eine verknüpfte
        Buchung gelöscht, verschwinden die InvoicePayments-Zeilen – ohne
        Neuberechnung bliebe die Rechnung fälschlich auf "bezahlt"/Rest 0.
        adjust_status=False aktualisiert nur AmountDue (für manuelle
        Statuswechsel, deren Wahl nicht sofort überschrieben werden soll).
        Die Statusregel steht in ``db.invoice_payments.next_payment_status``.
        """
        conn = self._get_connection()
        try:
            conn.execute('BEGIN IMMEDIATE')
            self._recalc_invoice(conn, invoice_id, adjust_status)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_open_invoices(self):
        """Offene Rechnungen für die Zahlungs-Zuordnung.

        Nur zahlbare Status (versendet, überfällig, Teilzahlung – ``PAYABLE_STATUSES``),
        Restbetrag > 0; Altbestand ohne AmountDue (NULL) gilt als offen. Volle
        Invoice-Rows (Euro-Decimals wie üblich). Eine Stornorechnung ist nie dabei: Ihr lässt sich
        keine Zahlung zuordnen.
        """
        marks = ','.join('?' * len(PAYABLE_STATUSES))
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute(f'''
            SELECT * FROM Invoices
            WHERE (DocumentType = 'invoice' OR DocumentType IS NULL)
            AND InvoiceKind IS NOT 'storno'
            AND Status IN ({marks})
            AND (AmountDue IS NULL OR AmountDue > 0)
            ORDER BY InvoiceDate DESC, InvoiceNumber DESC
        ''', PAYABLE_STATUSES)
        rows = cursor.fetchall()
        conn.close()
        return [self._euro_row(r, 36, 37, 38, 39) for r in rows]

    @staticmethod
    def _revenue_rate_key(tax_rate):
        """Steuersatz als Vergleichsschlüssel für die Erlöskonten: Prozent, auf zwei
        Stellen gerundet. ``tax_rate`` wie in Invoices.TaxRate bzw. Bookings.TaxRate (0.19,
        19, 0 oder -1); 0 und der §19-Sentinel bilden einen gemeinsamen „steuerfrei“-Topf,
        ``None`` (kein Satz) ist ein eigener. Das SQL-Gegenstück ist ``_revenue_rate_key_sql``."""
        if tax_rate is None:
            return -999.0
        if tax_rate <= 0:
            return 0.0
        pct = tax_rate * 100 if tax_rate <= 1 else tax_rate
        return round(pct, 2)

    @staticmethod
    def _revenue_rate_key_sql(column):
        """SQL-Ausdruck, der die Spalte ``column`` (ein Steuersatz) wie ``_revenue_rate_key``
        zum Vergleichsschlüssel macht."""
        return (f'(CASE WHEN {column} IS NULL THEN -999.0 WHEN {column} <= 0 THEN 0.0 '
                f'WHEN {column} <= 1 THEN ROUND({column} * 100, 2) '
                f'ELSE ROUND({column}, 2) END)')

    def _learned_revenue_coa(self, key):
        """Das Erlöskonto (COA-ID), auf das die App zuletzt eine Zahlung zu einer Rechnung mit diesem Steuersatz-Schlüssel (``_revenue_rate_key``) gebucht hat – oder
        ``None``. Die Regeln dazu stehen bei ``_learned_revenue_row``; ``resolve_revenue_coa`` liest dort auch die Kontonummer."""
        return self._learned_revenue_row(key)[0]

    def _learned_revenue_row(self, key):
        """``(COA-ID, Kontonummer)`` des Erlöskontos, auf das die App zuletzt eine Zahlung zu einer Rechnung mit diesem
        Steuersatz-Schlüssel (``_revenue_rate_key``) gebucht hat – oder ``(None, None)``.

        Gelesen wird NUR aus den Sätzen, die die App selbst für eine Zuordnung angelegt hat
        (Marke ``PAYMENT_MARK``), und nur in der Form, in der sie sie schreibt:

        * Umbuchung „Wartekonto an Erlöskonto“: ``COA`` ist ein Wartekonto
          (``OPEN_REVENUE_ACCOUNTS``), gelernt wird das Gegenkonto;
        * Einzelsatz „Erlöskonto an Bank“: das Gegenkonto ist ein Zahlungskonto
          (``get_payment_coa_ids``), gelernt wird ``COA``.

        Alles andere lehrt nichts – auch „Bank an Debitoren“ nicht, und kein Satz, den ein Nutzer
        im Split-Editor in eine andere Form gebracht hat (aus „4405 an 4400“ wurde „4736 an 4400“).
        **Ein Skonto-Konto (4730, 4731, 4736: ``SKONTO_ACCOUNT_NUMBERS``) lehrt nie:** Der Satz fällt heraus, ein älterer lehrt weiter. Der Skonto-Satz einer Zahlung mit Skonto ist
        negativ und zählte ohnehin nicht, aber ein positiver auf einem dieser Konten (die Rücknahme eines Skontos beim Stornieren, ein im Editor umgedrehter Satz) machte sonst
        das Skonto-Konto zum Erlöskonto des Satzes – und die nächste Zahlung bucht ihren Erlös dorthin.
        **Auch keine Rechnung, die ein Erlöskonto aus den Stammdaten trägt** (2.8.0, ``InvoiceItems.RevenueCoaId``): Ein ausdrücklich
        gewähltes Konto ist keine Erfahrung – ein ganz steuerfreier Beleg (Kopf 0) läge sonst im Topf von „0 und § 19“ und lehrte der nächsten
        Kleinunternehmer-Rechnung das Konto der Heilbehandlung. Die Zahlungen von Rechnungen mit 19 oder 7 % ohne Erlöskonto (die Vorbelegung der
        Stammdaten) lehren weiter.
        Auch ein Satz mit negativem Betrag lehrt nichts: Die Sätze einer Erstattung
        (``assign_storno_refund``) oder Auszahlung (``assign_payout``) nehmen den Erlös zurück, sie nennen kein Erlöskonto für künftige
        Zahlungen. Der jüngste passende Satz gewinnt. Das Konto der Bankzeile oder der Sätze eines Imports
        sagt nichts über das Erlöskonto (es kann ein Bankkonto, ein Aufwandskonto oder das
        Wartekonto sein) und zählt nicht. Das Ergebnis gilt nur, wenn es ein Erlöskonto ist
        (``is_income_account``: 4000–4999 ohne Wartekonten).

        **Der Schlüssel eines Satzes kommt bei einer Rechnung mit Steuersatz je Position (``MixedTaxRates`` = 1) aus dem Satz des Buchungssatzes**
        (``Bookings.TaxRate``, ``tax_groups.booking_rate`` – je Satz einer Zahlung ein Satz „4345 an 4300“), nie aus dem Kopf der Rechnung: Der
        ist dort nur ein Platzhalter (der höchste Satz), und 19 % lernte sonst das Konto der 7 %, wenn deren Zeile die neueste ist. Für jede
        andere Rechnung ist es der Satz im Kopf wie immer. Gelesen wird das Kennzeichen streng, wie ``has_mixed_rates`` (``typeof`` = ``'integer'``
        und 1). Ein Satz von 0 % trägt ``TaxRate`` NULL (Schlüssel −999) und lehrt deshalb kein Konto für 0 %."""
        waiting = tuple(number for number, _name in self.OPEN_REVENUE_ACCOUNTS.values())
        waiting_marks = ','.join('?' * len(waiting))
        skonto = tuple(sorted(SKONTO_ACCOUNT_NUMBERS))
        skonto_marks = ','.join('?' * len(skonto))
        conn = self._get_connection()
        try:
            payment_ids = sorted(self._get_payment_coa_ids(conn.cursor()))
            payment_marks = ','.join('?' * len(payment_ids))
            row = conn.execute(f'''
                SELECT cand.ID, cand.AccountNumber
                FROM Bookings k
                JOIN Invoices i ON i.InvoiceNumber = k.DocumentNumber
                LEFT JOIN ChartOfAccounts own ON own.ID = k.COA_ID
                JOIN ChartOfAccounts cand ON cand.ID = CASE
                    WHEN own.AccountNumber IN ({waiting_marks}) THEN k.CounterCOA_ID
                    ELSE k.COA_ID END
                WHERE k.Status = ? AND k.ParentBooking_ID IS NOT NULL AND k.Amount > 0
                  AND cand.AccountNumber NOT IN ({skonto_marks})
                  AND (i.DocumentType = 'invoice' OR i.DocumentType IS NULL)
                  AND NOT EXISTS (SELECT 1 FROM InvoiceItems it WHERE it.InvoiceId = i.ID AND it.RevenueCoaId IS NOT NULL)
                  AND (own.AccountNumber IN ({waiting_marks})
                       OR k.CounterCOA_ID IN ({payment_marks}))
                  AND (CASE WHEN typeof(i.MixedTaxRates) = 'integer' AND i.MixedTaxRates = 1
                            THEN {self._revenue_rate_key_sql('k.TaxRate')}
                            ELSE {self._revenue_rate_key_sql('i.TaxRate')} END) = ?
                ORDER BY k.ID DESC LIMIT 1
            ''', (*waiting, PAYMENT_MARK, *skonto, *waiting, *payment_ids, key)).fetchone()
        finally:
            conn.close()
        return (row[0], row[1]) if row and is_income_account(row[1]) else (None, None)

    def resolve_revenue_coa(self, tax_rate, create=True, on=None):
        """Passendes Erlöskonto für einen Rechnungs-Steuersatz ermitteln.

        Lernt zuerst aus der eigenen Historie (``_learned_revenue_row``): das zuletzt von der
        App bei einer Zahlungs-Zuordnung gebuchte Erlöskonto einer Rechnung mit gleichem
        Steuersatz (0% und §19-Sentinel -1 bilden einen gemeinsamen "steuerfrei"-Topf).
        Fallback auf die Standardkonten: 19% → 4400, 7% → 4300 (``DEFAULT_REVENUE_ACCOUNT_NUMBERS``).
        tax_rate wie in Invoices.TaxRate (0.19, 19, 0 oder -1).

        **Kleinunternehmer (§ 19, Kopfsatz −1, ``uses_small_business_rule``):** Das Erlöskonto hängt am Datum der Bankbewegung der Zahlung (``on``), nicht an der
        Rechnung – 4185 bis 31.12.2025 („Erlöse als Kleinunternehmer nach § 19 Abs. 1 UStG“), 4184 ab 1.1.2026 (``small_business_revenue_number``); fehlt das Konto in
        einer älteren DB, wird es nachgelegt (Vorbild ensure_kasse_exists). ``on``: ein Datum oder ein Text ``JJJJ-MM-TT``; ohne ``on`` gilt heute
        (``_revenue_today`` – nur für Anzeigen und Tests: wer eine Bankbewegung hat, nennt ihr Datum). Ein ``on``, das kein Datum ist, ergibt ``None``, und es wird nichts
        angelegt. **Ein gelerntes 4184 oder 4185 zählt dabei nicht als gelernt** (im Topf von „0 und § 19“): Für den Topf 0 gibt es keine Wahl des Nutzers, die beiden
        Konten stehen dort nur, weil die App sie selbst als Standard gebucht hat – sonst bliebe das Konto von 2025 im Jahr 2026 stehen. Ein anderes gelerntes Konto
        (4120 – der Nutzer hat den Satz im Editor geändert) gilt wie immer, für 2025 wie für 2026. Ein Satz von 0 % mit Steuerausweis bleibt fest auf 4185.

        Das ist die Regel für einen Beleg OHNE Erlöskonto aus den Stammdaten; trägt ein Beleg eines (die Momentaufnahme eines Steuersatzes,
        2.8.0), gilt dieses Konto, immer (``document_revenue_coa``, ``_group_revenue_coa``).

        Für andere Sätze (z. B. 5 %, 16 %) gibt es ohne Historie kein Konto: ``None``. Dann
        wählt der Nutzer eines (``assign_invoice_payment(revenue_coa_id=…)``); die Sätze der
        Zuordnung tragen es, und die nächste Rechnung mit diesem Satz übernimmt es – geraten
        wird nie.

        ``create=False`` schlägt nur nach und legt nichts an (für reine Anzeigen):
        fehlt das Standardkonto, ist das Ergebnis ``None``.
        """
        key = self._revenue_rate_key(tax_rate)
        learned_id, learned_number = self._learned_revenue_row(key)
        if learned_id is not None and not (key == 0 and learned_number in SMALL_BUSINESS_REVENUE_NUMBERS):
            return learned_id
        default = DEFAULT_REVENUE_ACCOUNT_NUMBERS.get(key)
        if default is not None:
            return self.get_coa_id_by_account_number(default)
        if key == 0:
            if uses_small_business_rule(tax_rate):
                number = small_business_revenue_number(_payments._revenue_today() if on is None else on)
                if number is None:
                    return None
            else:
                number = SMALL_BUSINESS_REVENUE_BEFORE
            return self._ensure_small_business_revenue_coa(number) if create else self.get_coa_id_by_account_number(number)
        return None

    def _revenue_by_number(self, tax_rate, numbers, create):
        """``{Kontonummer: COA-ID oder None}`` – für jedes Kleinunternehmer-Konto in ``numbers`` (4185, 4184) das Erlöskonto, das ``resolve_revenue_coa`` dafür liefert
        (an einem Tag, an dem die Datumsregel es nennt, ``small_business_day``): Umzug der Zahlungen und Neuaufbau lösen so je Kontonummer auf, nicht je Bankbewegung.
        ``create`` wie bei ``resolve_revenue_coa``."""
        return {number: self.resolve_revenue_coa(tax_rate, create, on=small_business_day(number)) for number in sorted(numbers)}

    # Wartekonten für offene Posten: die Rechnung wird beim Versenden hierhin
    # gebucht, erst die Zahlung bucht auf das echte Erlöskonto um. Erlös und
    # Umsatzsteuer entstehen so erst mit der Zahlung (Ist-Versteuerung); bis
    # dahin steht der offene Posten auf dem Wartekonto, so sieht ihn auch das
    # Steuerbüro im DATEV-Export.
    OPEN_REVENUE_ACCOUNTS = {
        19: (4405, 'Erlöse 19% USt noch offen'),
        7:  (4345, 'Umsatzerlöse 7% noch offen'),
        0:  (4340, 'Umsatzerlöse 0% noch offen'),
    }
    DEBTOR_ACCOUNT_NUMBER = 10000
    TAX_FREE_REVENUE_ACCOUNT_NUMBER = SMALL_BUSINESS_REVENUE_BEFORE      # das Konto bis Ende 2025; ab 2026 gilt 4184 (``small_business_revenue_number``)

    def resolve_open_revenue_coa(self, tax_rate):
        """Wartekonto ("noch offen") zum Steuersatz einer Rechnung.

        19% → 4405, 7% → 4345, steuerfrei/§19 → 4340. Fehlt das Konto in einer
        älteren DB, wird es nachgelegt (Vorbild _ensure_small_business_revenue_coa).
        Andere Sätze haben kein Wartekonto und liefern None – der Aufrufer
        bucht dann wie bisher erst bei Zahlung.
        """
        key = self._tax_rate_key(tax_rate)
        entry = self.OPEN_REVENUE_ACCOUNTS.get(key)
        if not entry:
            return None
        number, name = entry
        return self._ensure_standard_coa(number, name)

    @staticmethod
    def _tax_rate_key(tax_rate):
        """Invoices.TaxRate (0.19, 19, 0, -1, None) → 19 / 7 / 0 / None."""
        if tax_rate is None:
            return None
        if tax_rate <= 0:          # 0% und §19-Sentinel -1 sind ein Topf
            return 0
        pct = tax_rate * 100 if tax_rate <= 1 else tax_rate
        return int(round(pct))

    def _ensure_standard_coa(self, number, name,
                             description='Betriebliche Erträge'):
        """COA-ID zu einer Kontonummer liefern, notfalls als Standardkonto
        im dominanten Kontenrahmen anlegen."""
        coa = self.get_coa_id_by_account_number(number)
        if coa:
            return coa
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT Framework FROM ChartOfAccounts '
                       'GROUP BY Framework ORDER BY COUNT(*) DESC LIMIT 1')
        row = cursor.fetchone()
        conn.close()
        self.insert_chart_of_accounts(row[0] if row else 4, number, name,
                                      description, is_standard=1)
        return self.get_coa_id_by_account_number(number)

    def get_receivable_booking(self, invoice_id):
        """Forderungsbuchung einer Rechnung oder None – die ERSTE: Eine Rechnung mit Steuersatz je Position
        (``MixedTaxRates``) hat je Satz eine Forderungszeile (``_book_mixed_receivable``).

        Erkannt über Beleg-Nr. + ``db.matching.receivable_condition`` (Debitoren 10000 im Soll,
        kein Zahlungskonto) – dieselbe Bedingung wie überall, damit ein WISO-Storno
        „10000 an 1810“ oder eine Erlösminderung „… an 10000“ mit der Rechnungsnummer nicht
        als Forderung gilt. Ein eigenes Schema-Feld wäre dafür zu viel: Rechnungsnummern sind
        eindeutig.
        """
        invoice = self.get_invoice_by_id(invoice_id)
        if not invoice:
            return None
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            receivable_sql, receivable_params = self._receivable_sql(cursor)
            cursor.execute(
                f"SELECT ID FROM Bookings WHERE DocumentNumber = ? AND BookingType = 'entry' "
                f"AND {receivable_sql} ORDER BY ID LIMIT 1", [invoice[1], *receivable_params])
            row = cursor.fetchone()
        finally:
            conn.close()
        return row[0] if row else None

    def _receivable_accounts(self, tax_rate):
        """``(Wartekonto, Debitorenkonto)`` für die Forderung einer Rechnung mit diesem Steuersatz,
        ``None`` ohne Wartekonto (z. B. 5 %, 16 %: dort wird erst bei Zahlung gebucht). Legt fehlende
        Konten in eigenen Verbindungen an – also vor einer Transaktion, nie darin."""
        open_coa = self.resolve_open_revenue_coa(tax_rate)
        if not open_coa:
            return None
        debtor_coa = self._ensure_standard_coa(
            self.DEBTOR_ACCOUNT_NUMBER, 'Debitoren',
            'Vortrags-, Kapital-, Korrektur- u. statistische Konten')
        return open_coa, debtor_coa

    def _entry_receivable_accounts(self, pct):
        """Wie ``_receivable_accounts``, für einen Beleg mit EINEM Satz, der die Momentaufnahme eines Steuersatzes aus den Stammdaten trägt (2.8.0): ``pct`` ist
        sein Satz als Prozentzahl (``document_entry``). Das Wartekonto gibt es nur für GENAU diesen Satz (``_group_waiting_entry``: 19 → 4405, 7 → 4345,
        0 → 4340 – eine steuerfreie Leistung wie ein Satz von 0 %), nicht über ``_tax_rate_key``, der auf ganze Prozent rundet (7,4 → 7 nähme das Wartekonto
        der 7 %); jeder andere Satz (5,5 % …) hat keines, der Beleg bucht keine Forderung (``None``), und jede Zahlung schreibt „Erlöskonto an Bank“. Ein Beleg
        ohne Momentaufnahme bleibt bei ``_receivable_accounts``. Legt fehlende Konten in eigenen Verbindungen an – also vor einer Transaktion, nie darin."""
        entry = self._group_waiting_entry(pct)
        if entry is None:
            return None
        return self._ensure_standard_coa(*entry), self._ensure_standard_coa(
            self.DEBTOR_ACCOUNT_NUMBER, 'Debitoren', 'Vortrags-, Kapital-, Korrektur- u. statistische Konten')

    @classmethod
    def _group_waiting_entry(cls, pct):
        """``(Kontonummer, Name)`` des Wartekontos für den Satz einer Gruppe (``tax_groups.RateGroup.pct``) – die EINE Zuordnung Satz →
        Wartekonto für Belege mit Steuersatz je Position – oder ``None``: Nur ein Satz, der GENAU in ``OPEN_REVENUE_ACCOUNTS`` steht, hat eines.
        Nicht ``_tax_rate_key``: Der rundet auf ganze Prozent (5,5 → 6, 7,4 → 7) und nähme für einen anderen Satz das Wartekonto eines
        benachbarten."""
        try:
            key = int(pct)
        except (ArithmeticError, ValueError):
            return None
        return cls.OPEN_REVENUE_ACCOUNTS.get(key) if Decimal(key) == pct else None

    def _group_revenue_coa(self, pct, snapshot=None, create=True):
        """Das Erlöskonto (COA-ID) für den Satz einer Gruppe – oder ``None``.

        Trägt die Gruppe die Momentaufnahme eines Steuersatzes aus den Stammdaten mit einem Erlöskonto (``snapshot``: ``invoice_payments.Snapshot`` aus
        ``group_snapshots``, ``revenue_coa_id`` nicht ``None``), gilt dieses Konto, immer – wenn es ein Erlöskonto ist (``get_revenue_coas``: 4000–4999 ohne
        Wartekonten), sonst ``None`` (die Zahlung lehnt dann ab, ``TAX_PAYMENT_NO_REVENUE``): Es wird kein anderes untergeschoben. Sonst – ohne
        Momentaufnahme oder mit einer ohne Erlöskonto, den 19 und 7 % der Vorbelegung – wie bisher: ``resolve_revenue_coa`` über ``tax_groups.booking_rate`` (die
        Form, in der der Satz in ``Bookings.TaxRate`` steht). Ein Satz von 0 % hat dort bewusst KEIN Erlöskonto, nie 4184/4185: Das sind die Konten der
        Kleinunternehmer (§ 19 UStG), und ob ein steuerfreier Satz in einem Beleg mit mehreren Sätzen dorthin gehört, ist nicht entschieden – er braucht den
        Eintrag mit eigenem Erlöskonto. Der Satz ist nie negativ (``booking_rate``), die Datumsregel der Kleinunternehmer-Erlöse gilt hier nie – ``on`` entfällt.
        ``create`` wie bei ``resolve_revenue_coa``."""
        if snapshot is not None and snapshot.revenue_coa_id is not None:
            return snapshot.revenue_coa_id if snapshot.revenue_coa_id in {row[0] for row in self.get_revenue_coas()} else None
        rate = booking_rate(pct)
        return None if rate is None else self.resolve_revenue_coa(rate, create)

    def document_revenue_coa(self, invoice_id, tax_rate, create=True, on=None):
        """Das Erlöskonto (COA-ID) eines Belegs mit EINEM Satz für eine Zahlung oder Erstattung – oder ``None``. ``tax_rate``: ``Invoices.TaxRate``.

        Trägt der Beleg die Momentaufnahme eines Steuersatzes aus den Stammdaten (``document_entry``) mit einem Erlöskonto – oder mit dem Satz 0, der nie ein
        Standardkonto hat –, gilt das Konto der Momentaufnahme (``_group_revenue_coa``), immer, und nie ein anderes. Sonst die Regel von heute:
        ``resolve_revenue_coa(tax_rate, create, on)`` – ``on`` ist das Datum der Bankbewegung (bei einem Beleg ohne Steuerausweis hängt das Erlöskonto daran: 4185 bis
        2025, 4184 ab 2026). ``MixedNotBookable``, wenn die Momentaufnahmen des Belegs sich widersprechen. Die Wahl des Nutzers
        (``_chosen_revenue_coa``) ist nicht Teil davon: Sie gilt nur, wenn der Beleg keine Momentaufnahme mit Erlöskonto trägt (``_document_revenue``)."""
        entry = self.document_entry(invoice_id, tax_rate)
        if self._entry_binds(entry):
            return self._group_revenue_coa(entry[0], entry[1], create)
        return self.resolve_revenue_coa(tax_rate, create, on)

    @staticmethod
    def _entry_binds(entry):
        """Entscheidet die Momentaufnahme eines Belegs mit EINEM Satz (``document_entry``: ``(Satz, Snapshot)`` oder ``None``) über sein Erlöskonto – sie trägt eines,
        oder ihr Satz ist 0 (nie ein Standardkonto, nie 4184/4185)? Dann gibt es weder eine Wahl des Nutzers noch einen Rückgriff auf das gelernte oder
        hinterlegte Konto des Satzes."""
        return entry is not None and (entry[1].revenue_coa_id is not None or entry[0] == 0)

    def _mixed_receivable_accounts(self, groups):
        """Die Konten für die Forderungen eines Belegs mit Steuersatz je Position – ``{'debtor': COA-ID, 'waiting': {Satz: COA-ID}}`` für seine
        Satzgruppen (``_checked_mixed_groups``) – oder ``None``, wenn auch nur einer Gruppe das Wartekonto fehlt (``_group_waiting_entry``): Dann
        wird gar keine Forderung gebucht, und jede Zahlung schreibt je Satz „Erlöskonto an Bank“. Legt fehlende Konten in eigenen Verbindungen
        an – also vor einer Transaktion, nie darin; die Prüfung, ob jede Gruppe ein Wartekonto hat, kommt vor dem ersten angelegten Konto."""
        entries = [self._group_waiting_entry(group.pct) for group in groups]
        if any(entry is None for entry in entries):
            return None
        waiting = {group.pct: self._ensure_standard_coa(*entry) for group, entry in zip(groups, entries)}
        debtor = self._ensure_standard_coa(
            self.DEBTOR_ACCOUNT_NUMBER, 'Debitoren',
            'Vortrags-, Kapital-, Korrektur- u. statistische Konten')
        return {'debtor': debtor, 'waiting': waiting}

    def ensure_receivable_booking(self, invoice_id):
        """Offenen Posten einer Rechnung buchen: Debitoren an Wartekonto.

        Idempotent – existiert die Buchung schon, passiert nichts. Angebote,
        Entwürfe und Steuersätze ohne Wartekonto (z.B. 5%) werden übersprungen.
        Der Statuswechsel bucht sie selbst in seiner Transaktion
        (``Database.set_invoice_status``); dieser Weg ist für alles andere (Demodaten, Tests).

        Ein Beleg mit Steuersatz je Position (``MixedTaxRates``) bucht je Satz eine Forderung (``_book_mixed_receivable``). Lässt er sich nicht
        buchen (Positionen und Summen passen nicht zusammen, ein Satz mit Brutto unter 0 …), wirft das ``MixedNotBookable`` (ein ``ValueError``
        mit dem festen Klartext) – vor dem Auflösen der Konten (es wird keines angelegt). Ändern sich Kennzeichen oder Satzgruppen zwischen
        dieser Vorprüfung und der Transaktion, lehnt ``ValueError(CHANGED_MESSAGE)`` ab, bevor etwas geschrieben ist.

        Ein Beleg mit EINEM Satz, der die Momentaufnahme eines Steuersatzes aus den Stammdaten trägt (2.8.0), bucht über das Wartekonto genau dieses Satzes
        (``_entry_receivable_accounts``; ohne eines – 5,5 % – keine Forderung); ändert sich die Momentaufnahme zwischen Vorprüfung und Transaktion, lehnt
        ebenfalls ``CHANGED_MESSAGE`` ab.

        Returns: Booking-ID (bei mehreren Forderungszeilen die erste) oder None.
        """
        invoice = self.get_invoice_by_id(invoice_id)
        if not invoice or (len(invoice) > 45 and invoice[45] == 'quote'):
            return None
        mixed = has_mixed_rates(invoice[InvoiceCol.MIXED_TAX_RATES])
        entry = None
        if mixed:
            conn = self._get_connection()
            try:
                groups = self._checked_mixed_groups(conn, invoice_id)
            finally:
                conn.close()
            accounts = self._mixed_receivable_accounts(groups)
        else:
            entry = self.document_entry(invoice_id, invoice[35])
            accounts = self._receivable_accounts(invoice[35]) if entry is None else self._entry_receivable_accounts(entry[0])
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            row = invoice_row(tx.conn, invoice_id)
            if row is None:
                return None
            if has_mixed_rates(row.get('MixedTaxRates')) != mixed:
                raise ValueError(CHANGED_MESSAGE)
            if mixed and tuple(self._checked_mixed_groups(tx.conn, invoice_id)) != tuple(groups):
                raise ValueError(CHANGED_MESSAGE)
            if not mixed and self._single_snapshot(tx.conn, invoice_id, row['TaxRate']) != entry:
                raise ValueError(CHANGED_MESSAGE)           # die Momentaufnahme des Steuersatzes hat sich inzwischen geändert
            return self._book_receivable(tx, row, accounts)

    def _book_receivable(self, tx, row, accounts):
        """Die Forderung einer Rechnung („Debitoren an Wartekonto“) in der Transaktion ``tx`` buchen,
        wenn es sie noch nicht gibt. ``row``: die Rechnung (Spalte → Wert, Minor Units), ``accounts``:
        siehe ``_receivable_accounts``. Returns die Buchungs-ID oder ``None`` (Angebot, kein Wartekonto).

        Bei einer Stornorechnung (``cancel_invoice``) ist es ihre Gegenbuchung: Betrag und Steuer stehen mit
        dem negativen Vorzeichen der Stornorechnung da – die Forderung einer Gutschrift
        (``db.matching.receivable_condition``).

        Ein Beleg mit Steuersatz je Position (``MixedTaxRates``) geht nie diesen Weg mit seinem Kopfsatz, sondern
        über ``_book_mixed_receivable`` (``accounts`` ist dann ``_mixed_receivable_accounts``)."""
        if has_mixed_rates(row.get('MixedTaxRates')):
            return self._book_mixed_receivable(tx, row, accounts)
        if accounts is None or (row.get('DocumentType') or 'invoice') != 'invoice':
            return None
        number = row['InvoiceNumber']
        existing = [r[0] for r in self._receivable_rows(tx.conn, number)]
        if existing:
            return existing[0]
        open_coa, debtor_coa = accounts
        return self.insert_booking(**self._receivable_fields(row), coa_id=debtor_coa, counter_coa_id=open_coa, booking_type='entry',
                                   entry_form=FORM_TRANSFER, log_description="Offener Posten zur Rechnung", tx=tx)

    @staticmethod
    def _receivable_fields(row, group=None):
        """Was die Forderung einer Rechnung trägt, als Felder von ``insert_booking`` (ohne die Konten) – die EINE Stelle für das Buchen und für den Vergleich
        (``receivable_of``). ``row``: die Rechnung (Spalte → Wert, Minor Units); ``group``: die Satzgruppe der Zeile bei einem Beleg mit Steuersatz je Position."""
        customer = row['BuyerCompany'] or row['BuyerName'] or ''
        rate = row['TaxRate']
        if group is None:
            gross, tax, tax_rate = row['SumGross'] or 0, row['TaxAmount'], (rate if rate <= 1 else rate / 100) if rate and rate > 0 else None
        else:
            gross, tax, tax_rate = group.gross, group.tax, booking_rate(group.pct)
        return {'date_booking': row['InvoiceDate'], 'amount': from_minor(gross), 'recipient_client': customer, 'contact_id': row['CustomerId'],
                'currency': row['Currency'] or 'EUR', 'tax_rate': tax_rate, 'tax_amount': from_minor(tax) if tax else None,
                'text': f'{_receivable_title(row)} {customer}'.strip(), 'document_number': row['InvoiceNumber']}

    def _book_mixed_receivable(self, tx, row, accounts):
        """Die Forderungen einer Rechnung mit Steuersatz je Position in der Transaktion ``tx`` buchen: je Satzgruppe eine Zeile „Debitoren an
        Wartekonto des Satzes“ über das Brutto der Gruppe, mit ihrem Satz (``tax_groups.booking_rate``) und ihrer Steuer, in der Reihenfolge der
        Gruppen (Satz absteigend). Sonst wie ``_book_receivable``: Datum, Kunde, Text und Beleg-Nr. der Rechnung, Form ``transfer``. Es gibt sie
        schon, wenn die Beleg-Nr. eine Forderungszeile trägt – dann bleibt alles, wie es ist (idempotent). ``row``: die Rechnung (Spalte → Wert),
        ``accounts``: ``_mixed_receivable_accounts`` (``None``: eine Gruppe ohne Wartekonto, es wird nichts gebucht). Die Gruppen liest sie in der
        Transaktion (``_mixed_groups``): Sie sind die, für die ``accounts`` gilt – das haben Statuswechsel und ``ensure_receivable_booking`` vorher
        am selben Stand verglichen. Returns die ID der ersten Zeile oder ``None`` (Angebot, kein Wartekonto)."""
        if accounts is None or (row.get('DocumentType') or 'invoice') != 'invoice':
            return None
        number = row['InvoiceNumber']
        existing = [r[0] for r in self._receivable_rows(tx.conn, number)]
        if existing:
            return existing[0]
        first = None
        for group in self._mixed_groups(tx.conn, row['ID']):
            booking_id = self.insert_booking(**self._receivable_fields(row, group), coa_id=accounts['debtor'], counter_coa_id=accounts['waiting'][group.pct],
                                             booking_type='entry', entry_form=FORM_TRANSFER, log_description="Offener Posten zur Rechnung", tx=tx)
            first = booking_id if first is None else first
        return first

    def _receivable_rows(self, conn, number):
        """Die Forderungsbuchungen zu einer Rechnungsnummer (``db.matching.receivable_condition``)
        mit dem, was über ihr Löschen entscheidet: ``[(ID, ParentBooking_ID, SourceGroup, COA_ID,
        CounterCOA_ID)]``, in der Transaktion von ``conn``. Bei einer Rechnung mit negativem Brutto auch die, die ein Import andersherum führt
        („… an Debitoren“, ``_receivable_reversal_sql``) – sonst buchte ein Statuswechsel eine zweite daneben. Das ist sie nur mit dem Betrag der Rechnung, in einem Satz oder allen
        zusammen: Ein Nachlass oder Skonto mit dieser Beleg-Nr. ist keine Forderung."""
        columns = "SELECT ID, ParentBooking_ID, COALESCE(SourceGroup, ''), COA_ID, CounterCOA_ID, Amount FROM Bookings WHERE DocumentNumber = ?"
        receivable_sql, receivable_params = self._receivable_sql(conn.cursor())
        rows = conn.execute(f"{columns} AND BookingType = 'entry' AND {receivable_sql}", [number, *receivable_params]).fetchall()
        reversal_sql, reversal_params = self._receivable_reversal_sql(conn.cursor())
        reversals = conn.execute(f'{columns} AND {reversal_sql}', [number, *reversal_params]).fetchall()
        if reversals:
            (gross,) = conn.execute('SELECT SumGross FROM Invoices WHERE InvoiceNumber = ? AND SumGross < 0', (number,)).fetchone()
            amounts = [row[5] for row in reversals if type(row[5]) is int]
            if -gross in amounts or sum(amounts) == -gross:
                rows += reversals
        return [row[:5] for row in sorted(rows, key=lambda row: row[0])]

    @classmethod
    def _waiting_coa_ids(cls, conn):
        """Die COA-IDs der Wartekonten (``OPEN_REVENUE_ACCOUNTS``) in der Transaktion von ``conn``. Eine Klassenmethode: Der Schutz beim Entfernen einer
        Zahlung (``_refund_removal_blocker``) ist eine und braucht sie ohne Instanz."""
        waiting = tuple(n for n, _name in cls.OPEN_REVENUE_ACCOUNTS.values())
        return {r[0] for r in conn.execute(
            f"SELECT ID FROM ChartOfAccounts WHERE AccountNumber IN ({','.join('?' * len(waiting))})", waiting)}

    def get_waiting_account_numbers(self):
        """Die Kontonummern der Wartekonten (``OPEN_REVENUE_ACCOUNTS``), die der Kontenrahmen führt, als sortierte
        Liste – der DATEV-Export erkennt an ihnen die Rechnungskette (Forderung, „Wartekonto an Erlöskonto“)."""
        conn = self._get_connection()
        try:
            ids = sorted(self._waiting_coa_ids(conn))
            return [row[0] for row in conn.execute(
                f"SELECT AccountNumber FROM ChartOfAccounts WHERE ID IN ({','.join('?' * len(ids))}) "
                "ORDER BY AccountNumber", ids)] if ids else []
        finally:
            conn.close()

    def get_datev_invoice_data(self):
        """Liefert für den DATEV-Export, was die Rechnungskette von der Rechnung braucht, in EINER Abfrage über alle
        Rechnungen (nicht je Buchung): ``{Rechnungsnummer: (Leistungsdatum, Land des Käufers)}`` – ohne Angebote.
        Zahlungen und Umbuchungen gehören oft zu einer Rechnung früherer Zeiträume, deshalb nicht nur die des
        Exportzeitraums. Hat die Rechnung einen Leistungszeitraum (``service_period``), steht das Ende des Zeitraums
        als ISO-Datum an der Stelle des Leistungsdatums: Eine Leistung über einen Zeitraum ist mit dessen Ende
        ausgeführt; ohne Zeitraum (auch bei einem Ende, das keiner ist) ist es das Leistungsdatum, wie gespeichert."""
        conn = self._get_connection()
        try:
            rows = conn.execute(
                "SELECT InvoiceNumber, DeliveryDate, BuyerCountry, ServiceDateEnd FROM Invoices "
                "WHERE DocumentType = 'invoice' OR DocumentType IS NULL").fetchall()
        finally:
            conn.close()
        return {number: (period[1].isoformat() if (period := service_period(delivery, end)) else delivery, country)
                for number, delivery, country, end in rows}

    @staticmethod
    def _is_app_receivable(source_group, counter, waiting_ids):
        """Hat die App diese Forderungsbuchung selbst gebucht? Ohne Quellklammer (``SourceGroup`` – Import) und mit
        einem Wartekonto als Gegenkonto; ob sie an einer Bankbewegung hängt, sagt das nicht. Die EINE Einordnung für
        das Entfernen (``_receivable_removal``) und die Gegenbuchung beim Stornieren (``cancel_invoice``)."""
        return not source_group and counter in waiting_ids

    def _app_receivable_amounts(self, conn, number=None):
        """Die Forderungsbuchungen, die die App selbst gebucht hat (``_is_app_receivable``), gleich ob sie an einer
        Bankbewegung hängen, als ``{Beleg-Nr.: [(ID, Betrag in Minor Units)]}``, älteste zuerst.

        Ohne ``number`` in EINER Abfrage über den ganzen Bestand – für alles, was viele Rechnungen auf einmal braucht
        (``find_payment_inconsistencies``): Je Rechnung nachzuschlagen wäre quadratisch, ``DocumentNumber`` ist nicht
        indiziert. Mit ``number`` nur diese Rechnung. Dieselbe Bedingung (``receivable_condition``) und dieselbe
        Einordnung (``_is_app_receivable``) für beide – es gibt keine zweite Definition."""
        waiting_ids = self._waiting_coa_ids(conn)
        receivable_sql, receivable_params = self._receivable_sql(conn.cursor())
        only, only_params = (' AND DocumentNumber = ?', [number]) if number is not None else ('', [])
        found = {}
        for booking_id, document_number, amount, source_group, counter in conn.execute(
                "SELECT ID, DocumentNumber, Amount, COALESCE(SourceGroup, ''), CounterCOA_ID FROM Bookings "
                f"WHERE BookingType = 'entry' AND DocumentNumber IS NOT NULL AND {receivable_sql}{only} ORDER BY ID",
                [*receivable_params, *only_params]):
            if self._is_app_receivable(source_group, counter, waiting_ids):
                found.setdefault(document_number, []).append((booking_id, amount or 0))
        return found

    def _app_receivable_ids(self, conn, number):
        """IDs der Forderungsbuchungen einer Rechnung, die die App selbst gebucht hat (``_is_app_receivable``),
        gleich ob sie an einer Bankbewegung hängen."""
        return [booking_id for booking_id, _amount in self._app_receivable_amounts(conn, number).get(number, [])]

    # ── Die Forderung in der Buchungsmaske und beim Löschen ──────────────────
    def receivable_of(self, booking_id):
        """``_receivable_of`` auf einer eigenen Verbindung – für die Buchungsmaske. Rein lesend."""
        with self._reading() as conn:
            return self._receivable_of(conn, booking_id)

    def _receivable_of(self, conn, booking_id):
        """Ist dieser Buchungssatz die Forderung, die die App zu einer Rechnung gebucht hat (``_is_app_receivable``, seine Beleg-Nr. gehört zu einer Rechnung, und die bucht auf dieses
        Wartekonto)? Dann :class:`AppReceivable`, sonst ``None``. Bei einer Stornorechnung ist es ihre Gegenbuchung, bei Steuersatz je Position die Zeile EINES Satzes.

        ``None`` auch, wenn dasselbe Wartekonto noch eine Forderung zu dieser Beleg-Nr. trägt, eine zweite der App oder die eines Imports: Eine ist zu viel, und der Nutzer muss sie löschen
        können. Eine Zeile auf einem anderen Konto (eine Mahngebühr, ein falsches Wartekonto) ist kein Doppel – ohne diese hier ginge das Wartekonto nicht auf. ``None`` ebenso, wenn die
        Werte der Rechnung nicht lesbar sind.

        Einem Satz, dessen Text nicht der der App ist (Textimport, von Hand gebucht), hält ``wrong`` nur Betrag und Währung vor: Datum und Steuer nennt seine Quelle."""
        receivable_sql, receivable_params = self._receivable_sql(conn.cursor())
        found = conn.execute(
            "SELECT DocumentNumber, CounterCOA_ID, COALESCE(SourceGroup, ''), DateBooking, Amount, TaxRate, TaxAmount, Currency, Text FROM Bookings "
            f"WHERE ID = ? AND BookingType = 'entry' AND {receivable_sql}", [booking_id, *receivable_params]).fetchone()
        if found is None or not self._is_app_receivable(found[2], found[1], self._waiting_coa_ids(conn)):
            return None
        number, counter = found[:2]
        head = conn.execute("SELECT ID FROM Invoices WHERE InvoiceNumber = ? AND (DocumentType = 'invoice' OR DocumentType IS NULL)", (number,)).fetchone()
        if head is None:
            return None
        row = invoice_row(conn, head[0])
        if any(row_id != booking_id and counter in sides for row_id, _parent, _source, *sides in self._receivable_rows(conn, number)):
            return None
        try:
            booked = self._booked_receivable(conn, row, counter)
        except (TypeError, ValueError, ArithmeticError):
            booked = None
        if booked is None:
            return None
        stored = {'date_booking': found[3], 'amount': _euro_or_raw(found[4]), 'tax_rate': found[5], 'tax_amount': _euro_or_raw(found[6]), 'currency': found[7]}
        compared = stored if str(found[8] or '').startswith(_receivable_title(row)) else ('amount', 'currency')
        shown = {'date_booking': lambda day: f'Datum {german_date(str(day))}', 'amount': lambda euro: f'Betrag {fmt_eur(euro, symbol=False)}',
                 'tax_rate': lambda rate: f"Steuersatz {f'{rate * 100:g} %'.replace('.', ',') if rate else 'leer'}",
                 'tax_amount': lambda euro: f"Steuerbetrag {fmt_eur(euro, symbol=False) if euro else 'leer'}", 'currency': lambda code: f'Währung {code}'}
        wrong = [shown[name](booked[name]) for name in compared if not _same_receivable_value(name, stored[name], booked[name])]
        storno = row.get('InvoiceKind') == STORNO_KIND
        what, source = ((f'die Gegenbuchung der Stornorechnung {number}', 'die Stornorechnung') if storno
                        else (f'die Forderung der Rechnung {number}', 'die Rechnung'))
        return AppReceivable(head[0], storno, what, source, booked, wrong)

    def _booked_receivable(self, conn, row, counter_coa_id):
        """Was die Rechnung ``row`` auf dem Wartekonto ``counter_coa_id`` bucht (``_receivable_fields``). ``None``, wenn es nicht das Konto ihres Satzes (``OPEN_REVENUE_ACCOUNTS``) oder,
        bei Steuersatz je Position, einer ihrer Satzgruppen ist – oder wenn deren Positionen nicht zu den Summen passen."""
        (account_number,) = conn.execute('SELECT AccountNumber FROM ChartOfAccounts WHERE ID = ?', (counter_coa_id,)).fetchone()
        if not has_mixed_rates(row.get('MixedTaxRates')):
            expected, _name = self.OPEN_REVENUE_ACCOUNTS.get(self._tax_rate_key(row['TaxRate']), (None, None))
            return self._receivable_fields(row) if account_number == expected else None
        try:
            groups = self._mixed_groups(conn, row['ID'])
        except RateGroupsMismatch:
            return None
        for group in groups:
            if (self._group_waiting_entry(group.pct) or (None,))[0] == account_number:
                return self._receivable_fields(row, group)
        return None

    def check_receivable_change(self, conn, booking_id, fields):
        """Bevor Buchungsmaske oder Bank-Editor einen Satz schreiben (``fields`` wie bei ``update_booking_fields``), in der Transaktion von ``conn``: Ist er die Forderung einer Rechnung
        (``_receivable_of``), bleiben Datum, Betrag, Steuer, Konten, Währung und Beleg-Nr., wie sie sind – oder bekommen genau den Wert, den die Rechnung bucht: So lässt sich ein
        Satz zurückstellen, der nicht mehr passt. Alles andere ist :class:`ReceivableLocked`; Empfänger, Text, Kunde und Steuerdatum sind frei. Sonst ginge das Debitorenkonto
        nach der Zahlung nicht mehr auf, während die Rechnung als bezahlt dasteht."""
        receivable = self._receivable_of(conn, booking_id)
        if receivable is None:
            return
        names = ('date_booking', 'amount', 'tax_rate', 'tax_amount', 'coa_id', 'counter_coa_id', 'currency', 'document_number')
        row = conn.execute(f"SELECT {', '.join(self._BOOKING_FIELD_COLUMNS[name] for name in names)} FROM Bookings WHERE ID = ?", (booking_id,)).fetchone()
        for name, stored in zip(names, row):
            if name not in fields:
                continue
            if name in ('amount', 'tax_amount'):
                stored = _euro_or_raw(stored)
            right = receivable.booked.get(name, stored)
            if not any(_same_receivable_value(name, fields[name], value) for value in (stored, right)):
                raise ReceivableLocked(RECEIVABLE_LOCKED.format(what=receivable.what, source=receivable.source))

    def check_receivable_deletion(self, conn, booking_id):
        """Bevor ``delete_transaction`` diesen Satz löscht, in der Transaktion von ``conn``: Die Forderung einer Rechnung bleibt stehen (:class:`ReceivableLocked`), solange etwas an ihr hängt –
        Zahlungen buchen „… an Debitoren“ und „Wartekonto an …“ gegen sie, und eine Stornorechnung hat sie schon ausgeglichen; deren Gegenbuchung bleibt ebenso. Ohne beides darf sie
        gehen: Jede Zahlung bucht dann „Erlöskonto an Bank“."""
        receivable = self._receivable_of(conn, booking_id)
        if receivable is None:
            return
        if receivable.storno:
            sentence = RECEIVABLE_KEPT
        elif has_storno(conn, receivable.invoice_id):
            sentence = RECEIVABLE_KEPT_STORNO
        elif conn.execute('SELECT 1 FROM InvoicePayments WHERE InvoiceID = ?', (receivable.invoice_id,)).fetchone():
            sentence = RECEIVABLE_KEPT_PAID
        else:
            return
        raise ReceivableLocked(sentence.format(what=receivable.what))

    def _receivable_removal(self, conn, number):
        """Welche Forderungsbuchungen einer Rechnung darf die App entfernen? Nur die, die sie selbst
        gebucht hat (``_is_app_receivable``) und die an nichts hängt: keiner Bankbewegung zugeordnet. Alles
        andere gehört dem Nutzer oder einem Import und wird nie gelöscht.

        Returns ``(IDs der löschbaren, Klartext zur ersten nicht löschbaren oder None)`` –
        der Klartext ist der Grund, mit dem ein Zurückholen der Rechnung abgelehnt wird."""
        waiting_ids = self._waiting_coa_ids(conn)
        removable, reasons = [], []
        for booking_id, parent, source_group, _coa, counter in self._receivable_rows(conn, number):
            if source_group:
                reasons.append((0, REOPEN_IMPORTED_MESSAGE))
            elif parent is not None:
                reasons.append((1, REOPEN_ATTACHED_MESSAGE))
            elif not self._is_app_receivable(source_group, counter, waiting_ids):
                reasons.append((2, REOPEN_FOREIGN_MESSAGE))
            else:
                removable.append(booking_id)
        return removable, (min(reasons)[1] if reasons else None)

    def _drop_receivable(self, conn, invoice_id, number):
        """Die Forderungsbuchung einer Rechnung entfernen, in der Transaktion von ``conn`` – nur, solange
        nichts daran hängt (keine Zahlung) und nur eine, die die App selbst gebucht hat
        (``_receivable_removal``). Returns ``True``, wenn gelöscht wurde.

        Gehört die Rechnung zu einem Storno-Paar (sie hat eine Stornorechnung, oder sie ist eine), wird nie
        etwas entfernt: Die Forderung der Ursprungsrechnung und die Gegenbuchung der Stornorechnung bleiben
        stehen, was auch mit den Zahlungen geschieht."""
        if self._in_storno_pair(conn, invoice_id):
            return False
        if conn.execute('SELECT 1 FROM InvoicePayments WHERE InvoiceID = ?', (invoice_id,)).fetchone():
            return False
        removable, _ = self._receivable_removal(conn, number)
        self._delete_booking_rows(conn, removable)
        return bool(removable)

    @staticmethod
    def _in_storno_pair(conn, invoice_id):
        """Ist die Rechnung die Ursprungsrechnung einer Stornorechnung oder selbst eine Stornorechnung?"""
        if has_storno(conn, invoice_id):
            return True
        row = conn.execute('SELECT InvoiceKind FROM Invoices WHERE ID = ?', (invoice_id,)).fetchone()
        return row is not None and row[0] == STORNO_KIND

    def remove_receivable_booking(self, invoice_id):
        """Forderungsbuchung wieder entfernen (Rechnung zurück auf Entwurf, storniert von Hand).

        Nur solange nichts daran hängt: keine Zahlung auf der Rechnung und die Buchung keiner
        Bankbewegung zugeordnet – und nur eine, die die App selbst gebucht hat: eine importierte
        (``SourceGroup``) oder von Hand gebuchte bleibt immer stehen. Der Statuswechsel entfernt sie
        selbst in seiner Transaktion (``Database.set_invoice_status``); dieser Weg ist für alles andere.
        Bei einem Storno-Paar (Rechnung mit Stornorechnung oder die Stornorechnung selbst) entfernt er nichts.

        Returns: True, wenn gelöscht wurde.
        """
        with self.transaction() as tx:
            tx.conn.execute('BEGIN IMMEDIATE')
            row = invoice_row(tx.conn, invoice_id)
            return row is not None and self._drop_receivable(tx.conn, invoice_id, row['InvoiceNumber'])

    def _ensure_small_business_revenue_coa(self, number):
        """Das Kleinunternehmer-Erlöskonto ``number`` (4185 bis 2025, 4184 ab 2026; DATEV-SKR04) liefern; fehlt es
        (DB älter als der Seed-Eintrag), wird es als Standardkonto im
        dominanten Kontenrahmen nachgelegt – sonst hätten §19-/0%-Rechnungen
        kein Zielkonto. Legt in einer eigenen Verbindung an: nie innerhalb einer Transaktion."""
        return self._ensure_standard_coa(number, SMALL_BUSINESS_REVENUE_NAMES[number])

    def get_booking_allocations(self, booking_id):
        """Zahlungs-Zuordnungen einer Buchung.

        Returns: [(PaymentID, InvoiceID, InvoiceNumber, Amount€)]
        """
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT ip.ID, ip.InvoiceID, i.InvoiceNumber, ip.Amount
            FROM InvoicePayments ip
            JOIN Invoices i ON i.ID = ip.InvoiceID
            WHERE ip.BookingID = ?
            ORDER BY ip.ID
        ''', (booking_id,))
        rows = cursor.fetchall()
        conn.close()
        return [self._euro_row(r, 3) for r in rows]

    def invoice_numbers_by_booking(self):
        """``{ID der Buchung: [Rechnungsnummern]}`` aller Zuordnungen, je Rechnung einmal, in der Reihenfolge der Zuordnung – EINE Abfrage für die Liste der Buchungen."""
        numbers = {}
        with closing(self._get_connection()) as conn:
            for booking_id, number in conn.execute('''SELECT ip.BookingID, i.InvoiceNumber FROM InvoicePayments ip JOIN Invoices i ON i.ID = ip.InvoiceID
                                                        WHERE ip.BookingID IS NOT NULL GROUP BY ip.BookingID, ip.InvoiceID ORDER BY MIN(ip.ID)'''):
                numbers.setdefault(booking_id, []).append(str(number))
        return numbers

    def get_booking_unallocated_amount(self, booking_id):
        """Freier Rest einer Bankbewegung in Euro (Decimal, min. 0).

        Nur ein Zahlungseingang (Bankbewegung mit Betrag > 0) lässt sich einer Rechnung
        zuordnen; für alles andere ist der Rest 0. Frei ist, was weder zugeordnet noch bereits
        bankwirksam kontiert ist (``_booking_free_minor``) – eine schon als Erlös gebuchte
        Bewegung ist keine Rechnungszahlung mehr."""
        conn = self._get_connection()
        try:
            row = conn.execute('SELECT BookingType, Amount FROM Bookings WHERE ID = ?',
                               (booking_id,)).fetchone()
            if not row or row[0] != 'bank' or (row[1] or 0) <= 0:
                return Decimal(0)
            free = self._booking_free_minor(conn, booking_id,
                                            self._get_bank_coa_ids(conn.cursor()))
        finally:
            conn.close()
        return from_minor(free) if free > 0 else Decimal(0)

    def get_unallocated_bank_bookings(self, contact_id=None, contact_only=False,
                                      limit=20, amount=None):
        """Bank-Zahlungseingänge mit freiem Rest (``_free_minor_sql``; weniger, wo zu einer Zuordnung kein Satz passt: ``_movement_rests``).

        Kandidaten für die Verknüpfung mit offenen Rechnungen (Import-Fall,
        Über-/Sammelzahlungen). Bewegungen, deren freier Rest genau ``amount`` (Euro) ist, stehen
        vorn, dann die des Kontakts, danach Datum absteigend. contact_only=True filtert hart auf
        den Kontakt; ``limit=None``: alle.

        Returns: [(BookingID, DateBooking, RecipientClient, Contact_ID,
                   Amount€, Frei€)]
        """
        contact_filter = 'AND b.Contact_ID = ?' if contact_only and contact_id else ''
        params = [contact_id] if contact_filter else []
        conn = self._get_connection()
        cursor = conn.cursor()
        bank_coa_ids = self._get_bank_coa_ids(cursor)
        free_sql, free_params = self._free_minor_sql(bank_coa_ids)
        cursor.execute(f'''
            SELECT * FROM (
                SELECT b.ID, b.DateBooking, b.RecipientClient, b.Contact_ID,
                       b.Amount, {free_sql} AS FreeMinor
                FROM Bookings b
                WHERE b.BookingType = 'bank' AND b.Amount > 0 {contact_filter}
            )
            WHERE FreeMinor > 0
            ORDER BY CASE WHEN ? IS NOT NULL AND Contact_ID = ? THEN 0 ELSE 1 END,
                     DateBooking DESC, ID DESC
        ''', free_params + params + [contact_id, contact_id])
        rows, rests = cursor.fetchall(), self._movement_rests(conn, bank_coa_ids)
        conn.close()
        rows = [(*row[:5], min(row[5], rests[row[0]].free) if row[0] in rests else row[5]) for row in rows]
        rows = [row for row in rows if row[5] > 0]
        if amount is not None:
            rows.sort(key=lambda row: row[5] != to_minor(amount))                   # davor die mit genau diesem Betrag (stabil)
        return [self._euro_row(row, 4, 5) for row in rows[:limit]]

    def get_unallocated_outgoing_bookings(self, contact_id=None, contact_only=False,
                                          limit=20, amount=None):
        """Bank-Zahlungsausgänge mit freiem Rest (``_outgoing_free_minor``: der Rest rechnet über ``bank_effect`` wie die
        Split-Summe, ein Import-Spiegel auf dem Konto der Bewegung verbraucht sie) – die Kandidaten für die Erstattung
        einer Stornorechnung (``assign_storno_refund``) und die Auszahlung einer Gutschrift (``assign_payout``). Wie ``get_unallocated_bank_bookings``: Bewegungen mit genau dem freien Rest ``amount``
        stehen vorn, dann die des Kontakts, danach Datum absteigend; ``contact_only=True`` filtert hart auf den Kontakt. Der Aufwand wächst linear mit dem
        Bestand: Der freie Rest aller Ausgänge kommt aus wenigen gesammelten Abfragen, nicht je Bewegung eine.

        Returns: [(BookingID, DateBooking, RecipientClient, Contact_ID,
                   Amount€ (negativ), Frei€ (positiv))]
        """
        conn = self._get_connection()
        try:
            rows = self._outgoing_free_minor(conn, self._get_bank_coa_ids(conn.cursor()),
                                             contact_id=contact_id if contact_only and contact_id else None)
        finally:
            conn.close()
        rows = [row for row in rows if row[5] > 0]
        rows.sort(key=lambda row: (row[1] or '', row[0]), reverse=True)            # Datum absteigend, dann ID absteigend
        if contact_id is not None:
            rows.sort(key=lambda row: row[3] != contact_id)                         # die des Kontakts zuerst (stabil)
        if amount is not None:
            rows.sort(key=lambda row: row[5] != to_minor(amount))                   # davor die mit genau diesem Betrag (stabil)
        return [self._euro_row(row, 4, 5) for row in rows[:limit]]

    def get_open_items_for_contact(self, contact_id):
        """Offene Posten eines Kontakts für die Kontaktseite.

        Forderungen sind die versendeten Rechnungen (``PAYABLE_STATUSES``) mit Rest – eine
        Stornorechnung nie, eine offene Gutschrift (negatives Brutto) mit ihrem negativen Rest: Sie mindert den Saldo wie
        auf dem Debitorenkonto; ein Guthaben ist der freie Rest eines Zahlungseingangs des Kontakts oder
        das Guthaben eines Storno-Paares des Kontakts (Zahlungen auf die stornierte Rechnung,
        ``get_storno_credits_for_contact``): Beides steht auf dem Debitorenkonto im Haben. Nicht versendete
        (abgeschlossene) Rechnungen werden getrennt geführt und gehen nicht in den Saldo ein –
        sie stehen noch nicht in den Büchern.

        Returns dict:
          open_invoices:   [(ID, InvoiceNumber, InvoiceDate, Status, Offen€)]
          unsent_invoices: dasselbe für abgeschlossene, noch nicht versendete Rechnungen
          credits:         [(BookingID, DateBooking, RecipientClient, Contact_ID,
                             Amount€, Frei€)]  – nicht zugeordnete Zahlungs-Reste
          storno_credits:  [(ID der Stornorechnung, Nummer, Datum, ID der stornierten Rechnung, Nummer,
                             Guthaben€)]  – Guthaben aus stornierten Rechnungen, jüngstes zuerst
          saldo:           Forderungen (versendet) − Guthaben − Guthaben aus stornierten Rechnungen
                           (Euro-Decimal)
        """
        conn = self._get_connection()

        def invoices_with_status(statuses):
            marks = ','.join('?' * len(statuses))
            rows = conn.execute(f'''
                SELECT ID, InvoiceNumber, InvoiceDate, Status,
                       COALESCE(AmountDue, SumGross, 0)
                FROM Invoices
                WHERE CustomerId = ?
                  AND (DocumentType = 'invoice' OR DocumentType IS NULL)
                  AND InvoiceKind IS NOT 'storno'
                  AND Status IN ({marks})
                  AND (AmountDue IS NULL OR AmountDue > 0 OR (AmountDue < 0 AND SumGross < 0))
                ORDER BY InvoiceDate DESC, ID DESC
            ''', (contact_id, *statuses)).fetchall()
            return [self._euro_row(r, 4) for r in rows]

        open_invoices = invoices_with_status(PAYABLE_STATUSES)
        unsent_invoices = invoices_with_status(('finalized',))
        conn.close()
        credits = self.get_unallocated_bank_bookings(contact_id, contact_only=True, limit=None)      # alle: Der Saldo zählt sie
        storno_credits = self.get_storno_credits_for_contact(contact_id)
        saldo = (sum((r[4] for r in open_invoices), Decimal(0))
                 - sum((r[5] for r in credits), Decimal(0))
                 - sum((r[5] for r in storno_credits), Decimal(0)))
        return {'open_invoices': open_invoices, 'unsent_invoices': unsent_invoices,
                'credits': credits, 'storno_credits': storno_credits, 'saldo': saldo}
