# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Eine erfundene WISO-Datenbank mit Buchungen, Kunden, Rechnungen und Kontoumsätzen – für die Tests des erneuten Imports.

``WisoFile`` sammelt die Sätze und schreibt sie mit ``write`` als Firebird-Datei (``tests/fdb_builder.py``); zwei Dateien desselben Bestands
entstehen aus zwei Aufrufen desselben Baus. ``run`` macht mit einer solchen Datei, was der Import über die Seite macht: Buchungen, Abgleich mit den
Bankbewegungen, Zahlungen der Rechnungen. Alle Namen, Nummern und Beträge sind erfunden.
"""
from tests.entry_form_helpers import query
from tests.fdb_builder import DATE, DOUBLE, BLOB, FdbBuilder, INT64, LONG, SHORT, TEXT, TIMESTAMP, VARYING, Column
from tests.wiso_bank_helpers import add_bank_tables, bank_tables

#: Kontenrahmen der Datei: SKR03-Nummer, SKR04-Nummer, Bezeichnung
CHART = ((8400, 4400, 'Erlöse 19 %'), (1200, 1800, 'Bank'), (1210, 1810, 'Zweitkonto'), (1360, 1460, 'Verrechnungskonto'),
         (4980, 6850, 'Betriebsbedarf'), (4930, 6815, 'Bürobedarf'), (1400, 1200, 'Forderungen'), (1593, 3280, 'Erlöse in Arbeit'))
#: Konten der Datei (SKR03) und das Sammelkonto der Debitoren
BANK, REVENUE, WAITING, SUPPLIES, DEBTORS = 1200, 8400, 1593, 4980, 10000
#: Für ``WisoFile.booking(group=…)``: Die Quelle nennt zu dem Satz keinen Vorgang
NO_GROUP = object()


class WisoFile:
    """Baukasten einer Datei. ``bank`` sind die Tabellen der Kontoumsätze (``lines``: die Umsätze, ``payments``: Paare aus Zahlung und Umsatz);
    ohne ``lines`` hat die Datei diese Tabellen nicht – so sieht der Bestand aus, den ein Import ohne Kontoumsätze geschrieben hat."""

    def __init__(self, accounts=(), lines=None, payments=(), country=None):
        builder = self._builder = FdbBuilder(page_size=16384)
        chart = builder.table('BAS_FINACC_PLAN', [
            Column('ID', LONG, 4), Column('SKR04', LONG, 4), Column('BOOKINGYEAR', SHORT, 2), Column('ACCOUNTTEXT', TEXT, 40)])
        for skr03, skr04, text in CHART:
            chart.add(ID=skr03, SKR04=skr04, BOOKINGYEAR=2026, ACCOUNTTEXT=text)
        self._bookings = builder.table('MOV_FINACC_ACCRECORDS', [
            Column('ID', LONG, 4), Column('ACCOUNTINGID', LONG, 4), Column('ACCOUNTING_DATE', TIMESTAMP, 8),
            Column('AMOUNTNET', INT64, 8, scale=-2), Column('AMOUNTGROSS', INT64, 8, scale=-2), Column('TAXRATE', INT64, 8, scale=-2),
            Column('ACCOUNTNO', LONG, 4), Column('CONTRA_ACCOUNTNO', LONG, 4), Column('ACCOUNTING_TEXT', TEXT, 60),
            Column('REFERENCENO', TEXT, 20), Column('INVID', LONG, 4), Column('PAYMENTID', LONG, 4)])
        builder.table('BAS_COMPANY', [Column('ID', LONG, 4), Column('NAME1', TEXT, 40), Column('COUNTRY', TEXT, 20)]).add(ID=1, NAME1='Mustermann IT', COUNTRY=country)
        self._customers = builder.table('BAS_CUSTOMERS', [Column('ID', LONG, 4), Column('CUSTNO', LONG, 4), Column('NAME1', TEXT, 40), Column('COUNTRY', TEXT, 20)])
        self._customers.add(ID=3, CUSTNO=9007, NAME1='Beispiel GmbH')
        self._invoices = builder.table('MOV_INVOICES', [
            Column('ID', LONG, 4), Column('INVNO', VARYING, 42), Column('INVDATE', TIMESTAMP, 8), Column('CUSTID', LONG, 4),
            Column('NAME1', TEXT, 40), Column('TOTALNET', DOUBLE, 8), Column('VAT1', DOUBLE, 8), Column('TOTALGROSS', DOUBLE, 8),
            Column('VAT1PERC', LONG, 4), Column('PAYSTATE', SHORT, 2), Column('SERVICEDATE', DATE, 4), Column('PAYDAYS', LONG, 4),
            Column('VAT2', DOUBLE, 8), Column('VAT2PERC', LONG, 4), Column('TEXT1', BLOB, 8, sub_type=1), Column('TEXT2', BLOB, 8, sub_type=1),
            Column('COUNTRY', TEXT, 20)])
        self._positions = builder.table('MOV_INVOICES_POSITIONS', [
            Column('ID', LONG, 4), Column('INVID', LONG, 4), Column('ORDPOSID', LONG, 4), Column('AMOUNT', DOUBLE, 8),
            Column('TOTAL', DOUBLE, 8), Column('POSID', SHORT, 2)])
        self._orders = builder.table('MOV_ORDERS_POSITIONS', [
            Column('ID', LONG, 4), Column('PRICENET', DOUBLE, 8), Column('UNITCODE', SHORT, 2), Column('ARTDESCR', BLOB, 8, sub_type=1)])
        self._bank = None if lines is None else bank_tables(accounts=accounts, lines=lines, payments=payments)
        self._number = 0

    def booking(self, account, counter, gross, text='Posten', group=None, day='2026-02-20', number=None, ref='', invoice=None, payment=None):
        """Ein Satz „Konto an Gegenkonto“ (SKR03). ``number``: seine Nummer in der Quelle, ``group``: der Vorgang (ohne Angabe ein eigener, ``NO_GROUP``: keiner),
        ``invoice``: seine Rechnung, ``payment``: seine Zahlung – über sie gehört er zu einem Kontoumsatz."""
        self._number = self._number + 1 if number is None else number
        group = {None: 500 + self._number, NO_GROUP: None}.get(group, group)
        self._bookings.add(ID=self._number, ACCOUNTINGID=group, ACCOUNTING_DATE=f'{day} 00:00:00',
                           AMOUNTGROSS=gross, ACCOUNTNO=account, CONTRA_ACCOUNTNO=counter, ACCOUNTING_TEXT=text, REFERENCENO=ref,
                           INVID=invoice, PAYMENTID=payment)
        return self

    def customer(self, id, number, name, **columns):
        """Ein weiterer Kunde (der erste hat die Nummer 9007 und heißt „Beispiel GmbH“, in der Quelle Satz 3)."""
        self._customers.add(ID=id, CUSTNO=number, NAME1=name, **columns)
        return self

    def invoice(self, id, number, gross=119.0, paystate=30, day='2026-01-10', text='Leistung', positions=1, **columns):
        """Eine Rechnung mit Positionen zu 19 %; ``paystate``: 10 offen, 20 teilweise bezahlt, 30 bezahlt, ``day=None``: ohne Datum. ``columns`` setzt
        Spalten der Rechnung selbst (``VAT2=7.0``)."""
        net = round(gross / 1.19, 2)
        values = dict(ID=id, INVNO=number, INVDATE=day and f'{day} 00:00:00', CUSTID=3, NAME1='Beispiel GmbH', TOTALNET=net,
                      VAT1=round(gross - net, 2), TOTALGROSS=gross, VAT1PERC=19, PAYSTATE=paystate)
        self._invoices.add(**{**values, **columns})
        for place in range(1, positions + 1):
            row = id * 100 + place - 1
            self._orders.add(ID=row, PRICENET=net / positions, UNITCODE=0, ARTDESCR=text)
            self._positions.add(ID=row, INVID=id, ORDPOSID=row, AMOUNT=1.0, TOTAL=net / positions, POSID=place)
        return self

    def write(self, path):
        if self._bank is not None:
            add_bank_tables(self._builder, self._bank)
        return self._builder.write(str(path))


def run(db, path, today='2026-06-30', **kwargs):
    """Ein Import wie über die Seite *Daten*: ``(Ergebnis der Buchungen, Ergebnis der Zahlungen)``."""
    result = db.import_wiso_fdb(str(path), today=today, **kwargs)
    assert not result['errors'], result['errors']
    db.link_bank_to_entries()
    payments = db.link_wiso_invoice_payments(str(path))
    assert not payments['errors'], payments['errors']
    return result, payments


def payments_of(db, number):
    """Die Zahlungen einer Rechnung nach ID: ``[(Buchung, Betrag in Minor Units, Buchungsart)]``."""
    return query(db, "SELECT p.BookingID, p.Amount, b.BookingType FROM InvoicePayments p JOIN Invoices i ON i.ID = p.InvoiceID "
                     "LEFT JOIN Bookings b ON b.ID = p.BookingID WHERE i.InvoiceNumber = ? ORDER BY p.ID", (number,))


def open_amount(db, number):
    """Der offene Betrag einer Rechnung in Minor Units."""
    return query(db, 'SELECT AmountDue FROM Invoices WHERE InvoiceNumber = ?', (number,))[0][0]


def entry_id(db, text):
    """Die ID des einen Buchungssatzes mit diesem Text."""
    (row,) = query(db, "SELECT ID FROM Bookings WHERE BookingType = 'entry' AND Text = ?", (text,))
    return row[0]


def parent_of(db, booking_id):
    return query(db, 'SELECT ParentBooking_ID FROM Bookings WHERE ID = ?', (booking_id,))[0][0]


def movements(db):
    """Die Bankbewegungen nach ID: ``[(ID, Tag, Betrag in Minor Units)]``."""
    return query(db, "SELECT ID, DateBooking, Amount FROM Bookings WHERE BookingType = 'bank' ORDER BY ID")
