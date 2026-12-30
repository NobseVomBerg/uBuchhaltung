# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Handgriffe, die nur Tests brauchen: je ein kurzer Aufruf des Bausteins, den auch die App nimmt.

Sie stehen hier und nicht in der App (``test_unused_code.py``): Dort sähen sie aus wie ein Weg, den die App geht."""
import xml.etree.ElementTree as ET
from contextlib import closing

import auth
from db.input_tax_dates import read_input_tax_dates
from export.cii_invoice import build_cii
from export.einvoice_model import build_einvoice
from export.xrechnung_invoice import XRechnungGenerator
from money import to_minor
from server import backup
from server.handlers import _plan_split_rows
from server.pages_miscellaneous import _fdb_bank_items


def password_ok(username, password, db_path=None):
    """Passt das Passwort? Ohne die Drosselung der Anmeldung (``auth.attempt_login``)."""
    return auth._password_matches(auth._user_row(username, db_path), password)


def backup_names(user_dir):
    return [entry.name for entry in backup.restorable_backups(user_dir)]


# ── Lesen ─────────────────────────────────────────────────────────────────────

def dashboard(db, date_from, date_to, account_ids=None):
    """``(Summen, Monate)`` des Dashboards für EINEN Zeitraum."""
    return db.get_dashboard_many([(date_from, date_to)], account_ids)[0]


def input_tax_dates(db):
    """``{Booking_ID: Datum}``: die gesetzten, lesbaren Vorsteuer-Daten."""
    with closing(db._get_connection()) as conn:
        return read_input_tax_dates(conn)


def omitted_transfer_rows(db):
    """Die IDs der Eingangs-Sätze, die der DATEV-Export weglässt, weil ihr Übertrag schon in einem Ausgangs-Satz steht."""
    with closing(db._get_connection()) as conn:
        return set(db._settle_stock(conn.cursor()).omitted)


def receivable_booking(db, invoice_id):
    """Die ID der (ersten) Forderungszeile einer Rechnung oder ``None``."""
    invoice = db.get_invoice_by_id(invoice_id)
    if not invoice:
        return None
    with closing(db._get_connection()) as conn:
        condition, params = db._receivable_sql(conn.cursor())
        row = conn.execute(f"SELECT ID FROM Bookings WHERE DocumentNumber = ? AND BookingType = 'entry' AND {condition} ORDER BY ID LIMIT 1", [invoice[1], *params]).fetchone()
    return row[0] if row else None


# ── Schreiben: ein Baustein in einer eigenen Transaktion ──────────────────────

def link_payment(db, invoice_id, booking_id, amount):
    """Eine Zuordnung ohne Buchungssätze, wie der WISO-Import sie schreibt (Betrag mit Vorzeichen)."""
    with db.transaction() as tx:
        tx.conn.execute('BEGIN IMMEDIATE')
        db._link_payment(tx.conn, invoice_id, booking_id, to_minor(amount))


def backfill(db, booking_id, **fields):
    """Leere Felder einer Buchung nachtragen."""
    with db.transaction() as tx:
        tx.conn.execute('BEGIN IMMEDIATE')
        logged = db._backfill_in(tx.conn, booking_id, **fields)
        if logged:
            tx.log.append(logged)


def remove_split_row(db, booking_id):
    """Die Zeile eines Satzes im Buchungssatz-Editor entfernen."""
    with db.transaction() as tx:
        tx.conn.execute('BEGIN IMMEDIATE')
        db._remove_split_row_in(tx, booking_id)


def write_split_rows(db, bank_id, planned):
    """Vorab geplante Sätze einer Bankbewegung schreiben – ohne in der Sperre zu planen, wie die Maske es tut (``save_bank_with_rows``)."""
    with db.transaction() as tx:
        tx.conn.execute('BEGIN IMMEDIATE')
        db._write_split_rows_in(tx, bank_id, planned)


def save_split_rows(db, bank_id, post_data, account_coa_id, date, date_tax, recipient, currency):
    """Die Sätze einer Bankbewegung aus dem Editor speichern, ohne die Bankzeile anzufassen."""
    db.save_bank_with_rows(bank_id, None, plan=lambda: _plan_split_rows(db, bank_id, post_data, account_coa_id, date, date_tax, recipient, currency))


# ── Dokumente ─────────────────────────────────────────────────────────────────

def generate_cii(invoice, items, db=None):
    """Das XML der E-Rechnung im PDF aus den Zeilen der Datenbank."""
    return build_cii(build_einvoice(db, invoice, items))


def generate_xrechnung(invoice, items, db=None):
    """Die XRechnung aus den Zeilen der Datenbank."""
    return XRechnungGenerator().generate_from_model(build_einvoice(db, invoice, items))


def einvoice_address(cii, ubl, seller=False):
    """Zusatzzeile, Straße, „PLZ Ort“ und im Ausland das Land des Käufers (``seller``: des Absenders) aus beiden E-Rechnungen – sie müssen dasselbe nennen, ohne leere Elemente."""
    ns = {'ram': 'urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100', 'cac': 'urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2',
          'cbc': 'urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2'}
    addresses = (ET.fromstring(cii).find(f".//ram:{'Seller' if seller else 'Buyer'}TradeParty/ram:PostalTradeAddress", ns),
                 ET.fromstring(ubl).find(f"cac:Accounting{'Supplier' if seller else 'Customer'}Party/cac:Party/cac:PostalAddress", ns))
    found = [[address.findtext(path, '', ns) for path in paths] for address, paths in zip(addresses, (
        ('ram:LineTwo', 'ram:LineOne', 'ram:PostcodeCode', 'ram:CityName', 'ram:CountryID'),
        ('cbc:AdditionalStreetName', 'cbc:StreetName', 'cbc:PostalZone', 'cbc:CityName', 'cac:Country/cbc:IdentificationCode')))]
    assert found[0] == found[1] and all(element.text for address in addresses for element in address.iter() if len(element) == 0)
    line, street, postal, city, country = found[0]
    return [text for text in (line, street, f'{postal} {city}'.strip(), '' if country == 'DE' else country) if text]


def einvoice_addresses(db, invoice_id):
    """``(Käufer, Absender)``, wie die E-Rechnung sie heute nennt (:func:`einvoice_address`)."""
    rows = db.get_invoice_by_id(invoice_id), db.get_invoice_items(invoice_id)
    documents = generate_cii(*rows, db=db), generate_xrechnung(*rows, db=db)
    return einvoice_address(*documents), einvoice_address(*documents, seller=True)


def fdb_bank_lines(result):
    """Was die Ergebnisseite des WISO-Imports zu den Bankbewegungen sagt, als HTML."""
    return ''.join(html for _kind, html in _fdb_bank_items(result))
