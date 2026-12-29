# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Rechnungen und Kunden aus der WISO-Datenbank: Eine schwierige hält die übrigen nicht auf, und was der Import auslässt, steht im Ergebnis.

* Rechnungen kommen in EINER Transaktion: Nach einem Abbruch gibt es keine ohne ihre Positionen – der nächste Lauf erkennte sie an der Nummer wieder.
* Ohne Nummer, ohne Datum, mit einer doppelten Nummer oder mit einem Wert, den die Datenbank nicht nimmt: nicht übernommen, aber genannt.
* Zwei Steuersätze, Summen, die nicht aufgehen: übernommen, mit Hinweis.
* Bricht der Import mittendrin ab, sagt die Seite, was schon da ist – und zeigt nicht das Ergebnis des vorigen Laufs.
"""
import math
import os
import time

import pytest

import userctx
from db import Database
from db import wiso_invoices as rules
from db.countries import COUNTRIES
from importers.wiso_fdb import COUNTRY_CODES, WisoCustomer, WisoInvoice, WisoInvoiceItem, read_wiso_database
from importers.wiso_fdb.rtf import rtf_to_text
from server import handlers
from server.pages_miscellaneous import PageMiscellaneous, _fdb_list_items, _import_notice_items
from tests.entry_form_helpers import bank_account, execute, query
from tests.test_wiso_adoption_report import FDB_MESSAGE
from tests.test_wiso_fdb_completeness import stock
from tests.test_wiso_fdb_limits import query_of, stored_result
from tests.wiso_file_helpers import NO_GROUP, WisoFile
from tests.wiso_upload_helpers import uploaded

SMILE = '\U0001F600'


@pytest.fixture
def db(tmp_db):
    os.makedirs(userctx.user_data_dir(), exist_ok=True)
    bank_account(tmp_db, 'Giro', 1800)
    return tmp_db


def load(db, file, tmp_path, **kwargs):
    return db.import_wiso_fdb(file if isinstance(file, str) else file.write(tmp_path / 'w.fdb'), today='2026-06-30', **kwargs)


def numbers(db):
    return [row[0] for row in query(db, 'SELECT InvoiceNumber FROM Invoices ORDER BY InvoiceNumber')]


def countries(db, number):
    """Das Land im Kontakt mit dieser Kundennummer und das auf seinen Rechnungen."""
    return query(db, 'SELECT a.Country, i.BuyerCountry FROM Contacts c JOIN ContactAddresses a ON a.ContactID = c.ID JOIN Invoices i ON i.CustomerId = c.ID '
                     'WHERE c.CustomerNumber = ?', (str(number),))


def sql_log():
    path = os.path.join(userctx.user_data_dir(), 'sql_operations.sql')
    if not os.path.exists(path):
        return ''
    with open(path, encoding='utf-8') as handle:
        return handle.read()


# ── RTF ──────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize('source, text', [
    (r'{\rtf1\ansi Vielen Dank! \u-10179?\u-8704?}', f'Vielen Dank! {SMILE}'),                  # ein Emoji in zwei Hälften, wie jeder Schreiber es ablegt
    (r"{\rtf1\ansi \u-10179\'3f\u-8704\'3f}", SMILE),                                           # mit dem Ersatzzeichen als Hex-Wert
    (r'{\rtf1\ansi halb \u-10179? Ende}', 'halb \ufffd Ende'),                                  # eine Hälfte allein ist kein Zeichen
    (r"{\rtf1\ansi\uc1 5 \u8364\'80 netto}", '5 € netto'),                                      # der Ersatz ist nicht noch ein Eurozeichen
    (r'{\rtf1\ansi 5 \u8364? netto?}', '5 € netto?'),
    (r'{\rtf1\ansi\uc0 Preis \u8364?}', 'Preis €?'),                                            # ohne Ersatz gehört das Fragezeichen zum Text
    (r"{\rtf1\ansi {\uc2 a\u228\'61\'65b} c\u228??}", 'aäb cä?'),                                # gilt bis zum Ende der Klammer
    (r'{\rtf1\ansi\uc0 {Preis \u8364?}}', 'Preis €?'),                                          # und in den Klammern darin
    (r'{\rtf1\ansi \u8364 abc}', '€abc'),                                                       # kein Ersatz da: nichts geht verloren
    (r'{\rtf1\ansi a\u0?b}', 'ab'), (r'{\rtf1\ansi x}}}\u8364?y', 'x€y')])
def test_characters_beyond_the_code_page(source, text):
    assert rtf_to_text(source) == text


def test_a_long_gap_costs_no_time():
    """Ein Muster über den Leerraum am Zeilenende liefe hier quadratisch: Minuten statt eines Augenblicks."""
    started = time.process_time()
    assert rtf_to_text(r'{\rtf1\ansi a' + ' ' * 200_000 + r'b \par c}') == 'a' + ' ' * 200_000 + 'b\nc'
    assert time.process_time() - started < 5


def test_a_number_without_end_is_no_error():
    assert rtf_to_text(r'{\rtf1\ansi a\u' + '9' * 5000 + '}').startswith('a')


# ── Eine schwierige Rechnung ─────────────────────────────────────────────────
def test_an_emoji_in_the_text_of_an_invoice_is_kept(db, tmp_path):
    file = WisoFile().invoice(1, '2026001').invoice(2, '2026002', TEXT2=r'{\rtf1\ansi Danke \u-10179?\u-8704?}').invoice(3, '2026003')
    result = load(db, file, tmp_path)
    assert numbers(db) == ['2026001', '2026002', '2026003'] and result['invoices_refused'] == []
    assert query(db, "SELECT ClosingText FROM Invoices WHERE InvoiceNumber = '2026002'") == [(f'Danke {SMILE}',)]


def test_the_text_of_an_item_can_be_rtf(db, tmp_path):
    load(db, WisoFile().invoice(1, '2026001', text=r'{\rtf1\ansi{\fonttbl{\f0 Arial;}}\f0 Beratung\par vor Ort}'), tmp_path)
    assert query(db, 'SELECT Description FROM InvoiceItems') == [('Beratung vor Ort',)]


def test_an_invoice_that_cannot_be_stored_is_named_and_does_not_stop_the_others(db, tmp_path, capsys):
    file = (WisoFile().booking(4980, 1200, 10.0).invoice(1, '2026001', positions=2).invoice(2, '2026002', TOTALNET=math.nan)
            .invoice(3, '2026003', TOTALGROSS=math.inf).invoice(4, '2026004', positions=3))
    result = load(db, file, tmp_path)
    assert numbers(db) == ['2026001', '2026004'] and (result['imported'], result['invoices'], result['invoice_items']) == (1, 2, 5)
    assert result['invoices_refused'] == [
        'Rechnung 2026002 vom 10.01.2026 über 119,00 € (Beispiel GmbH): enthält Zahlen, die sich nicht lesen lassen',
        'Rechnung 2026003 vom 10.01.2026 (Beispiel GmbH): enthält Zahlen, die sich nicht lesen lassen']
    assert capsys.readouterr().err == '' and sql_log().count('INSERT INTO Invoices') == 2

    again = load(db, file, tmp_path)
    assert (again['invoices'], again['invoices_skipped'], len(again['invoices_refused'])) == (0, 2, 2)


@pytest.mark.parametrize('columns', [dict(TOTALGROSS=1e25), dict(TOTALNET=1e300), dict(VAT1=-1e12), dict(VAT2=math.nan)])
@pytest.mark.parametrize('with_invoices', [True, False])
def test_an_absurd_amount_costs_only_its_invoice(db, tmp_path, columns, with_invoices):
    """Endlich, aber kein Betrag: Er hielt sonst schon das Lesen an, auch wenn die Rechnungen gar nicht mitsollen."""
    file = WisoFile().booking(4980, 1200, 10.0).invoice(1, '2026001', **columns).invoice(2, '2026002')
    result = load(db, file, tmp_path, with_invoices=with_invoices)
    assert result['imported'] == 1 and numbers(db) == (['2026002'] if with_invoices else [])
    assert len(result['invoices_refused']) == with_invoices


@pytest.mark.parametrize('columns', [dict(AMOUNT=math.inf), dict(AMOUNT=1e300), dict(TOTAL=math.nan)])
def test_an_item_that_cannot_be_calculated_refuses_its_invoice(db, tmp_path, columns):
    file = WisoFile().invoice(1, '2026001').invoice(2, '2026002')
    file._positions.add(**{**dict(ID=999, INVID=1, ORDPOSID=100, AMOUNT=1.0, TOTAL=5.0, POSID=2), **columns})
    result = load(db, file, tmp_path)
    assert numbers(db) == ['2026002'] and len(result['invoices_refused']) == 1 and query(db, 'SELECT COUNT(*) FROM InvoiceItems') == [(1,)]


@pytest.mark.parametrize('value', [math.inf, math.nan, 1e30])
def test_every_number_of_an_invoice_is_checked(value):
    good = dict(tax_rate=0.19, sum_net=100.0, tax_amount=19.0, sum_gross=119.0)
    item = dict(quantity=1.0, price_per_unit=100.0, total_net=100.0, tax_rate=0.19)
    assert rules.readable_amounts(WisoInvoice(**good, items=[WisoInvoiceItem(**item), WisoInvoiceItem(**{**item, 'tax_rate': None})]))
    for name in good:
        assert not rules.readable_amounts(WisoInvoice(**{**good, name: value})), name
    for name in item:
        assert not rules.readable_amounts(WisoInvoice(**good, items=[WisoInvoiceItem(**item), WisoInvoiceItem(**{**item, name: value})])), name


def test_an_invoice_without_an_amount_does_not_stop_the_payments_of_the_others(db, tmp_path):
    """Der Nutzer hat sie von Hand angelegt, wie die Seite es rät; die Datei nennt weiter keinen Betrag."""
    path = (WisoFile().booking(1200, 10000, 119.0, text='Zahlung', invoice=1).booking(1200, 10000, 50.0, text='Teil', invoice=2)
            .invoice(1, '2026001').invoice(2, '2026002', TOTALGROSS=math.nan).write(tmp_path / 'w.fdb'))
    load(db, path, tmp_path)
    execute(db, "INSERT INTO Invoices (InvoiceNumber, InvoiceDate, SellerName, SellerCompany, BuyerName, BuyerCompany, SumNet, TaxAmount, SumGross, AmountDue, "
                "TaxRate) VALUES ('2026002', '2026-01-10', 'a', 'a', 'b', 'b', 1000000, 190000, 1190000, 1190000, 0.19)")
    assert db.link_wiso_invoice_payments(path)['payments_linked'] == 1


def test_an_invoice_whose_second_item_fails_leaves_nothing_behind(db, tmp_path, monkeypatch, capsys):
    """Weder die Rechnung noch die erste Position, und nichts davon im SQL-Protokoll."""
    original = Database.insert_invoice_item

    def failing(self, item, tx=None):
        if item['position'] == 2 and '2026002' in str(tx.conn.execute('SELECT InvoiceNumber FROM Invoices WHERE ID = ?', (item['invoice_id'],)).fetchone()):
            raise RuntimeError('Position kaputt')
        return original(self, item, tx=tx)

    file = WisoFile()
    for number in (1, 2, 3):
        file.invoice(number, f'202600{number}', positions=3)
    with monkeypatch.context() as patch:
        patch.setattr(Database, 'insert_invoice_item', failing)
        result = load(db, file, tmp_path)
    assert numbers(db) == ['2026001', '2026003'] and query(db, 'SELECT COUNT(*) FROM InvoiceItems') == [(6,)]
    assert '2026002' not in sql_log() and sql_log().count('INSERT INTO InvoiceItems') == 6 and result['invoice_items'] == 6
    assert result['invoices_refused'] == [
        'Rechnung 2026002 vom 10.01.2026 über 119,00 € (Beispiel GmbH): ließ sich nicht speichern – Einzelheiten stehen im Server-Log']
    assert 'Position kaputt' in capsys.readouterr().err

    assert load(db, file, tmp_path)['invoices'] == 1 and query(db, 'SELECT COUNT(*) FROM InvoiceItems') == [(9,)]


def test_a_run_that_ends_in_the_middle_leaves_no_invoice_without_its_items(db, tmp_path, monkeypatch):
    """Der Prozess endet zwischen zwei Positionen (hier: eine Ausnahme, die niemand abfängt). Der nächste Lauf holt alle Rechnungen nach."""
    original, calls = Database.insert_invoice_item, []

    def ending(self, item, tx=None):
        calls.append(item)
        if len(calls) == 5:
            raise SystemExit
        return original(self, item, tx=tx)

    file = WisoFile().invoice(1, '2026001', positions=3).invoice(2, '2026002', positions=3)
    with monkeypatch.context() as patch:
        patch.setattr(Database, 'insert_invoice_item', ending)
        with pytest.raises(SystemExit):
            load(db, file, tmp_path)
    assert numbers(db) == [] and query(db, 'SELECT COUNT(*) FROM InvoiceItems') == [(0,)] and 'INSERT INTO Invoices' not in sql_log()
    result = load(db, file, tmp_path)
    assert (result['invoices'], result['invoice_items']) == (2, 6)


# ── Ausgelassen, aber genannt ────────────────────────────────────────────────
def test_invoices_without_a_number_or_a_date_are_named(db, tmp_path):
    file = (WisoFile().booking(1200, 10000, 595.0, text='Zahlung', invoice=2, group=NO_GROUP).invoice(1, '2026001').invoice(2, None, gross=595.0)
            .invoice(3, '2026003', day=None).invoice(4, '  ', gross=20.0, NAME1=None))
    result = load(db, file, tmp_path)
    assert numbers(db) == ['2026001'] and (result['invoices'], result['invoices_skipped']) == (1, 0)
    assert result['invoices_refused'] == ['Rechnung 2026003 ohne Datum über 119,00 € (Beispiel GmbH)', 'Rechnung ohne Nummer vom 10.01.2026 über 595,00 € (Beispiel GmbH)',
                                          'Rechnung ohne Nummer vom 10.01.2026 über 20,00 €']
    assert query(db, "SELECT RecipientClient FROM Bookings WHERE Text = 'Zahlung'") == [('Beispiel GmbH',)]      # ihr Empfänger steht trotzdem an der Buchung


def test_an_invoice_without_a_date_does_not_take_the_number_of_another(db, tmp_path):
    result = load(db, WisoFile().invoice(1, '2026001', day=None).invoice(2, '2026001', gross=238.0), tmp_path)
    assert query(db, 'SELECT InvoiceNumber, SumGross FROM Invoices') == [('2026001', 2_380_000)]
    assert result['invoices_refused'] == ['Rechnung 2026001 ohne Datum über 119,00 € (Beispiel GmbH)']


def test_the_second_invoice_with_a_number_is_named_in_every_run(db, tmp_path):
    file = WisoFile().invoice(1, '2026001').invoice(2, '2026001', gross=595.0, day='2026-01-20')
    text = ('Rechnung 2026001 vom 20.01.2026 über 595,00 € (Beispiel GmbH): Die Nummer trägt in der Datenbank auch die vom 10.01.2026 über 119,00 €, '
            'die App führt je Nummer nur eine.')
    for run, invoices in ((1, 1), (2, 0)):
        result = load(db, file, tmp_path)
        assert (result['invoices'], result['invoices_refused'], result['invoices_differ']) == (invoices, [text], []), run


def test_an_invoice_the_app_knows_differently_is_named_and_kept(db, tmp_path):
    load(db, WisoFile().invoice(1, '2026001').invoice(2, '2026002'), tmp_path)
    before = query(db, 'SELECT * FROM Invoices ORDER BY ID')
    result = load(db, WisoFile().invoice(1, '2026001', gross=238.0).invoice(2, '2026002', day='2026-01-11').invoice(3, '2026003'), tmp_path)
    assert result['invoices_differ'] == ['Rechnung 2026001: in der App vom 10.01.2026 über 119,00 €, in der Datenbank vom 10.01.2026 über 238,00 €',
                                         'Rechnung 2026002: in der App vom 10.01.2026 über 119,00 €, in der Datenbank vom 11.01.2026 über 119,00 €']
    assert (result['invoices'], result['invoices_skipped']) == (1, 2) and query(db, 'SELECT * FROM Invoices ORDER BY ID')[:2] == before


def test_an_invoice_that_stands_in_the_app_without_items_is_named(db, tmp_path):
    """So ließ sie ein abgebrochener Import zurück; der nächste erkennt sie an der Nummer wieder und ändert sie nicht."""
    file = WisoFile().invoice(1, '2026001').invoice(2, '2026002', positions=0)
    load(db, file, tmp_path)
    assert load(db, file, tmp_path)['invoices_differ'] == []                                         # 2026002 hat auch in der Datei keine
    execute(db, 'DELETE FROM InvoiceItems')
    assert load(db, file, tmp_path)['invoices_differ'] == ['Rechnung 2026001: in der App ohne Positionen']
    assert query(db, 'SELECT COUNT(*) FROM InvoiceItems') == [(0,)]


@pytest.mark.parametrize('days, due, named', [(14, '2026-01-24', False), (0, None, False), (None, None, False), (-5, None, True), (2_147_483_647, None, True),
                                              (2_920_000, None, True)])
def test_a_term_of_payment_that_gives_no_day_leaves_the_due_date_empty(db, tmp_path, days, due, named):
    result = load(db, WisoFile().invoice(1, '2026001', PAYDAYS=days), tmp_path)
    assert query(db, 'SELECT PaymentDueDate FROM Invoices') == [(due,)]
    assert any(text == f'Rechnung 2026001: Zahlungsziel {days} Tage ergibt keinen Tag – ohne Fälligkeit übernommen' for text in result['invoice_warnings']) == named


# ── Kunden ───────────────────────────────────────────────────────────────────
def test_customers_without_a_number_of_their_own_are_named_and_their_invoices_hang_on_no_one_else(db, tmp_path):
    """Die Rechnung des zweiten Kunden mit der Nummer 9007 hing sonst am Kontakt des ersten."""
    file = (WisoFile().customer(4, None, 'Ohne Nummer GmbH').customer(5, 9007, 'Zweite GmbH').customer(6, 9008, 'Dritte GmbH')
            .invoice(1, '2026001').invoice(2, '2026002', CUSTID=4, NAME1='Ohne Nummer GmbH').invoice(3, '2026003', CUSTID=5, NAME1='Zweite GmbH')
            .invoice(4, '2026004', CUSTID=6, NAME1='Dritte GmbH'))
    texts = ['Ohne Nummer GmbH: ohne Kundennummer', 'Zweite GmbH: Die Kundennummer 9007 trägt in der Datenbank auch „Beispiel GmbH“']
    result = load(db, file, tmp_path)
    assert result['customers'] == 2 and result['customers_refused'] == texts and result['errors'] == []
    assert query(db, 'SELECT i.InvoiceNumber, i.BuyerName, c.DisplayName FROM Invoices i LEFT JOIN Contacts c ON c.ID = i.CustomerId ORDER BY i.InvoiceNumber') == [
        ('2026001', 'Beispiel GmbH', 'Beispiel GmbH'), ('2026002', 'Ohne Nummer GmbH', None), ('2026003', 'Zweite GmbH', None),
        ('2026004', 'Dritte GmbH', 'Dritte GmbH')]
    assert load(db, file, tmp_path)['customers_refused'] == texts


def test_a_number_stored_with_a_blank_is_the_same_customer(db, tmp_path):
    contact = db.insert_contact(display_name='Beispiel GmbH', customer_number='9007', company_name='Beispiel GmbH')
    execute(db, "UPDATE Contacts SET CustomerNumber = '9007 ' WHERE ID = ?", (contact,))
    result = load(db, WisoFile().invoice(1, '2026001'), tmp_path)
    assert (result['customers'], result['errors'], result['customers_differ']) == (0, [], [])
    assert query(db, 'SELECT CustomerId FROM Invoices') == [(contact,)] and query(db, 'SELECT CustomerNumber FROM Contacts') == [('9007 ',)]


@pytest.mark.parametrize('stored, country', [
    (None, 'DE'), ('', 'DE'), ('D', 'DE'), ('a', 'AT'), ('CH', 'CH'), ('dk', 'DK'), ('S', 'SE'), ('N', 'NO'), ('H', 'HU'), ('SLO', 'SI'), ('FL', 'LI'), ('GB', 'GB'),
    ('UK', 'GB'), ('Österreich', 'AT'), ('SCHWEIZ', 'CH')])
def test_the_country_of_a_customer_is_the_one_of_the_file(db, tmp_path, stored, country):
    result = load(db, WisoFile().customer(4, 9008, 'Zweite GmbH', COUNTRY=stored).invoice(1, '2026001', CUSTID=4, COUNTRY=stored), tmp_path)
    assert countries(db, 9008) == [(country, country)] and result['countries_unknown'] == []


def test_every_country_the_import_names_is_one_the_app_knows():
    assert set(COUNTRY_CODES.values()) <= set(COUNTRIES) and not {code for code in COUNTRY_CODES if code in COUNTRIES}


def test_a_country_the_app_does_not_know_stays_as_it_is_and_is_named(db, tmp_path):
    """Deutschland wäre geraten: Es stünde so im Kontakt, auf der Rechnung und in der E-Rechnung."""
    file = WisoFile().customer(4, 9008, 'Zweite GmbH', COUNTRY='Qx<b>').invoice(1, '2026001').invoice(2, '2026002', CUSTID=4, NAME1='Zweite GmbH', COUNTRY='QQ')
    result = load(db, file, tmp_path)
    assert countries(db, 9008) == [('Qx<b>', 'QQ')]
    assert result['countries_unknown'] == ['Kunde 9008 (Zweite GmbH): „Qx<b>“', 'Rechnung 2026002 vom 10.01.2026 über 119,00 € (Zweite GmbH): „QQ“']
    execute(db, "UPDATE ContactAddresses SET Country = 'LU' WHERE Country = 'Qx<b>'")
    assert load(db, file, tmp_path)['countries_unknown'] == [] and countries(db, 9008) == [('LU', 'QQ')]          # ein weiterer Import ändert den Kontakt nicht


def test_an_unknown_country_of_the_own_company_is_named_once(db, tmp_path):
    """Es steht als Absender auf jeder übernommenen Rechnung."""
    file = WisoFile(country='Nirgendwo').invoice(1, '2026001').invoice(2, '2026002')
    named = 'Eigene Firma, Absender der Rechnungen: „Nirgendwo“'
    assert load(db, file, tmp_path)['countries_unknown'] == [named] and query(db, 'SELECT DISTINCT SellerCountry FROM Invoices') == [('Nirgendwo',)]
    assert load(db, file, tmp_path)['countries_unknown'] == []                                       # nichts Neues übernommen


def test_a_contact_with_another_name_keeps_it_and_is_named(db, tmp_path):
    contact = db.insert_contact(display_name='Muster & Partner', customer_number='9007', company_name='Muster & Partner')
    result = load(db, WisoFile().customer(4, 9008, 'Zweite GmbH').invoice(1, '2026001'), tmp_path)
    assert result['customers_differ'] == ['Kundennummer 9007: in der App „Muster & Partner“, in der Datenbank „Beispiel GmbH“'] and result['customers'] == 1
    assert query(db, 'SELECT CustomerId FROM Invoices') == [(contact,)]
    assert query(db, 'SELECT DisplayName FROM Contacts WHERE ID = ?', (contact,)) == [('Muster & Partner',)]
    execute(db, "UPDATE Contacts SET DisplayName = 'BEISPIEL  gmbh' WHERE ID = ?", (contact,))
    assert load(db, WisoFile().invoice(1, '2026001'), tmp_path)['customers_differ'] == []


def test_a_customer_another_import_adds_at_the_same_time_is_the_same_one(db, tmp_path, monkeypatch):
    """Zwischen dem Nachsehen und dem Anlegen kam der andere Lauf dazwischen: Die Rechnung hängt trotzdem an ihm."""
    contact = db.insert_contact(display_name='Beispiel GmbH', customer_number='9007', company_name='Beispiel GmbH')
    original, calls = Database.fetch_contacts, []
    monkeypatch.setattr(Database, 'fetch_contacts', lambda self, *args, **kwargs: calls.append(1) or (original(self, *args, **kwargs) if len(calls) > 1 else []))
    result = load(db, WisoFile().invoice(1, '2026001'), tmp_path)
    assert (result['customers'], result['errors']) == (0, []) and query(db, 'SELECT CustomerId FROM Invoices') == [(contact,)]


# ── Steuersätze und Summen ───────────────────────────────────────────────────
def head_and_rates(db):
    return (query(db, 'SELECT SumNet, TaxAmount, SumGross, TaxRate FROM Invoices'), [row[0] for row in query(db, 'SELECT TaxRate FROM InvoiceItems')])


def only(warnings):
    """Die Hinweise zur Rechnung ohne den zur Bankverbindung."""
    return [text for text in warnings if text.startswith('Rechnung ')]


def test_an_invoice_with_two_rates_adds_up_and_says_what_it_cannot_know(db, tmp_path):
    result = load(db, WisoFile().invoice(1, '2026001', positions=2, TOTALNET=200.0, VAT1=19.0, VAT2=7.0, VAT2PERC=7, TOTALGROSS=226.0), tmp_path)
    assert head_and_rates(db)[0] == [(2_000_000, 260_000, 2_260_000, 0.19)] and head_and_rates(db)[1] == [0.19, 0.19]
    assert ('Rechnung 2026001: zwei Steuersätze (19 % und 7 %) – welche Position welchen trägt, liest der Import nicht, alle stehen mit 19 % da'
            in result['invoice_warnings'])


def test_only_the_rate_with_tax_counts(db, tmp_path):
    """Der zweite Satz ist an jeder Rechnung vorbelegt; trägt nur er Steuer, gilt er."""
    result = load(db, WisoFile().invoice(1, '2026001', TOTALNET=100.0, VAT1=0.0, VAT2=7.0, VAT2PERC=7, TOTALGROSS=107.0, positions=1), tmp_path)
    assert head_and_rates(db) == ([(1_000_000, 70_000, 1_070_000, 0.07)], [0.07])
    assert [text for text in only(result['invoice_warnings']) if 'Summe der Positionen' not in text] == []


@pytest.mark.parametrize('columns, text', [
    (dict(VAT2=None, VAT2PERC=7), None), (dict(VAT2=0.0, VAT2PERC=7), None),
    (dict(TOTALGROSS=120.0), 'Netto 100,00 € und Umsatzsteuer 19,00 € ergeben nicht das Brutto 120,00 €'),
    (dict(VAT1=0.0, TOTALGROSS=100.0), 'Umsatzsteuer 0,00 € passt nicht zu 100,00 € netto mit 19 %'),
    (dict(VAT1=0.0, VAT1PERC=0, TOTALGROSS=100.0), None), (dict(VAT1=None, VAT1PERC=None, TOTALGROSS=100.0), None),
    (dict(VAT1=19.05, TOTALGROSS=119.05), None), (dict(VAT1=19.10, TOTALGROSS=119.10), 'Umsatzsteuer 19,10 € passt nicht zu 100,00 € netto mit 19 %'),
    (dict(TOTALNET=-100.0, VAT1=-19.0, TOTALGROSS=-119.0), 'Summe der Positionen 100.00 € weicht vom Rechnungsnetto -100.00 € ab')])
def test_sums_that_do_not_add_up_are_named_and_kept(tmp_path, columns, text):
    data = read_wiso_database(WisoFile().invoice(1, '2026001', **columns).write(tmp_path / 'w.fdb'))
    assert data.invoices[0].warnings == ([text] if text else [])


# ── Die Regeln für sich ──────────────────────────────────────────────────────
def test_the_label_names_what_is_there():
    assert rules.invoice_label(WisoInvoice(number='7', date='2026-02-01', sum_gross=1234.5, buyer_company='Beispiel GmbH')) == (
        'Rechnung 7 vom 01.02.2026 über 1.234,50 € (Beispiel GmbH)')
    assert rules.invoice_label(WisoInvoice(sum_gross=math.nan)) == 'Rechnung ohne Nummer ohne Datum'
    assert rules.gross_minor(WisoInvoice(sum_gross=None)) == 0


def test_the_same_invoice_in_the_app_gives_no_note():
    invoice = WisoInvoice(number='7', date='2026-02-01', sum_gross=119.0)
    assert rules.invoice_other_in_app(invoice, '2026-02-01', 1_190_000, True) == '' == rules.invoice_other_in_app(invoice, '2026-02-01', 1_190_000, False)
    assert rules.invoice_other_in_app(invoice, '2026-02-01', 1_190_100, True) == (
        'Rechnung 7: in der App vom 01.02.2026 über 119,01 €, in der Datenbank vom 01.02.2026 über 119,00 €')
    assert rules.customer_other_in_app(WisoCustomer(display_name='A  B'), '1', 'a b') == '' == rules.customer_other_in_app(WisoCustomer(), '1', None)


# ── Abgebrochen ──────────────────────────────────────────────────────────────
def failing(*_args, **_kwargs):
    raise RuntimeError('Festplatte voll bei /srv/geheim')


def import_over_page(db, path, **fields):
    status, location = handlers.handle_wiso_fdb_import(db, {**uploaded(path), 'with_assets': ['1'], 'with_invoices': ['1'], 'confirm_existing': ['1'], **fields})
    assert status == 303 and 'geheim' not in location
    return query_of(location)


def test_an_import_that_breaks_off_says_what_is_already_there(db, tmp_path, monkeypatch, capsys):
    file = WisoFile().booking(4980, 1200, 10.0).booking(4980, 1200, 20.0).customer(4, 9008, 'Zweite GmbH').invoice(1, '2026001').write(tmp_path / 'w.fdb')
    execute(db, 'DELETE FROM ChartOfAccounts WHERE AccountNumber = 6850')
    with monkeypatch.context() as patch:
        patch.setattr(Database, 'link_bank_to_entries', failing)
        answer = import_over_page(db, file)
    text = ('Der Import ist mittendrin abgebrochen – Einzelheiten stehen im Server-Log. Schon übernommen: 2 Buchungen, 2 Kontakte, 1 Rechnung, '
            '1 Konto im Kontenrahmen. Ein weiterer Import ergänzt den Rest.')
    assert answer == {'wiso_fdb': 'error', 'msg': text} and stored_result()['failed'] == text and 'Festplatte voll' in capsys.readouterr().err
    page = PageMiscellaneous(db)
    assert f'<p class="errorColor">❌ {text}</p>' in page and 'geheim' not in page
    assert import_over_page(db, file)['wiso_fdb'] == 'ok' and 'failed' not in stored_result() and 'class="errorColor">❌' not in PageMiscellaneous(db)


def test_an_import_that_breaks_off_without_anything_new_says_what_it_does_not_know(db, tmp_path, monkeypatch):
    """Vorhandene Buchungen kann er schon ergänzt haben – nur, wenn es welche gibt und ihr Schritt durch ist (er ist eine Transaktion)."""
    with monkeypatch.context() as patch:
        patch.setattr(Database, 'link_bank_to_entries', failing)
        assert import_over_page(db, WisoFile().write(tmp_path / 'leer.fdb'), with_invoices=['0'])['msg'] == handlers.WISO_IMPORT_FAILED
    file = WisoFile().booking(4980, 1200, 10.0).write(tmp_path / 'w.fdb')
    import_over_page(db, file)
    with monkeypatch.context() as patch:
        patch.setattr(Database, 'link_bank_to_entries', failing)
        assert import_over_page(db, file)['msg'] == stored_result()['failed'] == (
            'Der Import ist abgebrochen – Einzelheiten stehen im Server-Log. Neu angelegt ist nichts, vorhandene Buchungen können aber schon ergänzt sein. '
            'Ein weiterer Import holt den Rest nach.')
        patch.setattr(Database, '_insert_wiso_bookings', failing)
        assert import_over_page(db, file)['msg'] == handlers.WISO_IMPORT_FAILED


def test_a_failed_import_does_not_leave_the_result_of_the_one_before(db, tmp_path, monkeypatch):
    file = WisoFile().booking(4980, 1200, 10.0).invoice(1, None).write(tmp_path / 'w.fdb')
    assert import_over_page(db, file)['wiso_fdb'] == 'ok' and 'Nicht übernommene Rechnungen' in PageMiscellaneous(db)
    monkeypatch.setattr(Database, 'import_wiso_fdb', failing)
    assert import_over_page(db, file)['msg'] == handlers.WISO_IMPORT_FAILED                          # nichts dazugekommen
    assert stored_result() == {'file': 'DB1.FDB', 'failed': handlers.WISO_IMPORT_FAILED}
    page = PageMiscellaneous(db)
    assert handlers.WISO_IMPORT_FAILED in page and 'Nicht übernommene Rechnungen' not in page


@pytest.mark.parametrize('counts', [1, 0])
def test_a_stock_that_cannot_be_counted_gives_the_plain_sentence(db, tmp_path, monkeypatch, counts):
    """Der Fehler kann die Datenbank selbst betreffen: nach dem Import (``counts`` = 1) oder schon davor."""
    file = WisoFile().booking(4980, 1200, 10.0).write(tmp_path / 'w.fdb')
    original, calls = Database.wiso_import_counts, []

    def counting(self):
        calls.append(1)
        return original(self) if len(calls) <= counts else failing()

    monkeypatch.setattr(Database, 'wiso_import_counts', counting)
    monkeypatch.setattr(Database, 'link_bank_to_entries', failing)
    assert import_over_page(db, file)['msg'] == handlers.WISO_IMPORT_FAILED and len(calls) == counts + 1
    assert query(db, 'SELECT COUNT(*) FROM Bookings') == [(counts,)]


# ── Die Seite ────────────────────────────────────────────────────────────────
def test_the_answer_counts_what_was_left_out(db, tmp_path):
    file = WisoFile().customer(4, None, 'Ohne Nummer GmbH').invoice(1, '2026001').invoice(2, None).invoice(3, '2026001', gross=20.0)
    assert import_over_page(db, file.write(tmp_path / 'w.fdb'))['refused'] == '3'
    page = PageMiscellaneous(db)
    for text in ('Nicht übernommene Rechnungen &ndash; 2', 'Nicht übernommene Kunden &ndash; 1', 'Ohne Nummer GmbH: ohne Kundennummer'):
        assert text in page
    assert "+ nr + (nr === 1 ? ' Punkt' : ' Punkte') + ' nicht \\u00fcbernommen \\u2013 siehe unten'" in FDB_MESSAGE and "parseInt(p.get('refused') || '0')" in FDB_MESSAGE
    before = stock(db)
    assert import_over_page(db, file.write(tmp_path / 'w.fdb'))['refused'] == '3' and stock(db) == before


@pytest.mark.parametrize('key, kind, title', [
    ('errors', 'warn', 'Nicht gelungen'), ('invoices_refused', 'warn', 'Nicht übernommene Rechnungen'), ('invoices_differ', 'warn', 'Rechnungen, die in der App anders stehen'),
    ('customers_refused', 'warn', 'Nicht übernommene Kunden'), ('customers_differ', 'info', 'Kunden, die in der App anders heißen'),
    ('countries_unknown', 'warn', 'Länder, die die App nicht kennt')])
def test_each_list_is_one_item_with_its_lines_masked(key, kind, title):
    ((found, html),) = _fdb_list_items({key: ['<b>eins</b>', 'zwei', 3]})
    assert found == kind and f'{title} &ndash; 2</h3>' in html and '<li>&lt;b&gt;eins&lt;/b&gt;</li><li>zwei</li>' in html
    assert _fdb_list_items({key: []}) == _fdb_list_items({key: 'Text'}) == _fdb_list_items({}) == []


def test_the_counters_read_as_sentences():
    def notices(**result):
        return [(kind, html.replace('\ufe0f', '')) for kind, html in _import_notice_items(result)]

    assert notices(accounts_filled=1) == [('info', '<p>ℹ 1 schon importierte Buchung hatte auf einer Seite kein Konto; der Import hat es nachgetragen.</p>')]
    assert '3 schon importierte Buchungen hatten auf einer Seite' in notices(accounts_filled=3)[0][1]
    for key, one, many in (('accounts_unclear', '1 schon importierte Buchung hat auf einer Seite kein Konto', '2 schon importierte Buchungen haben auf einer'),
                           ('unresolved_accounts', '1 Kontoseite neuer Buchungssätze blieb leer', '2 Kontoseiten neuer Buchungssätze blieben leer'),
                           ('cut_texts', '1 Text ließ sich nicht', '2 Texte ließen sich nicht')):
        assert [(kind, text in html) for (kind, html), text in zip(notices(**{key: 1}) + notices(**{key: 2}), (one, many))] == [('warn', True)] * 2
    assert notices(accounts_filled=0, unresolved_accounts=0, cut_texts=0) == notices(accounts_filled='viele', unresolved_accounts=None, cut_texts=[]) == []


def test_a_long_list_ends_with_the_number_of_the_rest():
    ((_kind, html),) = _fdb_list_items({'invoices_refused': [f'Rechnung {number}' for number in range(100)]})
    assert '&ndash; 100</h3>' in html and html.count('<li>') == 41 and '… und 60 weitere' in html
