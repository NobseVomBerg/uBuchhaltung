# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Kontoumsätze der WISO-Datenbank auf einer Kasse und auf dem Verrechnungskonto (``docs/regeln/import.md``, „Kontoumsätze der Datenbank“).

* Ein Umsatz auf einem Zahlungskonto OHNE Bank (``Accounts.IsCash = 1``: Kasse, Verrechnungskonto) wird eine Bewegung wie auf einem Bankkonto, seine
  Sätze werden ihre Kinder; der Zähler ``bank_lines_cash`` gibt es nicht mehr. Alle Sperren gelten dort wie bei einer Bank.
* Ein Zahlungskonto ohne Bank legt der Import nie an – weder eine Kasse noch das Verrechnungskonto (1460): Führt die App keines mit der Nummer,
  bleiben die Umsätze ohne Bewegung und werden gezählt (``bank_lines_unassigned``).

Alle Namen, IBANs und Beträge sind erfunden.
"""
from decimal import Decimal

import pytest

import server.handlers as handlers
from db import Database
from tests.entry_form_helpers import euer, execute, minor, query, wiso_row
from tests.test_wiso_fdb_bank_movements import (CHART, _accounts_stock, _hand_movement, _import, _insert_account, _movement_ids, _movements,
                                                _notes, _parents, _snapshot, _wiso)
from tests.wiso_bank_helpers import IBAN, account, bank_tables, line

SKR03_CLEARING = 1360                  # 1360 → 1460 im Kontenrahmen der Testquelle
SKR03_CASH = 1000                      # 1000 → 1600
CHART_CASHES = CHART + ((1010, 1610, 'Zweite Kasse'),)


def _source(tmp_path, skr03=SKR03_CLEARING, name='db.fdb', with_entry=True, **account_kwargs):
    """Ein eigenes Konto der Quelle auf ``skr03`` mit einem Umsatz (Nr. 5); der Satz „Aufwand an Konto“ ``C-1`` zeigt über die Zahlung 11 auf ihn."""
    kwargs = dict(label='', bank_name='', iban='', bic='')
    kwargs.update(account_kwargs)
    bank = bank_tables(accounts=[account(1, skr03, **kwargs)], lines=[line(5)], payments=[(11, 5)])
    rows = [wiso_row(4980, skr03, 10.0, 'C-1', PAYMENTID=11)] if with_entry else []
    return _wiso(tmp_path, rows, bank, name=name, chart=CHART_CASHES)


def _accounts(db, skr):
    """``(Name, Number, BIC, BankName, IsCash, SKRAccount)`` der Zahlungskonten mit dieser Nummer."""
    return query(db, 'SELECT Name, Number, BIC, BankName, IsCash, SKRAccount FROM Accounts WHERE SKRAccount = ?', (skr,))


def _account_id(db, skr):
    return query(db, 'SELECT ID FROM Accounts WHERE SKRAccount = ?', (skr,))[0][0]


def _payment_account(db, name, skr, is_cash=1):
    """Ein Zahlungskonto von Hand (ohne IBAN)."""
    db.insert_account(name, 'Owner', None, None, None, is_cash=is_cash, skr_account=skr)
    return next(row[0] for row in db.fetch_accounts() if row[1] == name)


def _coa_id(db, number):
    return query(db, 'SELECT ID FROM ChartOfAccounts WHERE AccountNumber = ?', (number,))[0][0]


def _entry(db, number, coa=None, counter=None, side='both', ref='H-1', amount=3333):
    """Ein freier Buchungssatz von Hand (ohne Quelle, ohne Bewegung darüber): Konto 6850 und Gegenkonto ``number``."""
    columns = {'COA_ID': _coa_id(db, 6850), 'CounterCOA_ID': _coa_id(db, number)}
    if side == 'coa':
        del columns['CounterCOA_ID']
    elif side == 'counter':
        del columns['COA_ID']
    columns.update({key: value for key, value in (('COA_ID', coa), ('CounterCOA_ID', counter)) if value is not None})
    names = ', '.join(columns)
    execute(db, f"INSERT INTO Bookings (DateBooking, Amount, Currency, Text, BookingType, AutoMirror, DocumentNumber, {names}) "
                f"VALUES ('2026-01-09', ?, 'EUR', 'Von Hand', 'entry', 0, ?, {', '.join('?' * len(columns))})", (amount, ref, *columns.values()))
    return query(db, 'SELECT ID FROM Bookings WHERE DocumentNumber = ?', (ref,))[0][0]


def _row(db, booking_id):
    return query(db, 'SELECT * FROM Bookings WHERE ID = ?', (booking_id,))


def _count(db, table='Bookings'):
    return query(db, f'SELECT COUNT(*) FROM {table}')[0][0]


# ── 1–3: Umsätze auf einem Zahlungskonto ohne Bank ─────────────────────────────────────────────────

def test_a_line_on_the_cash_account_of_the_app_is_a_movement_and_its_entry_is_its_child(tmp_db, tmp_path):
    assert query(tmp_db, 'SELECT IsCash FROM Accounts WHERE SKRAccount = 1600') == [(1,)]
    result = _import(tmp_db, _source(tmp_path, SKR03_CASH))

    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_movements_open'], result['bank_accounts_created']) == (1, 1, 0, [])
    assert 'bank_lines_cash' not in result
    (movement,) = _movement_ids(tmp_db)
    assert [row[:3] for row in _movements(tmp_db)] == [('2026-01-05', _account_id(tmp_db, 1600), minor('-10.00'))]
    assert _parents(tmp_db) == {'C-1': movement}


def test_a_line_on_an_existing_payment_account_without_bank_on_1460_is_a_movement_too(tmp_db, tmp_path):
    """So führen ältere Installationen ihre „Kasse“: ein Zahlungskonto ohne Bank auf dem Sachkonto 1460."""
    cash = _payment_account(tmp_db, 'Kasse alt', 1460)
    stock = _accounts_stock(tmp_db)
    result = _import(tmp_db, _source(tmp_path))

    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_accounts_created'], result['bank_accounts_declined']) == (1, 1, [], [])
    (movement,) = _movement_ids(tmp_db)
    assert _movements(tmp_db)[0][1] == cash and _parents(tmp_db) == {'C-1': movement}
    assert _accounts_stock(tmp_db) == stock                                         # kein zweites Konto


@pytest.mark.parametrize('how', ['Kasse', '1460'])
def test_a_line_without_an_entry_on_an_account_without_bank_is_an_open_movement(tmp_db, tmp_path, how):
    if how == '1460':
        _payment_account(tmp_db, 'Kasse alt', 1460)
    result = _import(tmp_db, _source(tmp_path, SKR03_CASH if how == 'Kasse' else SKR03_CLEARING, with_entry=False))

    assert (result['bank_movements'], result['bank_movements_open'], result['bank_entries_linked']) == (1, 1, 0)
    assert len(_movements(tmp_db)) == 1 and _parents(tmp_db) == {}


# ── 4–6: Sperren gelten auch dort ───────────────────────────────────────────────────────────────────

def _movement_by_the_mask(db, account_id):
    """Eine Bewegung samt Satz über die Buchungsmaske: Zahlung auf ein Zweckkonto, Konto = ``account_id``."""
    post = {'transaction_id': ['0'], 'date': ['2026-01-02'], 'amount': ['-5.00'], 'account': [str(account_id)], 'coa_id': [str(_coa_id(db, 6850))]}
    status, location = handlers.handle_add_transaction(db, post)
    assert status == 303, (status, location)


@pytest.mark.parametrize('how', ['Buchungsmaske', 'SQL'])
def test_a_cash_account_with_a_movement_of_another_origin_blocks_the_lines_and_the_entries_stay_free(tmp_db, tmp_path, how):
    kasse = _account_id(tmp_db, 1600)
    if how == 'Buchungsmaske':
        _movement_by_the_mask(tmp_db, kasse)
    else:
        _hand_movement(tmp_db, kasse, minor('-5.00'))
    assert query(tmp_db, "SELECT COUNT(*) FROM Bookings WHERE BookingType = 'bank' AND Account_ID = ?", (kasse,)) == [(1,)]
    before = _count(tmp_db), _notes(tmp_db)
    result = _import(tmp_db, _source(tmp_path, SKR03_CASH))

    assert (result['bank_lines_blocked'], result['bank_accounts_blocked'], result['bank_movements'], result['bank_entries_linked']) == (1, [1600], 0, 0)
    assert _parents(tmp_db)['C-1'] is None
    assert len(_movement_ids(tmp_db)) == 1 and _count(tmp_db) == before[0] + 1                      # nur der Satz der Quelle kam dazu


def test_free_entries_of_my_own_on_the_cash_account_stay_free_and_unchanged(tmp_db, tmp_path):
    kasse = _coa_id(tmp_db, 1600)
    mine = [_entry(tmp_db, 1600, ref='H-1', amount=3333), _entry(tmp_db, 1600, ref='H-2', amount=-4444, side='counter', coa=kasse)]
    before = [_row(tmp_db, booking) for booking in mine]
    result = _import(tmp_db, _source(tmp_path, SKR03_CASH))

    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_lines_blocked']) == (1, 1, 0)
    (movement,) = _movement_ids(tmp_db)
    assert _parents(tmp_db) == {'H-1': None, 'H-2': None, 'C-1': movement}
    assert [_row(tmp_db, booking) for booking in mine] == before


def test_a_cash_account_without_a_number_leaves_the_lines_unassigned_and_creates_nothing(tmp_db, tmp_path):
    execute(tmp_db, 'UPDATE Accounts SET SKRAccount = NULL WHERE IsCash = 1')
    stock = _accounts_stock(tmp_db)
    result = _import(tmp_db, _source(tmp_path, SKR03_CASH))

    assert (result['bank_lines_unassigned'], result['bank_accounts_unassigned'], result['bank_movements'], result['bank_accounts_created']) == (1, [1600], 0, [])
    assert result['bank_accounts_declined'] == [] and _accounts_stock(tmp_db) == stock
    assert _movements(tmp_db) == [] and _parents(tmp_db) == {'C-1': None}


# ── 7: Der Import legt kein Zahlungskonto ohne Bank an ───────────────────────────────────────────────

@pytest.mark.parametrize('skr03, skr04', [(SKR03_CLEARING, 1460), (SKR03_CASH, 1600), (1010, 1610)], ids=['1460', '1600', '1610'])
def test_an_account_without_bank_of_the_source_is_never_created(tmp_db, tmp_path, skr03, skr04):
    """Führt die App kein Zahlungskonto mit der Nummer, bleibt es dabei: kein Konto, keine Bewegung, der Umsatz gezählt, der Satz frei."""
    if skr04 == 1600:
        execute(tmp_db, 'UPDATE Accounts SET SKRAccount = 1601 WHERE IsCash = 1')              # die App hat dann kein Zahlungskonto mit 1600
    stock = _accounts_stock(tmp_db)
    result = _import(tmp_db, _source(tmp_path, skr03, label='Handkasse'))

    assert result['bank_accounts_created'] == [] and result['bank_accounts_declined'] == [] and _accounts_stock(tmp_db) == stock
    assert (result['bank_lines_unassigned'], result['bank_accounts_unassigned'], result['bank_movements']) == (1, [skr04], 0)
    assert _accounts(tmp_db, skr04) == [] and _parents(tmp_db) == {'C-1': None}


def test_a_bank_account_of_the_source_is_still_created_next_to_an_account_without_bank(tmp_db, tmp_path):
    """Ein Bankkonto der Quelle entsteht wie bisher, das Verrechnungskonto daneben nicht."""
    bank = bank_tables(accounts=[account(1, 1200), account(2, SKR03_CLEARING, label='Geldtransit', bank_name='', iban='', bic='')],
                       lines=[line(5), line(6, account_id=2, amount=-20.0, day='2026-01-06 00:00:00')], payments=[(11, 5), (12, 6)])
    rows = [wiso_row(4980, 1200, 10.0, 'B-1', PAYMENTID=11), wiso_row(4980, SKR03_CLEARING, 20.0, 'C-1', PAYMENTID=12, ACCOUNTINGID=702)]
    result = _import(tmp_db, _wiso(tmp_path, rows, bank, chart=CHART_CASHES))

    assert result['bank_accounts_created'] == [1800] and result['bank_accounts_declined'] == []
    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (1, 1, 1, [1460])
    assert _accounts(tmp_db, 1460) == [] and _parents(tmp_db)['C-1'] is None and _parents(tmp_db)['B-1'] == _movement_ids(tmp_db)[0]


def test_a_clearing_account_does_not_count_for_the_iban_check_of_a_bank_account(tmp_db, tmp_path):
    """Es ist ``IsCash = 1`` und ohne IBAN – ein Bankkonto der Quelle ohne IBAN wird daran nicht abgelehnt."""
    _payment_account(tmp_db, 'Kasse alt', 1460)
    result = _import(tmp_db, _wiso(tmp_path, [wiso_row(4980, 1200, 10.0, 'B-1', PAYMENTID=11)],
                                   bank_tables(accounts=[account(1, 1200, iban='')], lines=[line(5)], payments=[(11, 5)]), chart=CHART_CASHES))
    assert result['bank_accounts_created'] == [1800] and result['bank_accounts_declined'] == [] and result['bank_movements'] == 1


# ── 13, 14: Zweiter Lauf, freie Sätze ────────────────────────────────────────────────────────────────

def _setup(how, db):
    if how == '1460-vorhanden':
        _payment_account(db, 'Kasse alt', 1460)
    return SKR03_CASH if how == 'Kasse' else SKR03_CLEARING


@pytest.mark.parametrize('how', ['Kasse', '1460-vorhanden'])
def test_a_second_run_creates_nothing_twice(tmp_db, tmp_path, how):
    skr03 = _setup(how, tmp_db)
    first = _import(tmp_db, _source(tmp_path, skr03))
    assert first['bank_movements'] == 1 and first['bank_accounts_created'] == []
    stock = _snapshot(tmp_db)
    again = _import(tmp_db, _source(tmp_path, skr03, name='again.fdb'))

    assert (again['bank_movements'], again['bank_movements_known'], again['bank_accounts_created'], again['bank_entries_linked']) == (0, 1, [], 0)
    assert (again['bank_movements_differ'], again['bank_lines_blocked'], again['bank_lines_booked'], again['bank_lines_unassigned']) == (0, 0, 0, 0)
    assert _snapshot(tmp_db) == stock and len(_accounts(tmp_db, 1460)) == (0 if how == 'Kasse' else 1)


@pytest.mark.parametrize('how', ['Kasse', '1460-vorhanden'])
def test_free_entries_of_an_earlier_run_get_a_new_movement_and_are_not_created_twice(tmp_db, tmp_path, how):
    skr03 = _setup(how, tmp_db)
    _import(tmp_db, _source(tmp_path, skr03))
    (old,) = _movement_ids(tmp_db)
    execute(tmp_db, "UPDATE Bookings SET ParentBooking_ID = NULL WHERE BookingType = 'entry'")
    execute(tmp_db, 'DELETE FROM BookingSources WHERE Booking_ID = ?', (old,))
    execute(tmp_db, 'DELETE FROM Bookings WHERE ID = ?', (old,))
    assert _movement_ids(tmp_db) == [] and _parents(tmp_db) == {'C-1': None}
    entries = query(tmp_db, "SELECT * FROM Bookings WHERE BookingType = 'entry'")

    again = _import(tmp_db, _source(tmp_path, skr03, name='again.fdb'))

    assert (again['bank_movements'], again['bank_entries_linked'], again['bank_entries_missing'], again['imported']) == (1, 1, 0, 0)
    (movement,) = _movement_ids(tmp_db)
    assert _parents(tmp_db) == {'C-1': movement}
    assert query(tmp_db, "SELECT ParentBooking_ID FROM Bookings WHERE BookingType = 'entry'") == [(movement,)]
    assert query(tmp_db, "SELECT COUNT(*) FROM Bookings WHERE BookingType = 'entry'") == [(len(entries),)]


# ── 16: EÜR ─────────────────────────────────────────────────────────────────────────────────────────

def test_an_entry_on_a_payment_account_without_bank_stands_once_in_the_euer(tmp_db, tmp_path):
    """Der Satz „Aufwand an 1460“ zählt genau einmal – nicht noch einmal über seine Bewegung – und so wie derselbe Satz an einer Bank."""
    other = Database(db_name=str(tmp_path / 'bank.db'))
    other.insert_account('Quellen-Bank', 'Owner', IBAN, 'BIC', 'Bank', is_cash=0, skr_account=1800)
    _import(other, _wiso(tmp_path, [wiso_row(4980, 1200, 10.0, 'B-1', PAYMENTID=11)],
                         bank_tables(accounts=[account(1, 1200)], lines=[line(5)], payments=[(11, 5)]), name='bank.fdb'))
    _payment_account(tmp_db, 'Verrechnung', 1460)
    result = _import(tmp_db, _source(tmp_path))

    assert result['bank_accounts_created'] == [] and result['bank_movements'] == 1 and result['bank_entries_linked'] == 1
    assert len(euer(other)) == 1 and abs(next(iter(euer(other).values()))) == Decimal('10')            # die Bank als Maßstab
    assert euer(tmp_db) == euer(other)
