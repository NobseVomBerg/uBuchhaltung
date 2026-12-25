# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Zahlungsziel, Zahlungshinweis und vorgewähltes Bankkonto einer Rechnung: EINE Stelle für Maske, Umwandlung, PDF und E-Rechnung.

``Invoices.PaymentTerms`` kennt drei Fälle: Ein Text gilt, wie er dasteht. Ein leerer Text heißt „kein Zahlungshinweis“. ``NULL`` heißt „nichts festgelegt“
(etwa eine importierte Rechnung) – dann gilt der Standardtext mit den Tagen zwischen Rechnungsdatum und Fälligkeit, solange es etwas zu zahlen gibt. Wer den
Zahlungshinweis zeigt, druckt oder in die E-Rechnung schreibt, fragt :func:`payment_text`; so nennen Maske und Dokument denselben.
"""
import datetime

from .accounts import iban_key, valid_iban
from .invoice_lock import bank_snapshot

#: Das Zahlungsziel in Tagen, solange keines festgelegt ist
DEFAULT_PAYMENT_DAYS = 14

# Der Standardtext in den Fassungen, die auch das Skript der Maske braucht (``payment_text_templates``). Mit Skonto nennt er weder Abzug noch Frist: Beides sagt
# dann ein eigener Satz des Dokuments, und „ohne jeden Abzug“ widerspräche ihm
_START = 'Bitte überweisen Sie den Gesamtbetrag ohne jeden Abzug unter Angabe der Rechnungsnummer '
_END = ' auf das unten angegebene Konto. Vielen Dank.'
_TEMPLATES = {
    'now': _START + 'sofort' + _END,
    'one': _START + 'innerhalb von 1 Tag ab Rechnungsdatum' + _END,
    'many': _START + 'innerhalb von {days} Tagen ab Rechnungsdatum' + _END,
    'skonto': 'Bitte überweisen Sie den Betrag unter Angabe der Rechnungsnummer auf das unten angegebene Konto. Vielen Dank.',
}


def payment_text_templates():
    """Die Fassungen des Standardtexts für das Skript der Maske: ``now`` (Zahlungsziel 0), ``one`` (1 Tag), ``many`` (``{days}`` ist die Zahl der Tage) und
    ``skonto``. Das Skript setzt sie nach derselben Regel ein wie :func:`standard_payment_text`."""
    return dict(_TEMPLATES)


def standard_payment_text(days=DEFAULT_PAYMENT_DAYS, skonto=False):
    """Der Standardtext zu einem Zahlungsziel von ``days`` Tagen; mit ``skonto`` die Fassung ohne Frist."""
    if skonto:
        return _TEMPLATES['skonto']
    if days <= 0:
        return _TEMPLATES['now']
    return _TEMPLATES['one'] if days == 1 else _TEMPLATES['many'].replace('{days}', str(days))


def _day(value):
    try:
        return datetime.date.fromisoformat(str(value or '')[:10])
    except ValueError:
        return None


def payment_days(invoice_date, due_date):
    """Das Zahlungsziel einer Rechnung: die Tage vom Rechnungsdatum bis zur Fälligkeit – ``None``, wenn eines von beiden fehlt oder kein Tag ist."""
    start, due = _day(invoice_date), _day(due_date)
    return None if start is None or due is None else (due - start).days


def payment_text(stored, invoice_date, due_date, gross, skonto=False):
    """Der Zahlungshinweis einer Rechnung: ``stored`` (``Invoices.PaymentTerms``), wie er dasteht – auch leer; bei ``None`` der Standardtext zu ihrem Zahlungsziel.
    Ein Beleg über höchstens 0 (``gross``: Gutschrift, 0-€-Rechnung) hat keinen: Dort gibt es nichts zu überweisen."""
    if stored is not None:
        return str(stored)
    if gross is not None and gross <= 0:
        return ''
    days = payment_days(invoice_date, due_date)
    return standard_payment_text(DEFAULT_PAYMENT_DAYS if days is None else days, skonto)


def default_bank_account(accounts):
    """Das Bankkonto einer neuen Rechnung: das einzige mit IBAN (Zeile aus ``Accounts``) – ``None``, wenn es keines oder mehrere gibt; dann wählt der Nutzer.
    Eine Kasse zählt nie."""
    candidates = [account for account in accounts if not account[6] and valid_iban(iban_key(account[3]))]
    return candidates[0] if len(candidates) == 1 else None


def new_invoice_payment(accounts, invoice_date):
    """Die Zahlungsangaben einer Rechnung vom ``invoice_date`` (ISO-Datum), die niemand in der Maske ausgefüllt hat (Angebot → Rechnung): was die
    Maske einer neuen Rechnung vorbelegt – Fälligkeit, Zahlungshinweis und Bankkonto. Schlüssel wie bei ``insert_invoice``."""
    due_date = (datetime.date.fromisoformat(invoice_date) + datetime.timedelta(days=DEFAULT_PAYMENT_DAYS)).isoformat()
    account = default_bank_account(accounts)
    return {'payment_due_date': due_date, 'payment_terms': standard_payment_text(),
            'bank_account_id': account[0] if account else None, **bank_snapshot(account)}
