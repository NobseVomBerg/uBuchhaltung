# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Bankbewegungen aus den Kontoumsätzen der WISO-Datenbank (Zweig ``feat/wiso-kontoumsaetze``).

* **Leser** (``WisoDatabase.bank_accounts``, ``bank_lines``, ``WisoBooking.bank_line``): eigene Konten, Umsätze und die Kette Satz → Zahlung → Umsatz; fehlt eine
  der Tabellen oder eine Spalte, ist alles leer und ``check()`` meldet nichts Neues; ein Lesefehler bricht nichts ab, eine Grenze des Lesers (``OdsLimit``) schon.
* **Import** (``_plan_wiso_bank_accounts``, ``_create_wiso_bank_accounts``, ``_insert_wiso_bank_movements``): je Umsatz eine Bewegung, die Sätze werden ihre Kinder;
  Zahlungskonten nur im Bereich 1800–1899, nur ohne Konto derselben Nummer, ohne Konto derselben IBAN und ohne Buchungssatz auf der Nummer, geplant vor und angelegt nach dem
  Lesen; was nicht übernommen wird, steht im Ergebnis; ein zweiter Lauf ändert nichts; nichts im Replay-Log.
* **Ergebnisseite** (``_fdb_bank_lines``): je Zähler eine Zeile, Kontonummern maskiert.

