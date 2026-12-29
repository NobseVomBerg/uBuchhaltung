# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""todo #1: Vorschlagsfunktion für noch nicht kontierte Buchungen.

Der Vorschlag liest die Historie desselben Empfängers, füllt SKR-Konto und
Steuersatz und schlägt die nächste Beleg-Nr. vor – ohne zu speichern. War die
Vorlage ein Split, kommen alle Teilbuchungen mit.
"""
import contextlib
import json
import sqlite3
from decimal import Decimal

import pytest

import userctx
from db import numbering
from server.handlers import SUGGEST_ONLY_INVOICES, handle_add_transaction, handle_transaction_suggest, link_booking_to_invoice_capped
from server.pages_transactions import PageTransactions
from tests.dom_helpers import calls
from tests.invoice_world import build_world, make_invoice, set_invoice_status


def _bank_account(db, name='Vorschlag-Bank', skr=1800):
    db.insert_account(name, 'Owner', 'DE00VOR', 'BIC', 'Bank',
                      is_cash=0, skr_account=skr)
    return [a for a in db.fetch_accounts() if a[1] == name][0][0]


def _suggest(db, booking_id=0, recipient=None):
    qs = {'id': [str(booking_id)]}
    if recipient is not None:
        qs['recipient'] = [recipient]
    status, body = handle_transaction_suggest(db, qs)
    assert status == 200
    return json.loads(body)


# ── Nummernkreis: ansehen ohne verbrauchen ───────────────────────────────────

def test_peek_does_not_consume(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 7, 'Firma')
    first, range_id = tmp_db.peek_next_number('receipt_company', 2026)
    assert first == '26F008'
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F008'

    assert tmp_db.consume_number(range_id, '26F008') is True
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F009'


def test_consume_ignores_a_different_number(tmp_db):
    """Hat der Nutzer die Nummer überschrieben, bleibt der Zähler stehen."""
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 3)
    _, range_id = tmp_db.peek_next_number('receipt_company', 2026)
    assert tmp_db.consume_number(range_id, 'EIGENE-NR') is False
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F004'


def test_consume_lifts_the_counter_to_a_higher_number_of_the_template_but_never_lowers_it(tmp_db):
    """Seit das Löschen eines Belegs den Zähler zurücknehmen kann, kann eine gespeicherte Nummer über dem Zähler stehen: Das Speichern hebt ihn dann
    auf sie (sonst vergäbe der nächste Upload sie noch einmal) – nie nach unten."""
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 7, 'Firma')
    _, range_id = tmp_db.peek_next_number('receipt_company', 2026)
    assert tmp_db.consume_number(range_id, '26F010') is True                       # eine höhere als die nächste
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F011'
    assert tmp_db.consume_number(range_id, '26F010') is False                      # gleich dem Zähler
    assert tmp_db.consume_number(range_id, '26F003') is False                      # darunter
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F011'


@pytest.mark.parametrize('number', ['EIGENE-NR', '25F020', '26G020', '26F020_X', '26F2', '26F', '', None, ' ', '26F-20', 'x26F020'])
def test_consume_leaves_the_counter_for_a_number_that_does_not_fit_the_template(tmp_db, number):
    """Jahr, Buchstabe, Zusatz und eine Zahl mit mindestens drei Stellen müssen zur Vorlage ``{yy}{l}{nnn}{s}`` des Kreises passen."""
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 7, 'Firma')
    _, range_id = tmp_db.peek_next_number('receipt_company', 2026)
    assert tmp_db.consume_number(range_id, number) is False
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F008'


def test_consume_never_takes_a_number_above_the_maximum(tmp_db):
    """Größer als ``MAX_RUNNING`` wird eine laufende Nummer nie gewertet – auch keine, die kein 64-Bit-Zähler fasste, und keine mit mehr
    Ziffern, als Python in eine Zahl wandelt; der Zähler bleibt, und es gibt keinen Fehler."""
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 7, 'Firma')
    _, range_id = tmp_db.peek_next_number('receipt_company', 2026)
    for number in ('26F1000000000', '26F9223372036854775807', '26F' + '9' * 25, '26F' + '9' * 5000):
        assert tmp_db.consume_number(range_id, number) is False
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F008'
    assert tmp_db.consume_number(range_id, '26F999999999') is True                 # genau die Grenze zählt noch
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F1000000000'


def test_consume_ignores_a_template_without_a_counter_and_an_unknown_range(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 7, 'Firma', number_format='{yy}{l}')
    range_id = tmp_db.fetch_number_ranges('receipt_company')[0][0]
    assert tmp_db.consume_number(range_id, '26F') is False
    assert tmp_db.consume_number(99999, '26F020') is False


def test_consume_counts_from_zero_when_the_counter_is_empty(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 0, 'Firma')
    range_id = tmp_db.fetch_number_ranges('receipt_company')[0][0]
    with contextlib.closing(sqlite3.connect(tmp_db.db_name)) as con:
        con.execute('UPDATE NumberRanges SET CurrentNumber = NULL')
        con.commit()
    assert tmp_db.consume_number(range_id, '26F002') is True
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F003'


def test_peek_honours_number_format(tmp_db):
    """Die frühere Handrechnung der Belegseite ignorierte das Format."""
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '_X', 0, '',
                               number_format='{yyyy}-{l}{nn}{s}')
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '2026-F01_X'


def test_peek_without_range(tmp_db, monkeypatch):
    """Ohne jeden Kreis ist der Vorschlag die erste Nummer des Kreises, den das Speichern anlegt – die Kennung ist ``new:<JJJJ>`` statt einer ID
    und trägt das Jahr. Das Jahr gilt wie ein Belegjahr: ab 1900, höchstens das laufende – alles andere ist das laufende."""
    monkeypatch.setattr(numbering, '_current_year', lambda: 2026)
    assert tmp_db.peek_next_number('receipt_company', 2026) == ('26B001', 'new:2026')
    for year in (None, 0, 202, 1899, 2062, 99999):
        assert tmp_db.peek_next_number('receipt_company', year) == ('26B001', 'new:2026'), year
    assert tmp_db.fetch_number_ranges('receipt_company') == []


# ── Historie: Kontierung des gleichen Empfängers ─────────────────────────────

def test_suggestion_reuses_last_account_and_tax(tmp_db):
    coa = tmp_db.get_coa_id_by_account_number(6805)
    tmp_db.insert_booking('2026-01-15', -29.99, coa_id=coa,
                          recipient_client='O2 Germany GmbH', tax_rate=0.19,
                          tax_amount=-4.79, booking_type='entry')
    offen = tmp_db.insert_booking('2026-02-15', -29.99,
                                  recipient_client='O2 Germany GmbH',
                                  booking_type='entry')

    d = _suggest(tmp_db, offen)
    assert d['ok'] and not d['is_split']
    assert d['rows'][0]['coa_id'] == coa
    assert d['rows'][0]['tax_rate'] == '19'
    assert d['source_date'] == '2026-01-15'


def test_the_text_of_a_row_comes_in_one_line(tmp_db):
    """Das Feld einer Zeile nimmt keinen Umbruch an."""
    bank = tmp_db.insert_booking('2026-01-10', -20.00, account_id=_bank_account(tmp_db), booking_type='bank', recipient_client='Laden Nord', text='Zahlung')
    for text in ('Papier\nA4', 'Tinte'):
        tmp_db.insert_booking('2026-01-10', -10.00, booking_type='entry', parent_booking_id=bank, recipient_client='Laden Nord', text=text,
                              coa_id=tmp_db.get_coa_id_by_account_number(6815), counter_coa_id=tmp_db.get_coa_id_by_account_number(1800))
    assert [row['text'] for row in _suggest(tmp_db, recipient='Laden Nord')['rows']] == ['Papier A4', 'Tinte']


def test_suggestion_matches_similar_recipient(tmp_db):
    """Kontoauszüge schreiben denselben Partner selten zweimal gleich."""
    coa = tmp_db.get_coa_id_by_account_number(6805)
    tmp_db.insert_booking('2026-01-15', -29.99, coa_id=coa,
                          recipient_client='Telefonica Germany GmbH & Co. OHG',
                          booking_type='entry')
    offen = tmp_db.insert_booking('2026-02-15', -29.99,
                                  recipient_client='TELEFONICA GERMANY',
                                  booking_type='entry')

    d = _suggest(tmp_db, offen)
    assert d['rows'][0]['coa_id'] == coa


@pytest.mark.parametrize('stored, asked', [
    ('MÜLLER BÜROBEDARF', 'MÜLLER BÜROBEDARF'), ('Bäckerei Özdemir', 'BÄCKEREI  ÖZDEMIR'), ('ÄÖÜ-Dienst', 'äöü-dienst'), ('Straßenbau Groß', 'STRASSENBAU GROSS'),
    ('K7 Germany GmbH', 'K7 GERMANY'), ('Nordfunk Germany GmbH & Co. OHG', 'Nordfunk Deutschland GmbH'),               # Rechtsform und Land unterscheiden nicht
    ('Nordversand EU S.a.r.l.', 'NORDVERSAND PAYMENTS EUROPE S.C.A.'), ('Stadtwerke Musterstadt GmbH', 'Musterstadt Stadtwerke'),
    ('Hof_Filiale 12', 'Hof Filiale'), ('3&4 Funk GmbH', '3&4 FUNK')])
def test_suggestion_finds_the_same_partner_in_another_spelling(tmp_db, stored, asked):
    coa = tmp_db.get_coa_id_by_account_number(6805)
    tmp_db.insert_booking('2026-01-15', -29.99, coa_id=coa, recipient_client=stored, booking_type='entry')
    assert [r['coa_id'] for r in _suggest(tmp_db, 0, asked)['rows']] == [coa]


@pytest.mark.parametrize('stored, asked', [
    ('Tischlerei Holzwurm GmbH', 'K7 GmbH'), ('Tischlerei Holzwurm GmbH', 'XY GmbH'), ('Tischlerei Holzwurm GmbH', '____'), ('Tischlerei Holzwurm GmbH', '%'),
    ('Tischlerei Holzwurm GmbH', 'GmbH'), ('Deutsche Nordfunk AG', 'Deutsche Schiene AG'), ('Finanzamt Musterstadt', 'Kiosk Musterstadt'),
    ('Hofbank', 'Hof Filiale'), ('2026 Messe', '2026 Hotel'), ('2026 Messe', '2026'), ('Kiosk 3', '3&3'), ('Funk Nord', '3&4 Funk')])
def test_suggestion_does_not_take_another_partner_for_a_shared_word(tmp_db, stored, asked):
    """Rechtsform, Land, Ort, Zahlen und Platzhalter machen aus zwei Empfängern nicht einen."""
    tmp_db.insert_booking('2026-01-15', -29.99, coa_id=tmp_db.get_coa_id_by_account_number(6805), recipient_client=stored, booking_type='entry')
    assert _suggest(tmp_db, 0, asked)['rows'] == []


@pytest.mark.parametrize('stored, asked, similar', [
    ('Firma Meier', 'Firma Schulze', True), ('Praxis Dr. Meier', 'Praxis Dr. Schulze', True), ('Nordversand EU', 'Nordversand Payments', True),
    ('Firma Meier', 'FIRMA  MEIER', False), ('Meier Bau', 'Meier Bau GmbH Musterstadt', False)])
def test_a_name_that_shares_only_the_first_word_is_marked_as_similar(tmp_db, stored, asked, similar):
    """Dasselbe erste Wort kann derselbe Partner sein oder ein anderer: Das entscheidet der Nutzer, die Maske fragt."""
    tmp_db.insert_booking('2026-01-15', -29.99, coa_id=tmp_db.get_coa_id_by_account_number(6805), recipient_client=stored, booking_type='entry')
    answer = _suggest(tmp_db, 0, asked)
    assert (answer['similar'], answer['source_recipient'], len(answer['rows'])) == (similar, stored, 1)


def test_the_closer_name_wins_over_the_younger_booking(tmp_db):
    """Erst derselbe Name, dann der, dessen Wörter im anderen stehen, dann der mit demselben ersten Wort – darin jeweils die jüngste Buchung."""
    accounts = [tmp_db.get_coa_id_by_account_number(number) for number in (6805, 6815, 6850)]
    for day, coa, name in (('2026-01-01', accounts[0], 'Hotel Adler'), ('2026-02-01', accounts[1], 'Hotel Adler GmbH Seeblick'), ('2026-03-01', accounts[2], 'Hotel Krone')):
        tmp_db.insert_booking(day, -10.00, coa_id=coa, recipient_client=name, booking_type='entry')
    found = []
    for _round in accounts:
        found.append(_suggest(tmp_db, 0, 'HOTEL ADLER')['rows'][0]['coa_id'])
        with contextlib.closing(sqlite3.connect(tmp_db.db_name)) as con:
            con.execute('DELETE FROM Bookings WHERE COA_ID = ?', (found[-1],))
            con.commit()
    assert found == accounts


# ── Was keine Vorlage ist ────────────────────────────────────────────────────

def _customer_payment(db, w):
    return db.insert_booking('2026-06-20', 298.10, account_id=w.bank, booking_type='bank', recipient_client='Malermeister Pinsel', text='RE 26R100')


def test_the_receivable_and_the_payment_of_an_invoice_are_no_template(auto_login):
    """Die Kopie der Forderung oder der Zahlungssätze buchte die Rechnung ein zweites Mal. Statt eines Vorschlags – und statt einer Beleg-Nr., die eine
    Kundenzahlung nicht trägt – nennt die Antwort den richtigen Weg."""
    db = auto_login.db
    w = build_world(db)
    userctx.set_user(auto_login.name)
    try:
        invoice = make_invoice(w)
        assert set_invoice_status(invoice, 'sent')[0] == 200
        first = _customer_payment(db, w)
        assert _suggest(db, first) == {'ok': False, 'message': SUGGEST_ONLY_INVOICES}                     # nur die Forderung
        assert link_booking_to_invoice_capped(db, invoice, first) == (True, None)
        second = _customer_payment(db, w)
        assert _suggest(db, second) == {'ok': False, 'message': SUGGEST_ONLY_INVOICES}                    # auch die Zahlungssätze
        coa = db.get_coa_id_by_account_number(6805)
        db.insert_booking('2025-01-01', -10.00, coa_id=coa, recipient_client='Malermeister Pinsel', booking_type='entry')
        assert [r['coa_id'] for r in _suggest(db, second)['rows']] == [coa]                               # eine gewöhnliche, ältere Buchung ist eine Vorlage
    finally:
        userctx.clear()


def test_a_customer_with_invoices_only_does_not_get_the_account_of_a_similar_name(auto_login):
    """Der Kunde hat nur eine Forderung, ein anderer Malermeister eine Ausgabe: Dessen Konto machte aus der Kundenzahlung eine Aufwandsminderung."""
    db = auto_login.db
    w = build_world(db)
    userctx.set_user(auto_login.name)
    try:
        db.insert_booking('2026-01-05', -119.00, coa_id=db.get_coa_id_by_account_number(6335), tax_rate=0.19, tax_amount=-19.00,
                          recipient_client='Malermeister Huber GmbH', booking_type='entry')
        assert set_invoice_status(make_invoice(w), 'sent')[0] == 200
        assert _suggest(db, _customer_payment(db, w)) == {'ok': False, 'message': SUGGEST_ONLY_INVOICES}
        assert _suggest(db, 0, 'Malermeister Kunz')['source_recipient'] == 'Malermeister Huber GmbH'
    finally:
        userctx.clear()


@pytest.mark.parametrize('below', ['Bankbewegung', 'Satz'])
def test_an_assigned_payment_without_a_mark_is_no_template(tmp_db, below):
    """Die Zahlung eines Imports („Bank an Erlöse“) trägt keine Marke und kein Debitorenkonto: Dass sie einer Rechnung zugeordnet ist, sagt ``InvoicePayments``."""
    acct = _bank_account(tmp_db)
    bank = tmp_db.insert_booking('2026-01-02', 119.00, account_id=acct, booking_type='bank', recipient_client='Kunde AG')
    child = tmp_db.insert_booking('2026-01-02', 119.00, coa_id=tmp_db.get_coa_id_by_account_number(1800), counter_coa_id=tmp_db.get_coa_id_by_account_number(4400),
                                  tax_rate=0.19, tax_amount=19.00, booking_type='entry', parent_booking_id=bank)
    assert [row['payment'] for row in tmp_db.find_history_suggestion('Kunde AG')['rows']] == [False]
    with contextlib.closing(sqlite3.connect(tmp_db.db_name)) as con:
        con.execute('PRAGMA foreign_keys = OFF')
        con.execute("INSERT INTO InvoicePayments (InvoiceID, BookingID, Amount, PaymentDate) VALUES (1, ?, 1190000, '2026-01-02')", (bank if below == 'Bankbewegung' else child,))
        con.commit()
    assert _suggest(tmp_db, 0, 'Kunde AG') == {'ok': False, 'message': SUGGEST_ONLY_INVOICES}


@pytest.mark.parametrize('coa_number, counter_number, amount', [(6815, 1460, -11.90), (1460, 6815, -11.90)])
def test_a_payment_through_the_clearing_account_is_a_template(tmp_db, coa_number, counter_number, amount):
    """Ein eigenständiger Satz über 1460 ist eine Zahlung: Zweckkonto und Steuersatz gelten für die nächste – ohne ihr Gegenkonto, das ist das Konto DIESER Bewegung."""
    tmp_db.insert_booking('2026-01-02', amount, coa_id=tmp_db.get_coa_id_by_account_number(coa_number), counter_coa_id=tmp_db.get_coa_id_by_account_number(counter_number),
                          tax_rate=0.19, tax_amount=-1.90, recipient_client='Transit Laden', booking_type='entry')
    row, = _suggest(tmp_db, 0, 'Transit Laden')['rows']
    assert (row['coa_id'], row['counter_coa_id'], row['nobank'], row['tax_rate']) == (tmp_db.get_coa_id_by_account_number(6815), '', False, '19')


def test_an_imported_payment_on_the_debtors_is_no_template(tmp_db):
    """Die Zahlung eines Imports („Bank an Debitoren“ und „Wartekonto an Erlöskonto“) trägt keine Marke – das Debitorenkonto verrät sie."""
    acct = _bank_account(tmp_db)
    coa = {number: tmp_db.get_coa_id_by_account_number(number) for number in (1800, 10000, 4405, 4400)}
    bank = tmp_db.insert_booking('2026-01-02', 119.00, account_id=acct, booking_type='bank', recipient_client='Kunde AG')
    tmp_db.insert_booking('2026-01-02', 119.00, coa_id=coa[1800], counter_coa_id=coa[10000], booking_type='entry', parent_booking_id=bank)
    tmp_db.insert_booking('2026-01-02', 119.00, coa_id=coa[4405], counter_coa_id=coa[4400], tax_rate=0.19, tax_amount=19.00, booking_type='entry',
                          parent_booking_id=bank)
    assert _suggest(tmp_db, 0, 'Kunde AG') == {'ok': False, 'message': SUGGEST_ONLY_INVOICES}


def test_a_transfer_alone_is_no_template(tmp_db):
    """Eine Umbuchung ohne Geldbewegung erklärt keine Bankbewegung – und in der Einzelmaske fehlte ihr das Gegenkonto."""
    tmp_db.insert_booking('2026-01-02', 100.00, coa_id=tmp_db.get_coa_id_by_account_number(6805), counter_coa_id=tmp_db.get_coa_id_by_account_number(2100),
                          recipient_client='Umbuchung GmbH', booking_type='entry')
    d = _suggest(tmp_db, 0, 'Umbuchung GmbH')
    assert d['ok'] and d['rows'] == [] and d['message'] == 'Keine ähnliche Buchung gefunden.'


def test_suggestion_ignores_uncoded_history(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 0)
    tmp_db.insert_booking('2026-01-15', -10.00, recipient_client='Neuer Partner',
                          booking_type='entry')
    offen = tmp_db.insert_booking('2026-02-15', -10.00,
                                  recipient_client='Neuer Partner',
                                  booking_type='entry')

    d = _suggest(tmp_db, offen)
    assert d['ok'] and d['rows'] == []          # nur die Beleg-Nr.
    assert d['document_nr'] == '26F001'


def test_suggestion_does_not_use_the_booking_itself(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 0)
    coa = tmp_db.get_coa_id_by_account_number(6805)
    selbst = tmp_db.insert_booking('2026-02-15', -10.00, coa_id=coa,
                                   recipient_client='Einzelfall',
                                   booking_type='entry')
    assert _suggest(tmp_db, selbst)['rows'] == []


def test_nothing_to_suggest_at_all(tmp_db):
    """Weder Historie noch brauchbarer Nummernkreis (die Vorlage des Kreises, den das Speichern anlegen müsste, hat keinen Zähler): klare
    Rückmeldung statt leerem Erfolg."""
    tmp_db.insert_number_range('receipt_company', 2025, 'F', '', 7, 'Firma', number_format='{yy}{l}')
    offen = tmp_db.insert_booking('2026-02-15', -10.00,
                                  recipient_client='Unbekannt',
                                  booking_type='entry')
    d = _suggest(tmp_db, offen)
    assert d['ok'] is False and 'Nummernkreis' in d['message']


def test_without_history_and_without_a_circle_only_the_number_of_the_circle_to_come_is_suggested(tmp_db):
    """Ohne Kreis schlägt die Maske die erste Nummer des Kreises vor, den das Speichern für das Jahr der Buchung anlegt (``new:<JJJJ>``)."""
    offen = tmp_db.insert_booking('2026-02-15', -10.00, recipient_client='Unbekannt', booking_type='entry')
    d = _suggest(tmp_db, offen)
    assert d['ok'] is True and (d['document_nr'], d['range_id']) == ('26B001', 'new:2026') and d['rows'] == []
    assert tmp_db.fetch_number_ranges('receipt_company') == []                      # nur ansehen: es entsteht nichts


def test_suggestion_offers_the_whole_split(tmp_db):
    """O2-Muster: der Vorschlag liefert alle Teilbuchungen der Vorlage."""
    acct = _bank_account(tmp_db)
    bank_coa = tmp_db.get_coa_id_by_account_number(1800)
    coa_tk = tmp_db.get_coa_id_by_account_number(6805)
    coa_priv = tmp_db.get_coa_id_by_account_number(2100)
    vorlage = tmp_db.insert_booking('2026-01-02', -29.99, account_id=acct,
                                    booking_type='bank',
                                    recipient_client='O2 Germany')
    tmp_db.insert_booking('2026-01-02', -15.00, coa_id=coa_tk,
                          counter_coa_id=bank_coa, tax_rate=0.19,
                          tax_amount=-2.39, recipient_client='O2 Germany',
                          text='Anteil Betrieb', booking_type='entry',
                          parent_booking_id=vorlage)
    tmp_db.insert_booking('2026-01-02', 7.50, coa_id=coa_priv,
                          counter_coa_id=coa_tk, recipient_client='O2 Germany',
                          text='Privatanteil', booking_type='entry',
                          parent_booking_id=vorlage)
    tmp_db.insert_booking('2026-01-02', -14.99, coa_id=coa_priv,
                          counter_coa_id=bank_coa, recipient_client='O2 Germany',
                          booking_type='entry', parent_booking_id=vorlage)

    offen = tmp_db.insert_booking('2026-02-02', -29.99, account_id=acct,
                                  booking_type='bank',
                                  recipient_client='O2 Germany')
    d = _suggest(tmp_db, offen)
    assert d['is_split'] and len(d['rows']) == 3
    assert [r['coa_id'] for r in d['rows']] == [coa_tk, coa_priv, coa_priv]
    assert d['rows'][0]['tax_rate'] == '19'
    assert d['rows'][1]['text'] == 'Privatanteil'
    # Der Privatanteil ist eine Umbuchung: sein Gegenkonto muss mitkommen,
    # sonst wuerde die Kopie zur Bankbewegung und die Summe stimmte nicht.
    assert d['rows'][1]['nobank'] is True
    assert d['rows'][1]['counter_coa_id'] == coa_tk
    assert d['rows'][0]['nobank'] is False and d['rows'][0]['counter_coa_id'] == ''


def test_copied_transfer_row_stays_a_transfer(tmp_db):
    """Die kopierte Umbuchung wird als solche gespeichert – nicht als Zahlung."""
    acct = _bank_account(tmp_db)
    bank_coa = tmp_db.get_coa_id_by_account_number(1800)
    coa_tk = tmp_db.get_coa_id_by_account_number(6805)
    coa_priv = tmp_db.get_coa_id_by_account_number(2100)
    bk = tmp_db.insert_booking('2026-03-02', -29.99, account_id=acct,
                               booking_type='bank', recipient_client='O2')

    handle_add_transaction(tmp_db, {
        'transaction_id': [str(bk)], 'date': ['2026-03-02'],
        'amount': ['-29.99'], 'account': [str(acct)], 'currency': ['EUR'],
        'split_id': ['', '', ''],
        'split_amount': ['-15.00', '7.50', '-14.99'],
        'split_coa': [str(coa_tk), str(coa_priv), str(coa_priv)],
        'split_counter_coa': ['', str(coa_tk), ''],
        'split_tax_rate': ['19', '', ''],
        'split_tax_amount': ['-2.39', '', ''],
        'split_docnr': ['A', 'B', 'C'], 'split_text': ['', '', ''],
    })

    kids = {c[7]: c for c in tmp_db.get_child_bookings_for_bank(bk)}
    assert kids['A'][2] == bank_coa        # Zahlung: Gegenkonto Bank
    assert kids['B'][2] == coa_tk          # Umbuchung: Gegenkonto 6805
    assert kids['C'][2] == bank_coa
    # Und die Split-Summe geht damit auf
    assert tmp_db.find_unbalanced_splits('2026-01-01', '2026-12-31') == []


def test_suggestion_skips_doppik_mirror(tmp_db):
    acct = _bank_account(tmp_db)
    bank_coa = tmp_db.get_coa_id_by_account_number(1800)
    coa = tmp_db.get_coa_id_by_account_number(6815)
    vorlage = tmp_db.insert_booking('2026-01-02', -50.00, account_id=acct,
                                    booking_type='bank',
                                    recipient_client='Bueroshop')
    tmp_db.insert_booking('2026-01-02', -50.00, coa_id=bank_coa,
                          counter_coa_id=bank_coa, booking_type='entry',
                          parent_booking_id=vorlage)
    tmp_db.insert_booking('2026-01-02', -50.00, coa_id=coa,
                          counter_coa_id=bank_coa, booking_type='entry',
                          parent_booking_id=vorlage)

    offen = tmp_db.insert_booking('2026-02-02', -50.00, account_id=acct,
                                  booking_type='bank',
                                  recipient_client='Bueroshop')
    d = _suggest(tmp_db, offen)
    assert not d['is_split'] and len(d['rows']) == 1
    assert d['rows'][0]['coa_id'] == coa


def test_income_orientation_is_resolved_to_the_purpose_account(tmp_db):
    """Liquide-zuerst gebuchte Einnahme: vorgeschlagen wird das Erlöskonto,
    nicht das Bankkonto."""
    acct = _bank_account(tmp_db)
    bank_coa = tmp_db.get_coa_id_by_account_number(1800)
    erloes = tmp_db.get_coa_id_by_account_number(4400)
    vorlage = tmp_db.insert_booking('2026-01-02', 1190.00, account_id=acct,
                                    booking_type='bank',
                                    recipient_client='Kunde AG')
    tmp_db.insert_booking('2026-01-02', 1190.00, coa_id=bank_coa,
                          counter_coa_id=erloes, booking_type='entry',
                          parent_booking_id=vorlage)

    offen = tmp_db.insert_booking('2026-02-02', 1190.00, account_id=acct,
                                  booking_type='bank',
                                  recipient_client='Kunde AG')
    assert _suggest(tmp_db, offen)['rows'][0]['coa_id'] == erloes


# ── Beleg-Nr. im Vorschlag und beim Speichern ────────────────────────────────

def test_suggestion_includes_next_document_number(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 11)
    offen = tmp_db.insert_booking('2026-02-15', -10.00,
                                  recipient_client='Partner',
                                  booking_type='entry')
    d = _suggest(tmp_db, offen)
    assert d['document_nr'] == '26F012'
    # Nur ansehen: ein zweiter Vorschlag liefert dieselbe Nummer
    assert _suggest(tmp_db, offen)['document_nr'] == '26F012'


def test_the_year_of_the_number_is_the_one_of_the_date_in_the_mask(tmp_db, monkeypatch):
    """Eine neue Buchung vom Dezember, im Januar erfasst, bekommt die Nummer ihres Jahres; ohne (lesbares) Datum gilt das laufende. In der Maske einer
    gespeicherten Buchung zählt ihr Feld vor dem gespeicherten Datum."""
    monkeypatch.setattr(numbering, '_current_year', lambda: 2026)
    tmp_db.insert_number_range('receipt_company', 2025, 'B', '', 41)
    tmp_db.insert_number_range('receipt_company', 2026, 'B', '', 3)
    stored = tmp_db.insert_booking('2026-02-15', -10.00, recipient_client='Partner', booking_type='entry')

    def number(booking, date):
        return json.loads(handle_transaction_suggest(tmp_db, {'id': [str(booking)], 'recipient': ['Partner'], 'date': [date]})[1])['document_nr']
    assert number(0, '2025-12-28') == '25B042'
    assert [number(stored, date) for date in ('', '28.12.2025', '2025-13-01', '2025-12-28')] == ['26B004', '26B004', '26B004', '25B042']


def test_saving_consumes_the_suggested_number(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 11)
    coa = tmp_db.get_coa_id_by_account_number(6815)
    bk = tmp_db.insert_booking('2026-02-15', -10.00,
                               recipient_client='Partner', booking_type='entry')
    d = _suggest(tmp_db, bk)

    handle_add_transaction(tmp_db, {
        'transaction_id': [str(bk)], 'date': ['2026-02-15'],
        'amount': ['-10.00'], 'currency': ['EUR'], 'coa_id': [str(coa)],
        'document_nr': [d['document_nr']],
        'suggest_range_id': [str(d['range_id'])],
    })

    assert tmp_db.get_booking_by_id(bk)[16] == '26F012'
    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F013'


def test_saving_an_edited_number_leaves_the_range_alone(tmp_db):
    tmp_db.insert_number_range('receipt_company', 2026, 'F', '', 11)
    coa = tmp_db.get_coa_id_by_account_number(6815)
    bk = tmp_db.insert_booking('2026-02-15', -10.00,
                               recipient_client='Partner', booking_type='entry')
    d = _suggest(tmp_db, bk)

    handle_add_transaction(tmp_db, {
        'transaction_id': [str(bk)], 'date': ['2026-02-15'],
        'amount': ['-10.00'], 'currency': ['EUR'], 'coa_id': [str(coa)],
        'document_nr': ['HANDGESETZT'],
        'suggest_range_id': [str(d['range_id'])],
    })

    assert tmp_db.peek_next_number('receipt_company', 2026)[0] == '26F012'


def test_saving_a_proposal_of_a_circle_that_does_not_exist_yet_uses_the_number_up(tmp_db):
    """Das Jahr der Buchung hat noch keinen Kreis: Der Vorschlag nennt ``new:2026``, und das Ansehen legt nichts an. Mit dem Speichern trägt die
    Buchung die Nummer; der Kreis, den es für 2026 einmal geben wird, beginnt dahinter (``_used_running``) – schon der Vorschlag danach rechnet so."""
    tmp_db.insert_number_range('receipt_company', 2025, 'F', '', 11, 'Firma')
    coa = tmp_db.get_coa_id_by_account_number(6815)
    bk = tmp_db.insert_booking('2026-02-15', -10.00, recipient_client='Partner', booking_type='entry')
    d = _suggest(tmp_db, bk)
    assert (d['document_nr'], d['range_id']) == ('26F001', 'new:2026')
    assert [r[2] for r in tmp_db.fetch_number_ranges('receipt_company')] == [2025]

    handle_add_transaction(tmp_db, {
        'transaction_id': [str(bk)], 'date': ['2026-02-15'], 'amount': ['-10.00'], 'currency': ['EUR'], 'coa_id': [str(coa)],
        'document_nr': [d['document_nr']], 'suggest_range_id': [d['range_id']],
    })

    assert tmp_db.get_booking_by_id(bk)[16] == '26F001'
    assert tmp_db.peek_next_number('receipt_company', 2026) == ('26F002', 'new:2026')
    assert tmp_db.insert_receipt_entry(None, '2026-03-01', 'a.pdf', '')[1] == '26F002'                    # nicht noch einmal 26F001
    assert {r[2]: r[5] for r in tmp_db.fetch_number_ranges('receipt_company')} == {2025: 11, 2026: 2}


def test_the_booking_hands_the_year_of_the_identifier_to_the_circle_not_the_date_of_the_booking(tmp_db, monkeypatch):
    """Die Maske einer NEUEN Buchung schlägt die Nummer des laufenden Jahres vor (``new:2026``); der Nutzer trägt als Buchungsdatum den Dezember
    des Vorjahres ein. Der Handler gibt das Jahr der Kennung weiter – das Datum der Buchung meint den Kreis des Vorjahres. Der nächste Beleg
    des laufenden Jahres wiederholt die Nummer nicht."""
    monkeypatch.setattr(numbering, '_current_year', lambda: 2026)
    tmp_db.insert_number_range('receipt_company', 2025, 'B', current_number=3)
    coa = tmp_db.get_coa_id_by_account_number(6815)
    d = _suggest(tmp_db, 0, 'Partner')
    assert (d['document_nr'], d['range_id']) == ('26B001', 'new:2026')
    consumed, real = [], type(tmp_db).consume_receipt_number

    def recording(self, year, number):
        consumed.append((year, number))
        return real(self, year, number)
    monkeypatch.setattr(type(tmp_db), 'consume_receipt_number', recording)
    handle_add_transaction(tmp_db, {
        'transaction_id': ['0'], 'date': ['2025-12-30'], 'amount': ['-10.00'], 'currency': ['EUR'], 'coa_id': [str(coa)],
        'document_nr': [d['document_nr']], 'suggest_range_id': [d['range_id']],
    })
    assert consumed == [(2026, '26B001')]
    assert [r[2] for r in tmp_db.fetch_number_ranges('receipt_company')] == [2025]                         # die Buchung trägt die Nummer, der Kreis 2026 folgt später
    assert tmp_db.insert_receipt_entry(None, '2026-01-05', 'a.pdf', '')[1] == '26B002'                     # nicht noch einmal 26B001


@pytest.mark.parametrize('range_id', [
    'new:abc', 'new:20271', 'new:202', 'new:', 'new:2026x', 'new:2026 2027', 'new:２０２６', 'new:-202', 'new', 'abc', '2147483648x'])
def test_an_invalid_identifier_of_a_new_circle_consumes_nothing(tmp_db, monkeypatch, range_id):
    """Die Kennung ``new:<JJJJ>`` liest der Handler streng (genau vier ASCII-Ziffern): Alles andere – auch eine fünfte Ziffer – verbraucht nichts;
    die Buchung wird trotzdem gespeichert."""
    monkeypatch.setattr(numbering, '_current_year', lambda: 2026)
    tmp_db.insert_number_range('receipt_company', 2025, 'B', current_number=3)
    before = tmp_db.fetch_number_ranges('receipt_company')
    coa = tmp_db.get_coa_id_by_account_number(6815)
    status, _location = handle_add_transaction(tmp_db, {
        'transaction_id': ['0'], 'date': ['2026-02-15'], 'amount': ['-10.00'], 'currency': ['EUR'], 'coa_id': [str(coa)],
        'document_nr': ['26B001'], 'suggest_range_id': [range_id]})
    assert status == 303
    assert tmp_db.fetch_number_ranges('receipt_company') == before                                           # kein Kreis, kein Zähler bewegt


def test_only_the_proposal_itself_creates_the_circle_a_number_the_user_overwrote_does_not(tmp_db, monkeypatch):
    """``consume_receipt_number``: Ein noch nicht gespeicherter Kreis entsteht nur, wenn die Nummer genau sein Vorschlag ist (seine nächste Nummer);
    eine, die zwar zur Vorlage passt, aber überschrieben wurde, legt keinen Kreis an – der spätere Kreis zählt sie trotzdem mit (``_used_running``).
    Ein gespeicherter Kreis wird wie bisher nur nach oben gehoben, und das Jahr gilt wie ein Belegjahr (ab 1900, höchstens das laufende)."""
    monkeypatch.setattr(numbering, '_current_year', lambda: 2026)
    tmp_db.insert_number_range('receipt_company', 2025, 'B', current_number=3)

    def years():
        return [r[2] for r in tmp_db.fetch_number_ranges('receipt_company')]
    for year in (2026, 202, 99999):                                                                           # alle drei meinen das laufende Jahr
        assert tmp_db.consume_receipt_number(year, '26B005') is False and years() == [2025]                    # passt zur Vorlage, ist aber nicht 26B001
    assert tmp_db.consume_receipt_number(2026, 'EIGENE-NR') is False and tmp_db.consume_receipt_number(2026, None) is False
    assert years() == [2025]
    assert tmp_db.consume_receipt_number(2026, ' 26B001 ') is True                                            # genau der Vorschlag
    assert {r[2]: r[5] for r in tmp_db.fetch_number_ranges('receipt_company')} == {2025: 3, 2026: 1}
    assert tmp_db.consume_receipt_number(2026, '26B004') is True and tmp_db.consume_receipt_number(2026, '26B002') is False
    assert tmp_db.consume_receipt_number(2025, '25B005') is True                                              # ein gespeicherter Kreis: nur nach oben
    assert {r[2]: r[5] for r in tmp_db.fetch_number_ranges('receipt_company')} == {2025: 5, 2026: 4}


def test_a_number_saved_after_a_deletion_lifts_the_counter_so_the_next_upload_does_not_issue_it_again(tmp_db):
    """Der Vorschlag „26B002“ wird geholt (Zähler 1), dann löscht der Nutzer den Beleg „26B001“ (der Zähler geht auf 0 zurück), dann speichert er die
    Buchung mit „26B002“: Der Zähler steht danach auf 2 – vorher blieb er auf 0, und die Nummer wurde ein zweites Mal vergeben."""
    tmp_db.insert_number_range('receipt_company', 2026, 'B', '', 0)
    receipt_id, first, _path = tmp_db.insert_receipt_with_file('2026-03-04', 'a.pdf', '', b'Inhalt')
    assert first == '26B001'
    booking = tmp_db.insert_booking('2026-03-05', -10.00, recipient_client='Partner', booking_type='entry')
    suggestion = _suggest(tmp_db, booking)
    assert suggestion['document_nr'] == '26B002'
    tmp_db.delete_receipt(receipt_id)
    assert tmp_db.fetch_number_ranges('receipt_company')[0][5] == 0

    coa = tmp_db.get_coa_id_by_account_number(6815)
    handle_add_transaction(tmp_db, {
        'transaction_id': [str(booking)], 'date': ['2026-03-05'], 'amount': ['-10.00'], 'currency': ['EUR'], 'coa_id': [str(coa)],
        'document_nr': [suggestion['document_nr']], 'suggest_range_id': [str(suggestion['range_id'])],
    })

    assert tmp_db.get_booking_by_id(booking)[16] == '26B002'
    assert tmp_db.fetch_number_ranges('receipt_company')[0][5] == 2
    assert tmp_db.insert_receipt_with_file('2026-03-06', 'b.pdf', '', b'Inhalt')[1] == '26B003'      # nicht „26B002“: Die trägt die Buchung


# ── Maske ────────────────────────────────────────────────────────────────────

def test_form_offers_the_suggestion_button(tmp_db):
    bk = tmp_db.insert_booking('2026-02-15', -10.00,
                               recipient_client='Partner', booking_type='entry')
    html = PageTransactions(tmp_db, edit_transaction_id=bk)
    assert 'applySuggestion()' in calls(html)
    assert 'Vorschlag</button>' in html
    assert 'name="suggest_range_id"' in html
