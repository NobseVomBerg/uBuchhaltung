# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Kontoumsätze der WISO-Datenbank auf einer Kasse und auf dem Verrechnungskonto (``docs/regeln/import.md``, „Kontoumsätze der Datenbank“).

* Ein Umsatz auf einem Zahlungskonto OHNE Bank (``Accounts.IsCash = 1``: Kasse, Verrechnungskonto) wird eine Bewegung wie auf einem Bankkonto, seine
  Sätze werden ihre Kinder; der Zähler ``bank_lines_cash`` gibt es nicht mehr. Alle Sperren gelten dort wie bei einer Bank.
* Eine Kasse legt der Import nie an. Das Verrechnungskonto (1460) legt er als Zahlungskonto ohne Bank an (``IsCash = 1``), wenn kein Konto der Quelle
  mit der Nummer eine IBAN trägt und die übrigen Bedingungen eines Bankkontos erfüllt sind (Abschnitt „Verrechnungskonto anlegen“ unten); sonst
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
from server.pages_miscellaneous import _fdb_bank_items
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


# ── 7: Der Import legt keine Kasse an ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize('skr03, skr04', [(SKR03_CASH, 1600), (1010, 1610)], ids=['1600', '1610'])
def test_a_cash_account_of_the_source_is_never_created(tmp_db, tmp_path, skr03, skr04):
    """Führt die App kein Zahlungskonto mit der Nummer, bleibt es dabei: kein Konto, keine Bewegung, der Umsatz gezählt, der Satz frei."""
    if skr04 == 1600:
        execute(tmp_db, 'UPDATE Accounts SET SKRAccount = 1601 WHERE IsCash = 1')              # die App hat dann kein Zahlungskonto mit 1600
    stock = _accounts_stock(tmp_db)
    result = _import(tmp_db, _source(tmp_path, skr03, label='Handkasse'))

    assert result['bank_accounts_created'] == [] and result['bank_accounts_declined'] == [] and _accounts_stock(tmp_db) == stock
    assert (result['bank_lines_unassigned'], result['bank_accounts_unassigned'], result['bank_movements']) == (1, [skr04], 0)
    assert _accounts(tmp_db, skr04) == [] and _parents(tmp_db) == {'C-1': None}


def test_a_bank_account_of_the_source_is_created_next_to_a_clearing_account_without_iban(tmp_db, tmp_path):
    """Ein Bankkonto der Quelle entsteht wie bisher, das Verrechnungskonto ohne IBAN daneben auch (als Konto ohne Bank)."""
    bank = bank_tables(accounts=[account(1, 1200), account(2, SKR03_CLEARING, label='Geldtransit', bank_name='', iban='', bic='')],
                       lines=[line(5), line(6, account_id=2, amount=-20.0, day='2026-01-06 00:00:00')], payments=[(11, 5), (12, 6)])
    rows = [wiso_row(4980, 1200, 10.0, 'B-1', PAYMENTID=11), wiso_row(4980, SKR03_CLEARING, 20.0, 'C-1', PAYMENTID=12, ACCOUNTINGID=702)]
    result = _import(tmp_db, _wiso(tmp_path, rows, bank, chart=CHART_CASHES))

    assert result['bank_accounts_created'] == [1460, 1800] and result['bank_accounts_declined'] == []
    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (2, 2, 0, [])
    assert [row[0] for row in _accounts(tmp_db, 1460)] == ['Geldtransit'] and _accounts(tmp_db, 1460)[0][4] == 1
    assert set(_parents(tmp_db)) == {'B-1', 'C-1'} and None not in _parents(tmp_db).values()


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


# ══ Verrechnungskonto anlegen (``CLEARING_ACCOUNT_NUMBERS``, ``docs/regeln/import.md``, „Zahlungskonten zuerst“) ══════════════════════════════════

CLEARING_SQL = 'SELECT Name, Number, BIC, BankName, IsCash, SKRAccount, BusinessOnly FROM Accounts WHERE SKRAccount = 1460'
D1, D2 = '2000-01-01', '2100-12-31'