Alle Namen, IBANs, Kategorien und Beträge sind erfunden.
"""
import csv as _csv
import dataclasses
import os
import sqlite3
from contextlib import closing
from decimal import Decimal

import pytest

import db.wiso_fdb_import as fdb_import
import server.handlers as handlers
import userctx
from db import Database
from importers.wiso_fdb import BANK_COLUMNS, EURO_MARKS, OdsLimit, WisoBankAccount, WisoBankLine, WisoDatabase
from importers.wiso_fdb.catalog import Catalog
from money import MAX_PARSED_AMOUNT, round_to_cent, to_minor
from server.pages_miscellaneous import _import_notices
from tests.datev_helpers import confirmed_export
from tests.entry_form_helpers import bank_account, csv_export, euer, execute, minor, query, wiso_database, wiso_row
from tests.fdb_builder import INT64, LONG, SHORT, TEXT, TIMESTAMP, VARYING, Column, FdbBuilder
from tests.shortcuts import dashboard, fdb_bank_lines
from tests.wiso_bank_helpers import IBAN, IBAN_2, T_ACCOUNTS, T_CATEGORIES, T_LINES, T_PAYMENTS, account, add_bank_tables, bank_tables, line

#: Die Kontenrahmen der Quelle: SKR03 → SKR04 (1200 → 1800 gehört schon zum Standard der Testdatenbank, 1000 → 1600 auch)
CHART = ((1210, 1810, 'Zweite Bank'), (1220, 1820, 'Dritte Bank'), (1230, 1830, 'Vierte Bank'), (1400, 1500, 'Forderungen'), (3300, 3300, 'Wareneingang'))


def _wiso(tmp_path, rows=None, bank=None, name='db.fdb', chart=CHART, **kwargs):
    rows = [wiso_row(4980, 1200, 10.0, 'B-1')] if rows is None else rows
    return wiso_database(tmp_path / name, rows, extra_chart=chart, bank=bank, **kwargs)


def _first_bank(**kwargs):
    """Ein Konto (Quelle Nr. 1 ↔ SKR03 1200 ↔ SKR04 1800) mit einem Umsatz Nr. 5, zu dem der Satz mit der Zahlung 11 gehört."""
    parts = dict(accounts=[account(1, 1200)], lines=[line(5)], payments=[(11, 5)])
    parts.update(kwargs)
    return bank_tables(**parts)


def _bank_row(ref='B-1', payment=11, gross=10.0, **extra):
    return wiso_row(4980, 1200, gross, ref, PAYMENTID=payment, **extra)


def _read_bank(path):
    with WisoDatabase(str(path)) as wiso:
        return wiso.bank_accounts(), wiso.bank_lines(), wiso.bookings()


# ══ A. Der Leser ═════════════════════════════════════════════════════════════

def test_a_source_without_the_tables_has_no_accounts_no_lines_and_no_link(tmp_path):
    path = wiso_database(tmp_path / 'db.fdb', [wiso_row(4980, 1200, 10.0, 'A-1')], extra_chart=CHART)
    with WisoDatabase(str(path)) as wiso:
        data = wiso.read()
    assert data.bank_accounts == [] and data.bank_lines == [] and data.bank_unreadable is False
    assert [booking.bank_line for booking in data.bookings] == [None] and len(data.bookings) == 1


@pytest.mark.parametrize('missing', [T_ACCOUNTS, T_LINES, T_PAYMENTS], ids=['Konten', 'Umsätze', 'Zahlungen'])
def test_when_one_of_the_three_tables_is_missing_there_is_nothing_to_read(tmp_path, missing):
    path = _wiso(tmp_path, [_bank_row()], _first_bank(skip=[missing]))
    accounts, lines, bookings = _read_bank(path)
    assert accounts == [] and lines == [] and [booking.bank_line for booking in bookings] == [None]
    with WisoDatabase(str(path)) as wiso:
        assert wiso.read().bank_unreadable is False


@pytest.mark.parametrize('table, column', [(table, column) for table, columns in BANK_COLUMNS.items() for column in columns],
                         ids=lambda value: str(value))
def test_when_a_required_column_is_missing_there_is_nothing_to_read(tmp_path, table, column):
    path = _wiso(tmp_path, [_bank_row()], _first_bank(drop={table: [column]}))
    accounts, lines, bookings = _read_bank(path)
    assert accounts == [] and lines == [] and [booking.bank_line for booking in bookings] == [None]


def test_the_check_of_the_source_names_nothing_new_with_or_without_the_tables(tmp_path):
    without = wiso_database(tmp_path / 'a.fdb', [wiso_row(4980, 1200, 10.0, 'A-1')], extra_chart=CHART)
    with_tables = _wiso(tmp_path, [_bank_row()], _first_bank(), name='b.fdb')
    partial = _wiso(tmp_path, [_bank_row()], _first_bank(skip=[T_PAYMENTS]), name='c.fdb')
    with WisoDatabase(str(without)) as plain:
        expected = plain.check()
    for path in (with_tables, partial):
        with WisoDatabase(str(path)) as wiso:
            assert wiso.check() == expected
            assert not any(word in hint for hint in wiso.check()[1] for word in (T_LINES, T_PAYMENTS, T_ACCOUNTS, T_CATEGORIES))


def test_only_a_row_with_a_positive_whole_financial_account_is_an_own_account(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200), account(2, None), account(3, 0), account(4, -5), account(5, 1000), account(6, 1210, label='Zweit')])
    accounts, _lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [(item.source_id, item.account) for item in accounts] == [(1, 1800), (5, 1600), (6, 1810)]


def test_an_account_that_the_chart_does_not_know_has_no_number_and_the_others_keep_theirs(tmp_path):
    bank = bank_tables(accounts=[account(1, 9999), account(2, 1200)])
    accounts, _lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [(item.source_id, item.account) for item in accounts] == [(1, None), (2, 1800)]


def test_an_account_has_its_texts_without_blanks_in_the_iban_and_the_bic(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200, label='  Haupt\nkonto ', bank_name=' Testbank ', iban='DE00 0000 0000 0000 0000 01', bic=' TESTDE00 XXX ')])
    (item,), _lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert item == WisoBankAccount(source_id=1, account=1800, label='Haupt konto', bank_name='Testbank', iban=IBAN, bic='TESTDE00XXX')


def test_the_accounts_come_in_the_order_of_their_numbers(tmp_path):
    bank = bank_tables(accounts=[account(9, 1210), account(2, 1200), account(5, 1220)])
    accounts, _lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [item.source_id for item in accounts] == [2, 5, 9]


def test_a_line_has_its_amount_with_sign_in_minor_units_and_its_account_day_and_texts(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-10.006, day='2026-01-05 13:14:15', text='Zeile eins\nZeile zwei ', recipient=' Empfänger ',
                                                                recipient_account='DE00 0000 0000 0000 0000 99')])
    _accounts, (item,), _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert item == WisoBankLine(source_id=5, account=1800, account_iban=IBAN, date='2026-01-05', amount=-100100, euro=True, text='Zeile eins Zeile zwei',
                                recipient='Empfänger', recipient_account='DE00000000000000000099', category='')


def test_the_lines_come_in_the_order_of_their_numbers(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(8), line(3), line(5)])
    _accounts, lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [item.source_id for item in lines] == [3, 5, 8]


@pytest.mark.parametrize('currency, euro', [('EUR', True), (' EUR ', True), ('\x80', True), ('USD', False), ('eur', False), ('EURO', False), ('', False), (None, False)],
                         ids=['EUR', 'EUR-mit-Rand', 'Eurozeichen', 'USD', 'klein', 'EURO', 'leer', 'None'])
def test_a_line_is_in_euro_only_with_one_of_the_marks(tmp_path, currency, euro):
    assert '\x80' in EURO_MARKS and 'EUR' in EURO_MARKS
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, currency=currency)])
    _accounts, (item,), _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert item.euro is euro


@pytest.mark.parametrize('day, expected', [('2026-01-05', '2026-01-05'), ('2026-01-05 12:00:00', '2026-01-05'), ('05.01.2026', None), ('kaputt', None), ('', None),
                                           (None, None), ('2026-1-5', None), ('26-01-05', None)])
def test_the_day_of_a_line_is_only_an_iso_text(tmp_path, day, expected):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, day=day)], date_type=VARYING)
    _accounts, (item,), _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert item.date == expected


def test_a_number_as_the_day_of_a_line_is_no_day(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, day=20260105)], date_type=LONG)
    _accounts, (item,), _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert item.date is None


def test_a_timestamp_column_gives_the_day(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, day='2026-03-04 05:06:07')], date_type=TIMESTAMP)
    _accounts, (item,), _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert item.date == '2026-03-04'


def test_a_number_that_comes_twice_is_one_line_the_first(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(7, amount=-1.0), line(7, amount=-2.0), line(8, amount=-3.0)])
    _accounts, lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [(item.source_id, item.amount) for item in lines] == [(7, -10000), (8, -30000)]


def test_a_line_without_a_number_is_no_line(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(None), line(4)])
    _accounts, lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [item.source_id for item in lines] == [4]


@pytest.mark.parametrize('amount', [float('nan'), float('inf'), float('-inf'), None], ids=['NaN', 'plus-unendlich', 'minus-unendlich', 'NULL'])
def test_an_amount_that_is_not_finite_or_missing_is_none(tmp_path, amount):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=amount)])
    _accounts, (item,), _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert item.amount is None


@pytest.mark.parametrize('amount, minor_units', [(-10.006, -100100), (10.0, 100000), (0.125, 1300), (-0.125, -1300), (1.005, 10100), (-1.005, -10100), (2.675, 26800),
                                                 (0.004, 0), (-0.004, 0), (0.005, 100), (-0.005, -100), (999999999999.99, 9999999999999900)],
                         ids=repr)
def test_an_amount_is_a_whole_number_of_minor_units_rounded_once_to_the_cent(tmp_path, amount, minor_units):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=amount)])
    _accounts, (item,), _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert type(item.amount) is int and item.amount == minor_units == to_minor(round_to_cent(amount))


@pytest.mark.parametrize('amount', [float(MAX_PARSED_AMOUNT), -float(MAX_PARSED_AMOUNT), 1e15, -1e15, 1.5e300], ids=repr)
def test_an_amount_from_a_trillion_on_is_none(tmp_path, amount):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=amount), line(6, amount=-5.0)])
    _accounts, lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [(item.source_id, item.amount) for item in lines] == [(5, None), (6, -50000)]


@pytest.mark.parametrize('value', [True, False, 'x', '12.5', b'1', [1.0]], ids=repr)
def test_an_amount_that_is_a_flag_or_a_text_is_none(tmp_path, monkeypatch, value):
    path = _wiso(tmp_path, bank=_first_bank())
    with WisoDatabase(str(path)) as wiso:
        original = wiso.catalog.rows

        def rows(table, *args, **kwargs):
            for row in original(table, *args, **kwargs):
                if table == T_LINES:
                    row = dict(row, AMOUNT=value)
                yield row

        monkeypatch.setattr(wiso.catalog, 'rows', rows)
        (item,) = wiso.bank_lines()
    assert item.amount is None


def _failing_columns(monkeypatch, error):
    """Das Nachsehen der Spalten der Tabelle der Kontoumsätze wirft ``error`` (die der anderen Tabellen bleiben, wie sie sind)."""
    original = Catalog.columns

    def columns(self, relation, *args, **kwargs):
        if relation == self.relation_id.get(T_LINES):
            raise error
        return original(self, relation, *args, **kwargs)

    monkeypatch.setattr(Catalog, 'columns', columns)


def test_a_failure_while_looking_up_the_columns_is_an_unreadable_note_and_the_bookings_are_still_read(tmp_path, monkeypatch):
    path = _wiso(tmp_path, [_bank_row('K-1', 11)], _first_bank())
    _failing_columns(monkeypatch, RuntimeError('geheimer Pfad C:/x/y'))
    with WisoDatabase(str(path)) as wiso:
        data = wiso.read()
    assert data.bank_unreadable is True and data.bank_accounts == [] and data.bank_lines == []
    assert len(data.bookings) == 1 and data.bookings[0].bank_line is None


def test_a_limit_of_the_reader_while_looking_up_the_columns_is_not_swallowed(tmp_path, monkeypatch):
    path = _wiso(tmp_path, [_bank_row('K-1', 11)], _first_bank())
    _failing_columns(monkeypatch, OdsLimit())
    with WisoDatabase(str(path)) as wiso:
        with pytest.raises(OdsLimit):
            wiso.read()


def test_a_line_on_an_unknown_account_has_no_account(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, account_id=99), line(6, account_id=None), line(7, account_id=1)])
    _accounts, lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [(item.source_id, item.account) for item in lines] == [(5, None), (6, None), (7, 1800)]


def test_a_line_on_a_foreign_account_of_the_source_has_no_account(tmp_path):
    """Ein Konto ohne Sachkonto (z. B. das eines Kunden) ist kein eigenes: Umsätze darauf haben kein Zahlungskonto."""
    bank = bank_tables(accounts=[account(1, 1200), account(2, None)], lines=[line(5, account_id=2)])
    _accounts, (item,), _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert item.account is None


def test_a_line_takes_the_label_of_its_category_and_none_when_it_is_unknown_or_missing(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, category=3), line(6, category=99), line(7, category=None)], categories=[(3, ' Kategorie A '), (4, 'Kategorie B')])
    _accounts, lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [item.category for item in lines] == ['Kategorie A', '', '']


@pytest.mark.parametrize('how', ['skip', 'drop-label', 'drop-id'])
def test_without_the_table_of_categories_or_a_column_of_it_the_category_is_empty(tmp_path, how):
    options = {'skip': dict(skip=[T_CATEGORIES]), 'drop-label': dict(drop={T_CATEGORIES: ['LABEL']}), 'drop-id': dict(drop={T_CATEGORIES: ['ID']})}[how]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, category=3)], categories=[(3, 'Kategorie A')], **options)
    accounts, lines, _bookings = _read_bank(_wiso(tmp_path, bank=bank))
    assert [item.source_id for item in accounts] == [1] and [(item.source_id, item.category) for item in lines] == [(5, '')]


def test_a_booking_names_its_line_through_the_payment(tmp_path):
    rows = [_bank_row('K-1', payment=11), _bank_row('K-2', payment=12), _bank_row('K-3', payment=None), _bank_row('K-4', payment=77), _bank_row('K-5', payment=13)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5), line(6)], payments=[(11, 5), (12, 6), (13, 99), (14, 5)])
    _accounts, _lines, bookings = _read_bank(_wiso(tmp_path, rows, bank))
    assert [booking.bank_line for booking in bookings] == [5, 6, None, None, None]


def test_a_payment_of_a_line_that_the_source_does_not_have_names_no_line(tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5)], payments=[(11, 5), (12, 40)])
    _accounts, _lines, bookings = _read_bank(_wiso(tmp_path, [_bank_row('K-1', 11), _bank_row('K-2', 12)], bank))
    assert [booking.bank_line for booking in bookings] == [5, None]


def test_a_failure_in_the_tables_gives_nothing_and_a_note_while_the_bookings_are_still_read(tmp_path, monkeypatch):
    path = _wiso(tmp_path, [_bank_row('K-1', 11)], _first_bank())
    with WisoDatabase(str(path)) as wiso:
        original = wiso.catalog.rows

        def rows(table, *args, **kwargs):
            if table == T_LINES:
                raise RuntimeError('geheimer Pfad C:/x/y')
            return original(table, *args, **kwargs)

        monkeypatch.setattr(wiso.catalog, 'rows', rows)
        data = wiso.read()
    assert data.bank_unreadable is True and data.bank_accounts == [] and data.bank_lines == []
    assert len(data.bookings) == 1 and data.bookings[0].bank_line is None


def test_a_limit_of_the_reader_in_the_tables_is_not_swallowed(tmp_path, monkeypatch):
    path = _wiso(tmp_path, [_bank_row('K-1', 11)], _first_bank())
    with WisoDatabase(str(path)) as wiso:
        original = wiso.catalog.rows

        def rows(table, *args, **kwargs):
            if table == T_ACCOUNTS:
                raise OdsLimit()
            return original(table, *args, **kwargs)

        monkeypatch.setattr(wiso.catalog, 'rows', rows)
        with pytest.raises(OdsLimit):
            wiso.read()


def test_the_tables_are_read_once(tmp_path, monkeypatch):
    path = _wiso(tmp_path, [_bank_row('K-1', 11)], _first_bank())
    with WisoDatabase(str(path)) as wiso:
        original, seen = wiso.catalog.rows, []

        def rows(table, *args, **kwargs):
            seen.append(table)
            return original(table, *args, **kwargs)

        monkeypatch.setattr(wiso.catalog, 'rows', rows)
        wiso.bank_accounts()
        wiso.bank_lines()
        wiso.read()
    assert seen.count(T_LINES) == 1 and seen.count(T_ACCOUNTS) == 1 and seen.count(T_PAYMENTS) == 1


@pytest.mark.parametrize('column, value', [('ID', True), ('FINANCIALACCOUNT', True)], ids=['Nummer-ist-bool', 'Sachkonto-ist-bool'])
def test_a_flag_is_neither_a_number_nor_a_financial_account(tmp_path, monkeypatch, column, value):
    path = _wiso(tmp_path, bank=_first_bank())
    with WisoDatabase(str(path)) as wiso:
        original = wiso.catalog.rows

        def rows(table, *args, **kwargs):
            for row in original(table, *args, **kwargs):
                if table == T_ACCOUNTS:
                    row = dict(row, **{column: value})
                yield row

        monkeypatch.setattr(wiso.catalog, 'rows', rows)
        assert wiso.bank_accounts() == []


# ══ B. Der Import ════════════════════════════════════════════════════════════

@pytest.fixture
def db(tmp_db):
    bank_account(tmp_db, 'Quellen-Bank', 1800)
    return tmp_db


@pytest.fixture
def logged(monkeypatch):
    """Die Einträge, die ins Replay-Log gehen: ``(SQL, Parameter, Beschreibung)``."""
    entries = []
    monkeypatch.setattr(Database, '_log_sql', lambda self, sql, params, description: entries.append((sql, params, description)))
    return entries


def _import(db, path, **kwargs):
    result = db.import_wiso_fdb(path, with_assets=False, with_invoices=False, **kwargs)
    assert result['errors'] == [] and result['blocker'] == [], result
    return result


def _counts(result):
    return {key: result[key] for key in ZERO}


ZERO = {'bank_accounts_created': [], 'bank_movements': 0, 'bank_movements_open': 0, 'bank_movements_known': 0, 'bank_movements_differ': 0, 'bank_entries_linked': 0,
        'bank_entries_missing': 0, 'bank_unbalanced': 0, 'bank_lines_unusable': 0, 'bank_lines_booked': 0, 'bank_lines_unassigned': 0,
        'bank_accounts_unassigned': [], 'bank_lines_blocked': 0, 'bank_accounts_blocked': []}


def _movements(db):
    """Die Bankbewegungen: ``(Tag, Konto, Betrag, Text, Empfänger, Konto des Empfängers, Währung, Kategorie)`` nach ID."""
    return query(db, "SELECT DateBooking, Account_ID, Amount, Text, RecipientClient, ForeignBankAccount, Currency, Category_ID FROM Bookings WHERE BookingType = 'bank' ORDER BY ID")


def _movement_ids(db):
    return [row[0] for row in query(db, "SELECT ID FROM Bookings WHERE BookingType = 'bank' ORDER BY ID")]


def _parents(db):
    """``{Belegnummer: Bewegung}`` der Sätze (``None``: frei)."""
    return dict(query(db, "SELECT DocumentNumber, ParentBooking_ID FROM Bookings WHERE BookingType = 'entry'"))


def _notes(db):
    """``{Booking_ID: (SourceRow, Stamp, StackText)}``."""
    return {row[0]: row[1:] for row in query(db, 'SELECT Booking_ID, SourceRow, Stamp, StackText FROM BookingSources')}


def _snapshot(db):
    return (query(db, 'SELECT * FROM Bookings ORDER BY ID'), query(db, 'SELECT * FROM BookingSources ORDER BY Booking_ID'),
            query(db, 'SELECT * FROM Accounts ORDER BY ID'), query(db, 'SELECT * FROM Categories ORDER BY ID'))


def _account_id(db, skr=1800):
    return query(db, 'SELECT ID FROM Accounts WHERE SKRAccount = ?', (skr,))[0][0]


def _two_lines(tmp_path, name='db.fdb', **kwargs):
    """Zwei Sätze (Aufwand an Bank), je mit einer Zahlung, die auf je einen Umsatz des Kontos 1 (SKR04 1800) zeigt."""
    rows = [_bank_row('B-1', 11, 10.0, text='Porto'), _bank_row('B-2', 12, 20.0, text='Marken', ACCOUNTINGID=702)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-10.0, day='2026-01-05 00:00:00', text='Porto Januar', recipient='Post A'),
                                                             line(6, amount=-20.0, day='2026-01-06 00:00:00', text='Marken Januar', recipient='Post B')],
                       payments=[(11, 5), (12, 6)])
    return _wiso(tmp_path, rows, bank, name=name, **kwargs)


def _plain(tmp_path, name='plain.fdb'):
    """Dieselben Sätze wie ``_two_lines``, aber die Quelle hat die Tabellen der Kontoumsätze nicht."""
    return _wiso(tmp_path, [wiso_row(4980, 1200, 10.0, 'B-1', text='Porto'), wiso_row(4980, 1200, 20.0, 'B-2', text='Marken', ACCOUNTINGID=702)], name=name)


def test_a_source_without_the_tables_changes_nothing_and_reports_zeros(db, tmp_path):
    stock = _snapshot(db)
    result = _import(db, _plain(tmp_path))

    assert _counts(result) == ZERO
    assert _movements(db) == [] and set(_parents(db)) == {'B-1', 'B-2'} and set(_parents(db).values()) == {None}
    assert _snapshot(db)[2] == stock[2]                                       # kein neues Zahlungskonto
    assert _notes(db) and not [row for row in query(db, 'SELECT SourceRow FROM BookingSources') if row[0] is None]


def test_every_line_becomes_a_movement_and_its_entries_become_its_children(db, tmp_path):
    result = _import(db, _two_lines(tmp_path))

    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_movements_open'], result['bank_movements_known']) == (2, 2, 0, 0)
    assert (result['bank_lines_unusable'], result['bank_lines_unassigned'], result['bank_lines_blocked']) == (0, 0, 0) and 'bank_lines_cash' not in result
    account = _account_id(db)
    assert _movements(db) == [('2026-01-05', account, minor('-10.00'), 'Porto Januar', 'Post A', 'DE00000000000000000099', 'EUR', None),
                              ('2026-01-06', account, minor('-20.00'), 'Marken Januar', 'Post B', 'DE00000000000000000099', 'EUR', None)]
    first, second = _movement_ids(db)
    assert _parents(db) == {'B-1': first, 'B-2': second}
    assert query(db, "SELECT DISTINCT BookingType FROM Bookings WHERE ParentBooking_ID IS NOT NULL") == [('entry',)]
    assert query(db, "SELECT COUNT(*) FROM Bookings WHERE BookingType = 'bank'") == [(2,)]


def test_the_amount_of_a_movement_is_exact_in_minor_units_with_the_sign_of_the_source(db, tmp_path):
    rows = [_bank_row('B-1', 11, 10.0), _bank_row('B-2', 12, 10.0, ACCOUNTINGID=702)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-1234.56), line(6, amount=0.07)], payments=[(11, 5), (12, 6)])
    _import(db, _wiso(tmp_path, rows, bank))
    assert [row[2] for row in _movements(db)] == [minor('-1234.56'), minor('0.07')]


@pytest.mark.parametrize('recipient_account, stored', [('DE00000000000000000099', 'DE00000000000000000099'), ('DE00-0000-99', None), ('A' * 34, 'A' * 34), ('A' * 35, None),
                                                       ('', None), ('Ü12345', None)],
                         ids=['gültig', 'Bindestrich', '34-Zeichen', '35-Zeichen', 'leer', 'Umlaut'])
def test_the_account_of_the_recipient_is_kept_only_when_it_is_ascii_alphanumeric_up_to_34_characters(db, tmp_path, recipient_account, stored):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, recipient_account=recipient_account)], payments=[(11, 5)])
    _import(db, _wiso(tmp_path, [_bank_row()], bank))
    assert _movements(db)[0][5] == stored


def test_the_texts_of_a_movement_are_cut_at_2000_characters_and_an_empty_recipient_is_none(db, tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, text='t' * 2100, recipient='r' * 2100), line(6, recipient='')], payments=[(11, 5)])
    _import(db, _wiso(tmp_path, [_bank_row()], bank))
    first, second = _movements(db)
    assert first[3] == 't' * 2000 and first[4] == 'r' * 2000
    assert second[4] is None


def test_a_line_without_an_entry_becomes_an_open_movement(db, tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5), line(6, amount=-30.0, day='2026-01-07 00:00:00')], payments=[(11, 5)])
    result = _import(db, _wiso(tmp_path, [_bank_row('B-1', 11)], bank))

    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_movements_open']) == (2, 1, 1)
    first, second = _movement_ids(db)
    assert _parents(db) == {'B-1': first}
    assert query(db, 'SELECT COUNT(*) FROM Bookings WHERE ParentBooking_ID = ?', (second,)) == [(0,)]


def test_a_line_with_several_entries_in_several_groups_has_them_all_as_children(db, tmp_path):
    rows = [_bank_row('B-1', 11, 10.0, ACCOUNTINGID=701), _bank_row('B-2', 11, 20.0, ACCOUNTINGID=702), _bank_row('B-3', 11, 5.0, ACCOUNTINGID=703)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-35.0)], payments=[(11, 5)])
    result = _import(db, _wiso(tmp_path, rows, bank))

    (movement,) = _movement_ids(db)
    assert _parents(db) == {'B-1': movement, 'B-2': movement, 'B-3': movement}
    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_movements_open']) == (1, 3, 0)


def test_two_payments_of_one_line_put_their_entries_under_the_same_movement(db, tmp_path):
    rows = [_bank_row('B-1', 11, 10.0), _bank_row('B-2', 12, 20.0, ACCOUNTINGID=702)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-30.0)], payments=[(11, 5), (12, 5)])
    result = _import(db, _wiso(tmp_path, rows, bank))
    (movement,) = _movement_ids(db)
    assert set(_parents(db).values()) == {movement} and result['bank_entries_linked'] == 2


def test_a_row_of_the_source_without_a_payment_stays_free(db, tmp_path):
    rows = [_bank_row('B-1', 11), _bank_row('B-2', None, 20.0, ACCOUNTINGID=702)]
    _import(db, _wiso(tmp_path, rows, _first_bank()))
    (movement,) = _movement_ids(db)
    assert _parents(db) == {'B-1': movement, 'B-2': None}


# ── Zahlungskonten, die der Import anlegt ───────────────────────────────────────────────────

#: Konten an den Grenzen des Bereichs 1800–1899 (SKR03 → SKR04), dazu die der Testdatenbank
EDGE_CHART = CHART + ((1100, 1799, 'Davor'), (1290, 1899, 'Letzte Bank'), (1295, 1900, 'Danach'))


def _created(db, skr=1800):
    return query(db, 'SELECT Name, Number, BIC, BankName, IsCash, SKRAccount FROM Accounts WHERE SKRAccount = ?', (skr,))


def _one_account(tmp_path, **account_kwargs):
    """Ein Konto 1 (SKR04 1800) mit einem Umsatz; der Satz dazu zeigt über die Zahlung 11 auf ihn."""
    bank = bank_tables(accounts=[account(1, 1200, **account_kwargs)], lines=[line(5)], payments=[(11, 5)])
    return _wiso(tmp_path, [_bank_row()], bank)


def test_a_payment_account_that_the_app_lacks_is_created_from_the_source(tmp_db, tmp_path):
    assert _created(tmp_db) == []
    result = _import(tmp_db, _one_account(tmp_path))

    assert result['bank_accounts_created'] == [1800] and result['bank_movements'] == 1
    assert _created(tmp_db) == [('Hauptkonto', IBAN, 'TESTDE00XXX', 'Testbank', 0, 1800)]            # IsCash 0
    assert _movements(tmp_db)[0][1] == _account_id(tmp_db)


@pytest.mark.parametrize('source_account, skr, created', [(1100, 1799, False), (1200, 1800, True), (1290, 1899, True), (1295, 1900, False), (1400, 1500, False)],
                         ids=['1799', '1800', '1899', '1900', '1500'])
def test_a_payment_account_is_created_only_in_the_range_1800_to_1899(tmp_db, tmp_path, source_account, skr, created):
    bank = bank_tables(accounts=[account(1, source_account)], lines=[line(5)], payments=[(11, 5)])
    result = _import(tmp_db, _wiso(tmp_path, [_bank_row()], bank, chart=EDGE_CHART))

    assert result['bank_accounts_created'] == ([skr] if created else [])
    assert bool(_created(tmp_db, skr)) is created
    assert (result['bank_movements'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == ((1, 0, []) if created else (0, 1, [skr]))


def test_only_an_account_with_a_line_is_created(tmp_db, tmp_path):
    bank = bank_tables(accounts=[account(1, 1200), account(2, 1210, label='Ohne Umsatz')], lines=[line(5)], payments=[(11, 5)])
    result = _import(tmp_db, _wiso(tmp_path, [_bank_row()], bank))
    assert result['bank_accounts_created'] == [1800] and _created(tmp_db, 1810) == []


def test_an_account_whose_number_the_app_already_has_is_not_created_again(db, tmp_path):
    before = query(db, 'SELECT ID, Name, Number FROM Accounts ORDER BY ID')
    result = _import(db, _one_account(tmp_path, label='Anderer Name'))
    assert result['bank_accounts_created'] == [] and query(db, 'SELECT ID, Name, Number FROM Accounts ORDER BY ID') == before
    assert result['bank_movements'] == 1


def test_no_account_is_created_in_a_stock_with_entries_of_an_earlier_import(tmp_db, tmp_path):
    _import(tmp_db, _plain(tmp_path))
    result = _import(tmp_db, _two_lines(tmp_path))

    assert result['bank_accounts_created'] == [] and _created(tmp_db) == []
    assert (result['bank_movements'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (0, 2, [1800])


@pytest.mark.parametrize('label, bank_name, name', [('Hauptkonto', 'Testbank', 'Hauptkonto'), ('', 'Testbank', 'Testbank'), ('   ', 'Testbank', 'Testbank'), (None, None, 'Bankkonto 1800'),
                                                    ('', '', 'Bankkonto 1800'), ('x' * 130, 'Testbank', 'x' * 104)],
                         ids=['Bezeichnung', 'Bank', 'Leerraum', 'None', 'beides-leer', 'zu-lang'])
def test_the_name_of_a_created_account_comes_from_the_label_then_the_bank_then_the_number(tmp_db, tmp_path, label, bank_name, name):
    _import(tmp_db, _one_account(tmp_path, label=label, bank_name=bank_name))
    assert _created(tmp_db)[0][0] == name


def test_a_name_that_is_taken_gets_the_number_in_brackets(tmp_db, tmp_path):
    _insert_account(tmp_db, 'Hauptkonto', 1810)
    result = _import(tmp_db, _one_account(tmp_path, label='Hauptkonto', iban=IBAN_2))
    assert result['bank_accounts_created'] == [1800] and _created(tmp_db)[0][0] == 'Hauptkonto (1800)'


@pytest.mark.parametrize('taken, name', [(['Hauptkonto', 'Hauptkonto (1800)'], 'Hauptkonto (1800/2)'),
                                         (['Hauptkonto', 'Hauptkonto (1800)', 'Hauptkonto (1800/2)'], 'Hauptkonto (1800/3)')], ids=['zweimal', 'dreimal'])
def test_an_account_is_always_created_a_taken_name_gets_a_running_number_after_the_number(tmp_db, tmp_path, taken, name):
    for skr, taken_name in zip((1810, 1820, 1830), taken):
        _insert_account(tmp_db, taken_name, skr)
    result = _import(tmp_db, _one_account(tmp_path, label='Hauptkonto', iban=IBAN_2))
    assert result['bank_accounts_created'] == [1800] and _created(tmp_db)[0][0] == name
    assert (result['bank_movements'], result['bank_lines_unassigned']) == (1, 0)


@pytest.mark.parametrize('iban, stored', [(IBAN, IBAN), ('DE00 0000 0000 0000 0000 01', IBAN), ('de00 0000 0000 0000 0000 01', IBAN), ('DE00' + 'A' * 11, 'DE00' + 'A' * 11),
                                          ('DE00' + 'A' * 30, 'DE00' + 'A' * 30), ('DE00' + 'A' * 10, None), ('DE00' + 'A' * 31, None), ('A' * 15, None), ('D100' + 'A' * 11, None),
                                          ('DE00-0000-0000-0000-0000-01', IBAN), ('', None)],
                         ids=['gültig', 'mit-Leerzeichen', 'klein', '15', '34', '14', '35', 'keine-Form', 'Ziffer-im-Land', 'Bindestriche', 'leer'])
def test_the_iban_of_a_created_account_is_kept_only_in_the_form_of_an_iban_without_blanks_and_hyphens(tmp_db, tmp_path, iban, stored):
    _import(tmp_db, _one_account(tmp_path, iban=iban))
    assert _created(tmp_db)[0][1] == stored


@pytest.mark.parametrize('bic, stored', [('TESTDE00', 'TESTDE00'), ('TESTDE00XXX', 'TESTDE00XXX'), ('TESTDE00 XXX', 'TESTDE00XXX'), ('TESTDE0', None), ('TESTDE00XX', None),
                                         ('TESTDE00XXXX', None), ('TEST-E00', None), ('', None)],
                         ids=['8', '11', 'mit-Leerzeichen', '7', '10', '12', 'Bindestrich', 'leer'])
def test_the_bic_of_a_created_account_is_kept_only_in_a_valid_form(tmp_db, tmp_path, bic, stored):
    _import(tmp_db, _one_account(tmp_path, bic=bic))
    assert _created(tmp_db)[0][2] == stored


def test_the_account_is_created_before_the_entries_are_read_so_an_entry_to_it_is_a_payment_not_a_transfer(tmp_db, tmp_path):
    second = Database(db_name=str(tmp_path / 'second.db'))
    _import(tmp_db, _two_lines(tmp_path))
    _import(second, _plain(tmp_path))

    forms = 'SELECT DocumentNumber, EntryForm FROM Bookings WHERE BookingType = \'entry\' ORDER BY ID'
    assert query(tmp_db, forms) == [('B-1', 'purpose_first'), ('B-2', 'purpose_first')]
    assert query(second, forms) == [('B-1', 'transfer'), ('B-2', 'transfer')]                         # ohne die Tabellen kennt die App das Konto nicht


# ── Was nicht übernommen wird ────────────────────────────────────────────────────────────────────

def test_a_line_on_a_cash_account_of_the_app_becomes_a_movement_like_on_a_bank_account(db, tmp_path):
    assert query(db, 'SELECT IsCash FROM Accounts WHERE SKRAccount = 1600') == [(1,)]
    bank = bank_tables(accounts=[account(1, 1000)], lines=[line(5)], payments=[(11, 5)])
    result = _import(db, _wiso(tmp_path, [wiso_row(4980, 1000, 10.0, 'C-1', PAYMENTID=11)], bank))

    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_accounts_created']) == (1, 1, []) and 'bank_lines_cash' not in result
    (movement,) = _movement_ids(db)
    assert _movements(db)[0][1] == _account_id(db, 1600) and _parents(db) == {'C-1': movement}


def test_a_line_on_an_account_that_is_no_payment_account_of_the_app_is_counted_with_the_sorted_numbers(db, tmp_path):
    chart = CHART + ((1405, 1505, 'Noch eine Forderung'),)
    rows = [_bank_row('B-1', 11), _bank_row('B-2', 12, ACCOUNTINGID=702), _bank_row('B-3', 13, ACCOUNTINGID=703), _bank_row('B-4', 14, ACCOUNTINGID=704), _bank_row('B-5', 15, ACCOUNTINGID=705)]
    bank = bank_tables(accounts=[account(1, 1400), account(2, 1405), account(3, 1200)], lines=[line(5, account_id=2), line(6, account_id=1), line(7, account_id=99),
                                                                                              line(8, account_id=None), line(9, account_id=3)],
                       payments=[(11, 5), (12, 6), (13, 7), (14, 8), (15, 9)])
    result = _import(db, _wiso(tmp_path, rows, bank, chart=chart))

    assert (result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (4, [1500, 1505])          # ohne None, sortiert
    assert result['bank_movements'] == 1
    (movement,) = _movement_ids(db)
    assert _parents(db) == {'B-1': None, 'B-2': None, 'B-3': None, 'B-4': None, 'B-5': movement}


def test_a_number_that_two_payment_accounts_carry_is_unassigned(db, tmp_path):
    bank_account(db, 'Zweit A', 1810)
    bank_account(db, 'Zweit B', 1810)
    bank = bank_tables(accounts=[account(1, 1210)], lines=[line(5)], payments=[(11, 5)])
    result = _import(db, _wiso(tmp_path, [wiso_row(4980, 1210, 10.0, 'B-1', PAYMENTID=11)], bank))

    assert (result['bank_lines_unassigned'], result['bank_accounts_unassigned'], result['bank_movements']) == (1, [1810], 0)
    assert _movements(db) == [] and _parents(db) == {'B-1': None}


def _foreign_movement(db, account_id):
    """Eine Bankbewegung anderer Herkunft (ein Kontoauszug, von Hand): ohne Vermerk der Quelle."""
    execute(db, "INSERT INTO Bookings (DateBooking, Account_ID, Amount, Currency, Text, BookingType, AutoMirror) VALUES ('2026-01-01', ?, 10000, 'EUR', 'Auszug', 'bank', 0)", (account_id,))
    return query(db, "SELECT MAX(ID) FROM Bookings WHERE BookingType = 'bank'")[0][0]


def _second_account_scenario(tmp_path, name, lines, rows):
    bank = bank_tables(accounts=[account(1, 1200), account(2, 1210, label='Zweitkonto')], lines=lines, payments=[(row['PAYMENTID'], line_id) for line_id, row in rows])
    return _wiso(tmp_path, [row for _line_id, row in rows], bank, name=name)


def test_a_line_on_an_account_with_movements_of_another_origin_is_blocked_and_counted(db, tmp_path):
    other = bank_account(db, 'Zweitkonto', 1810)
    foreign = _foreign_movement(db, other)
    rows = [(5, wiso_row(4980, 1200, 10.0, 'B-1', PAYMENTID=11)), (6, wiso_row(4980, 1210, 20.0, 'B-2', PAYMENTID=12, ACCOUNTINGID=702))]
    result = _import(db, _second_account_scenario(tmp_path, 'db.fdb', [line(5), line(6, account_id=2, amount=-20.0)], rows))

    assert (result['bank_lines_blocked'], result['bank_accounts_blocked'], result['bank_movements']) == (1, [1810], 1)
    assert [row[1] for row in _movements(db)] == [other, _account_id(db)] and _movement_ids(db)[0] == foreign and len(_movements(db)) == 2
    assert [row[2] for row in _movements(db)] == [10000, minor('-10.00')]                         # nur die Bewegung des anderen Kontos kam dazu
    assert _parents(db) == {'B-1': _movement_ids(db)[1], 'B-2': None}


def test_with_a_movement_of_its_own_on_the_account_the_step_runs_despite_foreign_ones(db, tmp_path):
    other = bank_account(db, 'Zweitkonto', 1810)
    first = [(5, wiso_row(4980, 1210, 20.0, 'B-2', PAYMENTID=12, ACCOUNTINGID=702))]
    _import(db, _second_account_scenario(tmp_path, 'first.fdb', [line(5, account_id=2, amount=-20.0)], first))
    assert result_count(db, other) == 1
    _foreign_movement(db, other)

    again = [(5, wiso_row(4980, 1210, 20.0, 'B-2', PAYMENTID=12, ACCOUNTINGID=702)), (6, wiso_row(4980, 1210, 30.0, 'B-3', PAYMENTID=13, ACCOUNTINGID=703))]
    result = _import(db, _second_account_scenario(tmp_path, 'again.fdb', [line(5, account_id=2, amount=-20.0), line(6, account_id=2, amount=-30.0, day='2026-01-08 00:00:00')], again))

    assert (result['bank_lines_blocked'], result['bank_accounts_blocked'], result['bank_movements'], result['bank_movements_known']) == (0, [], 1, 1)
    assert result_count(db, other) == 3


def result_count(db, account_id):
    return query(db, "SELECT COUNT(*) FROM Bookings WHERE BookingType = 'bank' AND Account_ID = ?", (account_id,))[0][0]


def test_a_line_without_a_day_or_an_amount_or_not_in_euro_is_counted_and_its_entries_stay_free(db, tmp_path):
    rows = [_bank_row(f'B-{number}', 10 + number, ACCOUNTINGID=700 + number) for number in range(1, 5)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(1, day=None), line(2, amount=None), line(3, currency='USD'), line(4)], payments=[(11, 1), (12, 2), (13, 3), (14, 4)])
    result = _import(db, _wiso(tmp_path, rows, bank))

    assert (result['bank_lines_unusable'], result['bank_movements'], result['bank_movements_open']) == (3, 1, 0)
    (movement,) = _movement_ids(db)
    assert _parents(db) == {'B-1': None, 'B-2': None, 'B-3': None, 'B-4': movement}
    assert _movements(db)[0][2] == minor('-10.00')


def test_a_line_that_is_not_in_euro_by_a_euro_sign_of_the_source_is_taken(db, tmp_path):
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, currency='\x80')], payments=[(11, 5)])
    result = _import(db, _wiso(tmp_path, [_bank_row()], bank))
    assert (result['bank_movements'], result['bank_lines_unusable']) == (1, 0) and _movements(db)[0][6] == 'EUR'


# ── Wiederholbar ────────────────────────────────────────────────────────────────────

def test_a_second_run_with_the_same_source_creates_and_changes_nothing(db, tmp_path, logged):
    _import(db, _two_lines(tmp_path))
    stock, entries = _snapshot(db), list(logged)

    again = _import(db, _two_lines(tmp_path, 'again.fdb'))

    assert (again['bank_movements'], again['bank_movements_known'], again['bank_entries_linked'], again['bank_movements_open']) == (0, 2, 0, 0)
    assert _snapshot(db) == stock and logged == entries


def test_a_link_that_was_undone_by_hand_stays_undone(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    execute(db, "UPDATE Bookings SET ParentBooking_ID = NULL WHERE DocumentNumber = 'B-1'")

    again = _import(db, _two_lines(tmp_path, 'again.fdb'))

    assert _parents(db)['B-1'] is None and _parents(db)['B-2'] == _movement_ids(db)[1]
    assert (again['bank_movements_known'], again['bank_entries_linked']) == (2, 0)


def test_an_entry_that_the_source_gained_for_a_known_line_is_attached_in_the_second_run(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    rows = [_bank_row('B-1', 11, 10.0, text='Porto'), _bank_row('B-2', 12, 20.0, text='Marken', ACCOUNTINGID=702), _bank_row('B-3', 11, 5.0, text='Nachtrag', ACCOUNTINGID=703)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-10.0), line(6, amount=-20.0, day='2026-01-06 00:00:00')], payments=[(11, 5), (12, 6)])

    again = _import(db, _wiso(tmp_path, rows, bank, name='again.fdb'))

    first, _second = _movement_ids(db)
    assert (again['imported'], again['bank_movements_known'], again['bank_entries_linked'], again['bank_movements']) == (1, 2, 1, 0)
    assert _parents(db)['B-3'] == first and _parents(db)['B-1'] == first


def test_a_new_line_of_the_source_is_added_in_the_second_run(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    rows = [_bank_row('B-1', 11, 10.0, text='Porto'), _bank_row('B-2', 12, 20.0, text='Marken', ACCOUNTINGID=702), _bank_row('B-3', 13, 5.0, text='Neu', ACCOUNTINGID=703)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-10.0), line(6, amount=-20.0, day='2026-01-06 00:00:00'), line(7, amount=-5.0, day='2026-01-09 00:00:00')],
                       payments=[(11, 5), (12, 6), (13, 7)])

    again = _import(db, _wiso(tmp_path, rows, bank, name='again.fdb'))

    assert (again['bank_movements'], again['bank_movements_known'], again['bank_entries_linked']) == (1, 2, 1)
    assert len(_movement_ids(db)) == 3 and _parents(db)['B-3'] == _movement_ids(db)[2]
    assert _movements(db)[2][0] == '2026-01-09'


def test_a_movement_that_was_deleted_comes_back_with_its_free_entries(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    first, second = _movement_ids(db)
    execute(db, 'UPDATE Bookings SET ParentBooking_ID = NULL WHERE ParentBooking_ID = ?', (first,))
    execute(db, 'DELETE FROM Bookings WHERE ID = ?', (first,))
    assert _movement_ids(db) == [second] and first not in _notes(db)

    again = _import(db, _two_lines(tmp_path, 'again.fdb'))

    assert (again['bank_movements'], again['bank_movements_known'], again['bank_entries_linked']) == (1, 1, 1)
    assert len(_movement_ids(db)) == 2 and _parents(db)['B-1'] in _movement_ids(db) and _parents(db)['B-1'] != second


# ── Bestand aus einem früheren Import ────────────────────────────────────────────────

def test_free_entries_of_an_earlier_import_become_children_of_the_new_movements(db, tmp_path):
    _import(db, _plain(tmp_path))
    assert set(_parents(db).values()) == {None} and _movements(db) == []

    result = _import(db, _two_lines(tmp_path))

    assert (result['imported'], result['bank_movements'], result['bank_entries_linked']) == (0, 2, 2)
    first, second = _movement_ids(db)
    assert _parents(db) == {'B-1': first, 'B-2': second}


def test_a_line_of_which_an_entry_is_already_the_child_of_a_movement_is_not_taken_and_the_entries_stay(db, tmp_path):
    _import(db, _plain(tmp_path))
    other = bank_account(db, 'Zweitkonto', 1810)
    foreign = _foreign_movement(db, other)
    execute(db, "UPDATE Bookings SET ParentBooking_ID = ? WHERE DocumentNumber = 'B-1'", (foreign,))

    result = _import(db, _two_lines(tmp_path))

    assert (result['bank_movements'], result['bank_lines_booked'], result['bank_entries_linked'], result['bank_movements_open']) == (1, 1, 1, 0)
    assert _parents(db)['B-1'] == foreign and _parents(db)['B-2'] == _movement_ids(db)[1]
    assert [row[3] for row in _movements(db) if row[1] != other] == ['Marken Januar']                 # der Umsatz zu B-1 wurde nicht angelegt
    assert query(db, 'SELECT COUNT(*) FROM BookingSources s JOIN Bookings b ON b.ID = s.Booking_ID WHERE b.BookingType = \'bank\' AND s.SourceRow = 5') == [(0,)]


# ── Vermerk, Kategorie, Replay-Log, Transaktion ───────────────────────────────────────────

def test_the_note_of_a_movement_holds_the_number_of_the_line_and_no_time_or_text(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    first, second = _movement_ids(db)
    notes = _notes(db)
    assert notes[first] == (5, None, None) and notes[second] == (6, None, None)


def test_the_notes_of_the_entries_stay_as_the_import_writes_them(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    movements = set(_movement_ids(db))
    kept = sorted(note for booking, note in _notes(db).items() if booking not in movements)
    assert kept == [(1, '2026-01-02 00:00:00', 'Porto'), (2, '2026-01-02 00:00:00', 'Marken')]
    assert len(_notes(db)) == 4


def test_the_sources_of_a_period_with_movements_are_readable_and_hold_the_movements(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    sources = db.get_booking_sources('2026-01-01', '2026-12-31')
    first, second = _movement_ids(db)
    assert sources[first] == (None, 5, None) and sources[second] == (None, 6, None)
    assert len(sources) == 4


@pytest.fixture
def handler_db(monkeypatch):
    holder = {}
    monkeypatch.setattr(handlers, 'Database', lambda *a, **k: holder['db'])
    userctx.set_user('anna')
    return holder


def _stack(holder, database):
    holder['db'] = database
    result = confirmed_export(database, '2026-01-01', '2026-12-31')
    assert isinstance(result[0], bytes), result
    lines = [text for text in result[0].decode('cp1252').split('\r\n') if text][2:]
    return [next(_csv.reader([text], delimiter=';', quotechar='"')) for text in lines]


def test_the_datev_stack_with_movements_has_the_same_rows_as_without_the_tables(db, handler_db, tmp_path):
    second = Database(db_name=str(tmp_path / 'second.db'))
    bank_account(second, 'Quellen-Bank', 1800)
    _import(db, _two_lines(tmp_path))
    _import(second, _plain(tmp_path))
    assert len(_movement_ids(db)) == 2 and _movement_ids(second) == []

    with_tables = _stack(handler_db, db)
    without = _stack(handler_db, second)

    assert len(with_tables) == 2 and with_tables == without
    assert [row[10] for row in with_tables] == ['B-1', 'B-2']


def test_a_category_is_created_once_by_name_and_an_existing_one_is_used(db, tmp_path):
    execute(db, "INSERT INTO Categories (Name) VALUES ('Kategorie A')")
    existing = query(db, "SELECT ID FROM Categories WHERE Name = 'Kategorie A'")[0][0]
    rows = [_bank_row(f'B-{number}', 10 + number, ACCOUNTINGID=700 + number) for number in range(1, 5)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(1, category=3), line(2, category=4), line(3, category=4), line(4, category=None)],
                       payments=[(11, 1), (12, 2), (13, 3), (14, 4)], categories=[(3, 'Kategorie A'), (4, 'Kategorie B')])
    _import(db, _wiso(tmp_path, rows, bank))

    created = query(db, "SELECT ID FROM Categories WHERE Name = 'Kategorie B'")
    assert len(created) == 1 and query(db, "SELECT COUNT(*) FROM Categories WHERE Name = 'Kategorie A'") == [(1,)]
    assert [row[7] for row in _movements(db)] == [existing, created[0][0], created[0][0], None]


def _csv_adopted(tmp_path, name):
    rows = [wiso_row(4980, 1200, 119.0, 'A-1', text='Porto\n', ACCOUNTING_DATE='2026-01-02 10:30:15', ACCOUNTINGID=801, AMOUNTNET=100.0, TAXRATE=19.0, PAYMENTID=11),
            wiso_row(4980, 1200, 59.5, 'A-2', text='Zeile eins\nZeile zwei', ACCOUNTING_DATE='2026-01-03 09:00:00', ACCOUNTINGID=802, AMOUNTNET=50.0, TAXRATE=19.0, PAYMENTID=12)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-119.0, day='2026-01-02 00:00:00'), line(6, amount=-59.5, day='2026-01-03 00:00:00')], payments=[(11, 5), (12, 6)])
    return _wiso(tmp_path, rows, bank, name=name)


def _csv_stock(database):
    assert database.import_wiso_csv(csv_export(('6850', '1800', '119,00', 'A-1', '', '02.01.2026', 'Porto'),
                                               ('6850', '1800', '59,50', 'A-2', '', '03.01.2026', 'Zeile eins Zeile zwei')))['imported'] == 2


def test_the_step_writes_nothing_into_the_replay_log(db, tmp_path, logged):
    second = Database(db_name=str(tmp_path / 'second.db'))
    bank_account(second, 'Quellen-Bank', 1800)
    _csv_stock(db)
    _csv_stock(second)
    logged.clear()

    with_tables = _import(db, _csv_adopted(tmp_path, 'with.fdb'))
    entries = list(logged)
    logged.clear()
    wiso_database_plain = wiso_database(tmp_path / 'plain.fdb', [wiso_row(4980, 1200, 119.0, 'A-1', text='Porto\n', ACCOUNTING_DATE='2026-01-02 10:30:15', ACCOUNTINGID=801,
                                                                        AMOUNTNET=100.0, TAXRATE=19.0),
                                                                  wiso_row(4980, 1200, 59.5, 'A-2', text='Zeile eins\nZeile zwei', ACCOUNTING_DATE='2026-01-03 09:00:00',
                                                                           ACCOUNTINGID=802, AMOUNTNET=50.0, TAXRATE=19.0)])
    _import(second, wiso_database_plain)

    assert with_tables['bank_movements'] == 2 and with_tables['adopted'] == 2
    assert entries and entries == logged                                                         # genau das, was der Import ohne die Tabellen ins Log schreibt
    assert {entry[2] for entry in entries} == {'WISO-Datenbank-Import: Angaben der Quelle zum Satz', 'WISO-Datenbank-Import: Buchung aus CSV-Import übernommen'}   # nichts zu Bewegungen
    assert not [entry for entry in entries if "'bank'" in entry[0] or 'ParentBooking_ID' in entry[0]]


def test_the_log_replays_on_a_copy_without_the_movements(db, tmp_path):
    second = Database(db_name=str(tmp_path / 'second.db'))
    bank_account(second, 'Quellen-Bank', 1800)
    _csv_stock(db)
    _csv_stock(second)
    before = len(_replay_lines())

    _import(db, _csv_adopted(tmp_path, 'with.fdb'))
    written = _replay_lines()[before:]
    assert written and not [text for text in written if "'bank'" in text]

    with closing(sqlite3.connect(second.db_name)) as connection:
        for text in written:
            connection.execute(text)
        connection.commit()
    assert _movements(second) == []
    assert sorted(_notes(second).values()) == sorted(note for booking, note in _notes(db).items() if booking not in set(_movement_ids(db)))


def _replay_lines():
    path = os.path.join(userctx.user_data_dir(), 'sql_operations.sql')
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8') as handle:
        return handle.read().splitlines()


def test_a_failure_in_the_middle_of_the_step_leaves_nothing_of_it_in_the_books(db, tmp_path, monkeypatch):
    rows = [_bank_row('B-1', 11, 33.0), _bank_row('B-2', 12, 34.0, ACCOUNTINGID=702)]
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-33.0, category=3), line(6, amount=-77.77, category=4)], payments=[(11, 5), (12, 6)],
                       categories=[(3, 'Kategorie A'), (4, 'Kategorie B')])
    path = _wiso(tmp_path, rows, bank)
    original = WisoDatabase.bank_lines

    def broken(self):
        """Der zweite Umsatz trägt eine Kategorie, die keine Zeichenkette ist: Der Schritt scheitert an ihm, nachdem der erste schon geschrieben ist."""
        lines = original(self)
        return [lines[0], dataclasses.replace(lines[1], category=5)]

    monkeypatch.setattr(WisoDatabase, 'bank_lines', broken)
    with pytest.raises(TypeError):
        db.import_wiso_fdb(path, with_assets=False, with_invoices=False)

    assert _movements(db) == [] and query(db, 'SELECT COUNT(*) FROM Categories') == [(0,)]
    assert _parents(db) == {'B-1': None, 'B-2': None}
    assert query(db, 'SELECT COUNT(*) FROM BookingSources') == [(2,)]                           # nur die Vermerke der beiden Sätze

    monkeypatch.setattr(WisoDatabase, 'bank_lines', original)
    again = _import(db, path)
    assert (again['bank_movements'], again['bank_entries_linked']) == (2, 2)


# ── Auswertung ──────────────────────────────────────────────────────────────────────

def test_after_the_import_a_payment_counts_in_the_dashboard_and_the_euer_and_without_the_tables_it_does_not(db, tmp_path):
    second = Database(db_name=str(tmp_path / 'second.db'))
    bank_account(second, 'Quellen-Bank', 1800)
    _import(db, _two_lines(tmp_path))
    _import(second, _plain(tmp_path))

    totals, _monthly = dashboard(db, '2026-01-01', '2026-12-31')
    assert totals['bank_count'] == 2 and totals['expense'] == pytest.approx(-30.0) and totals['unlinked_count'] == 0
    assert euer(db) == {6850: Decimal('-30')}

    totals, _monthly = dashboard(second, '2026-01-01', '2026-12-31')
    assert totals['bank_count'] == 0 and totals['expense'] == 0
    assert euer(second) == {}


# ══ B2. Nachtrag nach dem Review: Betrag, Zahlungskonten (Plan, Anlegen), Sperren und Zähler der Bewegungen ═════════════════

def _insert_account(db, name, skr, iban='eigene'):
    """Ein Bankkonto der App; ohne ``iban`` bekommt es eine eigene, erfundene (``None``: keine)."""
    iban = f'DE00{skr % 10**6:06d}00000000{skr % 100:02d}' if iban == 'eigene' else iban
    db.insert_account(name, 'Owner', iban, 'BIC', 'Bank', is_cash=0, skr_account=skr)
    return next(a[0] for a in db.fetch_accounts() if a[1] == name)


def _hand_movement(db, account_id, amount, day='2026-01-05', source_row=None, stamp=None, stack=None):
    """Eine Bankbewegung von Hand; mit ``source_row``, ``stamp`` oder ``stack`` bekommt sie einen Vermerk der Quelle."""
    execute(db, "INSERT INTO Bookings (DateBooking, Account_ID, Amount, Currency, Text, BookingType, AutoMirror) VALUES (?, ?, ?, 'EUR', 'Von Hand', 'bank', 0)", (day, account_id, amount))
    booking = query(db, "SELECT MAX(ID) FROM Bookings WHERE BookingType = 'bank'")[0][0]
    if (source_row, stamp, stack) != (None, None, None):
        execute(db, 'INSERT INTO BookingSources (Booking_ID, SourceRow, Stamp, StackText) VALUES (?, ?, ?, ?)', (booking, source_row, stamp, stack))
    return booking


def _lines_source(tmp_path, name, lines, rows=None):
    """Konto 1 (SKR04 1800) mit den Umsätzen ``lines``; ``rows`` sind Paare ``(Umsatz, Satz)`` (der Satz nennt seine Zahlung ``PAYMENTID``)."""
    rows = rows or []
    bank = bank_tables(accounts=[account(1, 1200)], lines=lines, payments=[(row['PAYMENTID'], line_id) for line_id, row in rows])
    return _wiso(tmp_path, [row for _line_id, row in rows], bank, name=name)


def _accounts_stock(db):
    return query(db, 'SELECT * FROM Accounts ORDER BY ID')


# ── Betrag und Leser ──────────────────────────────────────────────────────────────

def test_the_import_writes_the_amount_of_the_reader_unchanged_half_cents_round_away_from_zero(db, tmp_path):
    rows = [(5, _bank_row('B-1', 11, 1.0)), (6, _bank_row('B-2', 12, 1.0, ACCOUNTINGID=702)), (7, _bank_row('B-3', 13, 1.0, ACCOUNTINGID=703))]
    path = _lines_source(tmp_path, 'db.fdb', [line(5, amount=0.125), line(6, amount=-0.125), line(7, amount=1.005, day='2026-01-07 00:00:00')], rows)
    _import(db, path)
    assert [row[2] for row in _movements(db)] == [minor('0.13'), minor('-0.13'), minor('1.01')]


def test_an_amount_from_a_trillion_on_is_an_unusable_line_and_no_abort(db, tmp_path):
    rows = [(5, _bank_row('B-1', 11)), (6, _bank_row('B-2', 12, 20.0, ACCOUNTINGID=702))]
    result = _import(db, _lines_source(tmp_path, 'db.fdb', [line(5, amount=1e12), line(6, amount=-20.0, day='2026-01-06 00:00:00')], rows))

    assert (result['bank_lines_unusable'], result['bank_movements']) == (1, 1)
    (movement,) = _movement_ids(db)
    assert _parents(db) == {'B-1': None, 'B-2': movement}


def test_a_failure_while_looking_up_the_columns_does_not_stop_the_import_and_leaves_a_note(db, tmp_path, monkeypatch):
    _failing_columns(monkeypatch, RuntimeError('geheimer Pfad C:/x/y'))
    result = _import(db, _two_lines(tmp_path))

    assert result['imported'] == 2 and _counts(result) == ZERO and _movements(db) == []
    assert any('Kontoumsätze ließen sich nicht' in hint for hint in result['hints']) and not any('geheim' in hint for hint in result['hints'])
    assert set(_parents(db).values()) == {None}


def test_the_counts_stay_zero_when_everything_adds_up(db, tmp_path):
    result = _import(db, _two_lines(tmp_path))
    assert (result['bank_unbalanced'], result['bank_entries_missing'], result['bank_movements_differ'], result['bank_lines_booked']) == (0, 0, 0, 0)


# ── Zahlungskonten: Plan, Anlegen, die drei Bedingungen ───────────────────────────────────

def _plan_both(db, path):
    with WisoDatabase(str(path)) as wiso:
        return db._plan_wiso_bank_accounts(wiso.bank_accounts(), wiso.bank_lines())


def _plan(db, path):
    """Nur das, was angelegt würde: ``{Nr: [WisoBankAccount, ...]}``."""
    return _plan_both(db, path)[0]


def test_the_plan_names_the_creatable_accounts_by_number_and_writes_nothing(tmp_db, tmp_path):
    stock = _snapshot(tmp_db)
    planned = _plan(tmp_db, _one_account(tmp_path))
    assert list(planned) == [1800] and len(planned[1800]) == 1 and isinstance(planned[1800][0], WisoBankAccount) and planned[1800][0].iban == IBAN
    assert _snapshot(tmp_db) == stock and query(tmp_db, 'SELECT COUNT(*) FROM ChartOfAccounts WHERE AccountNumber = 1800') == [(1,)]


def test_the_plan_skips_an_account_without_a_line_and_one_out_of_the_range(tmp_db, tmp_path):
    bank = bank_tables(accounts=[account(1, 1200), account(2, 1210), account(3, 1400)], lines=[line(5, account_id=2), line(6, account_id=3)], payments=[])
    assert list(_plan(tmp_db, _wiso(tmp_path, bank=bank))) == [1810]                    # Konto 1: kein Umsatz, Konto 3: nicht im Bereich der Banken


def test_the_plan_is_empty_for_a_number_the_app_already_has(db, tmp_path):
    assert _plan(db, _one_account(tmp_path, label='Anderer Name')) == {}


def test_the_plan_without_the_tables_is_empty(tmp_db, tmp_path):
    assert _plan(tmp_db, _plain(tmp_path)) == {}


@pytest.mark.parametrize('stored', [IBAN, 'de00 0000 0000 0000 0000 01', ' DE00000000000000000001 '], ids=['gleich', 'klein-mit-Leerraum', 'Rand'])
def test_no_account_is_created_when_the_app_has_one_with_the_same_iban_on_another_number(tmp_db, tmp_path, stored):
    _insert_account(tmp_db, 'Altes Konto', 1810)
    execute(tmp_db, "UPDATE Accounts SET Number = ? WHERE Name = 'Altes Konto'", (stored,))
    stock = _accounts_stock(tmp_db)
    result = _import(tmp_db, _one_account(tmp_path))

    assert result['bank_accounts_created'] == [] and _created(tmp_db) == [] and _accounts_stock(tmp_db) == stock
    assert (result['bank_movements'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (0, 1, [1800])
    assert _movements(tmp_db) == [] and _parents(tmp_db) == {'B-1': None}                              # der Satz bleibt frei


def test_an_account_whose_iban_differs_from_the_one_of_the_app_is_created_by_its_number(tmp_db, tmp_path):
    _insert_account(tmp_db, 'Altes Konto', 1810)
    execute(tmp_db, "UPDATE Accounts SET Number = 'DE00000000000000000077' WHERE Name = 'Altes Konto'")
    result = _import(tmp_db, _one_account(tmp_path))
    assert result['bank_accounts_created'] == [1800] and result['bank_movements'] == 1 and result['bank_accounts_declined'] == []


@pytest.mark.parametrize('stored, source_iban', [(None, IBAN), ('', IBAN), (IBAN, ''), ('', ''), ('DE00000000000000000077', 'kaputt')],
                         ids=['App-ohne', 'App-leer', 'Quelle-leer', 'beide-leer', 'Quelle-ungültig'])
def test_an_account_is_declined_when_one_iban_is_missing_or_invalid_and_the_app_has_a_bank_account(tmp_db, tmp_path, stored, source_iban):
    """Nicht sicher ein anderes Konto: Der Import legt nichts an (``bank_accounts_declined``), der Umsatz bleibt ohne Zahlungskonto."""
    _insert_account(tmp_db, 'Altes Konto', 1810)
    execute(tmp_db, "UPDATE Accounts SET Number = ? WHERE Name = 'Altes Konto'", (stored,))
    stock = _accounts_stock(tmp_db)
    result = _import(tmp_db, _one_account(tmp_path, iban=source_iban))

    assert result['bank_accounts_created'] == [] and result['bank_accounts_declined'] == [1800] and _accounts_stock(tmp_db) == stock
    assert (result['bank_movements'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (0, 1, [1800])


@pytest.mark.parametrize('source_iban', [IBAN, '', 'kaputt'], ids=['gültig', 'leer', 'ungültig'])
def test_an_account_is_created_without_a_valid_iban_when_the_app_has_no_bank_account(tmp_db, tmp_path, source_iban):
    """Nur die Kasse da: Es gibt kein Bankkonto, mit dem das neue verwechselt werden könnte – die IBAN braucht es nicht (sie wird nur in gültiger Form gespeichert)."""
    result = _import(tmp_db, _one_account(tmp_path, iban=source_iban))
    assert result['bank_accounts_created'] == [1800] and result['bank_accounts_declined'] == [] and result['bank_movements'] == 1
    assert query(tmp_db, 'SELECT Number FROM Accounts WHERE SKRAccount = 1800') == [(IBAN if source_iban == IBAN else None,)]


@pytest.mark.parametrize('how', ['import', 'import-ohne-Gruppe', 'Textexport'])
def test_no_account_is_created_when_an_entry_of_an_earlier_import_stands_on_the_number(tmp_db, tmp_path, how):
    if how == 'Textexport':
        _csv_stock(tmp_db)
    else:
        _import(tmp_db, _plain(tmp_path))
        if how == 'import-ohne-Gruppe':
            execute(tmp_db, 'UPDATE Bookings SET SourceGroup = NULL')
    assert query(tmp_db, "SELECT COUNT(*) FROM Bookings WHERE BookingType = 'entry'") == [(2,)] and _created(tmp_db) == []

    result = _import(tmp_db, _csv_adopted(tmp_path, 'again.fdb') if how == 'Textexport' else _two_lines(tmp_path))

    assert result['bank_accounts_created'] == [] and _created(tmp_db) == []
    assert (result['bank_movements'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (0, 2, [1800])
    assert query(tmp_db, "SELECT COUNT(*) FROM Bookings WHERE BookingType = 'entry'") == [(2,)]                # wiedererkannt oder übernommen, nicht doppelt
    assert result['imported'] == 0 and _movements(tmp_db) == []


def test_an_entry_of_a_bank_row_on_the_number_does_not_hinder_the_account(tmp_db, tmp_path):
    """Nur ein Buchungssatz (``entry``) auf der Nummer sperrt – eine Bankbewegung auf dem Sachkonto tut es nicht."""
    coa_id = query(tmp_db, 'SELECT ID FROM ChartOfAccounts WHERE AccountNumber = 1800')[0][0]
    execute(tmp_db, "INSERT INTO Bookings (DateBooking, Amount, Currency, Text, BookingType, AutoMirror, COA_ID) VALUES ('2026-01-05', 100, 'EUR', 'Zeile', 'bank', 0, ?)", (coa_id,))
    result = _import(tmp_db, _one_account(tmp_path))
    assert result['bank_accounts_created'] == [1800]


@pytest.mark.parametrize('side', ['COA_ID', 'CounterCOA_ID'])
def test_an_entry_with_the_number_as_account_or_as_counter_account_blocks_the_account(tmp_db, tmp_path, side):
    coa_id = query(tmp_db, 'SELECT ID FROM ChartOfAccounts WHERE AccountNumber = 1800')[0][0]
    execute(tmp_db, f"INSERT INTO Bookings (DateBooking, Amount, Currency, Text, BookingType, AutoMirror, {side}) VALUES ('2026-01-05', 100, 'EUR', 'Satz', 'entry', 0, ?)", (coa_id,))
    result = _import(tmp_db, _one_account(tmp_path))
    assert result['bank_accounts_created'] == [] and (result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (1, [1800])


def test_when_reading_fails_no_payment_account_is_created(tmp_db, tmp_path, monkeypatch):
    path = _one_account(tmp_path)
    stock = _accounts_stock(tmp_db)

    def failing(self, *args, **kwargs):
        raise RuntimeError('beim Lesen')

    monkeypatch.setattr(WisoDatabase, 'read', failing)
    with pytest.raises(RuntimeError, match='beim Lesen'):
        tmp_db.import_wiso_fdb(path, with_assets=False, with_invoices=False)

    assert _accounts_stock(tmp_db) == stock and _created(tmp_db) == [] and query(tmp_db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]


@pytest.mark.parametrize('appears', ['number', 'iban'])
def test_an_account_that_appears_between_planning_and_creating_stops_the_import_before_any_booking(tmp_db, tmp_path, monkeypatch, appears):
    original = Database._plan_wiso_bank_accounts

    def plan_then_change(self, accounts, lines):
        planned, declined = original(self, accounts, lines)
        assert list(planned) == [1800] and declined == []
        _insert_account(self, 'Dazwischen', 1800 if appears == 'number' else 1810, IBAN if appears == 'iban' else None)
        return planned, declined

    monkeypatch.setattr(Database, '_plan_wiso_bank_accounts', plan_then_change)
    with pytest.raises(fdb_import.StockChanged):
        tmp_db.import_wiso_fdb(_one_account(tmp_path), with_assets=False, with_invoices=False)

    assert query(tmp_db, 'SELECT COUNT(*) FROM Bookings') == [(0,)] and query(tmp_db, 'SELECT COUNT(*) FROM BookingSources') == [(0,)]
    assert query(tmp_db, "SELECT Name FROM Accounts WHERE Name != 'Kasse'") == [('Dazwischen',)]


def test_the_handler_answers_a_changed_stock_with_the_fixed_sentence_and_nothing_else(tmp_db, tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from tests.wiso_upload_helpers import uploaded
    os.makedirs(userctx.user_data_dir(), exist_ok=True)
    original = Database._plan_wiso_bank_accounts

    def plan_then_change(self, accounts, lines):
        planned, declined = original(self, accounts, lines)
        _insert_account(self, 'Dazwischen', 1800, None)
        return planned, declined

    monkeypatch.setattr(Database, '_plan_wiso_bank_accounts', plan_then_change)
    status, location = handlers.handle_wiso_fdb_import(tmp_db, {**uploaded(_one_account(tmp_path)), 'confirm_existing': ['1']})

    assert status == 303 and location.startswith('/miscellaneous?')
    assert {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()} == {'wiso_fdb': 'error', 'msg': fdb_import.STOCK_CHANGED}
    assert query(tmp_db, 'SELECT COUNT(*) FROM Bookings') == [(0,)]


def test_the_ledger_account_of_a_created_payment_account_exists_in_the_chart_even_when_no_entry_uses_it(tmp_db, tmp_path):
    assert query(tmp_db, 'SELECT COUNT(*) FROM ChartOfAccounts WHERE AccountNumber = 1830') == [(0,)]
    bank = bank_tables(accounts=[account(1, 1230)], lines=[line(5)])
    result = _import(tmp_db, _wiso(tmp_path, bank=bank))

    assert result['bank_accounts_created'] == [1830] and result['bank_movements'] == 1 and result['bank_movements_open'] == 1
    assert query(tmp_db, 'SELECT Name FROM ChartOfAccounts WHERE AccountNumber = 1830') == [('Vierte Bank',)]


OTHER_IBAN = 'DE00000000000000000077'


def _mini_stock(accounts=(), entry_on=None, entry_extra=None):
    """Ein Bestand im Kleinen, dessen Spalten keinen Typ haben: ``SKRAccount`` kann Text sein (``accounts``: Tripel ``(SKRAccount, IBAN, IsCash)``,
    Paare sind Bankkonten). ``entry_extra``: ``(SourceGroup, Account_ID, AutoMirror)`` des Satzes ``entry_on``."""
    conn = sqlite3.connect(':memory:')
    conn.executescript('CREATE TABLE Accounts (SKRAccount, Number, IsCash); CREATE TABLE ChartOfAccounts (ID INTEGER PRIMARY KEY, AccountNumber); '
                       'CREATE TABLE Bookings (ID INTEGER PRIMARY KEY, BookingType, COA_ID, CounterCOA_ID, SourceGroup, Account_ID, AutoMirror); '
                       'INSERT INTO ChartOfAccounts (ID, AccountNumber) VALUES (7, 1800)')
    conn.executemany('INSERT INTO Accounts VALUES (?, ?, ?)', [(*row, 0) if len(row) == 2 else row for row in accounts])
    if entry_on is not None:
        conn.execute('INSERT INTO Bookings (BookingType, COA_ID, CounterCOA_ID, SourceGroup, Account_ID, AutoMirror) VALUES (?, ?, ?, ?, ?, ?)', (*entry_on, *(entry_extra or (None, None, 0))))
    return conn


def _wanted(iban=IBAN, number=1800, *more):
    """``{Nr: [WisoBankAccount, ...]}`` wie aus dem Plan; ``more``: weitere IBANs von Konten der Quelle mit derselben Nummer."""
    return {number: [WisoBankAccount(source_id=1, account=number, iban=iban), *(WisoBankAccount(source_id=2 + at, account=number, iban=other) for at, other in enumerate(more))]}


@pytest.mark.parametrize('stored', [1800, '1800', ' 1800 '], ids=repr)
def test_a_number_that_is_stored_as_a_number_or_as_text_is_there(stored):
    assert Database._creatable_bank_accounts(_mini_stock([(stored, OTHER_IBAN)]), _wanted()) == ({}, set())


@pytest.mark.parametrize('stored', [None, '', 'abc', 0, '0', -1800, '18 00', 18001, '1800.5'], ids=repr)
def test_another_value_in_the_column_is_not_the_number(stored):
    creatable, missing = Database._creatable_bank_accounts(_mini_stock([(stored, OTHER_IBAN)]), _wanted())
    assert list(creatable) == [1800] and missing == {1800}


@pytest.mark.parametrize('entry_on, creatable', [(('entry', 7, None), False), (('entry', None, 7), False), (('entry', 7, 9), False), (('entry', 8, 9), True), (('bank', 7, 7), True)],
                         ids=['Konto', 'Gegenkonto', 'Konto-und-andere', 'andere-Konten', 'Bankbewegung'])
def test_only_an_entry_on_the_number_as_account_or_counter_account_blocks(entry_on, creatable):
    creatable_now, missing = Database._creatable_bank_accounts(_mini_stock(entry_on=entry_on), _wanted())
    assert bool(creatable_now) is creatable and missing == {1800}


@pytest.mark.parametrize('entry_on, extra, blocks', [(('entry', 8, None), (None, None, 0), True), (('entry', None, 8), ('', None, None), True), (('entry', None, None), (None, None, 0), True),
                                                     (('entry', 8, None), ('G1', None, 0), False), (('entry', 8, None), (None, 5, 0), False), (('entry', 8, None), (None, None, 1), False),
                                                     (('entry', 8, 9), (None, None, 0), False), (('bank', 8, None), (None, None, 0), False)],
                         ids=['offen-Konto', 'offen-Gegenkonto-leere-Gruppe', 'offen-beide-leer', 'mit-Gruppe', 'mit-Zahlungskonto', 'Spiegel', 'beide-Seiten', 'Bankbewegung'])
def test_a_free_entry_with_an_empty_side_blocks_every_account_even_one_of_another_number(entry_on, extra, blocks):
    """Ein freier Satz (ohne Quellgruppe, Zahlungskonto, Spiegel) mit einer leeren Kontoseite ist der Bestand eines Imports, der ein Konto nicht kannte."""
    creatable, missing = Database._creatable_bank_accounts(_mini_stock(entry_on=entry_on, entry_extra=extra), _wanted())
    assert (creatable == {}) is blocks and missing == {1800}


@pytest.mark.parametrize('stored, source, creatable', [('de00 0000 0000 0000 0000 01', IBAN, False), (' DE00000000000000000001', 'de00000000000000000001', False),
                                                       ('DE00-0000-0000-0000-0000-01', IBAN, False), (OTHER_IBAN, IBAN, True), (None, IBAN, False), ('', '', False), (' ', '', False),
                                                       (OTHER_IBAN, '', False), (OTHER_IBAN, 'DE00 0000 000', False), (OTHER_IBAN, '1200000000000000000001', False)],
                         ids=['klein-mit-Leerraum', 'Quelle-klein', 'Bindestriche', 'andere', 'App-ohne', 'beide-leer', 'Leerraum', 'Quelle-leer', 'Quelle-zu-kurz', 'Quelle-ohne-Land'])
def test_the_iban_is_compared_without_blanks_and_without_case_and_both_must_be_valid(stored, source, creatable):
    assert bool(Database._creatable_bank_accounts(_mini_stock([(1810, stored)]), _wanted(source))[0]) is creatable


def test_a_cash_account_of_the_app_does_not_count_as_a_bank_account():
    stock = _mini_stock([(1600, None, 1)])
    assert list(Database._creatable_bank_accounts(stock, _wanted(''))[0]) == [1800]
    assert Database._creatable_bank_accounts(_mini_stock([(1600, None, 1), (1810, None, 0)]), _wanted(''))[0] == {}
    assert Database._creatable_bank_accounts(_mini_stock([(1600, None, 1), (1810, IBAN, 0)]), _wanted(OTHER_IBAN))[0] != {}


def test_every_source_account_of_a_number_needs_a_valid_iban_and_none_may_be_the_one_of_the_app():
    app = [(1810, OTHER_IBAN)]
    assert list(Database._creatable_bank_accounts(_mini_stock(app), _wanted(IBAN, 1800, 'DE00000000000000000002'))[0]) == [1800]
    assert Database._creatable_bank_accounts(_mini_stock(app), _wanted(IBAN, 1800, ''))[0] == {}
    assert Database._creatable_bank_accounts(_mini_stock(app), _wanted(IBAN, 1800, OTHER_IBAN.lower()))[0] == {}
    assert Database._creatable_bank_accounts(_mini_stock(app), _wanted(IBAN, 1800, IBAN))[0] != {}              # zweimal dieselbe Quell-IBAN ist kein Hindernis


def test_of_two_numbers_with_the_same_iban_only_the_first_is_created():
    wanted = {**_wanted(IBAN, 1800), **_wanted(IBAN.lower(), 1810)}
    creatable, missing = Database._creatable_bank_accounts(_mini_stock([(1820, OTHER_IBAN)]), wanted)
    assert list(creatable) == [1800] and missing == {1800, 1810}


@pytest.mark.parametrize('value, valid', [('DE00' + 'A' * 11, True), ('DE00' + 'A' * 30, True), ('DE00' + 'A' * 10, False), ('DE00' + 'A' * 31, False), ('1E00' + 'A' * 11, False),
                                          ('DEA0' + 'A' * 11, False), ('', False)], ids=repr)
def test_an_iban_is_valid_by_its_form(value, valid):
    assert fdb_import._valid_iban(value) is valid


@pytest.mark.parametrize('value, expected', [(1810, 1810), ('1810', 1810), (' 1810 ', 1810), ('0', None), (0, None), (-5, None), (True, None), (None, None), ('', None),
                                             ('12a', None), ('\u0661\u0662', None), ('1234567890', None), ('123456789', 123456789), (1.5, None)], ids=repr)
def test_a_number_of_the_ledger_is_a_positive_whole_number_or_text_of_digits(value, expected):
    assert fdb_import._skr_number(value) == expected


@pytest.mark.parametrize('value, expected', [('de00 0000 99', 'DE00000099'), (' DE00\t99 ', 'DE0099'), ('DE-00.äö99', 'DE0099'), ('', ''), (None, ''), (5, ''), (['x'], '')], ids=repr)
def test_an_iban_for_comparing_has_no_blanks_and_is_upper_case(value, expected):
    assert fdb_import._iban_key(value) == expected


# ── Bewegungen: Vermerk, Sperren, Zähler ──────────────────────────────────────────────────

@pytest.mark.parametrize('stamp, stack', [('2026-01-02 00:00:00', None), (None, 'Porto'), ('2026-01-02 00:00:00', 'Porto')], ids=['Zeitpunkt', 'Stapeltext', 'beides'])
def test_a_bank_row_with_the_note_of_an_entry_is_of_another_origin_and_not_recognized(db, tmp_path, stamp, stack):
    account_id = _account_id(db)
    _hand_movement(db, account_id, minor('-10.00'), source_row=5, stamp=stamp, stack=stack)
    result = _import(db, _two_lines(tmp_path))

    assert (result['bank_lines_blocked'], result['bank_accounts_blocked'], result['bank_movements'], result['bank_movements_known']) == (2, [1800], 0, 0)
    assert result_count(db, account_id) == 1


def test_a_bank_row_with_only_the_number_of_a_line_is_an_own_movement_and_is_recognized(db, tmp_path):
    hand = _hand_movement(db, _account_id(db), minor('-10.00'), source_row=5)
    result = _import(db, _two_lines(tmp_path))

    assert (result['bank_movements'], result['bank_movements_known'], result['bank_lines_blocked'], result['bank_entries_linked']) == (1, 1, 0, 2)
    assert _parents(db)['B-1'] == hand and _parents(db)['B-2'] == [movement for movement in _movement_ids(db) if movement != hand][0]


def test_a_known_movement_with_another_amount_is_left_alone_and_its_line_is_not_taken(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    first, _second = _movement_ids(db)
    execute(db, 'UPDATE Bookings SET Amount = ? WHERE ID = ?', (minor('-11.00'), first))
    stock = _snapshot(db)

    again = _import(db, _two_lines(tmp_path, 'again.fdb'))

    assert (again['bank_movements_differ'], again['bank_movements_known'], again['bank_movements'], again['bank_entries_linked'], again['bank_movements_open']) == (1, 1, 0, 0, 0)
    assert _snapshot(db) == stock                                                         # nichts angefasst, kein neuer Umsatz, keine Kinder


def test_a_known_movement_on_another_account_is_left_alone_and_its_line_is_not_taken(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    first, _second = _movement_ids(db)
    other = bank_account(db, 'Zweitkonto', 1810)
    execute(db, 'UPDATE Bookings SET Account_ID = ? WHERE ID = ?', (other, first))
    stock = _snapshot(db)

    again = _import(db, _two_lines(tmp_path, 'again.fdb'))

    assert (again['bank_movements_differ'], again['bank_movements_known'], again['bank_movements'], again['bank_entries_linked']) == (1, 1, 0, 0)
    assert _snapshot(db) == stock


def test_a_known_movement_with_the_same_account_and_amount_is_known_and_never_differs(db, tmp_path):
    _import(db, _two_lines(tmp_path))
    again = _import(db, _two_lines(tmp_path, 'again.fdb'))
    assert (again['bank_movements_differ'], again['bank_movements_known']) == (0, 2)


def _two_lines_and(tmp_path, name, *more):
    """Die zwei Umsätze von ``_two_lines`` samt Sätzen, dazu die Umsätze ``more`` ohne Satz."""
    rows = [(5, _bank_row('B-1', 11, 10.0, text='Porto')), (6, _bank_row('B-2', 12, 20.0, text='Marken', ACCOUNTINGID=702))]
    return _lines_source(tmp_path, name, [line(5, amount=-10.0, text='Porto Januar', recipient='Post A'),
                                          line(6, amount=-20.0, day='2026-01-06 00:00:00', text='Marken Januar', recipient='Post B'), *more], rows)


@pytest.mark.parametrize('day, amount, blocked', [('2026-01-09', '-30.00', True), ('2026-01-10', '-30.00', False), ('2026-01-09', '-31.00', False), ('2026-01-09', '30.00', False)],
                         ids=['gleich', 'anderer-Tag', 'anderer-Betrag', 'anderes-Vorzeichen'])
def test_on_an_account_with_own_movements_a_foreign_movement_of_the_same_day_and_amount_blocks_the_line(db, tmp_path, day, amount, blocked):
    _import(db, _two_lines(tmp_path))
    _hand_movement(db, _account_id(db), minor(amount), day=day)

    again = _import(db, _two_lines_and(tmp_path, 'again.fdb', line(7, amount=-30.0, day='2026-01-09 00:00:00')))

    assert (again['bank_lines_blocked'], again['bank_accounts_blocked'], again['bank_movements']) == ((1, [1800], 0) if blocked else (0, [], 1))
    assert again['bank_movements_known'] == 2


def test_a_foreign_movement_of_the_same_day_and_amount_on_another_account_does_not_block(db, tmp_path):
    other = bank_account(db, 'Zweitkonto', 1810)
    _hand_movement(db, other, minor('-30.00'), day='2026-01-09')
    result = _import(db, _two_lines_and(tmp_path, 'db.fdb', line(7, amount=-30.0, day='2026-01-09 00:00:00')))
    assert (result['bank_lines_blocked'], result['bank_movements']) == (0, 3)


def test_a_blocked_line_leaves_its_entries_free_and_the_other_lines_are_taken(db, tmp_path):
    account_id = _account_id(db)
    _hand_movement(db, account_id, minor('-77.00'), day='2026-02-01', source_row=99)                  # eine eigene: das Konto trägt schon eine aus der Datenbank
    _hand_movement(db, account_id, minor('-20.00'), day='2026-01-06')                                  # eine fremde: Tag und Betrag des Umsatzes 6
    result = _import(db, _two_lines(tmp_path))

    assert (result['bank_lines_blocked'], result['bank_movements'], result['bank_movements_known']) == (1, 1, 0)
    assert _parents(db)['B-2'] is None and _parents(db)['B-1'] is not None


def test_a_line_with_an_entry_below_a_movement_is_booked_and_all_entries_of_it_stay(db, tmp_path):
    _import(db, _plain(tmp_path))
    other = bank_account(db, 'Zweitkonto', 1810)
    foreign = _foreign_movement(db, other)
    execute(db, "UPDATE Bookings SET ParentBooking_ID = ? WHERE DocumentNumber = 'B-1'", (foreign,))
    rows = [(5, _bank_row('B-1', 11, 10.0, text='Porto')), (6, _bank_row('B-2', 12, 20.0, text='Marken', ACCOUNTINGID=702)),
            (5, _bank_row('B-3', 13, 5.0, text='Nachtrag', ACCOUNTINGID=703))]
    path = _lines_source(tmp_path, 'db.fdb', [line(5, amount=-15.0), line(6, amount=-20.0, day='2026-01-06 00:00:00')], rows)

    result = _import(db, path)

    assert (result['bank_lines_booked'], result['bank_movements'], result['bank_entries_linked'], result['bank_entries_missing']) == (1, 1, 1, 0)
    assert _parents(db)['B-1'] == foreign and _parents(db)['B-3'] is None and _parents(db)['B-2'] is not None


def test_an_entry_that_the_run_did_not_place_is_counted_as_missing_and_stays_free(db, tmp_path, monkeypatch):
    original = Database._insert_wiso_bookings

    def forgetting(self, *args, **kwargs):
        outcome = original(self, *args, **kwargs)
        placed = args[4] if len(args) > 4 else kwargs['placed']
        placed.pop(min(placed))
        return outcome

    monkeypatch.setattr(Database, '_insert_wiso_bookings', forgetting)
    result = _import(db, _two_lines(tmp_path))

    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_entries_missing'], result['bank_movements_open']) == (2, 1, 1, 1)
    assert _parents(db)['B-1'] is None and _parents(db)['B-2'] == _movement_ids(db)[1]
    assert result['bank_unbalanced'] == 0                                                         # eine Bewegung ohne Satz ist kein Split


def test_a_line_with_several_entries_counts_only_the_missing_ones(db, tmp_path, monkeypatch):
    original = Database._insert_wiso_bookings

    def forgetting(self, *args, **kwargs):
        outcome = original(self, *args, **kwargs)
        placed = args[4] if len(args) > 4 else kwargs['placed']
        placed.pop(min(placed))
        return outcome

    monkeypatch.setattr(Database, '_insert_wiso_bookings', forgetting)
    rows = [(5, _bank_row('B-1', 11, 10.0, ACCOUNTINGID=701)), (5, _bank_row('B-2', 11, 20.0, ACCOUNTINGID=702)), (5, _bank_row('B-3', 11, 5.0, ACCOUNTINGID=703))]
    result = _import(db, _lines_source(tmp_path, 'db.fdb', [line(5, amount=-35.0)], rows))

    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_entries_missing'], result['bank_movements_open']) == (1, 2, 1, 0)
    assert _parents(db)['B-1'] is None and _parents(db)['B-2'] is not None and _parents(db)['B-3'] is not None


def test_an_entry_that_an_earlier_import_put_on_the_base_account_is_recognized_and_attached(db, tmp_path):
    old = _subaccount_source(tmp_path / 'old.fdb', extern=False)
    bank = bank_tables(accounts=[account(1, 1200)], lines=[line(5, amount=-119.0, day='2026-03-05 00:00:00')], payments=[(11, 5)])
    new = _subaccount_source(tmp_path / 'new.fdb', extern=True, bank=bank)
    first = _import(db, old)
    assert (first['imported'], first['subaccount_rows']) == (1, 0) and _movements(db) == []

    second = _import(db, new)

    assert (second['imported'], second['subaccount_rows']) == (0, 1)
    assert (second['bank_movements'], second['bank_entries_linked'], second['bank_entries_missing'], second['bank_unbalanced']) == (1, 1, 0, 0)
    assert _parents(db) == {'PR-S01': _movement_ids(db)[0]}
    assert query(db, "SELECT c.AccountNumber FROM Bookings b JOIN ChartOfAccounts c ON c.ID = b.COA_ID WHERE b.BookingType = 'entry'") == [(6530,)]          # bleibt auf dem Basiskonto


def _subaccount_source(path, extern, bank=None):
    """Eine Datenbank mit einem Unterkonto (4532 unter 4530): mit ``extern`` kennt sie dessen eigene SKR04-Nummer 6532, ohne liest der Leser das Basiskonto 6530."""
    builder = FdbBuilder(page_size=16384)
    plan = builder.table('BAS_FINACC_PLAN', [Column('ID', LONG, 4), Column('SKR04', LONG, 4), Column('BOOKINGYEAR', SHORT, 2), Column('ACCOUNTTEXT', TEXT, 40)])
    for skr03, skr04, text in ((1200, 1800, 'Bank'), (4530, 6530, 'Kfz-Betriebskosten')):
        plan.add(ID=skr03, SKR04=skr04, BOOKINGYEAR=2026, ACCOUNTTEXT=text)
    subaccounts = builder.table('FINT_ACCOUNTS', [Column('ID', LONG, 4), Column('ACCOUNTNO', LONG, 4), Column('BASEACCOUNTNO', LONG, 4), Column('ACCOUNTLABEL', TEXT, 40)])
    subaccounts.add(ID=1, ACCOUNTNO=4532, BASEACCOUNTNO=4530, ACCOUNTLABEL='Kfz Fahrzeug A')
    if extern:
        table = builder.table('FINT_EXTERNDEFS', [Column('ID', LONG, 4), Column('ACCOUNTNO', LONG, 4), Column('FINTABLEID', LONG, 4), Column('EXTERNKIND', SHORT, 2),
                                                  Column('EXTERNVALUE', TEXT, 20)])
        table.add(ID=1, ACCOUNTNO=4532, FINTABLEID=7, EXTERNKIND=82, EXTERNVALUE='6532')
    bookings = builder.table('MOV_FINACC_ACCRECORDS', [
        Column('ID', LONG, 4), Column('ACCOUNTINGID', LONG, 4), Column('ACCOUNTING_DATE', TIMESTAMP, 8), Column('AMOUNTNET', INT64, 8, scale=-2),
        Column('AMOUNTGROSS', INT64, 8, scale=-2), Column('TAXRATE', INT64, 8, scale=-2), Column('ACCOUNTNO', LONG, 4), Column('CONTRA_ACCOUNTNO', LONG, 4),
        Column('ACCOUNTING_TEXT', TEXT, 60), Column('REFERENCENO', TEXT, 20), Column('PAYMENTID', LONG, 4)])
    bookings.add(ID=1, ACCOUNTINGID=701, ACCOUNTING_DATE='2026-03-05 00:00:00', AMOUNTGROSS=119.0, ACCOUNTNO=4532, CONTRA_ACCOUNTNO=1200,
                 ACCOUNTING_TEXT='Probe Kfz Fahrzeug A', REFERENCENO='PR-S01', PAYMENTID=11)
    if bank is not None:
        add_bank_tables(builder, bank)
    return builder.write(str(path))


def test_a_new_movement_whose_entries_do_not_add_up_is_counted_and_only_in_the_run_that_made_it(db, tmp_path):
    rows = [(5, _bank_row('B-1', 11, 60.0)), (6, _bank_row('B-2', 12, 20.0, ACCOUNTINGID=702))]
    lines = [line(5, amount=-100.0), line(6, amount=-20.0, day='2026-01-06 00:00:00')]

    first = _import(db, _lines_source(tmp_path, 'db.fdb', lines, rows))
    assert (first['bank_movements'], first['bank_entries_linked'], first['bank_unbalanced'], first['bank_entries_missing']) == (2, 2, 1, 0)

    again = _import(db, _lines_source(tmp_path, 'again.fdb', lines, rows))
    assert (again['bank_movements'], again['bank_movements_known'], again['bank_unbalanced']) == (0, 2, 0)          # sie zählt nur Bewegungen dieses Laufs


def test_the_count_of_unbalanced_movements_is_zero_when_the_entries_add_up_and_for_open_movements(db, tmp_path):
    rows = [(5, _bank_row('B-1', 11, 10.0))]
    result = _import(db, _lines_source(tmp_path, 'db.fdb', [line(5, amount=-10.0), line(6, amount=-3.0, day='2026-01-06 00:00:00')], rows))
    assert (result['bank_movements'], result['bank_movements_open'], result['bank_unbalanced']) == (2, 1, 0)


# ══ C. Die Ergebnisseite ════════════════════════════════════════════════════════════════════════

FULL = {'bank_accounts_created': [1800, 1810], 'bank_movements': 7, 'bank_entries_linked': 5, 'bank_movements_open': 2, 'bank_lines_unassigned': 4,
        'bank_accounts_unassigned': [1500, 1505], 'bank_lines_blocked': 6, 'bank_accounts_blocked': [1810], 'bank_lines_unusable': 8, 'bank_accounts_declined': [1820, 1830],
        'bank_lines_booked': 9, 'bank_movements_differ': 10, 'bank_entries_missing': 11, 'bank_unbalanced': 12, 'bank_booked_in_app': 13}


def test_the_page_names_every_count_of_the_step():
    html = fdb_bank_lines(FULL)
    assert 'Zahlungskonto aus der Datenbank angelegt: 1800, 1810.' in html
    assert '7 Bankbewegungen aus den Kontoumsätzen der Datenbank angelegt, 5 Buchungssätze daran gehängt; 2 Bewegungen haben in der Datenbank keinen Buchungssatz und sind offen.' in html
    assert 'liegen auf einer Kasse' not in html
    assert '4 Kontoumsätze nicht übernommen: Ihr Konto (1500, 1505) ist in der App kein eindeutiges Zahlungskonto' in html
    assert '6 Kontoumsätze nicht übernommen: Auf dem Konto (1810) stehen schon Bewegungen anderer Herkunft (Kontoauszüge oder von Hand gebucht)' in html
    assert '8 Kontoumsätze ohne Buchungstag, ohne Betrag oder in einer anderen Währung als Euro nicht übernommen' in html
    assert 'Konto der Datenbank nicht als Zahlungskonto angelegt (1820, 1830)' in html and 'Ist es dasselbe Bankkonto, ' in html
    assert '9 Kontoumsätze nicht übernommen: Ihre Buchungssätze hängen schon an einer Bankbewegung' in html
    assert '10 Kontoumsätze treffen auf eine früher angelegte Bankbewegung mit anderem Konto oder Betrag' in html
    assert '11 Buchungssätze ließen sich nicht an ihre neue Bankbewegung hängen' in html
    assert 'Bei 12 Bankbewegungen dieses Imports ergeben die Buchungssätze nicht den Betrag' in html
    assert '13 Buchungssätze der Datenbank nicht angelegt: Ihr Kontoumsatz oder ein anderer desselben Vorgangs ist in der App schon gebucht.' in html
    assert _import_notices(FULL).count('Kontoumsätze') == html.count('Kontoumsätze')          # die Ergebnisseite zeigt dieselben Zeilen


@pytest.mark.parametrize('key, fragment', [('bank_accounts_created', 'Zahlungskonto aus der Datenbank'), ('bank_movements', 'Bankbewegungen aus den Kontoumsätzen'),
                                           ('bank_lines_unassigned', 'kein eindeutiges Zahlungskonto'),
                                           ('bank_lines_blocked', 'Bewegungen anderer Herkunft (Kontoauszüge oder von Hand gebucht)'), ('bank_lines_unusable', 'ohne Buchungstag'),
                                           ('bank_accounts_declined', 'nicht als Zahlungskonto angelegt (1820, 1830)'), ('bank_lines_booked', 'hängen schon an einer Bankbewegung'),
                                           ('bank_movements_differ', 'mit anderem Konto oder Betrag'), ('bank_entries_missing', 'ließen sich nicht an ihre neue Bankbewegung'),
                                           ('bank_unbalanced', 'ergeben die Buchungssätze nicht den Betrag'), ('bank_booked_in_app', 'ist in der App schon gebucht')])
def test_each_line_stands_alone_and_only_with_its_own_count(key, fragment):
    html = fdb_bank_lines({key: FULL[key]})
    assert fragment in html and html.count('<p>') == 1


def test_the_page_says_nothing_without_a_count_or_with_zeros():
    assert fdb_bank_lines({}) == ''
    assert fdb_bank_lines({key: ([] if isinstance(value, list) else 0) for key, value in FULL.items()}) == ''
    assert fdb_bank_lines({'bank_movements_open': 3, 'bank_entries_linked': 4}) == ''                       # sie hängen am Zähler der Bewegungen


def test_the_removed_counter_of_cash_lines_gives_no_line():
    assert fdb_bank_lines({'bank_lines_cash': 3}) == '' and fdb_bank_lines({**FULL, 'bank_lines_cash': 3}) == fdb_bank_lines(FULL)


@pytest.mark.parametrize('key', ['bank_movements', 'bank_lines_unassigned', 'bank_lines_blocked', 'bank_lines_unusable', 'bank_lines_booked',
                                 'bank_movements_differ', 'bank_entries_missing', 'bank_unbalanced', 'bank_booked_in_app'])
@pytest.mark.parametrize('value', ['3', [3], -1, True, False, 0, None, 2.5, {}], ids=repr)
def test_a_broken_count_gives_no_line_and_no_error(key, value):
    assert fdb_bank_lines({key: value}) == ''


@pytest.mark.parametrize('value', ['3', None, -2, True, 2.5], ids=repr)
def test_a_broken_second_count_of_the_movements_line_reads_as_zero(value):
    html = fdb_bank_lines({'bank_movements': 2, 'bank_entries_linked': value, 'bank_movements_open': value})
    assert '2 Bankbewegungen' in html and '0 Buchungssätze daran gehängt.' in html and 'offen' not in html


@pytest.mark.parametrize('numbers', ['abc', None, 1500, {}, ['<b>x</b>'], [True, 2.5, '<script>alert(1)</script>']], ids=repr)
def test_broken_account_numbers_leave_the_brackets_out_and_the_markup_out(numbers):
    html = fdb_bank_lines({'bank_lines_unassigned': 1, 'bank_accounts_unassigned': numbers, 'bank_lines_blocked': 1, 'bank_accounts_blocked': numbers,
                            'bank_accounts_created': numbers})
    assert '<b>' not in html and '<script>' not in html and '()' not in html and 'Ihr Konto ist in der App' in html and 'Auf dem Konto stehen' in html
    assert 'Zahlungskonto aus der Datenbank' not in html


@pytest.mark.parametrize('numbers', ['abc', None, 1820, {}, ['<b>x</b>'], [True, 2.5, '<script>alert(1)</script>']], ids=repr)
def test_broken_numbers_of_declined_accounts_give_no_line(numbers):
    assert fdb_bank_lines({'bank_accounts_declined': numbers}) == ''


def test_the_declined_numbers_are_masked_and_only_whole_numbers_get_through():
    html = fdb_bank_lines({'bank_accounts_declined': [1820, '<b>x</b>', True, 1830]})
    assert '(1820, 1830)' in html and '<b>' not in html


def test_the_account_numbers_of_the_page_are_masked_and_only_whole_numbers_get_through():
    html = fdb_bank_lines({'bank_lines_unassigned': 2, 'bank_accounts_unassigned': [1500, '<b>x</b>', True, 1505, 2.5, '<i>1</i>'], 'bank_accounts_created': ['<u>1</u>', 1800]})
    assert 'Ihr Konto (1500, 1505)' in html and 'angelegt: 1800.' in html and '<b>' not in html and '<i>' not in html and '<u>' not in html


def test_the_texts_of_the_page_name_no_brand_or_product():
    text = fdb_bank_lines(FULL).lower()
    for word in ('wiso', 'datev', 'lexware', 'buhl', 'mein büro'):
        assert word not in text


# ── Dieselbe Kontonummer, aber ein anderes Bankkonto: Die Nummer allein entscheidet nicht ─────────────────────────────────────────────────────
def test_a_line_of_another_bank_account_with_the_same_number_gets_no_movement(tmp_db, tmp_path):
    """Die App führt unter 1800 ein Bankkonto mit einer anderen IBAN als das Konto der Quelle: Die Umsätze der Quelle gehören nicht darauf."""
    _insert_account(tmp_db, 'Konto der App', 1800, iban=IBAN_2)
    result = _import(tmp_db, _one_account(tmp_path))
    assert (result['bank_movements'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (0, 1, [1800])
    assert _movements(tmp_db) == [] and result['bank_accounts_created'] == [] and result['bank_accounts_declined'] == []
    assert query(tmp_db, "SELECT COUNT(*) FROM Bookings WHERE BookingType = 'entry' AND ParentBooking_ID IS NOT NULL") == [(0,)]


@pytest.mark.parametrize('app_iban, source_iban', [(IBAN, IBAN), (IBAN, 'de00 0000-0000 0000 0000 01'), (None, IBAN), ('12345', IBAN), (IBAN_2, ''), (IBAN_2, '4711')],
                         ids=['gleich', 'gleich-andere-Schreibweise', 'App-ohne', 'App-keine-IBAN', 'Quelle-ohne', 'Quelle-keine-IBAN'])
def test_a_line_goes_to_the_account_of_its_number_when_the_ibans_agree_or_one_of_them_is_no_iban(tmp_db, tmp_path, app_iban, source_iban):
    _insert_account(tmp_db, 'Konto der App', 1800, iban=app_iban)
    result = _import(tmp_db, _one_account(tmp_path, iban=source_iban))
    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_lines_unassigned']) == (1, 1, 0)


def test_of_two_accounts_of_the_source_with_one_number_only_the_lines_of_the_same_bank_account_are_taken(tmp_db, tmp_path):
    """Zwei Konten der Quelle tragen dasselbe Sachkonto, die App führt eines davon: Nur dessen Umsätze werden Bewegungen."""
    _insert_account(tmp_db, 'Konto der App', 1800, iban=IBAN)
    bank = bank_tables(accounts=[account(1, 1200), account(2, 1200, label='Zweites Konto', iban=IBAN_2)],
                       lines=[line(5, account_id=1), line(6, account_id=2), line(7, account_id=2)], payments=[(11, 5)])
    result = _import(tmp_db, _wiso(tmp_path, [_bank_row()], bank))
    assert (result['bank_movements'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (1, 2, [1800])
    assert len(_movements(tmp_db)) == 1


def test_an_account_is_declined_when_a_bank_account_of_the_app_carries_something_that_is_no_iban(tmp_db, tmp_path):
    """Trägt ein Bankkonto der App keine IBAN in gültiger Form, lässt sich nicht sagen, ob es dasselbe ist: kein zweites Konto."""
    _insert_account(tmp_db, 'Altes Konto', 1810, iban='12345')
    result = _import(tmp_db, _one_account(tmp_path))
    assert (result['bank_accounts_created'], result['bank_accounts_declined'], result['bank_movements']) == ([], [1800], 0)


def test_new_entries_of_a_line_whose_movement_differs_are_counted_as_missing(db, tmp_path):
    """Eine wiedererkannte Bewegung trägt einen anderen Betrag: Sie bleibt, und ein in der Quelle neu hinzugekommener Satz des Umsatzes bleibt frei – gezählt."""
    _import(db, _wiso(tmp_path, [_bank_row()], _first_bank()))
    (movement,) = _movement_ids(db)
    execute(db, 'UPDATE Bookings SET Amount = Amount - 10000 WHERE ID = ?', (movement,))
    rows = [_bank_row('B-1', 11, 10.0), _bank_row('B-9', 11, 5.0, text='Nachtrag', ACCOUNTINGID=709)]
    again = _import(db, _wiso(tmp_path, rows, _first_bank(), name='zwei.fdb'))
    assert (again['bank_movements_differ'], again['bank_movements_known'], again['bank_movements'], again['bank_entries_linked']) == (1, 0, 0, 0)
    assert again['bank_entries_missing'] == again['imported'] == 1
