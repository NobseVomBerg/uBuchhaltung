# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Hilfen der Tests der Kontoumsätze einer WISO-Datenbank: die Tabellen dazu in eine synthetische Datenbank schreiben.

``entry_form_helpers.wiso_database(..., bank=bank_tables(...))`` legt neben den Buchungen die Tabellen der Kontoumsätze an
(``MOV_BANKINGPAYMENTS``, ``MOV_PAYMENTS``, ``BAS_CUSTOMERS_BANKACCOUNTS``, ``SUP_GRIDCATEGORIES``), und die Tabelle der Buchungen trägt die
Spalte ``PAYMENTID``. Alle Namen, IBANs und Beträge sind erfunden.
"""
from tests.fdb_builder import Column, DOUBLE, LONG, TIMESTAMP, VARYING

DATE_LENGTH = {TIMESTAMP: 8, VARYING: 32, LONG: 4}
T_LINES, T_PAYMENTS, T_ACCOUNTS, T_CATEGORIES = 'MOV_BANKINGPAYMENTS', 'MOV_PAYMENTS', 'BAS_CUSTOMERS_BANKACCOUNTS', 'SUP_GRIDCATEGORIES'

IBAN = 'DE00000000000000000001'
IBAN_2 = 'DE00000000000000000002'


def account(source_id, number, label='Hauptkonto', bank_name='Testbank', iban=IBAN, bic='TESTDE00XXX'):
    """Ein Konto der Quelle (``number``: das Sachkonto in der Nummerierung der Quelle, SKR03; ``None`` und 0 sind kein eigenes Konto)."""
    return dict(ID=source_id, FINANCIALACCOUNT=number, LABEL=label, BANKNAME=bank_name, IBAN=iban, BIC=bic)


def line(source_id, account_id=1, amount=-10.0, day='2026-01-05 00:00:00', text='Verwendungszweck', recipient='Empfänger A', recipient_account='DE00000000000000000099',
         currency='EUR', category=None):
    """Ein Kontoumsatz der Quelle (``account_id``: die Nummer des Kontos in ``BAS_CUSTOMERS_BANKACCOUNTS``)."""
    return dict(ID=source_id, BANKACCOUNT=account_id, AMOUNT=amount, BOOKINGDATE=day, PAYMENTTEXT=text, RECIEVERNAME=recipient,
                RECIEVERBANKACCOUNT=recipient_account, CURRENCY=currency, GRIDCATEGORY=category)


def bank_tables(accounts=(), lines=(), payments=(), categories=(), skip=(), drop=None, date_type=TIMESTAMP):
    """Beschreibung der Tabellen: ``payments`` sind Paare ``(Zahlung, Umsatz)`` – optional mit Steuerschlüssel und Notiz der Zahlung: ``(Zahlung, Umsatz, TAXKEYNO, NOTES)`` –, ``categories`` Paare ``(Nummer, Bezeichnung)``;
    ``skip``: Tabellen, die fehlen; ``drop``: ``{Tabelle: [Spalten]}``, die fehlen; ``date_type``: Typ der Spalte ``BOOKINGDATE``."""
    return dict(accounts=list(accounts), lines=list(lines), payments=list(payments), categories=list(categories), skip=set(skip),
                drop={key: set(value) for key, value in (drop or {}).items()}, date_type=date_type)


def add_bank_tables(builder, bank):
    """Die Tabellen von ``bank`` (``bank_tables``) in den ``FdbBuilder`` schreiben."""
    drop = bank['drop']

    def make(name, columns, rows):
        if name in bank['skip']:
            return
        kept = [column for column in columns if column.name not in drop.get(name, ())]
        table = builder.table(name, kept)
        for row in rows:
            table.add(**row)

    make(T_ACCOUNTS, [Column('ID', LONG, 4), Column('FINANCIALACCOUNT', LONG, 4), Column('LABEL', VARYING, 252), Column('BANKNAME', VARYING, 252),
                      Column('IBAN', VARYING, 60), Column('BIC', VARYING, 30)], bank['accounts'])
    make(T_LINES, [Column('ID', LONG, 4), Column('BOOKINGDATE', bank['date_type'], DATE_LENGTH[bank['date_type']]),
                   Column('AMOUNT', DOUBLE, 8), Column('BANKACCOUNT', LONG, 4), Column('CURRENCY', VARYING, 12),
                   Column('PAYMENTTEXT', VARYING, 2600), Column('RECIEVERNAME', VARYING, 2600), Column('RECIEVERBANKACCOUNT', VARYING, 100),
                   Column('GRIDCATEGORY', LONG, 4)], bank['lines'])
    # Ein Eintrag von ``payments`` darf als dritten und vierten Wert den Steuerschlüssel (``TAXKEYNO``) und die Notiz (``NOTES``) der Zahlung nennen;
    # nur dann haben die Zahlungen diese Spalten.
    keyed = any(len(entry) > 2 for entry in bank['payments'])
    make(T_PAYMENTS, [Column('ID', LONG, 4), Column('BANKINGPAYMENTID', LONG, 4)]
         + ([Column('TAXKEYNO', LONG, 4), Column('NOTES', VARYING, 2600)] if keyed else []),
         [dict(ID=payment, BANKINGPAYMENTID=movement, **(dict(zip(('TAXKEYNO', 'NOTES'), rest)) if rest else {}))
          for payment, movement, *rest in bank['payments']])
    make(T_CATEGORIES, [Column('ID', LONG, 4), Column('LABEL', VARYING, 252)], [dict(ID=number, LABEL=label) for number, label in bank['categories']])