def _clearing_source(tmp_path, accounts=None, lines=None, rows=None, name='db.fdb'):
    """Konten der Quelle (Standard: ein Konto auf 1360 → 1460 ohne IBAN, Bezeichnung „Geldtransit“) mit zwei Umsätzen; zu jedem ein Satz ``C-1``, ``C-2``."""
    accounts = [account(1, SKR03_CLEARING, label='Geldtransit', bank_name='', iban='', bic='')] if accounts is None else accounts
    lines = [line(5), line(6, amount=-20.0, day='2026-01-06 00:00:00')] if lines is None else lines
    rows = ([wiso_row(4980, SKR03_CLEARING, 10.0, 'C-1', PAYMENTID=11), wiso_row(4980, SKR03_CLEARING, 20.0, 'C-2', PAYMENTID=12, ACCOUNTINGID=702)]
            if rows is None else rows)
    return _wiso(tmp_path, rows, bank_tables(accounts=accounts, lines=lines, payments=[(11, 5), (12, 6)]), name=name, chart=CHART_CASHES)


def test_a_clearing_account_of_the_source_is_created_as_a_payment_account_without_bank(tmp_db, tmp_path):
    assert _accounts(tmp_db, 1460) == []
    result = _import(tmp_db, _clearing_source(tmp_path))

    assert result['bank_accounts_created'] == [1460] and result['bank_accounts_declined'] == []
    assert query(tmp_db, CLEARING_SQL) == [('Geldtransit', None, None, None, 1, 1460, 1)]
    assert query(tmp_db, 'SELECT COUNT(*) FROM ChartOfAccounts WHERE AccountNumber = 1460') == [(1,)]
    first, second = _movement_ids(tmp_db)
    assert [row[:3] for row in _movements(tmp_db)] == [('2026-01-05', _account_id(tmp_db, 1460), minor('-10.00')), ('2026-01-06', _account_id(tmp_db, 1460), minor('-20.00'))]
    assert query(tmp_db, "SELECT DISTINCT BookingType FROM Bookings WHERE ID IN (?, ?)", (first, second)) == [('bank',)]
    assert _parents(tmp_db) == {'C-1': first, 'C-2': second}
    assert (result['bank_movements'], result['bank_entries_linked'], result['bank_lines_unassigned']) == (2, 2, 0)


@pytest.mark.parametrize('label', ['', '   ', None], ids=['leer', 'Leerraum', 'None'])
def test_a_clearing_account_without_a_label_is_called_clearing_account(tmp_db, tmp_path, label):
    _import(tmp_db, _clearing_source(tmp_path, accounts=[account(1, SKR03_CLEARING, label=label, bank_name='', iban='', bic='')]))
    assert [row[0] for row in query(tmp_db, CLEARING_SQL)] == ['Verrechnungskonto']


@pytest.mark.parametrize('iban', [IBAN, 'kaputt'], ids=['gültig', 'ungültig'])
def test_a_clearing_account_with_an_iban_in_the_source_is_not_created(tmp_db, tmp_path, iban):
    stock = _accounts_stock(tmp_db)
    result = _import(tmp_db, _clearing_source(tmp_path, accounts=[account(1, SKR03_CLEARING, label='Geldtransit', iban=iban)]))

    assert result['bank_accounts_created'] == [] and result['bank_accounts_declined'] == [1460] and _accounts_stock(tmp_db) == stock
    assert (result['bank_lines_unassigned'], result['bank_accounts_unassigned'], result['bank_movements']) == (2, [1460], 0)
    assert _movements(tmp_db) == [] and set(_parents(tmp_db).values()) == {None}


