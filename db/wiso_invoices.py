# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Rechnungen und Kunden der WISO-Datenbank: was die App führen kann und was dem Nutzer zu sagen ist – rein, ohne Datenbankzugriff und ohne Uhr.

Die App führt eine Rechnung unter ihrer Nummer und einen Kunden unter seiner Kundennummer; daran erkennt ein weiterer Import sie wieder. Was keine eigene
Nummer hat – oder als Rechnung kein Datum –, legt er nicht an. Nichts davon bleibt ungesagt: Jeder ausgelassene Beleg und jeder ausgelassene Kunde steht
mit seinem Grund im Ergebnis, ebenso, was unter derselben Nummer in der App anders steht. Geschrieben wird in ``WisoFdbImportMixin``
(``_insert_wiso_customers``, ``_insert_wiso_invoices``).
"""
import datetime

from db.countries import COUNTRIES
from db.euer import german_date
from money import format_de, is_amount, to_minor

#: Eine Rechnung, die sich nicht speichern ließ (der volle Fehler steht im Server-Log)
INVOICE_FAILED = 'ließ sich nicht speichern – Einzelheiten stehen im Server-Log'
#: Eine Rechnung mit einem Betrag, einer Menge oder einem Steuersatz, der keiner ist (nicht endlich, ab einer Billion)
INVOICE_UNREADABLE = 'enthält Zahlen, die sich nicht lesen lassen'


def _described(date, gross):
    """„vom 20.01.2026 über 595,00 €“; ``gross`` in Minor Units, ``None`` ohne lesbaren Betrag."""
    return (f'vom {german_date(date)}' if date else 'ohne Datum') + (f' über {format_de(gross)} €' if gross is not None else '')


def gross_minor(invoice):
    """Der Bruttobetrag einer Rechnung der Datei in Minor Units oder ``None``, wenn er kein Betrag ist."""
    return to_minor(invoice.sum_gross or 0) if is_amount(invoice.sum_gross or 0) else None


def readable_amounts(invoice):
    """Sind alle Beträge, Mengen und Steuersätze der Rechnung und ihrer Positionen Zahlen, mit denen sich rechnen lässt?"""
    return all(is_amount(value or 0) for value in (invoice.sum_net, invoice.tax_amount, invoice.sum_gross, invoice.tax_rate, *(
        value for item in invoice.items for value in (item.quantity, item.price_per_unit, item.total_net, item.tax_rate))))


def invoice_label(invoice):
    """So nennt das Ergebnis eine Rechnung der Datei: „Rechnung 2026001 vom 20.01.2026 über 595,00 € (Beispiel GmbH)“ – was fehlt, steht als „ohne …“ da."""
    name = invoice.buyer_name or invoice.buyer_company
    return (f'Rechnung {invoice.number or "ohne Nummer"} {_described(invoice.date, gross_minor(invoice))}' + (f' ({name})' if name else ''))


def invoice_twice(invoice, first):
    """Zwei Rechnungen der Datei tragen dieselbe Nummer: Die App führt nur die erste."""
    return f'{invoice_label(invoice)}: Die Nummer trägt in der Datenbank auch die {_described(first.date, gross_minor(first))}, die App führt je Nummer nur eine.'


def invoice_other_in_app(invoice, date, gross, has_items):
    """Steht unter der Nummer in der App ein anderes Datum, ein anderer Bruttobetrag (``gross`` in Minor Units) oder eine Rechnung ohne Positionen
    (``has_items``), obwohl die Datei welche führt? Der Satz dazu, sonst ``''``."""
    if (date, gross) != (invoice.date, gross_minor(invoice)):
        return f'Rechnung {invoice.number}: in der App {_described(date, gross)}, in der Datenbank {_described(invoice.date, gross_minor(invoice))}'
    return f'Rechnung {invoice.number}: in der App ohne Positionen' if invoice.items and not has_items else ''


def country_unknown(label, country):
    """Der Satz zu einem Land, das die App nicht kennt und deshalb übernimmt, wie es in der Datei steht; sonst ``''``."""
    return f'{label}: „{country}“' if country not in COUNTRIES else ''


def due_date(invoice):
    """``(Fälligkeit als ISO-Datum oder None, Hinweis oder '')`` aus Rechnungsdatum und Zahlungsziel. Ein Ziel, das keinen Tag ab der Rechnung ergibt
    (negativ, jenseits des Jahres 9999), gilt nicht: Die Fälligkeit bleibt leer, und der Hinweis nennt es."""
    days = invoice.payment_days
    if not days:
        return None, ''
    try:
        if days > 0:
            return (datetime.date.fromisoformat(invoice.date) + datetime.timedelta(days=days)).isoformat(), ''
    except OverflowError:
        pass
    return None, f'Zahlungsziel {days} Tage ergibt keinen Tag – ohne Fälligkeit übernommen'


def invoice_fields(invoice, company, own_company_id, bank, customer_id, due):
    """Die Felder für ``insert_invoice``. Der Absender steht in WISO nur einmal (``company``, die Firmenstammdaten) und wird als Momentaufnahme in die
    Rechnung geschrieben – so hält es auch die Rechnungsmaske. ``bank``: ``(ID, Bank, IBAN, BIC)`` des Geschäftskontos oder ``None``."""
    bank = bank or (None,) * 4
    return {
        'invoice_number': invoice.number, 'invoice_date': invoice.date, 'own_company_id': own_company_id,
        'seller_name': (company.name if company else '') or 'unbekannt', 'seller_company': (company.company if company else '') or 'unbekannt',
        'seller_street': company.street if company else '', 'seller_postal_code': company.postal_code if company else '',
        'seller_city': company.city if company else '', 'seller_country': company.country if company else 'DE',
        'seller_vat_id': company.vat_id if company else '', 'seller_email': company.email if company else '',
        'seller_phone': company.phone if company else '',
        'customer_id': customer_id, 'buyer_name': invoice.buyer_name or 'unbekannt', 'buyer_company': invoice.buyer_company or '',
        'buyer_street': invoice.buyer_street, 'buyer_postal_code': invoice.buyer_postal_code, 'buyer_city': invoice.buyer_city,
        'buyer_country': invoice.buyer_country,
        'delivery_date': invoice.delivery_date, 'payment_due_date': due,
        'bank_account_id': bank[0], 'bank_name': bank[1], 'bank_iban': bank[2], 'bank_bic': bank[3],
        'tax_rate': invoice.tax_rate, 'sum_net': invoice.sum_net, 'tax_amount': invoice.tax_amount, 'sum_gross': invoice.sum_gross,
        'amount_due': 0 if invoice.status == 'paid' else invoice.sum_gross,       # bezahlt heißt: nichts mehr offen
        'status': invoice.status, 'intro_text': invoice.intro_text or None, 'closing_text': invoice.closing_text or None,
    }


def item_fields(invoice, item, invoice_id):
    """Die Felder einer Position für ``insert_invoice_item``."""
    return {'invoice_id': invoice_id, 'position': item.position, 'description': item.description or '(ohne Bezeichnung)', 'quantity': item.quantity,
            'unit': item.unit, 'price_per_unit': item.price_per_unit, 'total_net': item.total_net,
            'tax_rate': item.tax_rate if item.tax_rate is not None else invoice.tax_rate}


def customer_name(customer):
    return customer.display_name or customer.company_name or '(ohne Namen)'


def customer_without_number(customer):
    return f'{customer_name(customer)}: ohne Kundennummer'


def customer_twice(customer, number, first):
    """Zwei Kunden der Datei tragen dieselbe Nummer: Die App führt nur den ersten."""
    return f'{customer_name(customer)}: Die Kundennummer {number} trägt in der Datenbank auch „{customer_name(first)}“'


def customer_other_in_app(customer, number, name):
    """Heißt der Kontakt mit dieser Kundennummer in der App (``name``) anders als der Kunde der Datei? Der Satz dazu, sonst ``''``."""
    here, there = ' '.join((name or '').split()), ' '.join((customer.display_name or '').split())
    if here.casefold() == there.casefold():
        return ''
    return f'Kundennummer {number}: in der App „{here}“, in der Datenbank „{there}“'