@pytest.mark.parametrize('which', ['mit-Umsatz', 'ohne-Umsatz'])
def test_a_clearing_account_is_not_created_when_only_one_of_two_accounts_of_the_number_has_an_iban(tmp_db, tmp_path, which):
    accounts = [account(1, SKR03_CLEARING, label='Geldtransit', bank_name='', iban='', bic=''), account(2, SKR03_CLEARING, label='Mit Bank', iban=IBAN)]
    lines = [line(5), line(6, amount=-20.0, day='2026-01-06 00:00:00', account_id=2 if which == 'mit-Umsatz' else 1)]
    result = _import(tmp_db, _clearing_source(tmp_path, accounts=accounts, lines=lines))

    assert result['bank_accounts_created'] == [] and result['bank_accounts_declined'] == [1460] and _accounts(tmp_db, 1460) == []
    assert (result['bank_lines_unassigned'], result['bank_accounts_unassigned'], result['bank_movements']) == (2, [1460], 0)


@pytest.mark.parametrize('name', ['Verrechnungskonto', 'Anderer Name'])
def test_an_existing_payment_account_without_bank_on_1460_is_used_and_no_second_one_is_made(tmp_db, tmp_path, name):
    existing = _payment_account(tmp_db, name, 1460)
    stock = _accounts_stock(tmp_db)
    result = _import(tmp_db, _clearing_source(tmp_path))

    assert result['bank_accounts_created'] == [] and result['bank_accounts_declined'] == [] and _accounts_stock(tmp_db) == stock
    assert [row[1] for row in _movements(tmp_db)] == [existing, existing] and result['bank_movements'] == 2
    assert len(_accounts(tmp_db, 1460)) == 1


@pytest.mark.parametrize('side', ['Gegenkonto', 'Konto', 'leere-Seite'])
def test_a_clearing_account_is_not_created_when_an_entry_of_the_stock_stands_on_1460_or_has_an_empty_side(tmp_db, tmp_path, side):
    if side == 'Gegenkonto':
        _entry(tmp_db, 1460)
    elif side == 'Konto':
        _entry(tmp_db, 6850, coa=_coa_id(tmp_db, 1460))
    else:
        _entry(tmp_db, 6850, side='coa')                                           # nur eine Kontoseite: ein Satz, den ein früherer Import nicht zuordnen konnte
    stock = _accounts_stock(tmp_db)
    result = _import(tmp_db, _clearing_source(tmp_path))

    assert result['bank_accounts_created'] == [] and result['bank_accounts_declined'] == [1460] and _accounts_stock(tmp_db) == stock
    assert (result['bank_lines_unassigned'], result['bank_accounts_unassigned'], result['bank_movements']) == (2, [1460], 0)
    assert _movements(tmp_db) == []


def test_a_clearing_account_without_a_line_is_neither_created_nor_declined(tmp_db, tmp_path):
    result = _import(tmp_db, _clearing_source(tmp_path, lines=[], rows=[]))
    assert result['bank_accounts_created'] == [] and result['bank_accounts_declined'] == [] and _accounts(tmp_db, 1460) == []


def test_a_clearing_account_without_a_line_next_to_a_bank_account_with_one_is_not_created(tmp_db, tmp_path):
    accounts = [account(1, 1200), account(2, SKR03_CLEARING, label='Geldtransit', bank_name='', iban='', bic='')]
    result = _import(tmp_db, _clearing_source(tmp_path, accounts=accounts, lines=[line(5)], rows=[wiso_row(4980, 1200, 10.0, 'B-1', PAYMENTID=11)]))
    assert result['bank_accounts_created'] == [1800] and result['bank_accounts_declined'] == [] and _accounts(tmp_db, 1460) == []


@pytest.mark.parametrize('label, taken, name', [('Geldtransit', 'Geldtransit', 'Geldtransit (1460)'), ('', 'Verrechnungskonto', 'Verrechnungskonto (1460)')],
                         ids=['Bezeichnung', 'ohne-Bezeichnung'])
def test_a_name_that_is_taken_gets_1460_in_brackets_for_the_clearing_account(tmp_db, tmp_path, label, taken, name):
    _payment_account(tmp_db, taken, 1601)
    accounts = [account(1, SKR03_CLEARING, label=label, bank_name='', iban='', bic='')]
    result = _import(tmp_db, _clearing_source(tmp_path, accounts=accounts))

    assert result['bank_accounts_created'] == [1460] and [row[0] for row in query(tmp_db, CLEARING_SQL)] == [name]
    assert result['bank_movements'] == 2


def test_a_second_run_of_the_same_source_creates_no_second_clearing_account_and_no_second_movement(tmp_db, tmp_path):
    first = _import(tmp_db, _clearing_source(tmp_path))
    assert first['bank_accounts_created'] == [1460] and first['bank_movements'] == 2
    stock = _snapshot(tmp_db)

    again = _import(tmp_db, _clearing_source(tmp_path, name='again.fdb'))

    assert (again['bank_accounts_created'], again['bank_accounts_declined'], again['bank_movements'], again['bank_movements_known']) == ([], [], 0, 2)
    assert (again['bank_entries_linked'], again['bank_movements_differ'], again['bank_lines_unassigned']) == (0, 0, 0)
    assert _snapshot(tmp_db) == stock and len(_accounts(tmp_db, 1460)) == 1 and len(_movement_ids(tmp_db)) == 2


def test_a_cash_account_of_the_source_is_not_created_next_to_a_clearing_account_that_is(tmp_db, tmp_path):
    execute(tmp_db, 'UPDATE Accounts SET SKRAccount = 1601 WHERE IsCash = 1')                # die App hat dann keine Kasse auf 1600
    accounts = [account(1, SKR03_CASH, label='Handkasse', bank_name='', iban='', bic=''), account(2, SKR03_CLEARING, label='Geldtransit', bank_name='', iban='', bic='')]
    rows = [wiso_row(4980, SKR03_CASH, 10.0, 'K-1', PAYMENTID=11), wiso_row(4980, SKR03_CLEARING, 20.0, 'C-1', PAYMENTID=12, ACCOUNTINGID=702)]
    bank = bank_tables(accounts=accounts, lines=[line(5), line(6, account_id=2, amount=-20.0, day='2026-01-06 00:00:00')], payments=[(11, 5), (12, 6)])
    result = _import(tmp_db, _wiso(tmp_path, rows, bank, chart=CHART_CASHES))

    assert result['bank_accounts_created'] == [1460] and result['bank_accounts_declined'] == [] and _accounts(tmp_db, 1600) == []
    assert (result['bank_lines_unassigned'], result['bank_accounts_unassigned'], result['bank_movements']) == (1, [1600], 1)
    assert _parents(tmp_db)['K-1'] is None and _parents(tmp_db)['C-1'] == _movement_ids(tmp_db)[0]


def test_a_bank_account_and_a_clearing_account_of_one_source_are_both_created(tmp_db, tmp_path):
    accounts = [account(1, 1200), account(2, SKR03_CLEARING, label='Geldtransit', bank_name='', iban='', bic='')]
    lines = [line(5), line(6, account_id=2, amount=-20.0, day='2026-01-06 00:00:00')]
    rows = [wiso_row(4980, 1200, 10.0, 'B-1', PAYMENTID=11), wiso_row(4980, SKR03_CLEARING, 20.0, 'C-1', PAYMENTID=12, ACCOUNTINGID=702)]
    result = _import(tmp_db, _clearing_source(tmp_path, accounts=accounts, lines=lines, rows=rows))

    assert result['bank_accounts_created'] == [1460, 1800] and result['bank_accounts_declined'] == []
    assert _accounts(tmp_db, 1800) == [('Hauptkonto', IBAN, 'TESTDE00XXX', 'Testbank', 0, 1800)]
    assert _accounts(tmp_db, 1460) == [('Geldtransit', None, None, None, 1, 1460)]
    assert (result['bank_movements'], result['bank_lines_unassigned']) == (2, 0)
    assert [row[1] for row in _movements(tmp_db)] == [_account_id(tmp_db, 1800), _account_id(tmp_db, 1460)]


def test_a_movement_on_the_created_clearing_account_with_one_entry_of_the_same_amount_is_not_unbalanced(tmp_db, tmp_path):
    result = _import(tmp_db, _clearing_source(tmp_path, lines=[line(5)], rows=[wiso_row(4980, SKR03_CLEARING, 10.0, 'C-1', PAYMENTID=11)]))

    assert (result['bank_accounts_created'], result['bank_movements'], result['bank_entries_linked'], result['bank_unbalanced']) == ([1460], 1, 1, 0)
    assert query(tmp_db, 'SELECT Amount FROM Bookings WHERE BookingType = ?', ('entry',)) == [(minor('-10.00'),)]
    assert tmp_db.find_unbalanced_splits(D1, D2) == []


def test_the_page_names_the_clearing_account_with_an_iban_when_it_is_declined():
    ((kind, html),) = _fdb_bank_items({'bank_accounts_declined': [1460]})
    assert kind == 'warn' and 'nicht als Zahlungskonto angelegt (1460)' in html
    assert 'Ein Verrechnungskonto, das in der Datenbank eine IBAN trägt, legt der Import nicht an.' in html


def test_the_page_names_a_declined_clearing_account_in_a_sentence_of_its_own():
    """Der Rat für ein Bankkonto („beim vorhandenen Zahlungskonto diese Kontonummer eintragen“) gilt für 1460 nicht."""
    ((_kind, clearing),) = _fdb_bank_items({'bank_accounts_declined': [1460]})
    assert 'Verrechnungskonto der Datenbank nicht als Zahlungskonto angelegt (1460)' in clearing and 'Kontonummer eintragen' not in clearing

    ((_kind, bank),) = _fdb_bank_items({'bank_accounts_declined': [1810]})
    assert 'Konto der Datenbank nicht als Zahlungskonto angelegt (1810)' in bank and 'Kontonummer eintragen' in bank
    assert 'Verrechnungskonto' not in bank

    both = [html for _kind, html in _fdb_bank_items({'bank_accounts_declined': [1460, 1810]})]
    assert len(both) == 2 and '(1810)' in both[0] and '(1460)' in both[1]


@pytest.mark.parametrize('value', [None, 'x', 1460, ['1460'], [[1460]], [True], [{'a': 1}]], ids=repr)
def test_the_page_says_nothing_for_a_declined_list_that_is_none(value):
    assert _fdb_bank_items({'bank_accounts_declined': value}) == []


def test_a_line_of_a_source_account_with_an_iban_never_goes_to_a_clearing_account_without_bank(tmp_db, tmp_path):
    """Die App führt das Verrechnungskonto schon; ein zweites Konto der Quelle auf 1460 trägt eine IBAN – dort ist es ein Bankkonto."""
    existing = _payment_account(tmp_db, 'Verrechnungskonto', 1460)
    accounts = [account(1, SKR03_CLEARING, label='Geldtransit', bank_name='', iban='', bic=''), account(2, SKR03_CLEARING, label='Mit Bank', iban=IBAN)]
    lines = [line(5), line(6, amount=-20.0, day='2026-01-06 00:00:00', account_id=2)]
    result = _import(tmp_db, _clearing_source(tmp_path, accounts=accounts, lines=lines))

    assert (result['bank_movements'], result['bank_lines_unassigned'], result['bank_accounts_unassigned']) == (1, 1, [1460])
    assert [row[1] for row in _movements(tmp_db)] == [existing] and len(_accounts(tmp_db, 1460)) == 1


def test_the_question_before_deleting_a_clearing_account_names_the_import_as_the_only_way_back():
    from server.pages_masterdata import CLEARING_DELETE_QUESTION
    assert 'Import aus der Datenbank' in CLEARING_DELETE_QUESTION and "'" not in CLEARING_DELETE_QUESTION and '"' not in CLEARING_DELETE_QUESTION
